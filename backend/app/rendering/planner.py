"""Render planner: timeline document -> frame-exact list of pieces.

Transition semantics (documented in README):
* ``crossfade`` (duration d) on clip *i*: the first d seconds of clip *i* blend the
  continuation of clip *i-1* (past its out-point; last frame is held if the
  source ends) into the head of clip *i*. The cut point stays on the beat.
* ``fade_black``: clip *i-1* fades out over d/2, clip *i* fades in over d/2
  (a first clip just fades in over d).
* ``flash``: clip *i* fades in from white over d.
* ``outro_fade``: the last clip fades to black over that many seconds.

Framing: each source carries its fit (clip override or the document's) and,
for ``smart`` (AI auto reframe), the crop path in piece time computed from the
clip's subject track (``framing``) or its manual/center reframe setting.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field


@dataclass
class Source:
    media_id: str
    src_in: float
    speed: float
    fit: str = ""  # "" = encoder default (document fit)
    zoom: float = 1.0
    path: list = field(default_factory=list)  # smart reframe keyframes [[piece_t, x, y], ...]


@dataclass
class Piece:
    index: int
    kind: str  # body | xfade
    frames: int
    start_frame: int
    a: Source
    b: Source | None = None
    fade_in: tuple[str, int] | None = None  # (color, frames)
    fade_out: tuple[str, int] | None = None
    audio_clip: int = 0  # index of the clip whose source audio plays here

    def key(self, settings_sig: str) -> str:
        blob = json.dumps({"p": asdict(self), "s": settings_sig}, sort_keys=True, default=str)
        return hashlib.sha1(blob.encode()).hexdigest()[:16]


@dataclass
class RenderPlan:
    fps: int
    total_frames: int
    pieces: list[Piece] = field(default_factory=list)
    clip_frames: list[tuple[int, int]] = field(default_factory=list)  # (start_frame, frames) per clip

    @property
    def duration(self) -> float:
        return self.total_frames / self.fps


def _clamp_in(t: float, media_id: str, durations: dict[str, float] | None) -> float:
    """Ensure at least ~0.2 s of decodable source after the seek point (last frames are held)."""
    if durations and media_id in durations:
        return max(0.0, min(t, durations[media_id] - 0.2))
    return max(0.0, t)


def _source(clip: dict, doc: dict, src_in: float, frames: int, fps: int, framing: dict | None) -> Source:
    from app.video.reframe import piece_path

    speed = float(clip.get("speed", 1.0))
    fit = clip.get("fit") or doc.get("fit") or "blur"
    if fit != "smart":
        return Source(clip["media_id"], src_in, speed, fit=fit if clip.get("fit") else "")
    rf = clip.get("reframe") or {}
    mode = rf.get("mode", "auto")
    zoom = float(rf.get("zoom", 1.0) or 1.0)
    if mode == "manual":
        path = [[0.0, float(rf.get("x", 0.5)), float(rf.get("y", 0.5))]]
    elif mode == "center":
        path = [[0.0, 0.5, 0.5]]
    else:
        path = piece_path((framing or {}).get(clip["media_id"]), src_in, speed, frames / fps)
    return Source(clip["media_id"], src_in, speed, fit="smart", zoom=round(zoom, 3), path=path)


def plan_render(doc: dict, fps: int | None = None, media_durations: dict[str, float] | None = None,
                framing: dict[str, dict] | None = None) -> RenderPlan:
    """``framing``: media_id -> subject track ``{t, x, y}`` (from video analysis) for smart reframe."""
    fps = int(fps or doc["fps"])
    clips = doc["tracks"][0]["clips"]
    if not clips:
        raise ValueError("Timeline is empty – nothing to render")
    bounds = []
    for c in clips:
        s = int(round(c["start"] * fps))
        e = int(round((c["start"] + c["duration"]) * fps))
        bounds.append((s, e))
    # make contiguous (magnetic track) – guards against float drift
    fixed = []
    cur = 0
    for s, e in bounds:
        n = max(0, e - s)
        fixed.append((cur, n))
        cur += n
    total = cur
    if total <= 0:
        raise ValueError("Timeline has zero duration")

    fade_out_frames = [0] * len(clips)
    fade_out_color = ["black"] * len(clips)
    for i, c in enumerate(clips):
        tr = c.get("transition_in") or {}
        if i > 0 and tr.get("type") == "fade_black":
            fade_out_frames[i - 1] = int(round(tr["duration"] / 2 * fps))
    of = float(doc.get("outro_fade") or 0.0)
    if of > 0:
        fade_out_frames[-1] = max(fade_out_frames[-1], int(round(of * fps)))

    plan = RenderPlan(fps=fps, total_frames=total, clip_frames=fixed)
    idx = 0
    for i, c in enumerate(clips):
        start_f, n = fixed[i]
        if n <= 0:
            continue
        tr = c.get("transition_in") or {"type": "cut", "duration": 0.0}
        speed = float(c.get("speed", 1.0))
        consumed = 0
        fade_in = None
        if tr["type"] == "crossfade" and i > 0 and fixed[i - 1][1] > 0:
            tf = min(int(round(tr["duration"] * fps)), n - 1)
            if tf >= 2:
                prev = clips[i - 1]
                plan.pieces.append(Piece(
                    index=idx, kind="xfade", frames=tf, start_frame=start_f,
                    a=_source(prev, doc, _clamp_in(float(prev["src_out"]), prev["media_id"], media_durations), tf, fps, framing),
                    b=_source(c, doc, float(c["src_in"]), tf, fps, framing), audio_clip=i,
                ))
                idx += 1
                consumed = tf
        elif tr["type"] == "fade_black":
            k = int(round((tr["duration"] if i == 0 else tr["duration"] / 2) * fps))
            if k > 0:
                fade_in = ("black", min(k, n))
        elif tr["type"] == "flash":
            k = int(round(tr["duration"] * fps))
            if k > 0:
                fade_in = ("white", min(k, n))
        body_frames = n - consumed
        fo = fade_out_frames[i]
        plan.pieces.append(Piece(
            index=idx, kind="body", frames=body_frames, start_frame=start_f + consumed,
            a=_source(c, doc, _clamp_in(float(c["src_in"]) + consumed / fps * speed, c["media_id"], media_durations), body_frames, fps, framing),
            fade_in=fade_in, fade_out=(fade_out_color[i], min(fo, body_frames)) if fo > 0 else None, audio_clip=i,
        ))
        idx += 1
    assert sum(p.frames for p in plan.pieces) == total
    return plan
