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
