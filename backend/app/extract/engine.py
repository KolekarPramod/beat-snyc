"""Clip extraction engine (pure: numpy in, plain dicts out).

Pipeline per source video
1. per-sample signals (~4 Hz, from the cached analysis decode): sharpness, exposure, contrast,
   colour, camera motion (global optical flow), subject motion (residual flow), faces/people,
   black frames, gradual transitions (histogram jumps inside a shot);
2. candidate windows of the requested length, strictly inside one detected scene and away
   from its edges (cuts, dissolves);
3. hard rejection of black / blurry / transition / low-quality windows;
4. scoring per extraction mode (cinematic, action, balanced, scene-based);
5. greedy selection: best first, no overlaps, optional duplicate removal (tiny-image
   correlation + colour histogram), up to the requested count;
6. shot classification, tags and a one-line description from the measured signals plus the
   (optional) object detections.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

MODES = ("cinematic", "action", "balanced", "scene")
EDGE_PAD_S = 0.35  # stay this far from scene boundaries (cuts / dissolve tails)
MIN_CLIP_S = 1.0
FULL_SCENE = 0.0  # ExtractSettings.duration == 0: every clip is one whole scene (cut exactly at the scene changes)
MAX_SCENE_CLIP_S = 1800.0  # a single take longer than this is cut after 30 minutes
BLUR_ABS = 35.0  # Laplacian variance @320 px (same scale as video.segments)
SHAKE = 0.35
CAM_MOVING = 0.025  # frame widths / s of global motion that counts as a camera move
OBJECT_MIN_AREA = 0.02  # fraction of the frame an object box must cover to be tagged


@dataclass
class ExtractSettings:
    duration: float = 5.0
    mode: str = "balanced"
    count: int | None = 20  # None = all
    min_quality: float = 0.35  # 0..1
    dedupe: bool = True

    @property
    def full_scene(self) -> bool:
        return self.duration <= 0

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        d = float(self.duration or 0.0)
        self.duration = FULL_SCENE if d <= 0 else float(min(120.0, max(MIN_CLIP_S, d)))
        self.min_quality = float(min(1.0, max(0.0, self.min_quality)))
        if self.count is not None:
            self.count = max(1, int(self.count))


@dataclass
class SourceInput:
    media_id: str
    name: str
    duration: float
    fps: float  # original frame rate (timestamps snap to its frame grid)
    scenes: list[dict]  # video analysis segments: {"index", "start", "end", …}
    samples: dict[str, np.ndarray]  # features.load_samples()
    objects: dict | None = None  # features.ensure_objects()


@dataclass
class Result:
    clips: list[dict] = field(default_factory=list)
    summary: dict = field(default_factory=dict)


# ------------------------------------------------------------------ helpers
def _clip01(x: np.ndarray | float) -> np.ndarray | float:
    return np.clip(x, 0.0, 1.0)


def _sharp_score(v: np.ndarray) -> np.ndarray:
    return np.clip((np.log(np.maximum(v, 1.0)) - math.log(20)) / (math.log(500) - math.log(20)), 0, 1)


def _light_score(b: np.ndarray) -> np.ndarray:
    out = np.ones_like(b)
    lo = b < 45
    out[lo] = np.maximum(0.0, (b[lo] - 12) / 33.0) * 0.8
    hi = b > 215
    out[hi] = np.maximum(0.0, 1 - (b[hi] - 215) / 40.0)
    return out


def _snap(t: float, fps: float) -> float:
    return round(round(t * fps) / fps, 4) if fps > 0 else round(t, 4)


def _ncc(a: np.ndarray, b: np.ndarray) -> float:
    a = a.astype(np.float32).ravel()
    b = b.astype(np.float32).ravel()
    a -= a.mean()
    b -= b.mean()
    den = float(np.linalg.norm(a) * np.linalg.norm(b))
    if den < 1e-6:  # flat frames: equal if their brightness is equal
        return 1.0 if abs(float(a.mean() - b.mean())) < 4 else 0.0
    return float(a @ b / den)


class _Signals:
    """Per-sample derived signals for one source."""

    def __init__(self, s: dict[str, np.ndarray]):
        self.t = s["times"].astype(float)
        n = len(self.t)
        self.n = n
        sharp = s["sharpness"].astype(float)
        bright = s["brightness"].astype(float)
        contrast = s["contrast"].astype(float)
        gdx, gdy = s["gdx"].astype(float), s["gdy"].astype(float)
        motion = s["motion"].astype(float)
        hists = s["hists"].reshape(n, 8, 4, 4) if n else np.zeros((0, 8, 4, 4))
        # blur is judged against an absolute floor *and* this video's own typical sharpness
        # (shallow-depth-of-field footage is legitimately soft)
        med = float(np.median(sharp)) if n else 0.0
        self.blur_thr = min(BLUR_ABS, 0.4 * med) if med > 0 else BLUR_ABS
        self.blurry = sharp < self.blur_thr
        self.sharp = 0.6 * _sharp_score(sharp) + 0.4 * np.clip(sharp / max(1.0, 1.5 * med), 0, 1)
        self.bright = bright
        self.light = _light_score(bright)
        self.black = (bright < 18) & (contrast < 10)
        self.dark = bright < 40
        self.contrast = contrast
        self.contrast_n = np.clip(contrast / 60.0, 0, 1)
        self.gdx, self.gdy = gdx, gdy
        self.cam = np.hypot(gdx, gdy)
        jit = np.zeros(n)
        if n > 1:
            jit[1:] = np.hypot(np.diff(gdx), np.diff(gdy))
        self.jitter = jit
        self.motion = motion
        self.resid = np.maximum(0.0, motion - self.cam)
        # robust per-video normalization of motion (works for calm and hectic footage alike)
        lo, hi = (np.percentile(motion, [20, 95]) if n else (0.0, 1.0))
        self.motion_n = np.clip((motion - lo) / max(1e-6, hi - lo), 0, 1)
        rlo, rhi = (np.percentile(self.resid, [20, 95]) if n else (0.0, 1.0))
        self.resid_n = np.clip((self.resid - rlo) / max(1e-6, rhi - rlo), 0, 1)
        sat_w = np.array([0.125, 0.375, 0.625, 0.875])
        self.sat = (hists.sum(axis=(1, 3)) * sat_w).sum(axis=1) if n else np.zeros(0)
        hue = (hists[:, :, 1:, :].sum(axis=(2, 3))) if n else np.zeros((0, 8))  # saturated pixels per hue bin
        hue_tot = hue.sum(axis=1) + 1e-6
        self.warm = (hue[:, 0] + hue[:, 1] + hue[:, 7]) / hue_tot if n else np.zeros(0)
        self.green = (hue[:, 2] + hue[:, 3]) / hue_tot if n else np.zeros(0)
        self.blue = (hue[:, 4] + hue[:, 5]) / hue_tot if n else np.zeros(0)
        self.hists = s["hists"].astype(np.float32)
        # gradual transitions / flashes: a histogram jump inside a shot that ordinary motion does not explain
        d = np.zeros(n)
        if n > 1:
            d[1:] = np.abs(np.diff(self.hists, axis=0)).sum(axis=1)
        base = float(np.median(d)) if n else 0.0
        self.trans = d > max(0.45, 6.0 * base)
        self.trans = self.trans | np.roll(self.trans, -1) if n > 1 else self.trans
        kinds = s["subj_kind_names"]
        kind_idx = s["subj_kind"].astype(int)
        self.face = kinds[kind_idx] == "face" if n else np.zeros(0, bool)
        self.person = kinds[kind_idx] == "person" if n else np.zeros(0, bool)
        subj = s["subj"].astype(float)
        self.sx, self.sy, self.sh, self.sconf = subj[:, 0], subj[:, 1], subj[:, 3], subj[:, 4]
        self.face_h = np.where(self.face, self.sh / 4.0, 0.0)  # reframe boxes a face as 4x its height
        self.tiny = s["tiny"] if bool(s.get("has_tiny", True)) else None
        # per-video reference levels: colour / contrast / sharpness tags describe what stands out in *this* video
        pct = (lambda v, q: float(np.percentile(v, q)) if n else 0.0)
        self.ref = {"warm": max(0.6, pct(self.warm, 85)), "sat": max(0.38, pct(self.sat, 85)),
                    "contrast": max(60.0, pct(contrast, 85)), "sharp": max(0.75, pct(self.sharp, 80)),
                    "blue": max(0.4, pct(self.blue, 85)), "green": max(0.35, pct(self.green, 85))}

    def idx(self, a: float, b: float) -> slice:
        i = int(np.searchsorted(self.t, a, "left"))
        j = int(np.searchsorted(self.t, b, "left"))
        if j <= i:
            k = int(np.clip(np.searchsorted(self.t, (a + b) / 2), 0, max(0, self.n - 1)))
            return slice(k, k + 1)
        return slice(i, j)


def _objects_in(objects: dict | None, a: float, b: float) -> list[list] | None:
    """Detections of the object-grid frames inside [a, b]; None = detector unavailable.

    Frames outside the window are never borrowed: they may belong to the neighbouring shot.
    """
    if not objects:
        return None
    return [f for f in objects.get("frames") or [] if a <= f[0] <= b]


# ------------------------------------------------------------------ features
def window_features(sig: _Signals, a: float, b: float, objects: dict | None, src_fps: float) -> dict:
    sl = sig.idx(a, b)
    f: dict = {}
    n = max(1, sl.stop - sl.start)
    f["samples"] = n
    f["sharpness"] = float(sig.sharp[sl].mean())
    f["blur_frac"] = float(sig.blurry[sl].mean())
    f["lighting"] = float(sig.light[sl].mean())
    f["dark_frac"] = float(sig.dark[sl].mean())
    f["black_frac"] = float(sig.black[sl].mean())
    f["brightness"] = float(sig.bright[sl].mean())
    f["contrast"] = float(sig.contrast_n[sl].mean())
    f["contrast_raw"] = float(sig.contrast[sl].mean())
    f["trans_frac"] = float(sig.trans[sl].mean())
    jit = float(sig.jitter[sl][1:].mean()) if n > 1 else 0.0
    f["stability"] = float(_clip01(1 - jit / (2 * SHAKE)))
    f["motion"] = float(sig.motion_n[sl].mean())
    f["motion_peak"] = float(sig.motion_n[sl].max())
    f["subject_motion"] = float(sig.resid_n[sl].mean())
    mcv = sig.motion[sl]
    f["motion_cv"] = float(mcv.std() / (mcv.mean() + 1e-6)) if n > 2 else 1.0
    gx, gy = float(sig.gdx[sl].mean()), float(sig.gdy[sl].mean())
    cam = float(sig.cam[sl].mean())
    f["camera_speed"] = cam
    f["camera_consistency"] = float(math.hypot(gx, gy) / (cam + 1e-9)) if cam > 1e-6 else 0.0
    f["camera_dir"] = (gx, gy)
    f["saturation"] = float(sig.sat[sl].mean())
    f["warm"] = float(sig.warm[sl].mean())
    f["green"] = float(sig.green[sl].mean())
    f["blue"] = float(sig.blue[sl].mean())
    f["face_frac"] = float(sig.face[sl].mean())
    fh = sig.face_h[sl][sig.face[sl]]
    f["face_h"] = float(np.median(fh)) if fh.size else 0.0
    f["person_frac"] = float(sig.person[sl].mean())
    has_subj = (sig.face[sl] | sig.person[sl])
    if has_subj.any():
        xs, ys = sig.sx[sl][has_subj], sig.sy[sl][has_subj]
        f["subject_x"], f["subject_y"] = float(np.median(xs)), float(np.median(ys))
        f["subject_track_std"] = float(np.hypot(xs.std(), ys.std()))
    else:
        f["subject_x"] = f["subject_y"] = None
        f["subject_track_std"] = None
    # objects
    frames = _objects_in(objects, a, b)
    f["objects_available"] = frames is not None
    f["objects_seen"] = bool(frames)  # False: no grid frame inside this (short) window – contents unknown
    counts: list[int] = []
    person_h = 0.0
    person_area = 0.0
    seen: dict[str, list[float]] = {}  # label -> largest area per frame it appears in
    for _t, dets in frames or []:
        cnt = 0
        best: dict[str, float] = {}
        for lab, conf, _cx, _cy, w, h in dets:
            if lab == "person" and conf >= 0.45 and h >= 0.08:
                cnt += 1
                person_h = max(person_h, h)
                person_area = max(person_area, w * h)
            if lab != "person" and conf >= 0.5 and w * h >= OBJECT_MIN_AREA:
                best[lab] = max(best.get(lab, 0.0), w * h)
        counts.append(cnt)
        for lab, area in best.items():
            seen.setdefault(lab, []).append(area)
    nf = max(1, len(frames or []))
    # an object counts when it is prominent: in most of the window's frames, or large
    f["labels"] = {lab: round(max(a), 4) for lab, a in seen.items() if len(a) >= max(1, nf // 2) or max(a) >= 0.08}
    f["people"] = int(np.median(counts)) if counts else 0
    f["person_h"] = person_h
    f["person_area"] = person_area
    f["ref"] = sig.ref
    # outdoor cue: the top third (sky) clearly brighter than the bottom third
    if sig.tiny is not None:
        tiny = sig.tiny[sl].astype(np.float32)
        f["sky"] = float((tiny[:, :3].mean(axis=(1, 2)) - tiny[:, -3:].mean(axis=(1, 2))).mean())
    else:
        f["sky"] = 0.0
    f["src_fps"] = src_fps
    return f


def _composition(f: dict) -> float:
    if f["subject_x"] is None:
        return 0.55  # no clear subject: neutral (landscapes are rated through colour / shot type)
    x, y = f["subject_x"], f["subject_y"]
    dx = min(abs(x - 1 / 3), abs(x - 0.5), abs(x - 2 / 3))
    pos = float(_clip01(1 - dx * 5))
    head = float(_clip01(1 - abs(y - 0.42) * 2.5))
    return 0.6 * pos + 0.4 * head


def classify(f: dict) -> dict:
    """Shot type, camera behaviour and content flags from window features."""
    from app.extract.objects import ANIMALS, VEHICLES

    # Haar faces are found on 320 px frames: face height ≥ 22 % of the frame is a close-up
    face_big = f["face_frac"] >= 0.4 and f["face_h"] >= 0.22
    if face_big and f["people"] <= 3:
        shot = "close-up"
    elif (f["face_frac"] >= 0.25 and f["face_h"] >= 0.06) or f["person_h"] >= 0.45 or f["person_frac"] >= 0.3:
        shot = "medium shot"
    else:
        shot = "wide shot"
    cam_moving = f["camera_speed"] >= CAM_MOVING
    smooth = f["stability"] >= 0.82
    if not cam_moving:
        camera = "static" if smooth else "handheld"
    elif f["stability"] < 0.6:
        camera = "handheld"
    else:
        gx, gy = f["camera_dir"]
        steady = f["camera_consistency"] >= 0.55
        tracked = f["subject_track_std"] is not None and f["subject_track_std"] < 0.08 and f["face_frac"] + f["person_frac"] >= 0.4
        if tracked and f["camera_speed"] >= CAM_MOVING * 1.5:
            camera = "tracking"
        elif steady and abs(gx) >= abs(gy):
            camera = "pan left" if gx > 0 else "pan right"  # content flowing right = camera turning left
        elif steady:
            camera = "tilt up" if gy > 0 else "tilt down"
        else:
            camera = "moving"
    vehicles = sorted((k for k in f["labels"] if k in VEHICLES), key=lambda k: -f["labels"][k])
    animals = sorted((k for k in f["labels"] if k in ANIMALS), key=lambda k: -f["labels"][k])
    # the main subject is the vehicle only when it is about as prominent as the people
    vehicle_main = bool(vehicles) and (f["people"] == 0 or f["labels"][vehicles[0]] >= 1.5 * f["person_area"])
    no_people = f["people"] == 0 and f["face_frac"] < 0.1 and f["person_frac"] < 0.1 and f["objects_seen"]
    ref = f["ref"]
    outdoor = f["sky"] >= 18 or f["green"] >= ref["green"] or f["blue"] >= ref["blue"]
    landscape = (shot == "wide shot" and no_people and not vehicles and outdoor and f["subject_motion"] < 0.5
                 and f["sharpness"] >= 0.35)
    # "aerial" cannot be measured directly: only a sweeping, steady move over open scenery with nothing detected in it
    aerial = (landscape and not f["labels"] and cam_moving and f["camera_consistency"] >= 0.75 and smooth
              and f["sharpness"] >= 0.4 and f["subject_motion"] < 0.4)
    if no_people and not landscape and not vehicles and not f["labels"].keys() & ANIMALS:
        shot = "detail shot"  # people-free, not open scenery: objects, decor, interiors
    hfr = f["src_fps"] >= 90
    slowmo = hfr or (0.15 <= f["motion"] <= 0.75 and f["motion_cv"] < 0.22 and f["stability"] >= 0.9
                     and f["subject_motion"] >= 0.15 and f["samples"] >= 8)
    action = f["motion"] >= 0.7 or f["subject_motion"] >= 0.7 or (vehicle_main and f["motion"] >= 0.4)
    return {"shot": shot, "camera": camera, "landscape": landscape, "aerial": aerial, "slowmo": slowmo, "hfr": hfr,
            "action": action, "vehicles": vehicles, "vehicle_main": vehicle_main, "animals": animals, "no_people": no_people}


def tags_for(f: dict, c: dict) -> list[str]:
    tags = [c["shot"]]
    if c["aerial"]:
        tags.append("aerial (likely)")
    if c["landscape"]:
        tags.append("landscape")
    cam = c["camera"]
    if cam in ("pan left", "pan right", "tilt up", "tilt down", "moving"):
        tags.append("camera movement")
        if cam != "moving":
            tags.append(cam)
    elif cam == "tracking":
        tags += ["camera movement", "tracking shot"]
    elif cam == "static":
        tags.append("static camera")
    else:
        tags.append("handheld")
    if c["slowmo"]:
        tags.append("high frame rate" if c["hfr"] else "slow motion (likely)")
    if c["action"]:
        tags.append("action")
    if c["vehicles"]:
        tags.append("vehicle")
        tags += c["vehicles"]
    p = f["people"]
    if p == 1:
        tags.append("person")
    elif p == 2:
        tags.append("couple / two people")
    elif 3 <= p < 10:
        tags.append("group")
    elif p >= 10:
        tags.append("crowd")
    elif f["face_frac"] >= 0.3:
        tags.append("person")
    tags += c["animals"]
    ref = f["ref"]
    if f["contrast_raw"] >= ref["contrast"] and f["brightness"] < 150:
        tags.append("dramatic lighting")
    if f["dark_frac"] >= 0.5:
        tags.append("low light")
    if f["saturation"] >= ref["sat"]:
        tags.append("colorful")
    if f["warm"] >= ref["warm"]:
        tags.append("warm tones")
    elif f["blue"] >= ref["blue"]:
        tags.append("cool tones")
    if f["green"] >= ref["green"]:
        tags.append("greenery")
    if f["sharpness"] >= ref["sharp"] and f["lighting"] >= 0.9 and f["blur_frac"] == 0:
        tags.append("crisp")
    return list(dict.fromkeys(tags))


def describe(f: dict, c: dict) -> str:
    shot = {"close-up": "Close-up", "medium shot": "Medium shot", "wide shot": "Wide shot", "detail shot": "Detail shot"}[c["shot"]]
    if c["aerial"]:
        shot = "Sweeping wide view (possibly aerial)"
    p = f["people"]
    if c["vehicle_main"]:
        subj = f"of a {c['vehicles'][0]}" + (" in motion" if c["action"] else "")
    elif c["shot"] == "close-up":
        subj = "of a couple / two people" if p == 2 else "of a face" + (" with people around" if p > 2 else "")
    elif p == 1 or (p == 0 and f["face_frac"] >= 0.3):
        subj = "of one person"
    elif p == 2:
        subj = "of two people"
    elif p >= 3:
        subj = f"of a group (~{p} people)" if p < 10 else "of a crowd"
    elif c["animals"]:
        subj = f"of a {c['animals'][0]}"
    elif c["landscape"]:
        subj = "of the scenery"
    else:
        subj = ""
    cam = {"static": "steady locked-off camera", "handheld": "handheld camera", "tracking": "camera tracking the subject",
           "pan left": "smooth pan left", "pan right": "smooth pan right", "tilt up": "tilt up", "tilt down": "tilt down",
           "moving": "moving camera"}[c["camera"]]
    bits = []
    ref = f["ref"]
    bits.append("very sharp" if f["sharpness"] >= ref["sharp"] else "soft focus" if f["sharpness"] < 0.35 else "")
    if f["dark_frac"] >= 0.5:
        bits.append("low light")
    elif f["contrast_raw"] >= ref["contrast"] and f["brightness"] < 150:
        bits.append("dramatic contrast")
    if f["warm"] >= ref["warm"]:
        bits.append("warm tones")
    elif f["saturation"] >= ref["sat"]:
        bits.append("rich colour")
    if c["slowmo"] and not c["hfr"]:
        bits.append("smooth slow-motion feel")
    if c["action"] and not c["vehicles"]:
        bits.append("lots of movement")
    tail = ", ".join(b for b in bits if b)
    head = " ".join(x for x in (shot, subj) if x)
    return f"{head}, {cam}" + (f" — {tail}." if tail else ".")


def score(f: dict, c: dict) -> dict:
    quality = (0.40 * f["sharpness"] + 0.25 * f["lighting"] + 0.15 * f["stability"] + 0.10 * f["contrast"]
               + 0.10 * (1 - f["trans_frac"]))
    quality *= (1 - 0.8 * f["blur_frac"]) * (1 - f["black_frac"])
    comp = _composition(f)
    color = 0.5 * float(_clip01(f["saturation"] / 0.5)) + 0.5 * f["contrast"]
    smooth_move = f["camera_consistency"] * float(_clip01(f["camera_speed"] / 0.04))
    grace = f["stability"] * (0.55 + 0.45 * smooth_move)
    interest = {"close-up": 0.85, "medium shot": 0.6, "wide shot": 0.55, "detail shot": 0.6}[c["shot"]]
    if c["aerial"]:
        interest = 1.0
    elif c["landscape"]:
        interest = max(interest, 0.8)
    if c["slowmo"]:
        interest = min(1.0, interest + 0.1)
    cinematic = 0.35 * quality + 0.20 * comp + 0.15 * color + 0.15 * grace + 0.15 * interest
    cinematic *= 1 - 0.35 * max(0.0, f["motion"] - 0.75)  # frantic footage is rarely "cinematic"
    subject = 1.0 if c["vehicle_main"] else 0.7 if (f["people"] or f["face_frac"] > 0.3) else 0.3
    action = (0.30 * quality + 0.30 * f["motion"] + 0.15 * f["motion_peak"] + 0.15 * f["subject_motion"]
              + 0.10 * subject * max(f["motion"], float(_clip01(f["camera_speed"] / 0.05))))
    return {
        "quality": round(float(quality), 4), "sharpness": round(f["sharpness"], 4), "lighting": round(f["lighting"], 4),
        "stability": round(f["stability"], 4), "motion": round(f["motion"], 4), "composition": round(comp, 4),
        "color": round(color, 4), "cinematic": round(float(cinematic), 4), "action": round(float(action), 4),
        "balanced": round(float(0.5 * (cinematic + action)), 4),
    }


def _mode_score(sc: dict, mode: str) -> float:
    return sc["balanced"] if mode == "scene" else sc[mode]


def _reject_reason(f: dict, sc: dict, st: ExtractSettings) -> str | None:
    if f["black_frac"] > 0.1:
        return "black"
    if f["trans_frac"] > 0.25:
        return "transition"
    if f["blur_frac"] > 0.5:
        return "blurry"
    if sc["quality"] < st.min_quality:
        return "low_quality"
    return None


def _thumb_time(sig: _Signals, a: float, b: float) -> float:
    q = (b - a) / 4
    sl = sig.idx(a + q, b - q)
    if sl.stop - sl.start <= 0:
        return (a + b) / 2
    w = sig.sharp[sl] * (1 + 0.5 * sig.sconf[sl]) * (1 - 0.7 * sig.trans[sl])
    return float(sig.t[sl][int(np.argmax(w))])


def _signature(sig: _Signals, a: float, b: float) -> dict:
    sl = sig.idx(a, b)
    idx = np.linspace(sl.start, max(sl.start, sl.stop - 1), 3).round().astype(int)
    return {"hist": sig.hists[sl].mean(axis=0), "tiny": None if sig.tiny is None else sig.tiny[idx]}


def is_duplicate(x: dict, y: dict) -> bool:
    hist = float(np.minimum(x["hist"], y["hist"]).sum())  # histogram intersection (1 = identical)
    if x["tiny"] is None or y["tiny"] is None:
        return hist >= 0.93
    ncc = float(np.mean([max(_ncc(p, q) for q in y["tiny"]) for p in x["tiny"]]))
    return (ncc >= 0.86 and hist >= 0.75) or (hist >= 0.93 and ncc >= 0.65)


# ------------------------------------------------------------------ main
DIVERSITY = {"scene": 0.06, "near": 0.04, "style": 0.012}
NEAR_S = 30.0


def _diversity_penalty(cand: dict, chosen: list[dict]) -> float:
    pen = 0.0
    style = (cand["info"]["shot"], cand["info"]["camera"])
    for c in chosen:
        if c["media_id"] != cand["media_id"]:
            continue
        if c["info"]["scene_index"] == cand["info"]["scene_index"]:
            pen += DIVERSITY["scene"]
        elif abs(c["start"] - cand["start"]) < NEAR_S:
            pen += DIVERSITY["near"]
    pen += DIVERSITY["style"] * sum(1 for c in chosen if (c["info"]["shot"], c["info"]["camera"]) == style)
    return pen


def _windows(a: float, b: float, d: float, mode: str, fps: float = 0.0) -> list[tuple[float, float]]:
    if d <= 0:  # full scene: from cut to cut, half a frame inside so frame snapping never crosses a cut
        half = 0.5 / fps if fps > 0 else 0.0
        a, b = a + half, min(b - half, a + half + MAX_SCENE_CLIP_S)
        return [(a, b)] if b - a >= MIN_CLIP_S else []
    a, b = a + EDGE_PAD_S, b - EDGE_PAD_S
    span = b - a
    if span < max(MIN_CLIP_S, 0.6 * d if mode != "scene" else MIN_CLIP_S):
        return []
    if span <= d:
        return [(a, b)]
    step = max(0.5, d / 3)
    n = int((span - d) // step) + 1
    out = [(a + i * step, a + i * step + d) for i in range(n)]
    if out[-1][1] < b - 0.25:
        out.append((b - d, b))
    return out


def extract(sources: list[SourceInput], st: ExtractSettings) -> Result:
    stats = {"windows": 0, "rejected": {"black": 0, "transition": 0, "blurry": 0, "low_quality": 0}, "duplicates": 0,
             "overlaps": 0, "objects": any(s.objects is not None for s in sources)}
    pool: list[dict] = []
    for src in sources:
        sig = _Signals(src.samples)
        if sig.n == 0:
            continue
        for scene in src.scenes:
            a, b = float(scene["start"]), min(float(scene["end"]), src.duration)
            cands = []
            for wa, wb in _windows(a, b, st.duration, st.mode, src.fps):
                stats["windows"] += 1
                f = window_features(sig, wa, wb, src.objects, src.fps)
                c = classify(f)
                sc = score(f, c)
                why = _reject_reason(f, sc, st)
                if why:
                    stats["rejected"][why] += 1
                    continue
                cands.append((wa, wb, f, c, sc, _mode_score(sc, st.mode)))
            # keep the best non-overlapping windows of this scene (one in scene-based mode)
            cands.sort(key=lambda x: -x[5])
            per_scene = 1 if st.mode == "scene" or st.full_scene else max(1, int((b - a) // st.duration))
            kept: list = []
            for cand in cands:
                if len(kept) >= per_scene:
                    break
                if any(cand[0] < k[1] and k[0] < cand[1] for k in kept):
                    continue
                kept.append(cand)
            for wa, wb, f, c, sc, ms in kept:
                s0, s1 = _snap(wa, src.fps), _snap(wb, src.fps)
                pool.append({
                    "media_id": src.media_id, "start": s0, "end": s1, "score": round(ms, 4), "scores": sc,
                    "tags": tags_for(f, c), "description": describe(f, c),
                    "info": {"shot": c["shot"], "camera": c["camera"], "scene_index": int(scene.get("index", 0)),
                             "thumb_t": round(_thumb_time(sig, wa, wb), 3), "people": f["people"],
                             "objects": sorted(f["labels"]), "source_name": src.name},
                    "_sig": _signature(sig, wa, wb),
                })
    pool.sort(key=lambda x: -x["score"])
    chosen: list[dict] = []
    remaining = list(pool)
    gap = 0.0 if st.full_scene else 0.25  # whole scenes touch each other by design
    while remaining and (st.count is None or len(chosen) < st.count):
        # best remaining by score minus a small diversity penalty (same scene, nearby in time, same shot style),
        # so a selection spans the whole video instead of clustering around one moment
        best_i, best_v = -1, -1e9
        for i, cand in enumerate(remaining):
            v = cand["score"] - _diversity_penalty(cand, chosen)
            if v > best_v:
                best_i, best_v = i, v
        cand = remaining.pop(best_i)
        if any(c["media_id"] == cand["media_id"] and cand["start"] < c["end"] + gap and c["start"] < cand["end"] + gap
               for c in chosen):
            stats["overlaps"] += 1
            continue
        if st.dedupe and any(is_duplicate(cand["_sig"], c["_sig"]) for c in chosen):
            stats["duplicates"] += 1
            continue
        chosen.append(cand)
    for i, c in enumerate(chosen):
        c.pop("_sig", None)
        c["rank"] = i + 1
    if st.mode == "scene":
        chosen.sort(key=lambda c: (c["media_id"], c["start"]))
    stats["candidates"] = len(pool)
    stats["selected"] = len(chosen)
    return Result(chosen, stats)
