"""ImageDescriber sends the on-device providers the original picture, as the CLI does (#530).

The worker used to shrink every HEIC to a 2048-pixel JPEG at quality 85, and cap the size for
cloud uploads, before any provider saw it. For Windows AI and Apple that only threw detail away,
and it changed what Windows' content filter said about the same photo. Those two providers decode
and size the original themselves; every other provider still gets the converted picture.
"""

import sys
import tempfile
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT), str(_ROOT / "imagedescriber")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

wx = pytest.importorskip("wx", reason="wxPython not installed in this environment")
pillow_heif = pytest.importorskip("pillow_heif")

from PIL import Image  # noqa: E402

import ai_providers  # noqa: E402
import workers_wx  # noqa: E402

pytestmark = pytest.mark.unit


@pytest.fixture
def heic(tmp_path):
    """A 3000x4000 HEIC, bigger than the 2048-pixel cap, with detail so it isn't tiny."""
    pillow_heif.register_heif_opener()
    img = Image.effect_noise((3000, 4000), 64).convert("RGB")
    path = tmp_path / "photo.heic"
    img.save(path, format="HEIF", quality=90)
    return path


@pytest.fixture
def temp_dir(tmp_path, monkeypatch):
    """The worker's temp files go here, so the test can see every one it writes."""
    d = tmp_path / "temp"
    d.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(d))
    return d


class _Recorder:
    """Stands in for a provider. Not an AIProvider subclass: test_provider_contract requires
    a fault-injection driver for every real subclass, and the worker only duck-types it."""

    def __init__(self, own):
        self.prepares_own_images = own
        self.seen = []
        self.last_usage = None

    def get_provider_name(self):
        return "recorder"

    def is_available(self):
        return True

    def get_available_models(self):
        return ["m"]

    def describe_image(self, image_path, prompt, model):
        path = Path(image_path)
        with Image.open(path) as im:
            self.seen.append((path, path.suffix.lower(), im.size))
        return "A described picture."


def _run(monkeypatch, provider, image):
    monkeypatch.setattr(workers_wx.ProcessingWorker, "_provider_cache",
                        {"recorder_m_": provider})
    w = workers_wx.ProcessingWorker(None, str(image), "recorder", "m", "narrative", "", None)
    description, _ = w._process_with_ai(str(image), "Describe it.")
    assert description == "A described picture."
    return provider.seen[-1]


def test_on_device_provider_gets_the_original_heic(monkeypatch, heic, temp_dir):
    path, suffix, size = _run(monkeypatch, _Recorder(own=True), heic)
    assert path == heic
    assert suffix == ".heic"
    assert size == (3000, 4000)
    assert list(temp_dir.iterdir()) == [], "no temp JPEG for an on-device provider"


def test_other_providers_still_get_the_shrunk_jpeg(monkeypatch, heic, temp_dir):
    path, suffix, size = _run(monkeypatch, _Recorder(own=False), heic)
    assert suffix == ".jpg"
    assert max(size) == 2048
    assert path.parent == temp_dir


def test_on_device_provider_gets_a_large_jpeg_unresized(monkeypatch, tmp_path, temp_dir):
    """The 3.75 MB cap is a cloud upload limit; Windows AI sizes the picture itself."""
    big = tmp_path / "big.jpg"
    Image.effect_noise((4000, 3000), 100).convert("RGB").save(big, quality=100)
    assert big.stat().st_size > 3.75 * 1024 * 1024
    path, _, size = _run(monkeypatch, _Recorder(own=True), big)
    assert path == big and size == (4000, 3000)
    assert list(temp_dir.iterdir()) == []


def test_other_providers_still_get_a_large_jpeg_cut_down(monkeypatch, tmp_path, temp_dir):
    """The 3.75 MB cap for cloud uploads still applies to every other provider, and its
    temp file is removed afterwards."""
    big = tmp_path / "big.jpg"
    Image.effect_noise((4000, 3000), 100).convert("RGB").save(big, quality=100)
    assert big.stat().st_size > 3.75 * 1024 * 1024
    provider = _Recorder(own=False)
    sizes = []
    real = provider.describe_image

    def describe(image_path, prompt, model):
        sizes.append(Path(image_path).stat().st_size)
        return real(image_path, prompt, model)
    provider.describe_image = describe

    path, suffix, _ = _run(monkeypatch, provider, big)
    assert suffix == ".jpg" and path.parent == temp_dir
    assert sizes[-1] <= 3.75 * 1024 * 1024
    assert not path.exists(), "the resized temp file is deleted after the call"


def test_apple_scales_only_a_picture_over_its_cap():
    """fm serve drops a request that's too large; a picture under the cap goes as it is."""
    import io
    import idt_core.providers.apple as apple

    small = io.BytesIO()
    Image.new("RGB", (5000, 4000), "white").save(small, format="JPEG")
    data, mime = apple._as_supported_image(small.getvalue(), "image/jpeg")
    assert data == small.getvalue() and mime == "image/jpeg"

    big = io.BytesIO()
    Image.effect_noise((6000, 4500), 100).convert("RGB").save(big, format="PNG")
    assert big.tell() > apple.MAX_IMAGE_BYTES
    data, mime = apple._as_supported_image(big.getvalue(), "image/png")
    assert mime == "image/jpeg" and len(data) <= apple.MAX_IMAGE_BYTES
    with Image.open(io.BytesIO(data)) as im:
        assert max(im.size) <= apple.FIT_LONG_EDGE


def test_a_rotated_tiff_reaches_the_model_upright(tmp_path):
    """load_for_api saves a TIFF as a JPEG without EXIF, so it turns it upright first."""
    from idt_core.converter import load_for_api
    import io

    tiff = tmp_path / "scan.tif"
    img = Image.new("RGB", (400, 200), "white")
    exif = img.getexif()
    exif[0x0112] = 6  # Orientation: rotate 90 degrees clockwise to display
    img.save(tiff, format="TIFF", exif=exif)
    data, mime = load_for_api(tiff)
    with Image.open(io.BytesIO(data)) as im:
        assert mime == "image/jpeg"
        assert im.size == (200, 400)


def test_only_the_on_device_providers_prepare_their_own_images():
    own = {name for name, cls in vars(ai_providers).items()
           if isinstance(cls, type) and issubclass(cls, ai_providers.AIProvider)
           and cls is not ai_providers.AIProvider and cls.prepares_own_images is True}
    assert own == {"AppleProvider", "WindowsAIProvider"}


def test_windows_ai_gets_the_same_bytes_as_the_cli(monkeypatch, heic, tmp_path):
    """The GUI's Windows AI adapter sends what `idt describe` sends for the same photo:
    the pipeline describes the HEIC's converted copy, read with load_for_api."""
    from idt_core.converter import load_for_api, save_heic_copy
    import idt_core.providers.windows_ai as core

    from types import SimpleNamespace

    sent = []

    def describe(self, data, mime, prompt):
        sent.append((data, mime))
        return SimpleNamespace(text="Described.")

    monkeypatch.setattr(core, "prepare", lambda *a, **k: None)
    monkeypatch.setattr(core.WindowsAIProvider, "describe", describe)
    monkeypatch.setattr(workers_wx.ProcessingWorker, "_provider_cache",
                        {"windows-ai_accessible_": ai_providers.WindowsAIProvider()})
    w = workers_wx.ProcessingWorker(None, str(heic), "windows-ai", "accessible",
                                    "narrative", "", None)
    w._process_with_ai(str(heic), "ignored")

    cli_bytes, cli_mime = load_for_api(save_heic_copy(heic, tmp_path / "converted"))
    cli_bytes, cli_mime = core._as_supported_image(cli_bytes, cli_mime)
    gui_bytes, gui_mime = sent[-1]
    gui_bytes, gui_mime = core._as_supported_image(gui_bytes, gui_mime)
    assert gui_mime == cli_mime
    assert gui_bytes == cli_bytes


def test_apple_in_imagedescriber_gets_the_heic_as_it_is(monkeypatch, heic):
    """ImageDescriber's Apple adapter sends a HEIC's own bytes, as the CLI does (#532)."""
    import idt_core.providers.apple as core
    from idt_core.providers.base import DescriptionResult

    sent = []

    def describe(self, data, mime, prompt):
        sent.append((data, mime))
        return DescriptionResult(text="Described.", provider="apple", model="system")

    monkeypatch.setattr(core, "check_ready", lambda *a, **k: None)
    monkeypatch.setattr(core.AppleProvider, "describe", describe)
    monkeypatch.setattr(workers_wx.ProcessingWorker, "_provider_cache",
                        {"apple_system_": ai_providers.AppleProvider()})
    w = workers_wx.ProcessingWorker(None, str(heic), "apple", "system", "narrative", "", None)
    w._process_with_ai(str(heic), "Describe it.")
    data, mime = sent[-1]
    assert mime == "image/heic"
    assert data == heic.read_bytes()
