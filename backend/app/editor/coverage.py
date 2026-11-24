"""Edit duration mode (complete audio vs. all videos) and duplicate-footage detection.

Two independent, user-controlled options (``project.settings["edit"]``):

* ``duration_mode``:
  - ``"audio"``  – the edit lasts the whole song; footage is selected, trimmed and,
    only when it runs out, reused (the previous, default behaviour);
  - ``"videos"`` – every selected clip appears; the edit length follows the footage
    and the music is cut on a beat (or looped when the footage is longer).
* ``dedupe``: detect duplicate / near-identical footage *by content* (scene colour
  histograms, motion curves, scene timing and recording timestamps – never file
  names) and avoid using the same footage twice. Off = nothing is removed.

Photos (clips with ``still: true``, see ``app.video.still``) take part in both modes: each
counts as ``PHOTO_SHOT`` seconds of footage (one shot), and photos are compared for
duplicates with other photos only (colour content + capture time).

Pure functions over the generator's plain-dict clip inputs, like ``app.editor.ai``.
Older analyses missing histograms / motion curves simply match nothing.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import numpy as np

DURATION_MODES = ("audio", "videos")
DEFAULT_EDIT = {"duration_mode": "audio", "dedupe": False}

VIDEOS_FILL = 0.9  # share of the footage an "all videos" edit aims to show (cuts leave small gaps)
MAX_EDIT_SECONDS = 20 * 60  # longest "all videos" edit (same as the longest allowed song)
MIN_EDIT_SECONDS = 2.0

# duplicate detection
VIS_MIN_BC = 0.955  # Bhattacharyya coefficient gate (colour content must be nearly identical)
DUP_THRESHOLD = 0.8  # combined similarity needed for a duplicate scene
CLIP_DUP_RATIO = 0.8  # share of a clip's footage that must duplicate one other clip
CLIP_DUP_RATIO_ALIGNED = 0.65  # … when the scene cuts also line up in time (trimmed copy)
SAME_MOMENT = 3.0  # recording timestamps closer than this (s) = the same moment
FAR_APART = 6 * 3600.0  # recordings further apart than this are unlikely to be duplicates
PHOTO_MIN_BC = 0.95  # photos: colour gate; ~0.982 needed for a duplicate (no motion to compare)
PHOTO_SHOT = 3.0  # most footage a photo is worth: one shot (never repeated while other footage is left)


def photo_shot_seconds(typical_shot: float | None) -> float:
    """Footage one photo provides: one shot of the style's typical length (at most ``PHOTO_SHOT``)."""
    if not typical_shot or typical_shot <= 0:
        return PHOTO_SHOT
    return float(min(PHOTO_SHOT, max(0.3, typical_shot)))


def clean_edit(v: Any) -> dict:
    """Validated edit options (raises ``ValueError``)."""
    if v is None:
        return dict(DEFAULT_EDIT)
    if not isinstance(v, dict):
        raise ValueError("edit must be an object")
    out = dict(DEFAULT_EDIT)
    if "duration_mode" in v and v["duration_mode"] is not None:
        if v["duration_mode"] not in DURATION_MODES:
            raise ValueError("edit.duration_mode must be 'audio' or 'videos'")
        out["duration_mode"] = v["duration_mode"]
    if "dedupe" in v and v["dedupe"] is not None:
        out["dedupe"] = bool(v["dedupe"])
    return out


# ------------------------------------------------------------------ duplicate detection


@dataclass
class _Scene:
    key: str
    media_id: str
    order: int  # clip order (keeper tie-break)
    scene_index: int
    start: float
    end: float
    hist: np.ndarray  # sqrt of the normalized histogram (unit vector for Bhattacharyya)
    motion: float
    curve: np.ndarray
    rate: float
    quality: float
    created: float | None  # recording start (epoch seconds) of the clip, if known
    still: bool = False  # a photo (compared with other photos only)

    @property
    def length(self) -> float:
        return self.end - self.start


@dataclass
class DuplicateReport:
    pairs: list[dict] = field(default_factory=list)  # {a, b, score}
    twins: dict[str, list[str]] = field(default_factory=dict)  # scene key -> duplicate scene keys
    clip_duplicates: dict[str, dict] = field(default_factory=dict)  # media_id -> {of, score, matched, aligned}
    scene_spans: dict[str, tuple[str, float, float]] = field(default_factory=dict)  # key -> (media_id, start, end)

    def scene_groups(self, skip_media: set[str] | None = None) -> tuple[int, int]:
        """(duplicate groups, scenes in them) among scenes of clips not in ``skip_media``."""
        skip = skip_media or set()
        ok = {k for k in self.twins if self.scene_spans[k][0] not in skip}
        seen: set[str] = set()
        groups = scenes = 0
        for k in sorted(ok):
            if k in seen:
                continue
            comp = []
            stack = [k]
            while stack:
                x = stack.pop()
                if x in seen or x not in ok:
                    continue
                seen.add(x)
                comp.append(x)
                stack.extend(self.twins.get(x, []))
            if len(comp) > 1:
                groups += 1
                scenes += len(comp)
        return groups, scenes

    def summary(self, names: dict[str, str] | None = None) -> dict:
        names = names or {}
        groups, scenes = self.scene_groups(set(self.clip_duplicates))
        return {
            "clips": [{"media_id": m, "filename": names.get(m, ""), "of": d["of"], "of_filename": names.get(d["of"], ""),
                       "score": d["score"], "matched": d["matched"], "aligned": d["aligned"]}
                      for m, d in self.clip_duplicates.items()],
            "scene_pairs": len(self.pairs),
            "scene_groups": groups,  # among the clips that are kept
            "scenes": scenes,
        }


def _parse_time(v: Any) -> float | None:
    if isinstance(v, (int, float)) and v > 0:
        return float(v)
    if not isinstance(v, str) or not v.strip():
        return None
    try:
        dt = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.year < 2000:  # cameras with an unset clock
        return None
    return dt.timestamp()


def _scenes(clips: list[dict]) -> list[_Scene]:
    out: list[_Scene] = []
    for order, c in enumerate(clips):
        an = c.get("analysis") or {}
        rate = float(an.get("curve_rate") or 4.0)
        created = _parse_time((c.get("meta") or {}).get("creation_time") or c.get("creation_time"))
        for s in an.get("scenes") or []:
            h = np.asarray(s.get("hist") or [], dtype=float)
            a, b = float(s["start"]), min(float(s["end"]), float(c["duration"]))
            if h.size != 128 or h.sum() <= 1e-9 or b - a < 0.15 or (s.get("flags") or {}).get("dark"):
                continue  # no colour signature (or a black frame): cannot be compared
            out.append(_Scene(
                key=f"{c['media_id']}:{int(s.get('index', 0))}", media_id=c["media_id"], order=order,
                scene_index=int(s.get("index", 0)), start=a, end=b, hist=np.sqrt(h / h.sum()),
                motion=float(s.get("motion_mean") or 0.0), curve=np.asarray(s.get("motion_curve") or [], dtype=float),
                rate=rate, quality=float(s.get("quality", 0.5)), created=created, still=bool(c.get("still")),
            ))
    return out


def _curve_match(a: np.ndarray, b: np.ndarray) -> float | None:
    """Best normalized correlation of two motion curves over all overlaps (None if too short)."""
    if a.size < 4 or b.size < 4:
        return None
    if a.size > b.size:
        a, b = b, a
    a = a - a.mean()
    na = float(np.linalg.norm(a))
    best = -1.0
    for off in range(0, b.size - a.size + 1):
        w = b[off : off + a.size]
        w = w - w.mean()
        nw = float(np.linalg.norm(w))
        if na < 1e-9 and nw < 1e-9:
            return 1.0  # both static
        if na < 1e-9 or nw < 1e-9:
            continue
        best = max(best, float(a @ w) / (na * nw))
    return best


def scene_similarity(a: _Scene, b: _Scene, bc: float | None = None) -> float:
    """0–1 content similarity of two scenes (0 when the colour gate fails)."""
    bc = float(a.hist @ b.hist) if bc is None else bc
    if a.still != b.still:
        return 0.0  # a photo is never a duplicate of video footage (or vice versa)
    if a.still:  # photos: no motion or length to compare – colour content must be near identical
        if bc < PHOTO_MIN_BC:
            return 0.0
        score = float(np.clip((bc - PHOTO_MIN_BC) / 0.04, 0.0, 1.0))
    else:
        if bc < VIS_MIN_BC:
            return 0.0
        visual = float(np.clip((bc - 0.9) / 0.08, 0.0, 1.0))
        lo, hi = sorted((abs(a.motion), abs(b.motion)))
        mean_ratio = 1.0 if hi < 1e-4 else lo / hi
        corr = _curve_match(a.curve, b.curve)
        motion = mean_ratio if corr is None else 0.6 * max(0.0, corr) + 0.4 * mean_ratio
        dur = min(a.length, b.length) / max(a.length, b.length, 1e-6)
        score = 0.6 * visual + 0.25 * motion + 0.15 * dur
    if a.created is not None and b.created is not None:
        dt = abs((a.created + a.start) - (b.created + b.start))
        if dt <= SAME_MOMENT:
            score += 0.1  # recorded at the same moment (copies, re-exports)
        elif dt > FAR_APART:
            score -= 0.15  # recorded hours apart: similar look, different footage
    return float(np.clip(score, 0.0, 1.0))


def find_duplicates(clips: list[dict]) -> DuplicateReport:
    """Duplicate scenes across clips and clips that duplicate another clip as a whole."""
    sc = _scenes(clips)
    rep = DuplicateReport(scene_spans={s.key: (s.media_id, s.start, s.end) for s in sc})
    if len(sc) < 2:
        return rep
    H = np.stack([s.hist for s in sc])
    bc = H @ H.T
    media = np.array([s.media_id for s in sc])
    still = np.array([s.still for s in sc])
    gate = np.where(still[:, None], PHOTO_MIN_BC, VIS_MIN_BC)
    cand = np.argwhere((bc >= gate) & (media[:, None] != media[None, :]) & (still[:, None] == still[None, :]))
    matches: dict[str, dict[str, float]] = {}
    for i, j in cand:
        if i >= j:
            continue
        s = scene_similarity(sc[i], sc[j], float(bc[i, j]))
        if s < DUP_THRESHOLD:
            continue
        a, b = sc[i], sc[j]
        rep.pairs.append({"a": a.key, "b": b.key, "score": round(s, 3)})
        rep.twins.setdefault(a.key, []).append(b.key)
        rep.twins.setdefault(b.key, []).append(a.key)
        matches.setdefault(a.key, {})[b.key] = s
        matches.setdefault(b.key, {})[a.key] = s
    by_key = {s.key: s for s in sc}

    # ---- whole-clip duplicates: most of clip B's footage duplicates one clip A
    totals: dict[str, float] = {}
    quality: dict[str, float] = {}
    order: dict[str, int] = {}
    for s in sc:
        totals[s.media_id] = totals.get(s.media_id, 0.0) + s.length
        quality[s.media_id] = quality.get(s.media_id, 0.0) + s.quality * s.length
        order[s.media_id] = s.order
    for c in clips:
        totals.setdefault(c["media_id"], 0.0)
    pairs: dict[tuple[str, str], list[tuple[_Scene, _Scene, float]]] = {}
    for k, m in matches.items():
        s = by_key[k]
        for k2, score in m.items():
            pairs.setdefault((s.media_id, by_key[k2].media_id), []).append((s, by_key[k2], score))
    best: dict[str, dict] = {}
    for (mb, ma), rows in pairs.items():
        if totals.get(mb, 0) <= 0:
            continue
        seen: set[str] = set()
        matched = 0.0
        deltas = []
        scores = []
        for s, t, score in rows:
            if s.key not in seen:
                seen.add(s.key)
                matched += s.length
            deltas.append(s.start - t.start)
            scores.append(score)
        ratio = matched / totals[mb]
        aligned = len(deltas) >= 2 and float(np.std(deltas)) < 0.3
        if ratio >= (CLIP_DUP_RATIO_ALIGNED if aligned else CLIP_DUP_RATIO):
            row = {"of": ma, "score": round(float(np.mean(scores)), 3), "matched": round(ratio, 3), "aligned": aligned}
            if mb not in best or row["matched"] > best[mb]["matched"]:
                best[mb] = row

    # keep exactly one clip of every duplicate set: the longest, then the sharpest, then the first
    def keeper_key(m: str) -> tuple:
        return (-totals.get(m, 0.0), -quality.get(m, 0.0) / max(totals.get(m, 0.0), 1e-6), order.get(m, 0))

    dropped: set[str] = set()
    for mb in sorted(best, key=keeper_key, reverse=True):  # worst first
        ma = best[mb]["of"]
        if ma in dropped or mb in dropped:
            continue
        dropped.add(mb)
        rep.clip_duplicates[mb] = best[mb]
    # a kept clip may only point at another kept clip
    for mb, row in rep.clip_duplicates.items():
        while row["of"] in rep.clip_duplicates:
            row["of"] = rep.clip_duplicates[row["of"]]["of"]
    return rep


def map_range(rep: DuplicateReport, key: str, a: float, b: float) -> list[tuple[str, float, float]]:
    """Source range [a, b] of scene ``key`` mapped onto every duplicate scene (proportional position)."""
    out = []
    if key not in rep.twins or key not in rep.scene_spans:
        return out
    _, s0, s1 = rep.scene_spans[key]
    span = max(1e-6, s1 - s0)
    for k in rep.twins[key]:
        mid, t0, t1 = rep.scene_spans[k]
        f = (t1 - t0) / span
        x = t0 + (max(a, s0) - s0) * f
        y = t0 + (min(b, s1) - s0) * f
        if y - x > 1e-3:
            out.append((mid, round(x, 4), round(min(y, t1), 4)))
    return out


# ------------------------------------------------------------------ footage / music coverage


def footage_seconds(clips: list[dict], photo_shot: float = PHOTO_SHOT) -> float:
    """Usable footage; a photo is worth one shot (``photo_shot`` s – the style's typical shot length)."""
    total = 0.0
    for c in clips:
        sc = (c.get("analysis") or {}).get("scenes")
        if c.get("still"):
            total += min(photo_shot, float(c["duration"]))
        elif sc:
            total += sum(max(0.0, min(float(s["end"]), float(c["duration"])) - float(s["start"])) for s in sc
                         if min(float(s["end"]), float(c["duration"])) - float(s["start"]) >= 0.15)
        else:
            total += float(c["duration"])
    return total


def unique_footage_seconds(clips: list[dict], rep: DuplicateReport | None, photo_shot: float = PHOTO_SHOT) -> float:
    """Footage without whole-clip duplicates and without the second copy of duplicate scenes."""
    if rep is None:
        return footage_seconds(clips, photo_shot)
    keep = [c for c in clips if c["media_id"] not in rep.clip_duplicates]
    total = footage_seconds(keep, photo_shot)
    kept_ids = {c["media_id"] for c in keep}
    stills = {c["media_id"] for c in keep if c.get("still")}

    def worth(key: str) -> float:
        mid, a, b = rep.scene_spans[key]
        return min(photo_shot, b - a) if mid in stills else b - a

    counted: set[str] = set()
    for k in sorted(rep.twins):
        mid, a, b = rep.scene_spans[k]
        if mid not in kept_ids or k in counted:
            continue
        for t in rep.twins[k]:
            if rep.scene_spans[t][0] in kept_ids and t not in counted:
                counted.add(t)
                total -= min(worth(k), worth(t))
        counted.add(k)
    return max(0.0, total)


def videos_target(footage: float, speed: float = 1.0) -> tuple[float, bool]:
    """Edit length for "use all videos" (seconds) and whether it hit ``MAX_EDIT_SECONDS``."""
    t = footage / max(speed, 1e-6) * VIDEOS_FILL
    return (MAX_EDIT_SECONDS, True) if t > MAX_EDIT_SECONDS else (t, False)


def snap_end(t: float, beats: np.ndarray, downbeats: np.ndarray, min_t: float = MIN_EDIT_SECONDS) -> float:
    """Musical end point at or just before ``t``: a downbeat within 4 s, else a beat within 2 s."""
    for grid, window in ((downbeats, 4.0), (beats, 2.0)):
        if grid.size:
            ok = grid[(grid <= t + 1e-6) & (grid >= max(min_t, t - window))]
            if ok.size:
                return float(ok[-1])
    return t


def fmt_s(s: float) -> str:
    s = max(0.0, float(s))
    if s < 60:
        return f"{s:.1f}s"
    m, r = divmod(int(round(s)), 60)
    return f"{m}:{r:02d}"


def describe(c: dict, names: dict[str, str] | None = None) -> list[dict]:
    """Human-readable notices for a coverage dict (shown before generation and on the edit)."""
    names = names or {}
    out: list[dict] = []
    mode = c["duration_mode"]
    music, footage, needed = c["music_seconds"], c["footage_seconds"], c["needed_seconds"]
    if mode == "audio":
        if c["reuse_needed"]:
            out.append({"level": "warn", "text": (
                f"Not enough footage to cover the complete song: {fmt_s(footage)} of "
                f"{'unique ' if c.get('dedupe') else ''}footage for {fmt_s(music)} of music. "
                f"About {fmt_s(needed - footage)} of footage will have to be reused (shown more than once). "
                "Add more clips or choose “Use all videos” to end the video when the footage runs out.")})
        else:
            out.append({"level": "info", "text": f"The edit covers the complete song ({fmt_s(music)}) using "
                                                 f"{fmt_s(min(footage, needed))} of your {fmt_s(footage)} of footage – no footage needs to be reused."})
        missing = c.get("clips_missing") or []
        if missing:
            out.append({"level": "warn", "text": f"{len(missing)} photo(s) did not fit – the song has fewer shots than photos: "
                                                 + ", ".join(names.get(m) or m for m in missing[:5])
                                                 + ". Choose “Use all videos” to give every photo a shot."})
    else:
        edit = c["edit_seconds"]
        every = "Every clip is used" if not c.get("clips_missing") else "Clips are used"
        if c["music"] == "looped":
            out.append({"level": "warn", "text": (
                f"Showing all your footage takes about {fmt_s(edit)} – longer than the song ({fmt_s(music)}) – so the music "
                f"will loop ({c['music_loops']}× in total) under the video.")})
        elif c["music"] == "trimmed":
            out.append({"level": "info", "text": (
                f"{every}. The video will be about {fmt_s(edit)} long, so the song is cut on a beat at "
                f"{fmt_s(edit)} – {fmt_s(music - edit)} of music is left out.")})
        else:
            out.append({"level": "info", "text": f"{every} and the video matches the song length ({fmt_s(edit)})."})
        if c.get("capped"):
            out.append({"level": "warn", "text": f"The footage is longer than {fmt_s(MAX_EDIT_SECONDS)}; the edit is limited to "
                                                 f"{fmt_s(MAX_EDIT_SECONDS)}, so only part of each clip is shown."})
        missing = c.get("clips_missing") or []
        if missing:
            out.append({"level": "warn", "text": f"{len(missing)} clip(s) are too short for this style and could not be placed: "
                                                 + ", ".join(names.get(m) or m for m in missing[:5])})
    if c.get("photos"):
        out.append({"level": "info", "text": f"{c['photos']} photo(s) are included – each is shown as one shot (about "
                                             f"{fmt_s(c.get('photo_shot') or PHOTO_SHOT)}) and repeated only when the footage runs out."})
    dup = c.get("duplicates")
    if dup:
        n_clips, n_scenes = len(dup["clips"]), dup["scene_groups"]
        def nm(m: str, fallback: str) -> str:
            return names.get(m) or fallback or m

        pairs = "; ".join(f"{nm(d['media_id'], d.get('filename', ''))} ≈ {nm(d['of'], d.get('of_filename', ''))}"
                          for d in dup["clips"][:4]) + (" …" if n_clips > 4 else "")
        if c.get("dedupe"):
            if n_clips:
                out.append({"level": "info", "text": f"Duplicate detection: {n_clips} clip(s) repeat footage of another clip and are "
                                                     f"used only once ({pairs})."})
            if n_scenes:
                out.append({"level": "info", "text": f"Duplicate detection: {n_scenes} scene(s) have near-identical footage in another "
                                                     "clip; only one copy of each is used unless footage runs out."})
            if not n_clips and not n_scenes:
                out.append({"level": "info", "text": "Duplicate detection: no duplicate footage found."})
        elif n_clips or n_scenes:
            out.append({"level": "info", "text": f"Duplicate detection is off: {n_clips} clip(s) and {n_scenes} scene(s) look like "
                                                 "duplicates and may appear more than once. Nothing is removed."})
    return out


def coverage(*, mode: str, dedupe: bool, music_seconds: float, footage: float, edit_seconds: float, speed: float,
             capped: bool = False, loops: int = 1, clips_total: int = 0, clips_used: int | None = None,
             clips_missing: list[str] | None = None, duplicates: dict | None = None, reused_seconds: float | None = None,
             photos: int = 0, photo_shot: float = PHOTO_SHOT) -> dict:
    needed = edit_seconds * speed
    if mode == "videos":
        music = "looped" if loops > 1 else ("trimmed" if edit_seconds < music_seconds - 0.5 else "full")
    else:
        music = "full"
    out = {
        "duration_mode": mode, "dedupe": dedupe,
        "music_seconds": round(music_seconds, 3), "footage_seconds": round(footage, 3),
        "needed_seconds": round(needed, 3), "edit_seconds": round(edit_seconds, 3),
        "reuse_needed": needed > footage + 0.05,
        "music": music, "music_loops": loops, "music_cut_seconds": round(max(0.0, music_seconds - edit_seconds), 3) if music == "trimmed" else 0.0,
        "capped": capped, "clips_total": clips_total,
        "clips_used": clips_total if clips_used is None else clips_used,
        "clips_missing": clips_missing or [],
        "photos": photos,
        "photo_shot": round(photo_shot, 3),
        "duplicates": duplicates,
    }
    if reused_seconds is not None:
        out["reused_seconds"] = round(reused_seconds, 3)
    return out


def plan(audio: dict | None, clips: list[dict], *, mode: str, dedupe: bool, trim_silence: bool = False,
         scene_keep: float = 1.0, excluded: set[str] | None = None, names: dict[str, str] | None = None,
         photo_shot: float = PHOTO_SHOT) -> dict:
    """Pre-generation estimate for the UI (speed 1×; slow-motion styles need half the footage)."""
    from app.editor import ai

    if mode not in DURATION_MODES:
        raise ValueError("duration_mode must be 'audio' or 'videos'")
    lead = trail = 0.0
    song = float((audio or {}).get("duration") or 0.0)
    if audio and trim_silence:
        lead, trail = ai.music_silence(audio)
    music = max(0.0, song - lead - trail)
    rep = find_duplicates(clips) if clips else DuplicateReport()
    use = clips
    if clips and (scene_keep < 1.0 or excluded):
        info = ai.analyze_library(clips)
        use, _ = ai.select_scenes(clips, info, scene_keep, excluded, need_seconds=music,
                                  keep_every_clip=(mode == "videos"))
    footage = unique_footage_seconds(use, rep, photo_shot) if dedupe else footage_seconds(use, photo_shot)
    loops = 1
    capped = False
    if mode == "videos":
        edit, capped = videos_target(footage)
        if edit > music + 1e-3 and song > 0:
            loops = int(math.ceil((edit + lead) / song))
    else:
        edit = music
    used_ids = {c["media_id"] for c in use} - (set(rep.clip_duplicates) if dedupe else set())
    c = coverage(mode=mode, dedupe=dedupe, music_seconds=music, footage=footage, edit_seconds=edit, speed=1.0,
                 capped=capped, loops=loops, clips_total=len(clips), clips_used=len(used_ids),
                 duplicates=rep.summary(names), photos=sum(1 for x in use if x.get("still") and x["media_id"] in used_ids),
                 photo_shot=photo_shot)
    c["music_trim"] = {"lead": lead, "trail": trail} if trim_silence else None
    c["messages"] = describe(c, names)
    return c
