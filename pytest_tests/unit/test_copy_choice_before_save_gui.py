"""Processing Options' copy choice applies to a new workspace (#569).

ImageDescriber saved a new workspace before Processing Options opened, and a bundle's
copy mode is set when it is first saved, so "Copy original images into the workspace"
did nothing for the workspace being processed. Now the save comes after the dialog.

These run the real ImageDescriberFrame with its dialogs replaced: run them in the
vmtest VM or on CI, not on a desktop.
"""
from __future__ import annotations

import json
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
    assert app is not None


def _jpeg(path: Path):
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (16, 16), (90, 30, 30)).save(path, "JPEG")


def _settle(f, timeout=30.0):
    end = time.monotonic() + timeout
    while f.scan_worker is not None:
        if time.monotonic() > end:
            pytest.fail("the folder scan didn't finish")
        wx.SafeYield()
        time.sleep(0.02)
    for _ in range(5):
        wx.SafeYield()


@pytest.fixture
def run(_frame, tmp_path, monkeypatch):
    """Load a new folder, then run a processing command with every dialog answered.
    Returns (order of the dialogs, batches launched, bundle saved)."""
    import imagedescriber_wx

    f = _frame
    for name in ("show_error", "show_warning", "show_info"):
        monkeypatch.setattr(imagedescriber_wx, name, lambda *a, **k: None)
    monkeypatch.setattr(f, "workspace", None)
    monkeypatch.setattr(f, "workspace_file", None)
    monkeypatch.setattr(f, "config", dict(f.config or {}))
    f.config.pop("copy_originals", None)
    root = tmp_path / "idt"
    monkeypatch.setattr(imagedescriber_wx, "get_default_workspaces_root", lambda: root)

    order, launched = [], []

    def options(copy):
        class Options:
            def __init__(self, *a, **k):
                pass

            def SetTitle(self, title):
                pass

            def ShowModal(self):
                order.append("options")
                return wx.ID_OK

            def get_config(self):
                return {"provider": "ollama", "model": "m", "prompt_style": "narrative",
                        "custom_prompt": "", "copy_originals": copy, "skip_existing": True}

            def Destroy(self):
                pass
        return Options

    class Picker:
        def __init__(self, *a, **k):
            pass

        def ShowModal(self):
            order.append("save")
            return wx.ID_OK

        def GetPath(self):
            return str(root)

        def GetValue(self):
            return "Pics"

        def Destroy(self):
            pass

    monkeypatch.setattr(wx, "DirDialog", Picker)
    monkeypatch.setattr(wx, "TextEntryDialog", Picker)
    monkeypatch.setattr(f, "_ask_before_choosing_bundle", lambda: order.append("ask") or True)
    monkeypatch.setattr(f, "_launch_batch", lambda *a, **k: launched.append(a))
    monkeypatch.setattr(f, "_extract_then_launch", lambda *a, **k: launched.append(a))

    def go(command, copy=True):
        monkeypatch.setattr(imagedescriber_wx, "ProcessingOptionsDialog", options(copy))
        src = tmp_path / "Pics"
        _jpeg(src / "a.jpg")
        _jpeg(src / "garden" / "b.jpg")
        f.load_directory(src, recursive=True)
        _settle(f)
        command(f)
        for _ in range(5):
            wx.SafeYield()
        return order, launched, (Path(f.workspace_file) if f.workspace_file else None)

    return go


def _manifest(bundle: Path) -> dict:
    return json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))


def test_process_all_asks_options_before_saving(run):
    order, launched, bundle = run(lambda f: f.on_process_all(None))
    assert order == ["options", "ask", "save", "save"]      # folder, then name
    assert launched and bundle is not None


@pytest.mark.parametrize("copy", [True, False])
def test_process_all_saves_with_the_copy_choice(run, copy):
    _, _, bundle = run(lambda f: f.on_process_all(None), copy=copy)
    assert _manifest(bundle)["copy_originals"] is copy
    copied = sorted(p.name for p in (bundle / "images").rglob("*.jpg")) \
        if (bundle / "images").exists() else []
    assert copied == (["a.jpg", "b.jpg"] if copy else [])


def test_a_folder_batch_saves_with_the_copy_choice(run):
    def folder(f):
        paths = [str(p) for p in f.workspace.items if p.endswith("b.jpg")]
        assert paths, "the subfolder picture is in the workspace"
        folder.paths = paths
        import imagedescriber_wx
        real = imagedescriber_wx.wx.MessageDialog

        class Confirm:
            def __init__(self, *a, **k):
                pass

            def SetOKLabel(self, label):
                pass

            def ShowModal(self):
                order.append("confirm")
                return wx.ID_OK

            def Destroy(self):
                pass
        order = folder.order
        imagedescriber_wx.wx.MessageDialog = Confirm
        try:
            f._run_batch_for_paths(None, paths, "garden")
        finally:
            imagedescriber_wx.wx.MessageDialog = real

    folder.order = []
    order, launched, bundle = run(folder)
    assert folder.order == ["confirm"]
    assert order == ["options", "ask", "save", "save"]
    assert _manifest(bundle)["copy_originals"] is True
    assert launched and launched[0][0] == folder.paths


def test_cancelling_the_save_after_options_launches_nothing(run, monkeypatch, _frame):
    monkeypatch.setattr(_frame, "_ask_before_choosing_bundle", lambda: False)
    order, launched, bundle = run(lambda f: f.on_process_all(None))
    assert order == ["options"]
    assert not launched and bundle is None
