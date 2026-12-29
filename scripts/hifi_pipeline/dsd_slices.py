"""O(1) DSF/DFF seek slicers: bit-exact cuts at byte boundaries without conversion."""

from decimal import Decimal, InvalidOperation
import os
import struct

from .constants import SignalController
from .dsd_stream import _flush_stdout_interruptible, _write_stdout_interruptible


def _parse_nonneg_decimal(s: str) -> Decimal | None:
    if not s:
        return Decimal(0)
    try:
        d = Decimal(s)
        if not d.is_finite() or d < 0:
            return None
        return d
    except InvalidOperation:
        return None


def _has_nonzero_slice(start_sec: str, end_sec: str) -> bool:
    if end_sec:
        return True
    if not start_sec:
        return False
    d = _parse_nonneg_decimal(start_sec)
    return d is not None and d > 0


def cut_bits(total_bits: int, rate: int, start: Decimal, end: Decimal | None, whole_bytes: bool) -> tuple[int, int]:
    """First byte and number of bits per channel of a range, which begins at a byte. DSDIFF also ends at one."""
    start_bits = int((start * Decimal(rate)).to_integral_value())
    end_bits = min(total_bits, int((end * Decimal(rate)).to_integral_value())) if end is not None else total_bits
    if start_bits >= total_bits or end_bits <= start_bits:
        return 0, 0
    first = min((total_bits + 7) // 8, (start_bits + 4) // 8)
    return first, (min(total_bits // 8, (end_bits + 4) // 8) * 8 if whole_bytes else end_bits) - first * 8


def _stream_dsf_slice(file_path: str, start_sec: str, end_sec: str, sigctl: SignalController) -> bool:
    """
    O(1) seek, byte-aligned bit-perfect DSF slicer: preserves exact original DSD rate
    (DSD64/128/256/512) and exact DSD bit stream for seek/CUE without PCM conversion
    or sox-dsd's 2x stereo file-seek bug.
    """
    start_d = _parse_nonneg_decimal(start_sec)
    if start_d is None:
        return False
    end_d = _parse_nonneg_decimal(end_sec) if end_sec else None
    if end_sec and end_d is None:
        return False

    try:
        file_size = os.path.getsize(file_path)
        with open(file_path, "rb") as f:
            dsd_hdr = f.read(28)
            if len(dsd_hdr) != 28 or dsd_hdr[:4] != b"DSD ":
                return False
            hdr_sz, decl_sz, _meta_ptr = struct.unpack_from("<QQQ", dsd_hdr, 4)
            if hdr_sz != 28 or decl_sz < 92 or decl_sz > file_size:
                return False
            fmt_hdr = f.read(52)
            if len(fmt_hdr) != 52 or fmt_hdr[:4] != b"fmt ":
                return False
            fmt_sz, fmt_ver, fmt_id, ch_type, nch, sr, bps, scnt, bsz = struct.unpack_from(
                "<QIIIIIIQI", fmt_hdr, 4
            )
            data_off = 28 + fmt_sz
            if (
                fmt_sz < 52 or fmt_ver != 1 or fmt_id != 0
                or not (1 <= nch <= 6) or sr <= 0 or bps not in (1, 8)
                or bsz <= 0 or data_off + 12 > decl_sz
            ):
                return False
            f.seek(data_off)
            data_hdr = f.read(12)
            if len(data_hdr) != 12 or data_hdr[:4] != b"data":
                return False
            data_sz = struct.unpack_from("<Q", data_hdr, 4)[0]
            if data_sz < 12 or data_off + data_sz > decl_sz:
                return False

            blk_bytes = bsz * nch
            avail_blocks = (data_sz - 12) // blk_bytes
            max_bits = min(scnt, avail_blocks * bsz * 8)
            # Byte-aligned start offset (<= 4 DSD bits = <= 0.35 us at DSD256; 0.0 us on all standard fractions)
            start_byte, out_scnt = cut_bits(max_bits, sr, start_d, end_d, False)
            if out_scnt <= 0:
                return False

            out_bytes_per_ch = (out_scnt + 7) // 8
            out_blocks = (out_bytes_per_ch + bsz - 1) // bsz
            blk0 = start_byte // bsz
            rem = start_byte % bsz
            if blk0 >= avail_blocks:
                return False

            out_data_sz = 12 + out_blocks * blk_bytes
            out_decl_sz = 28 + 52 + out_data_sz
            out_hdr = (
                struct.pack("<4sQQQ", b"DSD ", 28, out_decl_sz, 0)
                + struct.pack("<4sQIIIIIIQII", b"fmt ", 52, 1, 0, ch_type, nch, sr, bps, out_scnt, bsz, 0)
                + struct.pack("<4sQ", b"data", out_data_sz)
            )
            _write_stdout_interruptible(out_hdr, sigctl)

            f.seek(data_off + 12 + blk0 * blk_bytes)
            src_blk_idx = blk0
            sil_ch = b"\x69" * bsz
            sil_blk = sil_ch * nch
            tail_bytes = out_bytes_per_ch - (out_blocks - 1) * bsz
            tail_bits = out_scnt & 7

            def _read_one_block() -> bytes:
                nonlocal src_blk_idx
                if src_blk_idx >= avail_blocks:
                    return sil_blk
                src_blk_idx += 1
                buf = f.read(blk_bytes)
                if len(buf) < blk_bytes:
                    return buf + sil_blk[len(buf):]
                return buf

            def _pad_last_ch(ch_data: bytes) -> bytes:
                if tail_bytes >= bsz and tail_bits == 0:
                    return ch_data
                ba = bytearray(ch_data)
                if tail_bits != 0 and tail_bytes > 0:
                    idx_last = tail_bytes - 1
                    if bps == 1:
                        mask = (1 << tail_bits) - 1
                        ba[idx_last] = (ba[idx_last] & mask) | (0x69 & (~mask & 0xFF))
                    else:
                        mask = (0xFF << (8 - tail_bits)) & 0xFF
                        ba[idx_last] = (ba[idx_last] & mask) | (0x69 & (~mask & 0xFF))
                if tail_bytes < bsz:
                    ba[tail_bytes:bsz] = sil_ch[:bsz - tail_bytes]
                return bytes(ba)

            if rem == 0:
                batch_blks = max(1, 65536 // blk_bytes)
                full_blks = out_blocks - 1
                written_blks = 0
                while written_blks < full_blks:
                    sigctl.check()
                    take = min(batch_blks, full_blks - written_blks)
                    if src_blk_idx + take <= avail_blocks:
                        chunk = f.read(take * blk_bytes)
                        src_blk_idx += take
                        if len(chunk) < take * blk_bytes:
                            chunk = (chunk + sil_blk * take)[:take * blk_bytes]
                    else:
                        chunk = b"".join(_read_one_block() for _ in range(take))
                    _write_stdout_interruptible(chunk, sigctl)
                    written_blks += take
                last_blk = _read_one_block()
                if tail_bytes < bsz or tail_bits != 0:
                    last_blk = b"".join(_pad_last_ch(last_blk[c * bsz:(c + 1) * bsz]) for c in range(nch))
                _write_stdout_interruptible(last_blk, sigctl)
            else:
                cur_blk = _read_one_block()
                for b_idx in range(out_blocks):
                    sigctl.check()
                    nxt_blk = _read_one_block()
                    is_last = (b_idx == out_blocks - 1)
                    parts: list[bytes] = []
                    for c in range(nch):
                        c_off = c * bsz
                        ch_chunk = cur_blk[c_off + rem:c_off + bsz] + nxt_blk[c_off:c_off + rem]
                        if is_last:
                            ch_chunk = _pad_last_ch(ch_chunk)
                        parts.append(ch_chunk)
                    _write_stdout_interruptible(b"".join(parts), sigctl)
                    cur_blk = nxt_blk

            _flush_stdout_interruptible(sigctl)
            return True
    except BrokenPipeError:
        sigctl.output_closed = True
        return True
    except OSError:
        return False


def _stream_dff_slice(file_path: str, start_sec: str, end_sec: str, sigctl: SignalController) -> bool:
    """
    O(1) seek, byte-aligned uncompressed DSDIFF (.dff) slicer to bypass sox-dsd 14.4.2's
    2x stereo file-seek trim bug while preserving VHQ sox-dsd DSD->PCM decimation.
    """
    start_d = _parse_nonneg_decimal(start_sec)
    if start_d is None:
        return False
    end_d = _parse_nonneg_decimal(end_sec) if end_sec else None
    if end_sec and end_d is None:
        return False

    try:
        file_size = os.path.getsize(file_path)
        with open(file_path, "rb") as f:
            head = f.read(16)
            if len(head) != 16 or head[:4] != b"FRM8" or head[12:16] != b"DSD ":
                return False
            frm8_sz = struct.unpack_from(">Q", head, 4)[0]
            if frm8_sz < 4 or 12 + frm8_sz > file_size:
                return False
            end_pos = 12 + frm8_sz
            sr = 0
            nch = 2
            chnl_payload = b""
            dsd_off = -1
            dsd_bytes = 0
            chunks = 0
            while f.tell() + 12 <= end_pos and chunks < 4096:
                ch = f.read(12)
                if len(ch) != 12:
                    return False
                chunks += 1
                cid = ch[:4]
                csz = struct.unpack_from(">Q", ch, 4)[0]
                cstart = f.tell()
                cend = cstart + csz
                cnext = cend + (csz & 1)
                if cend < cstart or cend > end_pos or cnext < cstart or cnext > end_pos:
                    return False
                if cid == b"PROP" and csz >= 4:
                    if f.read(4) == b"SND ":
                        subs = 0
                        while f.tell() + 12 <= cend and subs < 4096:
                            sh = f.read(12)
                            if len(sh) != 12:
                                return False
                            subs += 1
                            sid = sh[:4]
                            ssz = struct.unpack_from(">Q", sh, 4)[0]
                            sstart = f.tell()
                            send = sstart + ssz
                            snext = send + (ssz & 1)
                            if send < sstart or send > cend or snext < sstart or snext > cend:
                                return False
                            if sid == b"FS  " and ssz == 4:
                                sr = struct.unpack(">I", f.read(4))[0]
                            elif sid == b"CHNL" and ssz >= 2:
                                chnl_payload = f.read(ssz)
                                nch = max(1, struct.unpack_from(">H", chnl_payload, 0)[0])
                            elif sid == b"CMPR":
                                if ssz < 4 or f.read(4) != b"DSD ":
                                    return False
                            f.seek(snext)
                        if f.tell() != cend:
                            return False
                elif cid == b"DST ":
                    return False
                elif cid == b"DSD ":
                    if csz <= 0:
                        return False
                    dsd_off = cstart
                    dsd_bytes = csz
                f.seek(cnext)
            if f.tell() != end_pos or sr <= 0 or not (1 <= nch <= 6) or dsd_off < 0:
                return False

            total_frames = dsd_bytes // nch
            start_frame, out_bits = cut_bits(total_frames * 8, sr, start_d, end_d, True)
            out_frames = out_bits // 8
            if out_frames <= 0:
                return False
            out_data_bytes = out_frames * nch

            if not chnl_payload:
                chnl_payload = struct.pack(">H", nch) + (b"SLFT" + b"SRGT" if nch == 2 else b"C000" * nch)
            fs_ck = b"FS  " + struct.pack(">QI", 4, sr)
            chnl_ck = b"CHNL" + struct.pack(">Q", len(chnl_payload)) + chnl_payload + (b"\x00" * (len(chnl_payload) & 1))
            cmpr_pl = b"DSD \x0enot compressed"
            cmpr_ck = b"CMPR" + struct.pack(">Q", len(cmpr_pl)) + cmpr_pl + (b"\x00" * (len(cmpr_pl) & 1))
            prop_body = b"SND " + fs_ck + chnl_ck + cmpr_ck
            prop_ck = b"PROP" + struct.pack(">Q", len(prop_body)) + prop_body + (b"\x00" * (len(prop_body) & 1))
            dsd_hdr = b"DSD " + struct.pack(">Q", out_data_bytes)
            frm8_out_sz = 4 + len(prop_ck) + len(dsd_hdr) + out_data_bytes + (out_data_bytes & 1)
            out_hdr = b"FRM8" + struct.pack(">Q", frm8_out_sz) + b"DSD " + prop_ck + dsd_hdr
            _write_stdout_interruptible(out_hdr, sigctl)

            f.seek(dsd_off + start_frame * nch)
            remaining = out_data_bytes
            while remaining > 0:
                sigctl.check()
                chunk = f.read(min(65536, remaining))
                if not chunk:
                    return False
                _write_stdout_interruptible(chunk, sigctl)
                remaining -= len(chunk)
            if out_data_bytes & 1:
                _write_stdout_interruptible(b"\x00", sigctl)
            _flush_stdout_interruptible(sigctl)
            return True
    except BrokenPipeError:
        sigctl.output_closed = True
        return True
    except OSError:
        return False
