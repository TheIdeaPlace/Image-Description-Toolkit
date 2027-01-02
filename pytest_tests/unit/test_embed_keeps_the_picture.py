"""Embedding a description changes only the metadata, and never risks the picture (#608)."""
import io
import os
import sys

import pytest
from PIL import Image, ImageCms, ImageSequence, PngImagePlugin

from idt_core import embedder
from idt_core.embedder import embed_image_file

TEXT = "A red door, caf\u00e9 \u201copen\u201d."


def _noise(mode="RGB", size=(120, 90)):
    image = Image.effect_noise(size, 60).convert(mode)
    if mode == "RGBA":
        image.putalpha(Image.linear_gradient("L").resize(size))
    return image


def _tiff_pages(compression=None):
    def save(out):
        pages = [_noise("RGB", (200, 150)), _noise("L", (100, 70)), _noise("RGB", (50, 180))]
        extra = {"compression": compression} if compression else {}
        pages[0].save(out, "TIFF", save_all=True, append_images=pages[1:], **extra)
    return save


def _one(fmt, mode="RGB", **options):
    return lambda out: _noise(mode).save(out, fmt, **options)


def _animation(fmt, **options):
    return lambda out: _noise().save(out, fmt, save_all=True, duration=[100, 200, 300], loop=2,
                                     append_images=[_noise(), _noise()], **options)


KINDS = {
    "lzw.tif": _one("TIFF", compression="tiff_lzw"),
    "deflate.tif": _one("TIFF", compression="tiff_adobe_deflate"),
    "jpeg.tif": _one("TIFF", compression="jpeg"),
    "gray.tif": _one("TIFF", "L"),
    "rgba.tif": _one("TIFF", "RGBA"),
    "cmyk.tif": _one("TIFF", "CMYK"),
    "fax.tif": _one("TIFF", "1", compression="group4"),
    "big.tif": _one("TIFF", big_tiff=True),
    "pages.tif": _tiff_pages(),
    "pages_lzw.tif": _tiff_pages("tiff_lzw"),
    "plain.png": _one("PNG"),
    "palette.png": _one("PNG", "P"),
    "animated.png": _animation("PNG"),
    "lossless.webp": _one("WEBP", lossless=True),
    "lossless_alpha.webp": _one("WEBP", "RGBA", lossless=True),
    "lossy.webp": _one("WEBP"),
    "lossy_alpha.webp": _one("WEBP", "RGBA"),
    "animated.webp": _animation("WEBP"),
    "photo.jpg": _one("JPEG"),
}


def _make(tmp_path, name):
    out = io.BytesIO()
    KINDS[name](out)
    path = tmp_path / name
    path.write_bytes(out.getvalue())
    return path


def _look(path):
    """Everything about the picture itself: each frame's mode, size, pixels and timing."""
    with Image.open(path) as img:
        return [(f.mode, f.size, f.info.get("duration"), f.info.get("compression"), f.tobytes())
                for f in ImageSequence.Iterator(img)]


def _description(path):
    """The description as it can be read back from the file."""
    with Image.open(path) as img:
        if img.format == "TIFF":
            return bytes(img.tag_v2[40092]).decode("utf-16-le").rstrip("\0")
        if img.format == "PNG":
            return img.text["Description"]
        raw = img.getexif().get_ifd(0x8769)[37510]
        return raw[8:].decode("utf-16-be")


@pytest.mark.parametrize("name", KINDS)
def test_the_picture_is_unchanged_and_the_description_reads_back(tmp_path, name):
    path = _make(tmp_path, name)
    before = _look(path)
    embed_image_file(path, "An earlier description.", path)
    embed_image_file(path, TEXT, path)                       # again, over the first
    assert _look(path) == before
    assert _description(path) == TEXT
    assert os.listdir(tmp_path) == [name], "no temporary file left"


@pytest.mark.parametrize("step", ["fsync", "_swap_in"])
@pytest.mark.parametrize("name", ["lzw.tif", "plain.png", "lossy.webp", "photo.jpg"])
def test_a_failed_write_leaves_the_file_as_it_was(tmp_path, monkeypatch, name, step):
    path = _make(tmp_path, name)
    before = path.read_bytes()

    def fail(*a):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(os if step == "fsync" else embedder, step, fail)

    with pytest.raises(RuntimeError, match="No space left"):
        embed_image_file(path, TEXT, path)
    assert path.read_bytes() == before
    assert os.listdir(tmp_path) == [name]


@pytest.mark.parametrize("name", ["lzw.tif", "plain.png", "lossy.webp"])
def test_a_damaged_file_is_refused_and_left_alone(tmp_path, name):
    path = _make(tmp_path, name)
    data = path.read_bytes()
    # A TIFF's tag list can be at its end or start, so point it outside the file.
    broken = (data[:4] + b"\xf0\xff\xff\x7f" + data[8:] if name.endswith("tif")
              else data[:len(data) // 2])
    path.write_bytes(broken)
    with pytest.raises(RuntimeError, match="damaged"):
        embed_image_file(path, TEXT, path)
    assert path.read_bytes() == broken


def test_a_png_keeps_its_date_orientation_resolution_color_and_other_text(tmp_path):
    exif = Image.Exif()
    exif[0x0112], exif[0x0132] = 6, "2005:07:04 10:00:00"
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    text = PngImagePlugin.PngInfo()
    text.add_text("Author", "Someone")
    path = tmp_path / "a.png"
    _noise().save(path, exif=exif, dpi=(300, 300), icc_profile=profile, pnginfo=text)
    embed_image_file(path, TEXT, path)
    with Image.open(path) as img:
        assert dict(img.getexif()) == dict(exif)
        assert round(img.info["dpi"][0]) == 300
        assert img.info["icc_profile"] == profile
        assert img.text["Author"] == "Someone"


def test_a_webp_keeps_its_color_profile_and_exif(tmp_path):
    exif = Image.Exif()
    exif[0x0112] = 6
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    path = tmp_path / "a.webp"
    _noise().save(path, exif=exif, icc_profile=profile)
    embed_image_file(path, TEXT, path)
    with Image.open(path) as img:
        assert img.getexif()[0x0112] == 6
        assert img.info["icc_profile"] == profile
    assert _description(path) == TEXT


def test_a_picture_named_for_another_format_is_handled_as_what_it_is(tmp_path):
    path = tmp_path / "really_a_jpeg.png"
    _noise().save(path, "JPEG")
    before = _look(path)
    embed_image_file(path, TEXT, path)
    assert _look(path) == before and _description(path) == TEXT


def test_a_read_only_picture_is_refused(tmp_path):
    if sys.platform != "win32" and os.geteuid() == 0:
        pytest.skip("root can write to anything")
    path = _make(tmp_path, "plain.png")
    before = path.read_bytes()
    path.chmod(0o444)
    try:
        with pytest.raises(RuntimeError, match="read-only"):
            embed_image_file(path, TEXT, path)
        assert path.read_bytes() == before
    finally:
        path.chmod(0o644)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows creation date and streams")
def test_windows_keeps_the_creation_date_and_streams(tmp_path):
    import time
    path = _make(tmp_path, "photo.jpg")
    with open(f"{path}:note", "w", encoding="utf-8") as stream:
        stream.write("kept")
    created = path.stat().st_birthtime
    time.sleep(1.1)
    embed_image_file(path, TEXT, path)
    assert path.stat().st_birthtime == created
    with open(f"{path}:note", encoding="utf-8") as stream:
        assert stream.read() == "kept"


@pytest.mark.skipif(sys.platform != "darwin", reason="Finder's extended attributes")
def test_a_mac_keeps_finder_attributes(tmp_path):
    import subprocess
    path = _make(tmp_path, "photo.jpg")
    subprocess.run(["xattr", "-w", "com.example.note", "kept", str(path)], check=True)
    embed_image_file(path, TEXT, path)
    found = subprocess.run(["xattr", "-p", "com.example.note", str(path)],
                           capture_output=True, text=True, check=True)
    assert found.stdout.strip() == "kept"


@pytest.mark.parametrize("bad", [b"", b"garbage!"])
def test_a_webp_with_unreadable_exif_still_gets_its_description(tmp_path, bad):
    path = tmp_path / "bad.webp"
    _noise().save(path, exif=b"Exif\0\0" + b"x" * 8)
    data = path.read_bytes()
    at = data.index(b"EXIF")
    data = data[:at] + b"EXIF" + len(bad).to_bytes(4, "little") + bad
    path.write_bytes(data[:4] + (len(data) - 8).to_bytes(4, "little") + data[8:])
    embed_image_file(path, TEXT, path)
    assert _description(path) == TEXT


def test_a_read_only_original_can_be_embedded_as_a_copy_twice(tmp_path):
    source, dest = tmp_path / "card.jpg", tmp_path / "out" / "card.jpg"
    _noise().save(source)
    before = source.read_bytes()
    source.chmod(0o444)
    try:
        embed_image_file(source, "first", dest)
        dest.chmod(0o444)
        embed_image_file(source, TEXT, dest)
        assert _description(dest) == TEXT
        assert source.read_bytes() == before and not os.access(source, os.W_OK)
    finally:
        source.chmod(0o644)


@pytest.mark.parametrize("with_exif", [False, True])
def test_a_jpeg_keeps_its_resolution(tmp_path, with_exif):
    path = tmp_path / "scan.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6
    _noise().save(path, dpi=(300, 300), **({"exif": exif} if with_exif else {}))
    for _ in range(2):
        embed_image_file(path, TEXT, path)
    assert path.read_bytes().count(b"JFIF\0") == 1
    with Image.open(path) as img:
        assert round(img.info["dpi"][0]) == 300
        assert img.getexif().get(0x0112) == (6 if with_exif else None)
    assert _description(path) == TEXT


@pytest.mark.parametrize("packed", [False, True])
def test_a_png_keeps_its_rating(tmp_path, packed):
    path = tmp_path / "rated.png"
    xmp = ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/'
           '22-rdf-syntax-ns#"><rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/'
           '1.0/" xmp:Rating="4"/></rdf:RDF></x:xmpmeta>')
    info = PngImagePlugin.PngInfo()
    info.add_itxt("XML:com.adobe.xmp", xmp, zip=packed)
    _noise().save(path, pnginfo=info)
    embed_image_file(path, TEXT, path)
    with Image.open(path) as img:
        saved = img.text["XML:com.adobe.xmp"]
    assert 'Rating="4"' in saved and TEXT in saved
