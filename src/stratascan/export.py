"""A book's files, written into its export folder: what the work is for.

    book.md    the text read through, page after page, with the pictures where they stand on the page: paragraphs joined (a printed line
               break is not a paragraph), words split at a line end with a hyphen joined again, running heads left out
    book.txt   each page's text as it is printed, line for line, under a page marker: for checking and for searching
    book.pdf   every page as drawn, with its text under it (the ocr role's PDF pages joined), so it can be searched and copied
    book-rebuilt.pdf   the finished PDF: the same book with every page set again (pipeline.stage_rebuild: text pages in type, any other as
               its pictures on clean paper, its pattern or cover whole, or a true blank) in place of its scan. A page that failed the
               checks (gate.py) keeps its first setting, and the Book screen lists it to look at. Only when pages were set
    figures/   every picture as a PNG, named by page (p011-1.png)
    book.zip   all of the above

Pages marked `skip` are left out of every file; `blank` pages are left out of the text but kept in the PDF, so the PDF still turns like
the book. A page with no PDF from the OCR (never read) goes into book.pdf as its picture alone."""

import math
import os
import re
import shutil
import statistics
import zipfile
from collections.abc import Callable, Iterable
from typing import Any, cast

import numpy as np
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, IndirectObject, NameObject, NumberObject
from sqlalchemy import select
from strata_python import photo_meta

from stratascan import files, store
from stratascan.align import align
from stratascan.db.models import Book, Figure, Page, Scan

JPEG_QUALITY = 75
A4 = (8.27, 11.69)  # inches: the largest a book's page is taken to be (Jonathan, 2026-11-28)
PDF_SIDE = (
    2400  # book.pdf's pages: about 300 dpi for a pocket book, 250-400 kB a page; the full scans stay in the data folder
)
NAMES = ("book.md", "book.txt", "book.pdf", "book-rebuilt.pdf", "book.zip")
NUMBER = re.compile(r"^\W*(\d{1,4})\W*$|^\W*(\d{1,4})\b|\b(\d{1,4})\W*$")


def page_scale(sizes: Iterable[tuple[int, int, int | None]]) -> float:
    """The uniform scale factor (at most 1.0) applied equally to every page of a book so the largest page fits within A4, preserving each
    page's size relative to the rest of the book (Jonathan, 2026-12-01)."""
    scale = 1.0
    for w, h, raw_dpi in sizes:
        if not w or not h:
            continue
        dpi = raw_dpi or 300
        short_in, long_in = sorted((w / dpi, h / dpi))
        scale = min(scale, A4[0] / short_in, A4[1] / long_in)
    return scale


def scaled_dpi(raw_dpi: int | None, scale: float) -> int:
    """A scan's resolution raised by the book's uniform scale factor (`page_scale`)."""
    dpi = raw_dpi or 300
    return dpi if scale >= 1.0 else max(dpi, math.ceil(dpi / scale - 1e-9))


def smaller(im: Image.Image | None) -> Image.Image:
    """A page picture for book.pdf: RGB, its long side at most PDF_SIDE (the PDF page keeps its size; only the pixels behind it shrink)."""
    if im is None:
        return Image.new("RGB", (1, 1), "white")
    im = im.convert("RGB")
    if max(im.size) > PDF_SIDE:
        im.thumbnail((PDF_SIDE, PDF_SIDE), Image.Resampling.LANCZOS)
    return im


def page_name(p: Page) -> str:
    return p.label or str(p.position)


def figure_file(p: Page, k: int) -> str:
    return f"figures/p{p.position:03d}-{k}.png"


def page_number(line: str) -> str | None:
    """The printed number in a running head or a foot line ("PUPPET-PLAYS IN ENGLAND. 27" -> "27"), if it has one."""
    m = NUMBER.search(line.strip())
    return next((g for g in m.groups() if g), None) if m else None


def is_running_head(line: str, n_lines: int) -> bool:
    """A page's first line that is a running head ("PUPPET-PLAYS IN ENGLAND. 27", "INTRODUCTION. 5"): short and mostly capitals."""
    letters = [c for c in line if c.isalpha()]
    if n_lines < 4 or not letters or len(line.split()) > 8:
        return False
    return sum(c.isupper() for c in letters) / len(letters) > 0.7


def join_lines(lines: list[str]) -> str:
    """Lines of one paragraph as one. A hyphen at a line end joins without a space: before a lower-case word it is a word the printer split
    ("repre-" "sentation"), and it goes; before anything else it is a real hyphen ("PUPPET-" "PLAYS"), and it stays."""
    out = ""
    for ln in (x.strip() for x in lines):
        if not ln:
            continue
        out = (out[:-1] if ln[:1].islower() else out) + ln if out.endswith("-") else f"{out} {ln}" if out else ln
    return out


def paragraphs(ocr_lines: list[dict[str, Any]]) -> list[tuple[int, str]]:
    """(top y, paragraph) from OCR lines with boxes: a new paragraph where a line is indented or the line before it stopped short, or where
    Tesseract started a new block."""
    if not ocr_lines:
        return []
    lefts = [int(ln["box"][0]) for ln in ocr_lines]
    rights = [int(ln["box"][0]) + int(ln["box"][2]) for ln in ocr_lines]
    heights = [int(ln["box"][3]) for ln in ocr_lines]
    left, right, em = statistics.median(lefts), statistics.median(rights), max(1.0, statistics.median(heights))
    out: list[tuple[int, str]] = []
    cur: list[str] = []
    top = 0
    prev: dict[str, Any] | None = None
    for ln in ocr_lines:
        x, y = int(ln["box"][0]), int(ln["box"][1])
        new = (
            prev is None
            or ln.get("block") != prev.get("block")
            or x > left + 0.8 * em
            or (int(prev["box"][0]) + int(prev["box"][2])) < right - 3 * em
        )
        if new and cur:
            out.append((top, join_lines(cur)))
            cur = []
        if not cur:
            top = y
        cur.append(str(ln["text"]))
        prev = ln
    if cur:
        out.append((top, join_lines(cur)))
    return out


def corrected_lines(p: Page) -> list[dict[str, Any]]:
    """A corrected page's lines with their OCR boxes (pipeline.correct_page): each corrected line in place of the OCR line it is (align.py: the
    correction came from a second reading of the page, whose lines need not be one for one with these). A line with no like among the OCR's
    goes with the line before it, so no word is lost; when none has one, the text is one block at the top of the page. [] when the page's
    text is not the correction."""
    ocr: dict[str, Any] = p.ocr or {}
    fixed = cast(dict[str, Any], ocr.get("corrected") or {})
    text = fixed.get("text")
    if not text or p.text != text:
        return []
    all_lines = cast(list[dict[str, Any]], ocr.get("lines", []))
    src = [all_lines[i] for i in cast(list[int], fixed.get("lines") or []) if i < len(all_lines)]
    new = [ln for ln in str(text).splitlines() if ln.strip()]
    where = align(new, [str(ln["text"]) for ln in src])
    if all(k is None for k in where):
        top = min((int(ln["box"][1]) for ln in src), default=0)
        return [{"text": t, "box": [0, top + k, 0, 1], "block": -1} for k, t in enumerate(new)]
    out: list[dict[str, Any]] = []
    k0 = next(k for k in where if k is not None)
    last = src[k0]
    for t, k in zip(new, where, strict=True):
        last = last if k is None else src[k]
        out.append(dict(last, text=t, guess=k is None))  # guess: a place borrowed from the line before
    return out


DROP = ("running-head", "folio")  # a page's furniture: not the book's text


def layout_items(p: Page, lines: list[dict[str, Any]]) -> list[tuple[int, str]] | None:
    """(top y, Markdown) of a page in the order its layout reads (pipeline.layout_page): headings marked, running heads and page numbers left
    out, each block's lines joined into paragraphs. A line the layout put in no block goes with the line before it, so no word is lost. None
    when the page has no layout (or its reading failed): the caller goes by Tesseract's blocks."""
    layout = cast(dict[str, Any], (p.ocr or {}).get("layout") or {})
    blocks = cast(list[dict[str, Any]], layout.get("blocks") or [])
    if not blocks:
        return None
    # (block, 1 for text of its own after that block) -> its lines, each with its place in the block; -1 is text before any block
    mine: dict[tuple[int, int], list[tuple[int, dict[str, Any]]]] = {}
    cur = (-1, 0)
    place = 0
    for ln in lines:
        found = None if ln.get("guess") else block_of(ln, blocks)
        if found is not None:
            cur, place = (found[0], 0), found[1]
        elif cur[0] >= 0 and str(blocks[cur[0]]["role"]) in DROP:
            cur = (cur[0], 1)  # text of its own after a running head: never dropped with it
        mine.setdefault(cur, []).append((place, dict(ln, block=cur)))
    out: list[tuple[int, str]] = []
    for i in sorted(mine):
        got = [
            ln for _, ln in sorted(mine[i], key=lambda t: t[0])
        ]  # stable: a borrowed place stays after the line it borrowed from
        role = str(blocks[i[0]]["role"]) if i[0] >= 0 and not i[1] else "body"
        if role in DROP:
            continue
        if role == "heading":
            out.append((int(got[0]["box"][1]), "## " + join_lines([str(ln["text"]) for ln in got])))
        else:
            out += paragraphs(got)
    return out


def block_of(ln: dict[str, Any], blocks: list[dict[str, Any]]) -> tuple[int, int] | None:
    """(block, place in it) of an OCR line, or None. A layout line may be part of an OCR line (split at wide gaps): its middle lies in the OCR
    line's box. When the parts are in different blocks the line is the text's, not the furniture's, and then the widest part's."""
    x, y, w, h = (float(v) for v in ln["box"])
    parts = [
        (str(b["role"]) not in DROP, bw, i, k)
        for i, b in enumerate(blocks)
        for k, (bx, by, bw, bh) in enumerate(cast(list[list[float]], b["lines"]))
        if x <= bx + bw / 2 <= x + w and y <= by + bh / 2 <= y + h
    ]
    return max(parts, key=lambda t: t[:2])[2:] if parts else None


def page_markdown(p: Page, figs: list[Figure]) -> str:
    items: list[tuple[int, str]] = []
    text_lines = list((p.text or "").splitlines())
    if (p.ocr or {}).get("mode") == "handwritten":
        # handwritten/mixed pages are already transcribed as Markdown (lists, checkboxes, tables): keep verbatim
        text = (p.text or "").strip()
        items = [(-1, text)] if text else []
    elif p.text_edited or not p.ocr:
        # a person's text is kept as they wrote it: blank lines are its paragraphs, and nothing is taken out
        body = [join_lines(chunk.splitlines()) for chunk in re.split(r"\n\s*\n", p.text or "")]
        items = [(-1, b) for b in body if b]
    else:
        lines = corrected_lines(p) or [ln for ln in p.ocr.get("lines", []) if ln["text"] in set(text_lines)]
        laid = layout_items(p, lines)
        if laid is None and lines and is_running_head(str(lines[0]["text"]), len(lines)):
            lines = lines[1:]
        items = paragraphs(lines) if laid is None else laid
    for k, f in enumerate(
        figs, 1
    ):  # each picture before the first text below its top, whatever order the text is read in
        at = next((i for i, (y, _) in enumerate(items) if y > f.y), len(items))
        items.insert(at, (f.y, f"![{f.caption or 'Picture on page ' + page_name(p)}]({figure_file(p, k)})"))
    return f"<!-- page {page_name(p)} -->\n\n" + "\n\n".join(t for _, t in items)


def load(book_id: int) -> tuple[Book, list[Page], dict[int, list[Figure]], dict[int, int]]:
    """The book, its pages in order (not the skipped ones), each page's pictures and the resolution of each scan (id -> dpi)."""
    with store.session() as s:
        book = s.get(Book, book_id)
        if book is None:
            raise KeyError(book_id)
        pages = list(
            s.scalars(select(Page).where(Page.book_id == book_id, Page.kind != "skip").order_by(Page.position))
        )
        figs: dict[int, list[Figure]] = {}
        for f in s.scalars(
            select(Figure).join(Page, Figure.page_id == Page.id).where(Page.book_id == book_id).order_by(Figure.y)
        ):
            figs.setdefault(f.page_id, []).append(f)
        raw_dpi = {sc.id: sc.dpi for sc in s.scalars(select(Scan).where(Scan.book_id == book_id))}
        scale = page_scale((p.crop_w, p.crop_h, raw_dpi.get(p.scan_id)) for p in pages)
        dpi = {sid: scaled_dpi(d, scale) for sid, d in raw_dpi.items()}
    return book, pages, figs, dpi


def _pdf_escape(s: str) -> bytes:
    """Encode `s` for a PDF WinAnsiEncoding text string literal, normalizing common Unicode punctuation and checkbox glyphs."""
    s = (
        s.replace("\u2611", "[x]")
        .replace("\u2610", "[ ]")
        .replace("\u2713", "v")
        .replace("\u2714", "v")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2014", "-")
        .replace("\u2013", "-")
    )
    raw = s.encode("cp1252", errors="replace")
    out = bytearray()
    for b in raw:
        if b in (ord("\\"), ord("("), ord(")")):
            out.append(ord("\\"))
        out.append(b)
    return bytes(out)


def _helvetica_ref(pdf: PdfWriter) -> IndirectObject:
    """Add a shared built-in Type1 Helvetica font (WinAnsiEncoding, 0 embedded bytes) for invisible searchable text layers."""
    font_obj = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
            NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
        }
    )
    return pdf._add_object(font_obj)  # pyright: ignore[reportPrivateUsage]


def add_mono1_page(
    pdf: PdfWriter, png: str, dpi: int, text: str | None = None, font_ref: IndirectObject | None = None
) -> None:
    """Embed a 1-bit monochrome page PNG as a lossless `/DeviceGray` `/BitsPerComponent 1` FlateDecode PDF page (~70 kB per 300 dpi A4
    page), with an optional invisible searchable text layer (`3 Tr`) so the scan stays visible while its text is searchable and copyable."""
    with Image.open(png) as im:
        arr = np.asarray(im.convert("L"), dtype=np.uint8)
    h, w = arr.shape
    packed = np.packbits(arr > 127, axis=1).tobytes()
    w_pt, h_pt = w * 72.0 / max(1, dpi), h * 72.0 / max(1, dpi)
    page = pdf.add_blank_page(width=w_pt, height=h_pt)
    img_obj = DecodedStreamObject()
    img_obj.set_data(packed)
    img_obj[NameObject("/Type")] = NameObject("/XObject")
    img_obj[NameObject("/Subtype")] = NameObject("/Image")
    img_obj[NameObject("/Width")] = NumberObject(w)
    img_obj[NameObject("/Height")] = NumberObject(h)
    img_obj[NameObject("/ColorSpace")] = NameObject("/DeviceGray")
    img_obj[NameObject("/BitsPerComponent")] = NumberObject(1)
    img_ref = pdf._add_object(img_obj.flate_encode(level=9))  # pyright: ignore[reportPrivateUsage]
    resources = DictionaryObject({NameObject("/XObject"): DictionaryObject({NameObject("/Im0"): img_ref})})
    stream = bytearray(f"q {w_pt:.4f} 0 0 {h_pt:.4f} 0 0 cm /Im0 Do Q\n".encode())
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    if lines:
        fref = font_ref if font_ref is not None else _helvetica_ref(pdf)
        resources[NameObject("/Font")] = DictionaryObject({NameObject("/F1"): fref})
        leading = min(11.0, max(1.0, (h_pt - 72.0) / len(lines)))
        stream += f"BT /F1 8 Tf 3 Tr {leading:.2f} TL 36 {h_pt - 36:.2f} Td\n".encode()
        for idx, ln in enumerate(lines):
            esc = _pdf_escape(ln)
            stream += (b"(" if idx == 0 else b"T* (") + esc + b") Tj\n"
        stream += b"ET\n"
    page[NameObject("/Resources")] = resources
    content = DecodedStreamObject()
    content.set_data(bytes(stream))
    page[NameObject("/Contents")] = pdf._add_object(content.flate_encode(level=9))  # pyright: ignore[reportPrivateUsage]


def add_scan_page(
    pdf: PdfWriter,
    book_id: int,
    p: Page,
    dpi: int,
    *,
    handwritten: bool = False,
    font_ref: IndirectObject | None = None,
) -> None:
    """The page as drawn, with its text under it."""
    ocr = files.ocr_pdf(book_id, p.id)
    png = files.page_png(book_id, p.id)
    if handwritten and os.path.isfile(png):
        add_mono1_page(pdf, png, dpi, p.text, font_ref)
        return
    if os.path.isfile(ocr) and os.path.getsize(ocr) > 0:
        for pg in PdfReader(ocr).pages:
            added = pdf.add_page(pg)
            # Tesseract embeds the page losslessly (3-5 MB a page): a smaller JPEG is a tenth of that
            for im in added.images:
                picture = cast("Image.Image | None", im.image)  # pyright: ignore[reportUnknownMemberType]  (pypdf types PIL loosely)
                im.replace(smaller(picture), quality=JPEG_QUALITY)  # pyright: ignore[reportUnknownMemberType]
            if p.crop_w and p.crop_h and dpi > 0:
                # normalize cached OCR PDFs when the book's uniform scale changed since this page was read (Codex on #39)
                want_w, want_h = p.crop_w * 72.0 / dpi, p.crop_h * 72.0 / dpi
                got_w, got_h = float(added.mediabox.width), float(added.mediabox.height)
                if got_w > 0 and got_h > 0 and (abs(got_w - want_w) > 1.0 or abs(got_h - want_h) > 1.0):
                    added.scale_to(want_w, want_h)
    elif os.path.isfile(png):
        one = files.path(book_id, "export", ".page.pdf")
        with Image.open(png) as im:
            small = smaller(im)
            # a page never read is the picture alone, at its paper size: the scan's resolution, scaled with the picture
            small.save(one, "PDF", resolution=dpi * small.width / im.width, quality=JPEG_QUALITY)
        for pg in PdfReader(one).pages:
            pdf.add_page(pg)
        os.remove(one)


def stands(book_id: int, p: Page) -> bool:
    """Whether the page is set again in the finished PDF: whenever it was (Jonathan, 2026-11-26: the only scans in the output are blanks and
    covers). A page that failed the gate keeps its best setting, and the Book screen lists it to look at."""
    return os.path.isfile(files.rebuilt_pdf(book_id, p.id))


PHOTO_JPEG_QUALITY = 95


def _write_photo_pair(
    src_path: str,
    dst_png: str,
    back_meta: photo_meta.PhotoBackMeta | None,
    *,
    side: str | None = None,
) -> None:
    """Write a lossless PNG and a high-quality companion JPEG (`quality=95`, 4:4:4), preserving embedded EXIF."""
    if back_meta is not None and back_meta.has_content():
        photo_meta.write_photo_with_metadata(src_path, dst_png, back_meta, side=side)
    else:
        shutil.copyfile(src_path, dst_png)
    dst_jpg = os.path.splitext(dst_png)[0] + ".jpg"
    with Image.open(dst_png) as im:
        im.load()
        exif = im.getexif()
        save_kwargs: dict[str, Any] = {
            "format": "JPEG",
            "quality": PHOTO_JPEG_QUALITY,
            "subsampling": 0,
            "optimize": True,
        }
        if len(exif) > 0:
            save_kwargs["exif"] = exif.tobytes()
        im.convert("RGB").save(dst_jpg, **save_kwargs)


def write_all(book_id: int, progress: Callable[[int, int], None] | None = None) -> dict[str, str]:
    book, pages, figs, dpi = load(book_id)
    total = len(pages) + 3

    def tick(done: int, of: int) -> None:
        if progress:
            progress(done, of)

    out_dir = os.path.dirname(files.export(book_id, "x"))
    shutil.rmtree(os.path.join(out_dir, "figures"), ignore_errors=True)
    os.makedirs(os.path.join(out_dir, "figures"))
    is_photo = book.mode in ("photos", "camera")
    shutil.rmtree(os.path.join(out_dir, "photos"), ignore_errors=True)
    shutil.rmtree(os.path.join(out_dir, "enhanced"), ignore_errors=True)
    any_enhanced = is_photo and any(os.path.isfile(files.enhanced_png(book_id, p.id)) for p in pages)
    if is_photo:
        os.makedirs(os.path.join(out_dir, "photos"))
        if any_enhanced:
            os.makedirs(os.path.join(out_dir, "enhanced"))
    head = f"# {book.title}\n\n" + (f"{book.author}\n\n" if book.author else "")
    md, txt = [head], [f"{book.title}\n"]
    pdf = PdfWriter()
    handwritten = book.mode == "handwritten"
    font_ref = _helvetica_ref(pdf) if handwritten else None
    any_rebuilt = any(os.path.isfile(files.rebuilt_pdf(book_id, p.id)) for p in pages)
    rebuilt = PdfWriter() if any_rebuilt else None
    for i, p in enumerate(pages, 1):
        if is_photo:
            enh_meta = cast("dict[str, Any]", (p.ocr or {}).get("enhance") or {})
            raw_back = enh_meta.get("back")
            back_meta = (
                photo_meta.normalize_back_meta(cast("dict[str, Any]", raw_back)) if isinstance(raw_back, dict) else None
            )
            has_back = back_meta is not None and back_meta.has_content()
            raw_side = cast("dict[str, Any]", enh_meta.get("context") or {}).get("side")
            side = str(raw_side) if (has_back and raw_side in ("front", "back")) else None
            photo_name = photo_meta.format_photo_filename(p.position, back_meta if has_back else None, side=side)
            src_photo = files.page_png(book_id, p.id)
            if os.path.isfile(src_photo):
                dst_photo = os.path.join(out_dir, "photos", photo_name)
                _write_photo_pair(src_photo, dst_photo, back_meta if has_back else None, side=side)
            if any_enhanced:
                enh = files.enhanced_png(book_id, p.id)
                src_enh = enh if os.path.isfile(enh) else src_photo
                if os.path.isfile(src_enh):
                    dst_enh = os.path.join(out_dir, "enhanced", photo_name)
                    _write_photo_pair(src_enh, dst_enh, back_meta if has_back else None, side=side)
        pf = figs.get(p.id, [])
        for k, f in enumerate(pf, 1):
            src = files.figure_png(book_id, f.id)
            if os.path.isfile(src):
                shutil.copyfile(src, os.path.join(out_dir, figure_file(p, k)))
        if p.kind != "blank":
            md.append(page_markdown(p, pf))
            txt.append(f"\n--- page {page_name(p)} ---\n{p.text or ''}")
        add_scan_page(pdf, book_id, p, dpi.get(p.scan_id, 300), handwritten=handwritten, font_ref=font_ref)
        if rebuilt is not None:
            if stands(book_id, p):
                for pg in PdfReader(files.rebuilt_pdf(book_id, p.id)).pages:
                    rebuilt.add_page(pg)
            else:
                add_scan_page(rebuilt, book_id, p, dpi.get(p.scan_id, 300))
        tick(i, total)
    paths = {n: files.export(book_id, n) for n in NAMES}
    with open(paths["book.md"], "w", encoding="utf8") as f:
        f.write("\n\n".join(md).rstrip() + "\n")
    tick(len(pages) + 1, total)
    with open(paths["book.txt"], "w", encoding="utf8") as f:
        f.write("\n".join(txt).rstrip() + "\n")
    for name, writer in (("book.pdf", pdf), ("book-rebuilt.pdf", rebuilt)):
        if writer is None:  # an old one was of an earlier reading
            files.remove(paths[name])
            continue
        writer.add_metadata({"/Title": book.title, **({"/Author": book.author} if book.author else {})})
        with open(paths[name], "wb") as f:
            writer.write(f)
    tick(len(pages) + 2, total)
    with zipfile.ZipFile(paths["book.zip"], "w", zipfile.ZIP_DEFLATED) as z:
        for n in NAMES[:-1]:
            if os.path.isfile(paths[n]):
                z.write(paths[n], n)
        for name in sorted(os.listdir(os.path.join(out_dir, "figures"))):
            z.write(os.path.join(out_dir, "figures", name), f"figures/{name}")
        for sub in ("photos", "enhanced"):
            sub_dir = os.path.join(out_dir, sub)
            if os.path.isdir(sub_dir):
                for name in sorted(os.listdir(sub_dir)):
                    z.write(os.path.join(sub_dir, name), f"{sub}/{name}")
    tick(total, total)
    return paths


def made(book_id: int) -> dict[str, float]:
    """The export files that exist, with their modification times (seconds since the epoch)."""
    out: dict[str, float] = {}
    for n in NAMES:
        p = os.path.join(files.book_dir(book_id), "export", n)
        if os.path.isfile(p):
            out[n] = os.path.getmtime(p)
    return out
