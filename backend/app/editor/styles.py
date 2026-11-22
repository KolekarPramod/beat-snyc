"""Editing style presets. All fields can be overridden via API ``params``."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from typing import Any

from app.editor.canvas import CanvasError, validate_canvas

ALTERNATIVE_VARIANTS = ("cinematic", "balanced", "energetic")
TRANSITIONS = ("cut", "crossfade", "fade_black", "flash")


@dataclass(frozen=True)
class StylePreset:
    name: str
    label: str
    description: str
    beats_per_cut: dict[str, int] = field(default_factory=lambda: {"low": 4, "mid": 2, "high": 2})
    min_shot: float = 0.6
    max_shot: float = 5.0
    prefer_downbeats: bool = True
    w_quality: float = 1.0
    w_motion: float = 1.0
    w_variety: float = 1.0
    w_repetition: float = 1.0
    w_continuity: float = 0.5
    speed: float = 1.0
    min_speed: float = 0.5
    transition_section: str = "crossfade"
    transition_low: str = "cut"
    transition_high: str = "cut"
    transition_beats: float = 0.5
    intro_fade: bool = False
    outro_fade: float = 0.0
    canvas: tuple[int, int] = (3840, 2160)
    fit: str = "blur"  # blur | pad | crop | smart
    # ---- AI editing (all off by default; enabled through ``params`` / the ``ai`` options)
    scene_keep: float = 1.0  # scene selection: fraction of ranked footage kept (1 = everything)
    w_rank: float = 0.0  # smart clip ranking bonus
    w_highlight: float = 0.0  # highlight detection bonus on strong / high-energy beats
    w_intensity: float = 0.0  # beat-intensity matching (per-beat intensity vs shot intensity)
    avoid_silence: bool = False  # silence removal: skip silent moments in clip audio
    trim_silence: bool = False  # silence removal: skip leading / trailing silence of the song

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["canvas"] = list(self.canvas)
        return d


PRESETS: dict[str, StylePreset] = {
    "cinematic": StylePreset(
        "cinematic", "Cinematic", "Long, smooth shots; crossfades on phrase changes; gentle motion.",
        beats_per_cut={"low": 8, "mid": 4, "high": 4}, min_shot=1.4, max_shot=8.0,
        w_quality=1.4, w_motion=0.7, w_variety=1.0, w_continuity=1.0,
        transition_section="crossfade", transition_low="crossfade", transition_beats=1.0,
        intro_fade=True, outro_fade=1.5,
    ),
    "balanced": StylePreset(
        "balanced", "Balanced", "Cuts every 2–4 beats following energy; crossfades between sections.",
        beats_per_cut={"low": 4, "mid": 2, "high": 2}, min_shot=0.6, max_shot=5.0,
        w_quality=1.0, w_motion=1.0, w_variety=1.0,
        transition_section="crossfade", transition_low="cut", transition_beats=0.5, outro_fade=1.0,
    ),
    "energetic": StylePreset(
        "energetic", "Energetic", "Fast cuts on every beat in high energy; action shots on strong beats; flashes on drops.",
        beats_per_cut={"low": 2, "mid": 2, "high": 1}, min_shot=0.3, max_shot=3.0,
        w_quality=0.8, w_motion=1.6, w_variety=1.2,
        transition_section="flash", transition_low="cut", transition_beats=0.25, outro_fade=0.5,
    ),
    "travel": StylePreset(
        "travel", "Travel montage", "Varied scenery, medium pacing, maximum clip variety.",
        beats_per_cut={"low": 4, "mid": 4, "high": 2}, min_shot=0.8, max_shot=6.0,
        w_variety=1.8, w_continuity=0.8, transition_section="crossfade", transition_low="crossfade", transition_beats=0.5,
        outro_fade=1.0,
    ),
    "slowmo": StylePreset(
        "slowmo", "Slow motion", "Half-speed footage, long shots, soft transitions.",
        beats_per_cut={"low": 8, "mid": 4, "high": 4}, min_shot=1.6, max_shot=8.0, speed=0.5, min_speed=0.25,
        w_motion=0.9, transition_section="crossfade", transition_low="crossfade", transition_beats=1.0,
        intro_fade=True, outro_fade=1.5,
    ),
    "reels": StylePreset(
        "reels", "Social media reels", "Vertical 9:16, punchy beat cuts, flashes on drops.",
        beats_per_cut={"low": 2, "mid": 2, "high": 1}, min_shot=0.35, max_shot=2.5,
        w_motion=1.4, w_variety=1.3, transition_section="flash", transition_beats=0.25,
        canvas=(2160, 3840), fit="crop",
    ),
}

_NUMERIC = {"min_shot", "max_shot", "w_quality", "w_motion", "w_variety", "w_repetition", "w_continuity",
            "speed", "min_speed", "transition_beats", "outro_fade", "scene_keep", "w_rank", "w_highlight", "w_intensity"}
_BOOL = {"prefer_downbeats", "intro_fade", "avoid_silence", "trim_silence"}

# Strength of each AI feature when switched on from the UI / ``ai`` options.
AI_DEFAULTS = {"scene_keep": 0.75, "w_rank": 0.8, "w_highlight": 1.0, "w_intensity": 1.0}


def ai_params(ai: dict[str, Any] | None) -> dict[str, Any]:
    """Translate user-facing AI switches into preset parameter overrides.

    ``ai`` = {scene_selection: bool, scene_keep: 0.3–1, highlights: bool, ranking: bool,
    intensity: bool, remove_silence: bool, trim_music_silence: bool}
    """
    if not ai:
        return {}
    out: dict[str, Any] = {}
    if ai.get("scene_selection"):
        out["scene_keep"] = float(ai.get("scene_keep") or AI_DEFAULTS["scene_keep"])
    if ai.get("ranking"):
        out["w_rank"] = AI_DEFAULTS["w_rank"]
    if ai.get("highlights"):
        out["w_highlight"] = AI_DEFAULTS["w_highlight"]
    if ai.get("intensity"):
        out["w_intensity"] = AI_DEFAULTS["w_intensity"]
    if ai.get("remove_silence"):
        out["avoid_silence"] = True
    if ai.get("trim_music_silence"):
        out["trim_silence"] = True
    return out


def resolve_preset(name: str, params: dict[str, Any] | None = None) -> StylePreset:
    if name not in PRESETS:
        raise ValueError(f"Unknown preset '{name}'. Choose one of: {', '.join(PRESETS)}")
    p = PRESETS[name]
    if not params:
        return p
    upd: dict[str, Any] = {}
    for k, v in params.items():
        if v is None:
            continue
        if k in _NUMERIC:
            upd[k] = float(v)
        elif k == "beats_per_cut" and isinstance(v, dict):
            bpc = dict(p.beats_per_cut)
            for band in ("low", "mid", "high"):
                if band in v:
                    bpc[band] = int(max(1, min(32, int(v[band]))))
            upd[k] = bpc
        elif k in _BOOL:
            upd[k] = bool(v)
        elif k in ("transition_section", "transition_low", "transition_high"):
            if v not in TRANSITIONS:
                raise ValueError(f"Invalid transition '{v}'")
            upd[k] = v
        elif k == "fit":
            if v not in ("blur", "pad", "crop", "smart"):
                raise ValueError("fit must be smart, blur, pad or crop")
            upd[k] = v
        elif k == "canvas":
            try:
                upd[k] = validate_canvas(v)
            except CanvasError as e:
                raise ValueError(str(e)) from e
    p = replace(p, **upd)
    if not 0.1 <= p.min_shot <= p.max_shot <= 30:
        raise ValueError("Require 0.1 <= min_shot <= max_shot <= 30")
    if not 0.25 <= p.speed <= 4:
        raise ValueError("speed must be within 0.25–4")
    if not 0.2 <= p.scene_keep <= 1.0:
        raise ValueError("scene_keep must be within 0.2–1")
    for k in ("w_rank", "w_highlight", "w_intensity"):
        if not 0 <= getattr(p, k) <= 5:
            raise ValueError(f"{k} must be within 0–5")
    return p
