"""Right-angle orientation detection (0°, 90°, 180°, 270°) for scanned pages and documents.

`geometry.py` levels a page within ±45° (paper outline + text skew), which cannot tell an upside-down or sideways scan from an upright
one (for example, a duplex document feeder scanning sheets upside down). This module finds the right-angle turn needed to make a scan
upright:

1. **Tesseract OSD** (`tesseract --psm 0`): fast (~0.5 s/page across workers) and free on printed pages and printed forms with
   handwriting (36/36 upside-down forms detected at confidence ≥ 9.4).
2. **Vision-language fallback** (`vlm_orient`): when Tesseract OSD is unavailable, fails (too few printed characters on a purely
   handwritten page) or has low confidence (< `OSD_MIN_CONF`), a downscaled preview is sent to strata-models' `vision-language` role.

All turns returned by this module are counter-clockwise degrees in {0, 90, 180, -90}, matching `geometry.rotate` and `Page.angle`."""

import logging
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from typing import Any

from stratascan import layout

log = logging.getLogger("stratascan")

WINDOWS_TESSERACT = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
# Tesseract OSD confidence below this is treated as unsure and handed to the VLM fallback. Measured on 36 upside-down forms at 300 dpi:
# minimum was 9.44; blank pages and unreadable crops fail or score under 2.
OSD_MIN_CONF = 2.0
VLM_PROMPT = (
    "Look at this scanned document page. Which clockwise rotation (0, 90, 180, or 270 degrees) makes the text "
    "right-side up and readable? Answer with ONLY a single number: 0, 90, 180, or 270."
)
PHOTO_VLM_PROMPT = (
    "Look at this scanned photograph or handwritten photograph back. Which clockwise rotation (0, 90, 180, or 270 degrees) "
    "makes the photograph or handwriting right-side up? Answer with ONLY a single number: 0, 90, 180, or 270."
)
# The `decide` role is asked where the top of the scene now is, not which turn fixes it: the eval (strata-models docs
# `evals/2026-12-12-decide-orient-top.md`, 504 turned scans) found every model confuses the two quarter turns when asked for the turn.
DECIDE_MODEL = "decide"
DECIDE_QUESTION = (
    "Look at where the top of the scene is now: where is the sky, the top of the page or the top of the head? Is the picture "
    "the right way up, or is it turned so that the top of the scene is at another edge?"
)
DECIDE_OPTIONS = [
    {"id": "top", "label": "the top of the scene is at the top edge: the picture is the right way up"},
    {
        "id": "right",
        "label": "the top of the scene is at the right edge: the picture is turned a quarter turn clockwise",
    },
    {"id": "bottom", "label": "the top of the scene is at the bottom edge: the picture is upside down"},
    {
        "id": "left",
        "label": "the top of the scene is at the left edge: the picture is turned a quarter turn anticlockwise",
    },
]
# the clockwise turn that puts the top of the scene back at the top, by the edge it is at now
TOP_TO_CW = {"top": 0, "right": 270, "bottom": 180, "left": 90}
FALLBACK_MODEL = "small"  # the vision-language group asked when `decide` is unavailable
_ANGLE_RE = re.compile(r"\b(0|90|180|270)\b")

# (image path, dpi) -> (ccw turn in {0, 90, 180, -90}, confidence) or None when OSD could not tell
OsdFn = Callable[[str, int | None], tuple[int, float] | None]


def osd_to_ccw(rotate_cw: int) -> int:
    """Convert a clockwise rotation needed to upright an image (0, 90, 180, 270) to counter-clockwise degrees in {0, 90, 180, -90}."""
    r = rotate_cw % 360
    if r == 0:
        return 0
    if r == 90:
        return -90
    if r == 180:
        return 180
    if r == 270:
        return 90
    raise ValueError(f"rotation must be a multiple of 90, not {rotate_cw}")


def parse_osd(stdout: str) -> tuple[int, float] | None:
    """Parse `tesseract --psm 0` output into (ccw_turn, confidence), or None if either field is missing."""
    rot: int | None = None
    conf: float | None = None
    for line in stdout.splitlines():
        if ":" not in line:
            continue
        key, val = (part.strip() for part in line.split(":", 1))
        if key == "Rotate":
            try:
                rot = int(val)
            except ValueError:
                return None
        elif key == "Orientation confidence":
            try:
                conf = float(val)
            except ValueError:
                return None
    if rot is None or conf is None or rot % 90 != 0:
        return None
    return osd_to_ccw(rot), conf


def tesseract_binary() -> str | None:
    """The local `tesseract` executable, or None if not installed."""
    found = shutil.which("tesseract")
    if found:
        return found
    return WINDOWS_TESSERACT if os.name == "nt" and os.path.isfile(WINDOWS_TESSERACT) else None


def tesseract_osd(path: str, dpi: int | None = None) -> tuple[int, float] | None:
    """Run Tesseract OSD (`--psm 0`) on `path`. Returns `(ccw_turn, confidence)` or None when Tesseract is unavailable or cannot tell."""
    exe = tesseract_binary()
    if not exe or not os.path.isfile(path):
        return None
    cmd = [exe, path, "stdout", "--psm", "0"]
    if dpi and dpi > 0:
        cmd += ["--dpi", str(int(dpi))]
    env = dict(os.environ, OMP_THREAD_LIMIT="1")  # avoid OpenMP oversubscription across pipeline workers
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False, env=env)  # noqa: S603
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("tesseract OSD failed on %s: %s", path, e)
        return None
    if out.returncode != 0:
        return None
    return parse_osd(out.stdout)


def vlm_orient_params(path: str, model: str | None = None, *, prompt: str = VLM_PROMPT) -> dict[str, Any]:
    """Parameters for strata-models' `vision-language` role to detect right-angle orientation."""
    # Reasoning/thinking models in the `small` group can spend 1000+ thinking tokens before emitting the answer.
    params: dict[str, Any] = {"image": path, "prompt": prompt, "max_tokens": 4096}
    if model and model not in ("small", "medium", "large") and not model.endswith("-api"):
        params["temperature"] = 0.0
    return params


def parse_vlm_orient(text: str) -> int | None:
    """Extract clockwise rotation (0, 90, 180, 270) from a VLM reply and return counter-clockwise degrees, or None."""
    m = _ANGLE_RE.search(text.strip())
    return osd_to_ccw(int(m.group(1))) if m else None


def decide_orient_params(path: str) -> dict[str, Any]:
    """Parameters for strata-models' `decide` role: where the top of the scene is now (answered as an option id)."""
    return {
        "state": [{"id": "pic", "type": "image", "path": path}],
        "questions": {"top": {"type": "choice", "instructions": DECIDE_QUESTION, "options": DECIDE_OPTIONS}},
    }


def parse_decide_orient(result: Any) -> int | None:
    """The counter-clockwise turn from a `decide` answer to `decide_orient_params`, or None when it did not answer."""
    try:
        got = result["results"]["top"]
        if got.get("status") != "ok":
            return None
        option = got["answer"]["option"]
    except (KeyError, TypeError, AttributeError):
        return None
    cw = TOP_TO_CW.get(str(option))
    return None if cw is None else osd_to_ccw(cw)


def orient_call(path: str, model: str, *, prompt: str = VLM_PROMPT) -> tuple[str, dict[str, Any], str]:
    """The `(role, params, model)` that asks for `path`'s orientation: `decide` for the model `decide`, else `vision-language`."""
    if model == DECIDE_MODEL:
        return "decide", decide_orient_params(path), DECIDE_MODEL
    return "vision-language", vlm_orient_params(path, model, prompt=prompt), model


def vlm_orient(path: str, run_model: layout.RunFn, model: str, *, prompt: str = VLM_PROMPT) -> int | None:
    """Ask strata-models which right-angle turn makes `path` upright. Returns CCW turn or None on failure.

    The model `decide` asks the `decide` role where the top of the scene is, and falls back to the `vision-language` group
    (the app owns the fallback) when that role is unavailable or does not answer."""
    if model == DECIDE_MODEL:
        try:
            turn = parse_decide_orient(run_model("decide", decide_orient_params(path), DECIDE_MODEL))
        except layout.CallError as e:
            log.warning("orientation decide call failed on %s: %s", path, e)
            turn = None
        if turn is not None:
            return turn
        return vlm_orient(path, run_model, FALLBACK_MODEL, prompt=prompt)
    try:
        ans = run_model("vision-language", vlm_orient_params(path, model, prompt=prompt), model)
    except layout.CallError as e:
        log.warning("orientation VLM fallback failed on %s: %s", path, e)
        return None
    return parse_vlm_orient(str(ans.get("text") or ""))
