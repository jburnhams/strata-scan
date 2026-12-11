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

# Normalization stretch for 4-bit grayscale handwritten/form scans: paper background (≥ WHITE of local illumination) snaps to pure white
# (255), text and ballpoint/pencil strokes (≤ BLACK) snap to pure black (0), and shaded form boxes land cleanly in mid/light gray.
GRAY4_BLACK = 0.55
GRAY4_WHITE = 0.90
_GRAY4_PALETTE = [v for i in range(16) for v in (i * 17, i * 17, i * 17)]

PROMPT = (
    "Transcribe this scanned document page into clean Markdown in reading order.\n"
    "- Include all printed text (headings, labels, questions, form numbers) and all handwritten text, notes, and marginalia.\n"
    "- For checkboxes or multiple-choice options, mark checked/ticked boxes as [x] and unchecked boxes as [ ].\n"
    "- Preserve paragraph breaks, numbered items, and tables cleanly.\n"
    "- If a handwritten word cannot be read, write [illegible].\n"
    "- If the page is blank, return an empty response.\n"
    "- Output ONLY the transcription, with no commentary or surrounding code fences."
)
_FENCE_RE = re.compile(r"^\s*```(?:markdown|md)?\s*\n(.*?)\n\s*```\s*$", re.DOTALL | re.IGNORECASE)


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


def to_gray4(img: geometry.Image, *, black: float = GRAY4_BLACK, white: float = GRAY4_WHITE) -> geometry.Image:
    """Convert a scanned document page to clean 4-bit grayscale (16 levels: 0, 17, 34, ..., 255).

    Separates crisp ink (printed text, table rules, checkboxes, handwriting) from the underlying surface (paper + shaded boxes):
    1. A coarse-grid 88th-percentile illumination field flattens uneven paper lighting without erasing shaded form boxes.
    2. Dark ink pixels are masked out and the ink-free surface is box-averaged to 1/4 scale (averaging halftone dots into flat gray),
       inpainted across ink strokes, and smoothed with an edge-preserving bilateral filter.
    3. Paper snaps to pure white (255), small stray margin smudges are dropped, and shaded regions snap to solid flat gray tiers
       (light/mid/dark gray) with interior holes closed.
    4. Crisp ink is composited back on top down to pure black (0) with 4-bit anti-aliased edges."""
    g = geometry.gray(img)
    h, w = g.shape
    if h < 16 or w < 16:
        levels = np.rint((g.astype(np.float32) / 255.0) * 15.0).astype(np.uint8)
        return np.asarray(levels * 17, dtype=np.uint8)

    # 1. Smooth paper illumination field (coarse grid, 88th percentile -> cubic)
    gh, gw = max(4, min(10, h // 200)), max(4, min(8, w // 200))
    grid = np.empty((gh, gw), dtype=np.float32)
    ys = [round(i * h / gh) for i in range(gh + 1)]
    xs = [round(i * w / gw) for i in range(gw + 1)]
    for r in range(gh):
        for c in range(gw):
            tile = g[ys[r] : ys[r + 1], xs[c] : xs[c + 1]]
            if tile.size:
                vals = tile.ravel().copy()
                vals.sort()
                grid[r, c] = float(vals[int(0.88 * (vals.size - 1))])
            else:
                grid[r, c] = 255.0
    bg = np.asarray(cv2.resize(grid, (w, h), interpolation=cv2.INTER_CUBIC), dtype=np.float32)
    bg = np.maximum(bg, 1.0)
    norm = np.minimum(np.maximum(g.astype(np.float32) / bg, 0.0), 1.0)
    norm_u8 = np.rint(norm * 255.0).astype(np.uint8)

    # 2. Identify dark ink pixels so they do not darken the surface tone estimate
    blur_local = np.asarray(cv2.GaussianBlur(norm_u8, (31, 31), 0), dtype=np.int16)
    ink_mask = ((blur_local - norm_u8.astype(np.int16)) > 24) | (norm_u8 < int(black * 255))
    ink_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    ink_mask_u8 = np.asarray(cv2.dilate(ink_mask.astype(np.uint8) * 255, ink_k), dtype=np.uint8)

    # 3. Build ink-free surface at 1/4 scale by averaging only non-ink pixels (averaging halftone dots into smooth gray)
    sw, sh = max(4, w // 4), max(4, h // 4)
    non_ink: NDArray[np.float32] = (ink_mask_u8 == 0).astype(np.float32)
    weighted: NDArray[np.float32] = norm_u8.astype(np.float32) * non_ink
    num: NDArray[np.float32] = np.asarray(
        cv2.resize(weighted, (sw, sh), interpolation=cv2.INTER_AREA), dtype=np.float32
    )
    den: NDArray[np.float32] = np.asarray(cv2.resize(non_ink, (sw, sh), interpolation=cv2.INTER_AREA), dtype=np.float32)
    valid = den >= 0.15
    hole = (~valid).astype(np.uint8) * 255
    surf_s = np.full((sh, sw), 255, dtype=np.uint8)
    surf_s[valid] = np.rint(np.minimum(np.maximum(num[valid] / den[valid], 0.0), 255.0)).astype(np.uint8)
    if bool(hole.any()):
        surf_s = np.asarray(cv2.inpaint(surf_s, hole, 5, cv2.INPAINT_TELEA), dtype=np.uint8)
    for _ in range(3):
        surf_s = np.asarray(cv2.bilateralFilter(surf_s, 7, 12, 10), dtype=np.uint8)

    # Classify shaded regions at 1/4 scale: close small interior holes, drop small stray margin smudges
    shaded_s = (surf_s < int(white * 255)).astype(np.uint8)
    k_close = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
    shaded_s = np.asarray(cv2.morphologyEx(shaded_s, cv2.MORPH_CLOSE, k_close), dtype=np.uint8)
    n_cc, labels, stats, _ = cv2.connectedComponentsWithStats(shaded_s, connectivity=8)
    lab = np.asarray(labels, dtype=np.int32)
    areas = np.asarray(stats, dtype=np.int64)[:, cv2.CC_STAT_AREA]
    min_blob = max(40, int(0.0015 * sw * sh))
    keep_shaded = np.zeros((sh, sw), dtype=np.bool_)
    for idx in range(1, n_cc):
        if int(areas[idx]) >= min_blob:
            keep_shaded[lab == idx] = True

    # Snap surface to pure white (15) or solid gray tiers (light=13, mid=11, darker=9)
    surf_lv_s = np.full((sh, sw), 15, dtype=np.uint8)
    surf_lv_s[keep_shaded] = 13
    surf_lv_s[keep_shaded & (surf_s < int(0.80 * 255))] = 11
    surf_lv_s[keep_shaded & (surf_s < int(0.68 * 255))] = 9

    surf_f = np.asarray(cv2.resize(surf_lv_s, (w, h), interpolation=cv2.INTER_NEAREST), dtype=np.float32) / 15.0
    ref_u8 = np.asarray(cv2.resize(surf_s, (w, h), interpolation=cv2.INTER_LINEAR), dtype=np.float32)

    # 4. Composite crisp black ink back on top (suppressing halftone dots while keeping thin text and pen strokes sharp)
    ink_src = np.asarray(cv2.bilateralFilter(norm_u8, 3, 25, 25), dtype=np.float32)
    ink_diff = ref_u8 - ink_src
    ink_alpha = np.minimum(np.maximum((ink_diff - 30.0) / (95.0 - 30.0), 0.0), 1.0)
    dark_alpha = np.minimum(np.maximum((black - norm) / max(1e-6, black - 0.32), 0.0), 1.0)
    alpha = np.maximum(ink_alpha, dark_alpha)

    out_f = surf_f * (1.0 - alpha)
    levels = np.rint(np.minimum(np.maximum(out_f, 0.0), 1.0) * 15.0).astype(np.uint8)
    return np.asarray(levels * 17, dtype=np.uint8)


def save_gray4_png(path: str, gray4: geometry.Image) -> None:
    """Write a 4-bit grayscale image (values in {0, 17, ..., 255}) as a compact 4-bit indexed grayscale PNG."""
    levels = np.asarray(gray4 // 17, dtype=np.uint8)
    im = PILImage.fromarray(levels, mode="P")
    im.putpalette(_GRAY4_PALETTE)
    im.save(path, "PNG", optimize=True)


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
