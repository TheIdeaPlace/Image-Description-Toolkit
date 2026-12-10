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


def test_a_truthy_mock_is_not_taken_for_a_heic_provider(tmp_path):
    from unittest.mock import MagicMock
    from idt_core.pipeline import _accepts_heic

    assert _accepts_heic(MagicMock()) is False
