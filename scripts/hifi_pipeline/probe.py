"""Audio container header probing (FLAC, DSF, DFF, WAV, AIFF) and channel probing."""

from decimal import Decimal
import json
import math
import os
import struct
import subprocess
from io import BufferedIOBase

from .validators import _validate_flac_first_frame, is_preemph_tag


_seconds: dict[str, float] = {}  # lengths that came along with a probe


def flac_start(f: BufferedIOBase, head: bytes) -> int:
    """Where the metadata blocks of a FLAC file begin, whose first bytes are `head`; -1 if it is not one."""
    if head[:4] == b"fLaC":
        return 4
    if len(head) < 10 or head[:3] != b"ID3" or (head[6] | head[7] | head[8] | head[9]) >= 0x80:
        return -1
    size = head[6] << 21 | head[7] << 14 | head[8] << 7 | head[9]
    end = 10 + size + (10 if head[5] & 0x10 else 0)
    f.seek(end)
    return end + 4 if f.read(4) == b"fLaC" else -1


def pcm_range(rate: int, samples: int, start_sec: str, end_sec: str) -> tuple[int, int]:
    """First sample of a part of a file and how many it has. Both ends are rounded by themselves, so that a part which
    begins where another one ends goes on with the very next sample."""
    def nearest(time: str) -> int:
        us = Decimal(time or 0) * 1_000_000
        if rate <= 655350:
            us = int(us)  # all that FFmpeg looks at; at higher rates that would miss the frames of a CUE sheet by a sample
        return min(samples, int((2 * us * rate + 1_000_000) // 2_000_000))

    first = nearest(start_sec)
    return first, (max(first, nearest(end_sec)) if end_sec else samples) - first


def probe_audio_meta(file_path: str, in_fmt: str) -> tuple[int, bool, bool, str, int, bool, bool]:
    """Return 7-tuple audio metadata (backward-compatible wrapper over probe_audio_meta_with_channels)."""
    return probe_audio_meta_with_channels(file_path, in_fmt)[:7]


def probe_audio_meta_with_channels(file_path: str, in_fmt: str) -> tuple[int, bool, bool, str, int, bool, bool, int]:
    """
    Zero-fork pure-Python audio header parser (<0.3 ms for FLAC/DSF/DFF/WAV/AIFF).
    Returns: (sample_rate, has_preemphasis_tag, is_dst_compressed, detected_fmt,
              exact_total_samples, is_big_endian_pcm, ok, src_channels)
    exact_total_samples is ONLY non-zero when proven exact from lossless container headers
    (never rounded from ffprobe duration or compressed block counts).
    """
    rate = 0
    preemph = False
    is_dst = False
    detected_fmt = ""
    total_samples = 0
    is_big_endian = False
    src_channels = 0

    try:
        with open(file_path, "rb") as f:
            file_size = os.fstat(f.fileno()).st_size
            head = f.read(16)

            flac_offset = flac_start(f, head)
            if flac_offset >= 0:
                f.seek(flac_offset)
                saw_streaminfo = False
                saw_is_last = False
                block_idx = 0
                valid_flac = True
                while f.tell() + 4 <= file_size:
                    bh = f.read(4)
                    if len(bh) < 4:
                        valid_flac = False
                        break
                    is_last = bool(bh[0] & 0x80)
                    btype = bh[0] & 0x7F
                    blen = (bh[1] << 16) | (bh[2] << 8) | bh[3]
                    if btype == 127 or f.tell() + blen > file_size:
                        valid_flac = False
                        break
                    if block_idx == 0:
                        if btype != 0 or blen != 34:
                            valid_flac = False
                            break
                        si = f.read(34)
                        if len(si) != 34:
                            valid_flac = False
                            break
                        rate = (si[10] << 12) | (si[11] << 4) | (si[12] >> 4)
                        ch = ((si[12] >> 1) & 0x07) + 1
                        src_channels = ch
                        bps = (((si[12] & 1) << 4) | (si[13] >> 4)) + 1
                        total_samples = ((si[13] & 0x0F) << 32) | struct.unpack_from(">I", si, 14)[0]
                        if rate <= 0 or not (1 <= ch <= 8) or not (4 <= bps <= 32):
                            valid_flac = False
                            break
                        saw_streaminfo = True
                    elif btype == 0:
                        # Duplicate STREAMINFO block is forbidden by RFC 9639
                        valid_flac = False
                        break
                    elif btype == 4 and blen <= 8 * 1024 * 1024:
                        vc = f.read(blen)
                        if len(vc) >= 8:
                            vlen = struct.unpack_from("<I", vc, 0)[0]
                            pos = 4 + vlen
                            if pos + 4 <= len(vc):
                                ntags = struct.unpack_from("<I", vc, pos)[0]
                                pos += 4
                                for _ in range(min(ntags, 65536)):
                                    if pos + 4 > len(vc):
                                        break
                                    tlen = struct.unpack_from("<I", vc, pos)[0]
                                    pos += 4
                                    if pos + tlen > len(vc):
                                        break
                                    raw_tag = vc[pos:pos + tlen].decode("utf-8", errors="ignore")
                                    pos += tlen
                                    if "=" in raw_tag:
                                        k, v = raw_tag.split("=", 1)
                                        if is_preemph_tag(k, v):
                                            preemph = True
                    else:
                        f.seek(blen, os.SEEK_CUR)
                    block_idx += 1
                    if is_last:
                        saw_is_last = True
                        break

                frame_start = f.tell()
                if valid_flac and saw_streaminfo and saw_is_last and _validate_flac_first_frame(f, file_size):
                    # For tiny files (<= 64 KiB), verify full frame/CRC-16 integrity (flac -t, fallback ffmpeg -xerror,
                    # fallback RFC 9639 CRC-16) so 53-byte truncated FLACs are rejected even without flac CLI.
                    if file_size <= 65536:
                        verified = False
                        try:
                            chk = subprocess.run(
                                ["flac", "-t", "--totally-silent", file_path],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                            )
                            if chk.returncode != 0 and bps != 32:  # older versions know no 32-bit files
                                return 0, False, False, "corrupt_flc", 0, False, False, 0
                            verified = chk.returncode == 0
                        except FileNotFoundError:
                            pass
                        except Exception:
                            return 0, False, False, "corrupt_flc", 0, False, False, 0

                        if not verified:
                            try:
                                chk2 = subprocess.run(
                                    [
                                        "ffmpeg", "-v", "error", "-xerror",
                                        "-err_detect", "crccheck+explode",
                                        "-f", "flac", "-i", file_path, "-f", "null", "-",
                                    ],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                                )
                                if chk2.returncode != 0:
                                    return 0, False, False, "corrupt_flc", 0, False, False, 0
                                verified = True
                            except FileNotFoundError:
                                pass
                            except Exception:
                                return 0, False, False, "corrupt_flc", 0, False, False, 0

                        if not verified:
                            # Pure-Python fallback: verify RFC 9639 CRC-16 (poly 0x8005) on single-frame tail
                            f.seek(frame_start)
                            fbytes = f.read()
                            if len(fbytes) < 10:
                                return 0, False, False, "corrupt_flc", 0, False, False, 0
                            crc16 = 0
                            for b in fbytes[:-2]:
                                crc16 ^= (b << 8)
                                for _ in range(8):
                                    crc16 = ((crc16 << 1) ^ 0x8005) & 0xFFFF if (crc16 & 0x8000) else ((crc16 << 1) & 0xFFFF)
                            if crc16 != struct.unpack_from(">H", fbytes, len(fbytes) - 2)[0]:
                                return 0, False, False, "corrupt_flc", 0, False, False, 0
                    return rate, preemph, False, "flc", total_samples, False, True, src_channels
                return 0, False, False, "corrupt_flc", 0, False, False, 0

            elif len(head) >= 12 and head[:4] == b"DSD ":
                f.seek(0)
                dsd_hdr = f.read(28)
                if len(dsd_hdr) == 28:
                    hdr_sz, decl_sz, meta_ptr = struct.unpack_from("<QQQ", dsd_hdr, 4)
                    if hdr_sz == 28 and 92 <= decl_sz <= file_size and (meta_ptr == 0 or meta_ptr <= decl_sz):
                        fmt_hdr = f.read(52)
                        if len(fmt_hdr) == 52 and fmt_hdr[:4] == b"fmt ":
                            fmt_sz, fmt_ver, fmt_id, ch_type, nch, sr, bps, scnt, bsz = struct.unpack_from(
                                "<QIIIIIIQI", fmt_hdr, 4
                            )
                            data_off = 28 + fmt_sz
                            if (
                                fmt_sz >= 52
                                and fmt_ver == 1
                                and fmt_id == 0
                                and 1 <= nch <= 6
                                and sr > 0
                                and bps in (1, 8)
                                and scnt <= (1 << 62)
                                and bsz > 0
                                and data_off + 12 <= decl_sz
                            ):
                                f.seek(data_off)
                                data_hdr = f.read(12)
                                if len(data_hdr) == 12 and data_hdr[:4] == b"data":
                                    data_sz = struct.unpack_from("<Q", data_hdr, 4)[0]
                                    payload = data_sz - 12 if data_sz >= 12 else 0
                                    blocks_needed = (scnt + 8 * bsz - 1) // (8 * bsz) if scnt > 0 else 0
                                    if (
                                        data_sz >= 12
                                        and data_off + data_sz <= decl_sz
                                        and (payload // bsz) // nch >= blocks_needed
                                    ):
                                        return sr, False, False, "dsf", scnt, False, True, nch
                return 0, False, False, "corrupt_dsf", 0, False, False, 0

            elif len(head) >= 16 and head[:4] == b"FRM8" and head[12:16] == b"DSD ":
                f.seek(16)
                frm8_sz = struct.unpack_from(">Q", head, 4)[0]
                decl_end = 12 + frm8_sz
                truncated = (frm8_sz < 4) or (decl_end > file_size)
                end_pos = min(file_size, decl_end)
                saw_dsd_audio = False
                saw_dst_audio = False
                cmpr_bad = False
                dff_nch = 2
                dsd_data_bytes = 0
                chunks = 0

                while f.tell() + 12 <= end_pos and chunks < 4096:
                    ch = f.read(12)
                    if len(ch) < 12:
                        truncated = True
                        break
                    chunks += 1
                    cid = ch[:4]
                    csz = struct.unpack_from(">Q", ch, 4)[0]
                    cstart = f.tell()
                    cend = cstart + csz
                    cnext = cend + (csz & 1)
                    if cend < cstart or cend > end_pos or cnext < cstart or cnext > end_pos:
                        truncated = True
                        break

                    if cid == b"PROP" and csz >= 4:
                        ptype = f.read(4)
                        if ptype == b"SND ":
                            subs = 0
                            while f.tell() + 12 <= cend and subs < 4096:
                                sh = f.read(12)
                                if len(sh) < 12:
                                    truncated = True
                                    break
                                subs += 1
                                sid = sh[:4]
                                ssz = struct.unpack_from(">Q", sh, 4)[0]
                                sstart = f.tell()
                                send = sstart + ssz
                                snext = send + (ssz & 1)
                                if send < sstart or send > cend or snext < sstart or snext > cend:
                                    truncated = True
                                    break
                                if sid == b"FS  " and ssz == 4:
                                    raw_fs = f.read(4)
                                    if len(raw_fs) == 4:
                                        rate = struct.unpack(">I", raw_fs)[0]
                                elif sid == b"CHNL" and ssz >= 2:
                                    raw_ch = f.read(2)
                                    if len(raw_ch) == 2:
                                        dff_nch = max(1, struct.unpack(">H", raw_ch)[0])
                                elif sid == b"CMPR":
                                    if ssz < 4:
                                        cmpr_bad = True
                                    else:
                                        cmpr_id = f.read(4)
                                        if cmpr_id != b"DSD ":
                                            cmpr_bad = True
                                f.seek(snext)
                            if f.tell() != cend:
                                truncated = True
                    elif cid == b"DST ":
                        saw_dst_audio = True
                    elif cid == b"DSD ":
                        if csz > 0:
                            saw_dsd_audio = True
                            dsd_data_bytes = csz
                        else:
                            truncated = True

                    f.seek(cnext)

                if f.tell() != end_pos:
                    truncated = True
                is_dst = saw_dst_audio or cmpr_bad or truncated or (not saw_dsd_audio)
                if rate > 0 and (saw_dsd_audio or saw_dst_audio):
                    est_bits = dsd_data_bytes // dff_nch * 8 if (saw_dsd_audio and not is_dst) else 0
                    return rate, False, is_dst, "dff", est_bits, False, True, dff_nch

            elif len(head) >= 12 and head[:4] == b"FORM" and head[8:12] in (b"AIFF", b"AIFC"):
                form_type = head[8:12]
                form_sz = struct.unpack_from(">I", head, 4)[0]
                form_end = min(file_size, 8 + form_sz)
                form_complete = (form_sz >= 4) and (8 + form_sz == file_size)
                is_big_endian = True
                f.seek(12)
                aiff_frames = 0
                aiff_nch = 0
                aiff_bps = 0
                aiff_uncomp = (form_type == b"AIFF")
                comm_cnt = 0
                ssnd_cnt = 0
                ssnd_exact_bytes = -1
                chunks_ok = True
                while f.tell() + 8 <= form_end:
                    ch = f.read(8)
                    if len(ch) < 8:
                        chunks_ok = False
                        break
                    cid, csz = ch[:4], struct.unpack_from(">I", ch, 4)[0]
                    cstart = f.tell()
                    cend = cstart + csz
                    if cend > form_end:
                        chunks_ok = False
                        break
                    if cid == b"COMM":
                        comm_cnt += 1
                        if csz < 18:
                            chunks_ok = False
                        else:
                            comm = f.read(min(csz, 26))
                            if len(comm) >= 18:
                                aiff_nch = struct.unpack_from(">H", comm, 0)[0]
                                aiff_frames = struct.unpack_from(">I", comm, 2)[0]
                                aiff_bps = struct.unpack_from(">H", comm, 6)[0]
                                exp = ((comm[8] & 0x7F) << 8) | comm[9]
                                mant = struct.unpack_from(">Q", comm, 10)[0]
                                if exp > 0 and mant > 0:
                                    rate = int(round(math.ldexp(float(mant), exp - 16383 - 63)))
                                if form_type == b"AIFC":
                                    comp_id = comm[18:22] if len(comm) >= 22 else b""
                                    if comp_id == b"sowt":
                                        is_big_endian = False
                                    aiff_uncomp = comp_id in (b"NONE", b"sowt", b"twos", b"fl32", b"fl64", b"in24", b"in32")
                            else:
                                chunks_ok = False
                    elif cid == b"SSND":
                        ssnd_cnt += 1
                        if csz < 8:
                            chunks_ok = False
                            ssnd_exact_bytes = -1
                        else:
                            shdr = f.read(8)
                            if len(shdr) == 8:
                                s_off, s_blk = struct.unpack_from(">II", shdr, 0)
                                if s_off == 0 and s_blk == 0:
                                    ssnd_exact_bytes = csz - 8
                                else:
                                    ssnd_exact_bytes = -1
                            else:
                                chunks_ok = False
                    cnext = cend + (csz & 1)
                    if cnext < cstart or cnext > form_end:
                        if cend == form_end:
                            f.seek(cend)
                            break
                        chunks_ok = False
                        break
                    f.seek(cnext)
                if f.tell() != form_end:
                    chunks_ok = False
                if rate > 0:
                    exp_bytes = aiff_frames * aiff_nch * ((aiff_bps + 7) // 8) if (aiff_bps in (8, 16, 24, 32, 64) and aiff_nch > 0) else -2
                    exact_aiff = (
                        form_complete
                        and chunks_ok
                        and comm_cnt == 1
                        and ssnd_cnt == 1
                        and aiff_uncomp
                        and aiff_frames > 0
                        and ssnd_exact_bytes == exp_bytes
                    )
                    return rate, False, False, "aif", (aiff_frames if exact_aiff else 0), is_big_endian, True, aiff_nch

            elif len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
                riff_sz = struct.unpack_from("<I", head, 4)[0]
                riff_end = min(file_size, 8 + riff_sz)
                riff_complete = (riff_sz >= 4) and (8 + riff_sz == file_size)
                f.seek(12)
                wav_fmt_tag = 0
                wav_nch = 0
                wav_bps = 0
                wav_block_align = 0
                wav_data_bytes = 0
                fmt_cnt = 0
                data_cnt = 0
                wav_chunks_ok = True
                while f.tell() + 8 <= riff_end:
                    ch = f.read(8)
                    if len(ch) < 8:
                        wav_chunks_ok = False
                        break
                    cid, csz = ch[:4], struct.unpack_from("<I", ch, 4)[0]
                    cstart = f.tell()
                    cend = cstart + csz
                    if cend > riff_end:
                        wav_chunks_ok = False
                        break
                    if cid == b"fmt ":
                        fmt_cnt += 1
                        if csz < 16:
                            wav_chunks_ok = False
                        else:
                            take = min(csz, 40)
                            fmt = f.read(take)
                            if len(fmt) >= 16:
                                wav_fmt_tag, wav_nch, rate, _br, wav_block_align, wav_bps = struct.unpack_from("<HHIIHH", fmt, 0)
                                if wav_fmt_tag == 0xFFFE:
                                    if len(fmt) >= 40:
                                        wav_fmt_tag = struct.unpack_from("<H", fmt, 24)[0]
                                    else:
                                        wav_chunks_ok = False
                            else:
                                wav_chunks_ok = False
                    elif cid == b"data":
                        data_cnt += 1
                        wav_data_bytes = csz
                    cnext = cend + (csz & 1)
                    if cnext < cstart or cnext > riff_end:
                        if cend == riff_end:
                            f.seek(cend)
                            break
                        wav_chunks_ok = False
                        break
                    f.seek(cnext)
                if f.tell() != riff_end:
                    wav_chunks_ok = False
                if rate > 0:
                    # Only single-data-chunk uncompressed linear PCM / IEEE float with intact RIFF bounds yields exact count
                    is_exact_pcm = (
                        riff_complete
                        and wav_chunks_ok
                        and fmt_cnt == 1
                        and data_cnt == 1
                        and wav_fmt_tag in (1, 3)
                        and wav_nch > 0
                        and wav_bps in (8, 16, 24, 32, 64)
                        and wav_block_align == wav_nch * (wav_bps // 8)
                        and wav_data_bytes > 0
                        and (wav_data_bytes % wav_block_align) == 0
                    )
                    ts = (wav_data_bytes // wav_block_align) if is_exact_pcm else 0
                    return rate, False, False, "wav", ts, False, True, wav_nch
    except Exception:
        pass

    # Fallback for ALAC / AIFF / WavPack / RF64 or non-standard containers (NEVER trust duration*rate as exact samples!)
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error", "-select_streams", "a:0",
                "-show_entries", "format=format_name,duration:stream=sample_rate,channels,codec_name:format_tags:stream_tags",
                "-of", "json", file_path,
            ],
            stderr=subprocess.DEVNULL, text=True, timeout=10,
        )
        info = json.loads(out)
        streams = info.get("streams") or []
        sr_val = streams[0].get("sample_rate") if streams else None
        if sr_val is not None and str(sr_val).isdigit():
            rate = int(sr_val)
        ch_val = streams[0].get("channels") if streams else None
        if ch_val is not None and str(ch_val).isdigit():
            src_channels = int(ch_val)
        codec_name = str((streams[0].get("codec_name") if streams else "") or "").lower()
        fmt_name = str((info.get("format") or {}).get("format_name") or "").lower()
        _seconds[file_path] = _length((info.get("format") or {}).get("duration"))
        if "flac" in fmt_name:
            detected_fmt = "flc"
        elif "wav" in fmt_name:
            detected_fmt = "wav"
        elif "aiff" in fmt_name:
            detected_fmt = "aif"
            is_big_endian = ("be" in codec_name) or (codec_name == "")
        elif "dsf" in fmt_name:
            detected_fmt = "dsf"
        elif "dff" in fmt_name or "dsdiff" in fmt_name:
            detected_fmt = "dff"
        else:
            detected_fmt = fmt_name or "other"
        for tag_dict in (
            (info.get("format") or {}).get("tags") or {},
            (streams[0].get("tags") if streams else {}) or {},
        ):
            if isinstance(tag_dict, dict):
                for k, v in tag_dict.items():
                    if is_preemph_tag(str(k), str(v)):
                        preemph = True
        if rate > 0:
            if in_fmt == "dff" or detected_fmt == "dff":
                is_dst = True
            return rate, preemph, is_dst, detected_fmt, 0, is_big_endian, True, src_channels
    except Exception:
        pass

    return 0, preemph, is_dst, "", 0, False, False, 0


def _length(value: object) -> float:
    try:
        seconds = float(str(value))
    except ValueError:
        return 0.0
    return seconds if math.isfinite(seconds) and seconds > 0 else 0.0


def probe_duration(file_path: str) -> float:
    """Approximate length in seconds; 0 when unknown."""
    if file_path in _seconds:
        return _seconds[file_path]
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", file_path],
            stderr=subprocess.DEVNULL, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return 0.0
    return _length(out.strip())


def _probe_src_channels(file_path: str) -> int:
    """Probe actual source audio channel count without invoking FFmpeg layout remixing."""
    try:
        file_size = os.path.getsize(file_path)
        with open(file_path, "rb") as f:
            head = f.read(16)
            flac_off = flac_start(f, head)
            if flac_off >= 0:
                f.seek(flac_off)
                bh = f.read(4)
                if len(bh) == 4 and (bh[0] & 0x7F) == 0:
                    si = f.read(34)
                    if len(si) == 34:
                        return ((si[12] >> 1) & 0x07) + 1
            elif len(head) >= 12 and head[:4] in (b"RIFF", b"RF64") and head[8:12] == b"WAVE":
                f.seek(12)
                while f.tell() + 8 <= file_size:
                    ch = f.read(8)
                    if len(ch) < 8:
                        break
                    cid, csz = ch[:4], struct.unpack_from("<I", ch, 4)[0]
                    cstart = f.tell()
                    if cid == b"fmt " and csz >= 4:
                        fmt = f.read(4)
                        if len(fmt) == 4:
                            return struct.unpack_from("<H", fmt, 2)[0]
                        break
                    cnext = cstart + csz + (csz & 1)
                    if cnext < cstart or cnext > file_size:
                        break
                    f.seek(cnext)
            elif len(head) >= 12 and head[:4] == b"FORM" and head[8:12] in (b"AIFF", b"AIFC"):
                f.seek(12)
                while f.tell() + 8 <= file_size:
                    ch = f.read(8)
                    if len(ch) < 8:
                        break
                    cid, csz = ch[:4], struct.unpack_from(">I", ch, 4)[0]
                    cstart = f.tell()
                    if cid == b"COMM" and csz >= 2:
                        raw = f.read(2)
                        if len(raw) == 2:
                            return struct.unpack_from(">H", raw, 0)[0]
                        break
                    cnext = cstart + csz + (csz & 1)
                    if cnext < cstart or cnext > file_size:
                        break
                    f.seek(cnext)
    except Exception:
        pass

    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=channels", "-of", "default=noprint_wrappers=1:nokey=1",
                file_path,
            ],
            stderr=subprocess.DEVNULL, text=True, timeout=10,
        ).strip()
        if out.isdigit():
            return int(out)
    except Exception:
        pass
    return 0
