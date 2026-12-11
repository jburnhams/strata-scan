"""Handwritten and mixed document transcription and 1-bit monochrome output (handwriting.py)."""

import numpy as np
from PIL import Image

from stratascan import handwriting


def test_transcribe_params_temperature_only_for_local():
    api_p = handwriting.transcribe_params("/p.png", "claude-sonnet-5-5-api")
    assert api_p["image"] == "/p.png"
    assert "temperature" not in api_p
    local_p = handwriting.transcribe_params("/p.png", "qwen3.5-9b-vl")
    assert local_p["temperature"] == 0.0


def test_clean_reply_strips_markdown_fence():
    assert handwriting.clean_reply("```markdown\n# Note\n\n- [x] Yes\n```") == "# Note\n\n- [x] Yes"
    assert handwriting.clean_reply("```\nPlain\n```") == "Plain"
    assert handwriting.clean_reply("```\n```") == ""
    assert handwriting.clean_reply("  Just text  \n") == "Just text"


def test_transcribe_and_ocr_record():
    seen = []

    def fake_run(role, params, model):
        seen.append((role, params, model))
        return {"text": "```md\n## Form\n\n- [x] Female\n```"}

    text = handwriting.transcribe("/page.png", fake_run, "claude-sonnet-5-5-api")
    assert text == "## Form\n\n- [x] Female"
    assert seen[0][0] == "vision-language"
    assert seen[0][2] == "claude-sonnet-5-5-api"

    rec = handwriting.ocr_record(text, "claude-sonnet-5-5-api", 2480, 3507)
    assert rec == {
        "mode": "handwritten",
        "model": "claude-sonnet-5-5-api",
        "width": 2480,
        "height": 3507,
        "text": text,
        "lines": [],
        "blocks": [],
        "unread": [],
    }


def test_to_mono1_and_save_mono1_png(tmp_path):
    """to_mono1 removes shaded gray boxes, folded black corners and tiny dust specks while keeping ink and solid divider lines."""
    img = np.full((300, 300, 3), 205, dtype=np.uint8)
    # Shaded gray box (should vanish to white)
    img[60:140, 40:260] = 175
    # Dark text stroke inside the shaded box (should stay pure black)
    img[95:105, 80:220] = 35
    # Faint horizontal divider line (should become solid black via 1D perpendicular contrast)
    img[180:182, 40:260] = 155
    # Solid black folded corner touching top-right border (should be erased to white)
    img[0:30, 270:300] = 10
    # 1x1 dust speck (should be dropped)
    img[250, 150] = 20

    mono = handwriting.to_mono1(img)
    assert set(np.unique(mono).tolist()) <= {0, 255}
    # Paper and shaded box interior -> pure white
    assert int(np.median(mono[65:85, 60:240])) == 255
    # Text stroke -> pure black
    assert int(np.median(mono[97:103, 90:210])) == 0
    # Faint divider line -> solid black
    assert (mono[180:182, 60:240] == 0).mean() > 0.9
    # Folded black corner -> erased to white
    assert (mono[0:25, 275:300] == 255).all()
    # Dust speck -> removed
    assert int(mono[250, 150]) == 255

    out = str(tmp_path / "mono.png")
    handwriting.save_mono1_png(out, mono)
    with Image.open(out) as saved:
        assert saved.mode == "1"
        assert saved.size == (300, 300)
        restored = np.asarray(saved.convert("L"), dtype=np.uint8)
    assert np.array_equal(restored, mono)

    # Tiny image fast-path
    tiny = np.full((8, 8, 3), 50, dtype=np.uint8)
    assert (handwriting.to_mono1(tiny) == 0).all()
