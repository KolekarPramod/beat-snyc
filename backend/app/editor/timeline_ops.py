"""Manual editing engine: pure, validated operations on the timeline document.

Model: the main video track is *magnetic* (CapCut-style) – clips are an ordered
sequence without gaps; each clip's ``start`` is derived from the order and the
durations of previous clips. ``duration = (src_out - src_in) / speed``.

The frontend mirrors these operations in ``frontend/src/editor/ops.ts``; both
implementations are checked against ``backend/tests/fixtures/timeline_ops_cases.json``.
"""
from __future__ import annotations

import copy
import uuid
from typing import Any

from app.editor.canvas import DEFAULT_CANVAS, CanvasError, validate_canvas

SCHEMA_VERSION = 1
MIN_CLIP = 0.1
MIN_SPEED, MAX_SPEED = 0.25, 4.0
TRANSITIONS = ("cut", "crossfade", "fade_black", "flash")
FPS_ALLOWED = (24, 25, 30, 50, 60)
FITS = ("blur", "pad", "crop", "smart")  # smart = AI auto reframe (subject-tracking crop)
REFRAME_MODES = ("auto", "center", "manual")
MIN_ZOOM, MAX_ZOOM = 1.0, 3.0
MAX_CLIPS = 2000


class TimelineValidationError(ValueError):
    pass


def _r(x: float, n: int = 6) -> float:
    return round(float(x), n)


def new_clip_id() -> str:
    return uuid.uuid4().hex[:12]


def clips_of(doc: dict) -> list[dict]:
    return doc["tracks"][0]["clips"]


def normalize(doc: dict) -> dict:
    """Recompute derived fields (start, duration, transitions clamps). Returns a copy."""
    d = copy.deepcopy(doc)
    d.setdefault("schema", SCHEMA_VERSION)
    d.setdefault("fit", "blur")
    d.setdefault("outro_fade", 0.0)
    d.setdefault("tracks", [{"id": "v1", "kind": "video", "clips": []}])
    d.setdefault("audio", {"media_id": "", "offset": 0.0, "gain": 1.0, "source_audio_mix": 0.0})
    clips = clips_of(d)
    t = 0.0
    for i, c in enumerate(clips):
        c.setdefault("speed", 1.0)
        c.setdefault("locked", False)
        c.setdefault("edited", False)
        c.setdefault("transition_in", {"type": "cut", "duration": 0.0})
        c["duration"] = _r((c["src_out"] - c["src_in"]) / c["speed"])
        c["start"] = _r(t)
        t += c["duration"]
    for i, c in enumerate(clips):
        tr = c["transition_in"]
        if tr.get("type") not in TRANSITIONS:
            tr["type"] = "cut"
        if i == 0 and tr["type"] == "crossfade":
            tr["type"] = "fade_black"
        if tr["type"] == "cut":
            tr["duration"] = 0.0
        else:
            prev = clips[i - 1]["duration"] if i > 0 else c["duration"]
            limit = 0.45 * min(prev, c["duration"]) if i > 0 else 0.9 * c["duration"]
            tr["duration"] = _r(max(0.0, min(float(tr.get("duration") or 0.0), limit)), 4)
            if tr["duration"] <= 0:
                tr["type"], tr["duration"] = "cut", 0.0
    d["duration"] = _r(t)
    return d


def validate_document(doc: Any, media_durations: dict[str, float], music_ids: set[str] | None = None) -> dict:
    """Validate a client-supplied document; return the normalized version."""
    if not isinstance(doc, dict):
        raise TimelineValidationError("Timeline must be an object")
    if doc.get("schema", SCHEMA_VERSION) != SCHEMA_VERSION:
        raise TimelineValidationError("Unsupported timeline schema version")
    fps = doc.get("fps")
    if fps not in FPS_ALLOWED:
        raise TimelineValidationError(f"fps must be one of {FPS_ALLOWED}")
    try:
        doc["canvas"] = list(validate_canvas(doc.get("canvas") or list(DEFAULT_CANVAS)))
    except CanvasError as e:
        raise TimelineValidationError(str(e)) from e
    if doc.get("fit", "blur") not in FITS:
        raise TimelineValidationError("fit must be smart, blur, pad or crop")
    tracks = doc.get("tracks")
    if not isinstance(tracks, list) or not tracks or not isinstance(tracks[0].get("clips"), list):
        raise TimelineValidationError("Timeline needs a video track with clips")
    clips = tracks[0]["clips"]
    if len(clips) > MAX_CLIPS:
        raise TimelineValidationError("Too many clips")
    seen: set[str] = set()
    for c in clips:
        cid = str(c.get("id", ""))
        if not cid or cid in seen or len(cid) > 64:
            raise TimelineValidationError("Clip ids must be unique non-empty strings")
        seen.add(cid)
        mid = c.get("media_id")
        if mid not in media_durations:
            raise TimelineValidationError(f"Clip {cid} references unknown media")
        try:
            a, b, sp = float(c["src_in"]), float(c["src_out"]), float(c.get("speed", 1.0))
        except (KeyError, TypeError, ValueError) as e:
            raise TimelineValidationError(f"Clip {cid} has invalid source range") from e
        if not MIN_SPEED <= sp <= MAX_SPEED:
            raise TimelineValidationError(f"Clip {cid}: speed must be within {MIN_SPEED}–{MAX_SPEED}")
        mdur = media_durations[mid]
        if a < -1e-6 or b > mdur + 0.05 or b - a <= 0:
            raise TimelineValidationError(f"Clip {cid}: source range {a:.3f}–{b:.3f}s outside media (0–{mdur:.3f}s)")
        if (b - a) / sp < MIN_CLIP - 1e-6:
            raise TimelineValidationError(f"Clip {cid}: shorter than {MIN_CLIP}s")
        c["src_in"], c["src_out"], c["speed"] = max(0.0, a), min(b, mdur), sp
        tr = c.get("transition_in") or {"type": "cut", "duration": 0.0}
        if tr.get("type") not in TRANSITIONS:
            raise TimelineValidationError(f"Clip {cid}: unknown transition")
        c["transition_in"] = {"type": tr["type"], "duration": float(tr.get("duration") or 0.0)}
        c["locked"] = bool(c.get("locked", False))
        c["edited"] = bool(c.get("edited", False))
        if c.get("fit") is not None and c["fit"] not in FITS:
            raise TimelineValidationError(f"Clip {cid}: unknown fit")
        if c.get("reframe") is not None:
            c["reframe"] = _reframe_value(c["reframe"], {})
    audio = doc.get("audio") or {}
    if music_ids is not None and audio.get("media_id") and audio["media_id"] not in music_ids:
        raise TimelineValidationError("Audio references unknown music")
    mix = float(audio.get("source_audio_mix", 0.0) or 0.0)
    if not 0 <= mix <= 1:
        raise TimelineValidationError("source_audio_mix must be within 0–1")
    if "loop" in audio:
        if audio["loop"]:
            audio["loop"] = True  # music repeats under an edit longer than the song
        else:
            audio.pop("loop")
    of = float(doc.get("outro_fade", 0.0) or 0.0)
    if not 0 <= of <= 10:
        raise TimelineValidationError("outro_fade must be within 0–10 s")
    return normalize(doc)


# ---------------------------------------------------------------- reframe


def _reframe_value(cur: Any, op: dict) -> dict:
    """Merge reframe fields from ``op`` into ``cur`` (validated, clamped, rounded)."""
    if cur is not None and not isinstance(cur, dict):
        raise TimelineValidationError("reframe must be an object")
    rf = {"mode": "auto", "x": 0.5, "y": 0.5, "zoom": 1.0, **(cur or {})}
    rf = {k: rf[k] for k in ("mode", "x", "y", "zoom")}
    if "mode" in op:
        rf["mode"] = op["mode"]
    elif "x" in op or "y" in op:
        rf["mode"] = "manual"
    for k in ("x", "y", "zoom"):
        if k in op:
            rf[k] = op[k]
    if rf["mode"] not in REFRAME_MODES:
        raise TimelineValidationError(f"reframe mode must be one of {', '.join(REFRAME_MODES)}")
    try:
        x, y, z = float(rf["x"]), float(rf["y"]), float(rf["zoom"])
    except (TypeError, ValueError) as e:
        raise TimelineValidationError("reframe x, y and zoom must be numbers") from e
    rf["x"] = _r(min(1.0, max(0.0, x)), 4)
    rf["y"] = _r(min(1.0, max(0.0, y)), 4)
    rf["zoom"] = _r(min(MAX_ZOOM, max(MIN_ZOOM, z)), 3)
    return rf


# ---------------------------------------------------------------- operations

def _find(doc: dict, clip_id: str) -> int:
    for i, c in enumerate(clips_of(doc)):
        if c["id"] == clip_id:
            return i
    raise TimelineValidationError(f"Clip {clip_id} not found")


def apply_op(doc: dict, op: dict, media_durations: dict[str, float] | None = None) -> dict:
    """Apply one editing operation and return a new normalized document."""
    d = normalize(doc)
    clips = clips_of(d)
    t = op.get("type")
    md = media_durations or {}

    if t == "move":
        i = _find(d, op["clip_id"])
        c = clips.pop(i)
        j = max(0, min(int(op["to_index"]), len(clips)))
        c["edited"] = True
        clips.insert(j, c)
    elif t == "trim":
        i = _find(d, op["clip_id"])
        c = clips[i]
        a = float(op.get("src_in", c["src_in"]))
        b = float(op.get("src_out", c["src_out"]))
        lim = md.get(c["media_id"], b)
        a = max(0.0, a)
        b = min(lim, b)
        if (b - a) / c["speed"] < MIN_CLIP:
            raise TimelineValidationError("Clip would become too short")
        c["src_in"], c["src_out"], c["edited"] = _r(a, 4), _r(b, 4), True
    elif t == "trim_end_to":
        i = _find(d, op["clip_id"])
        c = clips[i]
        new_dur = float(op["end_time"]) - c["start"]
        if new_dur < MIN_CLIP:
            raise TimelineValidationError("Clip would become too short")
        b = c["src_in"] + new_dur * c["speed"]
        lim = md.get(c["media_id"], b)
        c["src_out"], c["edited"] = _r(min(b, lim), 4), True
    elif t == "split":
        i = _find(d, op["clip_id"])
        c = clips[i]
        local = float(op["time"]) - c["start"]
        if local < MIN_CLIP or c["duration"] - local < MIN_CLIP:
            raise TimelineValidationError("Split point too close to clip edge")
        cut_src = _r(c["src_in"] + local * c["speed"], 4)
        second = copy.deepcopy(c)
        second["id"] = op.get("new_id") or new_clip_id()
        second["src_in"] = cut_src
        second["transition_in"] = {"type": "cut", "duration": 0.0}
        second["edited"] = True
        c["src_out"] = cut_src
        c["edited"] = True
        clips.insert(i + 1, second)
    elif t == "duplicate":
        i = _find(d, op["clip_id"])
        dup = copy.deepcopy(clips[i])
        dup["id"] = op.get("new_id") or new_clip_id()
        dup["edited"] = True
        dup["locked"] = False
        dup["transition_in"] = {"type": "cut", "duration": 0.0}
        clips.insert(i + 1, dup)
    elif t == "replace":
        i = _find(d, op["clip_id"])
        c = clips[i]
        mid = op["media_id"]
        if mid not in md:
            raise TimelineValidationError("Unknown media for replace")
        need = c["duration"] * c["speed"]
        mdur = md[mid]
        a = float(op.get("src_in", 0.0))
        speed = c["speed"]
        if need > mdur:
            speed = mdur / c["duration"]
            if speed < MIN_SPEED:
                raise TimelineValidationError("Replacement clip is too short for this slot")
            a, need = 0.0, mdur
        a = max(0.0, min(a, mdur - need))
        c.update(media_id=mid, src_in=_r(a, 4), src_out=_r(a + need, 4), speed=_r(speed, 4), edited=True)
        c.pop("scene_index", None)
    elif t == "delete":
        clips.pop(_find(d, op["clip_id"]))
    elif t == "insert":
        mid = op["media_id"]
        if md and mid not in md:
            raise TimelineValidationError("Unknown media for insert")
        a, b = float(op["src_in"]), float(op["src_out"])
        if md:
            b = min(b, md[mid])
        sp = float(op.get("speed", 1.0))
        if (b - a) / sp < MIN_CLIP:
            raise TimelineValidationError("Inserted clip too short")
        clip = {"id": op.get("new_id") or new_clip_id(), "media_id": mid, "src_in": _r(a, 4), "src_out": _r(b, 4),
                "speed": sp, "locked": False, "edited": True, "transition_in": {"type": "cut", "duration": 0.0},
                "start": 0.0, "duration": 0.0}
        clips.insert(max(0, min(int(op.get("index", len(clips))), len(clips))), clip)
    elif t == "set_speed":
        i = _find(d, op["clip_id"])
        c = clips[i]
        sp = float(op["speed"])
        if not MIN_SPEED <= sp <= MAX_SPEED:
            raise TimelineValidationError(f"Speed must be within {MIN_SPEED}–{MAX_SPEED}")
        dur = c["duration"]
        lim = md.get(c["media_id"], c["src_in"] + dur * sp)
        b = min(c["src_in"] + dur * sp, lim)  # keep timeline duration when footage allows
        if (b - c["src_in"]) / sp < MIN_CLIP:
            raise TimelineValidationError("Not enough footage at this speed")
        c["speed"], c["src_out"], c["edited"] = sp, _r(b, 4), True
    elif t == "set_transition":
        i = _find(d, op["clip_id"])
        if op["transition"] not in TRANSITIONS:
            raise TimelineValidationError("Unknown transition")
        clips[i]["transition_in"] = {"type": op["transition"], "duration": float(op.get("duration", 0.0))}
        clips[i]["edited"] = True
    elif t == "set_lock":
        i = _find(d, op["clip_id"])
        clips[i]["locked"] = bool(op["locked"])
    elif t == "set_reframe":
        c = clips[_find(d, op["clip_id"])]
        if "fit" in op:
            if op["fit"] is None:
                c.pop("fit", None)
            elif op["fit"] not in FITS:
                raise TimelineValidationError("Unknown fit")
            else:
                c["fit"] = op["fit"]
        if any(k in op for k in ("mode", "x", "y", "zoom")):
            c["reframe"] = _reframe_value(c.get("reframe"), op)
        c["edited"] = True
    elif t == "set_doc":
        if "fit" in op and op["fit"] not in FITS:
            raise TimelineValidationError("Unknown fit")
        for k in ("fit", "outro_fade", "fps"):
            if k in op:
                d[k] = op[k]
        if "canvas" in op:
            try:
                d["canvas"] = list(validate_canvas(op["canvas"]))
            except CanvasError as e:
                raise TimelineValidationError(str(e)) from e
        if "source_audio_mix" in op:
            d["audio"]["source_audio_mix"] = float(op["source_audio_mix"])
    else:
        raise TimelineValidationError(f"Unknown operation '{t}'")
    return normalize(d)


def snap_time(t: float, targets: list[float], tolerance: float) -> float:
    best, bd = t, tolerance
    for x in targets:
        dd = abs(x - t)
        if dd <= bd:
            best, bd = x, dd
    return best
