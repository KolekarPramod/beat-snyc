"""API tests: full pipeline, multi-user isolation, security, uploads (resume / concurrency / quota)."""
from __future__ import annotations

import asyncio
import threading
from datetime import timedelta

import pytest

from app.core.db import session_scope
from app.core.lan import is_allowed_client
from app.core.middleware import LANGuardMiddleware
from app.models import Job, UploadSession, User
from app.models.base import utcnow
from tests.conftest import login_client, make_user, run_jobs, upload_file


# ------------------------------------------------------------------ full pipeline (session-scoped)
@pytest.fixture(scope="module")
def pipeline(app, clip_set, music_mp3):  # type: ignore[no-untyped-def]
    """Tester 'alice' runs the whole workflow; returns ids used by the isolation tests."""
    make_user("alice")
    c = login_client(app, "alice")
    c.__enter__()
    pid = c.post("/api/projects", json={"name": "Alice trip"}).json()["project"]["id"]
    vids = [upload_file(c, pid, p, "video")["id"] for p in clip_set]
    music = upload_file(c, pid, music_mp3, "audio")["id"]
    run_jobs()
    media = c.get(f"/api/projects/{pid}/media").json()["media"]
    assert all(m["status"] == "analyzed" for m in media), [(m["filename"], m["status"], m["error"]) for m in media]
    r = c.post(f"/api/projects/{pid}/candidates/generate", json={})
    assert r.status_code == 202, r.text
    run_jobs()
    cands = c.get(f"/api/projects/{pid}/candidates").json()["candidates"]
    assert [x["variant"] for x in cands] == ["cinematic", "balanced", "energetic"]
    sel = c.post(f"/api/candidates/{cands[1]['id']}/select").json()
    tl = c.get(f"/api/projects/{pid}/timeline").json()["timeline"]
    r = c.post(f"/api/projects/{pid}/renders", json={"kind": "preview", "preview_quality": 360})
    assert r.status_code == 202, r.text
    render_id = r.json()["render"]["id"]
    run_jobs()
    fb = c.post(f"/api/projects/{pid}/feedback", json={"auto_quality": 4, "beat_sync": 5, "clip_selection": 3,
                                                        "transitions": 4, "overall": 4, "comment": "nice"}).json()["feedback"]
    upl = c.post(f"/api/projects/{pid}/uploads", json={"filename": "x.mp4", "size": 10, "kind": "video"}).json()["upload"]
    jobs = c.get(f"/api/projects/{pid}/jobs").json()["jobs"]
    data = {"client": c, "pid": pid, "videos": vids, "music": music, "candidates": cands, "render_id": render_id,
            "selected": sel, "timeline": tl, "feedback": fb, "upload": upl, "job": jobs[0]["id"]}
    yield data
    c.__exit__(None, None, None)


def test_pipeline_outputs(pipeline):
    c = pipeline["client"]
    pid = pipeline["pid"]
    aa = c.get(f"/api/projects/{pid}/audio-analysis").json()["analysis"]
    assert aa["status"] == "done" and abs(aa["bpm"] - 124) < 3
    r = c.get(f"/api/renders/{pipeline['render_id']}").json()["render"]
    assert r["status"] == "done", r
    assert r["output"]["probe"]["height"] == 360
    d = c.get(f"/api/renders/{pipeline['render_id']}/download")
    assert d.status_code == 200 and d.headers["content-type"] == "video/mp4" and len(d.content) > 1000
    assert "attachment" in d.headers["content-disposition"]
    assert c.get(f"/api/media/{pipeline['videos'][0]}/proxy?q=360").status_code == 200
    assert c.get(f"/api/media/{pipeline['music']}/audio").status_code == 200
    wf = c.get(f"/api/media/{pipeline['music']}/waveform").json()
    assert len(wf["peaks"]) > 100
    proj = c.get(f"/api/projects/{pid}").json()["project"]
    assert proj["summary"]["videos"] == 6 and proj["summary"]["videos_analyzed"] == 6


def test_timeline_versioning_conflict_restore(pipeline):
    c, pid = pipeline["client"], pipeline["pid"]
    tl = c.get(f"/api/projects/{pid}/timeline").json()["timeline"]
    doc, rev = tl["document"], tl["revision"]
    doc["tracks"][0]["clips"][0]["locked"] = True
    r = c.put(f"/api/projects/{pid}/timeline", json={"document": doc, "base_revision": rev, "autosave": False})
    assert r.status_code == 200, r.text
    new_rev = r.json()["revision"]
    assert new_rev == rev + 1
    # stale revision from another tab -> 409
    stale = c.put(f"/api/projects/{pid}/timeline", json={"document": doc, "base_revision": rev})
    assert stale.status_code == 409
    # invalid doc -> 422
    bad = dict(doc, fps=23)
    assert c.put(f"/api/projects/{pid}/timeline", json={"document": bad, "base_revision": new_rev}).status_code == 422
    # server-side ops
    cid = doc["tracks"][0]["clips"][1]["id"]
    r = c.post(f"/api/projects/{pid}/timeline/ops", json={"base_revision": new_rev, "ops": [
        {"type": "split", "clip_id": cid, "time": doc["tracks"][0]["clips"][1]["start"] + 0.2, "new_id": "splitx"}]})
    assert r.status_code == 200, r.text
    assert any(x["id"] == "splitx" for x in r.json()["document"]["tracks"][0]["clips"])
    versions = c.get(f"/api/projects/{pid}/timeline/versions").json()["versions"]
    assert len(versions) >= 2  # select + manual (ops autosave coalesces into the recent manual version)
    oldest = versions[-1]["number"]
    r = c.post(f"/api/projects/{pid}/timeline/versions/{oldest}/restore")
    assert r.status_code == 200 and r.json()["version"]["source"] == "restore"
    # regenerate keeps the locked clip
    locked_id = doc["tracks"][0]["clips"][0]["id"]
    tl = c.get(f"/api/projects/{pid}/timeline").json()["timeline"]
    d2 = tl["document"]
    d2["tracks"][0]["clips"][0]["locked"] = True
    d2["tracks"][0]["clips"][0]["id"] = locked_id
    c.put(f"/api/projects/{pid}/timeline", json={"document": d2, "base_revision": tl["revision"], "autosave": False})
    assert c.post(f"/api/projects/{pid}/timeline/generate", json={"preset": "energetic"}).status_code == 202
    run_jobs()
    after = c.get(f"/api/projects/{pid}/timeline").json()["timeline"]["document"]
    assert after["preset"] == "energetic"
    assert any(x["id"] == locked_id and x["locked"] for x in after["tracks"][0]["clips"])


def test_bpm_correction(pipeline):
    c, pid = pipeline["client"], pipeline["pid"]
    r = c.patch(f"/api/projects/{pid}/audio-analysis", json={"bpm": 62})
    assert r.status_code == 200
    run_jobs()
    aa = c.get(f"/api/projects/{pid}/audio-analysis").json()["analysis"]
    assert aa["status"] == "done" and aa["bpm"] == 62 and aa["bpm_override"] == 62
    c.patch(f"/api/projects/{pid}/audio-analysis", json={"bpm": None})
    run_jobs()


def test_feedback_stored_against_version(pipeline):
    c, pid = pipeline["client"], pipeline["pid"]
    items = c.get(f"/api/projects/{pid}/feedback").json()["feedback"]
    assert items and items[-1]["timeline_version_id"] and items[-1]["candidate_variant"] == "balanced"
    cid = pipeline["candidates"][2]["id"]
    r = c.post(f"/api/projects/{pid}/feedback", json={"auto_quality": 2, "beat_sync": 3, "clip_selection": 2, "transitions": 2,
                                                       "overall": 2, "candidate_id": cid})
    assert r.json()["feedback"]["candidate_variant"] == "energetic"
    assert c.post(f"/api/projects/{pid}/feedback", json={"auto_quality": 9, "beat_sync": 3, "clip_selection": 2,
                                                          "transitions": 2, "overall": 2}).status_code == 422


# ------------------------------------------------------------------ isolation
def test_other_user_gets_404_everywhere(app, pipeline):
    make_user("bob")
    b = login_client(app, "bob")
    with b:
        p = pipeline
        pid, mid, aid = p["pid"], p["videos"][0], p["music"]
        cand, rid, upl, job = p["candidates"][0]["id"], p["render_id"], p["upload"]["id"], p["job"]
        gets = [
            f"/api/projects/{pid}", f"/api/projects/{pid}/media", f"/api/projects/{pid}/thumb",
            f"/api/projects/{pid}/audio-analysis", f"/api/projects/{pid}/video-analyses", f"/api/projects/{pid}/timeline",
            f"/api/projects/{pid}/timeline/versions", f"/api/projects/{pid}/timeline/versions/1", f"/api/projects/{pid}/candidates",
            f"/api/projects/{pid}/renders", f"/api/projects/{pid}/jobs", f"/api/projects/{pid}/feedback",
            f"/api/projects/{pid}/uploads", f"/api/media/{mid}", f"/api/media/{mid}/proxy", f"/api/media/{mid}/proxy?q=360",
            f"/api/media/{mid}/thumb", f"/api/media/{mid}/scenes/0/thumb", f"/api/media/{mid}/analysis",
            f"/api/media/{aid}/audio", f"/api/media/{aid}/waveform", f"/api/renders/{rid}", f"/api/renders/{rid}/download",
            f"/api/renders/{rid}/file", f"/api/uploads/{upl}",
        ]
        for url in gets:
            r = b.get(url)
            assert r.status_code == 404, (url, r.status_code)
        mutations = [
            ("patch", f"/api/projects/{pid}", {"name": "pwned"}), ("delete", f"/api/projects/{pid}", None),
            ("post", f"/api/projects/{pid}/analyze", {}), ("patch", f"/api/projects/{pid}/audio-analysis", {"bpm": 100}),
            ("post", f"/api/projects/{pid}/uploads", {"filename": "a.mp4", "size": 5, "kind": "video"}),
            ("put", f"/api/uploads/{upl}/chunks/0", None), ("post", f"/api/uploads/{upl}/complete", None),
            ("delete", f"/api/uploads/{upl}", None), ("delete", f"/api/media/{mid}", None),
            ("post", f"/api/projects/{pid}/candidates/generate", {}), ("post", f"/api/candidates/{cand}/select", None),
            ("post", f"/api/candidates/{cand}/preview-render", {}), ("post", f"/api/projects/{pid}/timeline/generate", {}),
            ("put", f"/api/projects/{pid}/timeline", {"document": {}, "base_revision": 0}),
            ("post", f"/api/projects/{pid}/timeline/ops", {"ops": [], "base_revision": 0}),
            ("post", f"/api/projects/{pid}/timeline/versions/1/restore", None), ("post", f"/api/projects/{pid}/renders", {}),
            ("post", f"/api/renders/{rid}/cancel", None), ("post", f"/api/renders/{rid}/save", None),
            ("delete", f"/api/renders/{rid}", None),
            ("post", f"/api/jobs/{job}/retry", None), ("post", f"/api/jobs/{job}/cancel", None),
            ("post", f"/api/projects/{pid}/feedback", {"auto_quality": 1, "beat_sync": 1, "clip_selection": 1, "transitions": 1, "overall": 1}),
        ]
        for method, url, body in mutations:
            kw = {"json": body} if body is not None else ({"content": b"x"} if method == "put" else {})
            r = getattr(b, method)(url, **kw)
            assert r.status_code == 404, (method, url, r.status_code, r.text)
        # bob sees only his own (empty) project list
        assert b.get("/api/projects").json()["projects"] == []
        # tester cannot reach admin routes
        for url in ("/api/admin/users", "/api/admin/jobs", "/api/admin/system", "/api/admin/storage", "/api/admin/feedback"):
            assert b.get(url).status_code == 403
    # alice's data is intact
    assert pipeline["client"].get(f"/api/projects/{pipeline['pid']}").json()["project"]["name"] == "Alice trip"


def test_timeline_cannot_reference_foreign_media(app, pipeline):
    make_user("mallory")
    m = login_client(app, "mallory")
    with m:
        pid = m.post("/api/projects", json={"name": "m"}).json()["project"]["id"]
        # mallory has no timeline; even with a crafted doc referencing alice's media the API refuses
        doc = dict(pipeline["timeline"]["document"])
        r = m.put(f"/api/projects/{pid}/timeline", json={"document": doc, "base_revision": 0})
        assert r.status_code in (404, 422)


def test_websocket_isolation(app, pipeline):
    from app.jobs import queue

    make_user("eve")
    e = login_client(app, "eve")
    with e:
        with e.websocket_connect("/ws") as ws:
            assert ws.receive_json()["type"] == "hello"
            ws.send_json({"action": "subscribe", "project_id": pipeline["pid"]})
            msg = ws.receive_json()
            assert msg["type"] == "error"
    a = pipeline["client"]
    with a.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_json({"action": "subscribe", "project_id": pipeline["pid"]})
        assert ws.receive_json()["type"] == "subscribed"
        with session_scope() as db:
            alice = db.query(User).filter(User.username == "alice").first()
            queue.add_event(db, alice.id, pipeline["pid"], {"type": "probe", "value": 42})
        for _ in range(500):
            got = ws.receive_json()
            assert got.get("project_id") == pipeline["pid"]  # only alice's own project events
            if got["type"] == "probe":
                break
        assert got["type"] == "probe" and got["value"] == 42
    # unauthenticated websocket is refused
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    anon = TestClient(app)
    with pytest.raises(WebSocketDisconnect):
        with anon.websocket_connect("/ws") as ws:
            ws.receive_json()


# ------------------------------------------------------------------ security
def test_auth_required_and_csrf(app):
    from fastapi.testclient import TestClient

    anon = TestClient(app)
    assert anon.get("/api/projects").status_code == 401
    make_user("csrf_user")
    c = login_client(app, "csrf_user")
    r = c.post("/api/projects", json={"name": "x"}, headers={"X-BeatSync": ""})
    assert r.status_code == 403
    assert c.post("/api/projects", json={"name": "x"}).status_code == 201


def test_login_rate_limit(app):
    from fastapi.testclient import TestClient

    from app.api.auth import reset_rate_limits

    reset_rate_limits()
    make_user("rl_user")
    c = TestClient(app, headers={"X-BeatSync": "1"})
    codes = [c.post("/api/auth/login", json={"username": "rl_user", "password": "wrong"}).status_code for _ in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429
    reset_rate_limits()


def test_disabled_user_loses_session(app):
    admin_id = make_user("root_admin", role="admin")
    assert admin_id
    make_user("victim")
    v = login_client(app, "victim")
    adm = login_client(app, "root_admin")
    assert v.get("/api/auth/me").status_code == 200
    with session_scope() as db:
        vid = db.query(User).filter(User.username == "victim").first().id
    assert adm.patch(f"/api/admin/users/{vid}", json={"is_active": False}).status_code == 200
    assert v.get("/api/auth/me").status_code == 401


def test_admin_endpoints(app, pipeline):
    make_user("root_admin", role="admin")
    adm = login_client(app, "root_admin")
    r = adm.post("/api/admin/users", json={"username": "newtester", "password": "pass1234"})
    assert r.status_code == 201
    new_id = r.json()["user"]["id"]
    assert adm.post("/api/admin/users", json={"username": "newtester", "password": "pass1234"}).status_code == 409
    login_client(app, "newtester", "pass1234")
    assert adm.patch(f"/api/admin/users/{new_id}", json={"password": "changed99"}).status_code == 200
    login_client(app, "newtester", "changed99")
    users = adm.get("/api/admin/users").json()["users"]
    assert any(u["username"] == "alice" and u["projects"] >= 1 for u in users)
    sysinfo = adm.get("/api/admin/system").json()
    assert "cpu" in sysinfo["current"] and "lan" in sysinfo["access_urls"] and "queues" in sysinfo
    st = adm.get("/api/admin/storage").json()
    assert any(u["username"] == "alice" and u["used_bytes"] > 0 for u in st["users"])
    fb = adm.get("/api/admin/feedback").json()
    assert fb["overall"]["count"] >= 1 and "balanced" in fb["by_variant"]
    csv = adm.get("/api/admin/feedback.csv")
    assert csv.status_code == 200 and "beat_sync" in csv.text
    # admins do not get testers' media
    assert adm.get(f"/api/projects/{pipeline['pid']}").status_code == 404
    assert adm.get(f"/api/media/{pipeline['videos'][0]}/proxy").status_code == 404
    assert adm.delete(f"/api/admin/users/{new_id}").status_code == 400  # needs confirm
    assert adm.delete(f"/api/admin/users/{new_id}?confirm=newtester").status_code == 200


def test_lan_guard():
    assert is_allowed_client("127.0.0.1") and is_allowed_client("10.0.0.216") and is_allowed_client("192.168.1.20")
    assert is_allowed_client("172.20.3.4") and is_allowed_client("::1") and is_allowed_client("fe80::1")
    assert not is_allowed_client("8.8.8.8") and not is_allowed_client("2001:4860::8888") and not is_allowed_client(None)

    async def inner(scope, receive, send):  # type: ignore[no-untyped-def]
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = LANGuardMiddleware(inner)

    async def call(host: str) -> int:
        sent = []

        async def send(m):  # type: ignore[no-untyped-def]
            sent.append(m)

        async def receive():  # type: ignore[no-untyped-def]
            return {"type": "http.request"}

        await mw({"type": "http", "client": (host, 1234), "path": "/api/health", "method": "GET", "headers": []}, receive, send)
        return sent[0]["status"]

    assert asyncio.run(call("8.8.8.8")) == 403
    assert asyncio.run(call("10.0.0.5")) == 200


# ------------------------------------------------------------------ uploads
def test_upload_interrupt_and_resume(app, client_factory, clip_set):
    c = client_factory("resumer")
    pid = c.post("/api/projects", json={"name": "r"}).json()["project"]["id"]
    from app.core.config import get_settings

    data = clip_set[0].read_bytes() * 3
    key = f"big.mp4:{len(data)}:123"
    s = get_settings()
    orig = s.chunk_size
    s.chunk_size = 64 * 1024  # small chunks to exercise many parts
    try:
        up = c.post(f"/api/projects/{pid}/uploads", json={"filename": "big.mp4", "size": len(data), "kind": "video", "client_key": key}).json()["upload"]
    finally:
        s.chunk_size = orig
    cs, n = up["chunk_size"], up["total_chunks"]
    assert n > 3
    for i in range(0, n, 2):  # "connection drops": only even chunks arrive
        assert c.put(f"/api/uploads/{up['id']}/chunks/{i}", content=data[i * cs:(i + 1) * cs]).status_code == 200
    # truncated chunk is rejected
    assert c.put(f"/api/uploads/{up['id']}/chunks/1", content=data[cs:cs + 10]).status_code == 400
    assert c.post(f"/api/uploads/{up['id']}/complete").status_code == 409
    # page refresh: the client re-inits with the same key and gets the same session back
    again = c.post(f"/api/projects/{pid}/uploads", json={"filename": "big.mp4", "size": len(data), "kind": "video", "client_key": key}).json()["upload"]
    assert again["id"] == up["id"]
    listed = c.get(f"/api/projects/{pid}/uploads?status=incomplete").json()["uploads"]
    assert [u["id"] for u in listed] == [up["id"]]
    missing = [i for i in range(n) if i not in again["received"]]
    for i in missing:
        assert c.put(f"/api/uploads/{up['id']}/chunks/{i}", content=data[i * cs:(i + 1) * cs]).status_code == 200
    r = c.post(f"/api/uploads/{up['id']}/complete")
    assert r.status_code == 200
    from app.models import MediaFile

    with session_scope() as db:
        m = db.get(MediaFile, r.json()["media"]["id"])
        from pathlib import Path

        assert Path(m.original_path).read_bytes() == data


def test_simultaneous_uploads_two_users(app, clip_set, music_mp3):
    make_user("sim1")
    make_user("sim2")
    results: dict[str, list] = {}

    def worker(name: str) -> None:
        c = login_client(app, name)
        with c:
            pid = c.post("/api/projects", json={"name": f"{name} project"}).json()["project"]["id"]
            ids = [upload_file(c, pid, p, "video")["id"] for p in clip_set[:3]]
            ids.append(upload_file(c, pid, music_mp3, "audio")["id"])
            results[name] = [pid, ids, c.get(f"/api/projects/{pid}/media").json()["media"]]

    ts = [threading.Thread(target=worker, args=(n,)) for n in ("sim1", "sim2")]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=120)
    assert set(results) == {"sim1", "sim2"}
    for name, (pid, ids, media) in results.items():
        assert sorted(m["id"] for m in media) == sorted(ids)
    assert not set(results["sim1"][1]) & set(results["sim2"][1])


def test_quota_and_validation(app, client_factory):
    c = client_factory("quota_user")
    pid = c.post("/api/projects", json={"name": "q"}).json()["project"]["id"]
    with session_scope() as db:
        u = db.query(User).filter(User.username == "quota_user").first()
        u.storage_quota_bytes = 1000
    r = c.post(f"/api/projects/{pid}/uploads", json={"filename": "a.mp4", "size": 5000, "kind": "video"})
    assert r.status_code == 413
    r = c.post(f"/api/projects/{pid}/uploads", json={"filename": "evil.exe", "size": 10, "kind": "video"})
    assert r.status_code == 400
    r = c.post(f"/api/projects/{pid}/uploads", json={"filename": "../../etc/passwd.mp4", "size": 10, "kind": "video"})
    assert r.status_code == 201 and r.json()["upload"]["filename"] == "passwd.mp4"


def test_invalid_media_fails_cleanly(app, client_factory, fixtures_dir):
    c = client_factory("badmedia_user")
    pid = c.post("/api/projects", json={"name": "bad"}).json()["project"]["id"]
    fake = fixtures_dir / "fake_upload.mp4"
    fake.write_bytes(b"this is not a video" * 100)
    mid = upload_file(c, pid, fake, "video")["id"]
    run_jobs()
    m = c.get(f"/api/media/{mid}").json()["media"]
    assert m["status"] == "failed" and "video" in m["error"].lower()
    r = c.post(f"/api/projects/{pid}/candidates/generate", json={})
    assert r.status_code == 409


def test_janitor_expires_uploads(app, client_factory):
    from app.services import storage
    from app.services.janitor import run_janitor

    c = client_factory("janitor_user")
    pid = c.post("/api/projects", json={"name": "j"}).json()["project"]["id"]
    up = c.post(f"/api/projects/{pid}/uploads", json={"filename": "a.mp4", "size": 10, "kind": "video"}).json()["upload"]
    c.put(f"/api/uploads/{up['id']}/chunks/0", content=b"0123456789")
    with session_scope() as db:
        s = db.get(UploadSession, up["id"])
        s.expires_at = utcnow() - timedelta(hours=1)
    stats = run_janitor()
    assert stats["uploads_expired"] >= 1
    assert not storage.upload_dir(up["id"]).exists()
    assert c.get(f"/api/uploads/{up['id']}").json()["upload"]["status"] == "expired"


@pytest.fixture(autouse=True, scope="module")
def _no_leftover_jobs():
    yield
    with session_scope() as db:
        db.query(Job).filter(Job.status == "queued").delete()


def _lock_free() -> bool:
    """True if another connection can take the SQLite write lock right now."""
    import sqlite3

    from app.core.config import get_settings

    con = sqlite3.connect(get_settings().db_url.removeprefix("sqlite:///"), timeout=0.2, isolation_level=None)
    try:
        con.execute("BEGIN IMMEDIATE")
        con.execute("ROLLBACK")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        con.close()


def test_filesystem_work_never_holds_db_lock(app, client_factory, clip_set, monkeypatch):
    """Regression: slow disk work (assembling uploads, janitor deletes) must not block other writers."""
    import os
    import time as _t

    from app.services import janitor as jan
    from app.services import storage
    from app.services import uploads as up_svc

    probes: list[bool] = []
    real_assemble = up_svc.assemble

    def assemble_probe(plan):  # type: ignore[no-untyped-def]
        probes.append(_lock_free())
        return real_assemble(plan)

    monkeypatch.setattr(up_svc, "assemble", assemble_probe)
    c = client_factory("lockprobe")
    pid = c.post("/api/projects", json={"name": "lock"}).json()["project"]["id"]
    upload_file(c, pid, clip_set[0], "video")

    old = storage.root() / "tmp" / "00000000-dead-beef-0000-000000000000"
    old.mkdir(parents=True, exist_ok=True)
    (old / "piece.mp4").write_bytes(b"x" * 1000)
    past = _t.time() - 3600
    os.utime(old, (past, past))
    real_remove = storage.remove_tree

    def remove_probe(p):  # type: ignore[no-untyped-def]
        probes.append(_lock_free())
        real_remove(p)

    monkeypatch.setattr(jan.storage, "remove_tree", remove_probe)
    assert jan.run_janitor()["tmp_removed"] >= 1
    assert probes and all(probes), probes
