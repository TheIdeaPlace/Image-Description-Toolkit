"""Embedding in place never loses the picture, whatever goes wrong in the save."""
import pytest
from PIL import Image

from idt_core.embedder import embed_image_file

FORMATS = [
    ("a.tif", "TIFF", {"compression": "tiff_lzw"}),
    ("b.tif", "TIFF", {"compression": "tiff_adobe_deflate"}),
    ("c.tif", "TIFF", {}),
    ("d.png", "PNG", {}),
    ("e.webp", "WEBP", {"lossless": True}),
]


def _picture(tmp_path, name, fmt, options):
    path = tmp_path / name
    Image.effect_noise((400, 300), 60).convert("RGB").save(path, fmt, **options)
    return path


@pytest.mark.parametrize("name, fmt, options", FORMATS)
def test_a_failed_save_leaves_the_file_as_it_was(tmp_path, monkeypatch, name, fmt, options):
    path = _picture(tmp_path, name, fmt, options)
    before = path.read_bytes()
    real_save = Image.Image.save

    def fails_partway(self, fp, *args, **kwargs):
        real_save(self, fp, *args, **kwargs)
        if not hasattr(fp, "write"):
            fp.write_bytes(b"")              # as a save that had emptied the file
        raise OSError("disk trouble")
    monkeypatch.setattr(Image.Image, "save", fails_partway)

    with pytest.raises(RuntimeError, match="disk trouble"):
        embed_image_file(path, "A red door.", path)
    assert path.read_bytes() == before


@pytest.mark.parametrize("name, fmt, options", FORMATS[:4])
def test_embedding_in_place_keeps_every_pixel(tmp_path, name, fmt, options):
    path = _picture(tmp_path, name, fmt, options)
    with Image.open(path) as img:
        before, compression = img.tobytes(), img.info.get("compression")
    embed_image_file(path, "A red door.", path)
    with Image.open(path) as img:
        assert img.tobytes() == before
        assert img.info.get("compression") == compression
