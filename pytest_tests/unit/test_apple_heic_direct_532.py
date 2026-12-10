"""Apple Intelligence gets a HEIC photo as it is, not re-encoded as a JPEG (#532).

On macOS 27.3 (12/9/2026), fm serve decoded image/heic with ImageIO and described each photo
as it did the same photo as a JPEG, and rejected undecodable bytes labelled image/heic with
HTTP 400. So for Apple the lossy JPEG step is skipped, on the command line and in
ImageDescriber. Every other provider still gets a JPEG.
"""

import io
from pathlib import Path

import pytest

pillow_heif = pytest.importorskip("pillow_heif")

from PIL import Image  # noqa: E402

import idt_core.providers.apple as apple  # noqa: E402
from idt_core.converter import load_for_api  # noqa: E402
from idt_core.pipeline import WorkspacePipeline, RunOptions  # noqa: E402
from idt_core.providers.base import BaseProvider, DescriptionResult  # noqa: E402
from idt_core.workspace import Workspace  # noqa: E402

pytestmark = pytest.mark.unit


def _heic(path: Path, size=(64, 48)) -> Path:
    pillow_heif.register_heif_opener()
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.effect_noise(size, 64).convert("RGB").save(path, format="HEIF", quality=80)
    return path


class _Fake:
    def __init__(self, accepts_heic):
        self.accepts_heic = accepts_heic
        self.sent = []

    provider_name = "fake"
    model_name = "fake-1"

    def describe(self, image_bytes, mime_type, prompt):
        self.sent.append((image_bytes, mime_type))
        return DescriptionResult(text="Described.", provider="fake", model="fake-1")


def test_load_for_api_keeps_a_heic_when_asked(tmp_path):
    heic = _heic(tmp_path / "p.heic")
    data, mime = load_for_api(heic, keep_heic=True)
    assert data == heic.read_bytes() and mime == "image/heic"
    data, mime = load_for_api(heic)
    assert mime == "image/jpeg" and data[:2] == b"\xff\xd8"


def test_only_apple_accepts_heic():
    from idt_core.providers.windows_ai import WindowsAIProvider

    assert BaseProvider.accepts_heic is False
    assert apple.AppleProvider.accepts_heic is True
    assert WindowsAIProvider.accepts_heic is False


def test_apple_sends_a_heic_unchanged():
    buf = io.BytesIO()
    pillow_heif.register_heif_opener()
    Image.new("RGB", (40, 30), "red").save(buf, format="HEIF")
    data, mime = apple._as_supported_image(buf.getvalue(), "image/heic")
    assert data == buf.getvalue() and mime == "image/heic"
    part = apple.image_part(buf.getvalue(), "image/heic")
    assert part["image_url"]["url"].startswith("data:image/heic;base64,")


def test_apple_scales_an_oversized_heic_to_a_jpeg(monkeypatch):
    buf = io.BytesIO()
    pillow_heif.register_heif_opener()
    Image.effect_noise((2000, 1500), 64).convert("RGB").save(buf, format="HEIF", quality=95)
    monkeypatch.setattr(apple, "MAX_IMAGE_BYTES", len(buf.getvalue()) // 2)
    data, mime = apple._as_supported_image(buf.getvalue(), "image/heic")
    assert mime == "image/jpeg" and len(data) <= apple.MAX_IMAGE_BYTES


@pytest.mark.parametrize("accepts, expected", [(True, "image/heic"), (False, "image/jpeg")])
def test_the_cli_pipeline_sends_heic_only_to_a_provider_that_takes_it(tmp_path, accepts, expected):
    src = tmp_path / "Pics"
    heic = _heic(src / "a.heic")
    ws = Workspace.create(tmp_path / "WS")
    ws.add_source_folder(src, recursive=True)
    provider = _Fake(accepts)
    events = list(WorkspacePipeline(ws, provider).run(
        RunOptions(prompt_name="detailed", prompt_text="Describe.")))
    assert events and all(e.success for e in events)
    data, mime = provider.sent[-1]
    assert mime == expected
    if accepts:
        assert data == heic.read_bytes()
    # The JPEG copy for reports is made either way.
    assert list((ws.path / "derived").rglob("*.jpg"))


def test_a_heif_file_is_labelled_image_heic(tmp_path):
    """Only the image/heic label was checked against fm, so .heif files use it too."""
    heif = _heic(tmp_path / "p.heif")
    data, mime = load_for_api(heif, keep_heic=True)
    assert data == heif.read_bytes() and mime == "image/heic"


def test_a_jpeg_named_heic_is_converted_not_sent_as_heic(tmp_path):
    """The bytes decide, not the extension: a renamed JPEG would get a 400 from fm."""
    fake = tmp_path / "renamed.heic"
    Image.new("RGB", (30, 20), "blue").save(fake, format="JPEG")
    data, mime = load_for_api(fake, keep_heic=True)
    assert mime == "image/jpeg" and data != fake.read_bytes()


def test_only_hevc_heif_brands_count():
    from idt_core.converter import is_hevc_heif

    def ftyp(major, *compatible):
        brands = major + b"\0\0\0\0" + b"".join(compatible)
        return (8 + len(brands)).to_bytes(4, "big") + b"ftyp" + brands + b"\0" * 8

    assert is_hevc_heif(ftyp(b"heic", b"mif1", b"heic"))
    assert is_hevc_heif(ftyp(b"mif1", b"mif1", b"heic"))   # generic major, HEVC compatible
    assert not is_hevc_heif(ftyp(b"avif", b"mif1", b"avif"))
    assert not is_hevc_heif(ftyp(b"mif1", b"mif1", b"avif"))
    assert not is_hevc_heif(b"\xff\xd8\xff\xe0" + b"\0" * 20)


class _Response:
    def __init__(self, status, body):
        self.status, self._body = status, body

    def read(self):
        return self._body


class _Conn:
    def __init__(self, status, body):
        self._r = _Response(status, body)

    def request(self, *a, **k):
        pass

    def getresponse(self):
        return self._r

    def close(self):
        pass


def test_an_undecodable_picture_gets_a_plain_sentence(monkeypatch):
    """fm's 400 for bytes ImageIO can't read becomes a sentence, marked as this picture's
    problem so a batch carries on, instead of the server's JSON."""
    body = (b'{"error":{"code":"400","message":"Invalid request: invalid image data: '
            b'ImageIO could not decode the image bytes","type":"invalid_request_error"}}')
    server = apple.FmServer()
    monkeypatch.setattr(server, "ensure_running", lambda *a, **k: "/tmp/sock")
    monkeypatch.setattr(apple, "_UnixHTTPConnection", lambda *a, **k: _Conn(400, body))
    with pytest.raises(apple.AppleFMError) as caught:
        server.open_chat({"x": 1}, 5)
    assert str(caught.value) == apple.UNDECODABLE_IMAGE_HINT
    assert caught.value.per_image is True and caught.value.status_code == 400


def test_another_400_keeps_the_server_detail(monkeypatch):
    server = apple.FmServer()
    monkeypatch.setattr(server, "ensure_running", lambda *a, **k: "/tmp/sock")
    monkeypatch.setattr(apple, "_UnixHTTPConnection",
                        lambda *a, **k: _Conn(400, b'{"error":"bad temperature"}'))
    with pytest.raises(apple.AppleFMError) as caught:
        server.open_chat({"x": 1}, 5)
    assert "bad temperature" in str(caught.value)
    assert caught.value.per_image is False


def test_a_turned_heic_is_converted_upright(tmp_path, monkeypatch):
    """fm ignores irot (checked on macOS 27.3), and about a third of iPhone photos are stored
    turned, so those go as an upright JPEG rather than as they are."""
    import idt_core.converter as conv

    heic = _heic(tmp_path / "turned.heic")
    monkeypatch.setattr(conv, "heif_is_stored_upright", lambda data: False)
    data, mime = load_for_api(heic, keep_heic=True)
    assert mime == "image/jpeg"


def test_reading_irot_and_imir():
    from idt_core.converter import heif_is_stored_upright

    def box(kind, payload):
        return (8 + len(payload)).to_bytes(4, "big") + kind + payload

    head = b"\0\0\0\x18ftypheic\0\0\0\0mif1heic"
    assert heif_is_stored_upright(head + box(b"irot", b"\x00"))
    assert not heif_is_stored_upright(head + box(b"irot", b"\x03"))   # 270
    assert not heif_is_stored_upright(head + box(b"irot", b"\x02"))   # 180
    assert not heif_is_stored_upright(head + box(b"imir", b"\x00"))
    assert heif_is_stored_upright(head)


def test_apple_turns_a_rotation_tagged_jpeg_upright():
    """fm ignores EXIF Orientation too, so a tagged JPEG is turned before it's sent."""
    img = Image.new("RGB", (400, 200), "white")
    exif = img.getexif()
    exif[0x0112] = 6
    tagged = io.BytesIO()
    img.save(tagged, format="JPEG", exif=exif)
    data, mime = apple._as_supported_image(tagged.getvalue(), "image/jpeg")
    with Image.open(io.BytesIO(data)) as out:
        assert mime == "image/jpeg" and out.size == (200, 400)
        assert out.getexif().get(0x0112, 1) == 1

    plain = io.BytesIO()
    img.save(plain, format="JPEG")
    data, _ = apple._as_supported_image(plain.getvalue(), "image/jpeg")
    assert data == plain.getvalue(), "an untagged JPEG goes as it is"


def test_a_truthy_mock_is_not_taken_for_a_heic_provider(tmp_path):
    from unittest.mock import MagicMock
    from idt_core.pipeline import _accepts_heic

    assert _accepts_heic(MagicMock()) is False
