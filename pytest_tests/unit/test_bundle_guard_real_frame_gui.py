"""The save guard and the --showgui resume, through a real ImageDescriberFrame.

The stand-in tests in test_bundle_overwrite_guard_gui.py drive the save methods one at a
time. These run the paths that slipped past them in the 4.9.2 review: Load Directory over
an open workspace and then Save; the --showgui start-up, whose steps once ran out of order
because load_workspace pumps queued CallAfters while it reads; and a refused save raised
on the progress worker thread.

They open a wx frame: run them in the vmtest VM or on CI, not on a desktop.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT), str(_ROOT / "imagedescriber")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

wx = pytest.importorskip("wx", reason="wxPython not installed in this environment")


@pytest.fixture(scope="module")
def _frame():
    import imagedescriber_wx
    app = wx.App.Get() or wx.App(False)
    f = imagedescriber_wx.ImageDescriberFrame()
    yield f
    f.Destroy()
    wx.SafeYield()
    assert app is not None       # kept alive for the module's tests


@pytest.fixture
def frame(_frame, monkeypatch):
    import imagedescriber_wx
    f = _frame
    errors = []
    monkeypatch.setattr(imagedescriber_wx, "show_error", lambda *a, **k: errors.append(a))
    for name in ("show_warning", "show_info"):
        monkeypatch.setattr(imagedescriber_wx, name, lambda *a, **k: None)
    monkeypatch.setattr(f, "workspace", None)
    monkeypatch.setattr(f, "workspace_file", None)
    f.test_errors = errors
    return f


def _jpeg(path: Path):
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (16, 16), (90, 30, 30)).save(path, "JPEG")


def _described_bundle(root: Path, src: Path, text: str, **item_fields) -> Path:
    """A saved workspace for ``src`` with ``text`` as a.jpg's description."""
    import idt_core.gui_bridge as gui_bridge
    photo = src / "a.jpg"
    ws = gui_bridge.gui_workspace_to_bundle(
        {"directory_paths": [str(src)], "items": {str(photo): {
            **item_fields,
            "file_path": str(photo), "item_type": "image", "descriptions": [{
                "id": "1", "text": text, "model": "m", "prompt_style": "narrative",
                "created": "2026-12-11T10:00:00", "provider": "ollama"}]}}},
        root / src.name, copy_images=False, existing="refuse")
    return ws.path


def _description_in(bundle: Path) -> str:
    return "".join(s.read_text(encoding="utf-8") for s in (bundle / "descriptions").rglob("*.json"))


def _settle(f, timeout=30.0):
    """Let the folder scan finish and its events arrive."""
    end = time.monotonic() + timeout
    while f.scan_worker is not None:
        if time.monotonic() > end:
            pytest.fail("the folder scan didn't finish")
        wx.SafeYield()
        time.sleep(0.02)
    for _ in range(5):
        wx.SafeYield()


def _image_paths(f):
    return sorted(Path(i.file_path).name for i in f.workspace.items.values()
                  if i.item_type != "chat")


def test_load_directory_over_an_open_workspace_then_save_asks_for_a_name(
        frame, tmp_path, monkeypatch):
    src = tmp_path / "Pics"
    _jpeg(src / "a.jpg")
    bundle = _described_bundle(tmp_path / "idt", src, "A red door.")
    other = tmp_path / "Other"
    _jpeg(other / "z.jpg")

    frame.load_workspace(bundle)
    assert frame.workspace_file is not None
    frame.load_directory(other)
    _settle(frame)
    assert frame.workspace_file is None, "a new workspace must not keep the old bundle"

    asked = []
    monkeypatch.setattr(frame, "_prompt_and_create_bundle",
                        lambda *a, **k: asked.append(a) or False)
    frame.on_save_workspace(None)

    assert asked, "Save on the new workspace asks where to save it"
    assert "A red door." in _description_in(bundle)
    assert frame.test_errors == []


def test_showgui_resume_opens_the_workspace_then_adds_new_pictures_then_starts(
        frame, tmp_path, monkeypatch):
    src = tmp_path / "Pics"
    _jpeg(src / "a.jpg")
    bundle = _described_bundle(tmp_path / "idt", src, "A red door.")
    _jpeg(src / "b.jpg")                      # added since the last run

    started = []
    monkeypatch.setattr(frame, "autostart_batch", lambda **k: started.append(
        (frame.workspace_file, frame.workspace is not None, k)))

    frame.open_and_autostart(src, (bundle, False), provider="ollama")
    _settle(frame)

    assert frame.test_errors == [], frame.test_errors
    assert len(started) == 1
    opened, had_workspace, kwargs = started[0]
    assert Path(opened).resolve() == bundle.resolve() and had_workspace
    assert kwargs == {"provider": "ollama"}
    assert _image_paths(frame) == ["a.jpg", "b.jpg"], "each picture once, the new one added"
    a = next(i for i in frame.workspace.items.values() if i.file_path.endswith("a.jpg"))
    assert a.descriptions and a.descriptions[-1].text == "A red door."


def test_showgui_resume_skips_the_interrupted_batch_question(frame, tmp_path, monkeypatch):
    import imagedescriber_wx
    from idt_core.workspace import Workspace
    src = tmp_path / "Pics"
    _jpeg(src / "a.jpg")
    # A picture still pending from the interrupted run, so the question would be asked.
    bundle = _described_bundle(tmp_path / "idt", src, "A red door.",
                               processing_state="pending", batch_queue_position=0)
    ws = Workspace.open(bundle)
    ws.batch_state = {"provider": "ollama", "model": "m", "paused_at_index": 0,
                      "total_queued": 1}
    ws.save_manifest()

    asked = []
    # Record rather than fail: an exception raised inside a wx callback is swallowed.
    monkeypatch.setattr(imagedescriber_wx, "ask_yes_no",
                        lambda *a, **k: asked.append(a) or False)
    monkeypatch.setattr(frame, "autostart_batch", lambda **k: None)
    frame.open_and_autostart(src, (bundle, False))
    _settle(frame)
    assert asked == [], "an autostart doesn't stop to ask about the old batch"
    assert getattr(frame, "_skip_resume_prompt", False) is False, "the skip is used up"


def test_without_an_autostart_the_interrupted_batch_question_is_still_asked(
        frame, tmp_path, monkeypatch):
    """The control for the test above: the same workspace opened by hand asks."""
    import imagedescriber_wx
    from idt_core.workspace import Workspace
    src = tmp_path / "Pics"
    _jpeg(src / "a.jpg")
    bundle = _described_bundle(tmp_path / "idt", src, "A red door.",
                               processing_state="pending", batch_queue_position=0)
    ws = Workspace.open(bundle)
    ws.batch_state = {"provider": "ollama", "model": "m", "paused_at_index": 0,
                      "total_queued": 1}
    ws.save_manifest()

    asked = []
    monkeypatch.setattr(imagedescriber_wx, "ask_yes_no",
                        lambda *a, **k: asked.append(a) or False)
    frame.load_workspace(bundle)
    _settle(frame)
    assert len(asked) == 1


def test_resume_scans_subfolders_as_idt_describe_does(frame, tmp_path, monkeypatch):
    src = tmp_path / "Pics"
    _jpeg(src / "a.jpg")
    bundle = _described_bundle(tmp_path / "idt", src, "A red door.")
    _jpeg(src / "Day2" / "c.jpg")             # added in a subfolder since

    monkeypatch.setattr(frame, "autostart_batch", lambda **k: None)
    frame.open_and_autostart(src, (bundle, False))
    _settle(frame)
    assert _image_paths(frame) == ["a.jpg", "c.jpg"]


def test_a_save_refused_on_the_worker_thread_reports_once_and_changes_nothing(
        frame, tmp_path, monkeypatch):
    import idt_core.gui_bridge as gui_bridge
    import imagedescriber_wx
    from data_models import ImageItem, ImageWorkspace

    src = tmp_path / "Pics"
    _jpeg(src / "a.jpg")
    root = tmp_path / "idt"
    root.mkdir()
    ws = ImageWorkspace(new_workspace=True)
    ws.directory_paths = [str(src)]
    ws.add_item(ImageItem(str(src / "a.jpg")))
    frame.workspace = ws

    def refuse(*a, **k):
        raise gui_bridge.BundleExistsError("A workspace already exists at X")
    monkeypatch.setattr(gui_bridge, "gui_workspace_to_bundle", refuse)
    monkeypatch.setattr(imagedescriber_wx, "get_default_workspaces_root", lambda: root)

    class DirDialog:
        def __init__(self, *a, **k): pass
        def ShowModal(self): return wx.ID_OK
        def GetPath(self): return str(root)
        def Destroy(self): pass

    class TextEntryDialog:
        def __init__(self, parent, message, caption="", value=""): self.value = value
        def ShowModal(self): return wx.ID_OK
        def GetValue(self): return self.value
        def Destroy(self): pass

    monkeypatch.setattr(wx, "DirDialog", DirDialog)
    monkeypatch.setattr(wx, "TextEntryDialog", TextEntryDialog)

    assert frame._prompt_and_create_bundle() is False
    assert len(frame.test_errors) == 1
    assert "already exists" in str(frame.test_errors[0])
    assert frame.workspace_file is None
    assert list(root.iterdir()) == []
