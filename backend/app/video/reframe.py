"""AI auto reframe: subject detection, tracking and crop paths.

Detection runs inside the existing analysis decode pass (``metrics.sample_metrics``)
on the 320 px proxy frames, so no extra decode is needed:

* faces (OpenCV Haar frontal + profile) – strongest cue,
* people (OpenCV HOG pedestrian detector) – every other sample,
* subject motion (optical flow minus the camera's global motion),
* visual saliency (spectral residual, Hou & Zhang 2007).

Per scene the raw centers are confidence-blended, median filtered (outliers),
smoothed with a zero-phase Gaussian (the whole clip is known, so the virtual
camera anticipates instead of lagging) and speed limited in both directions
(AutoFlip-style). Shots whose camera would barely move lock to one framing. Coordinates are normalized (0–1) in the upright frame, so they apply
to proxies and originals alike.

The renderer turns a path into FFmpeg ``crop`` expressions of ``t``; the
browser preview evaluates the same path (``frontend/src/editor/reframe.ts``).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

SMOOTH_S = 0.35  # Gaussian smoothing (seconds) of the camera path
MAX_SPEED = 0.6  # frame widths per second
STATIC_RANGE = 0.035  # camera range below which a shot is locked (stationary framing)
MIN_CONF = 0.12
FULL_CONF = 0.45  # detections at/above this confidence are trusted fully
CENTER_PULL = {"saliency": 0.35, "motion": 0.8}  # weak cues keep this share of their offset from the center
FACE_MIN_SHARPNESS = 0.15  # face ROI vs frame Laplacian variance (drops blurred reflections)
CONFIRM_WINDOW = 2  # a face/person must be seen again within ±2 samples (±0.5 s) to count
CONFIRM_DIST = 0.15
MOTION_CONTRAST = 5.0  # independent-motion peak must exceed this multiple of the median residual flow


@dataclass
class Subject:
    x: float
    y: float
    w: float
    h: float
    conf: float
    kind: str  # face | person | motion | saliency | none

    def to_list(self) -> list:
        return [round(self.x, 4), round(self.y, 4), round(self.w, 4), round(self.h, 4), round(self.conf, 3), self.kind]


def _normalize(m: np.ndarray) -> np.ndarray:
    lo, hi = float(m.min()), float(m.max())
    if hi - lo < 1e-9:
        return np.zeros_like(m)
    return (m - lo) / (hi - lo)


def spectral_residual(gray_small: np.ndarray) -> np.ndarray:
    """Spectral residual saliency map (same size as input, 0–1)."""
    import cv2

    img = gray_small.astype(np.float32) / 255.0
    f = np.fft.fft2(img)
    amp = np.log(np.abs(f) + 1e-6)
    phase = np.angle(f)
    resid = amp - cv2.blur(amp, (3, 3))
    sal = np.abs(np.fft.ifft2(np.exp(resid + 1j * phase))) ** 2
    sal = cv2.GaussianBlur(sal.astype(np.float32), (0, 0), 2.0)
    return _normalize(sal)


def _center_prior(h: int, w: int, sigma: float = 0.55) -> np.ndarray:
    yy, xx = np.mgrid[0:h, 0:w]
    dx = (xx / max(1, w - 1) - 0.5) / sigma
    dy = (yy / max(1, h - 1) - 0.5) / sigma
    return np.exp(-(dx * dx + dy * dy) / 2).astype(np.float32)


class SubjectDetector:
    """Stateless per-frame subject detector (OpenCV only – no model downloads)."""

    def __init__(self, people_every: int = 2) -> None:
        import cv2

        self.cv2 = cv2
        base = cv2.data.haarcascades
        self.face = cv2.CascadeClassifier(base + "haarcascade_frontalface_default.xml")
        self.profile = cv2.CascadeClassifier(base + "haarcascade_profileface.xml")
        self.hog = cv2.HOGDescriptor()
        self.hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
        self.people_every = max(1, people_every)
        self.calls = 0
        self._prior: dict[tuple[int, int], np.ndarray] = {}

    def _faces(self, gray: np.ndarray) -> list[tuple[int, int, int, int]]:
        faces = self._raw_faces(gray)
        if not faces:
            return faces
        lap = self.cv2.Laplacian(gray, self.cv2.CV_64F)
        gv = float(lap.var()) + 1e-6
        return [f for f in faces if float(lap[f[1]:f[1] + f[3], f[0]:f[0] + f[2]].var()) / gv >= FACE_MIN_SHARPNESS]

    def _raw_faces(self, gray: np.ndarray) -> list[tuple[int, int, int, int]]:
        h, w = gray.shape
        mn = max(14, min(w, h) // 18)
        faces = self.face.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(mn, mn))
        if len(faces) == 0:
            faces = self.profile.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(mn, mn))
        if len(faces) == 0:
            flipped = self.profile.detectMultiScale(gray[:, ::-1].copy(), scaleFactor=1.15, minNeighbors=5, minSize=(mn, mn))
            faces = [(w - x - fw, y, fw, fh) for x, y, fw, fh in flipped] if len(flipped) else []
        return [tuple(int(v) for v in f) for f in faces]  # type: ignore[misc]

    def _people(self, bgr: np.ndarray) -> list[tuple[tuple[int, int, int, int], float]]:
        h, w = bgr.shape[:2]
        if h < 128 or w < 64:
            return []
        rects, weights = self.hog.detectMultiScale(bgr, winStride=(8, 8), padding=(8, 8), scale=1.08)
        out = []
        for r, wt in zip(rects, np.ravel(weights) if len(rects) else []):
            if float(wt) > 0.5:
                out.append((tuple(int(v) for v in r), float(wt)))
        return out  # type: ignore[return-value]

    def detect(self, bgr: np.ndarray, gray: np.ndarray, flow: np.ndarray | None = None) -> Subject:
        cv2 = self.cv2
        self.calls += 1
        h, w = gray.shape
        faces = self._faces(gray)
        if faces:
            areas = [fw * fh for _, _, fw, fh in faces]
            big = max(areas)
            keep = [f for f, a in zip(faces, areas) if a >= 0.4 * big]
            x0 = min(f[0] for f in keep)
            y0 = min(f[1] for f in keep)
            x1 = max(f[0] + f[2] for f in keep)
            y1 = max(f[1] + f[3] for f in keep)
            fh = y1 - y0
            # frame head + shoulders: center a little below the face(s)
            cx, cy = (x0 + x1) / 2 / w, min(1.0, (y0 + y1) / 2 / h + 0.35 * fh / h)
            bw, bh = min(1.0, (x1 - x0) * 3.0 / w), min(1.0, fh * 4.0 / h)
            conf = float(np.clip(0.7 + 0.3 * np.sqrt(big / (w * h)) * 4, 0.7, 0.95))
            return Subject(cx, cy, bw, bh, conf, "face")
        if self.calls % self.people_every == 0:
            people = self._people(bgr)
            if people:
                (x, y, pw, ph), wt = max(people, key=lambda p: p[0][2] * p[0][3] * p[1])
                cx, cy = (x + pw / 2) / w, (y + ph * 0.35) / h  # upper body matters most
                return Subject(cx, cy, min(1.0, pw / w), min(1.0, ph / h), float(np.clip(0.5 + 0.2 * wt, 0.5, 0.8)), "person")
        gw = 64
        gh = max(8, int(round(gw * h / w)))
        small = cv2.resize(gray, (gw, gh), interpolation=cv2.INTER_AREA)
        sal = spectral_residual(small)
        kind = "saliency"
        combo = sal
        if flow is not None and flow.size:
            local = flow - np.median(flow.reshape(-1, 2), axis=0)
            mag = np.linalg.norm(local, axis=2)
            mag = cv2.resize(mag.astype(np.float32), (gw, gh), interpolation=cv2.INTER_AREA)
            mag = cv2.GaussianBlur(mag, (0, 0), 1.5)
            # independent subject motion must stand out from the residual flow; handheld shake and
            # parallax produce motion everywhere (median ~ peak) and must not steer the crop
            if float(mag.max()) > max(0.8, MOTION_CONTRAST * float(np.median(mag)) + 0.5):
                mn = _normalize(mag)
                combo = 0.4 * sal + 0.6 * mn
                kind = "motion"
        prior = self._prior.get((gh, gw))
        if prior is None:
            prior = self._prior[(gh, gw)] = _center_prior(gh, gw)
        combo = combo * ((0.35 if kind == "saliency" else 0.6) + (0.65 if kind == "saliency" else 0.4) * prior)
        peak = float(combo.max())
        if peak <= 1e-6:
            return Subject(0.5, 0.5, 1.0, 1.0, 0.0, "none")
        mask = combo >= 0.6 * peak
        wts = combo * mask
        tot = float(wts.sum())
        yy, xx = np.nonzero(mask)
        cx = float((wts.sum(axis=0) * np.arange(gw)).sum() / tot) / max(1, gw - 1)
        cy = float((wts.sum(axis=1) * np.arange(gh)).sum() / tot) / max(1, gh - 1)
        bw = (xx.max() - xx.min() + 1) / gw
        bh = (yy.max() - yy.min() + 1) / gh
        focus = 1.0 - float(mask.mean())  # small, peaked regions are more trustworthy
        conf = float(np.clip((peak - float(combo.mean())) / peak * focus, 0.0, 1.0)) * (0.55 if kind == "motion" else 0.4)
        # weak cues stay closer to a centered composition (the less confident, the closer)
        k = CENTER_PULL[kind] + (1 - CENTER_PULL[kind]) * float(np.clip(conf / FULL_CONF, 0.0, 1.0)) ** 2
        return Subject(0.5 + (cx - 0.5) * k, 0.5 + (cy - 0.5) * k, float(bw), float(bh), conf, kind)


# ------------------------------------------------------------------ tracking


def _median3(a: np.ndarray, size: int = 5) -> np.ndarray:
    from scipy.ndimage import median_filter

    if a.size < 3:
        return a
    return median_filter(a, size=min(size, a.size | 1), mode="nearest")


def _virtual_camera(target: np.ndarray, dt: float) -> np.ndarray:
    """Zero-phase smoothing + symmetric speed limit (forward and backward passes, no lag)."""
    from scipy.ndimage import gaussian_filter1d

    cam = np.asarray(target, dtype=float)
    if cam.size >= 3:
        cam = gaussian_filter1d(cam, sigma=max(0.5, SMOOTH_S / max(dt, 1e-3)), mode="nearest")
    vmax = MAX_SPEED * dt
    for order in (range(1, cam.size), range(cam.size - 2, -1, -1)):
        for i in order:
            j = i - 1 if order.step == 1 else i + 1
            cam[i] = cam[j] + float(np.clip(cam[i] - cam[j], -vmax, vmax))
    return cam


def _smooth_axis(v: np.ndarray, conf: np.ndarray, dt: float) -> np.ndarray:
    good = conf >= MIN_CONF
    if good.any():
        order = np.argsort(v[good])
        cw = np.cumsum(conf[good][order])
        prior = float(v[good][order][np.searchsorted(cw, cw[-1] / 2)])  # confidence-weighted median
    else:
        prior = 0.5
    c = np.clip(conf / FULL_CONF, 0.0, 1.0)
    blended = c * v + (1 - c) * prior
    cam = _virtual_camera(_median3(blended), dt)
    if float(cam.max() - cam.min()) < STATIC_RANGE:
        cam[:] = float(np.mean(cam))  # stationary shot: lock the framing
    return np.clip(cam, 0.0, 1.0)


def confirm_detections(subjects: list[Subject]) -> list[Subject]:
    """Faces / people must recur nearby within ±CONFIRM_WINDOW samples; one-off hits become weak cues."""
    out = []
    for i, s in enumerate(subjects):
        if s.kind in ("face", "person"):
            lo, hi = max(0, i - CONFIRM_WINDOW), min(len(subjects), i + CONFIRM_WINDOW + 1)
            seen = any(j != i and subjects[j].kind in ("face", "person")
                       and abs(subjects[j].x - s.x) < CONFIRM_DIST and abs(subjects[j].y - s.y) < CONFIRM_DIST for j in range(lo, hi))
            if not seen:
                k = CENTER_PULL["motion"]
                s = Subject(0.5 + (s.x - 0.5) * k, 0.5 + (s.y - 0.5) * k, s.w, s.h, min(s.conf, 0.3), "saliency")
        out.append(s)
    return out


def build_track(times: list[float], subjects: list[Subject], scenes: list[tuple[float, float]], duration: float) -> dict:
    """Smoothed per-scene camera path ``{t, x, y}`` plus per-scene subject stats."""
    subjects = confirm_detections(list(subjects))
    t = np.asarray(times, dtype=float)
    n = min(len(t), len(subjects))
    t = t[:n]
    xs = np.array([s.x for s in subjects[:n]], dtype=float)
    ys = np.array([s.y for s in subjects[:n]], dtype=float)
    cf = np.array([s.conf for s in subjects[:n]], dtype=float)
    kinds = [s.kind for s in subjects[:n]]
    pt: list[float] = []
    px: list[float] = []
    py: list[float] = []
    stats: list[dict] = []
    dt = float(np.median(np.diff(t))) if t.size > 1 else 0.25
    scenes = scenes or [(0.0, duration)]
    for si, (a, b) in enumerate(scenes):
        m = (t >= a - 1e-6) & (t < b)
        if not m.any():
            sx = np.array([0.5])
            sy = np.array([0.5])
            st = np.array([a])
            sc = np.array([0.0])
            sk: list[str] = ["none"]
        else:
            sx = _smooth_axis(xs[m], cf[m], dt)
            sy = _smooth_axis(ys[m], cf[m], dt)
            st = t[m]
            sc = cf[m]
            sk = [k for k, keep in zip(kinds, m) if keep]
        if pt and a - pt[-1] > 1e-3:
            # hold the previous framing until the cut, then jump
            pt.append(round(a - 1e-3, 4))
            px.append(px[-1])
            py.append(py[-1])
        if not pt or st[0] - a > 1e-3:
            pt.append(round(a, 4))
            px.append(round(float(sx[0]), 4))
            py.append(round(float(sy[0]), 4))
        for tt, x, y in zip(st, sx, sy):
            if pt and tt <= pt[-1] + 1e-6:
                px[-1], py[-1] = round(float(x), 4), round(float(y), 4)
                continue
            pt.append(round(float(tt), 4))
            px.append(round(float(x), 4))
            py.append(round(float(y), 4))
        stats.append({
            "index": si,
            "subject_conf": round(float(sc.mean()), 3),
            "face_ratio": round(sum(1 for k in sk if k == "face") / max(1, len(sk)), 3),
            "person_ratio": round(sum(1 for k in sk if k == "person") / max(1, len(sk)), 3),
            "x": round(float(np.mean(sx)), 4),
            "y": round(float(np.mean(sy)), 4),
        })
    return {
        "t": pt, "x": px, "y": py, "scenes": stats,
        "summary": {
            "subject_conf": round(float(cf.mean()) if cf.size else 0.0, 3),
            "face_ratio": round(sum(1 for k in kinds if k == "face") / max(1, len(kinds)), 3),
            "person_ratio": round(sum(1 for k in kinds if k == "person") / max(1, len(kinds)), 3),
            "samples": int(n),
        },
    }


# ------------------------------------------------------------------ crop paths


def interp(track: dict, t: float | np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    tt = np.asarray(track.get("t") or [0.0], dtype=float)
    x = np.asarray(track.get("x") or [0.5], dtype=float)
    y = np.asarray(track.get("y") or [0.5], dtype=float)
    return np.interp(t, tt, x), np.interp(t, tt, y)


def _rdp(points: list[tuple[float, float, float]], tol: float) -> list[tuple[float, float, float]]:
    """Ramer–Douglas–Peucker on (t, x, y) with error measured in x/y after linear interpolation in t."""
    if len(points) <= 2:
        return points
    t0, x0, y0 = points[0]
    t1, x1, y1 = points[-1]
    best, idx = 0.0, -1
    span = max(1e-9, t1 - t0)
    for i in range(1, len(points) - 1):
        t, x, y = points[i]
        f = (t - t0) / span
        err = max(abs(x - (x0 + (x1 - x0) * f)), abs(y - (y0 + (y1 - y0) * f)))
        if err > best:
            best, idx = err, i
    if best <= tol:
        return [points[0], points[-1]]
    left = _rdp(points[: idx + 1], tol)
    return left[:-1] + _rdp(points[idx:], tol)


def piece_path(track: dict | None, src_in: float, speed: float, seconds: float, tol: float = 0.004,
               max_points: int = 32) -> list[list[float]]:
    """Keyframes ``[[piece_t, x, y], ...]`` for a source window (piece_t is output time, 0-based)."""
    if not track or not track.get("t"):
        return [[0.0, 0.5, 0.5]]
    span = max(1e-3, seconds * speed)
    tt = np.asarray(track["t"], dtype=float)
    inner = tt[(tt > src_in + 1e-4) & (tt < src_in + span - 1e-4)]
    st = np.concatenate([[src_in], inner, [src_in + span]])
    xs, ys = interp(track, st)
    pts = [((s - src_in) / speed, float(x), float(y)) for s, x, y in zip(st, xs, ys)]
    simp = _rdp(pts, tol)
    while len(simp) > max_points:
        tol *= 1.6
        simp = _rdp(pts, tol)
    if all(abs(p[1] - simp[0][1]) < 1e-4 and abs(p[2] - simp[0][2]) < 1e-4 for p in simp):
        simp = [simp[0]]
    return [[round(p[0], 4), round(p[1], 4), round(p[2], 4)] for p in simp]


def lerp_expr(points: list[list[float]], axis: int) -> str:
    """Piecewise-linear FFmpeg expression of ``t`` through ``points`` (axis 1 = x, 2 = y)."""
    if len(points) == 1:
        return f"{points[0][axis]:.4f}"
    expr = f"{points[-1][axis]:.4f}"
    for i in range(len(points) - 1, 0, -1):
        t0, t1 = points[i - 1][0], points[i][0]
        v0, v1 = points[i - 1][axis], points[i][axis]
        if t1 - t0 < 1e-6:
            continue
        seg = f"{v0:.4f}+({v1 - v0:.4f})*(t-{t0:.4f})/{t1 - t0:.4f}"
        expr = f"if(lt(t,{t1:.4f}),{seg},{expr})"
    return expr


def crop_filter(path: list[list[float]], out_w: int, out_h: int, zoom: float = 1.0) -> str:
    """FFmpeg crop expression keeping the subject path centered, cropping to the target aspect."""
    a = out_w / out_h
    z = max(1.0, float(zoom))
    w = f"min(iw,ih*{a:.6f})/{z:.4f}"
    h = f"min(ih,iw/{a:.6f})/{z:.4f}"
    x = f"clip(({lerp_expr(path, 1)})*iw-ow/2,0,iw-ow)"
    y = f"clip(({lerp_expr(path, 2)})*ih-oh/2,0,ih-oh)"
    return f"crop=w='{w}':h='{h}':x='{x}':y='{y}'"
