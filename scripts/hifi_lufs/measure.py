"""ITU-R BS.1770-4 / EBU R128 loudness & true-peak measurement via FFmpeg and DSD+."""

from collections import deque
from dataclasses import dataclass, field
import errno
import math
import os
import re
import stat
import struct
import subprocess
import threading

from hifi_pipeline.decode_stages import read_part
from hifi_pipeline.surround import dsd_plus_options, mix

from .channels import count
from .method import MIXED
from .stopping import Programs
from .store import bs1770_gated_lufs, valid_lufs_pair

DEFAULT_DSD_PLUS = (os.environ.get("HIFI_DSP_BIN") or "/opt/hifi-dsp/bin") + "/dsd-plus"
DEFAULT_SOX_DSD = os.environ.get("HIFI_DSP_SOX") or "/usr/local/bin/sox-dsd"

_RE_MOMENTARY = re.compile(r"\bM:\s*(-?\d+(?:\.\d+)?)")
_RE_SUMMARY_I = re.compile(r"^\s*I:\s*(-?\d+(?:\.\d+)?)\s*LUFS\b")
# FFmpeg ends this line in a separate step: a message of another thread can follow the unit without a space.
_RE_SUMMARY_TP = re.compile(r"^\s*Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS")
_RE_READ_ERROR = re.compile(r"Error during demuxing: (?!Invalid data)")  # not for a damaged file, which stays as it is
_RE_ASTATS_RMS = re.compile(r"\Alavfi\.astats\.([12])\.RMS_level=(.+)\Z")

_RE_PCM_AR = re.compile(r"\Apcm_v2_ar([1-9][0-9]{3,5})\Z", re.ASCII)
_RE_DSD_PLUS = re.compile(r"\Adsd_plus_v2_(dsd-30k|dsd-50k)_([1-9][0-9]{4,5})\Z", re.ASCII)
_RE_DSD_SOX = re.compile(r"\Adsd_sox_v2_([1-9][0-9]{3,5})\Z", re.ASCII)
_RE_DSD_FFMPEG = re.compile(r"\Adsd_ffmpeg_v2_([1-9][0-9]{3,5})\Z", re.ASCII)


def probe_binary_state(bin_path: str) -> str:
    """Distinguish present regular binary ('present') vs truly absent ('missing') vs stat I/O error ('io_error')."""
    if not bin_path:
        return "missing"
    try:
        st_res = os.stat(bin_path)
        return "present" if stat.S_ISREG(st_res.st_mode) else "missing"
    except OSError as exc:
        if int(exc.errno or 0) in (errno.ENOENT, errno.ENOTDIR):
            return "missing"
        return "io_error"


def _probe_dsd_family_and_dst(
    file_path: str,
    *,
    source_fd: int | None = None,
    raise_io: bool = False,
) -> tuple[bool, bool]:
    """Return (is_48k_family, is_dst_compressed) directly from DSF/DFF binary header (FD-bound & bounds-safe)."""
    ext = os.path.splitext(file_path)[1].lower()
    f = None
    try:
        if source_fd is not None:
            dup_fd = os.dup(source_fd)
            try:
                os.lseek(dup_fd, 0, os.SEEK_SET)
                f = os.fdopen(dup_fd, "rb")
            except Exception:
                os.close(dup_fd)
                raise
        else:
            f = open(file_path, "rb")
        hdr = f.read(64)
        if ext == ".dsf" and len(hdr) >= 64 and hdr[:4] == b"DSD " and hdr[28:32] == b"fmt ":
            sr = struct.unpack("<I", hdr[56:60])[0]
            return ((sr % 48000 == 0) if sr > 0 else False), False
        if ext == ".dff" and len(hdr) >= 16 and hdr[:4] == b"FRM8" and hdr[12:16] == b"DSD ":
            is_dst = False
            is_48k = False
            f.seek(16)
            for _ in range(32):
                ch = f.read(12)
                if len(ch) < 12:
                    break
                cid = ch[:4]
                csz = struct.unpack(">Q", ch[4:12])[0]
                if cid == b"PROP":
                    prop_end = f.tell() + csz
                    if f.read(4) == b"SND ":
                        while f.tell() + 12 <= prop_end:
                            sh = f.read(12)
                            if len(sh) < 12:
                                break
                            sid = sh[:4]
                            ssz = struct.unpack(">Q", sh[4:12])[0]
                            if sid == b"FS  " and ssz >= 4:
                                raw_sr = f.read(4)
                                if len(raw_sr) < 4:
                                    break
                                sr = struct.unpack(">I", raw_sr)[0]
                                is_48k = (sr % 48000 == 0) if sr > 0 else False
                                if ssz > 4:
                                    f.seek(ssz - 4, os.SEEK_CUR)
                            elif sid == b"CMPR" and ssz >= 4:
                                cmpr = f.read(4)
                                if len(cmpr) < 4:
                                    break
                                is_dst = (cmpr == b"DST ")
                                if ssz > 4:
                                    f.seek(ssz - 4, os.SEEK_CUR)
                            else:
                                f.seek(ssz + (ssz & 1), os.SEEK_CUR)
                    break
                f.seek(csz + (csz & 1), os.SEEK_CUR)
            return is_48k, is_dst
    except OSError:
        if raise_io:
            raise
    except (struct.error, ValueError):
        pass
    finally:
        if f is not None:
            try:
                f.close()
            except Exception:
                pass
    return False, False

# Exact ITU-R BS.1770-4 / FFmpeg f_ebur128.c bilinear K-weighting at arbitrary sample rate fs
def _build_lufs_filter_complex(fs: int, first: str = "") -> str:
    use_native = (fs >= 48000 and fs % 10 == 0)
    k_fs = fs if use_native else 48000
    f0 = 1681.974450955533
    g_db = 3.999843853973347
    q_p = 0.7071752369554196
    kp = math.tan(math.pi * f0 / k_fs)
    vh = 10.0 ** (g_db / 20.0)
    vb = vh ** 0.4996667741545416
    a0 = 1.0 + kp / q_p + kp * kp
    pb0 = (vh + vb * kp / q_p + kp * kp) / a0
    pb1 = 2.0 * (kp * kp - vh) / a0
    pb2 = (vh - vb * kp / q_p + kp * kp) / a0
    pa1 = 2.0 * (kp * kp - 1.0) / a0
    pa2 = (1.0 - kp / q_p + kp * kp) / a0

    f0_r = 38.13547087602444
    q_r = 0.5003270373238773
    kr = math.tan(math.pi * f0_r / k_fs)
    ar0 = 1.0 + kr / q_r + kr * kr
    ra1 = 2.0 * (kr * kr - 1.0) / ar0
    ra2 = (1.0 - kr / q_r + kr * kr) / ar0

    k1 = f"biquad=b0={pb0:.16g}:b1={pb1:.16g}:b2={pb2:.16g}:a0=1:a1={pa1:.16g}:a2={pa2:.16g}"
    k2 = f"biquad=b0=1:b1=-2:b2=1:a0=1:a1={ra1:.16g}:a2={ra2:.16g}"
    resamp = "" if use_native else "aresample=48000,"
    hop = k_fs // 10
    return (
        f"[0:a]{first}asplit=2[a][b];"
        f"[a]ebur128=peak=true:framelog=verbose[o1];"
        f"[b]{resamp}aformat=sample_fmts=dblp:channel_layouts=stereo,"
        f"{k1},{k2},asetnsamples=n={hop}:p=0,"
        f"astats=metadata=1:reset=1:measure_perchannel=RMS_level:measure_overall=none,"
        f"ametadata=mode=print:file=-[o2]"
    )


def _probe_fd_samplerate(fd: int, fd_input: str, pass_fds: tuple[int, ...], programs: Programs) -> int:
    try:
        r = programs.start(
            [
                "ffprobe", "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=sample_rate", "-of", "default=nw=1:nk=1",
                fd_input,
            ],
            text=True,
            pass_fds=pass_fds,
        )
        try:
            said, _ = r.communicate(timeout=10.0)
        except BaseException:
            r.kill()
            r.communicate()
            raise
        finally:
            programs.finished(r)
        os.lseek(fd, 0, os.SEEK_SET)
        if r.returncode == 0:
            for line in said.splitlines():
                s = line.strip()
                if s.isdigit():
                    sr = int(s)
                    if 8000 <= sr <= 768000:
                        return sr
    except Exception:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
        except OSError:
            pass
    return 0


def is_valid_method_tag(method: object) -> bool:
    if not isinstance(method, str) or not method or len(method) > 64 or not method.isascii():
        return False
    method = method.removesuffix(MIXED)
    if method == "pcm_v2_native":
        return True
    m = _RE_PCM_AR.fullmatch(method)
    if m:
        r = int(m.group(1))
        return 8000 <= r <= 768000
    m = _RE_DSD_PLUS.fullmatch(method)
    if m:
        return int(m.group(2)) in (176400, 192000, 352800, 384000)
    m = _RE_DSD_SOX.fullmatch(method)
    if m:
        r = int(m.group(1))
        return 8000 <= r <= 384000
    m = _RE_DSD_FFMPEG.fullmatch(method)
    if m:
        r = int(m.group(1))
        return 8000 <= r <= 384000
    return False


@dataclass
class MeasureResult:
    ok: bool = False
    track_lufs: float | None = None  # none of a track that was measured, but is silent or shorter than 0.4 s
    track_tp_dbtp: float | None = None
    block_energies: list[float] = field(default_factory=list)
    duration_frames: int = 0
    raw_rate: int = 0
    error: str = ""


def _rms_db_to_power(text: str) -> float:
    s = text.strip().lower()
    if not s or s in ("-inf", "-infinity", "inf", "infinity", "nan"):
        return 0.0
    try:
        val = float(s)
    except ValueError:
        return 0.0
    if not math.isfinite(val) or val <= -200.0 or val > 40.0:
        return 0.0
    return 10.0 ** (val / 10.0)


class _Ebur128StreamParser:
    """Streaming line-by-line parser for exact 64-bit K-weighted 400 ms blocks + ebur128 Summary."""

    def __init__(self) -> None:
        self.in_summary = False
        self.summary_i: float | None = None
        self.summary_tp: float | None = None
        self.ebur_total_frames: int = 0
        self.momentary_energies: list[float] = []
        self.hp_energies: list[float] = []
        self._sub_win: deque[float] = deque(maxlen=4)
        self._in_astats_frame = False
        self._cur_rms1: float | None = None
        self._cur_rms2: float | None = None

    def _flush_astats_frame(self) -> None:
        if not self._in_astats_frame:
            return
        if self._cur_rms1 is not None or self._cur_rms2 is not None:
            e1 = self._cur_rms1 if self._cur_rms1 is not None else 0.0
            e2 = self._cur_rms2 if self._cur_rms2 is not None else 0.0
            self._sub_win.append(e1 + e2)
            if len(self._sub_win) == 4:
                self.hp_energies.append(0.25 * sum(self._sub_win))
        self._in_astats_frame = False
        self._cur_rms1 = None
        self._cur_rms2 = None

    def feed_astats_line(self, line: str) -> None:
        s = line.strip()
        if not s:
            return
        if s.startswith("frame:"):
            self._flush_astats_frame()
            self._in_astats_frame = True
            return
        m = _RE_ASTATS_RMS.match(s)
        if m:
            if not self._in_astats_frame:
                self._in_astats_frame = True
            pwr = _rms_db_to_power(m.group(2))
            if m.group(1) == "1":
                self._cur_rms1 = pwr
            else:
                self._cur_rms2 = pwr

    def feed_line(self, line: str) -> None:
        if "Summary:" in line:
            self.in_summary = True
            return
        if self.in_summary:
            mi = _RE_SUMMARY_I.match(line)
            if mi:
                try:
                    self.summary_i = float(mi.group(1))
                except ValueError:
                    pass
                return
            mt = _RE_SUMMARY_TP.match(line)
            if mt:
                try:
                    self.summary_tp = float(mt.group(1))
                except ValueError:
                    pass
                return
        else:
            mm = _RE_MOMENTARY.search(line)
            if mm:
                self.ebur_total_frames += 1
                try:
                    m_val = float(mm.group(1))
                    if math.isfinite(m_val) and m_val > -120.0:
                        self.momentary_energies.append(10.0 ** ((m_val + 0.691) / 10.0))
                except ValueError:
                    pass

    def finish(self) -> MeasureResult:
        self._flush_astats_frame()
        res = MeasureResult()
        if self.hp_energies:
            blocks = self.hp_energies
            # Drop any partial trailing < 100 ms frame beyond FFmpeg ebur128's complete 400 ms windows
            if self.ebur_total_frames > 0:
                full_blocks = max(0, self.ebur_total_frames - 3)
                if len(blocks) > full_blocks:
                    blocks = blocks[:full_blocks]
            energies = [e for e in blocks if math.isfinite(e) and e > 1e-12]
        else:
            energies = self.momentary_energies

        gated = bs1770_gated_lufs(energies)
        # The meter shows the first value after 0.1 s. In less than that, a track is silent only if all samples are zero.
        measured = self.ebur_total_frames or self._sub_win and not any(self._sub_win)
        if gated is None and self.summary_i == -70.0 and measured:  # as low as the meter goes: nothing in the track counts
            res.ok, res.block_energies, res.duration_frames = True, energies, len(energies)
            return res
        if not energies:
            res.error = f"no_gating_blocks(I={self.summary_i},TP={self.summary_tp})"
            return res
        final_lufs = (
            gated
            if (gated is not None and (self.summary_i is None or abs(gated - self.summary_i) <= 0.35))
            else self.summary_i
        )
        if valid_lufs_pair(final_lufs, self.summary_tp):
            res.ok = True
            res.track_lufs = float(final_lufs)  # type: ignore[arg-type]
            res.track_tp_dbtp = float(self.summary_tp)  # type: ignore[arg-type]
            res.block_energies = energies
            res.duration_frames = len(energies)
        else:
            res.error = f"unavailable(I={self.summary_i},TP={self.summary_tp})"
        return res


def _consume_lines(stream, callback) -> None:
    buf = b""
    try:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            buf += chunk
            while True:
                idx = buf.find(b"\n")
                if idx < 0:
                    break
                line = buf[:idx].decode("utf-8", errors="replace")
                buf = buf[idx + 1 :]
                callback(line)
        if buf:
            callback(buf.decode("utf-8", errors="replace"))
    finally:
        try:
            stream.close()
        except Exception:
            pass


def _run_piped_measure(
    dec_cmd: list[str],
    ff_cmd: list[str],
    timeout_sec: float,
    *,
    pass_fds: tuple[int, ...] = (),
    programs: Programs | None = None,
) -> tuple[int, int, MeasureResult]:
    programs = programs or Programs()
    p1 = programs.start(dec_cmd, pass_fds=pass_fds)
    p2: subprocess.Popen | None = None
    parser = _Ebur128StreamParser()
    unread: list[str] = []
    try:
        assert p1.stdout is not None
        p2 = programs.start(ff_cmd, stdin=p1.stdout)
        p1.stdout.close()

        t1 = threading.Thread(target=_consume_lines, args=(p1.stderr, lambda line: unread.extend(_RE_READ_ERROR.findall(line))), daemon=True)
        t2 = threading.Thread(target=_consume_lines, args=(p2.stderr, parser.feed_line), daemon=True)
        t3 = threading.Thread(target=_consume_lines, args=(p2.stdout, parser.feed_astats_line), daemon=True)
        t1.start()
        t2.start()
        t3.start()

        try:
            rc2 = p2.wait(timeout=timeout_sec)
            rc1 = p1.wait(timeout=max(5.0, min(30.0, timeout_sec)))
        except subprocess.TimeoutExpired:
            for pr in (p1, p2):
                if pr is not None and pr.poll() is None:
                    try:
                        pr.kill()
                    except OSError:
                        pass
            for pr in (p1, p2):
                if pr is not None:
                    try:
                        pr.wait(timeout=3)
                    except Exception:
                        pass
            t1.join(timeout=2)
            t2.join(timeout=2)
            t3.join(timeout=2)
            return -1, -1, MeasureResult(ok=False, error="timeout")

        t1.join(timeout=5)
        t2.join(timeout=5)
        t3.join(timeout=5)
        if unread:  # a share that failed in the middle: FFmpeg reports success with the part that it got
            return rc1, rc2, MeasureResult(ok=False, error="worker_io_error")
        return rc1, rc2, parser.finish()
    except Exception:
        for pr in (p1, p2):
            if pr is not None and pr.poll() is None:
                try:
                    pr.kill()
                    pr.wait(timeout=3)
                except Exception:
                    pass
        raise
    finally:
        programs.finished(p1, p2)


def _build_lufs_ff_cmd(ffmpeg_bin: str, in_args: list[str], fs: int, first: str = "") -> list[str]:
    return [
        ffmpeg_bin, "-nostdin", "-hide_banner", "-nostats", "-loglevel", "verbose",
        *in_args,
        "-filter_complex", _build_lufs_filter_complex(fs, first),
        "-map", "[o1]", "-f", "null", "-",
        "-map", "[o2]", "-f", "null", "-",
    ]


def measure_file_lufs(
    file_path: str,
    method: str,
    *,
    ffmpeg_bin: str = "ffmpeg",
    dsd_plus_bin: str = DEFAULT_DSD_PLUS,
    sox_dsd_bin: str = DEFAULT_SOX_DSD,
    timeout_sec: float = 180.0,
    source_fd: int | None = None,
    expected_ident: tuple[int, int, int, int] | None = None,
    programs: Programs | None = None,
) -> MeasureResult:
    """Measure one local audio file strictly via an open O_NOFOLLOW regular-file FD after playback decode."""
    if not file_path:
        return MeasureResult(ok=False, error="not_a_regular_file")
    if not is_valid_method_tag(method):
        return MeasureResult(ok=False, error=f"unsupported_method:{method}")
    programs = programs or Programs()

    def _ident_matches(st_obj: os.stat_result) -> bool:
        if expected_ident is None:
            return True
        return (
            int(st_obj.st_dev),
            int(st_obj.st_ino),
            int(st_obj.st_size),
            int(st_obj.st_mtime_ns),
        ) == expected_ident

    owned_fd: int | None = None
    fd = source_fd
    try:
        if fd is None:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            try:
                owned_fd = os.open(file_path, flags)
            except OSError:
                return MeasureResult(ok=False, error="not_a_regular_file")
            fd = owned_fd
        try:
            fst = os.fstat(fd)
            if not stat.S_ISREG(fst.st_mode) or fst.st_size <= 0:
                return MeasureResult(ok=False, error="not_a_regular_file")
            if not _ident_matches(fst):
                return MeasureResult(ok=False, error="file_changed_during_scan")
            os.lseek(fd, 0, os.SEEK_SET)
        except OSError:
            return MeasureResult(ok=False, error="fd_stat_error")

        timeout_sec = max(timeout_sec, min(3600.0, fst.st_size / 5e5))  # hours-long files need more than the usual limit

        fd_input = f"/proc/self/fd/{fd}" if os.path.isdir("/proc/self/fd") else file_path
        pass_fds = (fd,) if fd_input.startswith("/proc/self/fd/") else ()
        if expected_ident is not None and pass_fds:
            try:
                pst = os.stat(fd_input)
                if not stat.S_ISREG(pst.st_mode) or not _ident_matches(pst):
                    return MeasureResult(ok=False, error="file_changed_during_scan")
            except OSError:
                return MeasureResult(ok=False, error="file_changed_during_scan")
        ext = os.path.splitext(file_path)[1].lower()
        try:
            mixed = method.endswith(MIXED) and count(file_path) > 2  # two channels are played as they are, also beside a mix
        except OSError:
            return MeasureResult(ok=False, error="worker_io_error")
        method = method.removesuffix(MIXED)
        samples = "f32le" if mixed else "s32le"  # the sum may be above full scale

        if method == "pcm_v2_native" or _RE_PCM_AR.fullmatch(method):
            m_ar = _RE_PCM_AR.fullmatch(method)
            probed_sr = _probe_fd_samplerate(fd, fd_input, pass_fds, programs)
            if probed_sr <= 0:
                return MeasureResult(ok=False, error="probe_rate_failed")
            meas_fs = int(m_ar.group(1)) if m_ar else probed_sr
            given = read_part(fd_input, probed_sr, "", "")[0] if mixed else ["-i", fd_input]
            dec_cmd = [ffmpeg_bin, "-nostdin", "-v", "error", *given, "-map", "0:a:0", *(["-af", mix()] if mixed else [])]
            if m_ar:
                dec_cmd.extend(["-ar", m_ar.group(1)])
            dec_cmd.extend(["-ac", "2", "-c:a", f"pcm_{samples}", "-f", "nut", "-"])
            ff_cmd = _build_lufs_ff_cmd(ffmpeg_bin, ["-f", "nut", "-i", "-"], meas_fs)
            try:
                rc1, rc2, mres = _run_piped_measure(dec_cmd, ff_cmd, timeout_sec, pass_fds=pass_fds, programs=programs)
            except OSError as exc:
                return MeasureResult(ok=False, error=f"ffmpeg_exec:{exc}")
            if not mres.ok and mres.error in ("timeout", "worker_io_error"):
                return mres
            if rc1 != 0 or rc2 != 0:
                return MeasureResult(ok=False, error=f"pcm_rc_{rc1}_{rc2}")
            mres.raw_rate = probed_sr
            return mres

        m_dp = _RE_DSD_PLUS.fullmatch(method)
        m_sx = _RE_DSD_SOX.fullmatch(method)
        if m_dp or m_sx and mixed:  # of more than two channels, dsd-plus does the work of sox-dsd too
            if m_dp:
                mode, rate = m_dp.group(1), m_dp.group(2)
                then, out_rate = "", rate
            else:
                mode, out_rate = "dsd-50k", m_sx.group(1)
                family = 192000 if _probe_dsd_family_and_dst(file_path, source_fd=fd)[0] else 176400
                rate = out_rate if int(out_rate) >= 176400 else str(family)
                then = "volume=-6dB," + (f"aresample={out_rate}:resampler=soxr:precision=28," if rate != out_rate else "")
            dp_st = probe_binary_state(dsd_plus_bin)
            if dp_st == "io_error":
                return MeasureResult(ok=False, error="dsd_plus_stat_error")
            if dp_st != "present":
                return MeasureResult(ok=False, error="dsd_plus_missing")
            dec_cmd = [dsd_plus_bin, fd_input, "--mode", mode, "--rate", rate, *(dsd_plus_options("mix") if mixed else [])]
            ff_cmd = _build_lufs_ff_cmd(ffmpeg_bin, ["-f", samples, "-ac", "2", "-ar", rate, "-i", "-"], int(out_rate), then)
            try:
                rc1, rc2, mres = _run_piped_measure(dec_cmd, ff_cmd, timeout_sec, pass_fds=pass_fds, programs=programs)
            except OSError as exc:
                return MeasureResult(ok=False, error=f"dsd_plus_exec:{exc}")
            if not mres.ok and mres.error in ("timeout", "worker_io_error"):
                return mres
            if rc1 != 0 or rc2 != 0:
                return MeasureResult(ok=False, error=f"dsd_plus_rc_{rc1}_{rc2}")
            return mres

        if m_sx:
            rate = m_sx.group(1)
            sx_st = probe_binary_state(sox_dsd_bin)
            if sx_st == "io_error":
                return MeasureResult(ok=False, error="sox_dsd_stat_error")
            if sx_st != "present":
                return MeasureResult(ok=False, error="sox_dsd_missing")
            in_fmt_args = ["-t", "dff" if ext == ".dff" else "dsf", fd_input] if pass_fds else [fd_input]
            dec_cmd = [
                sox_dsd_bin, "-q", *in_fmt_args,
                "-t", "raw", "-e", "signed-integer", "-b", "32", "-c", "2", "-L", "-",
                "gain", "-6.0", "rate", "-v", "-s", rate,
            ]
            ff_cmd = _build_lufs_ff_cmd(ffmpeg_bin, ["-f", "s32le", "-ac", "2", "-ar", rate, "-i", "-"], int(rate))
            try:
                rc1, rc2, mres = _run_piped_measure(dec_cmd, ff_cmd, timeout_sec, pass_fds=pass_fds, programs=programs)
            except OSError as exc:
                return MeasureResult(ok=False, error=f"dsd_sox_exec:{exc}")
            if not mres.ok and mres.error in ("timeout", "worker_io_error"):
                return mres
            if rc1 != 0 or rc2 != 0:
                return MeasureResult(ok=False, error=f"dsd_sox_rc_{rc1}_{rc2}")
            return mres

        m_ff = _RE_DSD_FFMPEG.fullmatch(method)
        if m_ff:
            rate = m_ff.group(1)
            dec_cmd = [
                ffmpeg_bin, "-nostdin", "-v", "error", "-i", fd_input, "-map", "0:a:0",
                "-af", (mix(is_dsd=True) + "," if mixed else "") + "volume=-6dB", "-ar", rate, "-ac", "2", "-c:a", f"pcm_{samples}", "-f", "nut", "-",
            ]
            ff_cmd = _build_lufs_ff_cmd(ffmpeg_bin, ["-f", "nut", "-i", "-"], int(rate))
            try:
                rc1, rc2, mres = _run_piped_measure(dec_cmd, ff_cmd, timeout_sec, pass_fds=pass_fds, programs=programs)
            except OSError as exc:
                return MeasureResult(ok=False, error=f"ffmpeg_dsd_exec:{exc}")
            if not mres.ok and mres.error in ("timeout", "worker_io_error"):
                return mres
            if rc1 != 0 or rc2 != 0:
                return MeasureResult(ok=False, error=f"ffmpeg_dsd_rc_{rc1}_{rc2}")
            return mres

        return MeasureResult(ok=False, error=f"unsupported_method:{method}")
    finally:
        if owned_fd is not None:
            try:
                os.close(owned_fd)
            except OSError:
                pass
