"""Timeline generator: beam search assignment of clip windows to beat slots.

Inputs are plain dicts (audio analysis, per-clip video analysis, optional
existing timeline) so the engine is independent of the DB/API layers.
"""
from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from app.editor import ai, coverage
from app.editor.cut_points import AudioContext, Slot, build_slots, quantize, split_for_count
from app.editor.scoring import Library, Placement, annotate_library, build_library, place_window, static_scores
from app.editor.styles import ALTERNATIVE_VARIANTS, StylePreset, resolve_preset
from app.editor.timeline_ops import SCHEMA_VERSION, normalize

BEAM_WIDTH = 8
EXPAND = 12
RECENT = 4


@dataclass
class Pick:
    slot: Slot | None
    scene_idx: int
    media_idx: int
    media_id: str
    placement: Placement
    score: float
    fixed_clip: dict | None = None


@dataclass
class BeamState:
    score: float = 0.0
    picks: list[Pick] = field(default_factory=list)
    used: dict[int, list[tuple[float, float]]] = field(default_factory=dict)
    use_count: np.ndarray | None = None
    recent_media: list[int] = field(default_factory=list)
    recent_clusters: list[int] = field(default_factory=list)
    last_hist: np.ndarray | None = None

    def child(self) -> BeamState:
        return BeamState(
            score=self.score, picks=list(self.picks), used={k: list(v) for k, v in self.used.items()},
            use_count=None if self.use_count is None else self.use_count.copy(),
            recent_media=list(self.recent_media), recent_clusters=list(self.recent_clusters), last_hist=self.last_hist,
        )

    def record(self, media_idx: int, cluster: int, hist: np.ndarray | None, a: float, b: float,
               twins: list[tuple[int, float, float]] | None = None) -> None:
        self.used.setdefault(media_idx, []).append((a, b))
        for m, x, y in twins or ():  # duplicate footage in other clips counts as used too
            self.used.setdefault(m, []).append((x, y))
        assert self.use_count is not None
        self.use_count[media_idx] += 1
        self.recent_media = (self.recent_media + [media_idx])[-RECENT:]
        self.recent_clusters = (self.recent_clusters + [cluster])[-RECENT:]
        if hist is not None:
            self.last_hist = hist


def _dynamic_scores(lib: Library, st: BeamState, preset: StylePreset) -> np.ndarray:
    assert st.use_count is not None
    n_media = len(lib.media_ids)
    use = st.use_count[lib.media_idx]
    # repetition: per-source usage, scaled by how much footage exists per slot
    pen = preset.w_repetition * 0.45 * use
    # recency of the same source
    for d, m in enumerate(reversed(st.recent_media)):
        w = (RECENT - d) / RECENT
        pen = pen + np.where(lib.media_idx == m, preset.w_repetition * 0.7 * w, 0.0)
    if st.recent_media and n_media > 1:
        pen = pen + np.where(lib.media_idx == st.recent_media[-1], 1.5, 0.0)  # adjacent same source
    # scene variety via visual clusters
    for d, c in enumerate(reversed(st.recent_clusters[-3:])):
        w = (3 - d) / 3
        pen = pen + np.where(lib.cluster == c, preset.w_variety * 0.35 * w, 0.0)
    # continuity: neither identical nor totally jarring compared to previous shot
    bonus = 0.0
    if st.last_hist is not None:
        bc = lib.hist_sqrt @ st.last_hist  # Bhattacharyya coefficient
        dist = 1.0 - bc
        bonus = preset.w_continuity * np.where((dist > 0.08) & (dist < 0.55), 0.15, -0.15 * np.abs(dist - 0.3))
    return bonus - pen


def _fixed_pick(lib: Library, clip: dict) -> Pick:
    media_idx = lib.media_ids.index(clip["media_id"]) if clip["media_id"] in lib.media_ids else -1
    pl = Placement(float(clip["src_in"]), float(clip["src_out"]), float(clip.get("speed", 1.0)), 0.0, False)
    return Pick(None, -1, media_idx, clip["media_id"], pl, 0.0, fixed_clip=clip)


def _scene_of(lib: Library, media_idx: int, t: float) -> int | None:
    for s in lib.scenes:
        if s.media_idx == media_idx and s.start - 1e-6 <= t < s.end + 1e-6:
            return s.idx
    return None


def _assign_transitions(clips: list[dict], slots_by_id: dict[str, Slot], preset: StylePreset, ctx: AudioContext, fps: int) -> None:
    period = ctx.period
    for i, c in enumerate(clips):
        if c.get("locked") or c.get("edited"):
            continue  # preserved clips keep their own transition
        slot = slots_by_id.get(c["id"])
        kind = "cut"
        if i == 0:
            if preset.intro_fade:
                c["transition_in"] = {"type": "fade_black", "duration": round(min(1.0, c["duration"] * 0.4), 3)}
            else:
                c["transition_in"] = {"type": "cut", "duration": 0.0}
            continue
        if slot is not None:
            if slot.section_start:
                kind = preset.transition_section
            elif slot.band == "low":
                kind = preset.transition_low
            elif slot.band == "high":
                kind = preset.transition_high
        dur = preset.transition_beats * period
        if kind == "flash":
            dur = min(dur, 0.3)
        limit = 0.45 * min(c["duration"], clips[i - 1]["duration"])
        dur = min(dur, limit)
        if kind != "cut" and dur < 2.0 / fps:
            kind = "cut"
        c["transition_in"] = {"type": kind, "duration": round(quantize(dur, fps), 4) if kind != "cut" else 0.0}


def _uses_ai(p: StylePreset) -> bool:
    return p.scene_keep < 1.0 or p.w_rank > 0 or p.w_highlight > 0 or p.w_intensity > 0 or p.avoid_silence


def compute_metrics(doc: dict, ctx: AudioContext, lib: Library | None = None, info: ai.LibraryInfo | None = None) -> dict[str, Any]:
    clips = doc["tracks"][0]["clips"]
    fps = int(doc["fps"])
    if not clips:
        return {}
    starts = np.array([c["start"] for c in clips[1:]])
    if starts.size and ctx.beats.size:
        errs = np.array([np.min(np.abs(ctx.beats - t)) for t in starts])
        sync = float(np.mean(errs <= 1.0 / fps + 1e-6))
        mean_err = float(errs.mean() * 1000)
    else:
        sync, mean_err = 1.0, 0.0
    durs = np.array([c["duration"] for c in clips])
    # repeated footage: overlapping source ranges within the same media
    by_media: dict[str, list[tuple[float, float]]] = {}
    repeats = 0
    for c in clips:
        rs = by_media.setdefault(c["media_id"], [])
        if any(min(c["src_out"], y) - max(c["src_in"], x) > 0.05 for x, y in rs):
            repeats += 1
        rs.append((c["src_in"], c["src_out"]))
    adjacent_same = sum(1 for a, b in zip(clips, clips[1:]) if a["media_id"] == b["media_id"])
    n_media = len(lib.media_ids) if lib else len(by_media)
    corr = None
    if lib is not None:
        mr, er = [], []
        rank_by_scene = {(s.media_id, s.scene_index): s.motion_rank for s in lib.scenes}
        for c in clips:
            r = rank_by_scene.get((c["media_id"], c.get("scene_index", 0)))
            if r is not None:
                mr.append(r)
                er.append(ctx.rank(ctx.energy_between(c["start"], c["start"] + c["duration"])))
        if len(mr) > 2 and np.std(mr) > 1e-6 and np.std(er) > 1e-6:
            corr = float(np.corrcoef(mr, er)[0, 1])
    extra: dict[str, Any] = {}
    if info is not None:
        hl = 0
        silent_s = 0.0
        for c in clips:
            for h in info.highlights.get(c["media_id"], []):
                if c["src_in"] - 1e-6 <= h["t"] <= c["src_out"] + 1e-6:
                    hl += 1
                    break
            silent_s += ai._overlap(c["src_in"], c["src_out"], info.silent.get(c["media_id"], [])) / max(1e-6, c["speed"])
        ranks = [info.clip_rank.get(c["media_id"], 0.5) for c in clips]
        extra = {"highlights_used": hl, "silent_seconds": round(silent_s, 2), "mean_clip_rank": round(float(np.mean(ranks)), 3)}
    return {**extra, 
        "cuts": len(clips) - 1,
        "clips": len(clips),
        "avg_shot": round(float(durs.mean()), 3),
        "min_shot": round(float(durs.min()), 3),
        "max_shot": round(float(durs.max()), 3),
        "unique_sources": len(by_media),
        "source_coverage": round(len(by_media) / max(1, n_media), 3),
        "repeated_segments": repeats,
        "adjacent_same_source": adjacent_same,
        "sync_score": round(sync, 4),
        "mean_cut_error_ms": round(mean_err, 2),
        "motion_energy_corr": None if corr is None else round(corr, 3),
        "transitions": sum(1 for c in clips if c["transition_in"]["type"] != "cut"),
        "duration": doc["duration"],
    }


def photo_shot_for(audio: dict, preset: StylePreset, fps: int = 30) -> float:
    """Source seconds one photo provides: one shot of the style's typical length on this song."""
    ctx = AudioContext.from_analysis(audio)
    slots = build_slots(ctx, preset, fps, 0.0, ctx.duration)
    return coverage.photo_shot_seconds(float(np.median([s.duration for s in slots])) * preset.speed if slots else None)


def generate_timeline(
    audio: dict,
    clips: list[dict],
    *,
    preset_name: str = "balanced",
    params: dict[str, Any] | None = None,
    fps: int = 30,
    music_media_id: str = "",
    existing: dict | None = None,
    preserve_locked: bool = True,
    preserve_edited: bool = True,
    seed: int = 0,
    analysis_id: str = "",
    library: Library | None = None,
    canvas: tuple[int, int] | list[int] | None = None,
    fit: str | None = None,
    excluded_scenes: set[str] | None = None,
    duration_mode: str = "audio",
    dedupe: bool = False,
) -> tuple[dict, dict]:
    """Return (timeline_document, metrics).

    ``canvas`` / ``fit`` come from the project format (they override the preset's);
    ``excluded_scenes`` are ``"media_id:scene_index"`` keys the user switched off.
    ``duration_mode``: ``"audio"`` – the edit covers the complete song (footage reused only if
    it runs out); ``"videos"`` – every clip is used, the edit length follows the footage and the
    music is cut on a beat or looped. ``dedupe``: avoid duplicate footage (content based,
    see ``app.editor.coverage``); off = no clip is ever dropped as a duplicate.
    """
    preset = resolve_preset(preset_name, params)
    if duration_mode not in coverage.DURATION_MODES:
        raise ValueError("duration_mode must be 'audio' or 'videos'")
    videos_mode = duration_mode == "videos"
    names = {c["media_id"]: str(c.get("name") or "") for c in clips}
    song = audio
    song_dur = float(song["duration"])
    # ---- AI: music silence trim (t=0 of the timeline = first sound of the song)
    music_offset = 0.0
    trail = 0.0
    if preset.trim_silence:
        music_offset, trail = ai.music_silence(song)
    music_avail = max(0.0, song_dur - music_offset - trail)
    # ---- AI: scene ranking, selection, highlights, silence
    all_media = {c["media_id"] for c in clips}
    info: ai.LibraryInfo | None = None
    selection: dict | None = None
    use_clips = clips
    if _uses_ai(preset) or excluded_scenes:
        info = ai.analyze_library(clips)
        if preset.scene_keep < 1.0 or excluded_scenes:
            use_clips, selection = ai.select_scenes(clips, info, preset.scene_keep, excluded_scenes,
                                                    need_seconds=music_avail, keep_every_clip=videos_mode)
            library = None
    # ---- duplicate footage (only when the user switched detection on)
    dups: coverage.DuplicateReport | None = None
    if dedupe:
        dups = coverage.find_duplicates(use_clips)
        if dups.clip_duplicates and len(dups.clip_duplicates) < len(use_clips):
            use_clips = [c for c in use_clips if c["media_id"] not in dups.clip_duplicates]
            library = None
    lib = library or build_library(use_clips, seed=seed)
    if info is not None:
        annotate_library(lib, info)
    photo_shot = photo_shot_for(song, preset, fps) if any(c.get("still") for c in use_clips) else coverage.PHOTO_SHOT
    footage = (coverage.unique_footage_seconds(use_clips, dups, photo_shot) if dups is not None
               else coverage.footage_seconds(use_clips, photo_shot))

    # ---- edit length: the complete song, or as long as the footage (music trimmed / looped)
    capped = False
    target = music_avail
    if videos_mode:
        target, capped = coverage.videos_target(footage, preset.speed)
        if target < coverage.MIN_EDIT_SECONDS:
            raise ValueError("Not enough footage for an edit – add more or longer clips")
        if target > music_avail + 1e-3:
            trail = 0.0  # the song plays to its end before looping
            audio = ai.loop_audio(song, int(math.ceil((target + music_offset) / song_dur)))
    if music_offset > 0 or trail > 0:
        audio = ai.trim_audio(audio, music_offset, trail)
    ctx = AudioContext.from_analysis(audio)
    if videos_mode:
        total = quantize(coverage.snap_end(min(target, ctx.duration), ctx.beats, ctx.downbeats), fps)
    else:
        total = quantize(ctx.duration, fps)
    loops = max(1, int(math.ceil((total + music_offset) / song_dur - 1e-6)))

    # ---- preserved clips (locked / manually edited) keep their positions
    fixed: list[dict] = []
    if existing:
        ex = normalize(existing)
        valid_media = all_media
        for c in ex["tracks"][0]["clips"]:
            if c["media_id"] not in valid_media:
                continue
            if (preserve_locked and c.get("locked")) or (preserve_edited and c.get("edited")):
                if c["start"] < total - 1e-6:
                    fixed.append(dict(c))
    fixed.sort(key=lambda c: c["start"])
    free: list[tuple[float, float]] = []
    cur = 0.0
    for c in fixed:
        if c["start"] - cur > 1.5 / fps:
            free.append((cur, c["start"]))
        cur = max(cur, c["start"] + c["duration"])
    if total - cur > 1.5 / fps:
        free.append((cur, total))

    slots: list[Slot] = []
    for a, b in free:
        slots.extend(build_slots(ctx, preset, fps, a, b, index_offset=len(slots)))
    # photos (still clips) are always used; "use all videos" requires every clip
    still_ids = {c["media_id"] for c in use_clips if c.get("still")}
    fixed_media = {c["media_id"] for c in fixed}
    required = np.array([videos_mode or m in still_ids for m in lib.media_ids], dtype=bool)
    need = sum(1 for m, r in zip(lib.media_ids, required) if r and m not in fixed_media)
    if need:  # every required clip needs a shot of its own
        slots = split_for_count(ctx, slots, need, fps)
    for s, inten in zip(slots, ai.slot_intensities(slots, ctx)):
        s.intensity = float(inten)
    silent = lib.silent if preset.avoid_silence else {}
    seq: list[tuple[float, Slot | dict]] = [(s.start, s) for s in slots] + [(c["start"], c) for c in fixed]
    seq.sort(key=lambda x: x[0])
    media_pos = {m: i for i, m in enumerate(lib.media_ids)}
    still_span = {media_pos[m]: float(lib.media_durations[media_pos[m]]) for m in still_ids if m in media_pos}

    def used_span(mi: int, a: float, b: float) -> tuple[float, float]:
        """A photo shown once is used up as a whole (any second shot of it is a repeat)."""
        return (0.0, still_span[mi]) if mi in still_span else (a, b)

    def twins_of(si: int | None, a: float, b: float) -> list[tuple[int, float, float]]:
        if dups is None or not dups.twins or si is None:
            return []
        sc = lib.scenes[si]
        return [(media_pos[m], x, y) for m, x, y in coverage.map_range(dups, f"{sc.media_id}:{sc.scene_index}", a, b)
                if m in media_pos]

    # required clips must appear – urgency grows as the remaining slots run out
    require_all = bool(required.any()) and len(lib.media_ids) > 1
    remaining = len(slots)

    # ---- beam search
    init = BeamState(use_count=np.zeros(len(lib.media_ids)))
    beam = [init]
    static_cache: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    for _, item in seq:
        if isinstance(item, dict):
            for st in beam:
                p = _fixed_pick(lib, item)
                st.picks.append(p)
                if p.media_idx >= 0:
                    si = _scene_of(lib, p.media_idx, p.placement.src_in)
                    sc = lib.scenes[si] if si is not None else None
                    st.record(p.media_idx, sc.cluster if sc else -1, lib.hist_sqrt[si] if si is not None else None,
                              *used_span(p.media_idx, p.placement.src_in, p.placement.src_out),
                              twins_of(si, *used_span(p.media_idx, p.placement.src_in, p.placement.src_out)))
            continue
        slot = item
        if slot.index not in static_cache:
            static_cache[slot.index] = static_scores(lib, slot, preset)
        base, feasible = static_cache[slot.index]
        expansions: list[BeamState] = []
        for st in beam:
            total_score = np.where(feasible, base + _dynamic_scores(lib, st, preset), -1e9)
            if require_all:
                assert st.use_count is not None
                fresh = (st.use_count[lib.media_idx] == 0) & required[lib.media_idx] & feasible
                n_unused = int(np.sum((st.use_count == 0) & required))
                if n_unused and fresh.any():
                    if n_unused >= remaining:
                        total_score = np.where(fresh, total_score, -1e9)
                    else:
                        total_score = total_score + np.where(fresh, 1.0 + 3.0 * n_unused / max(1, remaining), 0.0)
            k = min(EXPAND, len(total_score))
            top = np.argpartition(-total_score, k - 1)[:k]
            placed = []
            for si in top:
                if total_score[si] <= -1e8:
                    continue
                sc = lib.scenes[int(si)]
                pl = place_window(sc, slot, preset, st.used.get(sc.media_idx, []) + silent.get(sc.media_idx, []), pack=videos_mode)
                if pl is not None:
                    placed.append((si, sc, pl))
            if not any(pl.overlap < 0.01 for _, _, pl in placed):
                # widen the search before accepting reused footage
                order = np.argsort(-total_score)
                for si in order[k : k + 4 * EXPAND]:
                    if total_score[si] <= -1e8:
                        break
                    sc = lib.scenes[int(si)]
                    pl = place_window(sc, slot, preset, st.used.get(sc.media_idx, []) + silent.get(sc.media_idx, []), pack=videos_mode)
                    if pl is not None and pl.overlap < 0.01:
                        placed.append((si, sc, pl))
            if any(pl.overlap < 0.01 for _, _, pl in placed):
                # hard constraint: never reuse footage while fresh footage exists
                placed = [x for x in placed if x[2].overlap < 0.01]
            for si, sc, pl in placed:
                s = float(total_score[si]) - preset.w_repetition * 3.0 * pl.overlap - (0.4 if pl.crosses_scene else 0.0)
                ch = st.child()
                ch.score += s
                ch.picks.append(Pick(slot, int(si), sc.media_idx, sc.media_id, pl, s))
                span = used_span(sc.media_idx, pl.src_in, pl.src_out)
                ch.record(sc.media_idx, sc.cluster, lib.hist_sqrt[si], *span, twins_of(int(si), *span))
                expansions.append(ch)
        if not expansions:
            raise ValueError(f"No footage can fill the shot at {slot.start:.2f}s – add more or longer clips")
        expansions.sort(key=lambda s: -s.score)
        # keep beam diverse: dedupe on last pick signature
        seen: set[tuple[int, float]] = set()
        nb: list[BeamState] = []
        for e in expansions:
            sig = (e.picks[-1].scene_idx, round(e.picks[-1].placement.src_in, 2), *e.recent_media[-2:])
            if sig in seen:
                continue
            seen.add(sig)
            nb.append(e)
            if len(nb) >= BEAM_WIDTH:
                break
        beam = nb
        remaining -= 1
    best = max(beam, key=lambda s: s.score)

    # ---- build document
    out_clips: list[dict] = []
    slots_by_id: dict[str, Slot] = {}
    for p in best.picks:
        if p.fixed_clip is not None:
            out_clips.append(dict(p.fixed_clip))
            continue
        assert p.slot is not None
        sc = lib.scenes[p.scene_idx]
        cid = uuid.uuid4().hex[:12]
        dur = round(p.slot.duration, 6)
        speed = p.placement.speed
        src_out = round(p.placement.src_in + dur * speed, 6)
        out_clips.append({
            "id": cid, "media_id": p.media_id, "src_in": round(p.placement.src_in, 4), "src_out": min(src_out, round(sc.media_duration, 6)),
            "start": p.slot.start, "duration": dur, "speed": speed, "locked": False, "edited": False,
            "transition_in": {"type": "cut", "duration": 0.0}, "beat_index": p.slot.beat_index,
            "scene_index": sc.scene_index, "score": round(p.score, 3),
        })
        slots_by_id[cid] = p.slot
    _assign_transitions(out_clips, slots_by_id, preset, ctx, fps)
    doc = {
        "schema": SCHEMA_VERSION,
        "fps": fps,
        "canvas": list(canvas) if canvas else list(preset.canvas),
        "fit": fit or preset.fit,
        "preset": preset.name,
        "duration": total,
        "outro_fade": preset.outro_fade,
        "audio": {"media_id": music_media_id, "offset": round(music_offset, 4), "gain": 1.0, "source_audio_mix": 0.0,
                  **({"loop": True} if loops > 1 else {})},
        "tracks": [{"id": "v1", "kind": "video", "clips": out_clips}],
        "beats": {"bpm": ctx.bpm, "analysis_id": analysis_id},
        "generator": {"preset": preset.name, "params": params or {}, "seed": seed,
                      "preserved": len(fixed), "duration_mode": duration_mode, "dedupe": dedupe},
    }
    used_media = {c["media_id"] for c in out_clips}
    cov = coverage.coverage(
        mode=duration_mode, dedupe=dedupe, music_seconds=music_avail, footage=footage, edit_seconds=total,
        speed=preset.speed, capped=capped, loops=loops, clips_total=len(clips), clips_used=len(used_media),
        clips_missing=[m for m, r in zip(lib.media_ids, required) if r and m not in used_media],
        duplicates=dups.summary(names) if dups is not None else None,
        reused_seconds=_reused_seconds(out_clips, dups, {m: still_span[media_pos[m]] for m in still_ids if m in media_pos}),
        photos=len(still_ids & used_media), photo_shot=photo_shot,
    )
    doc["edit"] = {"duration_mode": duration_mode, "dedupe": dedupe, "coverage": cov, "messages": coverage.describe(cov, names)}
    if info is not None or preset.trim_silence:
        doc["ai"] = {
            "scene_selection": selection,
            "music_trim": {"lead": round(music_offset, 3), "trail": round(trail, 3)} if preset.trim_silence else None,
            "features": {k: getattr(preset, k) for k in ("scene_keep", "w_rank", "w_highlight", "w_intensity", "avoid_silence", "trim_silence")},
        }
    doc = normalize(doc)
    metrics = compute_metrics(doc, ctx, lib, info)
    metrics["reused_seconds"] = cov["reused_seconds"]
    metrics["clips_missing"] = len(cov["clips_missing"])
    return doc, metrics


def _reused_seconds(clips: list[dict], dups: coverage.DuplicateReport | None,
                    stills: dict[str, float] | None = None) -> float:
    """Seconds of footage shown more than once (duplicate scenes count when ``dups`` is given).

    ``stills`` (photo media_id -> length): any second shot of a photo counts as reused.
    """
    stills = stills or {}
    seen: dict[str, list[tuple[float, float]]] = {}
    total = 0.0
    for c in clips:
        a, b = float(c["src_in"]), float(c["src_out"])
        total += min(b - a, ai._overlap(a, b, seen.get(c["media_id"], []))) / max(1e-6, float(c.get("speed", 1.0)))
        if c["media_id"] in stills:
            a, b = 0.0, stills[c["media_id"]]
        seen.setdefault(c["media_id"], []).append((a, b))
        if dups is not None and dups.twins:
            for key, (mid, s0, s1) in dups.scene_spans.items():
                if mid == c["media_id"] and key in dups.twins and min(b, s1) - max(a, s0) > 1e-3:
                    for m, x, y in coverage.map_range(dups, key, a, b):
                        seen.setdefault(m, []).append((x, y))
    return total


def generate_alternatives(audio: dict, clips: list[dict], **kw: Any) -> list[tuple[str, dict, dict]]:
    """Generate the three comparison edits (Cinematic, Balanced, Energetic) sharing one library."""
    lib = build_library(clips, seed=kw.get("seed", 0))
    params = kw.pop("params", None) or {}
    common = kw.pop("common_params", None) or {}
    out = []
    for v in ALTERNATIVE_VARIANTS:
        p = {**common, **(params.get(v) or {})} or None
        doc, metrics = generate_timeline(audio, clips, preset_name=v, params=p, library=lib, **kw)
        out.append((v, doc, metrics))
    return out
