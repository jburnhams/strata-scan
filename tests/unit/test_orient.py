"""Orientation detection (orient.py): OSD parsing, sign conversion, real Tesseract OSD on upright and rotated pages, and VLM fallback."""

import os
import subprocess

import cv2
import numpy as np
import pytest
from books import page

from stratascan import layout, orient


@pytest.mark.parametrize(
    ("cw", "ccw"),
    [(0, 0), (90, -90), (180, 180), (270, 90), (360, 0), (-90, 90)],
)
def test_osd_to_ccw(cw, ccw):
    assert orient.osd_to_ccw(cw) == ccw


def test_osd_to_ccw_rejects_non_right_angle():
    with pytest.raises(ValueError, match="multiple of 90"):
        orient.osd_to_ccw(45)


def test_parse_osd_valid_and_invalid():
    stdout = "Page number: 0\nOrientation in degrees: 180\nRotate: 180\nOrientation confidence: 12.37\nScript: Latin\n"
    assert orient.parse_osd(stdout) == (180, 12.37)
    assert orient.parse_osd("Rotate: 90\nOrientation confidence: 5.5\n") == (-90, 5.5)
    assert orient.parse_osd("Rotate: 270\nOrientation confidence: 8.1\n") == (90, 8.1)
    assert orient.parse_osd("no colons here") is None
    assert orient.parse_osd("Rotate: nope\nOrientation confidence: 5.0\n") is None
    assert orient.parse_osd("Rotate: 180\nOrientation confidence: nope\n") is None
    assert orient.parse_osd("Rotate: 45\nOrientation confidence: 9.0\n") is None
    assert orient.parse_osd("Rotate: 180\n") is None


def test_tesseract_osd_on_real_rotated_pages(tmp_path):
    """Real Tesseract OSD detects 0°, 90°, 180° and 270° on a synthetic text page."""
    # Draw a dense multi-line text page so OSD has plenty of characters.
    lines = [
        "Patient questionnaire for Dr Carroll",
        "Thank you for completing this questionnaire about your visit today.",
        "Your feedback is very important in providing your clinician with",
        "information about their work as seen through the eyes of patients.",
        "Please do not write your name on this questionnaire anywhere.",
        "Your answers are completely anonymous and confidential at all times.",
        "Please base your answers only on the consultation you had today.",
        "On a scale of one to five how important was your reason for visiting.",
    ] * 2
    im = page(lines)
    upright = cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR)
    for rot_code, expected_ccw in [
        (None, 0),
        (cv2.ROTATE_180, 180),
        (cv2.ROTATE_90_COUNTERCLOCKWISE, -90),
        (cv2.ROTATE_90_CLOCKWISE, 90),
    ]:
        img = upright if rot_code is None else cv2.rotate(upright, rot_code)
        p = str(tmp_path / f"page_{expected_ccw}.png")
        cv2.imwrite(p, img)
        res = orient.tesseract_osd(p, dpi=300)
        assert res is not None, f"OSD returned None for expected_ccw={expected_ccw}"
        turn, conf = res
        assert turn == expected_ccw
        assert conf >= orient.OSD_MIN_CONF


def test_tesseract_osd_handles_missing_file_and_errors(tmp_path, monkeypatch):
    assert orient.tesseract_osd(str(tmp_path / "missing.png")) is None

    p = str(tmp_path / "blank.png")
    cv2.imwrite(p, np.full((200, 200, 3), 255, dtype=np.uint8))
    # Blank page has too few characters -> returns None cleanly
    assert orient.tesseract_osd(p, dpi=300) is None

    monkeypatch.setattr(orient, "tesseract_binary", lambda: None)
    assert orient.tesseract_osd(p) is None

    monkeypatch.setattr(orient, "tesseract_binary", lambda: "tesseract")

    def boom(*a, **kw):
        raise OSError("boom")

    monkeypatch.setattr(subprocess, "run", boom)
    assert orient.tesseract_osd(p) is None


def test_tesseract_binary_windows_fallback(monkeypatch):
    monkeypatch.setattr(orient.shutil, "which", lambda _name: None)
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(os.path, "isfile", lambda p: p == orient.WINDOWS_TESSERACT)
    assert orient.tesseract_binary() == orient.WINDOWS_TESSERACT


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ("0", 0),
        ("90", -90),
        ("180", 180),
        ("270", 90),
        ("Rotate 180 degrees clockwise.", 180),
        ("not a number", None),
        ("", None),
    ],
)
def test_parse_vlm_orient(reply, expected):
    assert orient.parse_vlm_orient(reply) == expected


def test_vlm_orient_params_and_call():
    assert "temperature" not in orient.vlm_orient_params("/a.jpg", "small")
    assert "temperature" not in orient.vlm_orient_params("/a.jpg", "claude-haiku-5-5-api")
    assert orient.vlm_orient_params("/a.jpg", "qwen3.5-9b-vl")["temperature"] == 0.0

    seen = []

    def fake_run(role, params, model):
        seen.append((role, params, model))
        return {"text": "180"}

    assert orient.vlm_orient("/a.jpg", fake_run, "claude-haiku-5-5-api") == 180
    assert seen[0][0] == "vision-language"
    assert seen[0][1]["image"] == "/a.jpg"

    assert orient.vlm_orient("/b.jpg", fake_run, "claude-haiku-5-5-api", prompt=orient.PHOTO_VLM_PROMPT) == 180
    assert seen[1][1]["prompt"] == orient.PHOTO_VLM_PROMPT

    def fail_run(role, params, model):
        raise layout.CallError("down")

    assert orient.vlm_orient("/a.jpg", fail_run, "claude-haiku-5-5-api") is None


@pytest.mark.parametrize(
    ("option", "ccw"),
    [("top", 0), ("right", 90), ("bottom", 180), ("left", -90)],
)
def test_parse_decide_orient(option, ccw):
    ok = {"results": {"top": {"status": "ok", "answer": {"option": option}}}}
    assert orient.parse_decide_orient(ok) == ccw


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"results": {"top": {"status": "failed", "answer": None}}},
        {"results": {"top": {"status": "ok", "answer": {"option": "x"}}}},
    ],
)
def test_parse_decide_orient_unanswered(bad):
    assert orient.parse_decide_orient(bad) is None


def test_decide_orient_call_and_fallback():
    role, params, model = orient.orient_call("/a.jpg", "decide")
    assert (role, model) == ("decide", None)
    assert params["state"][0]["path"] == "/a.jpg"
    assert orient.orient_call("/a.jpg", "small")[0] == "vision-language"

    seen = []

    def run(role, params, model):
        seen.append((role, model))
        return {"results": {"top": {"status": "ok", "answer": {"option": "bottom"}}}}

    assert orient.vlm_orient("/a.jpg", run, "decide") == 180
    assert seen == [("decide", None)]

    seen.clear()

    def down_then_vlm(role, params, model):
        seen.append((role, model))
        if role == "decide":
            raise layout.CallError("down")
        return {"text": "90"}

    assert orient.vlm_orient("/a.jpg", down_then_vlm, "decide") == -90
    assert seen == [("decide", None), ("vision-language", "small")]


def test_decide_unanswered_falls_back_to_vision_language():
    seen = []

    def run(role, params, model):
        seen.append((role, model))
        if role == "decide":
            return {"results": {"top": {"status": "failed", "answer": None}}}
        return {"text": "180"}

    assert orient.vlm_orient("/a.jpg", run, "decide") == 180
    assert seen == [("decide", None), ("vision-language", "small")]


def test_reader_model_is_never_the_decide_role(monkeypatch):
    from stratascan import settings

    for v, want in (("decide", "small"), ("off", "small"), ("medium", "medium")):
        monkeypatch.setattr(settings, "orient_model", lambda v=v: None if v == "off" else v)
        assert settings.reader_model() == want
