"""Subprocess pipeline runner and streaming DSF header patcher."""

from collections.abc import Callable
import contextlib
import json
import math
import os
import select
import signal
import struct
import subprocess
import sys
import threading
import time
from typing import BinaryIO

from . import constants
from .constants import SignalController, _unblock_child_signals, defer_signals
from .dsd_splice import SPLICE_BYTES, keep_start_of_next, splice_start


def terminate_and_reap(procs: list[subprocess.Popen], grace_sec: float = 1.5) -> None:
    """Terminate all still-running pipeline stages and unconditionally reap every child."""
    for p in reversed(procs):
        if p.poll() is None:
            try:
                p.terminate()
            except OSError:
                pass

    deadline = time.monotonic() + grace_sec
    for p in reversed(procs):
        if p.poll() is None:
            rem = max(0.0, deadline - time.monotonic())
            try:
                p.wait(timeout=rem)
            except subprocess.TimeoutExpired:
                pass

    for p in reversed(procs):
        if p.poll() is None:
            try:
                p.kill()
            except OSError:
                pass

    for p in reversed(procs):
        if p.poll() is None:
            try:
                p.wait()
            except Exception:
                pass


def is_sigpipe_rc(rc: int) -> bool:
    sigpipe = getattr(signal, "SIGPIPE", 13)
    return rc in (-sigpipe, 128 + sigpipe)


def normalize_rc(rc: int) -> int:
    if rc == 0:
        return 0
    return rc if rc > 0 else (128 + abs(rc))


def _work_of(pid: int) -> tuple[float, int]:
    """For how many seconds the busiest thread of a process has worked or waited for a processor, and how many bytes the process
    has put out. Raises OSError or ValueError once it has ended, and where the system does not tell."""
    longest = 0
    for tid in os.listdir(f"/proc/{pid}/task"):
        with open(f"/proc/{pid}/task/{tid}/schedstat", "rb") as f:
            running, waiting, _slices = map(int, f.read().split())
        longest = max(longest, running + waiting)
    with open(f"/proc/{pid}/io", "rb") as f:
        _, _, _, made, *_ = f.read().split()
    return longest / 1e9, int(made)


def _watch_modulator(pid: int, dsd_rate: int, tell: Callable[[float], None]) -> None:
    """Tells how many seconds of DSD sox-dsd makes in a second of work, again after each second of it, until it ends. Waiting for
    the engine or the player is no work. Its threads all work at the same time, each at one step for one channel, so that the busiest
    one counts; what they wait for each other is not in it: about 5 percent, up to 15 with fewer than four processors."""
    worked = made = audio = work = 0.0  # the last two fade out over about 20 s of audio, as in the engine
    with contextlib.suppress(OSError, ValueError):
        while True:
            time.sleep(0.5)
            now_worked, now_made = _work_of(pid)
            if now_worked - worked >= 1.0:
                new = (now_made - made) / (dsd_rate / 4)
                keep = math.exp(-new / 20)
                audio, work = audio * keep + new, work * keep + now_worked - worked
                worked, made = now_worked, now_made
                tell(audio / work)


def _wait_for_file(writer: subprocess.Popen, sigctl: SignalController, out: int = 1) -> bool:
    """Wait for a stage that writes a whole track before the first byte can leave. False when nobody waits for it any
    more; a player that only pauses keeps its end open."""
    listener = select.poll()
    listener.register(out, 0)  # errors and hangups are reported in any case
    while writer.poll() is None:
        with sigctl.interruptible():
            if listener.poll(20):
                return False
    return True


def count_frames(decoder: subprocess.Popen, sigctl: SignalController, out: int = 1, channels: int = 2) -> int:
    """How many frames of 32-bit samples a decoder puts out. Raises BrokenPipeError when nobody waits for them any more,
    and ValueError when it fails."""
    size = 0
    with decoder.stdout as pipe:
        ready = select.poll()
        ready.register(pipe, select.POLLIN)
        ready.register(out, 0)  # errors and hangups are reported in any case
        while True:
            with sigctl.interruptible():
                if any(fd == out for fd, _event in ready.poll()):
                    raise BrokenPipeError
                chunk = os.read(pipe.fileno(), 1 << 20)
            if not chunk:
                break
            size += len(chunk)
    if not _wait_for_file(decoder, sigctl, out):
        raise BrokenPipeError
    if decoder.returncode != 0 or not size or size % (4 * channels):
        raise ValueError("the length of the track cannot be told")
    return size // (4 * channels)


def _read_exact(stream, n: int) -> bytes:
    chunks = []
    got = 0
    while got < n:
        part = stream.read(n - got)
        if not part:
            break
        chunks.append(part)
        got += len(part)
    return b"".join(chunks)


def _write_stdout_interruptible(data: bytes | bytearray | memoryview, sigctl: SignalController) -> None:
    """
    Write directly to raw unbuffered fd 1 inside interruptible() so:
      1. Full-pipe backpressure aborts immediately on SIGTERM, and
      2. sys.stdout.buffer never holds dirty buffered bytes that could block Py_FinalizeEx.
    """
    mv = memoryview(data)
    total = len(mv)
    off = 0
    fd = sys.stdout.fileno()
    while off < total:
        with sigctl.interruptible():
            n = os.write(fd, mv[off:])
        if n <= 0:
            raise BrokenPipeError("short write on stdout")
        off += n


def _flush_stdout_interruptible(sigctl: SignalController) -> None:
    # Unbuffered os.write(fd, ...) needs no userspace buffer flush; check pending signals only.
    sigctl.check()


_MAX_HELD_META_BYTES = 16 * 1024 * 1024


def _blank_dsf_padding(last_pair: bytearray, bits: int) -> None:
    """Clear what follows the first `bits` bits of each channel in the final pair of 4096-byte blocks."""
    for start in (0, 4096):
        full, rest = divmod(bits, 8)
        if rest:
            last_pair[start + full] &= (1 << rest) - 1  # the first bit is the lowest one
            full += 1
        last_pair[start + full:start + 4096] = bytes(4096 - full)


def splice_dsf_start(path: str, before: bytes, hiss: bool = False) -> None:
    """Lead the start of a DSF file over from what the previous conversion kept, unless it is too short for that."""
    with open(path, "r+b") as f:
        f.seek(92)
        blocks = f.read(2 * SPLICE_BYTES + 1)
        if len(blocks) > 2 * SPLICE_BYTES:
            f.seek(92)
            f.write(splice_start(before, blocks[:-1], hiss))


def crop_dsf_end(path: str, surplus_bits: int, keep: str = "") -> bool:
    """Shorten a DSF file of a whole track by `surplus_bits` bits per channel, whose beginning goes to `keep`."""
    if not _validate_generated_dsf(path):
        return False
    with open(path, "r+b") as f:
        hdr = bytearray(f.read(92))
        bits = struct.unpack_from("<Q", hdr, 64)[0] - surplus_bits
        if bits <= 0:
            return False
        blocks = (bits + 32767) // 32768
        f.seek(92 + (blocks - 1) * 8192)
        rest = f.read()
        in_last = bits - (blocks - 1) * 32768
        keep_start_of_next(keep, struct.unpack_from("<I", hdr, 56)[0], rest, in_last)
        last = bytearray(rest[:8192])
        _blank_dsf_padding(last, in_last)
        f.seek(92 + (blocks - 1) * 8192)
        f.write(last)
        f.truncate()
        struct.pack_into("<QQ", hdr, 12, 92 + blocks * 8192, 0)
        struct.pack_into("<Q", hdr, 64, bits)
        struct.pack_into("<Q", hdr, 84, 12 + blocks * 8192)
        f.seek(0)
        f.write(hdr)
    return True


def _stream_patched_dsf(
    pipe_out,
    est_dsd_bits: int,
    sigctl: SignalController,
    surplus_bits: int = 0,
    expected_dsd_rate: int = 0,
    before: bytes = b"",
    hiss: bool = False,
    _next_out: list[tuple[int, bytes, int]] | None = None,
    _defer_tail_out: list[bytes] | None = None,
    _stdout_broken_flag: list[bool] | None = None,
) -> bool:
    """
    Validate and patch the DSF header that a modulator wrote to a pipe ONLY when exact est_dsd_bits > 0
    is proven. Strictly rejects contradictory headers, emits 0 bytes on <=1-block truncation,
    and ALWAYS holds back the final audio block pair (8192 B) plus ALL trailing metadata until
    EOF + format/ID3 checks + upstream/downstream exit codes + engine frame-count proof succeed.
    It delivers `surplus_bits` more than est_dsd_bits; they belong to the next track and go to `_next_out` instead,
    as arguments for keep_start_of_next.
    `before` is what the previous conversion has kept of this track.
    """
    with sigctl.interruptible():
        hdr = _read_exact(pipe_out, 92)
    if len(hdr) != 92 or hdr[:4] != b"DSD " or hdr[28:32] != b"fmt " or hdr[80:84] != b"data":
        return False

    hdr_sz, decl_sz, meta_ptr = struct.unpack_from("<QQQ", hdr, 4)
    fmt_sz, fmt_ver, fmt_id, ch_type, nch, sr, bps, scnt, bsz = struct.unpack_from("<QIIIIIIQI", hdr, 32)
    data_sz = struct.unpack_from("<Q", hdr, 84)[0]
    if (
        hdr_sz != 28
        or fmt_sz != 52
        or fmt_ver != 1
        or fmt_id != 0
        or ch_type != 2
        or nch != 2
        or bps != 1
        or bsz != 4096
        or sr <= 0
    ):
        return False
    if expected_dsd_rate > 0 and sr != expected_dsd_rate:
        return False

    block_pair = bsz * nch
    is_prepop = (decl_sz >= 92 and scnt != 0 and scnt != 0xFFFFFFFFFFFFFFFF and data_sz > 12)
    is_unknown = (
        decl_sz in (0, 0xFFFFFFFFFFFFFFFF)
        and scnt in (0, 0xFFFFFFFFFFFFFFFF)
        and data_sz in (0, 12, 0xFFFFFFFFFFFFFFFF)
    )
    if not is_prepop and not is_unknown:
        return False

    if is_prepop and (surplus_bits or before):
        audio = (scnt + 8 * bsz - 1) // (8 * bsz) * block_pair
        if scnt != est_dsd_bits + surplus_bits or meta_ptr != 0 or data_sz != 12 + audio or decl_sz != 92 + audio:
            return False
    elif is_prepop:
        if scnt > (1 << 62):
            return False
        if est_dsd_bits > 0 and scnt != est_dsd_bits:
            return False
        expected_audio = data_sz - 12
        min_audio = ((scnt + (8 * bsz) - 1) // (8 * bsz)) * block_pair
        if expected_audio != min_audio or (expected_audio % block_pair) != 0 or decl_sz < 92 + expected_audio:
            return False
        if meta_ptr == 0:
            if decl_sz != 92 + expected_audio:
                return False
            expected_total = expected_audio
        else:
            if meta_ptr < 92 + expected_audio or meta_ptr + 3 > decl_sz:
                return False
            expected_total = decl_sz - 92
        if expected_total - expected_audio > _MAX_HELD_META_BYTES:
            return False

        meta_off = (meta_ptr - 92) if meta_ptr != 0 else -1
        meta_sig = bytearray()
        stream_limit = expected_audio - block_pair  # NEVER stream final audio block or any trailing metadata
        header_emitted = False
        audio_hold = bytearray()
        audio_emitted = 0
        tail_buf = bytearray()
        total_read = 0
        try:
            while True:
                with sigctl.interruptible():
                    chunk = pipe_out.read(65536)
                if not chunk:
                    break
                c_start = total_read
                c_end = c_start + len(chunk)
                if c_end > expected_total:
                    return False
                if meta_off >= 0 and len(meta_sig) < 3:
                    s_lo = max(c_start, meta_off)
                    s_hi = min(c_end, meta_off + 3)
                    if s_lo < s_hi:
                        meta_sig.extend(chunk[s_lo - c_start:s_hi - c_start])
                total_read = c_end

                if c_start < stream_limit:
                    pre_end = min(c_end, stream_limit)
                    audio_hold.extend(chunk[:pre_end - c_start])
                    if pre_end < c_end:
                        tail_buf.extend(chunk[pre_end - c_start:])
                else:
                    tail_buf.extend(chunk)

                # Emit only once total_read exceeds block_pair (0 bytes on <=1-block truncation)
                if stream_limit > 0 and total_read > block_pair and audio_hold:
                    safe_emittable = min(stream_limit, total_read - block_pair) - audio_emitted
                    if safe_emittable > 0:
                        take = min(len(audio_hold), safe_emittable)
                        if not header_emitted:
                            _write_stdout_interruptible(hdr, sigctl)
                            header_emitted = True
                        with memoryview(audio_hold)[:take] as ready:
                            _write_stdout_interruptible(ready, sigctl)
                        del audio_hold[:take]
                        audio_emitted += take

            if total_read != expected_total:
                return False
            if meta_off >= 0 and bytes(meta_sig) != b"ID3":
                return False
            final_blob = (hdr if not header_emitted else b"") + bytes(audio_hold) + bytes(tail_buf)
            if _defer_tail_out is not None:
                _defer_tail_out.append(final_blob)
            elif final_blob:
                _write_stdout_interruptible(final_blob, sigctl)
                _flush_stdout_interruptible(sigctl)
            return True
        except BrokenPipeError:
            if _stdout_broken_flag is not None:
                _stdout_broken_flag[0] = True
            return True

    if est_dsd_bits <= 0 or est_dsd_bits > (1 << 62):
        return False

    exp_blocks = (est_dsd_bits + (8 * bsz) - 1) // (8 * bsz)
    payload_bytes = exp_blocks * block_pair
    arriving_bytes = (est_dsd_bits + surplus_bits + (8 * bsz) - 1) // (8 * bsz) * block_pair
    patched = bytearray(hdr)
    struct.pack_into("<Q", patched, 12, 92 + payload_bytes)  # decl_size
    struct.pack_into("<Q", patched, 20, 0)                   # meta_ptr (clear unverified pointer)
    struct.pack_into("<Q", patched, 64, est_dsd_bits)        # sample_count (28 + 36 = 64)
    struct.pack_into("<Q", patched, 84, 12 + payload_bytes)  # data chunk size
    patched_b = bytes(patched)

    stream_limit = payload_bytes - block_pair
    header_emitted = False
    emitted_audio = 0
    hold = bytearray()
    total_read = 0
    try:
        while True:
            with sigctl.interruptible():
                chunk = pipe_out.read(65536)
            if not chunk:
                break
            total_read += len(chunk)
            if total_read > arriving_bytes:
                return False
            hold.extend(chunk)
            if before and exp_blocks > 2:
                if len(hold) < 2 * SPLICE_BYTES:
                    continue
                hold[:2 * SPLICE_BYTES] = splice_start(before, bytes(hold[:2 * SPLICE_BYTES]), hiss)
                before = b""
            if stream_limit > 0 and emitted_audio < stream_limit and len(hold) > block_pair:
                avail = min(len(hold) - block_pair, stream_limit - emitted_audio)
                if avail > 0:
                    if not header_emitted:
                        _write_stdout_interruptible(patched_b, sigctl)
                        header_emitted = True
                    with memoryview(hold)[:avail] as ready:
                        _write_stdout_interruptible(ready, sigctl)
                    del hold[:avail]
                    emitted_audio += avail
        if total_read == 0 or total_read != arriving_bytes or (total_read % block_pair) != 0:
            return False
        if surplus_bits:
            in_last = est_dsd_bits - (exp_blocks - 1) * 8 * bsz
            if _next_out is not None:
                _next_out.append((sr, bytes(hold[stream_limit - emitted_audio:]), in_last))
            del hold[payload_bytes - emitted_audio:]
            last = hold[-block_pair:]
            _blank_dsf_padding(last, in_last)
            hold[-block_pair:] = last
        final_blob = (patched_b if not header_emitted else b"") + bytes(hold)
        if _defer_tail_out is not None:
            _defer_tail_out.append(final_blob)
        elif final_blob:
            _write_stdout_interruptible(final_blob, sigctl)
            _flush_stdout_interruptible(sigctl)
        return True
    except BrokenPipeError:
        if _stdout_broken_flag is not None:
            _stdout_broken_flag[0] = True
        return True


def _validate_generated_dsf(path: str, expected_dsd_rate: int = 0) -> bool:
    """Verify that the temporary DSF file of a whole track has exact target header, samples, and metadata."""
    try:
        file_size = os.path.getsize(path)
        if file_size <= 92:
            return False
        with open(path, "rb") as f:
            hdr = f.read(92)
            if len(hdr) != 92 or hdr[:4] != b"DSD " or hdr[28:32] != b"fmt " or hdr[80:84] != b"data":
                return False
            hdr_sz, decl_sz, meta_ptr = struct.unpack_from("<QQQ", hdr, 4)
            fmt_sz, fmt_ver, fmt_id, ch_type, nch, sr, bps, scnt, bsz = struct.unpack_from("<QIIIIIIQI", hdr, 32)
            data_sz = struct.unpack_from("<Q", hdr, 84)[0]
            if (
                hdr_sz != 28
                or fmt_sz != 52
                or fmt_ver != 1
                or fmt_id != 0
                or ch_type != 2
                or nch != 2
                or sr <= 0
                or bps != 1
                or bsz != 4096
                or scnt == 0
                or scnt == 0xFFFFFFFFFFFFFFFF
                or scnt > (1 << 62)
                or decl_sz <= 92
                or decl_sz != file_size
                or data_sz <= 12
                or 92 + (data_sz - 12) > decl_sz
            ):
                return False
            if expected_dsd_rate > 0 and sr != expected_dsd_rate:
                return False
            payload = data_sz - 12
            block_pair = bsz * nch
            blocks_needed = (scnt + 8 * bsz - 1) // (8 * bsz)
            if (payload % block_pair) != 0 or payload != blocks_needed * block_pair:
                return False
            if meta_ptr == 0:
                return decl_sz == 92 + payload
            if meta_ptr < 92 + payload or meta_ptr + 3 > decl_sz:
                return False
            f.seek(meta_ptr)
            return f.read(3) == b"ID3"
    except OSError:
        return False


def _stream_file_interruptible(path: str, sigctl: SignalController) -> None:
    try:
        with open(path, "rb") as f:
            remaining = os.fstat(f.fileno()).st_size
            while True:
                with sigctl.interruptible():
                    chunk = f.read(65536)
                if not chunk:
                    if remaining > 0:
                        raise OSError("input file truncated during playback")
                    break
                remaining -= len(chunk)
                _write_stdout_interruptible(chunk, sigctl)
        _flush_stdout_interruptible(sigctl)
    except BrokenPipeError:
        sigctl.output_closed = True


def _verify_engine_dsf_bits(
    telemetry_path: str,
    expected_stream_id: str,
    patch_dsf_bits: int,
    expected_dsd_rate: int,
    engine_out_rate: int,
) -> bool:
    """Prove exact bit-count match against hyper-sinc's final emitted_output_frames before flushing tail."""
    if not telemetry_path or patch_dsf_bits <= 0 or expected_dsd_rate <= 0:
        return True
    try:
        with open(telemetry_path, "r", encoding="utf-8") as f:
            tel = json.load(f)
        if not isinstance(tel, dict) or tel.get("tel_state") != "final":
            return False
        if expected_stream_id and tel.get("stream_id") != expected_stream_id:
            return False
        emitted = tel.get("emitted_output_frames")
        out_r = tel.get("out_rate")
        if isinstance(emitted, bool) or not isinstance(emitted, int) or emitted <= 0:
            return False
        if isinstance(out_r, bool) or not isinstance(out_r, int) or out_r <= 0:
            return False
        if engine_out_rate > 0 and out_r != engine_out_rate:
            return False
        return (emitted * expected_dsd_rate) == (patch_dsf_bits * out_r)
    except Exception:
        return False


def run_stages(
    stages: list[list[str]],
    procs: list[subprocess.Popen],
    sigctl: SignalController,
    patch_dsf_bits: int | Callable[[], int] | None = None,
    seekable_dsf_tmp: str | None = None,
    last_out: BinaryIO | None = None,
    expected_dsd_rate: int = 0,
    telemetry_path: str = "",
    expected_stream_id: str = "",
    engine_out_rate: int = 0,
    stage_fds: dict[int, tuple[int, ...]] | None = None,
    dsf_edge_bits: tuple[int, int] = (0, 0),
    dsf_before: bytes = b"",
    dsf_hiss: bool = False,
    dsf_keep: str = "",
    tell_dsd_speed: Callable[[float], None] | None = None,
) -> int:
    """Launch chained stages with signal-safe registration, unblocked children, and error propagation.

    `patch_dsf_bits` may take its time to find out: the stages are running already.
    `seekable_dsf_tmp` is the file that a whole track goes to first; the last stage has its name, or it is the standard output
    `last_out` of that stage.
    `stage_fds` are pipe ends that single stages inherit.
    `dsf_edge_bits` is what the engine puts out of the tracks before and after; the modulator drops the first part itself, the
    second one is cut off here. Its beginning is kept in the file `dsf_keep` for the next conversion, and `dsf_before` is
    what the previous one has kept that way; `dsf_hiss` tells that both add random noise of their own.
    `tell_dsd_speed` hears how fast sox-dsd works, in a thread of its own, so that it holds up neither the music nor a stop.
    """
    prev_out = None
    preexec = _unblock_child_signals if os.name == "posix" else None
    capture_last = patch_dsf_bits is not None
    suppress_last_stdout = seekable_dsf_tmp is not None
    try:
        for idx, cmd in enumerate(stages):
            sigctl.check()
            is_last = (idx == len(stages) - 1)
            if not is_last or capture_last:
                out_dst = subprocess.PIPE
            elif suppress_last_stdout:
                out_dst = last_out or subprocess.DEVNULL
            else:
                out_dst = sys.stdout.buffer
            with defer_signals():
                p = subprocess.Popen(
                    cmd,
                    stdin=prev_out,
                    stdout=out_dst,
                    preexec_fn=preexec,
                    pass_fds=(stage_fds or {}).get(idx, ()),
                )
                procs.append(p)
                if prev_out is not None:
                    prev_out.close()
                    prev_out = None
                prev_out = p.stdout if (not is_last or capture_last) else None
    except BaseException:
        if prev_out is not None:
            try:
                prev_out.close()
            except OSError:
                pass
        raise
    finally:
        for fds in (stage_fds or {}).values():
            for fd in fds:
                os.close(fd)

    if tell_dsd_speed and expected_dsd_rate:
        watch = threading.Thread(target=_watch_modulator, args=(procs[-1].pid, expected_dsd_rate, tell_dsd_speed), daemon=True)
        with contextlib.suppress(RuntimeError), defer_signals():  # which the thread never gets: they are for this one
            watch.start()

    dsf_ok = True
    deferred_tail: list[bytes] = []
    start_of_next: list[tuple[int, bytes, int]] = []
    stdout_broken = [False]
    if capture_last and prev_out is not None:
        try:
            if callable(patch_dsf_bits):
                patch_dsf_bits = patch_dsf_bits()
            dsf_ok = _stream_patched_dsf(
                prev_out,
                patch_dsf_bits or 0,
                sigctl,
                surplus_bits=dsf_edge_bits[1],
                expected_dsd_rate=expected_dsd_rate,
                before=dsf_before,
                hiss=dsf_hiss,
                _next_out=start_of_next,
                _defer_tail_out=deferred_tail,
                _stdout_broken_flag=stdout_broken,
            )
        except BrokenPipeError:
            stdout_broken[0] = True
        except ValueError as exc:
            constants.tell(str(exc))
            terminate_and_reap(procs)
            return 1
        finally:
            try:
                prev_out.close()
            except OSError:
                pass

    if stdout_broken[0] or (suppress_last_stdout and not _wait_for_file(procs[-1], sigctl)):
        sigctl.output_closed = True
        terminate_and_reap(procs)
        return 0

    with sigctl.interruptible():
        last_rc = procs[-1].wait()

    if not dsf_ok:
        terminate_and_reap(procs)
        return normalize_rc(last_rc) if last_rc != 0 else 1

    if last_rc != 0:
        terminate_and_reap(procs)
        if is_sigpipe_rc(last_rc):
            # Only treat SIGPIPE as benign client disconnect when last writes directly to stdout
            if not capture_last and not suppress_last_stdout:
                sigctl.output_closed = True
                return 0
        return normalize_rc(last_rc)

    # Downstream completed cleanly (EOF): wait for all upstream stages to verify none failed
    deadline = time.monotonic() + 5.0
    for p in procs[:-1]:
        if p.poll() is None:
            rem = max(0.0, deadline - time.monotonic())
            try:
                with sigctl.interruptible():
                    p.wait(timeout=rem)
            except subprocess.TimeoutExpired:
                terminate_and_reap(procs)
                return 1

    for p in procs[:-1]:
        rc = p.returncode
        if rc is None:
            terminate_and_reap(procs)
            return 1
        if rc != 0:
            return normalize_rc(rc)

    if capture_last and patch_dsf_bits and telemetry_path:
        if not _verify_engine_dsf_bits(
            telemetry_path, expected_stream_id, patch_dsf_bits + sum(dsf_edge_bits), expected_dsd_rate, engine_out_rate
        ):
            return 1

    for kept in start_of_next:
        keep_start_of_next(dsf_keep, *kept)
    if deferred_tail:
        try:
            for blk in deferred_tail:
                if blk:
                    _write_stdout_interruptible(blk, sigctl)
            _flush_stdout_interruptible(sigctl)
        except BrokenPipeError:
            sigctl.output_closed = True
            return 0

    if seekable_dsf_tmp:
        if dsf_edge_bits[1] and not crop_dsf_end(seekable_dsf_tmp, dsf_edge_bits[1], dsf_keep):
            return 1
        if dsf_before:
            splice_dsf_start(seekable_dsf_tmp, dsf_before, dsf_hiss)
        if not _validate_generated_dsf(seekable_dsf_tmp, expected_dsd_rate=expected_dsd_rate):
            return 1
        _stream_file_interruptible(seekable_dsf_tmp, sigctl)

    return 0
