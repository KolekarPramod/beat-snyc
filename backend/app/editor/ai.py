"""AI editing engine: scene ranking/selection, highlights, silence removal, beat intensity.

Pure functions over the generator's plain-dict inputs (audio analysis + per-clip
video analysis), so they run in the generator job, the insights API and tests
without the DB. Clips analyzed before these features existed (no ``subject`` /
``audio_activity`` data) degrade gracefully to quality/motion-only scores.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

import numpy as np

HIGHLIGHT_WINDOW = 1.6  # seconds around a highlight peak
HIGHLIGHT_MIN = 0.55  # minimum normalized highlight score
MUSIC_SILENCE_ENERGY = 0.04  # normalized music energy considered silence
MAX_MUSIC_TRIM = 8.0  # never trim more than this from either end


@dataclass
class SceneInfo:
    media_id: str
    scene_index: int
    start: float
    end: float
    score: float = 0.0  # overall usefulness 0–1 (scene ranking / selection)
    highlight: float = 0.0  # best highlight score inside the scene 0–1
    highlight_t: float | None = None  # source time of that highlight
    intensity: float = 0.0  # visual intensity rank 0–1 (beat-intensity matching)
    silent_ratio: float = 0.0
    subject_conf: float = 0.0
    face_ratio: float = 0.0
    flags: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.media_id}:{self.scene_index}"

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass
class LibraryInfo:
    scenes: dict[str, SceneInfo]
    clip_scores: dict[str, float]
    clip_rank: dict[str, float]  # 0–1, 1 = best clip
    silent: dict[str, list[tuple[float, float]]]
    highlights: dict[str, list[dict]]


def _scenes_of(clip: dict) -> list[dict]:
    an = clip.get("analysis") or {}
    sc = an.get("scenes")
    if sc:
        return sc
    return [{"index": 0, "start": 0.0, "end": float(clip["duration"]), "motion_mean": 0.0, "motion_curve": [],
             "quality": 0.5, "flags": {}}]


def _overlap(a: float, b: float, ranges: list[tuple[float, float]] | list[list[float]]) -> float:
    return sum(max(0.0, min(b, y) - max(a, x)) for x, y in ranges)


def _rank(values: np.ndarray) -> np.ndarray:
    if values.size <= 1:
        return np.full(values.size, 0.5)
    return values.argsort().argsort() / (values.size - 1)


def analyze_library(clips: list[dict]) -> LibraryInfo:
    """Score every scene and clip (smart clip ranking + highlight detection)."""
    from scipy.signal import find_peaks

    rows: list[tuple[dict, dict, dict]] = []
    all_motion: list[float] = []
    for c in clips:
        an = c.get("analysis") or {}
        for s in _scenes_of(c):
            rows.append((c, an, s))
            all_motion.extend(float(v) for v in (s.get("motion_curve") or []))
            all_motion.append(float(s.get("motion_mean") or 0.0))
    m_ref = float(np.percentile(all_motion, 95)) if all_motion else 1.0
    m_ref = max(m_ref, 1e-4)

    scenes: dict[str, SceneInfo] = {}
    silent: dict[str, list[tuple[float, float]]] = {}
    highlights: dict[str, list[dict]] = {}
    motion_means = []
    for c, an, s in rows:
        mid = c["media_id"]
        a, b = float(s["start"]), min(float(s["end"]), float(c["duration"]))
        if b - a < 0.15:
            continue
        act = an.get("audio_activity") or None
        if mid not in silent:
            silent[mid] = [(float(x), float(y)) for x, y in (act or {}).get("silent", [])]
        subj = s.get("subject") or {}
        flags = s.get("flags") or {}
        q = float(s.get("quality", 0.5))
        info = SceneInfo(mid, int(s.get("index", 0)), a, b, flags=flags,
                         silent_ratio=_overlap(a, b, silent[mid]) / max(1e-6, b - a),
                         subject_conf=float(subj.get("subject_conf") or 0.0), face_ratio=float(subj.get("face_ratio") or 0.0))
        # ---- highlight curve: motion peaks (+ loud clip audio, + subject presence), scaled by quality
        rate = float(an.get("curve_rate") or 4.0)
        curve = np.asarray(s.get("motion_curve") or [], dtype=float)
        if curve.size:
            mot = np.clip(curve / m_ref, 0.0, 1.2)
            tt = a + np.arange(curve.size) / rate
            loud = np.zeros_like(mot)
            if act and act.get("db"):
                db = np.asarray(act["db"], dtype=float)
                ref = float(act.get("loud_db") or (np.percentile(db, 90) if db.size else -20.0))
                at = np.clip((tt * float(act.get("rate") or 10.0)).astype(int), 0, db.size - 1)
                loud = np.clip((db[at] - (ref - 18.0)) / 18.0, 0.0, 1.0)
            h = (0.7 * mot + 0.2 * loud + 0.1 * min(1.0, info.subject_conf / 0.6)) * (0.5 + 0.5 * q)
            if flags.get("blurry") or flags.get("dark"):
                h *= 0.6
            peaks, _ = find_peaks(np.concatenate([[0.0], h, [0.0]]), distance=max(1, int(2.0 * rate)), prominence=0.08)
            peaks = peaks - 1
            for pi in peaks:
                if 0 <= pi < h.size and h[pi] >= HIGHLIGHT_MIN:
                    t0 = max(a, float(tt[pi]) - HIGHLIGHT_WINDOW / 2)
                    t1 = min(b, t0 + HIGHLIGHT_WINDOW)
                    highlights.setdefault(mid, []).append({
                        "t": round(float(tt[pi]), 3), "start": round(t0, 3), "end": round(t1, 3),
                        "score": round(float(min(1.0, h[pi])), 3), "scene_index": info.scene_index,
                    })
                    if h[pi] > info.highlight:
                        info.highlight, info.highlight_t = float(min(1.0, h[pi])), float(tt[pi])
            peak_motion = float(curve.max())
        else:
            peak_motion = float(s.get("motion_peak") or s.get("motion_mean") or 0.0)
        motion_means.append((info.key, float(s.get("motion_mean") or 0.0), peak_motion))
        # ---- scene usefulness (scene ranking / selection)
        dur_score = float(np.clip((info.duration - 0.5) / 2.5, 0.0, 1.0))
        penalty = 0.3 * bool(flags.get("blurry")) + 0.25 * bool(flags.get("dark")) + 0.15 * bool(flags.get("shaky"))
        subj_score = min(1.0, info.subject_conf / 0.6) * 0.7 + 0.3 * info.face_ratio
        info.score = float(np.clip(0.42 * q + 0.15 * subj_score + 0.2 * info.highlight + 0.13 * dur_score + 0.1, 0.0, 1.0) - penalty)
        info.score = float(np.clip(info.score, 0.0, 1.0))
        scenes[info.key] = info

    # motion "interest" (moderate-to-high motion preferred) and visual intensity rank
    if motion_means:
        keys = [k for k, _, _ in motion_means]
        mm = np.array([m for _, m, _ in motion_means])
        pk = np.array([p for _, _, p in motion_means])
        mrank = _rank(mm)
        irank = _rank(0.6 * _rank(pk) + 0.4 * np.array([scenes[k].highlight for k in keys]))
        for k, r, ir in zip(keys, mrank, irank):
            interest = float(np.clip(1.0 - abs(r - 0.65) * 1.3, 0.0, 1.0))
            scenes[k].score = float(np.clip(scenes[k].score * 0.85 + 0.15 * interest, 0.0, 1.0))
            scenes[k].intensity = float(ir)

    # ---- smart clip ranking
    clip_scores: dict[str, float] = {}
    for c in clips:
        mid = c["media_id"]
        ss = sorted((s.score for s in scenes.values() if s.media_id == mid), reverse=True)
        if not ss:
            clip_scores[mid] = 0.0
            continue
        usable = sum(s.duration for s in scenes.values() if s.media_id == mid and not s.flags.get("blurry") and not s.flags.get("dark"))
        best_h = max((s.highlight for s in scenes.values() if s.media_id == mid), default=0.0)
        top = float(np.mean(ss[:3]))
        clip_scores[mid] = round(0.6 * top + 0.2 * min(1.0, usable / max(1e-6, float(c["duration"]))) + 0.2 * best_h, 4)
    ids = list(clip_scores)
    ranks = _rank(np.array([clip_scores[i] for i in ids])) if ids else np.array([])
    clip_rank = {i: float(r) for i, r in zip(ids, ranks)}
    for v in highlights.values():
        v.sort(key=lambda h: -h["score"])
    return LibraryInfo(scenes=scenes, clip_scores=clip_scores, clip_rank=clip_rank, silent=silent, highlights=highlights)


# ------------------------------------------------------------------ scene selection


def select_scenes(clips: list[dict], info: LibraryInfo, keep: float = 1.0, excluded: set[str] | None = None,
                  need_seconds: float = 0.0, keep_every_clip: bool = False) -> tuple[list[dict], dict]:
    """Keep the best-ranked scenes (and drop user-excluded ones) while leaving enough footage.

    Returns (clips with filtered scenes, report). Clips left with no scenes are removed, unless
    ``keep_every_clip`` ("use all videos"): then every clip keeps at least its best allowed scene.
    Photos (``still`` clips, one scene each) are always kept unless the user excluded them.
    """
    excluded = excluded or set()
    stills = {c["media_id"] for c in clips if c.get("still")}
    all_keys = [k for k in info.scenes]
    total = sum(info.scenes[k].duration for k in all_keys)
    allowed = [k for k in all_keys if k not in excluded]
    if not allowed:  # never exclude everything
        allowed = all_keys
    target = max(keep * total, min(sum(info.scenes[k].duration for k in allowed), 1.6 * need_seconds))
    order = sorted(allowed, key=lambda k: -info.scenes[k].score)
    kept: set[str] = set()
    acc = 0.0
    # coverage first: the best scene of every above-median clip keeps variety
    med = float(np.median(list(info.clip_scores.values()))) if info.clip_scores else 0.0
    best_of: dict[str, str] = {}
    for k in order:
        best_of.setdefault(info.scenes[k].media_id, k)
    for mid, k in best_of.items():
        if keep_every_clip or mid in stills or info.clip_scores.get(mid, 0.0) >= med:
            kept.add(k)
            acc += info.scenes[k].duration
    for k in order:
        if acc >= target - 1e-6:
            break
        if k not in kept:
            kept.add(k)
            acc += info.scenes[k].duration
    out = []
    for c in clips:
        sc = [s for s in _scenes_of(c) if f"{c['media_id']}:{int(s.get('index', 0))}" in kept]
        if not sc:
            continue
        cc = dict(c)
        cc["analysis"] = {**(c.get("analysis") or {}), "scenes": sc}
        out.append(cc)
    report = {"scenes_total": len(all_keys), "scenes_kept": len(kept), "excluded": len(set(all_keys) & excluded),
              "seconds_total": round(total, 2), "seconds_kept": round(acc, 2)}
    return out, report


# ------------------------------------------------------------------ music silence


def music_silence(audio: dict) -> tuple[float, float]:
    """Leading / trailing near-silence of the song (seconds), from the energy curve."""
    if "silence" in audio and isinstance(audio["silence"], dict):
        return float(audio["silence"].get("lead", 0.0)), float(audio["silence"].get("trail", 0.0))
    e = np.asarray(audio.get("energy") or [], dtype=float)
    rate = float(audio.get("energy_rate") or 10.0)
    if e.size < 4:
        return 0.0, 0.0
    loud = e > MUSIC_SILENCE_ENERGY
    if not loud.any():
        return 0.0, 0.0
    first = int(np.argmax(loud))
    last = int(e.size - 1 - np.argmax(loud[::-1]))
    lead = min(MAX_MUSIC_TRIM, first / rate)
    trail = min(MAX_MUSIC_TRIM, (e.size - 1 - last) / rate)
    duration = float(audio.get("duration") or e.size / rate)
    if duration - lead - trail < 2.0:
        return 0.0, 0.0
    # start a little before the first sound so the first beat isn't clipped
    lead = max(0.0, lead - 0.1)
    return round(lead, 3), round(max(0.0, trail - 0.1), 3)


def trim_audio(audio: dict, lead: float, trail: float) -> dict:
    """Audio analysis shifted so t=0 is ``lead`` seconds into the song (and ``trail`` cut at the end)."""
    if lead <= 0 and trail <= 0:
        return audio
    a = copy.deepcopy(audio)
    dur = float(a["duration"]) - lead - trail
    rate = float(a.get("energy_rate") or 10.0)

    def shift(ts: list[float]) -> list[float]:
        return [round(t - lead, 4) for t in ts if lead - 1e-6 <= t < lead + dur]

    beats = list(a.get("beats") or [])
    strength = list(a.get("beat_strength") or [])
    keep = [i for i, t in enumerate(beats) if lead - 1e-6 <= t < lead + dur]
    a["beats"] = [round(beats[i] - lead, 4) for i in keep]
    a["beat_strength"] = [strength[i] for i in keep if i < len(strength)]
    a["downbeats"] = shift(list(a.get("downbeats") or []))
    e = list(a.get("energy") or [])
    i0 = int(round(lead * rate))
    a["energy"] = e[i0 : i0 + int(round(dur * rate))] or e[:1]
    secs = []
    for s in a.get("sections") or []:
        st, en = max(0.0, float(s["start"]) - lead), min(dur, float(s["end"]) - lead)
        if en - st > 0.05:
            secs.append({**s, "start": round(st, 4), "end": round(en, 4)})
    a["sections"] = secs
    a["duration"] = round(dur, 4)
    a["trimmed"] = {"lead": lead, "trail": trail}
    return a


def loop_audio(audio: dict, reps: int) -> dict:
    """Analysis of the song played ``reps`` times back to back (music looped under a long edit).

    Matches the renderer / preview, which loop the whole file (an offset only skips the start of
    the first pass).
    """
    if reps <= 1:
        return audio
    a = copy.deepcopy(audio)
    dur = float(a["duration"])
    rate = float(a.get("energy_rate") or 10.0)
    n_e = int(round(dur * rate))
    e = list(a.get("energy") or [])
    e = (e + [e[-1] if e else 0.0] * n_e)[:n_e] if e else []
    beats = list(a.get("beats") or [])
    strength = list(a.get("beat_strength") or [])
    strength = (strength + [0.5] * len(beats))[: len(beats)]
    a["beats"] = [round(b + k * dur, 4) for k in range(reps) for b in beats]
    a["beat_strength"] = strength * reps
    a["downbeats"] = [round(b + k * dur, 4) for k in range(reps) for b in (a.get("downbeats") or [])]
    a["energy"] = e * reps if e else a.get("energy")
    secs = [{**s, "start": round(float(s["start"]) + k * dur, 4), "end": round(float(s["end"]) + k * dur, 4)}
            for k in range(reps) for s in (audio.get("sections") or [])]
    # the song restarts at each seam: start that section on the repeat's first beat (a cut on the beat)
    if beats and secs:
        per = len(audio.get("sections") or [])
        for k in range(1, reps):
            i = k * per
            t = round(float(beats[0]) + k * dur, 4)
            if 0 < i < len(secs) and t < secs[i]["end"]:
                secs[i]["start"] = t
                secs[i - 1]["end"] = t
    a["sections"] = secs
    a["duration"] = round(dur * reps, 4)
    a["looped"] = reps
    return a


# ------------------------------------------------------------------ beat intensity


def slot_intensities(slots: list, ctx: Any) -> np.ndarray:
    """Per-slot musical intensity rank: energy, beat strength and section/drop starts."""
    if not slots:
        return np.zeros(0)
    raw = []
    for s in slots:
        strength = float(ctx.beat_strength[s.beat_index]) if ctx.beat_strength.size > s.beat_index else 0.5
        raw.append(0.6 * s.energy_rank + 0.3 * strength + 0.1 * (1.0 if s.section_start or s.strong else 0.0))
    return _rank(np.array(raw))


# ------------------------------------------------------------------ silence removal on a timeline


def remove_silence(doc: dict, clips: list[dict], info: LibraryInfo | None = None, threshold: float = 0.25) -> tuple[dict, int]:
    """Slide unlocked clips' source windows off silent clip audio, keeping every cut (and the beat sync).

    Returns (new document, number of clips changed).
    """
    from app.editor.timeline_ops import normalize

    info = info or analyze_library(clips)
    durations = {c["media_id"]: float(c["duration"]) for c in clips}
    d = normalize(doc)
    tl = d["tracks"][0]["clips"]
    changed = 0
    for i, c in enumerate(tl):
        sil = info.silent.get(c["media_id"]) or []
        if c.get("locked") or not sil:
            continue
        need = float(c["src_out"]) - float(c["src_in"])
        if _overlap(c["src_in"], c["src_out"], sil) / max(1e-6, need) < threshold:
            continue
        mdur = durations.get(c["media_id"], float(c["src_out"]))
        others = [(o["src_in"], o["src_out"]) for j, o in enumerate(tl) if j != i and o["media_id"] == c["media_id"]]
        best = None
        for a in np.arange(0.0, max(0.0, mdur - need) + 1e-6, 0.1):
            cost = _overlap(a, a + need, sil) / need * 3 + _overlap(a, a + need, others) / need * 2 + abs(a - c["src_in"]) / max(1.0, mdur) * 0.2
            if best is None or cost < best[0]:
                best = (cost, float(a))
        cur_cost = _overlap(c["src_in"], c["src_out"], sil) / need * 3 + _overlap(c["src_in"], c["src_out"], others) / need * 2
        if best is not None and best[0] < cur_cost - 0.15:
            c["src_in"] = round(best[1], 4)
            c["src_out"] = round(min(mdur, best[1] + need), 4)
            c["edited"] = True
            changed += 1
    return normalize(d), changed


# ------------------------------------------------------------------ insights (API)


def insights(clips: list[dict], audio: dict | None, names: dict[str, str] | None = None,
             excluded: set[str] | None = None) -> dict:
    """Ranked clips with highlights, silence and subject stats; music silence and peak-intensity beats."""
    info = analyze_library(clips) if clips else LibraryInfo({}, {}, {}, {}, {})
    excluded = excluded or set()
    names = names or {}
    rows = []
    for c in clips:
        mid = c["media_id"]
        sc = sorted((s for s in info.scenes.values() if s.media_id == mid), key=lambda s: -s.score)
        an = c.get("analysis") or {}
        summ = an.get("summary") or {}
        rows.append({
            "media_id": mid, "filename": names.get(mid, ""), "score": round(info.clip_scores.get(mid, 0.0), 3),
            "rank_score": round(info.clip_rank.get(mid, 0.0), 3),
            "best_scene": sc[0].scene_index if sc else None,
            "highlights": info.highlights.get(mid, [])[:5],
            "silent_ratio": (an.get("audio_activity") or {}).get("silent_ratio"),
            "has_audio_activity": bool(an.get("audio_activity")),
            "subject_conf": summ.get("subject_conf"), "face_ratio": summ.get("face_ratio"),
            "has_subject_track": bool((an.get("subject") or {}).get("t")),
            "scenes": [{"index": s.scene_index, "start": round(s.start, 3), "end": round(s.end, 3), "score": round(s.score, 3),
                        "highlight": round(s.highlight, 3), "silent_ratio": round(s.silent_ratio, 3),
                        "excluded": s.key in excluded} for s in sorted(sc, key=lambda s: s.scene_index)],
        })
    rows.sort(key=lambda r: -r["score"])
    for i, r in enumerate(rows):
        r["rank"] = i + 1
    music = None
    if audio:
        lead, trail = music_silence(audio)
        beats = np.asarray(audio.get("beats") or [], dtype=float)
        strength = np.asarray(audio.get("beat_strength") or [], dtype=float)
        energy = np.asarray(audio.get("energy") or [], dtype=float)
        rate = float(audio.get("energy_rate") or 10.0)
        peaks: list[float] = []
        if beats.size and energy.size:
            e_at = energy[np.clip((beats * rate).astype(int), 0, energy.size - 1)]
            st = strength[: beats.size] if strength.size >= beats.size else np.full(beats.size, 0.5)
            score = 0.6 * e_at + 0.4 * st
            thr = float(np.percentile(score, 90))
            peaks = [round(float(t), 3) for t, s in zip(beats, score) if s >= thr][:64]
        music = {"lead_silence": lead, "trail_silence": trail, "intense_beats": peaks, "duration": audio.get("duration")}
    reanalyze = sum(1 for r in rows if not r["has_subject_track"])
    return {"clips": rows, "music": music, "needs_reanalysis": reanalyze}
