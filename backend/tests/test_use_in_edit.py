""""Use in edit" switch (Analysis page): clips in project.settings.excluded_clips never enter auto edits."""
from __future__ import annotations

from pathlib import Path

from tests.conftest import login_client, make_user, run_jobs, upload_file


def _media(doc: dict) -> set[str]:
    return {c["media_id"] for t in doc["tracks"] for c in t["clips"] if c.get("media_id")}


def test_excluded_clips_are_left_out(app, clip_set: list[Path], music_120):  # type: ignore[no-untyped-def]
    make_user("use_edit")
    c = login_client(app, "use_edit")
    pid = c.post("/api/projects", json={"name": "Use in edit"}).json()["project"]["id"]
    ids = [upload_file(c, pid, p, "video")["id"] for p in clip_set[:4]]
    run_jobs()
    # no music yet: the plan says so
    assert "music" in c.get(f"/api/projects/{pid}/edit/plan").json()["message"].lower()
    upload_file(c, pid, music_120[0], "audio")
    run_jobs()

    assert c.patch(f"/api/projects/{pid}", json={"settings": {"excluded_clips": "x"}}).status_code == 422
    r = c.patch(f"/api/projects/{pid}", json={"settings": {"excluded_clips": [ids[0], ids[0]]}})
    assert r.status_code == 200 and r.json()["project"]["settings"]["excluded_clips"] == [ids[0]]
    assert c.post(f"/api/projects/{pid}/timeline/generate", json={"preset": "balanced"}).status_code == 202
    run_jobs()
    doc = c.get(f"/api/projects/{pid}/timeline").json()["timeline"]["document"]
    used = _media(doc)
    assert used and ids[0] not in used and used <= set(ids[1:])

    # every clip switched off → generation refuses with a clear message
    c.patch(f"/api/projects/{pid}", json={"settings": {"excluded_clips": ids}})
    r = c.post(f"/api/projects/{pid}/timeline/generate", json={"preset": "balanced"})
    assert r.status_code == 409 and "Use in edit" in r.json()["detail"]
    # back on
    c.patch(f"/api/projects/{pid}", json={"settings": {"excluded_clips": []}})
    assert c.post(f"/api/projects/{pid}/timeline/generate", json={"preset": "balanced"}).status_code == 202


def test_replacing_music_keeps_the_edit_exportable(app, clip_set: list[Path], music_120, music_mp3: Path):  # type: ignore[no-untyped-def]
    """Regression: after the music was replaced, saving / exporting failed with "Audio references unknown music"."""
    make_user("music_swap")
    c = login_client(app, "music_swap")
    pid = c.post("/api/projects", json={"name": "Swap"}).json()["project"]["id"]
    for p in clip_set[:3]:
        upload_file(c, pid, p, "video")
    old = upload_file(c, pid, music_120[0], "audio")
    run_jobs()
    assert c.post(f"/api/projects/{pid}/candidates/generate", json={}).status_code == 202
    run_jobs()
    cands = c.get(f"/api/projects/{pid}/candidates").json()["candidates"]
    c.post(f"/api/candidates/{cands[0]['id']}/select")
    tl = c.get(f"/api/projects/{pid}/timeline").json()["timeline"]
    stale = tl["document"]  # what an open editor still holds
    assert stale["audio"]["media_id"] == old["id"]

    new = upload_file(c, pid, music_mp3, "audio")  # replace the song
    run_jobs()
    tl = c.get(f"/api/projects/{pid}/timeline").json()["timeline"]
    assert tl["document"]["audio"]["media_id"] == new["id"]
    labels = [v["label"] for v in c.get(f"/api/projects/{pid}/timeline/versions").json()["versions"]]
    assert any("Music replaced" in x for x in labels)
    # an old document (open editor / old candidate) still saves and exports – it follows the current song
    r = c.put(f"/api/projects/{pid}/timeline", json={"document": stale, "base_revision": tl["revision"]})
    assert r.status_code == 200, r.text
    assert c.get(f"/api/projects/{pid}/timeline").json()["timeline"]["document"]["audio"]["media_id"] == new["id"]
    sel = c.post(f"/api/candidates/{cands[1]['id']}/select").json()
    assert sel["version"]["document"]["audio"]["media_id"] == new["id"]
    r = c.post(f"/api/projects/{pid}/renders", json={"kind": "preview", "preview_quality": 360})
    assert r.status_code == 202, r.text
    run_jobs()
    assert c.get(f"/api/renders/{r.json()['render']['id']}").json()["render"]["status"] == "done"
