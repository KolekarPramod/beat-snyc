"""Project output formats: aspect ratios x resolution tiers -> canvas dimensions.

A canvas is the timeline's frame size in pixels (always even, upright). Export
and preview sizes are derived from it, so any aspect ratio renders correctly.
"""
from __future__ import annotations

import math

ASPECTS: dict[str, tuple[int, int]] = {
    "16:9": (16, 9),
    "9:16": (9, 16),
    "1:1": (1, 1),
    "4:5": (4, 5),
    "4:3": (4, 3),
    "21:9": (21, 9),
}
ASPECT_LABELS = {
    "16:9": "Widescreen · YouTube",
    "9:16": "Vertical · Reels, TikTok, Shorts",
    "1:1": "Square · Instagram feed",
    "4:5": "Portrait · Instagram feed",
    "4:3": "Classic TV",
    "21:9": "Cinematic ultrawide",
}
# resolution tier -> (long side, short side) bounding box of a 16:9 frame
TIERS: dict[str, tuple[int, int]] = {
    "720p": (1280, 720),
    "1080p": (1920, 1080),
    "1440p": (2560, 1440),
    "2160p": (3840, 2160),
}
TIER_LABELS = {"720p": "HD 720p", "1080p": "Full HD 1080p", "1440p": "QHD 1440p", "2160p": "4K UHD 2160p"}
FPS_ALLOWED = (24, 25, 30, 50, 60)
DEFAULT_ASPECT = "16:9"
# "original": the canvas follows the footage's own aspect ratio (resolved from the clips, see footage_ratio)
ORIGINAL = "original"
DEFAULT_TIER = "2160p"
DEFAULT_CANVAS = (3840, 2160)

MIN_SIDE = 128
MAX_SIDE = 4096  # NVENC H.264 limit
MAX_PIXELS = 3840 * 2160
MAX_RATIO = 3.0


class CanvasError(ValueError):
    pass


def _even(x: float) -> int:
    # round half up (same as JavaScript Math.round, so frontend and backend agree)
    return max(2, int(math.floor(x / 2.0 + 0.5)) * 2)


def fit_box(ratio: float, box_w: int, box_h: int) -> tuple[int, int]:
    """Largest even (w, h) with w/h == ratio inside the box."""
    if box_w / box_h >= ratio:
        h = box_h
        w = h * ratio
    else:
        w = box_w
        h = w / ratio
    return _even(w), _even(h)


def dims_for_ratio(ratio: float, tier: str) -> tuple[int, int]:
    if tier not in TIERS:
        raise CanvasError(f"Unknown resolution '{tier}'. Choose one of: {', '.join(TIERS)}")
    long, short = TIERS[tier]
    box = (long, short) if ratio >= 1 else (short, long)
    return fit_box(ratio, *box)


def dims_for(aspect: str, tier: str) -> tuple[int, int]:
    if aspect not in ASPECTS:
        raise CanvasError(f"Unknown aspect ratio '{aspect}'. Choose one of: {', '.join(ASPECTS)}")
    a, b = ASPECTS[aspect]
    return dims_for_ratio(a / b, tier)


def footage_ratio(sizes: list[tuple[int, int, float]]) -> float | None:
    """Dominant aspect ratio of the footage: (upright width, height, weight e.g. duration) per clip.

    Clips are grouped by aspect (preset names within 1 %, else w/h to 2 decimals); the group
    with the largest total weight wins. The result is clamped to the canvas limits (1:3 – 3:1).
    """
    groups: dict[str, list[float]] = {}
    for w, h, weight in sizes:
        if w <= 0 or h <= 0:
            continue
        r = w / h
        name = aspect_of(w, h)
        key = name if name != "custom" else f"{r:.2f}"
        g = groups.setdefault(key, [0.0, 0.0, r if name == "custom" else ASPECTS[name][0] / ASPECTS[name][1]])
        g[0] += max(0.1, float(weight))
        g[1] += 1
    if not groups:
        return None
    _, _, ratio = max(groups.values(), key=lambda g: (g[0], g[1]))
    return min(MAX_RATIO, max(1 / MAX_RATIO, ratio))


def aspect_of(w: int, h: int) -> str:
    """Name of the preset aspect closest to w:h (within 1%), else 'custom'."""
    r = w / h
    for name, (a, b) in ASPECTS.items():
        if abs(r - a / b) / (a / b) < 0.01:
            return name
    return "custom"


def tier_of(w: int, h: int) -> str:
    """Resolution tier the canvas belongs to (exact match, else the closest pixel count)."""
    for name in TIERS:
        if dims_for_ratio(w / h, name) == (w, h):
            return name

    def px(name: str) -> int:
        a, b = dims_for_ratio(w / h, name)
        return a * b

    return min(TIERS, key=lambda n: abs(px(n) - w * h))


def validate_canvas(canvas: object) -> tuple[int, int]:
    try:
        w, h = int(canvas[0]), int(canvas[1])  # type: ignore[index]
        if [w, h] != [float(canvas[0]), float(canvas[1])]:  # type: ignore[index]
            raise ValueError
    except (TypeError, ValueError, IndexError, KeyError) as e:
        raise CanvasError("Canvas must be [width, height] in whole pixels") from e
    if w % 2 or h % 2:
        raise CanvasError("Canvas width and height must be even")
    if min(w, h) < MIN_SIDE or max(w, h) > MAX_SIDE:
        raise CanvasError(f"Canvas sides must be within {MIN_SIDE}–{MAX_SIDE} px")
    if w * h > MAX_PIXELS:
        raise CanvasError("Canvas larger than 4K UHD (3840×2160 pixels)")
    if max(w / h, h / w) > MAX_RATIO + 1e-9:
        raise CanvasError("Canvas aspect ratio must be between 1:3 and 3:1")
    return w, h


def scale_to_tier(canvas: tuple[int, int] | list[int], tier: str) -> tuple[int, int]:
    """Export size: the canvas aspect fitted into a resolution tier ('project' keeps it as is)."""
    w, h = int(canvas[0]), int(canvas[1])
    if tier == "project":
        return w, h
    name = aspect_of(w, h)
    if name != "custom":  # use the exact ratio (a rounded 21:9 canvas would drift by a pixel or two)
        return dims_for(name, tier)
    return dims_for_ratio(w / h, tier)


def scale_short(canvas: tuple[int, int] | list[int], short: int) -> tuple[int, int]:
    """Preview size: short side == ``short``."""
    w, h = int(canvas[0]), int(canvas[1])
    s = short / min(w, h)
    return _even(w * s), _even(h * s)


def resolve_format(settings: dict | None) -> dict:
    """Normalized output format from project settings (legacy projects default to 16:9 4K)."""
    s = settings or {}
    fps = int(s.get("fps") or 30)
    if fps not in FPS_ALLOWED:
        fps = 30
    if s.get("canvas"):
        w, h = validate_canvas(s["canvas"])
    else:
        w, h = DEFAULT_CANVAS
    fit = s.get("fit") if s.get("fit") in ("blur", "pad", "crop", "smart") else None
    return {"canvas": [w, h], "aspect": aspect_of(w, h), "resolution": s.get("resolution") or tier_of(w, h), "fps": fps,
            "fit": fit, "explicit": bool(s.get("canvas")), "match_source": bool(s.get("match_source"))}


def build_format(aspect: str | None, resolution: str | None, fps: int | None, fit: str | None,
                 canvas: list[int] | None = None, source_ratio: float | None = None) -> dict:
    """Validate a requested format (aspect+tier or an explicit canvas) into project settings.

    ``aspect == "original"`` keeps the footage's aspect ratio: the canvas is sized from
    ``source_ratio`` (see footage_ratio) or, before any clip is known, a 16:9 placeholder that is
    replaced once the clips are in (``match_source`` stays set until another aspect is chosen).
    """
    if fps is not None and fps not in FPS_ALLOWED:
        raise CanvasError(f"fps must be one of {', '.join(map(str, FPS_ALLOWED))}")
    if fit is not None and fit not in ("blur", "pad", "crop", "smart"):
        raise CanvasError("fit must be smart, blur, pad or crop")
    match = aspect == ORIGINAL and canvas is None
    if canvas is not None:
        w, h = validate_canvas(canvas)
        tier = resolution if resolution in TIERS else tier_of(w, h)
    elif match:
        tier = resolution or DEFAULT_TIER
        w, h = dims_for_ratio(source_ratio, tier) if source_ratio else dims_for(DEFAULT_ASPECT, tier)
    else:
        tier = resolution or DEFAULT_TIER
        w, h = dims_for(aspect or DEFAULT_ASPECT, tier)
    out: dict = {"canvas": [w, h], "aspect": aspect_of(w, h), "resolution": tier, "match_source": match}
    if fps is not None:
        out["fps"] = fps
    if fit is not None:
        out["fit"] = fit
    return out


def catalog() -> dict:
    """Everything the New Project wizard needs (one source of truth for dimensions)."""
    return {
        "aspects": [{"id": ORIGINAL, "ratio": None, "label": "Keep the original shape of your footage", "dims": {}}]
        + [{"id": k, "ratio": list(v), "label": ASPECT_LABELS[k],
            "dims": {t: list(dims_for(k, t)) for t in TIERS}} for k, v in ASPECTS.items()],
        "resolutions": [{"id": t, "label": TIER_LABELS[t]} for t in TIERS],
        "fps": list(FPS_ALLOWED),
        "fits": [
            {"id": "smart", "label": "AI auto reframe", "description": "Tracks the subject and crops to fill the frame"},
            {"id": "blur", "label": "Fit + blurred background", "description": "Whole shot visible over a blurred fill"},
            {"id": "pad", "label": "Letterbox", "description": "Whole shot visible with black bars"},
            {"id": "crop", "label": "Center crop", "description": "Fill the frame, cropping around the center"},
        ],
        "defaults": {"aspect": DEFAULT_ASPECT, "resolution": DEFAULT_TIER, "fps": 30, "fit": "smart"},
    }
