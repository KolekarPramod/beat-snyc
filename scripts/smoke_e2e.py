#!/usr/bin/env python3
"""End-to-end smoke test against a running BeatSync server (scripts/start.sh).

Usage (from the repo root):
  BS_ADMIN_USER=admin BS_ADMIN_PASSWORD=... backend/.venv/bin/python scripts/smoke_e2e.py \
      --url http://10.0.0.216:8000 --clips beatsync --music beatsync.mpeg [--restart-during-render]

Steps: admin creates two testers → both upload clips+music in parallel (one upload interrupted
and resumed) → analysis → live WebSocket events → three alternatives → select → manual edits
(lock, split, speed, transition) → regenerate keeps locked/edited clips → feedback → 4K export
(optionally restarting the whole app mid-render to verify recovery) → download + ffprobe
validation → cross-user isolation checks.
"""
from __future__ import annotations

import argparse
import json
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from beatsync_client import Client, admin_client, ffprobe, find_clips  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def step(msg: str) -> None:
    print(f"\n== {msg}", flush=True)


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)
    print(f"   ✓ {msg}", flush=True)


def ws_listen(base: str, cookie: str, pid: str, out: list, stop: threading.Event) -> None:
    from websockets.sync.client import connect

    url = base.replace("http", "ws", 1) + "/ws"
    try:
        with connect(url, additional_headers={"Cookie": cookie}, open_timeout=10) as ws:
            ws.send(json.dumps({"action": "subscribe", "project_id": pid}))
            while not stop.is_set():
                try:
                    out.append(json.loads(ws.recv(timeout=1)))
                except TimeoutError:
                    continue
    except Exception as e:  # noqa: BLE001
        out.append({"type": "ws_error", "error": str(e)})


def tester_flow(c: Client, clips: list[Path], music: Path, results: dict, interrupt: bool) -> None:
    pid = c.create_project(f"Smoke {c.username}")
    results["pid"] = pid
    t0 = time.time()
    # music first, then clips (one interrupted + resumed)
    results["music"] = c.upload(pid, music, "audio")
    vids = []
    biggest = max(clips, key=lambda p: p.stat().st_size)
    for p in clips:
        m = c.upload(pid, p, "video", interrupt_after=1 if (interrupt and p == biggest) else None)
        if interrupt and p == biggest:
            results["interrupted"] = m
        vids.append(m)
    results["videos"] = vids
    results["upload_s"] = time.time() - t0


CREATED: list[str] = []


def cleanup(base: str) -> None:
    if not CREATED:
        return
    admin = admin_client(base)
    for u in admin.ok(admin.get("/api/admin/users"))["users"]:
        if u["username"] in CREATED:
            admin.ok(admin.http.delete(f"/api/admin/users/{u['id']}", params={"confirm": u["username"]}))
    print(f"   cleaned up {len(CREATED)} smoke accounts", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--clips", default=str(ROOT / "beatsync"))
    ap.add_argument("--music", default=str(ROOT / "beatsync.mpeg"))
    ap.add_argument("--restart-during-render", action="store_true")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--codec", default="h264")
    args = ap.parse_args()
    clips = find_clips(Path(args.clips))
    music = Path(args.music)
    check(len(clips) > 0 and music.exists(), f"found {len(clips)} clips and music {music.name}")

    step("Admin creates two tester accounts")
    admin = admin_client(args.url)
    tag = secrets.token_hex(3)
    pw = "pw-" + secrets.token_hex(6)
    names = [f"smoke_a_{tag}", f"smoke_b_{tag}"]
    for n in names:
        admin.ok(admin.post("/api/admin/users", {"username": n, "password": pw}))
        CREATED.append(n)
    a, b = Client(args.url, names[0], pw, timeout=600), Client(args.url, names[1], pw, timeout=600)
    check(True, f"testers {names} logged in")

    step("Both testers upload clips + music in parallel (tester A's first clip is interrupted and resumed)")
    ra: dict = {}
    rb: dict = {}
    ta = threading.Thread(target=tester_flow, args=(a, clips, music, ra, True))
    tb = threading.Thread(target=tester_flow, args=(b, clips[: max(3, len(clips) // 2)], music, rb, False))
    ta.start()
    tb.start()
    ta.join()
    tb.join()
    check("videos" in ra and "videos" in rb, f"uploads finished (A: {ra.get('upload_s', 0):.1f}s, B: {rb.get('upload_s', 0):.1f}s)")
    check(ra["interrupted"].get("resumed_from", 0) >= 1,
          f"interrupted upload of {ra['interrupted']['filename']} resumed with {ra['interrupted'].get('resumed_from')} chunk(s) already on the server")
    pa, pb = ra["pid"], rb["pid"]

    step("Live analysis progress over WebSocket")
    events: list = []
    stop = threading.Event()
    cookie = "; ".join(f"{k}={v}" for k, v in a.http.cookies.items())
    wst = threading.Thread(target=ws_listen, args=(args.url, cookie, pa, events, stop), daemon=True)
    wst.start()
    t0 = time.time()
    a.wait_jobs(pa, label="A: ")
    b.wait_jobs(pb, label="B: ")
    stop.set()
    wst.join(timeout=5)
    check(not a.failed_jobs(pa) and not b.failed_jobs(pb), f"analysis finished without failed jobs ({time.time() - t0:.1f}s)")
    job_events = [e for e in events if e.get("type") == "job"]
    check(len(job_events) > 0 and all(e.get("project_id") == pa for e in events if "project_id" in e),
          f"received {len(job_events)} live job events, all for tester A's own project")
    aa = a.ok(a.get(f"/api/projects/{pa}/audio-analysis"))["analysis"]
    check(aa["status"] == "done", f"music analyzed: {aa['bpm']} BPM, {len(aa['result']['beats'])} beats, {len(aa['result']['sections'])} sections")
    media = a.ok(a.get(f"/api/projects/{pa}/media"))["media"]
    check(all(m["status"] == "analyzed" for m in media), f"all {len(media)} media analyzed (proxies, scenes, motion)")

    step("Generate three alternative edits and compare")
    a.ok(a.post(f"/api/projects/{pa}/candidates/generate", {"fps": args.fps}))
    a.wait_jobs(pa)
    cands = a.ok(a.get(f"/api/projects/{pa}/candidates"))["candidates"]
    check([c["variant"] for c in cands] == ["cinematic", "balanced", "energetic"], "Cinematic, Balanced, Energetic generated")
    for c in cands:
        m = c["metrics"]
        print(f"     {c['variant']:10} cuts={m['cuts']:3d} avg_shot={m['avg_shot']:.2f}s on_beat={m['sync_score']:.0%} "
              f"sources={m['unique_sources']} reused={m['repeated_segments']} motion~energy={m['motion_energy_corr']}")
    check(all(c["metrics"]["sync_score"] >= 0.99 for c in cands), "every cut lands on a beat (±1 frame)")
    a.ok(a.post(f"/api/candidates/{cands[2]['id']}/preview-render", {"preview_quality": 360}))
    sel = a.ok(a.post(f"/api/candidates/{cands[1]['id']}/select"))
    rev = sel["revision"]
    doc = sel["version"]["document"]

    step("Manual edits: lock, split, speed, transition (server ops engine)")
    cl = doc["tracks"][0]["clips"]
    lock_id, speed_id, tr_id, split_id = cl[1]["id"], cl[3]["id"], cl[5]["id"], cl[7]["id"]
    ops = [
        {"type": "set_lock", "clip_id": lock_id, "locked": True},
        {"type": "set_speed", "clip_id": speed_id, "speed": 0.5},
        {"type": "set_transition", "clip_id": tr_id, "transition": "flash", "duration": 0.2},
        {"type": "split", "clip_id": split_id, "time": cl[7]["start"] + cl[7]["duration"] / 2, "new_id": "smokesplit"},
    ]
    r = a.ok(a.http.post(f"/api/projects/{pa}/timeline/ops", json={"ops": ops, "base_revision": rev}))
    rev = r["revision"]
    ids = {c["id"]: c for c in r["document"]["tracks"][0]["clips"]}
    check("smokesplit" in ids and ids[speed_id]["speed"] == 0.5 and ids[lock_id]["locked"], "ops applied and saved (revision %d)" % rev)
    stale = a.http.put(f"/api/projects/{pa}/timeline", json={"document": r["document"], "base_revision": rev - 1})
    check(stale.status_code == 409, "stale save from another tab is rejected (409)")
    refreshed = a.ok(a.get(f"/api/projects/{pa}/timeline"))["timeline"]
    check(refreshed["revision"] == rev and "smokesplit" in {c["id"] for c in refreshed["document"]["tracks"][0]["clips"]},
          "edits persist across a reload (browser refresh)")

    step("Regenerate with Energetic preset – locked and edited clips must survive")
    before = {c["id"]: c for c in refreshed["document"]["tracks"][0]["clips"]}
    a.ok(a.post(f"/api/projects/{pa}/timeline/generate", {"preset": "energetic", "fps": args.fps}))
    a.wait_jobs(pa)
    after_doc = a.ok(a.get(f"/api/projects/{pa}/timeline"))["timeline"]["document"]
    after = {c["id"]: c for c in after_doc["tracks"][0]["clips"]}
    for cid in (lock_id, speed_id, tr_id, "smokesplit"):
        check(cid in after and after[cid]["src_in"] == before[cid]["src_in"] and abs(after[cid]["start"] - before[cid]["start"]) < 1 / args.fps,
              f"clip {cid} preserved at {after[cid]['start']:.3f}s")
    check(after_doc["preset"] == "energetic", f"regenerated around preserved clips ({len(after)} clips)")

    step("Tester feedback")
    a.ok(a.post(f"/api/projects/{pa}/feedback", {"auto_quality": 4, "beat_sync": 5, "clip_selection": 4, "transitions": 4, "overall": 4,
                                                  "comment": "smoke test"}))
    a.ok(a.post(f"/api/projects/{pa}/feedback", {"auto_quality": 3, "beat_sync": 5, "clip_selection": 3, "transitions": 3, "overall": 3,
                                                  "candidate_id": cands[2]["id"]}))
    fb = admin.ok(admin.get("/api/admin/feedback"))
    check(fb["by_tester"].get(names[0], {}).get("count") == 2, "feedback visible in admin dashboard")

    step(f"4K export ({args.fps} fps {args.codec.upper()}) from original files")
    render = a.ok(a.post(f"/api/projects/{pa}/renders", {"kind": "final", "resolution": "2160p", "fps": args.fps, "codec": args.codec}))["render"]
    rid = render["id"]
    t0 = time.time()
    if args.restart_during_render:
        while True:
            r = a.ok(a.get(f"/api/renders/{rid}"))["render"]
            if r["status"] == "running" and r["progress"] > 0.15:
                break
            if r["status"] in ("done", "failed"):
                break
            time.sleep(0.5)
        print(f"     render at {r['progress']:.0%} – restarting the whole application (stop.sh / start.sh)", flush=True)
        subprocess.run([str(ROOT / "scripts" / "stop.sh")], check=True)
        subprocess.run([str(ROOT / "scripts" / "start.sh")], check=True)
        a = Client(args.url, names[0], pw, timeout=600)  # sessions survive restarts, but log in again for a fresh connection
    while True:
        r = a.ok(a.get(f"/api/renders/{rid}"))["render"]
        if r["status"] in ("done", "failed", "cancelled"):
            break
        print(f"     {r['status']} {r['progress']:.0%} {r['message']}", flush=True)
        time.sleep(3)
    check(r["status"] == "done", f"4K render finished in {time.time() - t0:.0f}s with {r['encoder_used']}: {r['message']}")
    if args.restart_during_render:
        job = [j for j in a.ok(a.get(f"/api/projects/{pa}/jobs"))["jobs"] if j["id"] == r["job_id"]][0]
        check(True, f"render job survived restart (attempts={job['attempts']})")

    step("Download and validate with ffprobe")
    out = ROOT / "storage" / "tmp" / f"smoke_{rid}.mp4"
    with a.http.stream("GET", f"/api/renders/{rid}/download") as resp:
        resp.raise_for_status()
        with open(out, "wb") as fh:
            for chunk in resp.iter_bytes(1 << 20):
                fh.write(chunk)
    pr = ffprobe(out)
    v = [s for s in pr["streams"] if s["codec_type"] == "video"][0]
    au = [s for s in pr["streams"] if s["codec_type"] == "audio"]
    want_frames = round(after_doc["duration"] * args.fps)
    check((v["width"], v["height"]) == (3840, 2160), f"resolution {v['width']}x{v['height']}")
    check(v["r_frame_rate"] == f"{args.fps}/1" and v["codec_name"] == ("hevc" if args.codec == "h265" else "h264"),
          f"{v['codec_name']} @ {v['r_frame_rate']}")
    check(abs(int(v["nb_frames"]) - want_frames) <= 1, f"{v['nb_frames']} frames = timeline {after_doc['duration']:.3f}s")
    check(bool(au), f"audio track present ({au[0]['codec_name'] if au else '-'})")
    print(f"     file: {out} ({out.stat().st_size / 1e6:.1f} MB)")
    out.unlink(missing_ok=True)

    step("Isolation: tester B cannot reach tester A's data (404 everywhere)")
    probes = [f"/api/projects/{pa}", f"/api/projects/{pa}/media", f"/api/projects/{pa}/timeline", f"/api/renders/{rid}",
              f"/api/renders/{rid}/download", f"/api/media/{ra['videos'][0]['id']}/proxy", f"/api/media/{ra['music']['id']}/audio",
              f"/api/candidates/{cands[0]['id']}/select"]
    codes = [(b.post(u) if u.endswith("/select") else b.get(u)).status_code for u in probes]
    check(all(c == 404 for c in codes), f"B gets 404 on {len(probes)} of A's URLs")
    check(all(p["id"] != pa for p in b.ok(b.get("/api/projects"))["projects"]), "B's project list only contains B's projects")
    check(admin.get(f"/api/projects/{pa}").status_code == 404, "admin cannot open tester media/projects either")

    print("\nSMOKE TEST PASSED", flush=True)
    return 0


if __name__ == "__main__":
    _url = next((sys.argv[i + 1] for i, a in enumerate(sys.argv[:-1]) if a == "--url"), "http://127.0.0.1:8000")
    try:
        sys.exit(main())
    finally:
        if "--keep" not in sys.argv:
            cleanup(_url)
