"""geometry.py on pictures made in the test: a page on a dark bed (straight and tilted), a page with no bed, a dark cover, a spread."""

import numpy as np
import pytest
from books import H, W, cover, on_bed, page
from PIL import Image

from stratascan import geometry as G


def bgr(im: Image.Image) -> np.ndarray:
    return np.asarray(im.convert("RGB"))[:, :, ::-1].copy()


def test_rotate_size_apply_and_clamp():
    img = np.zeros((100, 200, 3), np.uint8)
    assert G.rotate(img, 0) is img
    r = G.rotate(img, 90)
    assert r.shape[:2] == (200, 100)
    assert G.rotated_size(200, 100, 90) == (100, 200)
    assert G.rotated_size(200, 100, 0) == (200, 100)
    assert G.rotate(img, 30).shape[:2][::-1] == G.rotated_size(200, 100, 30)
    assert int(G.rotate(img, 30)[0, 0, 0]) == 255  # new corners are paper, not black
    assert G.clamp((-5, 90, 500, 50), 200, 100) == (0, 90, 200, 10)
    assert G.apply(img, 0, (10, 20, 30, 40)).shape == (40, 30, 3)
    assert G.gray(G.gray(img)).ndim == 2


@pytest.mark.parametrize("angle", [0.0, 1.5, -2.0])
def test_a_page_on_a_bed_is_found_and_levelled(angle):
    g = G.find_page(bgr(on_bed(page(), angle=angle)))
    assert g.side == "single"
    assert g.confidence > 0.9
    assert g.angle == pytest.approx(
        -angle, abs=0.35
    )  # PIL turns counter-clockwise for a positive angle: the page is undone by -angle
    _x, _y, w, h = g.crop
    assert abs(w - W) < 0.04 * W
    assert abs(h - H) < 0.04 * H


def test_a_page_with_no_bed_is_the_whole_scan():
    g = G.find_page(bgr(page(border=True)))
    assert g.crop == (0, 0, W, H)
    assert g.angle == 0.0
    assert g.confidence == 0.9


def test_a_dark_cover_is_kept_whole_with_low_confidence():
    img = bgr(cover())
    assert G.find_page(img) == G.PageGuess(0.0, (0, 0, img.shape[1], img.shape[0]), 0.2)
    assert G.find_pages(img)[0].side == "single"


def test_a_spread_is_split_at_its_gutter():
    left, right = page(), page()
    spread = Image.new("RGB", (2 * W, H))
    spread.paste(left, (0, 0))
    spread.paste(right, (W, 0))
    arr = np.asarray(spread).copy()
    arr[:, W - 40 : W + 40] = (arr[:, W - 40 : W + 40] * 0.5).astype(np.uint8)  # the fold's shadow
    pages = G.find_pages(bgr(on_bed(Image.fromarray(arr), angle=1.0)))
    assert [p.side for p in pages] == ["left", "right"]
    assert abs(pages[0].crop[2] - W) < 0.06 * W
    assert pages[1].crop[0] == pages[0].crop[0] + pages[0].crop[2]


def test_a_wide_page_with_no_gutter_stays_one_and_text_skew_needs_text():
    wide = Image.new("RGB", (2 * W, H), (236, 228, 212))
    assert len(G.find_pages(bgr(on_bed(wide)))) == 1
    blank = np.full((400, 300, 3), 230, np.uint8)
    assert G.text_skew(blank) is None
    assert G.gutter(blank) is None
    assert G.argbest([1.0, 3.0, 2.0]) == 1
    assert G.argbest([1.0, 3.0, 0.5], lowest=True) == 2


def test_an_empty_scan_is_kept_whole():
    black = np.zeros((300, 200, 3), np.uint8)
    g = G.find_page(black)
    assert g.crop == (0, 0, 200, 300)
    assert g.confidence == 0.5


def test_type_printed_askew_on_a_level_page_is_levelled_by_its_lines():
    # the paper's edges are square but the type is not (a page bound in crooked): the text lines decide the last fraction of a degree
    text = page().rotate(1.2, resample=Image.Resampling.BICUBIC, fillcolor=(236, 228, 212))
    g = G.find_page(bgr(on_bed(text, angle=0)))
    assert g.angle == pytest.approx(-1.2, abs=0.25)
    _x, _y, w, h = g.crop
    assert abs(w - W) < 0.04 * W
    assert abs(h - H) < 0.04 * H


def test_a_blank_page_with_no_bed_is_the_whole_scan_not_a_patch_of_it():
    # foxing and bleed-through: a lighter and a darker shade of one paper, which Otsu splits as if one were a bed
    im = Image.new("RGB", (W, H), (226, 214, 190))
    im.paste((236, 226, 204), (300, 500, W - 200, H - 300))
    g = G.find_page(bgr(im))
    assert g.crop == (0, 0, W, H)
    assert g.confidence == 0.9


def test_in_a_book_with_no_bed_a_page_found_as_a_strip_is_the_whole_scan():
    """Ten scans that are the page already, one a full-page plate whose light patch was taken for the page: that one is the whole scan.
    A book on a bed (most pages well inside their scans) keeps what was found; a spread is never made whole."""
    size = (1000, 1400)
    full = [G.PageGuess(0.0, (0, 0, 990, 1390), 0.9)]
    strip = [G.PageGuess(0.0, (900, 0, 100, 1400), 0.9)]
    found = dict.fromkeys(range(9), (full, size)) | {9: (strip, size)}
    assert G.unbedded(found) == {9}
    spread = [G.PageGuess(0.0, (0, 0, 300, 1400), 0.9, "left"), G.PageGuess(0.0, (300, 0, 200, 1400), 0.9, "right")]
    assert G.unbedded(found | {10: (spread, size)}) == {9}
    bed = [G.PageGuess(0.0, (100, 100, 700, 1100), 0.9)]
    assert G.unbedded(dict.fromkeys(range(9), (bed, size)) | {9: (strip, size)}) == set()
    assert G.unbedded({}) == set()
    plate = np.full((700, 500, 3), 40, np.uint8)
    got = G.whole_page(plate)
    assert got.crop == (0, 0, 500, 700)
    assert got.angle == 0.0


@pytest.mark.parametrize(
    ("angle", "expected"),
    [(0.0, 0.0), (180.0, 180.0), (-180.0, 180.0), (181.5, -178.5), (-181.25, 178.75), (360.0, 0.0)],
)
def test_normalise_angle(angle, expected):
    assert G.normalise_angle(angle) == expected


@pytest.mark.parametrize("turn", [0, 90, 180, -90])
def test_rotate_guess_matches_direct_rotation(turn):
    """Turning a PageGuess by a right angle and applying it to the scan gives the same pixels as turning the cropped page."""
    img = np.full((300, 220, 3), 240, np.uint8)
    # Asymmetric markers in three corners so any wrong sign or crop offset fails immediately.
    img[50:90, 40:100] = (10, 20, 200)
    img[200:240, 130:180] = (20, 180, 30)
    img[60:110, 150:180] = (200, 30, 20)
    guess = G.PageGuess(1.5, (25, 35, 160, 220), 0.92, "single")
    turned = G.rotate_guess(guess, (img.shape[1], img.shape[0]), turn)
    got = G.apply(img, turned.angle, turned.crop)
    want = G.rotate(G.apply(img, guess.angle, guess.crop), turn)
    assert abs(got.shape[0] - want.shape[0]) <= 1
    assert abs(got.shape[1] - want.shape[1]) <= 1
    h, w = min(got.shape[0], want.shape[0]), min(got.shape[1], want.shape[1])
    # Mean absolute pixel error is tiny (only interpolation rounding over 1.5° tilt).
    assert float(np.abs(got[:h, :w].astype(np.float32) - want[:h, :w].astype(np.float32)).mean()) < 5.0


def test_rotate_guess_rejects_non_right_angle():
    guess = G.PageGuess(0.0, (0, 0, 100, 100), 0.9)
    with pytest.raises(ValueError, match="right angle"):
        G.rotate_guess(guess, (100, 100), 45)


def test_remove_streaks_fixes_stuck_columns_and_ignores_clean_or_partial_lines():
    """Exact-vertical stuck-pixel streaks (including 1 px shoulders and single-channel cyan lines) are detected and interpolated away,
    while clean pages, wide light bands, partial vertical lines, dark-only images and tiny images are left untouched."""
    base = np.full((200, 160, 3), (175, 190, 192), np.uint8)
    # Add a horizontal gradient so linear interpolation is visibly tested.
    base[:, :, 0] = np.clip(150 + np.arange(160) // 4, 0, 255).astype(np.uint8)
    # Pure black band at the very top: stuck pixel only appears on non-black rows.
    base[:15, :] = 0
    assert G.find_streaks(base) == []
    assert G.remove_streaks(base) is base  # untouched reference when nothing to fix

    img = base.copy()
    # 1) 1 px bright white stuck column at x=40 (on non-black rows)
    img[15:, 40] = (255, 255, 255)
    # 2) 3 px cyan stuck column at x=90..92 with 1 px shoulder at x=93
    img[15:, 90:93] = (255, 252, 200)
    img[15:, 93] = (182, 196, 194)
    # 3) Partial vertical bright line (top half only) at x=120 -> must NOT be treated as a stuck sensor pixel
    img[15:90, 120] = (255, 255, 255)
    # 4) Wide bright band (12 px) at x=135..146 -> must NOT be treated as a stuck sensor pixel
    img[15:, 135:147] = (255, 255, 255)

    found = G.find_streaks(img)
    assert found == [(40, 40), (90, 93)]

    fixed = G.remove_streaks(img)
    # Repaired columns match the original gradient within 2 grey levels.
    assert np.abs(fixed[15:, 40].astype(np.int16) - base[15:, 40].astype(np.int16)).max() <= 2
    assert np.abs(fixed[15:, 90:94].astype(np.int16) - base[15:, 90:94].astype(np.int16)).max() <= 2
    # Partial line and wide band are preserved untouched.
    assert np.array_equal(fixed[:, 120], img[:, 120])
    assert np.array_equal(fixed[:, 135:147], img[:, 135:147])

    # Tiny images, all-black images and grayscale images are handled safely.
    assert G.find_streaks(np.full((10, 10, 3), 200, np.uint8)) == []
    black = np.zeros((100, 80, 3), np.uint8)
    black[:, 30] = 255
    assert G.find_streaks(black) == []
    gray_img = np.full((100, 80), 180, np.uint8)
    gray_img[:, 35] = 250
    assert G.find_streaks(gray_img) == [(35, 35)]
    assert int(G.remove_streaks(gray_img)[50, 35]) == 180
