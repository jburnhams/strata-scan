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

A picture of type (kind `text`: display type, an advert, lines of a page that the read cut as a picture) is not redrawn: its text is set
in type with the rest of its page by the rebuild (pipeline.set_in_type: its lines are set and the picture is not pasted over them, which
had doubled them; Jonathan, 2026-11-29: "where we have kind text, then we should use the existing font matching instead of vectors"). Its
angle is measured against its page's own lines (`text_angle`): within SKEW it is the scan's skew and is set level; further off it was printed
at an angle (word art), which the renderer cannot set yet, so it is kept as a picture and listed to look at.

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
TEXT_KINDS = frozenset(
    {"text"}
)  # image-kind's kinds that are type: set in type with their page (font-match), never redrawn as an SVG
SKEW = 2.0  # degrees: text this close to its page's own lines is the scan's skew, set level; further off it is set so (word art)
ANGLE_SIDE = 600  # long side the angle is measured at: lines of display type are still tens of pixels tall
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
    try:
        if not compare.newer(path, *sources):
            return None
    except OSError:  # a source gone (a drawing's SVG removed): what was kept is stale, to be made again (Codex on #29)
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


def text_angle(gray: np.ndarray) -> float:
    """The angle in degrees (counter-clockwise positive, as cv2 turns) that brings a picture's lines of ink level: the turn whose rows of ink
    are most unequal (a projection profile, Postl's method), searched to a quarter of a degree within 30 degrees. 0 for a picture with no ink."""
    a = np.asarray(gray, dtype=np.uint8)
    s = min(1.0, ANGLE_SIDE / max(a.shape))
    a = np.asarray(
        cv2.resize(a, (max(1, round(a.shape[1] * s)), max(1, round(a.shape[0] * s))), interpolation=cv2.INTER_AREA)
    )
    t, _ = cv2.threshold(a, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    ink = (a <= t).astype(
        np.float32
    )  # with <, a picture of pure black and white (its threshold the ink's own value) had no ink
    if ink.sum() == 0:
        return 0.0
    h, w = ink.shape
    big = max(h, w)  # turned on a canvas big enough that no corner of the ink is cut off
    pad = np.zeros((2 * big, 2 * big), np.float32)
    pad[big - h // 2 : big - h // 2 + h, big - w // 2 : big - w // 2 + w] = ink

    def spread(deg: float) -> float:
        m = cv2.getRotationMatrix2D((float(big), float(big)), deg, 1.0)
        turned = np.asarray(cv2.warpAffine(pad, m, (2 * big, 2 * big)), dtype=np.float32)
        return float(np.var(turned.sum(axis=1)))

    best = max(np.arange(-30.0, 30.01, 1.0), key=spread)
    best = max(np.arange(best - 1.0, best + 1.01, 0.25), key=spread)
    return round(float(best), 2)


def angle_of(book_id: int, figure_id: int, page_png: str) -> float | None:
    """A text picture's angle against its page's lines (`text_angle` of each), or None when either picture cannot be read."""
    fig = cv2.imread(files.figure_png(book_id, figure_id), cv2.IMREAD_GRAYSCALE)
    page = cv2.imread(page_png, cv2.IMREAD_GRAYSCALE)
    if fig is None or page is None:
        return None
    return round(text_angle(fig) - text_angle(page), 2)


def is_type(kind: Mapping[str, Any] | None) -> bool:
    """Whether the picture is type to set with its page: a text kind not printed at an angle (an angle not yet measured counts as level)."""
    if kind is None or kind.get("kind") not in TEXT_KINDS:
        return False
    angle = kind.get("angle")
    return not isinstance(angle, int | float) or abs(angle) <= SKEW


def drop_drawing(book_id: int, figure_id: int) -> None:
    """A drawing made before the picture was known to be type: removed, so it is neither shown nor kept."""
    files.remove(svg_file(book_id, figure_id), drawn_file(book_id, figure_id), vector_file(book_id, figure_id))


def kind_call(book_id: int, figure_id: int) -> Call:
    return ("image-kind", {"image": files.figure_png(book_id, figure_id)}, None)


def vector_call(book_id: int, figure_id: int) -> Call:
    return ("vectorise", {"image": files.figure_png(book_id, figure_id), "out": svg_file(book_id, figure_id)}, None)


def keep_kind(book_id: int, figure_id: int, answer: Mapping[str, Any], page_png: str | None = None) -> dict[str, Any]:
    """The image-kind answer kept beside the picture, with a text picture's angle against its page (`angle_of`, when its page's picture,
    `page_png`, is given). A kind the app does not know is still kept: the screen shows it as given."""
    if not isinstance(answer.get("kind"), str):
        raise ValueError(f"image-kind gave no kind: {dict(answer)!r}")
    rec = {
        "kind": answer["kind"],
        "group": str(answer.get("group") or "other"),
        "line_art": bool(answer.get("line_art")),
        "colour": bool(answer.get("colour")),
        "why": answer.get("why") if isinstance(answer.get("why"), str) else None,
        "model": answer.get("model") if isinstance(answer.get("model"), str) else None,
        "angle": angle_of(book_id, figure_id, page_png) if page_png and answer["kind"] in TEXT_KINDS else None,
    }
    _write(kind_file(book_id, figure_id), rec)
    if rec["kind"] in TEXT_KINDS:
        drop_drawing(book_id, figure_id)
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
    """Why a picture is one to look at, in words: a line-art picture with no drawing yet, a drawing that does not agree with it, or type
    printed at an angle, kept as a picture until type can be set so."""
    if kind is not None and kind.get("kind") in TEXT_KINDS:
        angle = kind.get("angle")
        if is_type(kind) or not isinstance(angle, int | float):
            return []
        return [f"type printed at {abs(round(angle))}°, kept as a picture until type can be set at an angle"]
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
    typed = is_type(kind)
    vector = None if kind is not None and kind.get("kind") in TEXT_KINDS else vector_of(p.book_id, f.id)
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
        "typed": typed,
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
