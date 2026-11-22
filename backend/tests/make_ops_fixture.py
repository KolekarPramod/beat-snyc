"""Regenerate tests/fixtures/timeline_ops_cases.json (golden cases shared by Python + TypeScript ops).

Run: ``.venv/bin/python -m tests.make_ops_fixture`` from backend/.
"""
from __future__ import annotations

import json
from pathlib import Path

from app.editor.timeline_ops import apply_op, normalize

MEDIA = {"a": 10.0, "b": 6.0, "c": 2.0}


def base_doc() -> dict:
    clips = [
        {"id": "c1", "media_id": "a", "src_in": 0.0, "src_out": 2.0, "speed": 1.0, "locked": False, "edited": False,
         "transition_in": {"type": "cut", "duration": 0.0}},
        {"id": "c2", "media_id": "b", "src_in": 1.0, "src_out": 2.5, "speed": 1.0, "locked": False, "edited": False,
         "transition_in": {"type": "crossfade", "duration": 0.5}},
        {"id": "c3", "media_id": "a", "src_in": 4.0, "src_out": 5.0, "speed": 0.5, "locked": True, "edited": False,
         "transition_in": {"type": "flash", "duration": 0.2}},
        {"id": "c4", "media_id": "c", "src_in": 0.0, "src_out": 1.0, "speed": 1.0, "locked": False, "edited": False,
         "transition_in": {"type": "fade_black", "duration": 0.4}},
    ]
    return normalize({"schema": 1, "fps": 30, "canvas": [3840, 2160], "fit": "blur", "preset": "balanced", "outro_fade": 1.0,
                      "audio": {"media_id": "music", "offset": 0.0, "gain": 1.0, "source_audio_mix": 0.0},
                      "tracks": [{"id": "v1", "kind": "video", "clips": clips}]})


CASES = [
    ("move to front", {"type": "move", "clip_id": "c3", "to_index": 0}),
    ("move to end", {"type": "move", "clip_id": "c1", "to_index": 10}),
    ("trim in/out", {"type": "trim", "clip_id": "c2", "src_in": 0.5, "src_out": 3.0}),
    ("trim clamps to media", {"type": "trim", "clip_id": "c4", "src_out": 9.0}),
    ("trim end to time", {"type": "trim_end_to", "clip_id": "c1", "end_time": 1.5}),
    ("split", {"type": "split", "clip_id": "c1", "time": 0.75, "new_id": "c1b"}),
    ("split slowed clip", {"type": "split", "clip_id": "c3", "time": 4.5, "new_id": "c3b"}),
    ("duplicate", {"type": "duplicate", "clip_id": "c2", "new_id": "c2d"}),
    ("replace keeps duration", {"type": "replace", "clip_id": "c1", "media_id": "b", "src_in": 5.0}),
    ("replace short media slows", {"type": "replace", "clip_id": "c2", "media_id": "c", "src_in": 0.0}),
    ("delete", {"type": "delete", "clip_id": "c2"}),
    ("insert", {"type": "insert", "index": 1, "media_id": "b", "src_in": 2.0, "src_out": 3.2, "new_id": "n1"}),
    ("speed up", {"type": "set_speed", "clip_id": "c1", "speed": 2.0}),
    ("speed clamps to media", {"type": "set_speed", "clip_id": "c4", "speed": 4.0}),
    ("transition", {"type": "set_transition", "clip_id": "c4", "transition": "crossfade", "duration": 5.0}),
    ("first clip crossfade becomes fade", {"type": "set_transition", "clip_id": "c1", "transition": "crossfade", "duration": 0.3}),
    ("lock", {"type": "set_lock", "clip_id": "c1", "locked": True}),
    ("doc settings", {"type": "set_doc", "fit": "crop", "outro_fade": 2.0, "source_audio_mix": 0.3}),
    ("doc canvas + smart fit", {"type": "set_doc", "canvas": [1080, 1920], "fit": "smart"}),
    ("reframe manual position", {"type": "set_reframe", "clip_id": "c2", "x": 0.3, "y": 0.62, "zoom": 1.25}),
    ("reframe fit override", {"type": "set_reframe", "clip_id": "c1", "fit": "smart", "mode": "auto"}),
    ("reframe clamps", {"type": "set_reframe", "clip_id": "c3", "mode": "manual", "x": 1.7, "y": -0.2, "zoom": 9}),
    ("reframe clear fit", {"type": "set_reframe", "clip_id": "c4", "fit": None}),
]
ERRORS = [
    ("split too close to edge", {"type": "split", "clip_id": "c1", "time": 0.05}),
    ("speed out of range", {"type": "set_speed", "clip_id": "c1", "speed": 8.0}),
    ("unknown clip", {"type": "delete", "clip_id": "zz"}),
    ("unknown op", {"type": "explode", "clip_id": "c1"}),
    ("odd canvas", {"type": "set_doc", "canvas": [1081, 1920]}),
    ("tiny canvas", {"type": "set_doc", "canvas": [64, 64]}),
    ("bad reframe mode", {"type": "set_reframe", "clip_id": "c1", "mode": "spin"}),
    ("bad fit", {"type": "set_reframe", "clip_id": "c1", "fit": "stretch"}),
    ("bad doc fit", {"type": "set_doc", "fit": "stretch"}),
]


def build() -> dict:
    base = base_doc()
    cases = [{"name": n, "op": op, "expected": apply_op(base, op, MEDIA)} for n, op in CASES]
    return {"media": MEDIA, "base": base, "cases": cases, "errors": [{"name": n, "op": op} for n, op in ERRORS]}


if __name__ == "__main__":
    out = Path(__file__).parent / "fixtures" / "timeline_ops_cases.json"
    out.write_text(json.dumps(build(), indent=1))
    print(f"wrote {out}")
