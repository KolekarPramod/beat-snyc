"""Duration mode (complete audio / all videos) and duplicate-footage detection."""
from __future__ import annotations

import copy

import pytest

from app.core.ffmpeg import ffprobe_json
from app.editor import coverage
from app.editor.coverage import clean_edit, find_duplicates
from app.editor.generator import generate_alternatives, generate_timeline
from app.editor.timeline_ops import clips_of, validate_document
from app.rendering.encoder import mux_command
from tests.conftest import ffmpeg, login_client, make_user, run_jobs, upload_file
from tests.test_generator import FPS, make_audio, make_clips


def _media(doc: dict) -> set[str]:
    return {c["media_id"] for c in clips_of(doc)}


def _copy_clip(clip: dict, new_id: str, skip_scenes: int = 0) -> dict:
    """Same footage under another id (``skip_scenes`` > 0: a trimmed copy starting later)."""
    c = copy.deepcopy(clip)
    c["media_id"] = new_id
    sc = c["analysis"]["scenes"][skip_scenes:]
    off = sc[0]["start"]
    for i, s in enumerate(sc):
        s["start"], s["end"], s["index"] = round(s["start"] - off, 3), round(s["end"] - off, 3), i
    c["analysis"]["scenes"] = sc
    c["duration"] = round(clip["duration"] - off, 3)
    return c


def _with_duplicates() -> list[dict]:
    base = make_clips(6)
    return base + [_copy_clip(base[0], "copy0"), _copy_clip(base[1], "trim1", skip_scenes=1)]


def _check_contiguous(doc: dict, clips: list[dict]) -> None:
    durs = {c["media_id"]: c["duration"] for c in clips}
    cl = clips_of(doc)
    assert cl and cl[0]["start"] == 0.0
    for a, b in zip(cl, cl[1:]):
        assert b["start"] == pytest.approx(a["start"] + a["duration"], abs=1e-6)
    for c in cl:
        assert 0 <= c["src_in"] < c["src_out"] <= durs[c["media_id"]] + 1e-6


# ------------------------------------------------------------------ options


def test_clean_edit_defaults_and_validation():
    assert clean_edit(None) == {"duration_mode": "audio", "dedupe": False}
    assert clean_edit({"duration_mode": "videos"}) == {"duration_mode": "videos", "dedupe": False}
    assert clean_edit({"dedupe": 1}) == {"duration_mode": "audio", "dedupe": True}
    for bad in ({"duration_mode": "both"}, "videos", [1]):
        with pytest.raises(ValueError):
            clean_edit(bad)


# ------------------------------------------------------------------ duration mode


def test_default_is_complete_audio_and_unchanged():
    audio, clips = make_audio(), make_clips()
    legacy, m1 = generate_timeline(audio, clips, fps=FPS)
    explicit, m2 = generate_timeline(audio, clips, fps=FPS, duration_mode="audio", dedupe=False)
    assert [(c["media_id"], c["src_in"], c["duration"]) for c in clips_of(legacy)] == \
        [(c["media_id"], c["src_in"], c["duration"]) for c in clips_of(explicit)]
    assert legacy["duration"] == pytest.approx(audio["duration"], abs=1 / FPS)
    assert "loop" not in legacy["audio"]
    cov = legacy["edit"]["coverage"]
    assert cov["duration_mode"] == "audio" and cov["music"] == "full" and not cov["reuse_needed"]
    assert legacy["generator"]["duration_mode"] == "audio" and legacy["generator"]["dedupe"] is False


def test_complete_audio_with_too_little_footage_warns_about_reuse():
    audio, clips = make_audio(40.0), make_clips(3, dur=8.0)  # 24 s of footage for 40 s of music
    doc, m = generate_timeline(audio, clips, fps=FPS, duration_mode="audio")
    assert doc["duration"] == pytest.approx(40.0, abs=1 / FPS)  # the complete song is still covered
    cov = doc["edit"]["coverage"]
    assert cov["reuse_needed"] and cov["footage_seconds"] == pytest.approx(24.0)
    assert m["reused_seconds"] > 10
    warn = [x for x in doc["edit"]["messages"] if x["level"] == "warn"]
    assert warn and "reused" in warn[0]["text"] and "Use all videos" in warn[0]["text"]


@pytest.mark.parametrize("preset", ["cinematic", "balanced", "energetic", "reels"])
def test_all_videos_uses_every_clip_and_trims_music_on_a_beat(preset):
    audio, clips = make_audio(40.0), make_clips(4, dur=8.0)  # 32 s of footage < 40 s song
    doc, m = generate_timeline(audio, clips, preset_name=preset, fps=FPS, duration_mode="videos")
    _check_contiguous(doc, clips)
    assert _media(doc) == {c["media_id"] for c in clips}
    assert m["clips_missing"] == 0 and m["sync_score"] == 1.0
    assert doc["duration"] < 40.0 - 5 and doc["duration"] <= 32.0
    assert any(abs(doc["duration"] - b) < 1.5 / FPS for b in audio["beats"])  # the music is cut on a beat
    assert "loop" not in doc["audio"]
    cov = doc["edit"]["coverage"]
    assert cov["music"] == "trimmed" and cov["music_cut_seconds"] > 5 and not cov["reuse_needed"]
    assert m["reused_seconds"] < 1.0  # (almost) no footage shown twice
    assert "Every clip is used" in doc["edit"]["messages"][0]["text"]


def test_all_videos_includes_every_clip_even_with_many_short_clips():
    audio = make_audio(40.0)
    clips = make_clips(14, dur=2.5)  # fast cuts, many clips: each must still appear
    doc, m = generate_timeline(audio, clips, preset_name="cinematic", fps=FPS, duration_mode="videos")
    assert _media(doc) == {c["media_id"] for c in clips}


def test_all_videos_loops_the_music_when_footage_is_longer():
    audio, clips = make_audio(20.0, loud_from=10.0), make_clips(8, dur=8.0)  # 64 s of footage
    doc, m = generate_timeline(audio, clips, fps=FPS, duration_mode="videos")
    _check_contiguous(doc, clips)
    assert doc["duration"] > 40.0 and doc["audio"]["loop"] is True
    assert _media(doc) == {c["media_id"] for c in clips}
    assert m["sync_score"] == 1.0  # cuts stay on the (looped) beat grid
    cov = doc["edit"]["coverage"]
    assert cov["music"] == "looped" and cov["music_loops"] == 3
    assert doc["edit"]["messages"][0]["level"] == "warn" and "loop" in doc["edit"]["messages"][0]["text"]
    # the loop flag survives validation (saves from the editor)
    v = validate_document(copy.deepcopy(doc), {c["media_id"]: c["duration"] for c in clips}, {""})
    assert v["audio"]["loop"] is True


def test_all_videos_loop_with_song_silence_trim_keeps_offset():
    audio = make_audio(20.0)
    audio["energy"] = [0.0] * 20 + audio["energy"][20:]  # 2 s of silence at the start
    doc, _ = generate_timeline(audio, make_clips(8), fps=FPS, duration_mode="videos", params={"trim_silence": True})
    assert doc["audio"]["offset"] > 1.5 and doc["audio"]["loop"] is True
    assert doc["ai"]["music_trim"]["trail"] == 0.0  # the song plays to its end before looping


def test_all_videos_keeps_every_clip_with_ai_scene_selection():
    audio, clips = make_audio(40.0), make_clips(10, dur=8.0)
    doc, _ = generate_timeline(audio, clips, fps=FPS, duration_mode="videos", params={"scene_keep": 0.3})
    assert _media(doc) == {c["media_id"] for c in clips}
    # complete-audio mode is free to leave weak clips out
    doc2, _ = generate_timeline(audio, clips, fps=FPS, duration_mode="audio", params={"scene_keep": 0.3})
    assert doc2["ai"]["scene_selection"]["scenes_kept"] <= doc["ai"]["scene_selection"]["scenes_kept"]


def test_alternatives_respect_mode():
    audio, clips = make_audio(40.0), make_clips(4)
    alts = generate_alternatives(audio, clips, fps=FPS, duration_mode="videos", dedupe=True)
    for _, doc, m in alts:
        assert doc["edit"]["duration_mode"] == "videos" and doc["edit"]["dedupe"] is True
        assert _media(doc) == {c["media_id"] for c in clips}


def test_locked_clips_survive_a_mode_switch():
    audio, clips = make_audio(40.0), make_clips(4)
    first, _ = generate_timeline(audio, clips, fps=FPS)
    first["tracks"][0]["clips"][1]["locked"] = True
    locked = dict(first["tracks"][0]["clips"][1])
    doc, _ = generate_timeline(audio, clips, fps=FPS, existing=first, duration_mode="videos")
    kept = [c for c in clips_of(doc) if c["id"] == locked["id"]]
    assert kept and kept[0]["start"] == pytest.approx(locked["start"]) and kept[0]["src_in"] == locked["src_in"]


# ------------------------------------------------------------------ duplicate detection


def test_find_duplicates_by_content_not_names():
    clips = _with_duplicates()
    rep = find_duplicates(clips)
    assert set(rep.clip_duplicates) == {"copy0", "trim1"}
    assert rep.clip_duplicates["copy0"]["of"] == "m00"
    assert rep.clip_duplicates["trim1"]["of"] == "m01" and rep.clip_duplicates["trim1"]["aligned"]
    # distinct footage is never matched
    assert not find_duplicates(make_clips(12)).pairs
    # names play no part: same name, different content
    a, b = make_clips(2)
    a["name"] = b["name"] = "IMG_0001.MOV"
    assert not find_duplicates([a, b]).pairs


def test_partial_scene_duplicate_is_not_a_clip_duplicate():
    clips = make_clips(6)
    other = copy.deepcopy(clips[3])
    other["media_id"] = "mix"
    other["analysis"]["scenes"][0]["hist"] = list(clips[0]["analysis"]["scenes"][0]["hist"])
    other["analysis"]["scenes"][0]["motion_curve"] = clips[0]["analysis"]["scenes"][0]["motion_curve"]
    other["analysis"]["scenes"][0]["motion_mean"] = clips[0]["analysis"]["scenes"][0]["motion_mean"]
    rep = find_duplicates(clips + [other])
    assert "mix" not in rep.clip_duplicates
    assert "mix:0" in rep.twins and "m00:0" in rep.twins["mix:0"]


def test_recording_timestamps_and_dark_frames():
    a = make_clips(1)[0]
    b = _copy_clip(a, "b")
    a["meta"], b["meta"] = {"creation_time": "2025-06-01T10:00:00Z"}, {"creation_time": "2025-06-01T10:00:00.5Z"}
    sa, sb = coverage._scenes([a, b])[0], coverage._scenes([a, b])[len(a["analysis"]["scenes"])]
    near = coverage.scene_similarity(sa, sb)
    b["meta"] = {"creation_time": "2025-06-03T10:00:00Z"}  # recorded two days later
    sb2 = coverage._scenes([a, b])[len(a["analysis"]["scenes"])]
    assert coverage.scene_similarity(sa, sb2) < near
    # black frames look identical but carry no content: never matched
    for c in (a, b):
        for s in c["analysis"]["scenes"]:
            s["flags"] = {"dark": True}
    assert not find_duplicates([a, b]).pairs


def test_dedupe_off_never_removes_clips():
    audio, clips = make_audio(40.0), _with_duplicates()
    doc, _ = generate_timeline(audio, clips, fps=FPS, duration_mode="videos", dedupe=False)
    assert _media(doc) == {c["media_id"] for c in clips}  # duplicates included as selected
    assert doc["edit"]["coverage"]["duplicates"] is None


def test_dedupe_on_skips_duplicate_clips_and_reports_them():
    audio, clips = make_audio(40.0), _with_duplicates()
    for c in clips:
        c["name"] = f"{c['media_id']}.mp4"
    for mode in ("audio", "videos"):
        doc, m = generate_timeline(audio, clips, fps=FPS, duration_mode=mode, dedupe=True)
        assert not _media(doc) & {"copy0", "trim1"}
        if mode == "videos":
            assert _media(doc) == {c["media_id"] for c in clips[:6]}  # the originals are all used
        dup = doc["edit"]["coverage"]["duplicates"]
        assert {d["media_id"] for d in dup["clips"]} == {"copy0", "trim1"}
        text = " ".join(x["text"] for x in doc["edit"]["messages"])
        assert "copy0.mp4 ≈ m00.mp4" in text


def test_dedupe_avoids_duplicate_scenes_while_footage_lasts():
    audio, clips = make_audio(30.0), make_clips(8)
    other = copy.deepcopy(clips[3])
    other["media_id"] = "mix"
    src = clips[0]["analysis"]["scenes"][0]
    sc = other["analysis"]["scenes"][0]
    sc.update({k: copy.deepcopy(src[k]) for k in ("hist", "motion_curve", "motion_mean")})
    sc["end"] = round(sc["start"] + (src["end"] - src["start"]), 3)
    other["analysis"]["scenes"][1]["start"] = sc["end"]
    pool = clips + [other]
    span = (src["start"], src["end"])  # same position/length in both clips

    def shown(doc: dict, mid: str) -> list[tuple[float, float]]:
        return [(max(c["src_in"], span[0]), min(c["src_out"], span[1])) for c in clips_of(doc)
                if c["media_id"] == mid and min(c["src_out"], span[1]) > max(c["src_in"], span[0])]

    def overlap(xs: list[tuple[float, float]], ys: list[tuple[float, float]]) -> float:
        return sum(max(0.0, min(b, d) - max(a, c)) for a, b in xs for c, d in ys)

    for seed in range(4):
        doc, _ = generate_timeline(audio, pool, fps=FPS, dedupe=True, seed=seed)
        assert overlap(shown(doc, "m00"), shown(doc, "mix")) < 0.05, "the same moment was shown from both copies"
    assert doc["edit"]["coverage"]["duplicates"]["scene_groups"] >= 1


def test_plan_explains_reuse_loop_and_duplicates():
    audio, clips = make_audio(40.0), _with_duplicates()
    names = {c["media_id"]: f"{c['media_id']}.mp4" for c in clips}
    p = coverage.plan(audio, clips, mode="audio", dedupe=True, names=names)
    assert p["footage_seconds"] == pytest.approx(48.0) and not p["reuse_needed"]
    p = coverage.plan(audio, clips[:3], mode="audio", dedupe=False)
    assert p["reuse_needed"] and p["messages"][0]["level"] == "warn"
    p = coverage.plan(make_audio(10.0, loud_from=5.0), clips, mode="videos", dedupe=False, names=names)
    assert p["music"] == "looped" and p["music_loops"] >= 2
    assert any("Duplicate detection is off" in x["text"] for x in p["messages"])


# ------------------------------------------------------------------ export


def test_mux_command_loops_whole_song():
    from pathlib import Path

    args = mux_command(Path("v.txt"), Path("m.mp3"), None, Path("o.mp4"), duration=30.0, music_offset=1.5, gain=1.0,
                       mix=0.0, outro_fade=1.0, loop=True)
    i = args.index("-stream_loop")
    assert args[i + 1] == "-1" and args[i + 2] == "-i" and "-ss" not in args
    assert "atrim=start=1.500000,asetpts=PTS-STARTPTS," in args[args.index("-filter_complex") + 1]
    plain = mux_command(Path("v.txt"), Path("m.mp3"), None, Path("o.mp4"), duration=30.0, music_offset=1.5, gain=1.0,
                        mix=0.0, outro_fade=1.0)
    assert "-stream_loop" not in plain and "-ss" in plain


def test_looped_music_mux_runs(fixtures_dir, music_mp3):
    from app.core.ffmpeg import run_ffmpeg

    v = fixtures_dir / "loop_v.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc=size=160x120:rate=30:duration=40", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(v))
    lst = fixtures_dir / "loop_list.txt"
    lst.write_text(f"ffconcat version 1.0\nfile '{v.resolve()}'\nduration 40.0\n")
    out = fixtures_dir / "loop_out.mp4"
    run_ffmpeg(mux_command(lst, music_mp3, None, out, duration=40.0, music_offset=0.5, gain=1.0, mix=0.0,
                           outro_fade=1.0, loop=True), timeout=120, check_paths=[out])
    streams = {s["codec_type"]: s for s in ffprobe_json(out)["streams"]}
    assert float(streams["audio"]["duration"]) == pytest.approx(40.0, abs=0.2)  # 16 s song looped to 40 s


# ------------------------------------------------------------------ API


@pytest.fixture(scope="module")
def edit_project(app, clip_set, music_mp3):  # type: ignore[no-untyped-def]
    make_user("edith")
    c = login_client(app, "edith")
    c.__enter__()
    r = c.post("/api/projects", json={"name": "Edit modes", "aspect": "16:9", "resolution": "720p",
                                      "edit": {"duration_mode": "videos", "dedupe": True}})
    assert r.status_code == 201, r.text
    pid = r.json()["project"]["id"]
    before = c.get(f"/api/projects/{pid}/edit/plan").json()
    assert before["ready"] is False and before["plan"] is None
    for p in clip_set:
        upload_file(c, pid, p, "video")
    upload_file(c, pid, music_mp3, "audio")
    run_jobs()
    yield c, pid
    c.__exit__(None, None, None)


def test_edit_options_saved_with_project(edit_project, app):
    c, pid = edit_project
    st = c.get(f"/api/projects/{pid}").json()["project"]["settings"]
    assert st["edit"] == {"duration_mode": "videos", "dedupe": True}
    assert c.patch(f"/api/projects/{pid}", json={"settings": {"edit": {"duration_mode": "nope"}}}).status_code == 422
    assert c.post("/api/projects", json={"name": "x", "edit": {"duration_mode": 3}}).status_code == 422
    r = c.patch(f"/api/projects/{pid}", json={"settings": {"edit": {"dedupe": False}}})
    assert r.json()["project"]["settings"]["edit"] == {"duration_mode": "videos", "dedupe": False}  # partial update merges
    c.patch(f"/api/projects/{pid}", json={"settings": {"edit": {"dedupe": True}}})
    # other users cannot see the plan
    make_user("mallory2")
    with login_client(app, "mallory2") as m:
        assert m.get(f"/api/projects/{pid}/edit/plan").status_code == 404


def test_plan_endpoint_previews_choices(edit_project):
    c, pid = edit_project
    r = c.get(f"/api/projects/{pid}/edit/plan").json()
    assert r["ready"] and r["edit"] == {"duration_mode": "videos", "dedupe": True}
    plan = r["plan"]
    assert plan["clips_total"] == 6 and plan["music"] == "looped"  # 25 s of footage, 16 s song
    dup = plan["duplicates"]["clips"]
    assert [(d["filename"], d["of_filename"]) for d in dup] == [("clip0.mp4", "clip5.mp4")]  # same testsrc footage
    assert plan["clips_used"] == 5
    q = c.get(f"/api/projects/{pid}/edit/plan", params={"duration_mode": "audio", "dedupe": "false"}).json()
    assert q["edit"] == {"duration_mode": "audio", "dedupe": False} and q["plan"]["music"] == "full"
    assert c.get(f"/api/projects/{pid}/edit/plan", params={"duration_mode": "x"}).status_code == 422
    # previewing does not change the saved preference
    assert c.get(f"/api/projects/{pid}").json()["project"]["settings"]["edit"]["duration_mode"] == "videos"


def test_generation_follows_saved_options_and_renders_looped_music(edit_project):
    c, pid = edit_project
    media = {m["filename"]: m["id"] for m in c.get(f"/api/projects/{pid}/media").json()["media"]}
    assert c.post(f"/api/projects/{pid}/candidates/generate", json={}).status_code == 202
    run_jobs()
    cands = c.get(f"/api/projects/{pid}/candidates").json()["candidates"]
    for cand in cands:
        doc = cand["document"]
        assert doc["edit"]["duration_mode"] == "videos" and doc["edit"]["dedupe"] is True
        assert media["clip0.mp4"] not in _media(doc)  # duplicate of clip5 skipped
        assert _media(doc) == {v for k, v in media.items() if k.startswith("clip") and k != "clip0.mp4"}
        assert doc["audio"].get("loop") is True and doc["duration"] > 16.0
    # a per-request override (complete audio, duplicates allowed) without changing the saved choice
    assert c.post(f"/api/projects/{pid}/timeline/generate",
                  json={"preset": "balanced", "edit": {"duration_mode": "audio", "dedupe": False}}).status_code == 202
    run_jobs()
    doc = c.get(f"/api/projects/{pid}/timeline").json()["timeline"]["document"]
    assert doc["edit"]["duration_mode"] == "audio" and "loop" not in doc["audio"]
    assert doc["duration"] == pytest.approx(16.0, abs=0.1)
    assert c.get(f"/api/projects/{pid}").json()["project"]["settings"]["edit"]["duration_mode"] == "videos"
    # select a looped candidate and export it: music covers the whole (longer) video
    c.post(f"/api/candidates/{cands[1]['id']}/select")
    r = c.post(f"/api/projects/{pid}/renders", json={"kind": "preview", "preview_quality": 360})
    assert r.status_code == 202, r.text
    run_jobs()
    rr = c.get(f"/api/renders/{r.json()['render']['id']}").json()["render"]
    assert rr["status"] == "done", rr
    assert rr["output"]["probe"]["has_audio"]
    assert rr["output"]["probe"]["duration"] == pytest.approx(cands[1]["document"]["duration"], abs=0.15)
