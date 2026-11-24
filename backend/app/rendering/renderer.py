"""Render orchestrator: plan -> encode pieces (checkpointed, bounded parallel) -> mux -> validate."""
from __future__ import annotations

import logging
import shutil
import threading
from collections.abc import Callable
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from pathlib import Path

from app.core.ffmpeg import NVENCError, run_ffmpeg
from app.rendering.encoder import EncodeSettings, mux_command, piece_command, source_audio_command
from app.rendering.planner import RenderPlan, plan_render
from app.rendering.validate import validate_output

log = logging.getLogger(__name__)


class RenderCancelled(RuntimeError):
    pass


@dataclass
class RenderInputs:
    doc: dict
    video_paths: dict[str, Path]  # media_id -> file used as source (original or proxy)
    has_audio: dict[str, bool]
    durations: dict[str, float]
    music_path: Path | None
    settings: EncodeSettings
    framing: dict[str, dict] | None = None  # media_id -> subject track (AI auto reframe)


@dataclass
class RenderResult:
    output: Path
    probe: dict
    encoder: str
    pieces: int
    reused_pieces: int


def _piece_ok(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 1024


def render_timeline(
    inp: RenderInputs,
    work_dir: Path,
    out_path: Path,
    *,
    checkpoint: dict | None = None,
    save_checkpoint: Callable[[dict], None] | None = None,
    progress: Callable[[float, str], None] | None = None,
    on_pid: Callable[[int], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    parallel: int = 2,
) -> RenderResult:
    work_dir.mkdir(parents=True, exist_ok=True)
    pieces_dir = work_dir / "pieces"
    pieces_dir.mkdir(exist_ok=True)
    doc = inp.doc
    s = inp.settings
    plan: RenderPlan = plan_render(doc, s.fps, inp.durations, inp.framing)
    cp = dict(checkpoint or {})
    lock = threading.Lock()
    mix = float((doc.get("audio") or {}).get("source_audio_mix") or 0.0)
    total_work = plan.total_frames * (1.15 if mix > 0 else 1.0) + plan.total_frames * 0.1
    done_frames = 0.0

    def report(msg: str) -> None:
        if progress:
            progress(min(0.99, done_frames / total_work), msg)

    def check_cancel() -> None:
        if cancelled and cancelled():
            raise RenderCancelled("Render cancelled")

    def encode_all(settings: EncodeSettings) -> tuple[list[Path], int]:
        nonlocal done_frames
        sig = settings.signature()
        files: list[Path] = []
        todo = []
        reused = 0
        done_map: dict[str, str] = dict(cp.get("pieces") or {})
        for p in plan.pieces:
            key = p.key(sig)
            f = pieces_dir / f"{p.index:05d}_{key}.mp4"
            files.append(f)
            if done_map.get(str(p.index)) == key and _piece_ok(f):
                reused += 1
                done_frames += p.frames
            else:
                todo.append((p, f, key))
        report(f"Encoding {len(todo)} pieces ({reused} reused)")

        def work(p, f, key):  # type: ignore[no-untyped-def]
            nonlocal done_frames
            check_cancel()
            tmp = f.with_suffix(".part.mp4")
            run_ffmpeg(piece_command(p, inp.video_paths, settings, tmp), timeout=max(300.0, p.frames / s.fps * 120),
                       on_start=on_pid, check_paths=[tmp])
            tmp.replace(f)
            with lock:
                done_map[str(p.index)] = key
                cp["pieces"] = dict(done_map)
                done_frames += p.frames
                if save_checkpoint:
                    save_checkpoint(dict(cp))
            report(f"Encoded piece {p.index + 1}/{len(plan.pieces)}")

        with ThreadPoolExecutor(max_workers=max(1, parallel)) as ex:
            futs = [ex.submit(work, *t) for t in todo]
            finished, _ = wait(futs, return_when=FIRST_EXCEPTION)
            for fu in finished:
                if fu.exception():
                    for other in futs:
                        other.cancel()
                    raise fu.exception()  # type: ignore[misc]
            for fu in futs:
                fu.result()
        return files, reused

    encoder_used = s.encoder
    try:
        files, reused = encode_all(s)
    except NVENCError as e:
        if "nvenc" not in s.encoder:
            raise
        log.warning("NVENC failed (%s) – falling back to CPU encoder", e)
        cpu = "libx265" if s.codec == "h265" else "libx264"
        s = replace(s, encoder=cpu)
        encoder_used = cpu
        cp["pieces"] = {}
        done_frames = 0.0
        files, reused = encode_all(s)

    check_cancel()
    # source audio (only when mixing clip sound)
    src_audio = None
    if mix > 0:
        report("Extracting clip audio")
        adir = work_dir / "audio"
        adir.mkdir(exist_ok=True)
        clips = doc["tracks"][0]["clips"]
        wavs = []
        for i, c in enumerate(clips):
            start_f, n = plan.clip_frames[i]
            if n <= 0:
                continue
            w = adir / f"{i:05d}.wav"
            path = inp.video_paths[c["media_id"]] if inp.has_audio.get(c["media_id"]) else None
            run_ffmpeg(source_audio_command(path, float(c["src_in"]), float(c.get("speed", 1.0)), n / s.fps, w),
                       timeout=300, on_start=on_pid, check_paths=[w])
            wavs.append(w)
            done_frames += n * 0.15
            report("Extracting clip audio")
        lst = adir / "list.txt"
        lst.write_text("".join(f"file '{w.resolve()}'\n" for w in wavs))
        src_audio = adir / "source.wav"
        run_ffmpeg(["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(src_audio)], timeout=600,
                   on_start=on_pid, check_paths=[src_audio])

    check_cancel()
    report("Muxing audio and video")
    vlist = work_dir / "video_list.txt"
    vlist.write_text("ffconcat version 1.0\n" + "".join(
        f"file '{f.resolve()}'\nduration {p.frames / s.fps:.6f}\n" for f, p in zip(files, plan.pieces)))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_path.with_suffix(".part.mp4")
    audio = doc.get("audio") or {}
    run_ffmpeg(
        mux_command(vlist, inp.music_path, src_audio, tmp_out, duration=plan.duration,
                    music_offset=float(audio.get("offset") or 0.0), gain=float(audio.get("gain", 1.0) or 1.0),
                    mix=mix, outro_fade=float(doc.get("outro_fade") or 0.0), loop=bool(audio.get("loop"))),
        timeout=1800, on_start=on_pid, check_paths=[tmp_out],
    )
    probe = validate_output(tmp_out, width=s.width, height=s.height, fps=s.fps, codec=s.codec,
                            frames=plan.total_frames, expect_audio=inp.music_path is not None or src_audio is not None)
    tmp_out.replace(out_path)
    if progress:
        progress(1.0, "Render complete")
    return RenderResult(out_path, probe, encoder_used, len(plan.pieces), reused)


def cleanup_work_dir(work_dir: Path) -> None:
    shutil.rmtree(work_dir, ignore_errors=True)
