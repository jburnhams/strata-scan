"""A photo of a page tagged with a wider colour space is brought in as sRGB: OpenCV and Tesseract ignore the profile."""

import struct
from pathlib import Path

from PIL import Image, ImageCms

from stratascan import files, sources


def srgb_curve(v: float) -> float:
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def profile(colorants: tuple[tuple[float, float, float], ...]) -> bytes:
    """A minimal matrix ICC profile: the given primaries, with sRGB's curve as a table."""

    def xyz(x: float, y: float, z: float) -> bytes:
        return b"XYZ \0\0\0\0" + struct.pack(">3i", *(round(v * 65536) for v in (x, y, z)))

    curve = b"curv\0\0\0\0" + struct.pack(">I1024H", 1024, *(round(srgb_curve(i / 1023) * 65535) for i in range(1024)))
    desc = b"desc\0\0\0\0" + struct.pack(">I", 3) + b"XY\0" + bytes(78)
    tags = [(b"desc", desc), (b"wtpt", xyz(0.9642, 1.0, 0.8249))]
    tags += [(n, xyz(*c)) for n, c in zip((b"rXYZ", b"gXYZ", b"bXYZ"), colorants, strict=True)]
    tags += [(n, curve) for n in (b"rTRC", b"gTRC", b"bTRC")]
    offset, table, body = 128 + 4 + 12 * len(tags), b"", b""
    for name, data in tags:
        data += bytes(-len(data) % 4)
        table += name + struct.pack(">II", offset + len(body), len(data))
        body += data
    head = bytearray(128)
    head[0:4] = struct.pack(">I", offset + len(body))
    head[8:12] = struct.pack(">I", 0x02400000)
    head[12:24] = b"mntrRGB XYZ "
    head[36:40] = b"acsp"
    head[68:80] = struct.pack(">3i", 63190, 65536, 54061)
    return bytes(head) + struct.pack(">I", len(tags)) + table + body


P3 = ((0.5151, 0.2412, -0.0011), (0.2920, 0.6922, 0.0419), (0.1571, 0.0666, 0.7841))  # D50-adapted colorants


def test_a_display_p3_photo_is_converted_and_an_untagged_one_copied(tmp_path, monkeypatch):
    out = tmp_path / "book"
    (out / "scans").mkdir(parents=True)
    monkeypatch.setattr(files, "path", lambda book, name: str(out / name))
    for name, extra in (("1.jpg", {"icc_profile": profile(P3)}), ("2.jpg", {})):
        Image.new("RGB", (64, 48), (200, 100, 60)).save(tmp_path / name, quality=95, **extra)
    wide, plain = list(sources.import_scans(str(tmp_path), 1, 300))
    assert Path(out / plain.file).read_bytes() == (tmp_path / "2.jpg").read_bytes()
    with Image.open(out / wide.file) as a, Image.open(out / plain.file) as b:
        assert "icc_profile" not in a.info
        assert a.getpixel((32, 24))[0] - b.getpixel((32, 24))[0] > 5


def test_a_wide_photo_taken_on_its_side_comes_in_upright_with_its_dpi(tmp_path, monkeypatch):
    out = tmp_path / "book"
    (out / "scans").mkdir(parents=True)
    monkeypatch.setattr(files, "path", lambda book, name: str(out / name))
    exif = Image.Exif()
    exif[0x0112] = 6  # turn a quarter clockwise to show it
    Image.new("RGB", (64, 48), (200, 100, 60)).save(
        tmp_path / "1.jpg", icc_profile=profile(P3), exif=exif.tobytes(), dpi=(300, 300)
    )
    (scan,) = sources.import_scans(str(tmp_path / "1.jpg"), 1, 300)
    assert (scan.width, scan.height, scan.dpi) == (48, 64, 300)
    with Image.open(out / scan.file) as a:
        assert a.size == (48, 64)
        assert round(a.info["dpi"][0]) == 300


def test_a_photo_tagged_srgb_is_copied_byte_for_byte(tmp_path, monkeypatch):
    out = tmp_path / "book"
    (out / "scans").mkdir(parents=True)
    monkeypatch.setattr(files, "path", lambda book, name: str(out / name))
    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    Image.new("RGB", (64, 48), (200, 100, 60)).save(tmp_path / "1.jpg", icc_profile=srgb)
    (scan,) = sources.import_scans(str(tmp_path / "1.jpg"), 1, 300)
    assert (out / scan.file).read_bytes() == (tmp_path / "1.jpg").read_bytes()
