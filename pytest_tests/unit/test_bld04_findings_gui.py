"""Findings from 4.9.2 build 4's acceptance testing, through ImageDescriber's own methods.

- A failed save's error box was shown from the save thread while the progress window was
  still up, and left focus on the bare frame afterwards (9 of 9 under JAWS and NVDA). Its
  text was Python's exception with doubled backslashes.

No window: the frame is a stand-in object and every dialog is replaced.
"""

import errno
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

Frame = imagedescriber_wx.ImageDescriberFrame


# ----- the message ----- #

def _winerror5():
    exc = PermissionError(13, "Access is denied")
    exc.winerror = 5
    return exc


@pytest.mark.parametrize("exc", [PermissionError(13, "Access is denied"), _winerror5(),
                                 OSError(errno.EACCES, "Permission denied")])
def test_access_denied_is_said_plainly(exc):
    text = Frame._save_error_text("Trip.idtw", exc)
    assert text.startswith("Couldn't save Trip.idtw. ")
    assert "denied access to the workspace folder; check it isn't read-only." in text
    assert "\\\\" not in text and ".tmp" not in text and "WinError" not in text


def test_another_failure_keeps_a_plain_one_line_reason():
    text = Frame._save_error_text("Trip.idtw", OSError(errno.ENOSPC, "No space left on device"))
    assert text == "Couldn't save Trip.idtw: No space left on device."
    text = Frame._save_error_text("Trip.idtw", RuntimeError("first line\nsecond line"))
    assert text == "Couldn't save Trip.idtw: first line."


# ----- shown after the progress window, then focus back ----- #

class _Control:
    def __init__(self):
        self.focused = 0

    def SetFocus(self):
        self.focused += 1

    def IsShownOnScreen(self):
        return True

    def IsEnabled(self):
        return True


def _frame(depth, before):
    tree = _Control()
    frame = SimpleNamespace(_progress_pump_depth=depth, _focus_before_progress=before,
                            image_list=tree, IsBeingDeleted=lambda: False)
    frame._save_error_text = Frame._save_error_text
    frame._report_save_error = lambda name, exc: Frame._report_save_error(frame, name, exc)
    return frame, tree


def test_the_error_waits_for_the_progress_window_and_focus_comes_back(monkeypatch):
    shown, later = [], []
    monkeypatch.setattr(imagedescriber_wx, "show_error",
                        lambda parent, text, title="": shown.append((parent, text, title)))
    monkeypatch.setattr(wx, "CallLater", lambda ms, fn, *a: later.append((fn, a)))
    editor = _Control()
    frame, tree = _frame(depth=1, before=editor)

    Frame._report_save_error(frame, "Trip.idtw", _winerror5())
    assert shown == [] and len(later) == 1, "not over the progress window"

    frame._progress_pump_depth = 0          # the progress window has closed
    fn, args = later[0]
    fn(*args)
    assert len(shown) == 1
    parent, text, title = shown[0]
    assert parent is frame and title == "Couldn't Save Workspace"
    assert "check it isn't read-only" in text
    assert editor.focused == 1 and tree.focused == 0, "back where it was"


@pytest.mark.parametrize("config, given, expected", [
    ({"geocode_enabled": True}, None, True),          # neither flag: the dialog's setting
    ({"metadata": {"geocoding": {"enabled": True}}}, None, True),
    ({}, None, False),
    ({"geocode_enabled": True}, False, False),        # --no-geocode
    ({}, True, True),                                 # --geocode
])
def test_autostart_geocodes_by_imagedescribers_setting_unless_told(config, given, expected):
    """--showgui without --geocode left out the place names ImageDescriber gives, and
    turned its Geocode setting off too (4.9.2 testing)."""
    started = []
    frame = SimpleNamespace(config=dict(config),
                            on_process_all=lambda event, skip_existing, preset_options:
                            started.append(preset_options))
    Frame.autostart_batch(frame, provider="ollama", model="m", geocode=given)
    assert started[0]["geocode_enabled"] is expected
    if given is None:
        assert frame.config == config, "a run without the flag changes no setting"


def test_focus_falls_back_to_the_image_tree(monkeypatch):
    monkeypatch.setattr(imagedescriber_wx, "show_error", lambda *a, **k: None)
    frame, tree = _frame(depth=0, before=None)
    Frame._report_save_error(frame, "Trip.idtw", OSError(errno.ENOSPC, "No space left"))
    assert tree.focused == 1
