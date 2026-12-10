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


class _Recorder(ai_providers.AIProvider):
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
