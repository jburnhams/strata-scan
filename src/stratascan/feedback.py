"""A person's marks on a page or a picture (Jonathan, 2026-11-29: "on the compare views (pages and images) allow a user to give feedback by
highlighting areas with issues", each mark with an optional note saying what is wrong).

The marks are drawn in the browser with strata-react's drawing tools and arrive as its `Drawing`: a coordinate space (the size of the picture
that was compared: the page's preview, or the cut-out picture) and its strokes, each a brush, the points it went through and a note. They are
kept as vectors, not as a picture, so what was marked can be read back: `summary` gives each mark's box as shares of the page or picture and
its note, which is what a later run (or a person reading `strata-scan feedback BOOK`) needs to find the fault, whatever size it draws at.

The drawing is checked here (`DrawingIn`) and stored as the browser sent it, less anything unknown, in one row per page or picture
(`db.models.Feedback`). A drawing with no strokes removes the row: there is nothing to keep."""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from stratascan import store
from stratascan.db.models import Feedback, Figure, Page

Subject = Literal["page", "figure"]

# A stroke's point: x, y in the drawing's units, then the pen's pressure (0-1) where it was measured.
Point = Annotated[list[float], Field(min_length=2, max_length=3)]


class BrushIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    kind: Literal["pen", "pencil", "marker", "highlighter", "brush"]
    colour: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    width: float = Field(gt=0)
    opacity: float = Field(ge=0, le=1)
    hardness: float = Field(ge=0, le=1)
    nib: Literal["round", "square", "chisel"]
    nibAngle: float | None = None
    pressure: bool
    blend: Literal["normal", "multiply"] | None = None


class StrokeIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(min_length=1, max_length=64)
    brush: BrushIn
    points: list[Point] = Field(min_length=1, max_length=5000)
    note: str | None = Field(default=None, max_length=4000)


class DrawingIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    strokes: list[StrokeIn] = Field(max_length=500)


def clean(d: DrawingIn) -> dict[str, Any]:
    """The drawing as it is stored: unknown fields gone, an empty note absent, no `null`s (the browser's `Drawing` leaves them out)."""
    out = d.model_dump(exclude_none=True)
    for s in out["strokes"]:
        if not (s.get("note") or "").strip():
            s.pop("note", None)
    return out


def _where(subject: Subject, item_id: int) -> Any:
    return Feedback.page_id == item_id if subject == "page" else Feedback.figure_id == item_id


def get(subject: Subject, item_id: int) -> dict[str, Any] | None:
    """The drawing on a page or picture, or None when it has no marks."""
    with store.session() as s:
        row = s.scalars(select(Feedback).where(_where(subject, item_id))).first()
        return row.drawing if row else None


def put(subject: Subject, item_id: int, book_id: int, drawing: DrawingIn) -> dict[str, Any] | None:
    """Keeps the drawing on a page or picture (replacing what was there), or removes it when it has no strokes. Returns what is kept."""
    data = clean(drawing)
    with store.session() as s:
        row = s.scalars(select(Feedback).where(_where(subject, item_id))).first()
        if not data["strokes"]:
            if row:
                s.delete(row)
            return None
        if row:
            row.drawing = data
        else:
            s.add(
                Feedback(
                    book_id=book_id,
                    drawing=data,
                    page_id=item_id if subject == "page" else None,
                    figure_id=item_id if subject == "figure" else None,
                )
            )
    return data


def marks_of(drawing: dict[str, Any]) -> list[dict[str, Any]]:
    """Each stroke's box as shares (0-1) of the picture, ink and all (`[x, y, w, h]`, rounded to 0.1 %), and its note: what a reader needs."""
    w = float(drawing.get("width") or 1)
    h = float(drawing.get("height") or 1)
    out: list[dict[str, Any]] = []
    for s in drawing.get("strokes", []):
        xs = [float(p[0]) for p in s["points"]]
        ys = [float(p[1]) for p in s["points"]]
        half = float(s["brush"]["width"]) / 2
        x0, y0 = max(0.0, min(xs) - half), max(0.0, min(ys) - half)
        x1, y1 = min(w, max(xs) + half), min(h, max(ys) + half)
        box = [round(x0 / w, 3), round(y0 / h, 3), round((x1 - x0) / w, 3), round((y1 - y0) / h, 3)]
        out.append({"box": box, "note": s.get("note")})
    return out


def summary(book_id: int) -> list[dict[str, Any]]:
    """Every marked page and picture of a book, in reading order (a page's pictures after it): where each mark is and what it says."""
    with store.session() as s:
        rows = list(s.scalars(select(Feedback).where(Feedback.book_id == book_id)))
        pages = {p.id: p for p in s.scalars(select(Page).where(Page.book_id == book_id))}
        fig_ids = [r.figure_id for r in rows if r.figure_id is not None]
        figs = {f.id: f for f in s.scalars(select(Figure).where(Figure.id.in_(fig_ids)))} if fig_ids else {}
    out: list[dict[str, Any]] = []
    for r in rows:
        if r.page_id is not None:
            page = pages.get(r.page_id)
            subject: dict[str, Any] = {"subject": "page", "page_id": r.page_id, "figure_id": None}
        else:
            fig = figs.get(r.figure_id or 0)
            page = pages.get(fig.page_id) if fig else None
            subject = {"subject": "figure", "page_id": page.id if page else None, "figure_id": r.figure_id}
        out.append(
            {
                **subject,
                "position": page.position if page else None,
                "label": page.label if page else None,
                "marks": marks_of(r.drawing),
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
        )
    out.sort(key=lambda x: (x["position"] or 0, x["subject"] == "figure", x["figure_id"] or 0))
    return out
