"""Vision-language transcription for handwritten and mixed (printed + handwritten / filled form) documents.

Printed books go through Tesseract (`ocr` role) plus correction and layout analysis because they need per-word bounding boxes for
typesetting and figure cutouts. Handwritten pages and filled-in forms (ticked checkboxes, cursive comments, marginalia) cannot be read by
Tesseract, so books with `mode="handwritten"` send each upright, cropped page image directly to strata-models' `vision-language` role and
store the Markdown transcription as the page's text."""

import re
from typing import Any

import cv2
import numpy as np
from numpy.typing import NDArray
from PIL import Image as PILImage

from stratascan import geometry, layout

PROMPT = (
    "Transcribe this scanned document page into clean Markdown in reading order.\n"
    "- Include all printed text (headings, labels, questions, form numbers) and all handwritten text, notes, and marginalia.\n"
    "- For checkboxes or multiple-choice options, mark checked/ticked boxes as [x] and unchecked boxes as [ ].\n"
    "- Preserve paragraph breaks, numbered items, and tables cleanly.\n"
    "- If a handwritten word cannot be read, write [illegible].\n"
    "- If the page is blank, return an empty response.\n"
    "- Output ONLY the transcription, with no commentary or surrounding code fences."
)
_FENCE_RE = re.compile(r"^\s*```(?:markdown|md)?\s*\n(.*?)```\s*$", re.DOTALL | re.IGNORECASE)


def transcribe_params(path: str, model: str | None = None) -> dict[str, Any]:
    """Parameters for strata-models' `vision-language` role to transcribe a handwritten or mixed document page."""
    params: dict[str, Any] = {"image": path, "prompt": PROMPT, "max_tokens": 4096}
    if model and not model.endswith("-api"):
        params["temperature"] = 0.0
    return params


def clean_reply(text: str) -> str:
    """Strip any stray outer Markdown code fence a model wrapped its transcription in."""
    s = text.strip()
    m = _FENCE_RE.match(s)
    return m.group(1).strip() if m else s


def transcribe(path: str, run_model: layout.RunFn, model: str) -> str:
    """Transcribe one page image via strata-models' `vision-language` role."""
    ans = run_model("vision-language", transcribe_params(path, model), model)
    return clean_reply(str(ans.get("text") or ""))


def ocr_record(text: str, model: str, width: int, height: int) -> dict[str, Any]:
    """The `Page.ocr` payload for a handwritten page: keeps the same top-level shape expected by the rest of the app, tagged with
    `mode="handwritten"` so export preserves its Markdown verbatim instead of rejoining lines or stripping running heads."""
    return {
        "mode": "handwritten",
        "model": model,
        "width": width,
        "height": height,
        "text": text,
        "lines": [],
        "blocks": [],
        "unread": [],
    }


def to_mono1(img: geometry.Image) -> geometry.Image:
    """Convert a scanned handwritten or form page to crisp 1-bit monochrome (`0` = black ink, `255` = pure white paper).

    Removes paper grain, creases and shaded gray boxes via local morphological background subtraction, reinforces faint or broken
    horizontal/vertical form divider lines with a 1D perpendicular contrast filter, erases solid black folded page corners touching the
    border (without touching thin margin handwriting), and drops isolated dust specks (< 4 px)."""
    g = geometry.gray(img)
    h, w = g.shape
    if h < 16 or w < 16:
        small_out = np.full((h, w), 255, dtype=np.uint8)
        small_out[g < 128] = 0
        return small_out

    denoised: NDArray[np.uint8] = np.asarray(cv2.bilateralFilter(g, 5, 20, 20), dtype=np.uint8)
    k_ink = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (21, 21))
    closed = np.asarray(cv2.morphologyEx(denoised, cv2.MORPH_CLOSE, k_ink), dtype=np.uint8)
    local_bg: NDArray[np.float32] = np.asarray(cv2.GaussianBlur(closed, (15, 15), 0), dtype=np.float32)
    df: NDArray[np.float32] = denoised.astype(np.float32)
    ink_diff = local_bg - df

    # 1. Core text, checkboxes and handwriting
    is_ink = (ink_diff >= 34.0) | (denoised < 95)

    # 2. Solid horizontal & vertical divider lines via 1D perpendicular contrast (±5 px)
    d = 5
    h_resp = np.zeros((h, w), dtype=np.float32)
    h_resp[d : h - d, :] = 0.5 * (df[: h - 2 * d, :] + df[2 * d :, :]) - df[d : h - d, :]
    h_weak = (h_resp >= 19.0).astype(np.uint8)
    h_lines = np.asarray(cv2.morphologyEx(h_weak, cv2.MORPH_CLOSE, np.ones((1, 3), np.uint8)), dtype=np.uint8)
    h_lines = np.asarray(cv2.morphologyEx(h_lines, cv2.MORPH_OPEN, np.ones((1, 100), np.uint8)), dtype=np.uint8)
    h_lines = np.asarray(cv2.morphologyEx(h_lines, cv2.MORPH_CLOSE, np.ones((1, 19), np.uint8)), dtype=np.uint8)

    v_resp = np.zeros((h, w), dtype=np.float32)
    v_resp[:, d : w - d] = 0.5 * (df[:, : w - 2 * d] + df[:, 2 * d :]) - df[:, d : w - d]
    v_weak = (v_resp >= 19.0).astype(np.uint8)
    v_lines = np.asarray(cv2.morphologyEx(v_weak, cv2.MORPH_CLOSE, np.ones((3, 1), np.uint8)), dtype=np.uint8)
    v_lines = np.asarray(cv2.morphologyEx(v_lines, cv2.MORPH_OPEN, np.ones((100, 1), np.uint8)), dtype=np.uint8)
    v_lines = np.asarray(cv2.morphologyEx(v_lines, cv2.MORPH_CLOSE, np.ones((19, 1), np.uint8)), dtype=np.uint8)

    ink_u8 = (is_ink | (h_lines > 0) | (v_lines > 0)).astype(np.uint8)

    # 3. Erase solid black folded corners / scanner-bed wedges touching the outer border (never thin margin handwriting)
    thick = np.asarray(
        cv2.morphologyEx(ink_u8, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13))),
        dtype=np.uint8,
    )
    _, raw_t_lab, _, _ = cv2.connectedComponentsWithStats(thick, connectivity=8)
    t_lab = np.asarray(raw_t_lab, dtype=np.int32)
    b = min(12, h // 2, w // 2)
    border_t = (
        set(t_lab[:b, :].ravel().tolist())
        | set(t_lab[-b:, :].ravel().tolist())
        | set(t_lab[:, :b].ravel().tolist())
        | set(t_lab[:, -b:].ravel().tolist())
    ) - {0}
    if border_t:
        corner_core = np.zeros((h, w), dtype=np.uint8)
        for lbl in border_t:
            corner_core[t_lab == lbl] = 1
        corner_mask = np.asarray(
            cv2.dilate(corner_core, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (19, 19))),
            dtype=np.uint8,
        )
        ink_u8[corner_mask > 0] = 0

    # 4. Drop tiny isolated dust specks (< 4 px)
    n_cc, raw_labels, raw_stats, _ = cv2.connectedComponentsWithStats(ink_u8, connectivity=8)
    labels = np.asarray(raw_labels, dtype=np.int32)
    areas = np.asarray(raw_stats, dtype=np.int64)[:, cv2.CC_STAT_AREA]
    keep = np.zeros(n_cc, dtype=np.bool_)
    keep[1:] = areas[1:] >= 4
    out = np.full((h, w), 255, dtype=np.uint8)
    out[keep[labels]] = 0
    return out


def save_mono1_png(path: str, mono: geometry.Image) -> None:
    """Write a 1-bit monochrome image (`0` = black, `255` = white) as a compact 1-bit PNG."""
    im = PILImage.fromarray(mono, mode="L").convert("1", dither=PILImage.Dither.NONE)
    im.save(path, "PNG", optimize=True)
