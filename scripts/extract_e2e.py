#!/usr/bin/env python3
"""End-to-end test of the AI Smart Clip Extractor against a running server (scripts/start.sh).

  # 1) upload a long video as an extraction source and wait for proxies + analysis
  BS_USER=… BS_PASSWORD=… backend/.venv/bin/python scripts/extract_e2e.py prepare --source data/PP_wed.mp4
  # 2) extract, export the best clips and download them (default: data/extracted_clips/<source name>/)
  BS_USER=… BS_PASSWORD=… backend/.venv/bin/python scripts/extract_e2e.py extract --source data/PP_wed.mp4 \
      --mode balanced --duration 5 --count 20 --export 20

State (project / media ids) is kept in <out>/.e2e_state.json, so steps can be re-run with other
settings without uploading again. Every exported clip is validated with ffprobe (resolution, frame
rate and duration must match the source and the requested range).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from beatsync_client import Client, ffprobe  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def out_dir(source: Path, out: str | None) -> Path:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", source.stem).strip("._-") or "source"
    d = Path(out) if out else source.parent / "extracted_clips" / stem
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_state(d: Path) -> dict:
    p = d / ".e2e_state.json"
    return json.loads(p.read_text()) if p.exists() else {}


def save_state(d: Path, st: dict) -> None:
    (d / ".e2e_state.json").write_text(json.dumps(st, indent=2))


def client(url: str) -> Client:
    user, pw = os.environ.get("BS_USER"), os.environ.get("BS_PASSWORD")
    if not user or not pw:
        raise SystemExit("Set BS_USER and BS_PASSWORD (any tester account)")
    return Client(url, user, pw, timeout=600)


def wait_media(c: Client, pid: str, mid: str, timeout: float = 4 * 3600) -> dict:
    t0, last = time.time(), ""
    while time.time() - t0 < timeout:
        m = c.ok(c.get(f"/api/media/{mid}"))["media"]
        jobs = c.ok(c.get(f"/api/projects/{pid}/jobs?active=true"))["jobs"]
        msg = f"{m['status']}: " + ", ".join(f"{j['kind']} {int(j['progress'] * 100)}% {j['message']}" for j in jobs if j["ref_id"] == mid)
        if msg != last:
            print(f"   [{time.time() - t0:6.0f}s] {msg}", flush=True)
            last = msg
        if m["status"] == "failed":
            raise RuntimeError(f"media failed: {m['error']}")
        if m["status"] == "analyzed":
            return m
        time.sleep(5)
    raise TimeoutError("processing did not finish")


def prepare(a: argparse.Namespace) -> None:
    src = Path(a.source).resolve()
    d = out_dir(src, a.out)
    st = load_state(d)
    c = client(a.url)
    if not st.get("project_id"):
        st["project_id"] = c.ok(c.post("/api/projects", {"name": f"Clip extractor – {src.stem}"}))["project"]["id"]
        save_state(d, st)
    pid = st["project_id"]
    if not st.get("media_id"):
        print(f"== Uploading {src.name} ({src.stat().st_size / 1024**3:.2f} GB) as an extraction source", flush=True)
        t0 = time.time()

        def prog(n: int, total: int) -> None:
            if n % 50 == 0 or n == total:
                print(f"   {n}/{total} chunks ({(time.time() - t0):.0f}s)", flush=True)

        m = c.upload(pid, src, "video", role="source", progress=prog)
        st["media_id"] = m["id"]
        st["upload_s"] = round(time.time() - t0, 1)
        save_state(d, st)
        print(f"   uploaded in {st['upload_s']}s, role={m['role']}", flush=True)
    print("== Waiting for proxies + analysis", flush=True)
    t0 = time.time()
    m = wait_media(c, pid, st["media_id"])
    st.setdefault("process_s", round(time.time() - t0, 1))
    save_state(d, st)
    print(f"   ready: {m['width']}x{m['height']} @ {m['fps']} fps, {m['duration']:.1f}s, "
          f"{(m.get('analysis') or {}).get('summary', {}).get('scene_count')} scenes", flush=True)


def extract(a: argparse.Namespace) -> None:
    src = Path(a.source).resolve()
    d = out_dir(src, a.out)
    st = load_state(d)
    if not st.get("media_id"):
        raise SystemExit("run 'prepare' first")
    c = client(a.url)
    pid, mid = st["project_id"], st["media_id"]
    body = {"source_ids": [mid], "duration": a.duration, "mode": a.mode, "count": None if a.count == 0 else a.count,
            "min_quality": a.min_quality, "dedupe": not a.no_dedupe}
    print(f"== Extracting: {body}", flush=True)
    t0 = time.time()
    run = c.ok(c.post(f"/api/projects/{pid}/extract/runs", body))["run"]
    last = ""
    while True:
        run = c.ok(c.get(f"/api/extract/runs/{run['id']}"))["run"]
        msg = f"{run['status']} {int(run['progress'] * 100)}% {run['message']}"
        if msg != last:
            print(f"   [{time.time() - t0:6.0f}s] {msg}", flush=True)
            last = msg
        if run["status"] in ("done", "failed", "cancelled"):
            break
        time.sleep(2)
    if run["status"] != "done":
        raise RuntimeError(f"extraction {run['status']}: {run['error']}")
    extract_s = round(time.time() - t0, 1)
    state = c.ok(c.get(f"/api/projects/{pid}/extract"))
    clips = sorted([x for x in state["clips"] if x["run_id"] == run["id"]], key=lambda x: x["rank"])
    print(f"   {len(clips)} clips in {extract_s}s · summary: {json.dumps(run['summary'])}", flush=True)
    for x in clips:
        print(f"   #{x['rank']:>3} {x['start']:8.2f}–{x['end']:8.2f}s score {x['score']:.3f}  [{', '.join(x['tags'])}]  {x['description']}")
    for x in clips[:a.thumbs]:
        r = c.get(f"/api/extract/clips/{x['id']}/thumb")
        if r.status_code == 200:
            (d / "thumbs").mkdir(exist_ok=True)
            (d / "thumbs" / f"clip{x['rank']:03d}.jpg").write_bytes(r.content)

    report = {"run": run, "extract_seconds": extract_s, "clips": clips, "exports": []}
    if a.export:
        chosen = clips[:a.export]
        print(f"== Exporting {len(chosen)} clips", flush=True)
        t1 = time.time()
        job = c.ok(c.post(f"/api/projects/{pid}/extract/export", {"clip_ids": [x["id"] for x in chosen]}))["job"]
        while True:
            j = next((x for x in c.ok(c.get(f"/api/projects/{pid}/jobs"))["jobs"] if x["id"] == job["id"]), job)
            if j["status"] in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(2)
        export_s = round(time.time() - t1, 1)
        print(f"   export job {j['status']} in {export_s}s ({j.get('error') or ''})", flush=True)
        report["export_seconds"] = export_s
        src_media = c.ok(c.get(f"/api/media/{mid}"))["media"]
        state = c.ok(c.get(f"/api/projects/{pid}/extract"))
        byid = {x["id"]: x for x in state["clips"]}
        ok = 0
        for x in chosen:
            x = byid[x["id"]]
            if x["export_status"] != "done":
                print(f"   ✗ clip #{x['rank']}: {x['export_status']} {x['export_error']}")
                continue
            r = c.get(f"/api/extract/clips/{x['id']}/download")
            name = re.search(r'filename="?([^";]+)', r.headers.get("content-disposition", "")).group(1)
            path = d / name
            path.write_bytes(r.content)
            info = ffprobe(path)
            v = next(s for s in info["streams"] if s["codec_type"] == "video")
            n, den = (int(p) for p in v["avg_frame_rate"].split("/"))
            fps = n / den if den else 0.0
            dur = float(info["format"]["duration"])
            want = x["end"] - x["start"]
            checks = {"resolution": (v["width"], v["height"]) == (src_media["width"], src_media["height"]),
                      "fps": abs(fps - src_media["fps"]) < 0.05, "duration": abs(dur - want) <= 2.5 / max(1.0, fps) + 0.05,
                      "audio": any(s["codec_type"] == "audio" for s in info["streams"]) == bool(src_media["has_audio"])}
            good = all(checks.values())
            ok += good
            report["exports"].append({"rank": x["rank"], "file": name, "start": x["start"], "end": x["end"],
                                      "width": v["width"], "height": v["height"], "fps": round(fps, 3), "codec": v["codec_name"],
                                      "duration": round(dur, 3), "expected": round(want, 3), "size_mb": round(path.stat().st_size / 1e6, 2),
                                      "checks": checks, "tags": x["tags"], "description": x["description"]})
            print(f"   {'✓' if good else '✗'} {name}: {v['width']}x{v['height']} {v['codec_name']} {fps:.2f} fps "
                  f"{dur:.3f}s (want {want:.3f}s) {path.stat().st_size / 1e6:.1f} MB {'' if good else checks}", flush=True)
        # the exported clips must now be regular clips of the project (proxies + analysis → usable in the editor)
        lib = [m for m in c.ok(c.get(f"/api/projects/{pid}/media"))["media"] if m.get("extracted_from")]
        print(f"   {ok}/{len(chosen)} exports valid · {len(lib)} extracted clips in the project library", flush=True)
        report["library_clips"] = len(lib)
    (d / "report.json").write_text(json.dumps(report, indent=2))
    print(f"== Report: {d / 'report.json'}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["prepare", "extract"])
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--source", required=True)
    ap.add_argument("--out", default=None, help="default: <source dir>/extracted_clips/<source name>")
    ap.add_argument("--mode", default="balanced", choices=["cinematic", "action", "balanced", "scene"])
    ap.add_argument("--duration", type=float, default=5.0)
    ap.add_argument("--count", type=int, default=20, help="0 = all")
    ap.add_argument("--min-quality", type=float, default=0.35)
    ap.add_argument("--no-dedupe", action="store_true")
    ap.add_argument("--export", type=int, default=0, help="export + download the N best clips")
    ap.add_argument("--thumbs", type=int, default=0, help="download the N best thumbnails")
    a = ap.parse_args()
    (prepare if a.cmd == "prepare" else extract)(a)


if __name__ == "__main__":
    main()
