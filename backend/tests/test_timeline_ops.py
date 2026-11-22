"""Manual editing engine: ops, normalization, validation, and the shared golden fixture."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.editor.timeline_ops import TimelineValidationError, apply_op, clips_of, snap_time, validate_document
from tests.make_ops_fixture import MEDIA, base_doc, build

FIXTURE = Path(__file__).parent / "fixtures" / "timeline_ops_cases.json"


def test_fixture_is_current():
    """The committed golden file must match the Python engine (regenerate with tests/make_ops_fixture.py)."""
    assert json.loads(FIXTURE.read_text()) == json.loads(json.dumps(build()))


@pytest.mark.parametrize("case", json.loads(FIXTURE.read_text())["cases"], ids=lambda c: c["name"])
def test_golden_cases(case):
    data = json.loads(FIXTURE.read_text())
    got = apply_op(data["base"], case["op"], data["media"])
    assert got == case["expected"]
    validate_document(got, {**MEDIA}, {"music"})


@pytest.mark.parametrize("case", json.loads(FIXTURE.read_text())["errors"], ids=lambda c: c["name"])
def test_golden_errors(case):
    with pytest.raises(TimelineValidationError):
        apply_op(base_doc(), case["op"], MEDIA)


def test_split_preserves_total_and_source():
    d = base_doc()
    out = apply_op(d, {"type": "split", "clip_id": "c3", "time": 4.5, "new_id": "x"}, MEDIA)
    assert out["duration"] == pytest.approx(d["duration"])
    a, b = clips_of(out)[2], clips_of(out)[3]
    assert a["src_out"] == b["src_in"]
    assert a["edited"] and b["edited"] and b["transition_in"]["type"] == "cut"


def test_magnetic_starts():
    d = apply_op(base_doc(), {"type": "delete", "clip_id": "c1"}, MEDIA)
    cl = clips_of(d)
    assert cl[0]["start"] == 0.0
    assert d["duration"] == pytest.approx(sum(c["duration"] for c in cl))


def test_validation_rejects_bad_documents():
    good = base_doc()
    with pytest.raises(TimelineValidationError):
        validate_document({**good, "fps": 23}, MEDIA)
    bad = json.loads(json.dumps(good))
    bad["tracks"][0]["clips"][0]["media_id"] = "someone-elses-media"
    with pytest.raises(TimelineValidationError):
        validate_document(bad, MEDIA)
    bad = json.loads(json.dumps(good))
    bad["tracks"][0]["clips"][0]["src_out"] = 99.0
    with pytest.raises(TimelineValidationError):
        validate_document(bad, MEDIA)
    bad = json.loads(json.dumps(good))
    bad["tracks"][0]["clips"][1]["id"] = "c1"
    with pytest.raises(TimelineValidationError):
        validate_document(bad, MEDIA)
    with pytest.raises(TimelineValidationError):
        validate_document("nope", MEDIA)


def test_transition_clamped_to_neighbours():
    d = apply_op(base_doc(), {"type": "set_transition", "clip_id": "c2", "transition": "crossfade", "duration": 10}, MEDIA)
    c = clips_of(d)
    assert c[1]["transition_in"]["duration"] <= 0.45 * min(c[0]["duration"], c[1]["duration"]) + 1e-9


def test_snap():
    assert snap_time(1.04, [0.5, 1.0, 1.5], 0.1) == 1.0
    assert snap_time(1.3, [0.5, 1.0, 1.5], 0.1) == 1.3
