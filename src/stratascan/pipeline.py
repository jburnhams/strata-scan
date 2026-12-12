"""The work on a book, in stages, on one background thread of the server (`Runner`):

    import   the source becomes numbered scans (sources.py) and their previews
    detect   each scan's pages are found (geometry.find_pages), drawn (pages/<id>.png) and numbered in reading order
    read     each page is read by strata-models' `ocr` role (lines, words, a searchable PDF page), its pictures found (figures.py) and cut out,
             and its kind guessed (text, picture, blank, cover)
    pictures (only when asked) each picture's kind (strata-models' image-kind role) and, for line art, it redrawn as an SVG (vectorise),
             kept beside the picture (pictures.py), for the Pictures screen
    rebuild  (only when asked) each text page is set again in matching type (layout.rebuild_page) and checked (gate.check_page): a page that
             fails is tried by other routes and, failing those, kept as set and listed to look at; each picture page is its pictures cut
             onto clean paper
    export   the book's files are written (export.py)

A stage works on the whole book or on some pages (`pages`: after a person moves a crop, only that page is drawn and read again). Hand work
is kept: detect leaves a scan alone if a person set any of its pages, read keeps a corrected text and hand-drawn pictures. One book stage
runs at a time, so two requests never write the same files; inside a stage, pages are done `settings.workers` at once (OCR waits on the
strata-models service, the pixel work in OpenCV releases the GIL). A stage's calls to the cloud models are queued ahead in bulk (ahead.py:
20 or more go through strata-models' batch API at half the price, answered within a day): `read` does every page's OCR first, then queues
their corrections and layouts; `rebuild` queues every page's line texts and second reading before it sets the first. Progress is the book's `stage`, `done` and `total`, which the web app
polls; a failure is the book's `error` and the failing page's `error`, in words, and the stage carries on with the other pages.

After the OCR, a text page is read by Tesseract again from a cleaned picture (`reread`: the eval ocr-hard's `adaptive`) and that text is
corrected against the page by a vision-language model (`settings.correct_model`, `correct`): the words change, the first reading's lines and
boxes stay, and the result keeps both texts (`ocr["corrected"]`). Its layout is read too (`settings.layout_model`, `layout.read_layout`:
`ocr["layout"]`), which the Markdown and the rebuild follow. A failed or implausible correction
(far shorter or longer than what it corrected) leaves Tesseract's text, and the page says so in `ocr["corrected"]["error"]`.

The OCR and correction functions are parameters (`Runner(ocr=..., correct=...)`) only so the strata-models service can be stood in for: by
default they are the client."""

import hashlib
import json
import logging
import os
import threading
from collections import Counter, deque
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from typing import Any, cast

import cv2
import numpy as np
from sqlalchemy import delete, func, select, update
from strata_python import photo_meta
from strata_python import scan as scanlib
from strata_python.clients import models as sm

from stratascan import (
    ahead,
    enhance,
    export,
    figures,
    files,
    gate,
    geometry,
    handwriting,
    kept,
    layout,
    marks,
    orient,
    pictures,
    qc,
    rows,
    settings,
    sources,
    store,
)
from stratascan.db.models import Book, Figure, Page, Scan

log = logging.getLogger("stratascan")
APP = "strata-scan"
PHOTO_MODES = ("photos", "camera")
STAGES = ("import", "detect", "read", "export")  # a whole book
ALL_STAGES = (
    "import",
    "detect",
    "read",
    "rebuild",
    "pictures",
    "enhance",
    "export",
)  # with the ones only done when asked (rebuild: minutes and cents a page; pictures: a model call a picture; enhance: period-faithful photo enhance)
# (page png, pdf to write, languages, the scan's dpi) -> the ocr role's answer. The dpi matters twice: Tesseract sizes type by it, and the
# PDF page it writes is the picture's pixels at that dpi (without it a 500 dpi page came out as a 1 m tall PDF page).
OcrFn = Callable[[str, str, str, int], dict[str, Any]]


def models_ocr(path: str, pdf: str, lang: str, dpi: int) -> dict[str, Any]:
    try:
        return dict(sm.run("ocr", {"path": path, "pdf": pdf, "lang": lang, "dpi": dpi}, app=APP))
    except sm.Unavailable as e:
        raise StageError(f"strata-models is not running ({e}); start it, then read the pages again") from e
    except sm.JobFailed as e:
        raise StageError(f"strata-models could not read the page: {e}") from e


# (page png, languages, dpi) -> the ocr role's answer for the page cleaned first. Only its text is used: it is the one corrected (ocr-hard,
# 2026-11-24: Tesseract on the adaptively thresholded page, then Haiku, 0.27 % of characters wrong on ten hard pages; plain Tesseract then
# Haiku 0.88 %, then qwen3.5-9b 3.7 %, alone 23 %).
RereadFn = Callable[[str, str, int], dict[str, Any]]
CLEAN = "adaptive"


def models_reread(path: str, lang: str, dpi: int) -> dict[str, Any]:
    try:
        return dict(sm.run("ocr", {"path": path, "lang": lang, "dpi": dpi, "clean": CLEAN}, app=APP))
    except (sm.Unavailable, sm.JobFailed) as e:
        raise StageError(f"strata-models could not read the cleaned page: {e}") from e


# (page png, Tesseract's text, model) -> the corrected text. The preset is strata-models' ocr-correct-v2, the one its ocr-hard eval measured.
CorrectFn = Callable[[str, str, str], str]


def correct_params(path: str, text: str, model: str) -> dict[str, Any]:
    params: dict[str, Any] = {"image": path, "prompt": text, "system_preset": "ocr-correct-v2", "max_tokens": 4096}
    if not model.endswith("-api"):  # the local models; a cloud model runs as the eval ran it
        params["temperature"] = 0.0
    return params


def models_correct(path: str, text: str, model: str) -> str:
    try:
        r = sm.run("vision-language", correct_params(path, text, model), app=APP, model=model)
    except sm.Unavailable as e:
        raise StageError(f"strata-models is not running ({e})") from e
    except sm.JobFailed as e:
        raise StageError(f"strata-models could not correct the page: {e}") from e
    return str(r.get("text") or "")


def plausible(before: str, after: str) -> bool:
    """Is a correction a correction? It fixes letters and words, so its length stays near the text's: far shorter means it stopped or left
    lines out, far longer that it added words or described the page."""
    a, b = len(before.strip()), len(after.strip())
    return b > 0 and 0.7 * a <= b <= 1.3 * a + 20


READER = "doctr-haiku-fix"  # the last route's reader: docTR's word boxes, Claude Haiku's text (strata-models, eval ocr-lines)
READABLE = 60  # OCR confidence (0-100) over which a page is text, never a picture or a pattern; a marbled endpaper's letters were 40
SHORTLIST = (
    5  # faces in a book's shortlist: the most named by its sample's answers (thirteen made each word a face of its own)
)
SAMPLE = 6  # text pages of a book, spread through it, whose font shortlists together are the book's (book_faces)


class StageError(RuntimeError):
    """A failure to show the person, in words."""


@dataclass(frozen=True)
class Reading:
    """A page as the read stage's first pass leaves it: its OCR, what was found in it, and the text to correct (`prompt`, None when there
    is none to correct; `prompt_error` when the cleaned reading failed). Not the decoded image: the stage holds every page's reading
    until the bulk answers come, and a few hundred full-size scans would not fit in memory, so the second pass reads it again."""

    png: str
    r: dict[str, Any]
    boxes: list[tuple[int, int, int, int]]
    confs: list[float]
    sure: int
    kind: str
    prompt: str | None
    prompt_error: str | None


@dataclass(frozen=True)
class Task:
    book_id: int
    stages: tuple[str, ...]
    pages: tuple[int, ...] | None = None


def read_image(path: str) -> geometry.Image:
    img = cv2.imread(path, cv2.IMREAD_COLOR)
    if img is None:
        raise StageError(f"cannot read the picture {path}")
    return np.asarray(img, dtype=np.uint8)


def write_jpeg(path: str, img: geometry.Image, long_side: int) -> None:
    h, w = img.shape[:2]
    s = min(1.0, long_side / max(h, w))
    small = (
        cv2.resize(img, (max(1, round(w * s)), max(1, round(h * s))), interpolation=cv2.INTER_AREA) if s < 1 else img
    )
    cv2.imwrite(path, small, [cv2.IMWRITE_JPEG_QUALITY, 85])


class Runner:
    def __init__(
        self,
        ocr: OcrFn = models_ocr,
        correct: CorrectFn | None = models_correct,
        reread: RereadFn | None = models_reread,
        run_model: layout.RunFn | None = layout.models_run,
        osd: orient.OsdFn | None = orient.tesseract_osd,
        enhance_photo: Callable[..., dict[str, Any]] = enhance.enhance_photo,
        corners: enhance.CornersFn = enhance.models_corners,
        read_back: enhance.BackFn = enhance.models_read_back,
    ) -> None:
        self.ocr = ocr
        self.correct: CorrectFn | None = correct
        self.reread = reread
        self.run_model: layout.RunFn | None = run_model  # None: no layout (tests)
        self.osd: orient.OsdFn | None = osd
        self.enhance_photo = enhance_photo
        self.corners = corners
        self.read_back = read_back
        self._q: deque[Task] = deque()
        self._cv = threading.Condition()
        self._busy = False
        self._stop = False
        self._thread: threading.Thread | None = None
        self._paper: dict[int, float | None] = {}  # each book's paper colour (paper_hue), once per run of the server

    # -- the queue ---------------------------------------------------------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="stratascan-runner", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify_all()
        if self._thread is not None:
            self._thread.join(30)
            self._thread = None

    def submit(self, book_id: int, stages: Sequence[str], pages: Iterable[int] | None = None) -> None:
        bad = [s for s in stages if s not in ALL_STAGES]
        if bad:
            raise ValueError(f"no stage {bad[0]!r} (stages: {', '.join(ALL_STAGES)})")
        t = Task(book_id, tuple(stages), None if pages is None else tuple(pages))
        with store.session() as s:  # shows as waiting at once, before the thread picks it up
            s.execute(
                update(Book)
                .where(Book.id == book_id, Book.stage == "idle")
                .values(stage=t.stages[0], done=0, total=0, error=None)
            )
        with self._cv:
            self._q.append(t)
            self._cv.notify_all()

    def resume(self) -> None:
        """At start: books left mid-stage by a stop are queued again from the stage they were in."""
        with store.session() as s:
            left = list(s.execute(select(Book.id, Book.stage).where(Book.stage != "idle")).all())
        for book_id, stage in left:
            with self._cv:
                self._q.append(Task(book_id, resume_from(stage)))
                self._cv.notify_all()

    def idle(self) -> bool:
        with self._cv:
            return not self._q and not self._busy

    def wait_idle(self, timeout: float = 120) -> bool:
        """Block until nothing is queued or running (tests and the CLI)."""
        with self._cv:
            return self._cv.wait_for(lambda: not self._q and not self._busy, timeout)

    def _loop(self) -> None:
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self._stop or bool(self._q))
                if self._stop:
                    return
                task = self._q.popleft()
                self._busy = True
            try:
                self.run(task)
            except Exception:  # a bug in a stage must not kill the thread; the book shows the error
                log.exception("book %s: %s failed", task.book_id, task.stages)
            finally:
                with self._cv:
                    self._busy = False
                    self._cv.notify_all()

    # -- the stages --------------------------------------------------------------------------------------------------------------------

    def run(self, task: Task) -> None:
        """Run a task's stages in this thread, in order; stop at the first that fails as a whole. The book's error is cleared once, at the
        start: a stage that fails for some pages says so, and a later stage that succeeds (an export) must not hide it."""
        self._progress(task.book_id, error=None)
        scans = None
        if (
            task.pages is not None
        ):  # detect replaces a scan's pages with new ids, so the task follows the scans, not the page ids
            with store.session() as s:
                scans = set(s.scalars(select(Page.scan_id).where(Page.id.in_(task.pages))))
        for stage in task.stages:
            self._progress(task.book_id, stage=stage, done=0, total=0)
            pages = task.pages
            if scans is not None:
                with store.session() as s:
                    pages = tuple(s.scalars(select(Page.id).where(Page.scan_id.in_(scans)))) or task.pages
            try:
                getattr(self, f"stage_{stage}")(task.book_id, pages)
            except (StageError, sources.SourceError) as e:
                self._progress(task.book_id, stage="idle", error=str(e))
                return
            except Exception as e:
                self._progress(task.book_id, stage="idle", error=f"{stage} failed: {e}")
                raise
        with store.session() as s:
            s.execute(update(Book).where(Book.id == task.book_id).values(stage="idle"))

    def _progress(self, book_id: int, **values: object) -> None:
        with store.session() as s:
            s.execute(update(Book).where(Book.id == book_id).values(**values))

    def _each(
        self, book_id: int, items: list[Any], work: Callable[[Any], None], at_once: int | None = None
    ) -> list[str]:
        """`work` on every item, `settings.workers` (or `at_once`) at once, counting progress; the failures, in words."""
        errors: list[str] = []
        self._progress(book_id, done=0, total=len(items))
        done = 0
        with ThreadPoolExecutor(max_workers=at_once or settings.workers()) as pool:
            for err in pool.map(partial(_catch, work), items):
                done += 1
                if err:
                    errors.append(err)
                self._progress(book_id, done=done)
        return errors

    @contextmanager
    def queued_ahead(self, calls: list[ahead.Call], batch: bool | None = None) -> Generator[ahead.Ahead]:
        """While a stage runs: its planned cloud calls queued in bulk (ahead.py; 20 or more on a Claude model go through its batch API at
        half the price, or any number with `batch`) and answered from there when a page makes them; the stage can send more through what
        this yields. One stage runs at a time, so swapping the run functions is safe."""
        bulk = ahead.Ahead()
        if calls:
            bulk.send(calls, batch)
        run, correct = self.run_model, self.correct
        if run is not None:
            self.run_model = bulk.wrap(
                run, lambda role, e: layout.CallError(f"strata-models could not do it ({role}): {e}")
            )
        if correct is not None:
            plain = correct

            def at_once(role: str, params: dict[str, Any], model: str | None) -> dict[str, Any]:
                return {"text": plain(str(params["image"]), str(params["prompt"]), str(model))}

            answered = bulk.wrap(at_once, lambda role, e: StageError(f"strata-models could not correct the page: {e}"))

            def queued(png: str, text: str, model: str) -> str:
                return str(answered("vision-language", correct_params(png, text, model), model).get("text") or "")

            self.correct = queued
        try:
            yield bulk
        finally:
            self.run_model, self.correct = run, correct

    def read_calls(self, pages: list[Page], readings: dict[int, "Reading"]) -> list[ahead.Call]:
        """The read stage's cloud calls, known once every page has its OCR: each text page's correction and layout. Only when they are the
        client's own (a stand-in in a test is called as it is)."""
        calls: list[ahead.Call] = []
        fix, lay = settings.correct_model(), settings.layout_model()
        for p in pages:
            rd = readings[p.id]
            if self.correct is models_correct and fix is not None and rd.prompt:
                calls.append(("vision-language", correct_params(rd.png, rd.prompt, fix), fix))
            if (
                self.run_model is layout.models_run
                and lay is not None
                and rd.kind == "text"
                and clean_text(rd.r, rd.sure, rd.kind)
            ):
                try:
                    context = layout.numbered(rd.r, layout.models_run)
                except layout.LayoutError:
                    continue
                if context and (rd.boxes or not layout.plain_groups(context)):  # a plain page asks no layout model
                    calls.append(("vision-language", layout.layout_params(rd.png, context), lay))
        return calls

    def rebuild_calls(self, pages: list[Page]) -> list[ahead.Call]:
        """The rebuild stage's cloud calls, known before any page is set: each page's line texts put right and its second reading. A page
        whose plan fails is left to make its calls when it is set."""
        calls: list[ahead.Call] = []
        if self.run_model is not layout.models_run:
            return calls
        for p in pages:
            png = files.page_png(p.book_id, p.id)
            if p.text_edited or not os.path.isfile(png):
                continue
            try:
                _, ocr = self.tidied(p, png)
                if not (cast("dict[str, Any]", ocr.get("layout") or {})).get("groups"):
                    continue
                run = layout.models_run
                context = layout.numbered(layout.settled(ocr, p.ocr or {}, run), run)
            except (layout.LayoutError, StageError) as e:
                log.warning("page %s: its calls are not queued ahead: %s", p.id, e)
                continue
            calls.append(("vision-language", layout.text_params(png, context), layout.TEXT_MODEL))
            calls.append(("vision-language", layout.read_params(png), layout.TEXT_MODEL))
            if not p.text_edited:  # each picture of type's lines read from their own cut (type_readings)
                gray = cv2.imread(png, cv2.IMREAD_GRAYSCALE)
                found = self.typed_boxes(p, gray.shape if gray is not None else (0, 0))
                for path in dict.fromkeys(self.type_reads(p, png, context, found)):  # a shared crop asked once
                    if path is not None:
                        calls.append(("vision-language", layout.read_params(path), layout.TEXT_MODEL))
        return calls

    def stage_import(self, book_id: int, pages: tuple[int, ...] | None = None) -> None:
        with store.session() as s:
            book = s.get(Book, book_id)
            if book is None:
                return
            source = book.source
            s.execute(delete(Scan).where(Scan.book_id == book_id))
        files.remove_book(book_id)
        scans = sources.import_scans(
            source, book_id, settings.max_dpi(), lambda d, t: self._progress(book_id, done=d, total=t)
        )
        with store.session() as s:
            rows = [
                Scan(book_id=book_id, position=x.position, file=x.file, width=x.width, height=x.height, dpi=x.dpi)
                for x in scans
            ]
            s.add_all(rows)
            s.flush()
            made = [(r.id, r.file) for r in rows]
        self._each(
            book_id,
            made,
            lambda r: write_jpeg(
                files.preview(book_id, "scan", r[0]),
                read_image(os.path.join(files.book_dir(book_id), r[1])),
                files.PREVIEW,
            ),
        )

    def stage_detect(self, book_id: int, pages: tuple[int, ...] | None = None) -> None:
        with store.session() as s:
            book = s.get(Book, book_id)
            mode = book.mode if book else "printed"
            scans = list(s.scalars(select(Scan).where(Scan.book_id == book_id).order_by(Scan.position)))
            # a scan with any of a person's work on its pages is left alone: a cut, typed text or a drawn picture (re-detecting
            # would delete the pages, and the text and pictures with them)
            mine = (Page.hand | Page.text_edited) | Page.id.in_(select(Figure.page_id).where(Figure.hand))
            hand = set(s.scalars(select(Page.scan_id).where(Page.book_id == book_id, mine)))
            if pages is not None:  # only the scans of these pages
                wanted = set(s.scalars(select(Page.scan_id).where(Page.id.in_(pages))))
                scans = [x for x in scans if x.id in wanted]
        if not scans:
            raise StageError("the book has no scans: import it first")
        if mode == "photos":
            self._detect_photos(book_id, scans, hand, re_render_only=pages is not None)
            return
        if mode == "camera":
            self._detect_camera(book_id, scans, hand, re_render_only=pages is not None)
            return
        last = max(x.position for x in scans)

        guesses: dict[int, tuple[list[geometry.PageGuess], tuple[int, int]]] = {}
        osd_results: dict[int, tuple[int, float] | None] = {}

        def guess(scan: Scan) -> None:
            if scan.id in hand:
                return
            path = os.path.join(files.book_dir(book_id), scan.file)
            img = read_image(path)
            guesses[scan.id] = (geometry.find_pages(img), (img.shape[1], img.shape[0]))
            if self.osd is not None:
                osd_results[scan.id] = self.osd(path, scan.dpi or 300)

        errors = self._each(book_id, scans, guess)
        whole = geometry.unbedded(guesses)
        turns: dict[int, int] = {}
        unsure: list[Scan] = []
        for scan in scans:
            if scan.id not in guesses:
                continue
            res = osd_results.get(scan.id)
            if res is not None and res[1] >= orient.OSD_MIN_CONF:
                turns[scan.id] = res[0]
            elif self.osd is not None:
                unsure.append(scan)
        vlm_model = settings.orient_model()
        if mode == "handwritten" and unsure and self.run_model is not None and vlm_model is not None:
            # Tesseract OSD could not tell on a handwritten document (pure handwriting has no printed text for OSD): fall back to a VLM
            # on the scan preview. Printed books skip this so blank pages, covers and engravings do not make unnecessary VLM calls.
            preview_of: dict[int, str] = {}
            for scan in unsure:
                prev = files.preview(book_id, "scan", scan.id)
                preview_of[scan.id] = prev if os.path.isfile(prev) else os.path.join(files.book_dir(book_id), scan.file)
            orient_calls: list[ahead.Call] = (
                [
                    ("vision-language", orient.vlm_orient_params(preview_of[scan.id], vlm_model), vlm_model)
                    for scan in unsure
                ]
                if self.run_model is layout.models_run
                else []
            )
            with self.queued_ahead(orient_calls):
                orient_run = self.run_model

                def ask_orient(scan: Scan) -> None:
                    if orient_run is None:
                        return
                    turn = orient.vlm_orient(preview_of[scan.id], orient_run, vlm_model)
                    if turn is not None:
                        turns[scan.id] = turn

                self._each(book_id, unsure, ask_orient)

        def detect(scan: Scan) -> None:
            if scan.id not in guesses:
                return
            found, size = guesses[scan.id]
            if scan.id in whole:
                # a book scanned without a bed round its pages (each scan already the page): a page found much smaller than its scan is a
                # light patch of a full-page plate, not the page (Jonathan's third book: five plates cut to strips of margin)
                img = read_image(os.path.join(files.book_dir(book_id), scan.file))
                found = [geometry.whole_page(img)]
            turn = turns.get(scan.id, 0)
            if turn:
                found = [geometry.rotate_guess(g, size, turn) for g in found]
                if turn == 180 and len(found) == 2:
                    # an upside-down spread swaps left and right pages when turned right-side up
                    found = [
                        geometry.PageGuess(found[1].angle, found[1].crop, found[1].confidence, "left"),
                        geometry.PageGuess(found[0].angle, found[0].crop, found[0].confidence, "right"),
                    ]
            with store.session() as s:
                old = list(s.scalars(select(Page.id).where(Page.scan_id == scan.id)))
                s.execute(delete(Page).where(Page.scan_id == scan.id))
                for pid in old:
                    files.remove(
                        files.page_png(book_id, pid),
                        files.preview(book_id, "page", pid),
                        files.preview(book_id, "thumb", pid),
                        files.ocr_pdf(book_id, pid),
                        files.rebuilt_pdf(book_id, pid),
                    )
                for i, g in enumerate(found):
                    cover = g.confidence <= 0.2 and (scan.position <= 2 or scan.position >= last - 1)
                    x, y, w, h = g.crop
                    s.add(
                        Page(
                            book_id=book_id,
                            scan_id=scan.id,
                            position=scan.position * 10 + i,
                            side=g.side,
                            angle=g.angle,
                            crop_x=x,
                            crop_y=y,
                            crop_w=w,
                            crop_h=h,
                            confidence=g.confidence,
                            kind="cover" if cover else "text",
                        )
                    )

        errors += self._each(book_id, scans, detect)
        renumber(book_id)
        with store.session() as s:
            q = select(Page).where(Page.book_id == book_id, Page.rendered.is_(False))
            todo = list(s.scalars(q))
        errors += self._each(book_id, todo, lambda p: render(p))
        if errors:
            self._progress(book_id, error=f"{len(errors)} scan(s) failed: {errors[0]}")

    def _detect_photos(self, book_id: int, scans: list[Scan], hand: set[int], *, re_render_only: bool = False) -> None:
        """Crop full-bed photo scans, pair duplicate rotated passes visually (preserving front/back adjacency), merge with
        streak & dust/hair masking, orient upright via strata-models' vision-language role, and render clean raw PNGs."""
        if re_render_only:
            with store.session() as s:
                scan_ids = [sc.id for sc in scans]
                todo = list(s.scalars(select(Page).where(Page.book_id == book_id, Page.scan_id.in_(scan_ids))))
            errors = self._each(book_id, todo, lambda p: render(p))
            if errors:
                self._progress(book_id, error=f"{len(errors)} photo(s) failed: {errors[0]}")
            return

        # Protect secondary scans paired with any manually edited photo page
        protected = set(hand)
        if protected:
            with store.session() as s:
                for p in s.scalars(select(Page).where(Page.book_id == book_id, Page.scan_id.in_(protected))):
                    paired_id = (p.ocr or {}).get("paired_scan_id")
                    if isinstance(paired_id, int):
                        protected.add(paired_id)

        active = [sc for sc in scans if sc.id not in protected]
        if not active:
            return

        crops: dict[int, scanlib.PhotoCrop] = {}

        def crop_one(sc: Scan) -> None:
            path = os.path.join(files.book_dir(book_id), sc.file)
            crops[sc.id] = scanlib.crop_scanned_photo(read_image(path))

        errors = self._each(book_id, active, crop_one)
        cropped_scans = [sc for sc in active if sc.id in crops]
        if not cropped_scans:
            if errors:
                self._progress(book_id, error=f"{len(errors)} scan(s) failed: {errors[0]}")
            return

        pairs = scanlib.pair_rotated_scans([crops[sc.id].image for sc in cropped_scans])
        merged_by_idx: dict[int, tuple[geometry.Image, dict[str, Any]]] = {}

        def merge_one(idx_pair: tuple[int, scanlib.ScanPair]) -> None:
            idx, pair = idx_pair
            primary = cropped_scans[pair.primary]
            ca = crops[primary.id]
            if pair.secondary is not None:
                secondary = cropped_scans[pair.secondary]
                cb = crops[secondary.id]
                res = scanlib.align_and_merge_scans(
                    ca.image, ca.streak_mask, cb.image, cb.streak_mask, affine=pair.affine
                )
                meta: dict[str, Any] = {
                    "mode": "photos",
                    "paired_scan_id": secondary.id,
                    "inliers": pair.inliers,
                    "inpainted_pixels": res.inpainted_pixels,
                    "outlier_pixels_a": res.outlier_pixels_a,
                    "outlier_pixels_b": res.outlier_pixels_b,
                    "ecc_correlation": res.ecc_correlation,
                }
                merged_by_idx[idx] = (res.image, meta)
            else:
                repaired = scanlib.remove_streaks(ca.image, ca.streaks)
                merged_by_idx[idx] = (
                    repaired,
                    {"mode": "photos", "paired_scan_id": None, "inliers": 0},
                )

        errors += self._each(book_id, list(enumerate(pairs)), merge_one)
        crops.clear()  # release full-resolution raw crops before DB/orient/render

        # Only delete and replace pages for scans that succeeded, preserving existing pages on failure
        replaced_scan_ids: set[int] = set()
        for idx, pair in enumerate(pairs):
            if idx not in merged_by_idx:
                continue
            replaced_scan_ids.add(cropped_scans[pair.primary].id)
            if pair.secondary is not None:
                replaced_scan_ids.add(cropped_scans[pair.secondary].id)

        created_ids: list[int] = []
        with store.session() as s:
            if replaced_scan_ids:
                old = list(
                    s.scalars(select(Page.id).where(Page.book_id == book_id, Page.scan_id.in_(replaced_scan_ids)))
                )
                s.execute(delete(Page).where(Page.book_id == book_id, Page.scan_id.in_(replaced_scan_ids)))
                for pid in old:
                    files.remove(
                        files.page_png(book_id, pid),
                        files.merged_png(book_id, pid),
                        files.enhanced_png(book_id, pid),
                        files.preview(book_id, "page", pid),
                        files.preview(book_id, "thumb", pid),
                        files.ocr_pdf(book_id, pid),
                        files.rebuilt_pdf(book_id, pid),
                    )
            for idx, pair in enumerate(pairs):
                if idx not in merged_by_idx:
                    continue
                img, meta = merged_by_idx.pop(idx)
                primary = cropped_scans[pair.primary]
                h, w = int(img.shape[0]), int(img.shape[1])
                p = Page(
                    book_id=book_id,
                    scan_id=primary.id,
                    position=primary.position,
                    side="single",
                    angle=0.0,
                    crop_x=0,
                    crop_y=0,
                    crop_w=w,
                    crop_h=h,
                    confidence=0.95 if pair.secondary is not None else 0.8,
                    kind="picture",
                    ocr=meta,
                )
                s.add(p)
                s.flush()
                cv2.imwrite(files.merged_png(book_id, p.id), img)
                write_jpeg(files.preview(book_id, "page", p.id), img, files.PREVIEW)
                created_ids.append(p.id)

        renumber(book_id)
        self._orient_and_render_photos(book_id, created_ids, errors)

    def _detect_camera(self, book_id: int, scans: list[Scan], hand: set[int], *, re_render_only: bool = False) -> None:
        """Phone/camera pictures of physical prints (`mode='camera'`): locate print corners via `photo-corners-v1`,
        perspective-rectify + LSD-snap via `strata_python.scan.rectify_photo_quad`, orient upright, and render."""
        if re_render_only:
            with store.session() as s:
                todo = list(s.scalars(select(Page).where(Page.book_id == book_id, Page.rendered.is_(False))))
            errors = self._each(book_id, todo, lambda p: render(p))
            if errors:
                self._progress(book_id, error=f"{len(errors)} photo(s) failed: {errors[0]}")
            return

        # Protect secondary scans paired with any manually edited photo page
        protected = set(hand)
        if protected:
            with store.session() as s:
                for p in s.scalars(select(Page).where(Page.book_id == book_id, Page.scan_id.in_(protected))):
                    paired_id = (p.ocr or {}).get("paired_scan_id")
                    if isinstance(paired_id, int):
                        protected.add(paired_id)

        active = [sc for sc in scans if sc.id not in protected]
        if not active:
            return
        corner_model = settings.orient_model() or "small"
        rectified: dict[int, tuple[geometry.Image, dict[str, Any]]] = {}

        def rectify_one(sc: Scan) -> None:
            src = os.path.join(files.book_dir(book_id), sc.file)
            img = read_image(src)
            corners_norm = self.corners(src, corner_model)
            res = scanlib.rectify_photo_quad(img, corners_norm)
            conf = float(getattr(res, "confidence", 0.9))
            used_model = corner_model
            if conf < 0.75:
                fallback_model = "medium" if corner_model == "small" else "small"
                try:
                    retry_norm = self.corners(src, fallback_model)
                    res_retry = scanlib.rectify_photo_quad(img, retry_norm)
                    if float(getattr(res_retry, "confidence", 0.0)) > conf:
                        res = res_retry
                        conf = float(getattr(res_retry, "confidence", conf))
                        used_model = fallback_model
                except Exception:
                    log.warning("camera corner fallback (%s) failed for scan %d", fallback_model, sc.id, exc_info=True)
            rectified[sc.id] = (
                res.image,
                {
                    "mode": "camera",
                    "corners": [list(c) for c in res.corners],
                    "snapped_sides": list(res.snapped_sides),
                    "confidence": round(conf, 3),
                    "corner_model": used_model,
                },
            )

        errors = self._each(book_id, active, rectify_one)
        created_ids: list[int] = []
        succeeded_ids = list(rectified)
        with store.session() as s:
            if succeeded_ids:
                old = list(s.scalars(select(Page.id).where(Page.book_id == book_id, Page.scan_id.in_(succeeded_ids))))
                s.execute(delete(Page).where(Page.book_id == book_id, Page.scan_id.in_(succeeded_ids)))
                for pid in old:
                    files.remove(
                        files.page_png(book_id, pid),
                        files.merged_png(book_id, pid),
                        files.enhanced_png(book_id, pid),
                        files.preview(book_id, "page", pid),
                        files.preview(book_id, "thumb", pid),
                    )
            for sc in active:
                if sc.id not in rectified:
                    continue
                img, meta = rectified.pop(sc.id)
                h, w = int(img.shape[0]), int(img.shape[1])
                p = Page(
                    book_id=book_id,
                    scan_id=sc.id,
                    position=sc.position,
                    side="single",
                    angle=0.0,
                    crop_x=0,
                    crop_y=0,
                    crop_w=w,
                    crop_h=h,
                    confidence=float(meta.get("confidence", 0.9)),
                    kind="picture",
                    ocr=meta,
                )
                s.add(p)
                s.flush()
                cv2.imwrite(files.merged_png(book_id, p.id), img)
                write_jpeg(files.preview(book_id, "page", p.id), img, files.PREVIEW)
                created_ids.append(p.id)

        renumber(book_id)
        self._orient_and_render_photos(book_id, created_ids, errors)

    def _orient_and_render_photos(self, book_id: int, created_ids: list[int], errors: list[str]) -> None:
        vlm_model = settings.orient_model()
        if created_ids and self.run_model is not None and vlm_model is not None:
            orient_calls: list[ahead.Call] = (
                [
                    (
                        "vision-language",
                        orient.vlm_orient_params(
                            files.preview(book_id, "page", pid), vlm_model, prompt=orient.PHOTO_VLM_PROMPT
                        ),
                        vlm_model,
                    )
                    for pid in created_ids
                ]
                if self.run_model is layout.models_run
                else []
            )
            turns: dict[int, int] = {}
            with self.queued_ahead(orient_calls):
                orient_run = self.run_model

                def ask_photo_orient(pid: int) -> None:
                    if orient_run is None:
                        return
                    turn = orient.vlm_orient(
                        files.preview(book_id, "page", pid), orient_run, vlm_model, prompt=orient.PHOTO_VLM_PROMPT
                    )
                    if turn is not None:
                        turns[pid] = turn

                self._each(book_id, created_ids, ask_photo_orient)

            if turns:
                with store.session() as s:
                    for pid, turn in turns.items():
                        if not turn:
                            continue
                        p = s.get(Page, pid)
                        if p is None:
                            continue
                        nw, nh = geometry.rotated_size(p.crop_w, p.crop_h, float(turn))
                        p.angle = float(turn)
                        p.crop_x = 0
                        p.crop_y = 0
                        p.crop_w = nw
                        p.crop_h = nh

        with store.session() as s:
            todo = list(s.scalars(select(Page).where(Page.book_id == book_id, Page.rendered.is_(False))))
        errors += self._each(book_id, todo, lambda p: render(p))
        if errors:
            self._progress(book_id, error=f"{len(errors)} photo(s) failed: {errors[0]}")

    def stage_read(self, book_id: int, pages: tuple[int, ...] | None = None) -> None:
        with store.session() as s:
            book = s.get(Book, book_id)
            lang = book.lang if book else "eng"
            mode = book.mode if book else "printed"
            q = select(Page).where(Page.book_id == book_id).order_by(Page.position)
            if pages is not None:
                q = q.where(Page.id.in_(pages))
            todo = list(s.scalars(q))
        if not todo:
            raise StageError("the book has no pages: find them first")
        if mode in PHOTO_MODES:
            unrendered = [p for p in todo if not p.rendered]
            if unrendered:
                errors = self._each(book_id, unrendered, lambda p: render(p))
                if errors:
                    self._progress(book_id, error=f"{len(errors)} photo(s) failed: {errors[0]}")
            return
        if mode == "handwritten":
            self._read_handwritten(book_id, todo)
            return
        # two passes: the OCR of every page, then its cloud calls (correction, layout) queued in bulk and each page finished as they come
        readings: dict[int, Reading] = {}

        def first(p: Page) -> None:
            readings[p.id] = self.first_read(p, lang)

        errors = self._each(book_id, todo, first)
        read = [p for p in todo if p.id in readings]
        with self.queued_ahead(self.read_calls(read, readings)):
            errors += self._each(book_id, read, lambda p: self.finish_read(p, readings.pop(p.id)))
        if errors:
            self._progress(book_id, error=f"{len(errors)} of {len(todo)} pages could not be read: {errors[0]}")

    def _read_handwritten(self, book_id: int, todo: list[Page]) -> None:
        """Read handwritten or mixed (printed + handwritten / form) pages directly with a vision-language model on strata-models: no
        Tesseract OCR, no figure cutouts (which would mistake handwriting for engravings) and no book running-head stripping."""
        model = settings.handwriting_model()
        if model is None:
            raise StageError("handwriting reading is off: set the `handwriting` setting to a vision-language model")
        if self.run_model is None:
            raise StageError("handwriting reading needs strata-models' vision-language role")

        def ensure_rendered(p: Page) -> None:
            if not p.rendered or not os.path.isfile(files.page_png(p.book_id, p.id)):
                render(p)

        errors = self._each(book_id, todo, ensure_rendered)
        ready = [p for p in todo if os.path.isfile(files.page_png(p.book_id, p.id))]
        calls: list[ahead.Call] = (
            [
                ("vision-language", handwriting.transcribe_params(files.page_png(p.book_id, p.id), model), model)
                for p in ready
            ]
            if self.run_model is layout.models_run
            else []
        )
        with self.queued_ahead(calls):
            read_run = self.run_model

            def read_one(p: Page) -> None:
                if read_run is None:
                    return
                png = files.page_png(p.book_id, p.id)
                try:
                    text = handwriting.transcribe(png, read_run, model)
                except layout.CallError as e:
                    with store.session() as s:
                        s.execute(update(Page).where(Page.id == p.id).values(error=str(e)))
                    raise StageError(str(e)) from e
                img = read_image(png)
                rec = handwriting.ocr_record(text, model, img.shape[1], img.shape[0])
                files.remove(files.ocr_pdf(p.book_id, p.id), files.rebuilt_pdf(p.book_id, p.id))
                with store.session() as s:
                    row = s.get(Page, p.id)
                    if row is None:
                        return
                    if row.ocr is None and row.kind == "text":
                        row.kind = "text" if text.strip() else "blank"
                    row.ocr, row.ocr_model, row.ocr_conf, row.error = rec, model, None, None
                    if not row.text_edited:
                        row.text = text

            errors += self._each(book_id, ready, read_one)
        if errors:
            self._progress(book_id, error=f"{len(errors)} of {len(todo)} pages could not be read: {errors[0]}")

    def read_page(self, page: Page, lang: str) -> None:
        """Read one page: its OCR, then its correction and layout (the stage does every page's first, then queues their cloud calls)."""
        self.finish_read(page, self.first_read(page, lang))

    def first_read(self, page: Page, lang: str) -> Reading:
        if not page.rendered or not os.path.isfile(files.page_png(page.book_id, page.id)):
            render(page)
        png = files.page_png(page.book_id, page.id)
        try:
            r = self.ocr(png, files.ocr_pdf(page.book_id, page.id), lang, scan_dpi(page))
        except StageError as e:
            with store.session() as s:
                s.execute(update(Page).where(Page.id == page.id).values(error=str(e)))
            raise
        img = read_image(png)
        words = [
            ((int(w["box"][0]), int(w["box"][1]), int(w["box"][2]), int(w["box"][3])), float(w["conf"]))
            for ln in r.get("lines", [])
            for w in ln.get("words", [])
        ]
        boxes = [figures.pad_box(b, img.shape[1], img.shape[0]) for b in figures.find_figures(img, words)]
        confs = [c for _, c in words]
        sure = sum(1 for c in confs if c >= figures.WORD_CONF)
        kind = page.kind
        if (
            page.ocr is None and kind == "text"
        ):  # the first read guesses the kind; a person's or an earlier read's stays
            area = sum(w * h for _, _, w, h in boxes) / float(img.shape[0] * img.shape[1])
            kind = "picture" if area > 0.3 and sure < 25 else "blank" if not boxes and sure < 3 else "text"
        prompt, why = self.correction_prompt(page, png, r, sure, kind, lang)
        return Reading(png, r, boxes, confs, sure, kind, prompt, why)

    def finish_read(self, page: Page, rd: Reading) -> None:
        png, boxes, confs, sure, kind = rd.png, rd.boxes, rd.confs, rd.sure, rd.kind
        r = dict(rd.r, corrected=self.correct_page(rd), layout=self.layout_page(page, png, rd.r, sure, kind, boxes))
        files.remove(files.rebuilt_pdf(page.book_id, page.id))  # set from the reading this one replaces
        with store.session() as s:
            p = s.get(Page, page.id)
            if p is None:
                return
            if p.ocr is None and p.kind == "text":  # as guessed above, unless a person set the kind meanwhile
                p.kind = kind
            p.ocr, p.ocr_model, p.error = r, str(r.get("model") or r.get("engine") or "ocr"), None
            p.ocr_conf = round(sum(confs) / len(confs), 1) if confs else None
            if not p.text_edited:
                fixed = r["corrected"]
                p.text = (
                    fixed["text"] if fixed and fixed.get("text") and p.kind == "text" else clean_text(r, sure, p.kind)
                )
            lines = (p.text or "").splitlines()
            if p.label is None and p.kind == "text" and lines and export.is_running_head(lines[0], len(lines)):
                p.label = export.page_number(lines[0])
            old = list(s.scalars(select(Figure).where(Figure.page_id == p.id, Figure.hand.is_(False))))
            for f in old:
                files.remove(files.figure_png(p.book_id, f.id))
                s.delete(f)
            if not any(f.hand for f in s.scalars(select(Figure).where(Figure.page_id == p.id))):
                for x, y, w, h in boxes:
                    s.add(Figure(page_id=p.id, x=x, y=y, w=w, h=h))
            s.flush()
            cut = [(f.id, f.x, f.y, f.w, f.h) for f in s.scalars(select(Figure).where(Figure.page_id == p.id))]
        if cut:  # the image is read again here, not kept from the first pass (see Reading)
            img = read_image(png)
            for fid, x, y, w, h in cut:
                cv2.imwrite(files.figure_png(page.book_id, fid), img[y : y + h, x : x + w])

    def correction_prompt(
        self, page: Page, png: str, r: dict[str, Any], sure: int, kind: str, lang: str
    ) -> tuple[str | None, str | None]:
        """(the text to correct, why there is none): (None, None) when there is no correction to do: correction off, a page a person typed, or
        one with no text or that is not a text page (a cover, a picture, a blank)."""
        model = settings.correct_model()
        text = clean_text(r, sure, kind)
        if self.correct is None or model is None or page.text_edited or kind != "text" or not text:
            return None, None
        try:
            return self.cleaned_text(png, lang, scan_dpi(page), kind, text), None
        except StageError as e:
            return None, str(e)

    def correct_page(self, rd: Reading) -> dict[str, Any] | None:
        """The correction of a page's OCR text, as {model, text, lines: the OCR lines it corrected} (or {model, error}), or None when there is
        none to do (`correction_prompt`)."""
        model = settings.correct_model()
        if model is None or self.correct is None or (rd.prompt is None and rd.prompt_error is None):
            return None
        if rd.prompt is None:
            log.warning("correction failed: %s", rd.prompt_error)
            return {"model": model, "error": rd.prompt_error}
        try:
            fixed = self.correct(rd.png, rd.prompt, model).strip()
        except StageError as e:
            log.warning("correction failed: %s", e)
            return {"model": model, "error": str(e)}
        if not plausible(rd.prompt, fixed):
            return {
                "model": model,
                "error": f"the correction was {len(fixed)} characters for {len(rd.prompt)}: kept the OCR text",
            }
        # the OCR lines it corrected, so the export can put each corrected line where its OCR line was (export.page_markdown)
        return {"model": model, "text": fixed, "lines": kept_lines(rd.r, rd.sure, rd.kind)}

    def cleaned_text(self, png: str, lang: str, dpi: int, kind: str, text: str) -> str:
        """The text to correct: Tesseract's reading of the cleaned page, unless there is none, or cleaning lost much of the page."""
        if self.reread is None:
            return text
        r = self.reread(png, lang, dpi)
        sure = sum(1 for ln in r.get("lines", []) for w in ln.get("words", []) if float(w["conf"]) >= figures.WORD_CONF)
        cleaned = clean_text(r, sure, kind)
        return cleaned if len(cleaned) >= 0.7 * len(text) else text

    def layout_page(
        self,
        page: Page,
        png: str,
        r: dict[str, Any],
        sure: int,
        kind: str,
        pictures: list[tuple[int, int, int, int]] | None = None,
    ) -> dict[str, Any] | None:
        """The page's layout (layout.read_layout), or {model, error}, or None when there is none to read: layout off, or not a text page. A
        page that failed here keeps its text: the Markdown falls back to Tesseract's blocks. A plain page with no pictures is laid out from
        its own lines (layout.plain_groups), with no model asked."""
        model = settings.layout_model()
        if self.run_model is None or model is None or kind != "text" or not clean_text(r, sure, kind):
            return None
        try:
            groups = None if pictures else layout.plain_groups(layout.numbered(r, self.run_model))
            return layout.read_layout(png, r, model, scan_dpi(page), self.run_model, groups)
        except layout.LayoutError as e:
            log.warning("page %s: layout failed: %s", page.id, e)
            # `call`: no answer came (the model was not reached, its job failed): asked again before the page is set (unread_layouts)
            return {"model": model, "error": str(e), "call": isinstance(e, layout.CallError)}

    def stage_rebuild(self, book_id: int, pages: tuple[int, ...] | None = None) -> None:
        with store.session() as s:
            book = s.get(Book, book_id)
            if book is not None and book.mode == "handwritten":
                raise StageError("handwritten documents are not set in type; export book.pdf directly")
            if book is not None and book.mode in PHOTO_MODES:
                raise StageError("scanned photos are not set in type; export photos directly")
            # every page but a skipped one: the only scans a finished book keeps are its pictures and patterns (Jonathan, 2026-11-26)
            q = select(Page).where(Page.book_id == book_id, Page.kind != "skip")
            if pages is not None:
                q = q.where(Page.id.in_(pages))
            todo = list(s.scalars(q.order_by(Page.position)))
        if pages is None:
            # a page already made as it would be made now is kept: its type fit cost minutes and its layout cents (Jonathan, 2026-11-26:
            # "we should be smart enough to not redo stuff"). Pages named are made again whatever they hold.
            scale = book_scale(book_id)
            todo = [p for p in todo if not made(p, scan_dpi(p, scale))]
            if not todo:
                return
        # the worst read first (stable, so reading order among equals): whoever looks while it runs sees the pages most likely to fail the gate
        todo.sort(key=lambda p: p.ocr_conf if p.ocr_conf is not None else 100.0)
        if not todo:
            raise StageError("the book has no pages to set again: find them first")
        # one at a time: a type fit is minutes of CPU and the heaviest job strata-models runs for this app (fourteen queued pages once ran the
        # service out of memory, 2026-11-24)
        # Every Claude call in bulk, in rounds (Jonathan, 2026-11-27: none sent one at a time): the book's font shortlist from a sample of its
        # pages; then each page's line fix and second reading while every page is set from its first (cheap) layout; then, for the pages that
        # failed, their layouts read again by the fallback model, and those pages set again. The type fits stay one at a time.
        todo, unread = self.unread_layouts(todo)
        self.sample_faces(book_id)
        deferred: list[Page] = []
        with self.queued_ahead(kept.unasked(book_id, self.rebuild_calls(todo)), batch=True) as bulk:
            # answers kept from earlier settings are given again, not asked again (kept.py); only what is new is queued, and kept
            inner = self.run_model
            self.run_model = kept.wrap(book_id, inner) if inner is not None else None
            try:
                errors = self._each(book_id, todo, partial(self.rebuild_one, deferred=deferred), at_once=1)
                if deferred:
                    again = self.relayout(deferred, bulk)
                    errors += self._each(book_id, again, self.rebuild_again, at_once=1)
            finally:
                self.run_model = inner
        if unread:
            errors.insert(
                0,
                f"{len(unread)} pages were not set, as their layout could not be read ({unread[0]}): set the book again to ask once more",
            )
        if errors:
            self._progress(
                book_id, error=f"{len(errors)} of {len(todo) + len(unread)} pages could not be set again: {errors[0]}"
            )

    def rebuild_one(self, page: Page, deferred: list[Page] | None = None) -> None:
        """Set one page (or make it as a picture page). `deferred`: where a page that fails from a first layout the fallback model could read
        better is put, to be laid out again in bulk with the others (`relayout`), instead of being tried by its other routes now."""
        if self.run_model is None:
            raise StageError("strata-models is not set up")
        png = files.page_png(page.book_id, page.id)
        if typeset(page) and not os.path.isfile(png):
            render(page)
        unsure = page.ocr_conf is None or page.ocr_conf < READABLE
        if not typeset(page) or (unsure and (marks.dark(png) or marks.lift(png, None).share > marks.PATTERN)):
            # a "text" page that is the book photographed, or marbled paper the OCR read letters in ("AAA", "ARAA", at 40 % sure): no type
            # to set. A page read surely is text, whatever its paper (the third book's orange flap, read at 95 %, was taken for a pattern)
            self.rebuild_picture(page)
            return
        out = files.rebuilt_pdf(page.book_id, page.id)
        files.remove(out + ".json")  # set in type now, not made as a picture page
        dpi = scan_dpi(page)
        gray, ocr = self.tidied(page, png)
        was = page.ocr or {}
        first = cast("dict[str, Any]", ocr.get("layout") or {})
        fallback = settings.layout_fallback()
        # a layout the fallback could better: one the cheaper model read, or none read at all (its answer was not one, or never came)
        betterable = fallback is not None and first.get("model") not in (fallback, layout.PLAIN)
        if not first.get("groups"):
            # its layout could not be read (the model's answer was not one): laid out from its own lines, as one block when not plain, so a
            # text page is still set in type
            try:
                context = layout.numbered(ocr, self.run_model)
                one = {"blocks": [{"lines": [n for n, _, _ in layout.numbered_lines(context)], "role": "body"}]}
                groups = layout.plain_groups(context) or one
                # its pictures, as the read found them or a person drew them: a layout model would have named them (review)
                groups = dict(groups, figures=self.figures_in_thousandths(page, gray.shape))
                ocr = dict(ocr, layout=layout.read_layout(png, ocr, layout.PLAIN, dpi, self.run_model, groups))
                was = ocr
            except layout.LayoutError as e:
                raise StageError(str(e)) from e
        plain = cast("dict[str, Any]", ocr.get("layout") or {}).get("model") == layout.PLAIN
        faces = self.book_faces(page.book_id)
        try:
            used = self.set_in_type(page, ocr, png, out, dpi, was, faces)
        except layout.LayoutError as e:
            files.remove(out)
            raise StageError(str(e)) from e
        again = self.second_reading(page, png)
        verdict = self.judge(page, ocr, png, out, dpi, again)
        fixed, also = 0, ()
        if not verdict.passed and betterable and deferred is not None and not page.text_edited:
            deferred.append(page)  # laid out again by the fallback model, in bulk with the others, then set again
        elif not verdict.passed and not page.text_edited:
            verdict, fixed, also = self.set_from_rows(page, ocr, gray, png, out, dpi, again, verdict)
            if not verdict.passed:
                verdict, also = self.set_from_reader(page, png, out, dpi, again, verdict, also)
        with store.session() as s:
            p = s.get(Page, page.id)
            if p is not None and p.ocr is not None:
                record = {
                    **verdict.record(),
                    "by": "text" if again is None else "both",
                    "lines_put_right": fixed,
                    "from_rows": list(also),
                }
                # a new dict: SQLAlchemy does not see a JSON column change in place. `type`: the font shortlist this page was set with
                kept = {"faces": used, "plain": plain, "asked": faces is None}
                p.ocr = dict(p.ocr, gate=dict(record, kind=page.kind, dpi=dpi), type=kept)

    def type_reads(self, page: Page, png: str, context: str, boxes: list[tuple[int, list[float]]]) -> list[str | None]:
        """For each picture of type, the picture of its lines cut whole from the page (`layout.type_crop`, written once to crops/; None where
        it holds no line): what the text model reads for it, the same file whether the call is planned (`rebuild_calls`) or made."""
        out: list[str | None] = []
        img = None
        crops = layout.type_crops(context, [b for _, b in boxes])
        for crop in crops:
            if crop is None:
                out.append(None)
                continue
            # named by its pixels: a crop of other lines (a retry from other boxes) or of a page drawn again is another file, so a reading
            # kept by its file's name (kept.py, the bulk calls) is never given to other lines (Codex on #36); pictures sharing a crop share
            # its file, read once
            img = read_image(png) if img is None else img
            h, w = img.shape[:2]
            pad = 0.004  # a hair round the lines: their boxes are tight to the ink
            x0, y0 = max(0, round((crop[0] / 1000 - pad) * w)), max(0, round((crop[1] / 1000 - pad) * h))
            x1, y1 = min(w, round((crop[2] / 1000 + pad) * w)), min(h, round((crop[3] / 1000 + pad) * h))
            cut = np.ascontiguousarray(img[y0:y1, x0:x1])
            digest = hashlib.sha256(cut.tobytes() + repr(cut.shape).encode()).hexdigest()[:16]
            path = files.path(page.book_id, "crops", f"type-{page.id}-{digest}.png")
            if not os.path.isfile(path):
                cv2.imwrite(path, cut)
            out.append(path)
        return out

    def type_readings(self, page: Page, png: str, context: str, boxes: list[tuple[int, list[float]]]) -> list[str]:
        """Each picture of type's lines read by the text model from their own cut (`type_reads`, layout.read_params; planned ahead in bulk
        by `rebuild_calls`): its ornate display type, which the page's reading misreads, read again where it stands alone. Empty where it
        cannot be read."""
        out: list[str] = []
        for path in self.type_reads(page, png, context, boxes):
            if self.run_model is None or path is None:
                out.append("")
                continue
            try:
                out.append(
                    str(
                        self.run_model("vision-language", layout.read_params(path), layout.TEXT_MODEL).get("text") or ""
                    )
                )
            except layout.LayoutError as e:
                log.warning("page %s: its type not read: %s", page.id, e)
                out.append("")
        return out

    def figures_in_thousandths(self, page: Page, shape: tuple[int, ...]) -> list[dict[str, Any]]:
        """The page's pictures as a layout names them: boxes [x0, y0, x1, y1] in thousandths of the page. Pictures of type among them are
        left out at the drawing, once their lines are known to be set (`typed_boxes`, layout.set_type_figures)."""
        high, wide = shape[0], shape[1]
        with store.session() as s:
            figs = list(s.scalars(select(Figure).where(Figure.page_id == page.id)))
        return [
            {
                "box": [1000 * f.x / wide, 1000 * f.y / high, 1000 * (f.x + f.w) / wide, 1000 * (f.y + f.h) / high],
                "kind": "figure",
            }
            for f in figs
        ]

    def typed_boxes(self, page: Page, shape: tuple[int, ...]) -> list[tuple[int, list[float]]]:
        """(id, box in thousandths) of each of the page's pictures that is type to set (pictures.is_type: image-kind's `text`, level) and
        that the page's reading has words in, TYPED_WORDS or more: those lines are set in type with the page, and the picture is not pasted
        over them (it had doubled them: the 1874 book's pages 18 and 29). A picture of type the reading found no words in stays a picture,
        so no print is lost."""
        high, wide = shape[0], shape[1]
        if not high or not wide:
            return []
        with store.session() as s:
            figs = list(s.scalars(select(Figure).where(Figure.page_id == page.id)))
        words = [
            cast("list[Any]", w.get("box") or [])
            for ln in cast("list[dict[str, Any]]", (page.ocr or {}).get("lines") or [])
            for w in cast("list[dict[str, Any]]", ln.get("words") or [])
            if str(w.get("text") or "").strip()
        ]
        out: list[tuple[int, list[float]]] = []
        for f in figs:
            if not pictures.is_type(pictures.kind_of(page.book_id, f.id)):
                continue
            inside = sum(
                1
                for b in words
                if len(b) == 4
                and f.x <= float(b[0]) + float(b[2]) / 2 <= f.x + f.w
                and f.y <= float(b[1]) + float(b[3]) / 2 <= f.y + f.h
            )
            if inside >= TYPED_WORDS:
                out.append(
                    (f.id, [1000 * f.x / wide, 1000 * f.y / high, 1000 * (f.x + f.w) / wide, 1000 * (f.y + f.h) / high])
                )
        return out

    def rebuild_picture(self, page: Page) -> None:
        """A page with no text to set (`typeset`). A cover is the book photographed: kept whole, trimmed to the book (marks.book_box). Its
        pictures cut from the scan onto clean paper. Otherwise what is on its paper, lifted onto white (marks.lift: handwriting, a bookplate,
        a shelf mark; Jonathan, 2026-11-26: err on the side of keeping content), or kept whole when that is most of the page (a pattern:
        marbled paper), or a true blank when there is nothing (layout.picture_page). No gate: no text to check."""
        png = files.page_png(page.book_id, page.id)
        if not os.path.isfile(png):
            render(page)
        with store.session() as s:
            boxes = [(f.x, f.y, f.w, f.h) for f in s.scalars(select(Figure).where(Figure.page_id == page.id))]
        crops = os.path.dirname(files.path(page.book_id, "crops", "x"))
        os.makedirs(crops, exist_ok=True)
        out = files.rebuilt_pdf(page.book_id, page.id)
        high, wide = read_image(png).shape[:2]
        made: dict[str, Any] = {}
        if page.kind != "picture":
            # what the reader boxed on a page with no print is show-through, specks or handwriting: lifted below onto white, not cut with
            # its paper (an inscription on the 1828 book's endpaper came out on a cream box)
            boxes = []
        if page.kind == "cover" or marks.dark(png):  # a picture found on the book photographed is the book itself
            made["whole"] = True  # the book photographed: a cover, its spine, its edges
            # cut to the book from its scan, unless the scan is the page already (a book scanned with no bed): the third book's page 116, a
            # dark full-page photograph, was cut to the puppet in it, its dark edge taken for the backdrop
            made["book"] = page.kind == "cover" or not self.whole_scan(page)
        elif not boxes:
            lifted = marks.lift(png, self.paper_hue(page.book_id))
            if lifted.share > marks.PATTERN:
                made["whole"] = True  # a pattern: the leaf as its page crop has it, one side of a spread (review)
            elif lifted.box is not None:
                cut = marks.save(lifted, os.path.join(crops, f"{page.id}.marks.jpg"))
                boxes, made["marks"] = [lifted.box], cut
        dpi = scan_dpi(page)
        size: tuple[int, int] | None = None
        if made.get("whole"):
            book = self.book_in(page, os.path.join(crops, f"{page.id}.book.jpg")) if made.get("book") else None
            if book is not None:
                # place the trimmed book/cover/spine in context on a blank page of the scan's size at the book's scale (Jonathan,
                # 2026-12-01), rather than shrinking the PDF page to the cropped image
                cut, box, (whole_w, whole_h) = book
                wide, high, box = fit_canvas(whole_w, whole_h, box, dpi)
                boxes, made["book_cut"], size = [box], cut, (wide, high)
            else:
                boxes = [(0, 0, wide, high)]
        try:
            run = self.run_model or layout.models_run
            images = [made["marks"]] if "marks" in made else [made["book_cut"]] if "book_cut" in made else None
            layout.picture_page(
                png,
                boxes,
                out,
                dpi,
                run,
                crops,
                images=images,
                rules="marks" not in made and not made.get("whole"),
                whole=bool(made.get("whole")),
                size=size,
            )
        except layout.LayoutError as e:
            files.remove(out)
            raise StageError(str(e)) from e
        reasons: list[str] = []
        if typeset(page) and page.ocr_conf is not None and page.ocr_conf >= READABLE:
            reasons.append(f"its {len((page.text or '').split())} words, read surely, were kept as a picture")
        try:
            reasons += qc.oversized(out, qc.drawn(out, wide))
        except Exception as e:
            reasons.append(f"the made page could not be checked ({type(e).__name__}: {e})")
        verdict: dict[str, Any] = {
            "passed": not reasons,
            "reasons": reasons,
            "picture": bool(boxes),
            "whole": bool(made.get("whole")),
            "marks": "marks" in made,
            "kind": page.kind,
            "dpi": dpi,
            "way": PICTURES,
        }
        with open(out + ".json", "w", encoding="utf-8") as f:  # how it was made, read or not (made)
            json.dump(verdict, f)
        with store.session() as s:
            p = s.get(Page, page.id)
            if (
                p is not None and p.ocr is not None
            ):  # a page never read stays unread: its first reading guesses its kind (review)
                p.ocr = dict(p.ocr, gate=verdict)

    def whole_scan(self, page: Page) -> bool:
        """Whether the page is (nearly) all of its scan: a book scanned with no bed round its pages."""
        with store.session() as s:
            scan = s.get(Scan, page.scan_id)
        if scan is None or not scan.width or not scan.height:
            return False
        return page.crop_w * page.crop_h >= 0.95 * scan.width * scan.height

    def book_in(self, page: Page, out: str) -> tuple[str, tuple[int, int, int, int], tuple[int, int]] | None:
        """The book cut from the page's whole scan (turned by its angle), trimmed of the backdrop it lies on (marks.book_box), written to
        `out` as a JPEG (`layout.save_picture`, as_is=True), with its box `(x, y, w, h)` and the whole turned scan's size `(wide, high)` so
        it is placed in context on a blank page; None when the scan has no plain backdrop round it. The whole scan, not the page's crop: a
        crop found for a leaf can cut into a photograph of the spine or the edges, or take in all of the backdrop."""
        from PIL import Image

        with store.session() as s:
            scan = s.get(Scan, page.scan_id)
            src = os.path.join(files.book_dir(page.book_id), scan.file) if scan is not None else None
        if src is None or not os.path.isfile(src) or page.side != "single":
            return None  # one side of a spread: the whole scan would bring its other page with it
        scan_img = read_image(src)
        behind = marks.backdrop(scan_img)
        if behind is None:
            return None
        fill = (
            int(behind[0]),
            int(behind[1]),
            int(behind[2]),
        )  # the corners a turn opens filled with the backdrop, not white
        whole = geometry.rotate(scan_img, page.angle, fill)
        box = marks.book_box(whole, behind)
        if box is None:
            return None
        x, y, w, h = box
        cut = cv2.cvtColor(whole[y : y + h, x : x + w], cv2.COLOR_BGR2RGB)
        layout.save_picture(Image.fromarray(cut), out, as_is=True)
        return out, box, (whole.shape[1], whole.shape[0])

    def paper_hue(self, book_id: int) -> float | None:
        """The book's paper colour (marks.paper_hue), from its fullest text pages: mostly paper, as no blank page is sure to be."""
        if book_id not in self._paper:
            with store.session() as s:
                q = (
                    select(Page.id)
                    .where(Page.book_id == book_id, Page.kind == "text")
                    .order_by(func.length(Page.text).desc())
                    .limit(5)
                )
                ids = list(s.scalars(q))
            self._paper[book_id] = marks.paper_hue(files.page_png(book_id, i) for i in ids)
        return self._paper[book_id]

    def tidied(self, page: Page, png: str) -> tuple[gate.Gray, dict[str, Any]]:
        """(the page in grey, its OCR tidied by its rows of ink: rows.tidy), as it is set."""
        img = np.asarray(read_image(png), dtype=np.uint8)
        gray = np.asarray(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), dtype=np.uint8)
        return gray, rows.tidy(page.ocr or {}, gray, scan_dpi(page))

    def set_in_type(
        self,
        page: Page,
        ocr: dict[str, Any],
        png: str,
        out: str,
        dpi: int,
        was: dict[str, Any] | None = None,
        faces: list[str] | None = None,
    ) -> list[str]:
        """The page set from `ocr`, by any route (its first layout, its rows, another reader): each with the book's font shortlist (`faces`, or
        `book_faces`: the rows and reader routes once asked a proposer of their own, and the third book's page 22 came out in eight display
        faces) and with the pictures the read found that its layout missed (`layout.merged_figures`)."""
        if self.run_model is None:
            raise layout.LayoutError("strata-models is not set up")
        typed = (page.text or "") if page.text_edited else None
        lay = cast("dict[str, Any]", ocr.get("layout") or {})
        groups = cast("dict[str, Any]", lay.get("groups") or {})
        if groups:
            shape = read_image(png).shape
            found = layout.merged_figures(groups.get("figures") or [], self.figures_in_thousandths(page, shape))
            ocr = dict(ocr, layout=dict(lay, groups=dict(groups, figures=found)))
            # pictures of type are not pasted over their set lines (it had doubled them): left out at the drawing when the layout sets them,
            # and their lines are set as each picture's own reading says (Jonathan, 2026-11-29: real text always, never an image of text)
            found_type = self.typed_boxes(page, shape)
            type_boxes = [b for _, b in found_type]
            readings = []
            if typed is None and found_type and self.run_model is not None:
                context = layout.numbered(layout.settled(ocr, was, self.run_model), self.run_model)
                readings = self.type_readings(page, png, context, found_type)
        else:
            type_boxes, readings = [], []
        faces = faces if faces is not None else self.book_faces(page.book_id)
        return layout.rebuild_page(
            png, ocr, out, dpi, typed, self.run_model, page.text, was, faces, type_boxes, readings
        )

    def book_faces(self, book_id: int) -> list[str] | None:
        """The book's font shortlist (`sample_faces`): the proposer's answers for a sample of its pages, which font-match reads every face
        named in, in order; None when there is none, and each page then asks for its own."""
        try:
            with open(files.path(book_id, "faces.json"), encoding="utf-8") as f:
                got = cast("dict[str, Any]", json.load(f))
        except (OSError, ValueError):
            return self.faces_told(book_id)
        answers = [str(a) for a in cast("list[Any]", got.get("answers") or []) if str(a).strip()]
        votes: Counter[str] = Counter()
        for a in answers:
            try:
                named: Any = cast("dict[str, Any]", json.loads(a[a.find("{") : a.rfind("}") + 1])).get("faces") or []
            except ValueError:
                continue
            votes.update(str(f) for f in cast("list[Any]", named)[:SHORTLIST])
        if votes:
            # the faces most of its pages were said to be in: all the answers together named thirteen, and font-match fitting every word
            # to the best of thirteen set a line's words in three faces (the third book's page 11, some looking bold)
            return [f for f, _ in votes.most_common(SHORTLIST)]
        return answers or None

    def faces_told(self, book_id: int) -> list[str] | None:
        """A book set before its shortlist was asked for a sample (faces.json): the faces most proposed for its pages then (`ocr["type"]`),
        once SAMPLE of them had one, so what was asked then is not asked again (Jonathan, 2026-11-28: reuse all model work)."""
        with store.session() as s:
            q = select(Page.ocr).where(Page.book_id == book_id, Page.kind == "text", Page.ocr.is_not(None))
            told = [
                [str(f) for f in cast("list[Any]", t["faces"])][:SHORTLIST]
                for t in (cast("dict[str, Any]", (o or {}).get("type") or {}) for o in s.scalars(q))
                if t.get("asked") and t.get("faces")
            ]
        if len(told) < SAMPLE:
            return None
        return [f for f, _ in Counter(f for faces in told for f in faces).most_common(SHORTLIST)]

    def sample_faces(self, book_id: int) -> None:
        """The book's font shortlist, once: the proposer asked, in one bulk call, about SAMPLE of its text pages spread through it (body type,
        and the display type of a title or an advert among them), its answers kept in the book's faces.json (`book_faces`). A book's faces
        are few, so asking for each page paid for the same answer (Jonathan, 2026-11-26), and a page asking its own was a call on its own."""
        if (
            self.run_model is not layout.models_run
            or os.path.isfile(files.path(book_id, "faces.json"))
            or self.book_faces(book_id) is not None
        ):
            return  # asked once a book, whatever came back: what it paid for is not paid for again
        with store.session() as s:
            q = select(Page).where(Page.book_id == book_id, Page.kind == "text").order_by(Page.position)
            texts = [p for p in s.scalars(q) if typeset(p) and os.path.isfile(files.page_png(book_id, p.id))]
        if not texts:
            return
        step = len(texts) / min(SAMPLE, len(texts))
        sample = [texts[int(i * step)] for i in range(min(SAMPLE, len(texts)))]
        pngs = [files.page_png(book_id, p.id) for p in sample]
        try:
            got = sm.run_many(
                "vision-language",
                [layout.propose_params(png) for png in pngs],
                ahead.APP,
                model=layout.PROPOSE_MODEL,
                batch=True,
            )
        except sm.Unavailable as e:
            log.warning("book %s: no font shortlist: %s", book_id, e)
            return
        answers = [str(r.get("text") or "") for r in got if not isinstance(r, Exception)]
        if len(answers) < len(got):
            return  # a call failed: asked again next time
        with open(files.path(book_id, "faces.json"), "w", encoding="utf-8") as f:
            json.dump({"model": layout.PROPOSE_MODEL, "pages": [p.id for p in sample], "answers": answers}, f)

    def unread_layouts(self, pages: list[Page]) -> tuple[list[Page], list[str]]:
        """(the pages to set, why each left out was). A text page whose layout call got no answer (strata-models down or its job failed:
        `call`, or such an error written before that was told apart) is asked again, in one bulk call, by the layout model; one still with
        none is not set (Jonathan, 2026-11-27: a failed layout call must not let the page be set as one block of text)."""
        model = settings.layout_model()
        run = self.run_model

        def failed(p: Page) -> bool:
            lay = cast("dict[str, Any]", (p.ocr or {}).get("layout") or {})
            err = str(lay.get("error") or "")
            return bool(err) and (bool(lay.get("call")) or err.startswith("strata-models")) and typeset(p)

        missing = [p for p in pages if failed(p)]
        if not missing or model is None or run is None:
            return [p for p in pages if p not in missing], [
                str((p.ocr or {}).get("layout", {}).get("error")) for p in missing
            ]
        planned: list[tuple[Page, str, str]] = []
        why: dict[int, str] = {}
        for p in missing:
            png = files.page_png(p.book_id, p.id)
            try:
                context = layout.numbered(p.ocr or {}, run)
            except layout.LayoutError as e:
                why[p.id] = str(e)
                continue
            groups = None if self.pictured(p) else layout.plain_groups(context)
            if groups is not None:  # a plain page: laid out from its own lines, as the read would have
                planned.append((p, png, ""))
            else:
                planned.append((p, png, context))
        with self.queued_ahead(
            [("vision-language", layout.layout_params(png, c), model) for _, png, c in planned if c], batch=True
        ):
            for p, png, c in planned:
                ask = self.run_model or run
                try:
                    groups = None if c else layout.plain_groups(layout.numbered(p.ocr or {}, ask))
                    laid: dict[str, Any] = layout.read_layout(png, p.ocr or {}, model, scan_dpi(p), ask, groups)
                except layout.CallError as e:
                    why[p.id] = str(e)
                    continue
                except layout.LayoutError as e:  # an answer, but no layout: set from its own lines, as before
                    laid = {"model": model, "error": str(e)}
                with store.session() as s:
                    row = s.get(Page, p.id)
                    if row is not None and row.ocr is not None:
                        row.ocr = dict(row.ocr, layout=laid)
                        s.flush()
                        s.expunge(row)
                        p.ocr = row.ocr
        left = [p for p in pages if p.id not in why]
        return left, [f"page {p.position}: {why[p.id]}" for p in pages if p.id in why]

    def pictured(self, page: Page) -> bool:
        """Whether the read found pictures on the page (a plain page has none)."""
        with store.session() as s:
            return (s.scalar(select(func.count()).select_from(Figure).where(Figure.page_id == page.id)) or 0) > 0

    def rebuild_again(self, page: Page) -> None:
        """`rebuild_one` for a page already set once (from its first layout, failing the gate): its first PDF kept aside, and put back if
        this setting cannot be made at all, so a fault in the second try never leaves the page a scan (review)."""
        out = files.rebuilt_pdf(page.book_id, page.id)
        kept = out + ".first.pdf"
        if os.path.isfile(out):
            os.replace(out, kept)
        try:
            self.rebuild_one(page)
        except Exception:
            if os.path.isfile(kept):
                os.replace(kept, out)
            raise
        files.remove(kept)

    def relayout(self, pages: list[Page], bulk: ahead.Ahead) -> list[Page]:
        """The pages' layouts read again by the fallback model, in one bulk call, and kept (the first one's model as `first_model`); the pages
        as they now are, to be set again. A page whose new layout cannot be read keeps its first and is set again by its other routes."""
        fallback = settings.layout_fallback()
        run = self.run_model
        if fallback is None or run is None:
            return pages
        planned: list[tuple[Page, str]] = []
        for p in pages:
            png = files.page_png(p.book_id, p.id)
            try:
                planned.append((p, layout.numbered(p.ocr or {}, run)))
            except layout.LayoutError as e:
                log.warning("page %s: not laid out again: %s", p.id, e)
        asked: list[ahead.Call] = [
            ("vision-language", layout.layout_params(files.page_png(p.book_id, p.id), c), fallback) for p, c in planned
        ]
        bulk.send(kept.unasked(pages[0].book_id, asked) if pages else asked, batch=True)
        again: list[Page] = []
        for p, _ in planned:
            png = files.page_png(p.book_id, p.id)
            try:
                laid = layout.read_layout(png, p.ocr or {}, fallback, scan_dpi(p), self.run_model or run)
            except layout.LayoutError as e:
                log.warning("page %s: the fallback layout failed: %s", p.id, e)
                laid = None
            with store.session() as s:
                row = s.get(Page, p.id)
                if row is None or row.ocr is None:
                    continue
                if laid is not None:
                    first = str(cast("dict[str, Any]", row.ocr.get("layout") or {}).get("model") or "")
                    row.ocr = dict(row.ocr, layout=dict(laid, first_model=first))
                s.flush()
                s.expunge(row)
                again.append(row)
        return again

    def second_reading(self, page: Page, png: str) -> str | None:
        """The page read again by another route, to check its words by; None for a person's text (the one to hold the page to) or none to be had."""
        if page.text_edited or self.run_model is None:
            return None
        try:
            got = layout.read_again(png, self.run_model)
        except layout.LayoutError as e:
            log.warning("page %s: no second reading to check by: %s", page.id, e)
            return None
        return got if plausible(page.text or "", got) else None  # a refusal would fail the page for nothing

    def judge(self, page: Page, ocr: dict[str, Any], png: str, out: str, dpi: int, again: str | None) -> gate.Verdict:
        blocks = cast("list[dict[str, Any]]", cast("dict[str, Any]", ocr.get("layout") or {}).get("blocks") or [])
        return gate.check_page(out, png, page.text or "", blocks, dpi, again, self.read_pictures(page))

    def read_pictures(self, page: Page) -> list[tuple[float, float, float, float]]:
        """The pictures the read found on the page (or a person drew), [x0, y0, x1, y1] in its pixels: what the rebuilt page must draw."""
        with store.session() as s:
            return [
                (f.x, f.y, f.x + f.w, f.y + f.h) for f in s.scalars(select(Figure).where(Figure.page_id == page.id))
            ]

    def set_from_rows(
        self,
        page: Page,
        ocr: dict[str, Any],
        gray: gate.Gray,
        png: str,
        out: str,
        dpi: int,
        again: str | None,
        first: gate.Verdict,
    ) -> tuple[gate.Verdict, int, tuple[str, ...]]:
        """(verdict, lines put right, why it failed even so) of a page that failed, set again from its OCR put right by its rows (rows.repair), with the layout read for
        those lines. Kept only when it passes: a page the OCR read well can come out worse, and the first setting stands either way."""
        fixed, n = rows.repair(ocr, gray, page.text or "", dpi)
        model = settings.layout_model()
        if not n or model is None or self.run_model is None:
            return first, 0, ()
        trial = out + ".rows.pdf"
        try:
            laid = layout.read_layout(png, fixed, model, dpi, self.run_model)
            laid = layout.with_left_out(laid, layout.numbered(fixed, self.run_model), fixed)
            fixed = dict(fixed, layout=layout.with_pictures(laid, fixed.get("pictures") or [], gray.shape))
            self.set_in_type(page, fixed, png, trial, dpi)
            verdict = self.judge(page, fixed, png, trial, dpi, again)
        except layout.LayoutError as e:
            log.warning("page %s: not set again from its rows: %s", page.id, e)
            return first, 0, (str(e),)
        else:
            if not verdict.passed:
                return first, 0, verdict.reasons
            os.replace(trial, out)
            return verdict, n, ()
        finally:
            files.remove(trial)

    def set_from_reader(
        self,
        page: Page,
        png: str,
        out: str,
        dpi: int,
        again: str | None,
        first: gate.Verdict,
        why: tuple[str, ...],
    ) -> tuple[gate.Verdict, tuple[str, ...]]:
        """(verdict, why it failed even so) of a page that failed both ways, set again from another reader's lines (READER: docTR's boxes with
        Claude's text, which reads through a stain that Tesseract reads as junk), with a layout read for them. Kept only when it passes."""
        model = settings.layout_model()
        if model is None or self.run_model is None:
            return first, why
        trial = out + ".reader.pdf"
        try:
            read = dict(self.run_model("ocr", {"path": png}, READER))  # docTR takes no dpi
            laid = layout.read_layout(png, read, model, dpi, self.run_model)
            read = dict(read, layout=laid)
            self.set_in_type(page, read, png, trial, dpi)
            verdict = self.judge(page, read, png, trial, dpi, again)
        except layout.LayoutError as e:
            log.warning("page %s: not set again from %s: %s", page.id, READER, e)
            return first, (*why, str(e))
        else:
            if not verdict.passed:
                return first, (*why, *verdict.reasons)
            os.replace(trial, out)
            return verdict, ()
        finally:
            files.remove(trial)

    def stage_pictures(self, book_id: int, pages: tuple[int, ...] | None = None) -> None:
        """Each picture's kind, then a drawing of each one that is line art (pictures.py). Both rounds are queued in bulk (Jonathan, 2026-11-28:
        every Claude call batched), so a cloud model answers them at the batch price. Only what is missing is asked: a picture already
        answered keeps its answer until it is drawn again; pictures named (`pages`) are asked again whatever they hold."""
        if self.run_model is None:
            raise StageError("strata-models is not set up")
        todo = [
            (f, p, dpi)
            for f, p, dpi in pictures.figures_of(book_id, pages)
            if os.path.isfile(files.figure_png(book_id, f.id))
        ]
        if not todo:
            raise StageError("the book has no pictures cut out yet: read it first")
        fresh = pages is not None

        def ask(role_call: pictures.Call) -> Mapping[str, Any]:
            run = self.run_model
            if run is None:  # pragma: no cover - checked above; the bulk wrapper swaps the function, never to None
                raise StageError("strata-models is not set up")
            role, params, model = role_call
            return run(role, params, model)

        def unset_if_changed(page: Page, was: bool, kind: Mapping[str, Any]) -> None:
            # a picture now type (or no longer) changes how its page is set: its finished page is removed, so the next rebuild sets it
            # again rather than keep the old one, pasted type and all (made(); Codex on #31)
            if pictures.is_type(kind) != was:
                out = files.rebuilt_pdf(book_id, page.id)
                files.remove(out, out + ".json")

        def find_kind(t: tuple[Figure, Page, int]) -> None:
            was = pictures.is_type(pictures.kind_of(book_id, t[0].id))
            k = pictures.keep_kind(
                book_id, t[0].id, ask(pictures.kind_call(book_id, t[0].id)), files.page_png(book_id, t[1].id)
            )
            unset_if_changed(t[1], was, k)

        def draw(t: tuple[Figure, Page, int]) -> None:
            pictures.keep_vector(book_id, t[0].id, ask(pictures.vector_call(book_id, t[0].id)), t[2])

        need = [t for t in todo if fresh or pictures.kind_of(book_id, t[0].id) is None]
        with self.queued_ahead([pictures.kind_call(book_id, f.id) for f, _, _ in need], batch=True):
            errors = self._each(book_id, need, find_kind)
        for f, p, _ in todo:
            k = pictures.kind_of(book_id, f.id)
            if k is not None and k["kind"] in pictures.TEXT_KINDS and "angle" not in k:
                # a text picture answered before its angle was measured: measured now (no model), and any drawing of it removed. Its
                # page was set with it pasted: set again by the next rebuild
                unset_if_changed(p, False, pictures.keep_kind(book_id, f.id, k, files.page_png(book_id, p.id)))
        line = [
            t
            for t in todo
            if (k := pictures.kind_of(book_id, t[0].id)) is not None
            and k["line_art"]
            and k["kind"] not in pictures.TEXT_KINDS  # type is set with its page, never redrawn
            and (fresh or pictures.vector_of(book_id, t[0].id) is None)
        ]
        with self.queued_ahead([pictures.vector_call(book_id, f.id) for f, _, _ in line], batch=True):
            errors += self._each(book_id, line, draw)
        if errors:
            self._progress(
                book_id, error=f"{len(errors)} of {len(need) + len(line)} pictures could not be done: {errors[0]}"
            )

    def stage_enhance(self, book_id: int, pages: tuple[int, ...] | None = None) -> None:
        """Period-faithful photo enhancement for `mode="photos"` books: classifies each photo via `photo-context-v1` (skipping backs),
        applies black-pinned tone + partial WB + optional frequency-separated AI detail blend, writing `enhanced/<id>.png` while keeping
        the raw merged scan untouched in `pages/<id>.png`."""
        with store.session() as s:
            book = s.get(Book, book_id)
            if book is None:
                return
            if book.mode not in PHOTO_MODES:
                raise StageError("enhance only applies to photo collections (mode='photos' or mode='camera')")
            q = select(Page).where(Page.book_id == book_id, Page.kind != "skip").order_by(Page.position)
            if pages is not None:
                q = q.where(Page.id.in_(pages))
            todo = list(s.scalars(q))
        ctx_model = settings.enhance_context_model()
        det_model = settings.enhance_detail_model()
        back_model = (settings.orient_model() or "small") if (book.mode == "photos" and ctx_model is not None) else None

        def one(page: Page) -> None:
            src = files.page_png(book_id, page.id)
            if not os.path.isfile(src):
                return
            out = files.enhanced_png(book_id, page.id)
            info = self.enhance_photo(
                src,
                out,
                context_model=ctx_model,
                back_model=back_model,
                detail_model=det_model,
                read_back=self.read_back,
            )
            if info.get("skipped"):
                files.remove(out)
            with store.session() as s:
                row = s.get(Page, page.id)
                if row is not None:
                    meta = dict(row.ocr or {})
                    meta["enhance"] = info
                    row.ocr = meta
                    back_raw = info.get("back")
                    if isinstance(back_raw, dict) and not row.text_edited:
                        back_dict = cast("dict[str, Any]", back_raw)
                        transcription = str(back_dict.get("transcription") or "").strip()
                        if transcription:
                            row.text = transcription

        errors = self._each(book_id, todo, one, at_once=1 if det_model else None)
        if book.mode == "photos":
            self._pair_photo_backs(book_id)
        if errors:
            self._progress(book_id, error=f"{len(errors)} photo(s) failed to enhance: {errors[0]}")

    def _pair_photo_backs(self, book_id: int) -> None:
        """Propagate extracted handwriting metadata from each photo back onto its immediately preceding front photo."""
        with store.session() as s:
            ordered = list(
                s.scalars(select(Page).where(Page.book_id == book_id, Page.kind != "skip").order_by(Page.position))
            )
            for idx in range(1, len(ordered)):
                back_page = ordered[idx]
                front_page = ordered[idx - 1]
                back_enh = cast("dict[str, Any]", (back_page.ocr or {}).get("enhance") or {})
                back_side = cast("dict[str, Any]", back_enh.get("context") or {}).get("side")
                back_data_raw = back_enh.get("back")
                if back_side != "back" or not isinstance(back_data_raw, dict):
                    continue
                back_data = cast("dict[str, Any]", back_data_raw)
                if not photo_meta.normalize_back_meta(back_data).has_content():
                    continue
                front_ocr = dict(front_page.ocr or {})
                front_enh = dict(cast("dict[str, Any]", front_ocr.get("enhance") or {}))
                front_side = cast("dict[str, Any]", front_enh.get("context") or {}).get("side")
                if front_side == "back":
                    continue
                front_enh["back"] = dict(back_data)
                front_enh["back_source_page_id"] = back_page.id
                front_ocr["enhance"] = front_enh
                front_page.ocr = front_ocr

    def stage_export(self, book_id: int, pages: tuple[int, ...] | None = None) -> None:
        export.write_all(book_id, lambda d, t: self._progress(book_id, done=d, total=t))


TYPED_WORDS = 1  # words the reading has inside a picture of type for it to be set in type, not kept as a picture: one, as display type is often misread (the 1874 book's page 29 read "MIQUE" and "AD LLRIOSEIL", and its two pictures were pasted over the corrected line)

PICTURES = (
    3  # how a page with no text is made (rebuild_picture); 3: trimmed books/covers placed in context on a blank page
)


def made(page: Page, dpi: int | None = None) -> bool:
    """Whether the page's rebuilt PDF is the one the rebuild would make now: a text page set and passed by the gate; any other page made the
    current way (PICTURES). Either as the kind and effective `dpi` it has now: changing a page's kind or the book's scale invalidates it.
    Editing its text removes the PDF."""
    if not os.path.isfile(files.rebuilt_pdf(page.book_id, page.id)):
        return False
    want = scan_dpi(page) if dpi is None else dpi
    try:
        with open(files.rebuilt_pdf(page.book_id, page.id) + ".json", encoding="utf-8") as f:
            how = cast("dict[str, Any] | None", json.load(f))
    except (OSError, ValueError):
        how = None  # set in type, or made before the way was written down
    if how is not None:
        return how.get("way") == PICTURES and how.get("kind") == page.kind and how.get("dpi") == want
    if not typeset(page):
        return False
    verdict = cast("dict[str, Any]", (page.ocr or {}).get("gate") or {})
    return (
        bool(verdict.get("passed"))
        and verdict.get("kind", "text") == page.kind
        and "way" not in verdict
        and verdict.get("dpi") == want
    )


def typeset(page: Page) -> bool:
    """Whether the page is set in type: a text page with lines read. Any other is its pictures, its pattern or a blank (rebuild_picture)."""
    return page.kind == "text" and bool((page.ocr or {}).get("lines")) and bool((page.text or "").strip())


def resume_from(stage: str) -> tuple[str, ...]:
    """The stages left to do for a book a stop left in `stage`. The rebuild is never begun by this: only finished."""
    if stage == "rebuild":
        return ("rebuild", "export")
    if stage == "pictures":  # what was answered is kept beside each picture, so the stage picks up where it stopped
        return ("pictures",)
    if stage == "enhance":
        return ("enhance", "export")
    return STAGES[STAGES.index(stage) :] if stage in STAGES else ("detect", "read")


def _catch(work: Callable[[Any], None], item: Any) -> str | None:
    try:
        work(item)
        return None
    except (StageError, sources.SourceError) as e:
        return str(e)
    except Exception as e:
        log.exception("stage item failed")
        return f"{type(e).__name__}: {e}"


def keep_line(line: dict[str, Any], bar: float = 55.0) -> bool:
    """Is an OCR line text, or noise? Tesseract reads the hatching of an engraving, a printed border or a stain as lines of short
    low-confidence "words" (`, iy VevrytnNiy Wu`, `nn CARO OLE EST`). A line is kept when its mean word confidence reaches `bar`, or when
    most of its words are confident (a real line with one smudged word); and it needs two letters or digits, so a lone `q` or `€` goes."""
    text = str(line.get("text", ""))
    if sum(ch.isalnum() for ch in text) < 2:
        return False
    confs = [float(w["conf"]) for w in line.get("words", [])] or [float(line.get("conf", 0))]
    return sum(confs) / len(confs) >= bar or sum(c >= 75 for c in confs) >= 0.6 * len(confs)


def kept_lines(ocr: dict[str, Any], sure_words: int, kind: str = "text") -> list[int]:
    """Which of the OCR's lines are the page's text (their indices): its lines minus the noise (`keep_line`). A page with almost no
    confident words has none; on a cover or a picture page, where most of what Tesseract sees is not type, the bar is higher."""
    if sure_words < 3:
        return []
    bar = 75.0 if kind in ("cover", "picture") else 55.0
    return [i for i, ln in enumerate(ocr.get("lines", [])) if keep_line(ln, bar)]


def clean_text(ocr: dict[str, Any], sure_words: int, kind: str = "text") -> str:
    """The page's text from the OCR: its kept lines (`kept_lines`), one a line."""
    lines = ocr.get("lines", [])
    return "\n".join(str(lines[i]["text"]) for i in kept_lines(ocr, sure_words, kind))


A4 = export.A4  # inches: the largest a book's page is taken to be (Jonathan, 2026-11-28)


def book_scale(book_id: int) -> float:
    """The uniform scale factor (at most 1.0) applied equally to every page of `book_id` so the largest page fits within A4, preserving
    each page's size relative to the rest of the book (Jonathan, 2026-12-01)."""
    with store.session() as s:
        rows = list(
            s.execute(
                select(Page.crop_w, Page.crop_h, Scan.dpi)
                .join(Scan, Page.scan_id == Scan.id)
                .where(Page.book_id == book_id, Page.kind != "skip")
            ).all()
        )
    return export.page_scale((w, h, d) for w, h, d in rows)


def scan_dpi(page: Page, scale: float | None = None) -> int:
    """The scan's resolution, raised by the book's uniform scale factor (`book_scale`) so that the largest page is at most A4 while every
    page keeps its size relative to the rest of the book: an Internet Archive PDF can give its pages as their pixels at 72 dpi, which made
    the third book's pages 32 by 45 inches."""
    with store.session() as s:
        scan = s.get(Scan, page.scan_id)
    return export.scaled_dpi(
        scan.dpi if scan is not None else None, book_scale(page.book_id) if scale is None else scale
    )


def fit_canvas(
    wide: int, high: int, box: tuple[int, int, int, int], dpi: int
) -> tuple[int, int, tuple[int, int, int, int]]:
    """(wide, high, box) of a blank page holding a cropped image `box` at its own scale (`dpi`), trimmed of excess blank margin only if the
    scan's canvas would exceed A4 at `dpi`."""
    x, y, w, h = box
    a4_w, a4_h = A4 if wide <= high else (A4[1], A4[0])
    nw = max(w, min(wide, int(a4_w * dpi)))
    nh = max(h, min(high, int(a4_h * dpi)))
    nx = x if nw == wide else max(0, min(nw - w, x - (wide - nw) // 2))
    ny = y if nh == high else max(0, min(nh - h, y - (high - nh) // 2))
    return nw, nh, (nx, ny, w, h)


def renumber(book_id: int) -> None:
    """Pages numbered 1..n in the order of their scans, then left before right."""
    order = {"left": 0, "single": 1, "right": 2}
    with store.session() as s:
        rows = list(
            s.execute(
                select(Page, Scan.position).join(Scan, Page.scan_id == Scan.id).where(Page.book_id == book_id)
            ).all()
        )
        rows.sort(key=lambda r: (r[1], order.get(r[0].side, 1), r[0].id))
        for i, (p, _) in enumerate(rows, 1):
            p.position = i


def render(page: Page) -> None:
    """Draw the page from its scan (full size, preview, thumbnail) and mark it drawn."""
    with store.session() as s:
        scan = s.get(Scan, page.scan_id)
        if scan is None:
            raise StageError(f"page {page.id} has no scan")
        book = s.get(Book, page.book_id)
        mode = book.mode if book else "printed"
        src = os.path.join(files.book_dir(page.book_id), scan.file)
    merged_path = files.merged_png(page.book_id, page.id)
    if mode in PHOTO_MODES and os.path.isfile(merged_path):
        img = geometry.apply(read_image(merged_path), page.angle, (page.crop_x, page.crop_y, page.crop_w, page.crop_h))
    else:
        img = geometry.apply(
            geometry.remove_streaks(read_image(src)), page.angle, (page.crop_x, page.crop_y, page.crop_w, page.crop_h)
        )
    if mode == "handwritten":
        # handwritten/form scans are stored as crisp 1-bit monochrome (pure black ink on pure white paper, folded corners removed)
        img = handwriting.to_mono1(img)
        handwriting.save_mono1_png(files.page_png(page.book_id, page.id), img)
    else:
        cv2.imwrite(files.page_png(page.book_id, page.id), img)
    write_jpeg(files.preview(page.book_id, "page", page.id), img, files.PREVIEW)
    write_jpeg(files.preview(page.book_id, "thumb", page.id), img, files.THUMB)
    with store.session() as s:
        s.execute(update(Page).where(Page.id == page.id).values(rendered=True))
