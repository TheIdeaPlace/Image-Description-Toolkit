"""Findings from 4.9.2 build 5's acceptance testing, through ImageDescriber's own code.

- Alt+G and Alt+I did nothing in Processing Options (7 of 7), though screen readers
  announced them: nothing on Windows acts on a notebook tab's "&".
- After a failed save with text typed in the editor, focus went to the image tree.
- Apply couldn't turn geocoding off: a saved False read as missing.

The stand-in tests here open no window. The one marked as using a real dialog builds
Processing Options, so it runs on CI and in the test VM, not on a developer's PC.
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT), str(_ROOT / "imagedescriber")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

wx = pytest.importorskip("wx")
imagedescriber_wx = pytest.importorskip("imagedescriber_wx")
dialogs_wx = pytest.importorskip("dialogs_wx")

Frame = imagedescriber_wx.ImageDescriberFrame
Options = dialogs_wx.ProcessingOptionsDialog


# ----- the Geocode setting ----- #

@pytest.mark.parametrize("config, expected", [
    ({"geocode_enabled": False, "metadata": {"geocoding": {"enabled": True}}}, False),
    ({"geocode_enabled": True}, True),
    ({"metadata": {"geocoding": {"enabled": True}}}, True),
    ({}, False),
])
def test_a_saved_off_stays_off(config, expected):
    assert dialogs_wx.geocode_setting(config) is expected


# ----- tab keys, without a window ----- #

class _Notebook:
    def __init__(self, labels):
        self.labels = labels
        self.selected = None

    def GetPageCount(self):
        return len(self.labels)

    def GetPageText(self, page):
        return self.labels[page]

    def SetSelection(self, page):
        self.selected = page

    def GetPage(self, page):
        return f"page {page}"


class _Key:
    def __init__(self, code, alt=True, ctrl=False, shift=False):
        self.code, self.alt, self.ctrl, self.shift = code, alt, ctrl, shift
        self.skipped = False

    def GetKeyCode(self): return self.code
    def AltDown(self): return self.alt
    def ControlDown(self): return self.ctrl
    def ShiftDown(self): return self.shift
    def MetaDown(self): return False
    def Skip(self): self.skipped = True


def _dialog():
    dlg = SimpleNamespace(notebook=_Notebook(["&General", "A&I Model"]))
    dlg._tab_for_key = lambda code: Options._tab_for_key(dlg, code)
    dlg._focus_first_control = lambda panel: dlg.__dict__.setdefault("focused", panel)
    return dlg


@pytest.mark.skipif(sys.platform == "darwin", reason="Option+letter types a character on the Mac")
@pytest.mark.parametrize("letter, page", [("G", 0), ("I", 1), ("g", 0)])
def test_alt_letter_opens_its_tab_and_focuses_into_it(monkeypatch, letter, page):
    monkeypatch.setattr(wx, "CallAfter", lambda fn, *a: fn(*a))
    dlg = _dialog()
    key = _Key(ord(letter))
    Options._on_tab_mnemonic(dlg, key)
    assert dlg.notebook.selected == page
    assert dlg.focused == f"page {page}"
    assert not key.skipped


@pytest.mark.parametrize("key", [_Key(ord("O")), _Key(ord("G"), alt=False),
                                 _Key(ord("G"), ctrl=True), _Key(ord("G"), shift=True)])
def test_other_keys_pass_through(key):
    dlg = _dialog()
    Options._on_tab_mnemonic(dlg, key)
    assert dlg.notebook.selected is None and key.skipped


# ----- focus after a failed save, with no progress window ----- #

class _Control:
    def __init__(self):
        self.focused = 0

    def SetFocus(self): self.focused += 1
    def IsTopLevel(self): return False
    def IsShownOnScreen(self): return True
    def IsEnabled(self): return True
    def AcceptsFocus(self): return True


def test_a_quick_save_failing_returns_focus_to_the_editor(monkeypatch):
    """Typed text in the editor and Ctrl+S: an unchanged workspace takes the quick save,
    with no progress window, and focus went to the image tree (5 of 5)."""
    editor, tree = _Control(), _Control()
    monkeypatch.setattr(wx.Window, "FindFocus", staticmethod(lambda: editor))
    monkeypatch.setattr(imagedescriber_wx, "show_error", lambda *a, **k: None)
    monkeypatch.setattr(wx, "CallAfter", lambda fn, *a, **k: fn(*a, **k))
    frame = SimpleNamespace(_progress_pump_depth=0, _focus_before_progress=None,
                            image_list=tree, batch_progress_dialog=None,
                            IsBeingDeleted=lambda: False, _NO_FOCUS=Frame._NO_FOCUS,
                            IsTopLevel=lambda: True)
    frame._save_error_text = Frame._save_error_text
    frame._focus_after_save_error = lambda target: Frame._focus_after_save_error(frame, target)
    frame._focus_current_mode = lambda: tree.SetFocus()

    Frame._report_save_error(frame, "Trip.idtw", PermissionError(13, "Access is denied"))
    assert editor.focused == 1 and tree.focused == 0


# ----- the real dialog (CI and the test VM) ----- #

@pytest.mark.skipif(sys.platform == "darwin", reason="Windows mnemonics")
def test_the_real_dialog_opens_each_tab_by_its_key(monkeypatch):
    """Through the dialog's own event handler, as a key press arrives: this fails if the
    hook isn't bound. Focus goes to the tab's first control: Skip images on General, the
    provider on AI Model."""
    app = wx.App.Get() or wx.App(False)
    focused = []
    monkeypatch.setattr(wx, "CallAfter", lambda fn, *a: fn(*a))
    dlg = Options({}, parent=None)
    monkeypatch.setattr(Options, "_focus_first_control",
                        staticmethod(lambda panel: focused.append(Options._first_control(panel))))
    try:
        for letter, page, first in (("I", 1, "provider_choice"), ("G", 0, "skip_existing_cb")):
            event = wx.KeyEvent(wx.wxEVT_CHAR_HOOK)
            event.SetKeyCode(ord(letter))
            event.SetAltDown(True)
            event.SetEventObject(dlg)
            dlg.GetEventHandler().ProcessEvent(event)
            assert dlg.notebook.GetSelection() == page
            assert focused[-1] is getattr(dlg, first)
    finally:
        dlg.Destroy()
        assert app is not None
