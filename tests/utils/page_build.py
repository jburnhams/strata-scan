"""A stand-in for the strata-models roles a rebuild asks (`run_model`), that really draws: `page-build` lists the OCR's lines as the service
does (numbered from 1, boxes in thousandths) and draws a PDF at `out` with the layout's pictures pasted from their cuts (`image`) and each
line the layout sets written as real text in its box; `font-match` fits nothing and `vision-language` puts no line right. So the app's
own code (layout.rebuild_page, the gate) runs on a PDF it can read back, with only the models stood in for. The real service draws with
strata-python's renderer (reportlab), which this app does not install."""

import io
import os

from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject


def numbered(ocr):
    """The OCR's lines as `page-build`'s list_lines gives them: `n b<block> [x0,y0,x1,y1] text`, boxes in thousandths."""
    w, h = float(ocr["width"]), float(ocr["height"])
    out = []
    for n, ln in enumerate((ln for ln in ocr.get("lines") or [] if str(ln.get("text") or "").strip()), 1):
        x, y, bw, bh = (float(v) for v in ln["box"])
        box = ",".join(str(round(v)) for v in (x * 1000 / w, y * 1000 / h, (x + bw) * 1000 / w, (y + bh) * 1000 / h))
        out.append(f"{n} b{int(ln.get('block') or 0)} [{box}] {str(ln['text']).strip()}")
    return "\n".join(out)


def _escape(text):
    return text.encode("cp1252", "replace").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def draw(params):
    """The page drawn as page-build would: its pictures, then the lines its blocks set, at the scan's size and dpi."""
    ocr, groups, dpi = params["ocr"], params["groups"], float(params["dpi"])
    wide, high = int(ocr["width"]), int(ocr["height"])
    k = 72.0 / dpi  # points a scan pixel
    paper = Image.new("RGB", (wide, high), "white")
    for f in groups.get("figures") or []:
        if f.get("kind") == "rule" or not f.get("image"):
            continue
        x0, y0, x1, y1 = (float(v) for v in f["box"])
        box = (round(x0 * wide / 1000), round(y0 * high / 1000), round(x1 * wide / 1000), round(y1 * high / 1000))
        with Image.open(f["image"]) as im:
            paper.paste(im.convert("RGB").resize((max(1, box[2] - box[0]), max(1, box[3] - box[1]))), box[:2])
    buf = io.BytesIO()
    paper.save(buf, "PDF", resolution=dpi)
    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(buf.getvalue())))
    page = writer.pages[0]
    lines = [ln for ln in ocr.get("lines") or [] if str(ln.get("text") or "").strip()]
    texts = {int(t["n"]): t["text"] for t in (params.get("texts") or {}).get("lines") or []}
    ops = []
    for b in groups.get("blocks") or []:
        for n in b.get("lines") or []:
            x, y, _, h = (float(v) for v in lines[int(n) - 1]["box"])
            size = max(4.0, h * k * 0.9)
            text = texts.get(int(n), lines[int(n) - 1]["text"])
            ops.append(b"BT /F1 %.1f Tf %.1f %.1f Td (%s) Tj ET" % (size, x * k, (high - y - h) * k, _escape(text)))
    stream = DecodedStreamObject()
    stream.set_data(b"\n".join(ops))
    text_obj = writer._add_object(stream)
    font = writer._add_object(
        DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
                NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
            }
        )
    )
    # the text drawn after the picture: the page's own content stream, then this one
    page[NameObject("/Contents")] = ArrayObject([page.raw_get("/Contents"), text_obj])
    resources = page["/Resources"]
    fonts = resources.get("/Font") or DictionaryObject()
    fonts[NameObject("/F1")] = font
    resources[NameObject("/Font")] = fonts
    os.makedirs(os.path.dirname(params["out"]) or ".", exist_ok=True)
    with open(params["out"], "wb") as f:
        writer.write(f)
    return {"pdf": params["out"]}


def models(readings=None):
    """The stand-in run function; `readings` maps a picture's path (or the start of its file name) to what the text model reads in it (a read of a
    picture of type)."""
    readings = readings or {}

    def run(role, params, model):
        if role == "page-build":
            return {"text": numbered(params["ocr"])} if params.get("list_lines") else draw(params)
        if role == "font-match":
            return {}
        if role == "vision-language":
            image = str(params.get("image") or "")
            # a picture's reading by its path, or by the start of its file name (a crop is named by its pixels' hash)
            name = os.path.basename(image)
            said = readings.get(image) or next((v for k, v in readings.items() if name.startswith(k)), "")
            return {"json": {"lines": []}, "text": said}
        raise ValueError(f"no role {role!r}")

    return run


run = models()
