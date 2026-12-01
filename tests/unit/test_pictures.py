"""pictures.py and stage `pictures`: each picture's kind and, for line art, its drawing. The models are the plugin's `fake_models` over real
HTTP: its `vectorise` stands in for the service by writing an SVG and its drawing where it is told, as the real one does, so the drawing is
measured against the picture for real."""

import json
import os

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from stratascan import files, layout, pictures, pipeline, store
from stratascan.db.models import Book, Figure, Page, Scan
from stratascan.server.app import create_app

W, H = 240, 160


def engraving() -> np.ndarray:
    """A picture of black hatching on grey paper."""
    img = np.full((H, W), 220, np.uint8)
    for x in range(20, W - 20, 8):
        img[20 : H - 20, x : x + 2] = 20
    return img


def photo() -> np.ndarray:
    """A picture of smooth tones: no line art."""
    return np.tile(np.linspace(40, 200, W, dtype=np.uint8), (H, 1))


def make_pictures(*imgs: np.ndarray) -> tuple[int, list[int], list[int]]:
    """A book of one scan whose pages hold one picture each, cut out (figures/<id>.png): (book id, figure ids, page ids)."""
    with store.session() as s:
        b = Book(title="Pictures", source="/nowhere.pdf")
        s.add(b)
        s.flush()
        sc = Scan(book_id=b.id, position=1, file="scans/0001.png", width=W, height=H, dpi=300)
        s.add(sc)
        s.flush()
        figs, pages = [], []
        for i, _ in enumerate(imgs, 1):
            p = Page(book_id=b.id, scan_id=sc.id, position=i, kind="picture")
            s.add(p)
            s.flush()
            f = Figure(page_id=p.id, x=0, y=0, w=W, h=H)
            s.add(f)
            s.flush()
            figs.append(f.id)
            pages.append(p.id)
        book = b.id
    for f, img in zip(figs, imgs, strict=True):
        cv2.imwrite(files.figure_png(book, f), img)
    return book, figs, pages


def kind_of_image(params):
    """The stand-in image-kind: an image with a mid-grey middle column is a photograph, else an engraving (line art)."""
    img = cv2.imread(params["image"], cv2.IMREAD_GRAYSCALE)
    tonal = 60 < int(img[H // 2, W // 2]) < 190 and 60 < int(img[H // 2, W // 4]) < 190
    if tonal:
        return {"kind": "photograph", "group": "photo", "line_art": False, "colour": False}
    return {"kind": "engraving", "group": "illustration", "line_art": True, "colour": False, "why": "hatching"}


def vectorise(params, faithful=True):
    """The stand-in vectorise: the picture's dark pixels as one SVG path of rectangles, written to `out`, and drawn beside it as the service
    does (its PNG under the SVG's name). `faithful=False` draws a blank sheet: a drawing that lost the picture."""
    img = cv2.imread(params["image"], cv2.IMREAD_GRAYSCALE)
    ink = img < 128 if faithful else np.zeros_like(img, dtype=bool)
    rects = "".join(f"M{x} {y}h1v1h-1z" for y, x in zip(*np.nonzero(ink), strict=True))
    out = params["out"]
    with open(out, "w", encoding="utf-8") as f:
        f.write(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}"><path d="{rects}"/></svg>')
    cv2.imwrite(out[:-4] + ".png", np.where(ink, 0, 255).astype(np.uint8))
    return {
        "out": out,
        "path": out[:-4] + ".png",
        "engine": "potrace",
        "bytes": os.path.getsize(out),
        "nodes": int(ink.sum()),
    }


@pytest.fixture
def models(fake_models):
    fake_models.results = {"image-kind": kind_of_image, "vectorise": vectorise}
    return fake_models


def test_the_stage_asks_each_kind_then_draws_only_the_line_art_in_bulk(models):
    book, (art, pic), _ = make_pictures(engraving(), photo())
    pipeline.Runner(run_model=layout.models_run).stage_pictures(book)

    assert pictures.kind_of(book, art)["kind"] == "engraving"
    assert pictures.kind_of(book, pic)["line_art"] is False
    assert os.path.isfile(pictures.svg_file(book, art))
    assert pictures.vector_of(book, pic) is None  # a photograph is not redrawn
    drawn = pictures.vector_of(book, art)
    assert drawn["engine"] == "potrace"
    assert drawn["match"]["ink"] > 0.9  # the stand-in drew exactly the picture's ink
    # one bulk call a round, through the batch API (every Claude call batched): two kinds, then one drawing
    assert [(j["role"], j["batch"]) for j in models.jobs] == [("image-kind", True)] * 2 + [("vectorise", True)]
    assert models.jobs[2]["params"]["out"] == pictures.svg_file(book, art)

    models.jobs.clear()
    pipeline.Runner(run_model=layout.models_run).stage_pictures(book)
    assert models.jobs == []  # what was answered is kept: asked again only when the picture changes


def test_a_picture_drawn_again_is_asked_again_and_named_pages_always_are(models):
    book, (art,), (page,) = make_pictures(engraving())
    run = pipeline.Runner(run_model=layout.models_run)
    run.stage_pictures(book)
    # a person cut the picture again: it is newer than what was kept
    earlier = os.path.getmtime(files.figure_png(book, art)) - 10
    for kept in (pictures.kind_file, pictures.svg_file, pictures.drawn_file, pictures.vector_file):
        os.utime(kept(book, art), (earlier, earlier))
    assert pictures.kind_of(book, art) is None
    assert pictures.vector_of(book, art) is None
    models.jobs.clear()
    run.stage_pictures(book)
    assert [j["role"] for j in models.jobs] == ["image-kind", "vectorise"]
    models.jobs.clear()
    run.stage_pictures(book, (page,))
    assert [j["role"] for j in models.jobs] == ["image-kind", "vectorise"]


def test_a_drawing_that_lost_the_picture_is_one_to_look_at(fake_models):
    fake_models.results = {"image-kind": kind_of_image, "vectorise": lambda p: vectorise(p, faithful=False)}
    book, _, _ = make_pictures(engraving())
    pipeline.Runner(run_model=layout.models_run).stage_pictures(book)
    (r,) = pictures.book_records(book)
    assert r["look"] is True
    assert r["why"][0].startswith("the drawing's ink agrees only")


def test_failures_are_counted_and_the_rest_still_done(models):
    book, figs, _ = make_pictures(engraving(), engraving())
    models.fail("no such image", role="image-kind")
    run = pipeline.Runner(run_model=layout.models_run)
    run.stage_pictures(book)
    with store.session() as s:
        err = s.get(Book, book).error
    assert err.startswith("1 of 3 pictures could not be done")
    assert sum(pictures.kind_of(book, f) is not None for f in figs) == 1


def test_no_models_or_no_pictures_is_said_in_words(models):
    book, _, _ = make_pictures()
    with pytest.raises(pipeline.StageError, match="no pictures"):
        pipeline.Runner(run_model=layout.models_run).stage_pictures(book)
    with pytest.raises(pipeline.StageError, match="not set up"):
        pipeline.Runner(run_model=None).stage_pictures(book)


def test_a_stop_mid_stage_picks_the_pictures_up_again():
    assert pipeline.resume_from("pictures") == ("pictures",)


@pytest.mark.parametrize(
    ("kind", "vector", "why"),
    [
        (None, None, []),
        ({"line_art": False}, None, []),
        ({"line_art": True}, None, ["line art not redrawn yet"]),
        ({"line_art": True}, {"match": {"ink": 0.95}}, []),
        ({"line_art": True}, {"match": {"ink": 0.42}}, ["the drawing's ink agrees only 42%"]),
        ({"line_art": True}, {"match": None}, []),
    ],
)
def test_faults_in_words(kind, vector, why):
    assert pictures.faults(kind, vector) == why


def test_a_kept_file_of_another_version_or_broken_is_not_read(models):
    book, (art,), _ = make_pictures(engraving())
    pipeline.Runner(run_model=layout.models_run).stage_pictures(book)
    path = pictures.kind_file(book, art)
    with open(path, encoding="utf-8") as f:
        kept = json.load(f)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({**kept, "version": 0}, f)
    assert pictures.kind_of(book, art) is None
    with open(path, "w", encoding="utf-8") as f:
        f.write("{not json")
    assert pictures.kind_of(book, art) is None
    with pytest.raises(ValueError, match="no kind"):
        pictures.keep_kind(book, art, {"group": "photo"})


def test_an_answer_written_elsewhere_is_copied_beside_the_picture(tmp_path, models):
    book, (art,), _ = make_pictures(engraving())
    elsewhere = vectorise({"image": files.figure_png(book, art), "out": str(tmp_path / "drawn.svg")})
    rec = pictures.keep_vector(book, art, elsewhere, 300)
    assert os.path.isfile(pictures.svg_file(book, art))
    assert os.path.isfile(pictures.drawn_file(book, art))
    assert rec["match"]["ink"] > 0.9
    os.remove(pictures.drawn_file(book, art))
    with pytest.raises(ValueError, match="without its SVG"):
        pictures.keep_vector(book, art, {"engine": "potrace"}, 300)


def test_the_api_lists_each_picture_and_serves_its_drawing(models):
    book, (art, pic), _ = make_pictures(engraving(), photo())
    runner = pipeline.Runner(run_model=layout.models_run)
    with TestClient(create_app(runner)) as api:
        rows = api.get(f"/api/books/{book}/pictures").json()
        assert [(r["figure_id"], r["kind"], r["vector"], r["look"]) for r in rows] == [
            (art, None, None, False),
            (pic, None, None, False),
        ]
        assert api.get(f"/api/figures/{art}/vector").status_code == 404

        r = api.post(f"/api/books/{book}/run", json={"stages": ["pictures"]})
        assert r.status_code == 202
        assert runner.wait_idle(60)
        rows = {r["figure_id"]: r for r in api.get(f"/api/books/{book}/pictures").json()}
        assert rows[art]["kind"]["kind"] == "engraving"
        assert rows[art]["vector"]["match"]["ink"] > 0.9
        assert rows[pic]["kind"]["group"] == "photo"
        assert rows[pic]["vector"] is None

        png = api.get(f"/api/figures/{art}/vector")
        assert png.status_code == 200
        assert png.headers["content-type"] == "image/png"
        svg = api.get(f"/api/figures/{art}/vector.svg")
        assert svg.headers["content-type"].startswith("image/svg+xml")
        assert svg.text.startswith("<svg")
        assert api.get(f"/api/figures/{pic}/vector.svg").status_code == 404
        assert api.get("/api/books/999/pictures").status_code == 404
        assert api.get("/api/figures/999/vector").status_code == 404


def type_block(turn: float = 0.0) -> np.ndarray:
    """A picture of three lines of display type (bars), turned `turn` degrees."""
    img = np.full((H, W), 225, np.uint8)
    for y in (40, 75, 110):
        img[y : y + 14, 20 : W - 20] = 15
    m = cv2.getRotationMatrix2D((W / 2, H / 2), turn, 1.0)
    return np.asarray(cv2.warpAffine(img, m, (W, H), borderValue=225), dtype=np.uint8)


def kind_text(_params):
    return {"kind": "text", "group": "other", "line_art": True, "colour": False}


def with_page_pictures(book, pages, img):
    """Each page drawn as `img` (its own lines level), as the read leaves pages/<id>.png."""
    for p in pages:
        cv2.imwrite(files.page_png(book, p), img)


@pytest.mark.parametrize("turn", [0.0, 1.5, -12.0, 20.0])
def test_text_angle_finds_the_turn_that_levels_the_lines(turn):
    assert pictures.text_angle(type_block(turn)) == pytest.approx(-turn, abs=0.5)
    assert pictures.text_angle(np.full((40, 40), 255, np.uint8)) == 0.0


def test_type_is_never_redrawn_and_its_angle_is_kept(fake_models):
    fake_models.results = {"image-kind": kind_text, "vectorise": vectorise}
    book, (level, turned), pages = make_pictures(type_block(1.0), type_block(-12.0))
    with_page_pictures(book, pages, type_block(0.0))
    pipeline.Runner(run_model=layout.models_run).stage_pictures(book)
    assert [j["role"] for j in fake_models.jobs] == ["image-kind", "image-kind"]  # no vectorise for type
    a = pictures.kind_of(book, level)
    b = pictures.kind_of(book, turned)
    assert abs(a["angle"]) < pictures.SKEW
    assert pictures.is_type(a)
    assert abs(b["angle"]) == pytest.approx(12, abs=0.5)
    assert not pictures.is_type(b)
    rows = {r["figure_id"]: r for r in pictures.book_records(book)}
    assert rows[level]["typed"] is True
    assert rows[level]["look"] is False
    assert rows[turned]["typed"] is False
    assert rows[turned]["why"] == ["type printed at 12°, kept as a picture until type can be set at an angle"]


def test_a_drawing_of_type_made_before_is_dropped_and_its_angle_measured(fake_models):
    # answered before type was told apart: an image-kind record with no angle, and a drawing beside it
    fake_models.results = {"image-kind": kind_text, "vectorise": vectorise}
    book, (fig,), pages = make_pictures(type_block(0.0))
    with_page_pictures(book, pages, type_block(0.0))
    vectorise({"image": files.figure_png(book, fig), "out": pictures.svg_file(book, fig)})
    pictures._write(
        pictures.kind_file(book, fig), {"kind": "text", "group": "other", "line_art": True, "colour": False}
    )
    pictures.keep_vector(book, fig, {"engine": "potrace"}, 300)
    assert pictures.book_records(book)[0]["vector"] is None  # type is never shown as a drawing
    pipeline.Runner(run_model=layout.models_run).stage_pictures(book)
    assert fake_models.jobs == []  # nothing asked: its kind was kept; only its angle measured
    assert "angle" in pictures.kind_of(book, fig)
    assert not os.path.isfile(pictures.svg_file(book, fig))


def test_the_rebuild_sets_type_it_can_read_and_keeps_the_rest_as_pictures(fake_models):
    fake_models.results = {"image-kind": kind_text}
    book, (read, _unread, art), pages = make_pictures(type_block(0.0), type_block(0.0), engraving())
    with_page_pictures(book, pages, type_block(0.0))
    pipeline.Runner(run_model=layout.models_run).stage_pictures(book)
    pictures._write(
        pictures.kind_file(book, art), {"kind": "engraving", "group": "illustration", "line_art": True, "colour": False}
    )
    # one misread word is enough: display type is read badly (the 1874 book's page 29: "MIQUE")
    words = [{"text": "MIQUE", "box": [30, 40, 50, 14], "conf": 40}]
    with store.session() as s:
        for pid in pages:
            p = s.get(Page, pid)
            p.ocr = {"lines": [{"text": "x", "words": words}]} if pid == pages[0] else {"lines": []}
    run = pipeline.Runner(run_model=layout.models_run)
    with store.session() as s:
        first, second, third = (s.get(Page, pid) for pid in pages)
    assert [i for i, _ in run.typed_boxes(first, (H, W))] == [read]
    assert run.typed_boxes(second, (H, W)) == []  # the reading has no words in it: kept as a picture
    assert run.typed_boxes(third, (H, W)) == []  # an engraving is a picture
    assert run.typed_boxes(first, (0, 0)) == []


def test_mostly_over():
    assert layout.mostly_over([0, 0, 100, 100], [[10, 10, 90, 90]])
    assert not layout.mostly_over([0, 0, 100, 100], [[90, 90, 200, 200]])
    assert not layout.mostly_over(None, [[0, 0, 1, 1]])
    assert not layout.mostly_over([5, 5, 5, 5], [[0, 0, 10, 10]])


def test_a_picture_of_type_is_left_out_only_when_its_lines_are_set():
    context = (
        "1 b1 [100,100,400,140] CURIOSITIES\n2 b1 [100,160,400,200] AND ANTIQUES\n3 b2 [100,600,900,640] Body text"
    )
    figs = [{"box": [90, 90, 410, 210], "kind": "figure"}, {"box": [0, 990, 1000, 1000], "kind": "rule"}]
    typ = [[90, 90, 410, 210]]
    both = {"blocks": [{"lines": [1, 2], "role": "heading"}, {"lines": [3]}], "figures": figs}
    assert [f["kind"] for f in layout.set_type_figures(both, context, typ)["figures"]] == ["rule"]
    # the layout left the type's lines out (it called the region a figure): the picture stays, so no print is lost (Codex on #31)
    alone = {"blocks": [{"lines": [3]}], "figures": figs}
    assert len(layout.set_type_figures(alone, context, typ)["figures"]) == 2
    assert len(layout.set_type_figures(both, context, [[500, 900, 600, 950]])["figures"]) == 2  # no line inside it
    assert layout.set_type_figures(both, context, [])["figures"] == figs


def test_a_page_set_with_a_picture_now_known_as_type_is_set_again(fake_models):
    fake_models.results = {"image-kind": kind_text}
    book, _, (page,) = make_pictures(type_block(0.0))
    with_page_pictures(book, [page], type_block(0.0))
    out = files.rebuilt_pdf(book, page)
    for f in (out, out + ".json"):
        with open(f, "w") as fh:
            fh.write("made with the picture pasted")
    pipeline.Runner(run_model=layout.models_run).stage_pictures(book)
    assert not os.path.isfile(out)  # the next rebuild sets it without the picture (made() would have kept it)
    assert not os.path.isfile(out + ".json")


def test_the_angle_of_pure_black_and_white_type_is_found():
    bw = np.where(type_block(10.0) < 128, 0, 255).astype(np.uint8)  # bilevel: Otsu's threshold is the ink's own value
    assert pictures.text_angle(bw) == pytest.approx(-10.0, abs=0.5)


def test_a_drawing_whose_files_are_gone_is_made_again(models):
    book, (art,), _ = make_pictures(engraving())
    pipeline.Runner(run_model=layout.models_run).stage_pictures(book)
    os.remove(pictures.svg_file(book, art))
    assert pictures.vector_of(book, art) is None  # not an error (Codex on #29): the listing still answers
    assert pictures.book_records(book)[0]["vector"] is None


def type_page(tmp_path, dpi=200):
    """A page of two lines of body and one of display type, read by Tesseract, its type cut as a picture image-kind calls text: (book,
    page id, figure id, the type's box in the page's pixels)."""
    from books import tesseract_ocr
    from pdfs import scan_png, text_pdf

    pdf = text_pdf(
        tmp_path / "scan.pdf",
        [
            (40, 60, "Punch and Judy were married"),
            (40, 90, "and lived in a little house"),
            (60, 300, "GOLDEN HAIR", 30),
        ],
    )
    png = scan_png(tmp_path / "scan.png", pdf, dpi=dpi)
    ocr = tesseract_ocr(png, str(tmp_path / "ocr.pdf"), "eng", dpi)
    golden = next(ln for ln in ocr["lines"] if "GOLDEN" in ln["text"])
    x, y, w, h = golden["box"]
    n = len([ln for ln in ocr["lines"] if ln["text"].strip()])
    ocr["layout"] = {
        "model": "m",
        "groups": {"blocks": [{"lines": list(range(1, n + 1)), "role": "body"}], "figures": []},
    }
    with store.session() as s:
        b = Book(title="Adverts", source="/nowhere.pdf")
        s.add(b)
        s.flush()
        sc = Scan(book_id=b.id, position=1, file="scans/0001.png", width=ocr["width"], height=ocr["height"], dpi=dpi)
        s.add(sc)
        s.flush()
        p = Page(
            book_id=b.id,
            scan_id=sc.id,
            position=1,
            kind="text",
            ocr=ocr,
            text="\n".join(ln["text"] for ln in ocr["lines"]),
        )
        s.add(p)
        s.flush()
        f = Figure(page_id=p.id, x=x - 10, y=y - 10, w=w + 20, h=h + 20)
        s.add(f)
        s.flush()
        book, page_id, fig = b.id, p.id, f.id
    img = cv2.imread(png)
    cv2.imwrite(files.page_png(book, page_id), img)
    cv2.imwrite(files.figure_png(book, fig), img[y - 10 : y + h + 10, x - 10 : x + w + 10])
    pictures.keep_kind(book, fig, {"kind": "text", "group": "other", "line_art": True}, files.page_png(book, page_id))
    return book, page_id, fig, (x, y, w, h)


def test_type_is_set_from_its_pictures_own_reading_and_the_picture_is_not_pasted(tmp_path):
    """Jonathan, 2026-11-29: "i'd much rather we used proper text and compromised on correct face / sizing so it fits than fall back to an
    image of text". Through the app's own code (set_in_type, layout.rebuild_page), only the models stood in for (tests/utils/page_build.py
    draws a real PDF): the type's line is set as its picture's own reading says, and the picture is not drawn over it."""
    import pypdfium2 as pdfium
    from page_build import models
    from pypdf import PdfReader

    dpi = 200
    book, page_id, _fig, (x, y, w, h) = type_page(tmp_path, dpi)
    with store.session() as s:
        page = s.get(Page, page_id)
    # the picture read alone: what an ornate face misread by Tesseract reads as (here a word the scan's line lacks, to see it used)
    run = pipeline.Runner(
        correct=None,
        reread=None,
        run_model=models({f"type-{page_id}-": "GOLDEN HAIR FLUID"}),  # its line cut whole from the page
    )
    png = files.page_png(book, page_id)
    _, tidy = run.tidied(page, png)
    out = files.rebuilt_pdf(book, page_id)
    run.set_in_type(page, tidy, png, out, dpi, page.ocr, None)
    text = " ".join(pg.extract_text() for pg in PdfReader(out).pages)
    assert "FLUID" in text  # set from the picture's reading
    assert "Punch" in text
    doc = pdfium.PdfDocument(out)
    raster = doc[0].render(scale=dpi / 72, grayscale=True).to_numpy()
    doc.close()
    region = raster.reshape(raster.shape[:2])[y : y + h, x : x + w]
    assert region[region > 128].mean() > 250  # white paper behind the set type: the scan's grey paper was not pasted


def test_the_reads_of_pictures_of_type_are_planned_ahead(tmp_path, fake_models, monkeypatch):
    # every Claude call in bulk (Jonathan, 2026-11-27): each picture of type is read from its cut in the rebuild's planned calls
    from page_build import numbered

    _book, page_id, _fig, _ = type_page(tmp_path)
    fake_models.results = {"page-build": lambda p: {"text": numbered(p["ocr"])}}
    with store.session() as s:
        page = s.get(Page, page_id)
    calls = pipeline.Runner(run_model=layout.models_run).rebuild_calls([page])
    reads = [c for c in calls if os.path.basename(str(c[1].get("image"))).startswith(f"type-{page_id}-")]
    assert len(reads) == 1
    assert reads[0][0] == "vision-language"
    # named by its pixels: the same lines make the same file, so the planned call is the one the page makes
    again = pipeline.Runner(run_model=layout.models_run).rebuild_calls([page])
    assert [c for c in again if c in reads] == reads
