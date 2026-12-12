"""Unit tests for period-faithful scanned photo enhancement (`stratascan.enhance`, `stage_enhance`, and export)."""

from __future__ import annotations

import os
import zipfile
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from PIL import Image
from strata_python import photo_meta

from stratascan import enhance, files, pipeline, settings, store
from stratascan.db.models import Book, Page, Scan


def _write_photo(path: Path, rgb: tuple[int, int, int] = (120, 100, 80)) -> None:
    rng = np.random.default_rng(42)
    img = np.full((96, 128, 3), rgb[::-1], dtype=np.uint8)
    # Add structure + grain so tone and frequency-blend paths exercise non-trivial gradients
    img[16:48, 24:64] = (20, 22, 25)
    img[48:80, 64:104] = (230, 225, 220)
    noise = rng.integers(-6, 7, size=img.shape, dtype=np.int16)
    img = np.clip(img.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    cv2.imwrite(str(path), img)


def test_parse_json_handles_fences_and_rejects_non_object() -> None:
    assert enhance._parse_json('{"side": "front"}') == {"side": "front"}
    assert enhance._parse_json('```json\n{"side": "front"}\n```') == {"side": "front"}
    with pytest.raises(ValueError, match="expected JSON object"):
        enhance._parse_json("[1, 2, 3]")


def test_models_wrappers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, Any], str | None]] = []
    gen_img = tmp_path / "gen.png"
    _write_photo(gen_img)

    def fake_run(role: str, params: dict[str, Any], *, model: str | None = None, app: str = "") -> dict[str, Any]:
        calls.append((role, params, model))
        if role == "decide":
            return {
                "answers": {
                    "side": {"choice": "front", "confidence": 0.99},
                    "medium": {"choice": "colour_print", "confidence": 0.97},
                    "lighting": {"choice": "daylight_sun", "confidence": 0.93},
                    "yellow_cast": {"noul": 0.72},
                    "magenta_cast": {"noul": 0.1},
                    "crushed_shadows": {"noul": 0.88},
                    "blown_highlights": {"noul": 0.2},
                }
            }
        if role == "vision-language":
            return {
                "text": '{"side": "front", "era": "1980s", "medium": "colour_print", "lighting": "daylight_sun", "setting": "outdoor", "issues": []}'
            }
        if role == "colour-estimate":
            return {"gains": [1.05, 1.0, 0.92]}
        if role == "image-generate":
            return {"path": str(gen_img)}
        raise AssertionError(role)

    monkeypatch.setattr(enhance.sm, "run", fake_run)
    assert enhance.models_classify(str(gen_img), "decide") == {
        "side": "front",
        "medium": "colour_print",
        "lighting": "daylight_sun",
        "issues": ["yellow_cast", "crushed_shadows"],
    }
    # Model group omits temperature; local model includes temperature=0.0
    ctx = enhance.models_classify(str(gen_img), "small")
    assert ctx["side"] == "front"
    assert "temperature" not in calls[-1][1]

    enhance.models_classify(str(gen_img), "qwen3.5-9b-vl")
    assert calls[-1][1]["temperature"] == 0.0

    assert enhance.models_colour(str(gen_img)) == (1.05, 1.0, 0.92)

    out_ai = tmp_path / "copied_ai.png"
    assert enhance.models_detail(str(gen_img), "flux3-klein", str(out_ai)) == str(out_ai)
    assert out_ai.is_file()
    # Same-path return skips copy
    assert enhance.models_detail(str(gen_img), "flux3-klein", str(gen_img)) == str(gen_img)

    # Corrupt generated file raises RuntimeError
    bad_img = tmp_path / "corrupt.png"
    bad_img.write_bytes(b"not-a-png")
    monkeypatch.setattr(enhance.sm, "run", lambda *a, **kw: {"path": str(bad_img)})
    with pytest.raises(RuntimeError, match="cannot read generated image"):
        enhance.models_detail(str(gen_img), "flux3-klein", str(out_ai))

    # Neutral/invalid colour-estimate returns None
    monkeypatch.setattr(enhance.sm, "run", lambda *a, **kw: {"gains": [0.0, 1.0, 1.0]})
    assert enhance.models_colour(str(gen_img)) is None
    monkeypatch.setattr(enhance.sm, "run", lambda *a, **kw: {})
    assert enhance.models_colour(str(gen_img)) is None

    # Missing file from image-generate raises RuntimeError
    monkeypatch.setattr(enhance.sm, "run", lambda *a, **kw: {"path": str(tmp_path / "missing.png")})
    with pytest.raises(RuntimeError, match="no file"):
        enhance.models_detail(str(gen_img), "flux3-klein", str(out_ai))


def test_enhance_photo_front_back_and_detail(tmp_path: Path) -> None:
    src = tmp_path / "front.png"
    out = tmp_path / "enhanced.png"
    _write_photo(src)

    # Back of photograph is skipped without writing output
    info_back = enhance.enhance_photo(
        str(src),
        str(out),
        context_model="small",
        classify=lambda p, m: {"side": "back", "medium": "handwritten_back"},
        colour=lambda p: None,
    )
    assert info_back["skipped"] is True
    assert not out.exists()

    # Front with classical tone + optional AI detail frequency-blend
    def fake_detail(in_path: str, model: str, out_path: str) -> str:
        img = cv2.imread(in_path, cv2.IMREAD_COLOR)
        assert img is not None
        cv2.imwrite(out_path, cv2.GaussianBlur(img, (3, 3), 0.8))
        return out_path

    info_front = enhance.enhance_photo(
        str(src),
        str(out),
        context_model="small",
        detail_model="flux3-klein",
        target_long_side=None,
        classify=lambda p, m: {
            "side": "front",
            "era": "1980s",
            "medium": "colour_print",
            "lighting": "daylight_sun",
            "issues": ["yellow_cast"],
        },
        colour=lambda p: (1.06, 1.0, 0.94),
        detail=fake_detail,
        upscale_detail=None,
    )
    assert info_front["skipped"] is False
    assert info_front["detail_model"] == "flux3-klein"
    assert info_front["wb_gains"] == [1.06, 1.0, 0.94]
    assert out.is_file()

    # Unreadable source raises
    with pytest.raises(RuntimeError, match="cannot read photo"):
        enhance.enhance_photo(str(tmp_path / "nope.png"), str(out), context_model=None, use_colour_estimate=False)


def test_stage_enhance_and_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.save({"data_dir": str(tmp_path / "data"), "enhance_context": "small", "enhance_detail": "off"})
    assert settings.enhance_context_model() == "small"
    assert settings.enhance_detail_model() is None

    with store.session() as s:
        book = Book(title="Photos", source=str(tmp_path), mode="photos")
        s.add(book)
        s.flush()
        scan = Scan(book_id=book.id, position=1, file="scans/0001.png", width=128, height=96, dpi=600)
        s.add(scan)
        s.flush()
        p_front = Page(
            book_id=book.id,
            scan_id=scan.id,
            position=1,
            side="single",
            kind="picture",
            crop_w=128,
            crop_h=96,
            rendered=True,
        )
        p_back = Page(
            book_id=book.id,
            scan_id=scan.id,
            position=2,
            side="single",
            kind="picture",
            crop_w=128,
            crop_h=96,
            rendered=True,
        )
        s.add_all([p_front, p_back])
        s.flush()
        book_id, front_id, back_id = book.id, p_front.id, p_back.id

    _write_photo(Path(files.page_png(book_id, front_id)))
    _write_photo(Path(files.page_png(book_id, back_id)), rgb=(235, 230, 220))

    def fake_enhance(src: str, out: str, **kw: Any) -> dict[str, Any]:
        is_back = src.endswith(f"{back_id}.png")
        return enhance.enhance_photo(
            src,
            out,
            context_model="small",
            use_colour_estimate=False,
            target_long_side=None,
            classify=lambda p, m: {
                "side": "back" if is_back else "front",
                "medium": "handwritten_back" if is_back else "colour_print",
            },
        )

    runner = pipeline.Runner(enhance_photo=fake_enhance)
    runner.run(pipeline.Task(book_id, ("enhance", "export")))

    assert os.path.isfile(files.enhanced_png(book_id, front_id))
    assert not os.path.isfile(files.enhanced_png(book_id, back_id))

    out_dir = os.path.dirname(files.export(book_id, "x"))
    assert os.path.isfile(os.path.join(out_dir, "photos", "001.png"))
    assert os.path.isfile(os.path.join(out_dir, "photos", "002.png"))
    # Enhanced export keeps front + untouched back adjacent
    assert os.path.isfile(os.path.join(out_dir, "enhanced", "001.png"))
    assert os.path.isfile(os.path.join(out_dir, "enhanced", "002.png"))
    with zipfile.ZipFile(files.export(book_id, "book.zip")) as z:
        names = set(z.namelist())
        assert {"photos/001.png", "photos/002.png", "enhanced/001.png", "enhanced/002.png"} <= names

    assert pipeline.resume_from("enhance") == ("enhance", "export")

    # Reject non-photo books
    with store.session() as s:
        printed = Book(title="Printed", source=str(tmp_path), mode="printed")
        s.add(printed)
        s.flush()
        printed_id = printed.id
    runner.run(pipeline.Task(printed_id, ("enhance",)))
    with store.session() as s:
        b = s.get(Book, printed_id)
        assert b is not None
        assert b.error is not None
        assert "mode='photos'" in b.error


def test_models_corners_and_camera_mode_detect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.save({"data_dir": str(tmp_path / "data"), "orient": "off"})
    scene = tmp_path / "cam.jpg"
    img = np.full((300, 400, 3), (45, 75, 115), dtype=np.uint8)
    quad = np.array([[40, 30], [360, 40], [380, 270], [20, 260]], dtype=np.int32)
    cv2.fillConvexPoly(img, quad, (220, 215, 210))
    cv2.imwrite(str(scene), img)

    monkeypatch.setattr(
        enhance.sm,
        "run",
        lambda *a, **kw: {"text": '{"tl": [100, 100], "tr": [900, 130], "br": [950, 900], "bl": [50, 870]}'},
    )
    parsed = enhance.models_corners(str(scene), "small")
    assert parsed["tl"] == [100.0, 100.0]

    monkeypatch.setattr(enhance.sm, "run", lambda *a, **kw: {"text": '{"tl": [100, 100]}'})
    with pytest.raises(ValueError, match="missing corner"):
        enhance.models_corners(str(scene), "qwen3.5-9b-vl")

    with store.session() as s:
        book = Book(title="Camera Photos", source=str(tmp_path), mode="camera")
        s.add(book)
        s.flush()
        sc = Scan(book_id=book.id, position=1, file="scans/0001.png", width=400, height=300, dpi=300)
        s.add(sc)
        s.flush()
        book_id = book.id
    cv2.imwrite(files.path(book_id, "scans", "0001.png"), img)

    runner = pipeline.Runner(
        run_model=None,
        corners=lambda path, model: {"tl": [100, 100], "tr": [900, 130], "br": [950, 900], "bl": [50, 870]},
    )
    runner.run(pipeline.Task(book_id, ("detect", "read", "export")))
    with store.session() as s:
        pages = list(s.query(Page).filter(Page.book_id == book_id).all())
        assert len(pages) == 1
        assert pages[0].ocr is not None
        assert pages[0].ocr["mode"] == "camera"
        pid = pages[0].id
    rect = cv2.imread(files.page_png(book_id, pid))
    assert rect is not None
    assert float(rect.mean()) > 200.0


def test_photo_back_metadata_pairing_filenames_and_png_embedding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.save({"data_dir": str(tmp_path / "data"), "enhance_context": "small", "enhance_detail": "off"})

    # Test models_read_back wrapper (group vs local model)
    seen_params: list[dict[str, Any]] = []

    def fake_run(role: str, params: dict[str, Any], *, model: str | None = None, app: str = "") -> dict[str, Any]:
        seen_params.append(dict(params))
        return {
            "text": (
                '{"transcription": "Alice\\nAugust 1989\\nMeadow Park", '
                '"date": {"year": 1989, "quarter": null, "season": null, "month": 8, "day": null, "raw": "August 1989"}, '
                '"location": "Meadow Park", "people": ["Alice"], "notes": null}'
            )
        }

    monkeypatch.setattr(enhance.sm, "run", fake_run)
    sample = tmp_path / "back_sample.png"
    _write_photo(sample, rgb=(235, 230, 220))
    got_back = enhance.models_read_back(str(sample), "small")
    assert got_back["date"]["quarter"] == 3
    assert got_back["date"]["season"] == "summer"
    assert got_back["date"]["day"] is None
    assert "temperature" not in seen_params[-1]
    enhance.models_read_back(str(sample), "qwen3.5-9b-vl")
    assert seen_params[-1]["temperature"] == 0.0

    # End-to-end stage_enhance + stage_export pairing
    with store.session() as s:
        book = Book(title="Family Album", source=str(tmp_path), mode="photos")
        s.add(book)
        s.flush()
        scan = Scan(book_id=book.id, position=1, file="scans/0001.png", width=128, height=96, dpi=600)
        s.add(scan)
        s.flush()
        p_front = Page(
            book_id=book.id,
            scan_id=scan.id,
            position=1,
            side="single",
            kind="picture",
            crop_w=128,
            crop_h=96,
            rendered=True,
        )
        p_back = Page(
            book_id=book.id,
            scan_id=scan.id,
            position=2,
            side="single",
            kind="picture",
            crop_w=128,
            crop_h=96,
            rendered=True,
        )
        s.add_all([p_front, p_back])
        s.flush()
        book_id, front_id, back_id = book.id, p_front.id, p_back.id

    _write_photo(Path(files.page_png(book_id, front_id)))
    _write_photo(Path(files.page_png(book_id, back_id)), rgb=(235, 230, 220))

    def fake_enhance(src: str, out: str, **kw: Any) -> dict[str, Any]:
        is_back = src.endswith(f"{back_id}.png")
        return enhance.enhance_photo(
            src,
            out,
            context_model="small",
            back_model=kw.get("back_model"),
            use_colour_estimate=False,
            target_long_side=None,
            classify=lambda p, m: {
                "side": "back" if is_back else "front",
                "medium": "handwritten_back" if is_back else "colour_print",
            },
            read_back=kw["read_back"],
        )

    runner = pipeline.Runner(
        enhance_photo=fake_enhance,
        read_back=lambda p, m: got_back,
    )
    runner.run(pipeline.Task(book_id, ("enhance", "export")))

    with store.session() as s:
        front_row = s.get(Page, front_id)
        back_row = s.get(Page, back_id)
        assert front_row is not None
        assert back_row is not None
        assert back_row.text == "Alice\nAugust 1989\nMeadow Park"
        assert front_row.ocr is not None
        assert front_row.ocr["enhance"]["back"]["location"] == "Meadow Park"
        assert front_row.ocr["enhance"]["back_source_page_id"] == back_id

    out_dir = os.path.dirname(files.export(book_id, "x"))
    front_name = "001_1989-08_Alice_Meadow-Park_front.png"
    back_name = "002_1989-08_Alice_Meadow-Park_back.png"
    for sub in ("photos", "enhanced"):
        f_path = os.path.join(out_dir, sub, front_name)
        b_path = os.path.join(out_dir, sub, back_name)
        f_jpg = os.path.splitext(f_path)[0] + ".jpg"
        b_jpg = os.path.splitext(b_path)[0] + ".jpg"
        assert os.path.isfile(f_path)
        assert os.path.isfile(b_path)
        assert os.path.isfile(f_jpg)
        assert os.path.isfile(b_jpg)
        f_meta = photo_meta.read_photo_metadata(f_path)
        b_meta = photo_meta.read_photo_metadata(b_path)
        assert f_meta["Creation Time"] == "1989-08"
        assert f_meta["photo_back"]["side"] == "front"
        assert f_meta["photo_back"]["people"] == ["Alice"]
        assert b_meta["photo_back"]["side"] == "back"
        assert b_meta["photo_back"]["date"]["quarter"] == 3
        with Image.open(f_jpg) as jim:
            exif = jim.getexif()
            assert "Alice" in str(exif.get(0x010E, ""))
            assert "August 1989" in str(exif.get(0x010E, ""))
            assert b"Meadow Park" in bytes(exif.get_ifd(0x8769).get(0x9286, b""))


def test_camera_mode_retries_on_low_confidence(tmp_path: Path) -> None:
    settings.save({"data_dir": str(tmp_path / "data"), "orient": "off"})
    img = np.full((300, 400, 3), (45, 75, 115), dtype=np.uint8)
    quad = np.array([[40, 30], [360, 40], [380, 270], [20, 260]], dtype=np.int32)
    cv2.fillConvexPoly(img, quad, (220, 215, 210))

    with store.session() as s:
        book = Book(title="Camera Retry", source=str(tmp_path), mode="camera")
        s.add(book)
        s.flush()
        sc = Scan(book_id=book.id, position=1, file="scans/0001.png", width=400, height=300, dpi=300)
        s.add(sc)
        s.flush()
        book_id = book.id
    cv2.imwrite(files.path(book_id, "scans", "0001.png"), img)

    called_models: list[str] = []

    def fake_corners(path: str, model: str) -> dict[str, list[float]]:
        called_models.append(model)
        if len(called_models) == 1:
            # Severely skewed / wrong bottom-right corner -> low confidence
            return {"tl": [100, 100], "tr": [900, 130], "br": [600, 990], "bl": [50, 870]}
        return {"tl": [100, 100], "tr": [900, 130], "br": [950, 900], "bl": [50, 870]}

    runner = pipeline.Runner(run_model=None, corners=fake_corners)
    runner.run(pipeline.Task(book_id, ("detect",)))
    assert called_models == ["small", "medium"]
    with store.session() as s:
        page = s.query(Page).filter(Page.book_id == book_id).one()
        assert page.ocr is not None
        assert page.ocr["corner_model"] == "medium"
        assert float(page.confidence) >= 0.75


def test_detail_dimensions_caps_side_and_pixels(tmp_path: Path) -> None:
    # 16:9 4K -> capped by max_side=1408 (1408 x 784 = 1.10 MP < 1.3 MP)
    wide = tmp_path / "wide.png"
    cv2.imwrite(str(wide), np.zeros((2160, 3840, 3), dtype=np.uint8))
    dims_wide = enhance._detail_dimensions(str(wide))
    assert dims_wide is not None
    assert dims_wide == (1408, 784)
    assert dims_wide[0] * dims_wide[1] <= 1_300_000

    # 4:3 4K -> capped by max_pixels=1.3 MP below max_side=1408 (1312 x 976 = 1.28 MP)
    four_three = tmp_path / "4x3.png"
    cv2.imwrite(str(four_three), np.zeros((2880, 3840, 3), dtype=np.uint8))
    dims_43 = enhance._detail_dimensions(str(four_three))
    assert dims_43 is not None
    assert dims_43[0] < 1408
    assert dims_43[0] % 16 == 0
    assert dims_43[1] % 16 == 0
    assert dims_43[0] * dims_43[1] <= 1_300_000

    # Square 4K -> capped by max_pixels=1.3 MP (~1136 x 1136)
    sq = tmp_path / "sq.png"
    cv2.imwrite(str(sq), np.zeros((3000, 3000, 3), dtype=np.uint8))
    dims_sq = enhance._detail_dimensions(str(sq))
    assert dims_sq is not None
    assert dims_sq == (1136, 1136)
    assert dims_sq[0] * dims_sq[1] <= 1_300_000


def test_enhance_auto_upscale_nomos_detail_and_grain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "lowres.png"
    out = tmp_path / "enhanced_4k.png"
    out_nograin = tmp_path / "enhanced_4k_nograin.png"
    _write_photo(src)

    # Verify models_upscale wrapper passes role, params, model and copies to out_path when service writes elsewhere
    svc_file = tmp_path / "svc_up.png"
    out_up = tmp_path / "dest_up.png"
    recorded: list[tuple[str, dict[str, object], dict[str, object]]] = []

    def fake_sm_run(role: str, params: dict[str, object], **kw: object) -> dict[str, str]:
        recorded.append((role, params, kw))
        _write_photo(svc_file)
        return {"path": str(svc_file)}

    monkeypatch.setattr(enhance.sm, "run", fake_sm_run)
    assert enhance.models_upscale(str(src), 256, 192, str(out_up)) == str(out_up)
    assert out_up.is_file()
    assert len(recorded) == 1
    role, params, kw = recorded[0]
    assert role == "upscale"
    assert params == {"image": str(src), "out": str(out_up), "width": 256, "height": 192}
    assert kw["model"] == "realplksr-nomos"

    upscale_calls: list[tuple[int, int]] = []

    def fake_detail(in_path: str, model: str, out_path: str) -> str:
        img = cv2.imread(in_path, cv2.IMREAD_COLOR)
        assert img is not None
        # Return smaller FLUX-like detail image (half size) to trigger AI upscale before blend
        small = cv2.resize(img, (img.shape[1] // 2, img.shape[0] // 2), interpolation=cv2.INTER_AREA)
        cv2.imwrite(out_path, small)
        return out_path

    def fake_upscale(in_path: str, w: int, h: int, out_path: str) -> str:
        upscale_calls.append((w, h))
        img = cv2.imread(in_path, cv2.IMREAD_COLOR)
        assert img is not None
        cv2.imwrite(out_path, cv2.resize(img, (w, h), interpolation=cv2.INTER_LANCZOS4))
        return out_path

    info = enhance.enhance_photo(
        str(src),
        str(out),
        context_model=None,
        use_colour_estimate=False,
        detail_model="flux3-klein",
        target_long_side=256,
        upscale_min_ratio=1.6,
        grain_target_sigma=1.4,
        detail=fake_detail,
        upscale_detail=fake_upscale,
    )
    enhance.enhance_photo(
        str(src),
        str(out_nograin),
        context_model=None,
        use_colour_estimate=False,
        detail_model="flux3-klein",
        target_long_side=256,
        upscale_min_ratio=1.6,
        grain_target_sigma=0.0,
        detail=fake_detail,
        upscale_detail=fake_upscale,
    )
    assert info["upscale_ratio"] == pytest.approx(2.0, abs=1e-3)
    assert info["detail_upscaled"] is True
    assert upscale_calls == [(256, 192), (256, 192)]
    res_img = cv2.imread(str(out), cv2.IMREAD_COLOR)
    nograin_img = cv2.imread(str(out_nograin), cv2.IMREAD_COLOR)
    assert res_img is not None
    assert nograin_img is not None
    assert res_img.shape[:2] == (192, 256)
    # Verify restore_upscale_grain actually added organic film grain relative to grain_target_sigma=0.0
    assert not np.array_equal(res_img, nograin_img)
    diff_std = float(np.std(res_img.astype(np.float32) - nograin_img.astype(np.float32)))
    assert diff_std > 0.3


def test_enhance_error_and_fallback_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "src.png"
    out = tmp_path / "out.png"
    _write_photo(src)

    # _detail_dimensions on missing file returns None
    assert enhance._detail_dimensions(str(tmp_path / "missing.png")) is None

    # models_colour with invalid gain length returns None
    monkeypatch.setattr(enhance.sm, "run", lambda role, params, **kw: {"gains": [1.0, 1.0]})
    assert enhance.models_colour(str(src)) is None

    # models_upscale error branches + same-path branch
    monkeypatch.setattr(enhance.sm, "run", lambda role, params, **kw: {"path": str(tmp_path / "nope.png")})
    with pytest.raises(RuntimeError, match="no file"):
        enhance.models_upscale(str(src), 128, 96, str(tmp_path / "u.png"))

    bad_file = tmp_path / "corrupt.png"
    bad_file.write_bytes(b"not-a-png")
    monkeypatch.setattr(enhance.sm, "run", lambda role, params, **kw: {"path": str(bad_file)})
    with pytest.raises(RuntimeError, match="cannot read upscaled"):
        enhance.models_upscale(str(src), 128, 96, str(tmp_path / "u2.png"))

    same_file = tmp_path / "same.png"
    _write_photo(same_file)
    monkeypatch.setattr(enhance.sm, "run", lambda role, params, **kw: {"path": str(same_file)})
    assert enhance.models_upscale(str(src), 128, 96, str(same_file)) == str(same_file)

    # enhance_photo falls back gracefully when upscale_detail raises RuntimeError
    def fake_detail(in_path: str, model: str, out_path: str) -> str:
        img = cv2.imread(in_path, cv2.IMREAD_COLOR)
        assert img is not None
        cv2.imwrite(out_path, cv2.resize(img, (img.shape[1] // 2, img.shape[0] // 2), interpolation=cv2.INTER_AREA))
        return out_path

    def failing_upscale(in_path: str, w: int, h: int, out_path: str) -> str:
        raise RuntimeError("nomos OOM")

    info = enhance.enhance_photo(
        str(src),
        str(out),
        context_model=None,
        use_colour_estimate=False,
        detail_model="flux3-klein",
        target_long_side=256,
        upscale_min_ratio=1.6,
        detail=fake_detail,
        upscale_detail=failing_upscale,
    )
    assert info["detail_model"] == "flux3-klein"
    assert info["detail_upscaled"] is False

    # enhance_photo when detail returns unreadable file skips detail blend
    info2 = enhance.enhance_photo(
        str(src),
        str(tmp_path / "out2.png"),
        context_model=None,
        use_colour_estimate=False,
        detail_model="flux3-klein",
        target_long_side=None,
        detail=lambda inp, m, outp: str(tmp_path / "missing_ai.png"),
    )
    assert info2["detail_model"] is None


def test_camera_mode_rerender_hand_protection_and_fallback_error(tmp_path: Path) -> None:
    settings.save({"data_dir": str(tmp_path / "data"), "orient": "off"})
    img = np.full((300, 400, 3), (45, 75, 115), dtype=np.uint8)
    quad = np.array([[40, 30], [360, 40], [380, 270], [20, 260]], dtype=np.int32)
    cv2.fillConvexPoly(img, quad, (220, 215, 210))

    with store.session() as s:
        book = Book(title="Camera Edge Cases", source=str(tmp_path), mode="camera")
        s.add(book)
        s.flush()
        sc = Scan(book_id=book.id, position=1, file="scans/0001.png", width=400, height=300, dpi=300)
        s.add(sc)
        s.flush()
        book_id = book.id

    scan_path = Path(files.book_dir(book_id)) / "scans" / "0001.png"
    scan_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(scan_path), img)

    # First call returns low-confidence skewed corners; fallback raises -> keeps original gracefully
    calls = {"n": 0}

    def flaky_corners(path: str, model: str) -> dict[str, list[float]]:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("fallback unavailable")
        return {"tl": [100, 100], "tr": [900, 130], "br": [600, 990], "bl": [50, 870]}

    runner = pipeline.Runner(run_model=None, corners=flaky_corners)
    runner.run(pipeline.Task(book_id, ("detect",)))
    assert calls["n"] == 2

    # Re-running detect on non-hand scan replaces old page cleanly
    runner.run(pipeline.Task(book_id, ("detect",)))
    with store.session() as s:
        page = s.query(Page).filter(Page.book_id == book_id).one()
        page_id = page.id
        # Mark page manually edited and unrendered -> re-render only path
        page.hand = True
        page.rendered = False

    runner.run(pipeline.Task(book_id, ("detect",), (page_id,)))
    with store.session() as s:
        page = s.get(Page, page_id)
        assert page is not None
        assert page.rendered is True

    # Full detect with all scans manually edited (hand) is a clean no-op
    prev_calls = calls["n"]
    runner.run(pipeline.Task(book_id, ("detect",)))
    assert calls["n"] == prev_calls

    # stage_enhance error recording when enhance_photo raises
    err_runner = pipeline.Runner(enhance_photo=lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    err_runner.run(pipeline.Task(book_id, ("enhance",)))
    with store.session() as s:
        b = s.get(Book, book_id)
        assert b is not None
        assert "failed to enhance" in (b.error or "")
