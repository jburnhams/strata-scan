"""A person's marks on a page or picture (feedback.py): checked, kept one drawing per page or picture, removed with the last mark, summarised
as boxes in shares of the picture with their notes, and the API and the `feedback` command that serve them. Rows are made directly, with no
pipeline: nothing here reads a picture."""

import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from stratascan import cli, feedback, store
from stratascan.db.models import Book, Feedback, Figure, Page, Scan
from stratascan.server.app import create_app

MARKER = {
    "kind": "marker",
    "colour": "#ff1493",
    "width": 24,
    "opacity": 0.45,
    "hardness": 1,
    "nib": "round",
    "pressure": False,
}


def stroke(id: str, points: list[list[float]], note: str | None = None) -> dict:
    s: dict = {"id": id, "brush": MARKER, "points": points}
    if note is not None:
        s["note"] = note
    return s


def drawing(*strokes: dict, width: float = 1000, height: float = 1500) -> dict:
    return {"width": width, "height": height, "strokes": list(strokes)}


@pytest.fixture
def book() -> dict[str, int]:
    """A book with two pages (the second labelled) and a picture on the first."""
    with store.session() as s:
        b = Book(title="Punch", source="/books/punch.pdf")
        s.add(b)
        s.flush()
        scan = Scan(book_id=b.id, position=1, file="scans/1.png", width=2000, height=3000)
        s.add(scan)
        s.flush()
        p1 = Page(book_id=b.id, scan_id=scan.id, position=1)
        p2 = Page(book_id=b.id, scan_id=scan.id, position=2, label="ii")
        s.add_all([p1, p2])
        s.flush()
        f = Figure(page_id=p1.id, x=10, y=10, w=100, h=100)
        s.add(f)
        s.flush()
        return {"book": b.id, "p1": p1.id, "p2": p2.id, "fig": f.id}


def test_a_drawing_is_checked_and_kept_as_sent_less_what_is_unknown_or_empty():
    d = feedback.DrawingIn.model_validate(
        drawing(stroke("a", [[1, 2], [3, 4, 0.5]], note="  "), {**stroke("b", [[5, 6]]), "extra": 1}) | {"version": 9}
    )
    out = feedback.clean(d)
    assert out == {
        "width": 1000,
        "height": 1500,
        "strokes": [
            {"id": "a", "brush": MARKER, "points": [[1, 2], [3, 4, 0.5]]},
            {"id": "b", "brush": MARKER, "points": [[5, 6]]},
        ],
    }
    for bad in (
        drawing(stroke("a", [])),  # a stroke with no points
        drawing(stroke("a", [[1]])),  # a point with no y
        drawing({**stroke("a", [[1, 2]]), "brush": {**MARKER, "colour": "pink"}}),
        drawing(stroke("a", [[1, 2]]), width=0),
    ):
        with pytest.raises(ValidationError):
            feedback.DrawingIn.model_validate(bad)


def test_marks_are_boxes_in_shares_of_the_picture_ink_and_all_kept_inside_it():
    marks = feedback.marks_of(drawing(stroke("a", [[100, 150], [300, 150]], "Lost"), stroke("b", [[0, 0]])))
    # 24 wide: 12 either side of the line; the dot in the corner is cut at the picture's edge
    assert marks == [
        {"box": [0.088, 0.092, 0.224, 0.016], "note": "Lost"},
        {"box": [0.0, 0.0, 0.012, 0.008], "note": None},
    ]


def test_one_drawing_a_page_or_picture_replaced_on_each_save_and_gone_with_its_last_mark(book):
    first = feedback.DrawingIn.model_validate(drawing(stroke("a", [[10, 10], [20, 20]])))
    second = feedback.DrawingIn.model_validate(drawing(stroke("a", [[10, 10]], "Smudge"), stroke("b", [[30, 30]])))
    assert feedback.get("page", book["p1"]) is None
    feedback.put("page", book["p1"], book["book"], first)
    feedback.put("page", book["p1"], book["book"], second)
    feedback.put("figure", book["fig"], book["book"], first)
    assert feedback.get("page", book["p1"]) == feedback.clean(second)
    assert feedback.get("figure", book["fig"]) == feedback.clean(first)
    with store.session() as s:
        assert len(list(s.scalars(select(Feedback)))) == 2
    assert feedback.put("page", book["p1"], book["book"], feedback.DrawingIn.model_validate(drawing())) is None
    assert feedback.get("page", book["p1"]) is None
    # clearing what was never marked is no error
    assert feedback.put("page", book["p2"], book["book"], feedback.DrawingIn.model_validate(drawing())) is None


def test_the_summary_is_in_reading_order_and_a_picture_follows_its_page(book):
    mark = feedback.DrawingIn.model_validate(drawing(stroke("a", [[100, 150]], "Bad")))
    feedback.put("page", book["p2"], book["book"], mark)
    feedback.put("figure", book["fig"], book["book"], mark)
    feedback.put("page", book["p1"], book["book"], mark)
    rows = feedback.summary(book["book"])
    assert [(r["subject"], r["page_id"], r["figure_id"], r["position"], r["label"]) for r in rows] == [
        ("page", book["p1"], None, 1, None),
        ("figure", book["p1"], book["fig"], 1, None),
        ("page", book["p2"], None, 2, "ii"),
    ]
    assert rows[0]["marks"][0]["note"] == "Bad"


def test_marks_go_with_their_page():
    with store.session() as s:
        b = Book(title="T", source="x")
        s.add(b)
        s.flush()
        scan = Scan(book_id=b.id, position=1, file="f", width=1, height=1)
        s.add(scan)
        s.flush()
        p = Page(book_id=b.id, scan_id=scan.id, position=1)
        s.add(p)
        s.flush()
        ids = (b.id, p.id)
    feedback.put("page", ids[1], ids[0], feedback.DrawingIn.model_validate(drawing(stroke("a", [[1, 1]]))))
    with store.session() as s:
        s.delete(s.get(Page, ids[1]))
    assert feedback.summary(ids[0]) == []


def test_the_api_keeps_marks_per_page_and_picture(book, runner):
    with TestClient(create_app(runner)) as api:
        d = drawing(stroke("a", [[100, 150], [300, 150]], "The line is lost"))
        assert api.get(f"/api/pages/{book['p1']}/feedback").json() == {"drawing": None}
        r = api.put(f"/api/pages/{book['p1']}/feedback", json={"drawing": d})
        assert r.status_code == 200
        assert r.json()["drawing"] == d
        assert api.get(f"/api/pages/{book['p1']}/feedback").json() == {"drawing": d}
        assert api.put(f"/api/figures/{book['fig']}/feedback", json={"drawing": d}).status_code == 200
        assert api.get(f"/api/figures/{book['fig']}/feedback").json() == {"drawing": d}
        summary = api.get(f"/api/books/{book['book']}/feedback").json()
        assert [r["subject"] for r in summary] == ["page", "figure"]
        assert summary[0]["marks"] == [{"box": [0.088, 0.092, 0.224, 0.016], "note": "The line is lost"}]
        # cleared: gone
        assert api.put(f"/api/pages/{book['p1']}/feedback", json={"drawing": drawing()}).json() == {"drawing": None}
        assert api.put(f"/api/pages/{book['p1']}/feedback", json={"drawing": {"width": 1}}).status_code == 422
        assert api.get("/api/pages/99999/feedback").status_code == 404
        assert api.put("/api/pages/99999/feedback", json={"drawing": d}).status_code == 404
        assert api.get("/api/figures/99999/feedback").status_code == 404
        assert api.put("/api/figures/99999/feedback", json={"drawing": d}).status_code == 404
        assert api.get("/api/books/99999/feedback").status_code == 404


def test_the_feedback_command_lists_every_mark_and_its_note(book, capsys):
    mark = feedback.DrawingIn.model_validate(
        drawing(stroke("a", [[100, 150], [300, 150]], "Lost"), stroke("b", [[1, 1]]))
    )
    feedback.put("page", book["p2"], book["book"], mark)
    feedback.put("figure", book["fig"], book["book"], mark)
    assert cli.main(["feedback", str(book["book"])]) == 0
    out = capsys.readouterr().out
    assert "page 1, picture" in out
    assert "page 2 (ii)" in out
    assert "Lost" in out
    assert "(no note)" in out
    assert "4 marks on 2 pages and pictures" in out
    assert cli.main(["feedback", str(book["book"]), "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 2
    with pytest.raises(SystemExit):
        cli.main(["feedback", "99999"])
