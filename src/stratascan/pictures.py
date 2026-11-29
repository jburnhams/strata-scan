"""A book's pictures: what kind each is and, for line art, it redrawn as an SVG (Jonathan, 2026-11-28: "a new page showing just images for a
book and their detected type and where vector then compare them to vectorised version, with same way as whole book page comparisons done").

Both answers come from strata-models, as every model here does: its `image-kind` role says what kind a picture is (one of twenty kinds, in
three groups: illustration, photo, other) and whether it is line art (ink and paper only, what a tracer redraws faithfully); its `vectorise`
role redraws a line-art picture as an SVG whose viewBox is the picture's own pixels. Which model serves each role is the service's choice,
made by its evals (image-kind and vectorise-plates, 2026-11-28).

    kind     figures/<id>.kind.json      the image-kind answer: kind, group, line_art, colour, and the model's reason when it gives one
    drawing  figures/<id>.vector.svg     the SVG, written by the service (`out`), and beside it figures/<id>.vector.png, the SVG drawn at
                                         the picture's size (the service draws it: this app has no SVG renderer), which the Pictures screen
                                         lays over the picture as the Compare screen lays a finished page over its scan
             figures/<id>.vector.json    what the drawing cost (engine, bytes, nodes) and how well it agrees with the picture

Every file is kept beside the picture and asked for again only when the picture is newer (a person drew it again): stage `pictures` asks
only for what is missing, so running it twice costs nothing the second time. The agreement is compare.measure, the Compare screen's own
measure (the gate's ink, over the whole picture): below INK the drawing is one to look at. INK is a first guess (2026-11-28): the
vectorise eval's potrace drawings agree 0.96 to 0.999 by the eval's ink measure; move it when a book shows drawings wrongly flagged or
missed, and say so in the changelog."""

import json
import os
from collections.abc import Mapping
from typing import Any, cast

import cv2
import numpy as np
from sqlalchemy import select

from stratascan import compare, files, store
from stratascan.db.models import Figure, Page, Scan

INK = 0.8
SIDE = 1000  # long side the agreement is measured at, as compare.SIDE
VERSION = 1  # bumped when a kept file's meaning changes, so it is asked for or measured again
Call = tuple[str, dict[str, Any], "str | None"]  # role, params, model (ahead.Call)


def kind_file(book_id: int, figure_id: int) -> str:
    return files.path(book_id, "figures", f"{figure_id}.kind.json")


def svg_file(book_id: int, figure_id: int) -> str:
    return files.path(book_id, "figures", f"{figure_id}.vector.svg")


def drawn_file(book_id: int, figure_id: int) -> str:
    """The SVG drawn at the picture's size: the service writes it beside the SVG, under the SVG's name."""
    return files.path(book_id, "figures", f"{figure_id}.vector.png")


def vector_file(book_id: int, figure_id: int) -> str:
    return files.path(book_id, "figures", f"{figure_id}.vector.json")


def _read(path: str, *sources: str) -> dict[str, Any] | None:
    """A kept JSON file, when it is there, of this VERSION, and no older than every source."""
    if not compare.newer(path, *sources):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            r: object = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(r, dict):
        return None
    d = cast("dict[str, Any]", r)
    return d if d.get("version") == VERSION else None


def _write(path: str, record: Mapping[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"version": VERSION, **record}, f)


def kind_of(book_id: int, figure_id: int) -> dict[str, Any] | None:
    """The picture's kind as kept, or None when it has not been asked (or the picture changed since)."""
    return _read(kind_file(book_id, figure_id), files.figure_png(book_id, figure_id))


def vector_of(book_id: int, figure_id: int) -> dict[str, Any] | None:
    """The picture's drawing as kept (with its agreement), or None when there is none for the picture as it is now."""
    png = files.figure_png(book_id, figure_id)
    return _read(vector_file(book_id, figure_id), png, svg_file(book_id, figure_id), drawn_file(book_id, figure_id))


def kind_call(book_id: int, figure_id: int) -> Call:
    return ("image-kind", {"image": files.figure_png(book_id, figure_id)}, None)


def vector_call(book_id: int, figure_id: int) -> Call:
    return ("vectorise", {"image": files.figure_png(book_id, figure_id), "out": svg_file(book_id, figure_id)}, None)


def keep_kind(book_id: int, figure_id: int, answer: Mapping[str, Any]) -> dict[str, Any]:
    """The image-kind answer kept beside the picture. A kind the app does not know is still kept: the screen shows it as given."""
    if not isinstance(answer.get("kind"), str):
        raise ValueError(f"image-kind gave no kind: {dict(answer)!r}")
    rec = {
        "kind": answer["kind"],
        "group": str(answer.get("group") or "other"),
        "line_art": bool(answer.get("line_art")),
        "colour": bool(answer.get("colour")),
        "why": answer.get("why") if isinstance(answer.get("why"), str) else None,
        "model": answer.get("model") if isinstance(answer.get("model"), str) else None,
    }
    _write(kind_file(book_id, figure_id), rec)
    return rec


def keep_vector(book_id: int, figure_id: int, answer: Mapping[str, Any], dpi: float) -> dict[str, Any]:
    """The vectorise answer kept beside the picture, measured against it. The service wrote the SVG where it was told (`out`) and its drawing
    beside it; an answer that put them elsewhere (a service too old to take `out`) is copied here."""
    svg, drawn = svg_file(book_id, figure_id), drawn_file(book_id, figure_id)
    for got, want in ((answer.get("out"), svg), (answer.get("path"), drawn)):
        if isinstance(got, str) and os.path.abspath(got) != os.path.abspath(want) and os.path.isfile(got):
            with open(got, "rb") as src, open(want, "wb") as dst:
                dst.write(src.read())
    if not os.path.isfile(svg) or not os.path.isfile(drawn):
        raise ValueError("vectorise answered without its SVG or its drawing")
    m = measure(files.figure_png(book_id, figure_id), drawn, dpi)
    rec = {
        "engine": answer.get("engine"),
        "model": answer.get("model") if isinstance(answer.get("model"), str) else None,
        "bytes": int(answer.get("bytes") or os.path.getsize(svg)),
        "nodes": answer.get("nodes"),
        "match": m.record() if m else None,
    }
    _write(vector_file(book_id, figure_id), rec)
    return rec


def measure(picture: str, drawn: str, dpi: float) -> compare.Match | None:
    """The drawing's agreement with the picture (compare.measure, at SIDE on the long side). `dpi`: the picture's, at its full size."""
    a = cv2.imread(picture, cv2.IMREAD_GRAYSCALE)
    b = cv2.imread(drawn, cv2.IMREAD_GRAYSCALE)
    if a is None or b is None:
        return None
    s = min(1.0, SIDE / max(a.shape))
    small = cv2.resize(a, (max(1, round(a.shape[1] * s)), max(1, round(a.shape[0] * s))), interpolation=cv2.INTER_AREA)
    return compare.measure(np.asarray(small, dtype=np.uint8), np.asarray(b, dtype=np.uint8), dpi * s)


def faults(kind: Mapping[str, Any] | None, vector: Mapping[str, Any] | None) -> list[str]:
    """Why a picture is one to look at, in words: a line-art picture with no drawing yet, or a drawing that does not agree with it."""
    if kind is None or not kind.get("line_art"):
        return []
    if vector is None:
        return ["line art not redrawn yet"]
    m = cast("Mapping[str, Any]", vector.get("match") or {})
    ink = m.get("ink")
    if isinstance(ink, int | float) and ink < INK:
        return [f"the drawing's ink agrees only {round(100 * ink)}%"]
    return []


def record(f: Figure, p: Page) -> dict[str, Any]:
    """A picture as the Pictures screen lists it."""
    kind = kind_of(p.book_id, f.id)
    vector = vector_of(p.book_id, f.id)
    why = faults(kind, vector)
    return {
        "figure_id": f.id,
        "page_id": p.id,
        "position": p.position,
        "label": p.label,
        "caption": f.caption,
        "w": f.w,
        "h": f.h,
        "cut": os.path.isfile(files.figure_png(p.book_id, f.id)),
        "kind": kind,
        "vector": vector,
        "look": bool(why),
        "why": why,
    }


def figures_of(book_id: int, pages: tuple[int, ...] | None = None) -> list[tuple[Figure, Page, int]]:
    """The book's pictures (with their page and its scan's dpi) in reading order, on `pages` when given, skipped pages left out."""
    with store.session() as s:
        dpi = {i: d or 300 for i, d in s.execute(select(Scan.id, Scan.dpi).where(Scan.book_id == book_id)).all()}
        q = (
            select(Figure, Page)
            .join(Page, Figure.page_id == Page.id)
            .where(Page.book_id == book_id, Page.kind != "skip")
            .order_by(Page.position, Figure.y, Figure.x)
        )
        if pages is not None:
            q = q.where(Page.id.in_(pages))
        rows = [(f, p) for f, p in s.execute(q).all()]
    return [(f, p, dpi.get(p.scan_id, 300)) for f, p in rows]


def book_records(book_id: int) -> list[dict[str, Any]]:
    return [record(f, p) for f, p, _ in figures_of(book_id)]
