#!/usr/bin/env python3
"""Load test: full pipeline on a folder of 30–100 real clips (or N synthetic clips).

  BS_ADMIN_USER=admin BS_ADMIN_PASSWORD=... backend/.venv/bin/python scripts/load_test.py \
      --clips /path/to/clips --music song.mp3 [--url http://127.0.0.1:8000] [--render]
  ... scripts/load_test.py --synthetic 100 --music beatsync.mpeg

Reports upload/analysis/generation/render timings and peak CPU/RAM/GPU/ffmpeg usage
(sampled from the admin system endpoint).
"""
from __future__ import annotations

import argparse
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from beatsync_client import Client, admin_client, find_clips  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def synth_clips(n: int, out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    srcs = ["testsrc2=size=1920x1080:rate=30", "mandelbrot=size=1920x1080:rate=30", "cellauto=s=1920x1080:rate=30",
            "life=s=1920x1080:mold=10:rate=30:ratio=0.1", "smptehdbars=size=1920x1080:rate=30"]
    paths = []
    for i in range(n):
        p = out / f"synthetic_{i:03d}.mp4"
        if not p.exists():
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-t", str(2 + i % 5), "-i", srcs[i % len(srcs)],
                            "-vf", f"hue=h={i * 37 % 360}", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(p)], check=True)
        paths.append(p)
    return paths


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--clips")
    ap.add_argument("--synthetic", type=int, default=0)
    ap.add_argument("--music", required=True)
    ap.add_argument("--render", action="store_true", help="also run a 4K export")
    ap.add_argument("--keep", action="store_true", help="keep the load-test account")
    args = ap.parse_args()
    if args.clips:
        clips = find_clips(Path(args.clips))
    else:
        clips = synth_clips(args.synthetic or 100, ROOT / "storage" / "tmp" / "loadtest_clips")
    print(f"{len(clips)} clips, music {args.music}")

    admin = admin_client(args.url)
    name, pw = f"load_{secrets.token_hex(3)}", "pw-" + secrets.token_hex(6)
    admin.ok(admin.post("/api/admin/users", {"username": name, "password": pw, "storage_quota_gb": 500}))
    c = Client(args.url, name, pw, timeout=600)

    peaks = {"cpu": 0.0, "ram": 0.0, "gpu": 0.0, "gpu_enc": 0.0, "ffmpeg": 0, "worker_rss_mb": 0.0}
    stop = threading.Event()

    def sampler() -> None:
        while not stop.is_set():
            try:
                cur = admin.ok(admin.get("/api/admin/system?hours=0.01"))["current"]
                peaks["cpu"] = max(peaks["cpu"], cur["cpu"])
                peaks["ram"] = max(peaks["ram"], cur["ram"])
                peaks["ffmpeg"] = max(peaks["ffmpeg"], len(cur["ffmpeg"]))
                peaks["worker_rss_mb"] = max(peaks["worker_rss_mb"], cur["worker_rss_mb"])
                if cur["gpu"]:
                    peaks["gpu"] = max(peaks["gpu"], cur["gpu"]["util"] or 0)
                    peaks["gpu_enc"] = max(peaks["gpu_enc"], cur["gpu"]["enc_util"] or 0)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(2)

    threading.Thread(target=sampler, daemon=True).start()
    timings = {}
    pid = c.create_project(f"Load test {len(clips)} clips")
    t = time.time()
    c.upload(pid, Path(args.music), "audio")
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(3) as ex:
        list(ex.map(lambda p: c.upload(pid, p, "video"), clips))
    timings["upload"] = time.time() - t
    t = time.time()
    c.wait_jobs(pid, label="analysis ")
    timings["proxies+analysis"] = time.time() - t
    failed = c.failed_jobs(pid)
    t = time.time()
    c.ok(c.post(f"/api/projects/{pid}/candidates/generate", {}))
    c.wait_jobs(pid)
    timings["3 alternatives"] = time.time() - t
    cands = c.ok(c.get(f"/api/projects/{pid}/candidates"))["candidates"]
    for cd in cands:
        m = cd["metrics"]
        print(f"  {cd['variant']:10} cuts={m['cuts']} avg={m['avg_shot']:.2f}s on_beat={m['sync_score']:.0%} "
              f"sources={m['unique_sources']}/{len(clips)} reused={m['repeated_segments']}")
    if args.render and cands:
        c.ok(c.post(f"/api/candidates/{cands[1]['id']}/select"))
        t = time.time()
        r = c.ok(c.post(f"/api/projects/{pid}/renders", {"kind": "final", "resolution": "2160p", "fps": 30}))["render"]
        while True:
            r = c.ok(c.get(f"/api/renders/{r['id']}"))["render"]
            if r["status"] in ("done", "failed", "cancelled"):
                break
            time.sleep(3)
        timings["4K render"] = time.time() - t
        print(f"  render: {r['status']} {r['message']} encoder={r['encoder_used']}")
    stop.set()
    print("\nTimings:")
    for k, v in timings.items():
        print(f"  {k:18} {v:8.1f} s")
    print(f"Peaks: CPU {peaks['cpu']:.0f}%  RAM {peaks['ram']:.0f}%  GPU {peaks['gpu']:.0f}% (NVENC {peaks['gpu_enc']:.0f}%)  "
          f"ffmpeg procs {peaks['ffmpeg']}  worker tree RSS {peaks['worker_rss_mb']:.0f} MB")
    print(f"Failed jobs: {len(failed)}" + "".join(f"\n  {j['kind']}: {j['error']}" for j in failed))
    if not args.keep:
        admin.ok(admin.http.delete(f"/api/admin/users/{c.user['id']}", params={"confirm": name}))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
