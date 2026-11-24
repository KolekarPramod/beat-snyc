"""'Original' aspect ratio: the project canvas follows the footage's own shape."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.editor.canvas import CanvasError, build_format, catalog, footage_ratio
from tests.conftest import login_client, make_clip, make_user, run_jobs, upload_file


def test_footage_ratio_picks_dominant_shape():
    assert footage_ratio([]) is None
    assert footage_ratio([(1920, 1080, 10), (1080, 1920, 3)]) == pytest.approx(16 / 9)
    assert footage_ratio([(1920, 1080, 2), (1080, 1920, 3), (720, 1280, 4)]) == pytest.approx(9 / 16)
    assert footage_ratio([(1000, 400, 5)]) == pytest.approx(2.5)  # custom shape kept
    assert footage_ratio([(4000, 500, 5)]) == pytest.approx(3.0)  # clamped to canvas limits


def test_build_format_original():
    f = build_format("original", "1080p", 30, "smart", source_ratio=9 / 16)
    assert f["canvas"] == [1080, 1920] and f["match_source"] is True and f["aspect"] == "9:16"
    f = build_format("original", "2160p", None, None)  # no footage yet: placeholder
    assert f["canvas"] == [3840, 2160] and f["match_source"] is True
    assert build_format("16:9", "1080p", None, None)["match_source"] is False
    with pytest.raises(CanvasError):
        build_format("5:7", "1080p", None, None)
    assert catalog()["aspects"][0]["id"] == "original"


def test_original_project_follows_vertical_footage(app, fixtures_dir: Path, music_120):  # type: ignore[no-untyped-def]
    make_user("orig_user")
    c = login_client(app, "orig_user")
    r = c.post("/api/projects", json={"name": "Original", "aspect": "original", "resolution": "1080p"})
    assert r.status_code == 201, r.text
    pid = r.json()["project"]["id"]
    assert r.json()["project"]["settings"]["match_source"] is True
    for i in range(3):
        p = fixtures_dir / f"vert{i}.mp4"
        if not p.exists():
            make_clip(p, kind="testsrc" if i % 2 else "mandel", seconds=4.0, size="240x426")
        upload_file(c, pid, p, "video")
    upload_file(c, pid, music_120[0], "audio")
    run_jobs()
    st = c.get(f"/api/projects/{pid}").json()["project"]["settings"]
    assert st["canvas"] == [1080, 1920] and st["match_source"] is True
    assert c.post(f"/api/projects/{pid}/timeline/generate", json={"preset": "balanced"}).status_code == 202
    run_jobs()
    doc = c.get(f"/api/projects/{pid}/timeline").json()["timeline"]["document"]
    assert doc["canvas"] == [1080, 1920]
    # choosing another aspect ends "keep original"
    st = c.patch(f"/api/projects/{pid}", json={"settings": {"aspect": "16:9"}}).json()["project"]["settings"]
    assert st["canvas"] == [1920, 1080] and st["match_source"] is False
    st = c.patch(f"/api/projects/{pid}", json={"settings": {"aspect": "original"}}).json()["project"]["settings"]
    assert st["canvas"] == [1080, 1920] and st["match_source"] is True
    # editor conversion back to the footage's shape
    tl = c.get(f"/api/projects/{pid}/timeline").json()["timeline"]
    c.post(f"/api/projects/{pid}/ai/convert", json={"aspect": "16:9", "base_revision": tl["revision"], "reframe": True})
    tl = c.get(f"/api/projects/{pid}/timeline").json()["timeline"]
    assert tl["document"]["canvas"] == [1920, 1080]
    r = c.post(f"/api/projects/{pid}/ai/convert", json={"aspect": "original", "base_revision": tl["revision"], "reframe": True})
    assert r.status_code == 200, r.text
    assert r.json()["version"]["document"]["canvas"] == [1080, 1920] and r.json()["settings"]["match_source"] is True
