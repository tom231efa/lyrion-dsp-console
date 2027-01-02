"""Main orchestration for the Hi-Fi DSP audio transcoding and bit-perfect passthrough pipeline."""

import argparse
from dataclasses import replace
from decimal import Decimal
import math
import os
import subprocess
import time

from . import constants
from .constants import PipelineInterrupted, SignalController, _unblock_child_signals, defer_signals
from .decode_stages import build_decode_and_pre_stages, decoder_cmd, ffmpeg_cmd, loudness_method, read_part
from .dsd_file import needs_new_header
from .dsd_slices import _has_nonzero_slice, _parse_nonneg_decimal, _stream_dff_slice, _stream_dsf_slice
from .dsd_splice import kept_start
from .dsd_stream import _stream_file_interruptible, count_frames, run_stages, terminate_and_reap
from .effect_resolver import build_hyper_sinc_cmd
from .gapless import Neighbour, converted_as, is_worn_record, level_edges, parse_neighbour, plan_join, start_edge_decoders
from .join_ticket import done_path, give_back, level_of, write_level
from .lead_out import note
from .loudness_plan import build_loudness_plan
from .menu_files import names_of
from .output_stages import build_output_stage, compute_brir_wav_sha, frames_per_second
from .probe import _probe_src_channels, probe_audio_meta, probe_audio_meta_with_channels
from .route_context import (
    canonical_mac12,
    canonical_mac_colon,
    copy_finished_preset_telemetry,
    is_hex32,
    make_hex32,
    prune_stale_stream_files,
    stream_telemetry_path,
    write_dsd_speed,
    write_route_sidecar,
)
from .route_plan import (
    VALIDATED_BRIR_RATES as _VALIDATED_BRIR_RATES,
    canonical_in_fmt as _canonical_in_fmt,
    effective_brir_analog_rate as _effective_brir_analog_rate,
    nearest_validated_brir_rate as _nearest_validated_brir_rate,
    unreported_effects,
)
from .settings import Order, Settings
from .validators import normalize_time_seconds, safe_float, safe_int


def main(entry_script: str | None = None) -> int:
    constants.drop_unread_log()
    sigctl = SignalController()
    sigctl.install()
    entry_path = os.path.abspath(entry_script) if entry_script else constants.PIPELINE_ENTRY

    parser = argparse.ArgumentParser()
    parser.add_argument("--client", default="")
    parser.add_argument("--preset", default="")
    parser.add_argument("--player", default="")
    parser.add_argument("--in-fmt", default="flc")
    parser.add_argument("--out-fmt", default="flc")
    parser.add_argument("--in-bits", default="16")
    parser.add_argument("--in-channels", default="2")
    parser.add_argument("--file", required=True)
    parser.add_argument("--start", default="")
    parser.add_argument("--end", default="")
    parser.add_argument("--max-rate", default="0")
    parser.add_argument("--bitrate", default="320")
    parser.add_argument("--route-id", default="")
    parser.add_argument("--stream-id", default="")
    parser.add_argument("--prev-track", default="")
    parser.add_argument("--next-track", default="")
    parser.add_argument("--prev-stream", default="")
    parser.add_argument("--prev-gain", default="0")
    parser.add_argument("--join-ticket", default="")
    parser.add_argument("--cue-seek", action="store_true")
    parser.add_argument("--player-buffer", default="0")
    parser.add_argument("--internal-slice-dsd", default="", choices=("", "dsf", "dff"))
    args = parser.parse_args()

    start_sec = normalize_time_seconds(args.start)
    end_sec = normalize_time_seconds(args.end)
    if start_sec and _parse_nonneg_decimal(start_sec) is None:
        constants.tell(f"invalid --start time: {args.start!r}")
        return 1
    if end_sec:
        end_d_chk = _parse_nonneg_decimal(end_sec)
        if end_d_chk is None:
            constants.tell(f"invalid --end time: {args.end!r}")
            return 1
        start_d_chk = _parse_nonneg_decimal(start_sec) or Decimal(0)
        if end_d_chk <= start_d_chk:
            constants.tell(f"empty/invalid time range --start={args.start!r} --end={args.end!r}")
            return 1
    elif start_sec:
        st_zero_chk = _parse_nonneg_decimal(start_sec)
        if st_zero_chk is not None and st_zero_chk == 0:
            start_sec = ""
    if args.internal_slice_dsd:
        try:
            ok = (
                _stream_dsf_slice(args.file, start_sec, end_sec, sigctl)
                if args.internal_slice_dsd == "dsf"
                else _stream_dff_slice(args.file, start_sec, end_sec, sigctl)
            )
            return 0 if ok else 1
        except PipelineInterrupted:
            os._exit(0)

    cli_max_rate = safe_int(args.max_rate, 0, 0, 1536000)
    if cli_max_rate < 8000:
        cli_max_rate = 0
    in_bits = safe_int(args.in_bits, 16, 8, 32)
    in_channels = safe_int(args.in_channels, 2, 1, 8)

    procs: list[subprocess.Popen] = []
    helpers: list[subprocess.Popen] = []
    temp_files: list[str] = []
    dsf_file = None
    ticket, ended_well = "", False
    mac12 = canonical_mac12(args.client)
    mac_colon = canonical_mac_colon(args.client)
    route_id = args.route_id if is_hex32(args.route_id) else ""
    stream_id = args.stream_id if is_hex32(args.stream_id) else make_hex32()
    started_mono_ms = int(time.monotonic() * 1000)
    started_wall_ms = int(time.time() * 1000)
    sidecar_doc: dict | None = None
    active_tel_path = ""
    active_preset_id = ""

    def _publish_sidecar(kind: str, state: str, **extra) -> None:
        nonlocal sidecar_doc
        if not mac12:
            return
        if state == "finished" and sigctl.output_closed:
            state = "interrupted"
        doc = {
            "schema": 1,
            "route_id": route_id,
            "stream_id": stream_id,
            "client_mac": mac_colon,
            "client_mac12": mac12,
            "preset_id": active_preset_id,
            "kind": kind,
            "state": state,
            "started_mono_ms": started_mono_ms,
            "started_wall_ms": started_wall_ms,
            "updated_mono_ms": int(time.monotonic() * 1000),
            "updated_wall_ms": int(time.time() * 1000),
        }
        if sidecar_doc:
            merged = dict(sidecar_doc)
            merged.update(doc)
            doc = merged
        doc.update(extra)
        sidecar_doc = doc
        write_route_sidecar(mac12, stream_id, doc)

    try:
        sigctl.check()
        in_fmt = args.in_fmt.lower()
        out_fmt = args.out_fmt.lower()
        settings = Settings.read(Order(args.client, args.preset, args.player, out_fmt, in_bits, cli_max_rate))
        active_preset_id = preset_id = settings.preset_id
        player_max_rate = settings.player_max_rate
        file_path = args.file

        _publish_sidecar("starting", "starting", in_fmt=in_fmt, out_fmt=out_fmt)

        if out_fmt not in ("flc", "wav", "pcm", "dsf", "mp3"):
            _publish_sidecar("error", "error", error_code="unsupported_out_fmt")
            constants.tell(f"unsupported out-fmt '{out_fmt}'")
            return 1

        (
            raw_rate, has_preemph_tag, is_dst_compressed, detected_fmt,
            total_src_samples, is_big_endian_pcm, meta_ok, probed_channels,
        ) = probe_audio_meta_with_channels(file_path, in_fmt)
        if not meta_ok or raw_rate <= 0:
            _publish_sidecar("error", "error", error_code="probe_failed")
            constants.tell(f"failed to probe valid audio header for '{file_path}'")
            return 1

        is_dsd_input = (detected_fmt in ("dsf", "dff")) or (in_fmt in ("dsf", "dff")) or (raw_rate >= 2822400)
        fx = settings.effects_for(raw_rate, has_preemph_tag, is_dsd_input)
        src_channels = probed_channels
        if "declip_restore" in fx.on and not is_dsd_input and src_channels <= 0:
            src_channels = _probe_src_channels(file_path)
        plan = settings.plan(fx, raw_rate, detected_fmt, is_dst_compressed, src_channels, file_path, in_fmt)

        takes = 2 if out_fmt == "mp3" else settings.player_channels  # a limited bit rate makes every track one of two channels
        if takes > 2:
            from . import discrete  # which the players of most people never need

            about = raw_rate, has_preemph_tag, is_dst_compressed, detected_fmt, total_src_samples, is_big_endian_pcm, meta_ok, probed_channels
            track = discrete.Track.at(Neighbour(file_path, start_sec, end_sec), about)
            channels = discrete.channels_out(fx, track.channels, takes) if out_fmt == "flc" else 0
            args.next_track = discrete.next_alike(args.next_track, fx, takes, channels)
            if channels:
                return discrete.play(
                    track, fx, plan, settings, channels, args,
                    entry_path=entry_path,
                    ids={"route_id": route_id, "stream_id": stream_id, "client_mac12": mac12, "telemetry_path": stream_telemetry_path(mac12, stream_id, preset_id)},
                    sigctl=sigctl, procs=procs, helpers=helpers, publish=_publish_sidecar,
                )

        # Pure-headroom FLAC (abs(headroom_db) > 1e-6) must NOT bypass hyper-sinc, nor may more channels than the player puts out
        plain = not plan.is_dsd_input and not plan.has_effective_pcm_fx and not plan.has_headroom and out_fmt == "flc"
        plain_flac = plain and not plan.surround
        prev = parse_neighbour(args.prev_track)
        if plain_flac and not prev:
            needs_downsample = (raw_rate > 655350) or (player_max_rate > 0 and raw_rate > plan.rate_cap)
            if detected_fmt == "flc" and not start_sec and not end_sec and not needs_downsample:
                _publish_sidecar(
                    "pipe_copy_flac", "running",
                    in_fmt=plan.canon_in_fmt, out_fmt="flc",
                    raw_rate=raw_rate, dec_rate=raw_rate, out_rate=raw_rate, out_bits=in_bits,
                )
                _stream_file_interruptible(file_path, sigctl)
                _publish_sidecar("pipe_copy_flac", "finished")
                return 0
            _publish_sidecar(
                "transcode_external", "running",
                in_fmt=plan.canon_in_fmt, out_fmt="flc",
                raw_rate=raw_rate, dec_rate=raw_rate,
                out_rate=(plan.rate_cap if needs_downsample else raw_rate), out_bits=in_bits,
            )
            cmd = ffmpeg_cmd(*read_part(file_path, raw_rate, start_sec, end_sec), [
                *(["-ar", str(plan.rate_cap)] if needs_downsample else []),
                "-c:a", "flac", "-compression_level", "0", "-f", "flac", "-",
            ])
            rc = run_stages([cmd], procs, sigctl)
            _publish_sidecar("transcode_external", "finished" if rc == 0 else "error")
            return rc

        if (
            plan.is_dsd_input and detected_fmt in ("dsf", "dff") and not is_dst_compressed
            and total_src_samples > 0 and _has_nonzero_slice(start_sec, end_sec)
        ):
            st_d = _parse_nonneg_decimal(start_sec) or Decimal(0)
            if int((st_d * Decimal(raw_rate)).to_integral_value()) >= total_src_samples:
                _publish_sidecar("error", "error", error_code="dsd_seek_past_end")
                constants.tell("DSD seek start is at or past end of track")
                return 1

        if (
            plan.is_dsd_input and detected_fmt == "dsf" and out_fmt == "dsf"
            and not plan.has_effective_pcm_fx and not plan.dsd_plus_active
            and not plan.has_headroom and not plan.surround
            and (player_max_rate <= 0 or raw_rate <= player_max_rate * 32)
        ):
            is_slice = _has_nonzero_slice(start_sec, end_sec) or needs_new_header(file_path)
            dsf_kind = "slice_dsf" if is_slice else "pipe_copy_dsf"
            _publish_sidecar(
                dsf_kind, "running",
                in_fmt="dsf", out_fmt="dsf",
                raw_rate=raw_rate, dec_rate=raw_rate, out_rate=raw_rate, dsd_out_rate=raw_rate, out_bits=1,
            )
            if is_slice:
                if _stream_dsf_slice(file_path, start_sec, end_sec, sigctl):
                    _publish_sidecar(dsf_kind, "finished")
                    return 0
                _publish_sidecar(dsf_kind, "error", error_code="dsf_slice_failed")
                constants.tell("DSF seek/CUE range invalid or past end of track")
                return 1
            _stream_file_interruptible(file_path, sigctl)
            _publish_sidecar(dsf_kind, "finished")
            return 0

        held = safe_int(args.player_buffer, 0, 0, 1 << 40) / 8 / (frames_per_second(fx, plan, out_fmt, player_max_rate) or math.inf)
        join = plan_join(
            fx, plan,
            own=Neighbour(file_path, start_sec, end_sec),
            prev=prev,
            # A plain track only takes over the previous end. The next track can bypass again.
            next_=None if plain_flac else parse_neighbour(args.next_track),
            raw_rate=raw_rate,
            has_preemph_tag=has_preemph_tag,
            is_dst_compressed=is_dst_compressed,
            src_channels=src_channels,
            total_samples=total_src_samples,
            ticket_id=args.join_ticket,
            fixed_length=out_fmt == "dsf",
            player_sec=held or math.inf,
            plain=plain,
            route=settings.route,
        )
        ticket = join.ticket
        lookup = {
            "out_fmt": out_fmt,
            "player_max_rate": player_max_rate,
            "headroom_db": plan.effective_headroom_db,
            "decode_method": loudness_method(fx, plan, raw_rate, is_dst_compressed),
        }
        loudness_cli, lufs_meta = build_loudness_plan(fx, plan, file_path=file_path, end_sec=end_sec, **lookup)
        level_db = level_edges(
            join, fx, plan, loudness_cli,
            prev_level_db=level_of(args.prev_stream), prev_gain_db=safe_float(args.prev_gain, 0.0, -60.0, 60.0), **lookup,
        )
        if ticket and not write_level(ticket, level_db):
            # Never leave the end to another conversion if it would have to guess the level.
            give_back(ticket)
            ticket = join.ticket = ""
            join.next = None
            join.lead_out_cmd.clear()
            join.next_path = ""

        stages = build_decode_and_pre_stages(
            fx, plan,
            entry_path=entry_path,
            file_path=file_path,
            detected_fmt=detected_fmt,
            is_dst_compressed=is_dst_compressed,
            raw_rate=raw_rate,
            start_sec=start_sec,
            end_sec=end_sec,
            sigctl=sigctl,
            prev_path=join.prev_path,
            next_path=join.next_path,
            channels=src_channels,
            on_both_sides=plain_flac and src_channels == 1,
        )

        out_plan = build_output_stage(
            fx, plan,
            file_path=file_path,
            out_fmt=out_fmt,
            in_fmt=in_fmt,
            detected_fmt=detected_fmt,
            in_bits=in_bits,
            in_channels=in_channels,
            is_big_endian_pcm=is_big_endian_pcm,
            player_max_rate=player_max_rate,
            raw_rate=raw_rate,
            total_src_samples=total_src_samples,
            start_sec=start_sec,
            end_sec=end_sec,
            temp_files=temp_files,
            joined_prev=join.prev is not None,
            prev_short=join.prev_short,
            joined_next=join.next is not None,
            mp3_kbps=safe_int(args.bitrate, 320, 32, 320),
        )
        if out_plan.error_code:
            _publish_sidecar("error", "error", error_code=out_plan.error_code)
            constants.tell(out_plan.error_msg)
            return 1
        if out_fmt == "dsf" and not out_plan.engine_dsd and not os.path.exists(constants.SOX_DSD):
            _publish_sidecar("error", "error", error_code="sox_dsd_missing")
            constants.tell("out-fmt 'dsf' requires sox-dsd binary")
            return 1

        active_tel_path = stream_telemetry_path(mac12, stream_id, preset_id)
        engine_tel_path = active_tel_path
        tel_parent = os.path.dirname(os.path.abspath(active_tel_path)) if active_tel_path else ""
        tel_dir_writable = bool(tel_parent and os.path.isdir(tel_parent) and os.access(tel_parent, os.W_OK))
        if out_plan.patch_dsf_bits and (not mac12 or not tel_dir_writable):
            import tempfile  # slow to load, and seldom needed

            with defer_signals():
                tf_tel = tempfile.NamedTemporaryFile(prefix="hifi_dsf_tel_", suffix=".json", delete=False)
                engine_tel_path = tf_tel.name
                tf_tel.close()
                temp_files.append(engine_tel_path)

        stages.append(
            build_hyper_sinc_cmd(
                fx, preset_id, plan.dec_rate, plan.out_rate, plan.ratio, plan.out_bits, out_fmt, plan.effective_headroom_db,
                loudness_cli=loudness_cli,
                route_id=route_id,
                stream_id=stream_id,
                client_mac12=mac12,
                telemetry_path=engine_tel_path,
                in_f32=plan.use_f32_input and not fx.pre_stages_spec,
                force_proof=plan.force_proof,
                in_layout=plan.in_layout,
                in_peak=plan.in_peak,
            )
        )
        kind = raw_rate, detected_fmt, has_preemph_tag, is_dst_compressed, probed_channels
        noted = note(settings, file_path, kind) if ticket and not join.claimed else ""
        edge_options, engine_fds, decoder_fds = start_edge_decoders(join, helpers, noted)
        edge_options += converted_as(join, fx, plan, out_fmt, loudness_cli)
        # A CUE boundary is continuous unless LMS explicitly identified a seek within that track.
        if start_sec and (not end_sec or args.cue_seek) and not join.prev:
            edge_options.append("--soft-start")
        dsf_before = b""
        if out_plan.dsf_edge_bits[0]:
            dsf_before = kept_start(done_path(args.prev_stream), out_plan.final_dsd_rate)
        if out_plan.edge_frames:
            edge_options += ["--edge-frames", str(out_plan.edge_frames)]
        edge_options += out_plan.engine_dsd  # not in build_hyper_sinc_cmd, by which joins compare the sound of the engine
        stages[-1].extend(edge_options)
        stage_fds = {len(stages) - 1: engine_fds, 0: decoder_fds}
        if out_plan.stage_cmd:
            stages.append(out_plan.stage_cmd)
        dsf_bits = out_plan.patch_dsf_bits
        if callable(dsf_bits):  # the header is waiting for how much there is to decode, which takes little time
            as_long = replace(plan, declip_active=False) if plan.dec_rate == raw_rate else plan
            command = stages[0] if plan.is_dsd_input else decoder_cmd(
                fx, as_long, file_path, raw_rate, start_sec=start_sec, end_sec=end_sec, channels=src_channels)
            with defer_signals():
                counted = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, preexec_fn=_unblock_child_signals)
                helpers.append(counted)
            dsf_bits = lambda: out_plan.patch_dsf_bits(count_frames(counted, sigctl, channels=len(plan.in_layout) or 2))

        brir_wav_file, brir_wav_sha = compute_brir_wav_sha(fx)
        _publish_sidecar(
            "hyper", "running",
            in_fmt=plan.canon_in_fmt,
            out_fmt=out_fmt,
            raw_rate=raw_rate,
            dec_rate=plan.dec_rate,
            measured_rate=plan.measured_rate,
            engine_out_rate=plan.out_rate,
            engine_out_bits=plan.out_bits,
            out_rate=out_plan.final_wire_rate,
            dsd_out_rate=out_plan.final_dsd_rate,
            out_bits=out_plan.final_wire_bits,
            ratio=plan.ratio,
            headroom_db=plan.effective_headroom_db,
            telemetry_file=os.path.basename(active_tel_path),
            brir_wav_file=brir_wav_file,
            brir_wav_sha=brir_wav_sha,
            dsd_modulator=out_plan.dsd_modulator,
            declip_active=plan.declip_active,
            declip_bypass_reason=plan.declip_bypass_reason,
            unreported_effects=unreported_effects(fx, plan),
            filter_names=names_of(fx.up_style) if fx.up_style else {},
            modulator_names=names_of(fx.modulator_file) if out_plan.engine_dsd and fx.modulator_file else {},
            **({"source_channels": src_channels, "surround": plan.surround} if plan.surround else {}),
            **lufs_meta,
        )
        # The last stage needs to seek in the output, the engine in its standard output. With procfs, both processes can reopen the
        # unlinked file; even SIGKILL then leaves no partial track behind.
        path = out_plan.seekable_dsf_tmp
        if path:
            dsf_file = open(path, "r+b")
        if path and os.path.isdir("/proc/self/fd"):
            os.unlink(path)
            temp_files.remove(path)
            out_plan.seekable_dsf_tmp = f"/proc/self/fd/{dsf_file.fileno()}"
            if not out_plan.engine_dsd:
                writer_fd = os.dup(dsf_file.fileno())
                stage_fds[len(stages) - 1] = (writer_fd,)
                stages[-1][stages[-1].index(path)] = f"/proc/self/fd/{writer_fd}"
        rc = run_stages(
            stages, procs, sigctl,
            patch_dsf_bits=dsf_bits,
            seekable_dsf_tmp=out_plan.seekable_dsf_tmp,
            last_out=dsf_file if out_plan.engine_dsd else None,
            expected_dsd_rate=out_plan.final_dsd_rate,
            telemetry_path=engine_tel_path,
            expected_stream_id=stream_id,
            engine_out_rate=plan.out_rate,
            stage_fds=stage_fds,
            dsf_edge_bits=out_plan.dsf_edge_bits,
            dsf_before=dsf_before,
            dsf_hiss=is_worn_record(fx),
            dsf_keep=ticket + ".done" if ticket and join.claimed else "",
            tell_dsd_speed=None if out_plan.engine_dsd else lambda speed: write_dsd_speed(mac12, stream_id, speed),
        )
        ended_well = rc == 0 and not sigctl.output_closed and not sigctl.interrupted_sig
        _publish_sidecar("hyper", "finished" if rc == 0 else "error")
        if ended_well and engine_tel_path:
            copy_finished_preset_telemetry(engine_tel_path, preset_id)
        return rc

    except OSError as exc:
        if sidecar_doc:
            _publish_sidecar(sidecar_doc.get("kind", "error"), "error")
        constants.tell(f"playback failed: {exc}")
        return 1
    except ValueError as exc:
        if sidecar_doc:
            _publish_sidecar(sidecar_doc.get("kind", "error"), "error")
        constants.tell(f"invalid DSP configuration: {exc}")
        return 2
    except PipelineInterrupted:
        if sidecar_doc:
            _publish_sidecar(sidecar_doc.get("kind", "hyper"), "interrupted")
        return 0
    finally:
        sigctl.allow_interrupt = False
        with defer_signals():
            terminate_and_reap(procs + helpers)
            if ticket and not ended_well:
                give_back(ticket)
            if dsf_file is not None:
                dsf_file.close()
            for tf in list(temp_files):
                try:
                    os.unlink(tf)
                except OSError:
                    pass
            prune_stale_stream_files()
        if sigctl.interrupted_sig:
            os._exit(0)
