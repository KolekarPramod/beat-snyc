"""AI Smart Clip Extractor: engine (synthetic signals), API flow, export into the clip library."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from app.extract import engine
from app.extract.export import clip_filename, safe_stem
from app.extract.features import load_samples, save_samples
from app.video.metrics import FrameSamples
from app.video.reframe import Subject
from tests.conftest import ffmpeg, login_client, make_user, run_jobs, upload_file

RATE = 4.0


# ------------------------------------------------------------------ synthetic signals
def _samples(segments: list[dict], seed: int = 0) -> dict[str, np.ndarray]:
    """Build a ``features.load_samples``-style dict from per-segment signal specs.

    Each segment: {"t": seconds, "sharp", "bright", "contrast", "motion", "cam" (dx), "look" (int: visual identity)}
    """
    rng = np.random.default_rng(seed)
    s = FrameSamples(fps=30.0, duration=0.0)
    t = 0.0
    looks: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    for seg in segments:
        look = seg.get("look", len(looks) + 100)
        if look not in looks:
            r = np.random.default_rng(look)
            looks[look] = (r.dirichlet(np.ones(128) * 0.3).astype(np.float32), r.integers(0, 255, (9, 16)).astype(np.uint8))
        hist, tiny = looks[look]
        for _ in range(int(seg["t"] * RATE)):
            s.times.append(round(t, 3))
            s.sharpness.append(seg.get("sharp", 300.0) * (1 + 0.05 * rng.standard_normal()))
            s.brightness.append(seg.get("bright", 120.0))
            s.contrast.append(seg.get("contrast", 50.0))
            m = seg.get("motion", 0.02)
            s.motion.append(max(0.0, m * (1 + 0.1 * rng.standard_normal())))
            s.global_dx.append(seg.get("cam", 0.0))
            s.global_dy.append(0.0)
            s.hists.append(hist)
            s.tiny.append(np.clip(tiny.astype(int) + rng.integers(-3, 4, tiny.shape), 0, 255).astype(np.uint8))
            s.subjects.append(Subject(0.5, 0.45, 0.6, 1.0, 0.8, "face") if seg.get("face") else Subject(0.5, 0.5, 1, 1, 0.0, "none"))
            t += 1 / RATE
    s.duration = t
    return s  # type: ignore[return-value]


def _source(tmp_path: Path, segments: list[dict], name: str = "src", fps: float = 25.0, objects: dict | None = None) -> engine.SourceInput:
    fs = _samples(segments)
    p = tmp_path / f"{name}.npz"
    save_samples(p, fs)
    d = load_samples(p)
    assert d is not None
    scenes, t = [], 0.0
    for i, seg in enumerate(segments):
        scenes.append({"index": i, "start": round(t, 4), "end": round(t + seg["t"], 4)})
        t += seg["t"]
    return engine.SourceInput(media_id=name, name=f"{name}.mp4", duration=t, fps=fps, scenes=scenes, samples=d, objects=objects)


def _ranges(res: engine.Result) -> list[tuple[float, float]]:
    return [(c["start"], c["end"]) for c in res.clips]


# ------------------------------------------------------------------ engine
def test_samples_roundtrip(tmp_path: Path):
    fs = _samples([{"t": 3, "face": True}, {"t": 2}])
    save_samples(tmp_path / "s.npz", fs)
    d = load_samples(tmp_path / "s.npz")
    assert d is not None and len(d["times"]) == 20 and d["tiny"].shape == (20, 9, 16)
    assert list(d["subj_kind_names"][d["subj_kind"][:2]]) == ["face", "face"]
    assert load_samples(tmp_path / "missing.npz") is None


def test_rejects_black_blurry_and_stays_inside_scenes(tmp_path: Path):
    src = _source(tmp_path, [
        {"t": 8, "look": 1},                              # good
        {"t": 6, "bright": 5, "contrast": 2, "look": 2},  # black
        {"t": 8, "sharp": 4, "look": 3},                  # blurry
        {"t": 8, "look": 4, "motion": 0.1},               # good
    ])
    res = engine.extract([src], engine.ExtractSettings(duration=3, count=None, dedupe=False))
    assert res.clips and res.summary["rejected"]["black"] > 0 and res.summary["rejected"]["blurry"] > 0
    scenes = [(s["start"], s["end"]) for s in src.scenes]
    for a, b in _ranges(res):
        assert abs((b - a) - 3) < 0.05
        inside = [sc for sc in scenes if sc[0] + engine.EDGE_PAD_S - 1e-6 <= a and b <= sc[1] - engine.EDGE_PAD_S + 1e-6]
        assert inside, f"clip {a}-{b} crosses a scene boundary"
        assert inside[0] in (scenes[0], scenes[3]), "clip taken from black / blurry footage"
    # no overlaps between selected clips
    r = sorted(_ranges(res))
    assert all(r[i][1] <= r[i + 1][0] for i in range(len(r) - 1))


def test_count_snapping_and_quality_threshold(tmp_path: Path):
    src = _source(tmp_path, [{"t": 10, "look": i, "sharp": 80 + 60 * i} for i in range(6)], fps=50.0)
    res = engine.extract([src], engine.ExtractSettings(duration=5, count=3))
    assert len(res.clips) == 3
    assert [c["rank"] for c in res.clips] == [1, 2, 3]
    assert res.clips[0]["score"] >= res.clips[-1]["score"]
    for c in res.clips:  # timestamps lie on the source frame grid
        assert abs(c["start"] * 50 - round(c["start"] * 50)) < 1e-6
    strict = engine.extract([src], engine.ExtractSettings(duration=5, count=None, min_quality=0.95))
    assert len(strict.clips) < len(engine.extract([src], engine.ExtractSettings(duration=5, count=None)).clips)


def test_duplicates_removed(tmp_path: Path):
    segs = [{"t": 8, "look": 7}, {"t": 8, "look": 8, "motion": 0.05}, {"t": 8, "look": 7}]  # scene 3 repeats scene 1
    src = _source(tmp_path, segs)
    with_d = engine.extract([src], engine.ExtractSettings(duration=4, count=None, dedupe=True))
    no_d = engine.extract([src], engine.ExtractSettings(duration=4, count=None, dedupe=False))
    assert with_d.summary["duplicates"] > 0
    assert len(with_d.clips) < len(no_d.clips)
    looks = {round(c["start"] // 8) for c in with_d.clips}
    assert 1 in looks and not ({0, 2} <= looks), "the repeated shot must appear only once"


def test_modes_prefer_their_footage(tmp_path: Path):
    segs = [
        {"t": 8, "look": 1, "motion": 0.004, "face": True, "contrast": 55},  # calm, sharp close-up
        {"t": 8, "look": 2, "motion": 0.4, "sharp": 150, "cam": 0.06},       # fast action
        {"t": 8, "look": 3, "motion": 0.01},
        {"t": 8, "look": 4, "motion": 0.02},
    ]
    src = _source(tmp_path, segs)
    act = engine.extract([src], engine.ExtractSettings(duration=4, count=1, mode="action"))
    cin = engine.extract([src], engine.ExtractSettings(duration=4, count=1, mode="cinematic"))
    assert 8 <= act.clips[0]["start"] < 16
    assert cin.clips[0]["start"] < 8
    assert "action" in act.clips[0]["tags"]
    assert "close-up" in cin.clips[0]["tags"]
    assert act.clips[0]["description"] and cin.clips[0]["description"].startswith("Close-up")


def test_full_scene_clips_cut_at_scene_changes(tmp_path: Path):
    """Duration "Original" (0): every clip is a whole scene, whatever its length, cut on the scene's frames."""
    segs = [{"t": 3.2, "look": 21}, {"t": 17.6, "look": 22, "motion": 0.05}, {"t": 6.4, "look": 23},
            {"t": 8, "bright": 5, "contrast": 2, "look": 24}, {"t": 41.2, "look": 25}]
    src = _source(tmp_path, segs, fps=25.0)
    st = engine.ExtractSettings(duration=0, count=None, dedupe=False)
    assert st.full_scene and engine.ExtractSettings(duration=-3).duration == 0
    res = engine.extract([src], st)
    scenes = {(s["start"], s["end"]) for s in src.scenes}
    got = sorted(_ranges(res))
    assert len(got) == 4, "one clip per usable scene (the black scene is skipped)"
    for a, b in got:
        match = [sc for sc in scenes if abs(sc[0] - a) <= 1 / 25 + 1e-6 and abs(sc[1] - b) <= 1 / 25 + 1e-6]
        assert match, f"{a}-{b} is not a whole scene"
        assert abs(a * 25 - round(a * 25)) < 1e-6 and abs(b * 25 - round(b * 25)) < 1e-6  # frame grid
    assert any(b - a > 40 for a, b in got)  # long scenes are kept whole (no 120 s limit)


def test_scene_mode_one_per_scene_in_order(tmp_path: Path):
    src = _source(tmp_path, [{"t": 6, "look": i} for i in range(5)])
    res = engine.extract([src], engine.ExtractSettings(duration=8, count=None, mode="scene"))
    assert len(res.clips) == 5
    starts = [c["start"] for c in res.clips]
    assert starts == sorted(starts)
    assert {c["info"]["scene_index"] for c in res.clips} == set(range(5))
    for c in res.clips:  # shorter than requested: the scene minus its edges
        assert c["end"] - c["start"] <= 6 - 2 * engine.EDGE_PAD_S + 0.05


def test_object_tags(tmp_path: Path):
    frames = [[t, [["car", 0.9, 0.5, 0.6, 0.3, 0.2]]] for t in np.arange(0, 8, 2.0)]
    frames += [[t, [["person", 0.9, 0.3, 0.5, 0.1, 0.6], ["person", 0.85, 0.6, 0.5, 0.1, 0.6]]] for t in np.arange(8, 16, 2.0)]
    src = _source(tmp_path, [{"t": 8, "look": 1, "motion": 0.2}, {"t": 8, "look": 2}],
                  objects={"step": 2.0, "frames": [[float(t), d] for t, d in frames]})
    res = engine.extract([src], engine.ExtractSettings(duration=4, count=None, dedupe=False))
    car = [c for c in res.clips if c["start"] < 8]
    two = [c for c in res.clips if c["start"] >= 8]
    assert car and "vehicle" in car[0]["tags"] and "car" in car[0]["tags"]
    assert two and "couple / two people" in two[0]["tags"]


def test_export_names():
    assert safe_stem("PP wed (final).MP4") == "PP_wed_final"
    assert safe_stem("../../etc") == "etc"
    assert clip_filename("PP_wed.mp4", 7, 723.4, 728.4) == "PP_wed_clip007_12m03s-12m08s.mp4"
    assert clip_filename("a.mov", 1, 3725, 3730) == "a_clip001_1h02m05s-1h02m10s.mp4"


def test_detector_decodes_when_model_installed():
    from app.extract.objects import ObjectDetector

    model = Path(__file__).resolve().parents[2] / "storage" / "models" / "yolox_s.onnx"
    if not model.exists():
        pytest.skip("YOLOX model not installed (scripts/fetch_models.sh)")
    import cv2

    img = np.full((360, 640, 3), 200, np.uint8)
    cv2.rectangle(img, (100, 100), (200, 300), (30, 30, 30), -1)
    dets = ObjectDetector(model).detect(img)
    assert isinstance(dets, list)
    for lab, conf, cx, cy, w, h in dets:
        assert isinstance(lab, str) and 0 <= conf <= 1 and 0 <= cx <= 1.2 and 0 <= cy <= 1.2


# ------------------------------------------------------------------ API + jobs
@pytest.fixture(scope="module")
def long_source(fixtures_dir: Path) -> Path:
    """~22 s video with distinct shots, a black gap and a repeated shot."""
    p = fixtures_dir / "long_source.mp4"
    if p.exists():
        return p
    size, r = "320x240", 25
    parts = [(f"testsrc=size={size}:rate={r}", 5), (f"color=c=black:size={size}:rate={r}", 2),
             (f"mandelbrot=size={size}:rate={r}", 5), (f"testsrc2=size={size}:rate={r}", 5), (f"testsrc=size={size}:rate={r}", 5)]
    args: list[str] = []
    for src, secs in parts:
        args += ["-f", "lavfi", "-t", str(secs), "-i", src]
    args += ["-f", "lavfi", "-t", "22", "-i", "sine=frequency=330:sample_rate=48000"]
    fc = "".join(f"[{i}:v]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=1:a=0[v]"
    ffmpeg(*args, "-filter_complex", fc, "-map", "[v]", "-map", f"{len(parts)}:a", "-c:v", "libx264", "-preset", "ultrafast",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(p))
    return p


def test_extract_flow_end_to_end(app, long_source: Path, music_mp3: Path, tmp_path: Path, monkeypatch):
    from app.core.db import session_scope
    from app.models import MediaFile
    from app.services import storage

    make_user("ext_a")
    make_user("ext_b")
    with login_client(app, "ext_a") as c, login_client(app, "ext_b") as other:
        pid = c.post("/api/projects", json={"name": "Extract"}).json()["project"]["id"]
        # a source upload is a video with role=source
        r = c.post(f"/api/projects/{pid}/uploads", json={"filename": "x.jpg", "size": 10, "kind": "video", "role": "source"})
        assert r.status_code == 400
        src = _upload_source(c, pid, long_source)
        assert src["role"] == "source"
        # not analyzed yet → 409
        r = c.post(f"/api/projects/{pid}/extract/runs", json={"source_ids": [src["id"]]})
        assert r.status_code == 409
        run_jobs()
        m = c.get(f"/api/media/{src['id']}").json()["media"]
        assert m["status"] == "analyzed"
        # the analysis cached the dense samples for the extractor
        with session_scope() as db:
            mm = db.get(MediaFile, src["id"])
            assert (storage.media_dir(mm.user_id, mm.project_id, mm.id) / "extract" / "samples.npz").exists()
        # sources never enter beat-synced edits
        upload_file(c, pid, music_mp3, "audio")
        run_jobs()
        plan = c.get(f"/api/projects/{pid}/edit/plan").json()
        assert plan["ready"] is False and "clip" in plan["message"].lower()

        # ownership: other users get 404 everywhere
        assert other.post(f"/api/projects/{pid}/extract/runs", json={"source_ids": [src["id"]]}).status_code == 404
        assert other.get(f"/api/projects/{pid}/extract").status_code == 404

        r = c.post(f"/api/projects/{pid}/extract/runs", json={"source_ids": [src["id"]], "duration": 3, "mode": "balanced",
                                                               "count": None, "min_quality": 0.0, "dedupe": True})
        assert r.status_code == 201, r.text
        run_id = r.json()["run"]["id"]
        run_jobs()
        st = c.get(f"/api/projects/{pid}/extract").json()
        run = next(x for x in st["runs"] if x["id"] == run_id)
        assert run["status"] == "done", run
        clips = st["clips"]
        assert clips, run["summary"]
        dur = m["duration"]
        for x in clips:
            assert 0 <= x["start"] < x["end"] <= dur + 1e-3
            assert not (5.0 < (x["start"] + x["end"]) / 2 < 7.0), "clip from the black gap"
            assert x["tags"] and x["description"] and x["has_thumb"]
        assert run["summary"]["rejected"]["black"] >= 0
        assert c.get(f"/api/extract/clips/{clips[0]['id']}/thumb").status_code == 200
        assert other.get(f"/api/extract/clips/{clips[0]['id']}/thumb").status_code == 404

        # review: trim + select / reject / delete
        cid = clips[0]["id"]
        bad = c.patch(f"/api/extract/clips/{cid}", json={"start": 5.0, "end": 4.0})
        assert bad.status_code == 400
        assert other.patch(f"/api/extract/clips/{cid}", json={"status": "selected"}).status_code == 404
        ok = c.patch(f"/api/extract/clips/{cid}", json={"start": 0.6, "end": 2.6, "status": "selected"}).json()["clip"]
        assert (ok["start"], ok["end"], ok["status"]) == (0.6, 2.6, "selected")
        reset = c.patch(f"/api/extract/clips/{cid}", json={"reset": True}).json()["clip"]
        assert (reset["start"], reset["end"]) == (reset["auto_start"], reset["auto_end"])
        if len(clips) > 1:
            assert c.delete(f"/api/extract/clips/{clips[-1]['id']}").status_code == 200

        # export → a new regular clip in the library, cut from the original at full resolution
        r = c.post(f"/api/projects/{pid}/extract/export", json={"clip_ids": [cid]})
        assert r.status_code == 200, r.text
        assert c.post(f"/api/projects/{pid}/extract/export", json={"clip_ids": [cid]}).status_code == 409
        run_jobs()
        x = next(y for y in c.get(f"/api/projects/{pid}/extract").json()["clips"] if y["id"] == cid)
        assert x["export_status"] == "done", x
        lib = c.get(f"/api/media/{x['export_media_id']}").json()["media"]
        assert lib["role"] == "clip" and lib["status"] == "analyzed"
        assert lib["extracted_from"]["source_media_id"] == src["id"]
        assert (lib["width"], lib["height"]) == (m["width"], m["height"]) and abs(lib["fps"] - m["fps"]) < 0.01
        assert abs(lib["duration"] - (x["end"] - x["start"])) < 0.15
        with session_scope() as db:
            mm = db.get(MediaFile, lib["id"])
            out = Path(mm.original_path)
            assert out.parent.name == safe_stem(long_source.name) and out.parent.parent.name == "extracted_clips"
            assert out.exists()
        dl = c.get(f"/api/extract/clips/{cid}/download")
        assert dl.status_code == 200 and dl.content[4:8] == b"ftyp"
        assert other.get(f"/api/extract/clips/{cid}/download").status_code == 404
        # the extracted clip is now an edit clip: generation inputs see it, not the source
        plan = c.get(f"/api/projects/{pid}/edit/plan").json()
        assert plan["ready"] is True, plan

        # "Save all": every non-rejected clip is exported (once) and saved to <save dir>/<source name>/
        from app.core.config import reset_settings
        save_root = tmp_path / "saved"
        monkeypatch.setenv("BS_EXTRACT_SAVE_DIR", str(save_root))
        reset_settings()
        try:
            st = c.get(f"/api/projects/{pid}/extract").json()
            assert st["capabilities"]["save_folder"] == "saved"
            keep = [y for y in st["clips"] if y["status"] != "rejected"]
            assert len(keep) > 1, "the synthetic source must give several clips"
            # the extracted-clip cap is checked up front (no partial export); it is separate from the upload cap
            monkeypatch.setenv("BS_MAX_EXTRACTED_CLIPS_PER_PROJECT", "1")
            monkeypatch.setenv("BS_MAX_CLIPS_PER_PROJECT", "1")
            reset_settings()
            r = c.post(f"/api/projects/{pid}/extract/save-all", json={})
            assert r.status_code == 409 and "extracted clips" in r.json()["detail"], r.text
            monkeypatch.setenv("BS_MAX_EXTRACTED_CLIPS_PER_PROJECT", "2000")
            monkeypatch.setenv("BS_MAX_CLIPS_PER_PROJECT", "150")
            reset_settings()
            if len(keep) > 1:  # a rejected clip is left out
                c.patch(f"/api/extract/clips/{keep[-1]['id']}", json={"status": "rejected"})
                keep = keep[:-1]
            assert other.post(f"/api/projects/{pid}/extract/save-all", json={}).status_code == 404
            r = c.post(f"/api/projects/{pid}/extract/save-all", json={})
            assert r.status_code == 200, r.text
            assert r.json()["queued"] == len(keep) and r.json()["to_export"] == len(keep) - 1  # clip 0 already exported
            run_jobs()
            folder = save_root / safe_stem(long_source.name)
            files = sorted(folder.glob("*.mp4"))
            assert len(files) == len(keep), files
            assert all(f.stat().st_size > 1000 for f in files)
            # saving again does not duplicate files
            assert c.post(f"/api/projects/{pid}/extract/save-all", json={}).status_code == 200
            run_jobs()
            assert sorted(folder.glob("*.mp4")) == files
            monkeypatch.setenv("BS_EXTRACT_SAVE_DIR", "off")
            reset_settings()
            assert c.post(f"/api/projects/{pid}/extract/save-all", json={}).status_code == 409
        finally:
            monkeypatch.undo()  # back to the test-session folders
            reset_settings()

        # deleting the library clip removes its file and makes the suggestion exportable again
        assert c.delete(f"/api/media/{lib['id']}").status_code == 200
        assert not out.exists()
        x = next(y for y in c.get(f"/api/projects/{pid}/extract").json()["clips"] if y["id"] == cid)
        assert x["export_status"] == "none" and x["export_media_id"] is None

        # deleting the source drops its suggestions
        assert c.delete(f"/api/media/{src['id']}").status_code == 200
        assert c.get(f"/api/projects/{pid}/extract").json()["clips"] == []


def _upload_source(c, pid: str, path: Path) -> dict:  # type: ignore[no-untyped-def]
    data = path.read_bytes()
    r = c.post(f"/api/projects/{pid}/uploads", json={"filename": path.name, "size": len(data), "kind": "video",
                                                     "client_key": f"src:{path.name}", "role": "source"})
    assert r.status_code == 201, r.text
    up = r.json()["upload"]
    assert up["role"] == "source"
    cs = up["chunk_size"]
    for i in range(up["total_chunks"]):
        assert c.put(f"/api/uploads/{up['id']}/chunks/{i}", content=data[i * cs:(i + 1) * cs]).status_code == 200
    r = c.post(f"/api/uploads/{up['id']}/complete")
    assert r.status_code == 200, r.text
    return r.json()["media"]
