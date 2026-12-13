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
    def __init__(self, top_level=False, shown=True):
        self.focused = 0
        self.top_level = top_level
        self.shown = shown

    def SetFocus(self):
        self.focused += 1

    def Raise(self):
        pass

    def IsTopLevel(self):
        return self.top_level

    def IsShown(self):
        return self.shown

    def IsShownOnScreen(self):
        return self.shown

    def IsEnabled(self):
        return True

    def AcceptsFocus(self):
        return True


def _frame(depth, before, batch=None):
    tree = _Control()
    frame = SimpleNamespace(_progress_pump_depth=depth, _focus_before_progress=before,
                            image_list=tree, batch_progress_dialog=batch,
                            IsBeingDeleted=lambda: False, _NO_FOCUS=Frame._NO_FOCUS,
                            IsTopLevel=lambda: True)
    frame._save_error_text = Frame._save_error_text
    frame._report_save_error = lambda name, exc, focus=Frame._NO_FOCUS: \
        Frame._report_save_error(frame, name, exc, focus)
    frame._focus_after_save_error = lambda target: Frame._focus_after_save_error(frame, target)
    frame._focus_current_mode = lambda: tree.SetFocus()
    return frame, tree


@pytest.fixture
def boxes(monkeypatch):
    """Error boxes shown, and CallAfter run at once (after the box has gone)."""
    shown = []
    monkeypatch.setattr(imagedescriber_wx, "show_error",
                        lambda parent, text, title="": shown.append((parent, text, title)))
    monkeypatch.setattr(wx, "CallAfter", lambda fn, *a, **k: fn(*a, **k))
    # Nothing has focus unless a test says so (a report with no progress window open
    # asks where focus is now).
    monkeypatch.setattr(wx.Window, "FindFocus", staticmethod(lambda: None))
    return shown


def test_the_error_waits_for_the_progress_window_and_focus_comes_back(monkeypatch, boxes):
    later = []
    monkeypatch.setattr(wx, "CallLater", lambda ms, fn, *a: later.append((fn, a)))
    editor = _Control()
    frame, tree = _frame(depth=1, before=editor)

    Frame._report_save_error(frame, "Trip.idtw", _winerror5())
    assert boxes == [] and len(later) == 1, "not over the progress window"

    frame._progress_pump_depth = 0          # the progress window has closed ...
    frame._focus_before_progress = None     # ... and forgot where focus was
    fn, args = later[0]
    fn(*args)                               # the deferred report kept its own copy
    assert len(boxes) == 1
    parent, text, title = boxes[0]
    assert parent is frame and title == "Couldn't Save Workspace"
    assert "check it isn't read-only" in text
    assert editor.focused == 1 and tree.focused == 0, "back where it was"


def test_focus_never_lands_on_the_bare_frame(boxes):
    """The frame is what FindFocus often returns once the save dialogs have closed:
    focusing it again was the state a screen reader couldn't get out of."""
    frame, tree = _frame(depth=0, before=None)
    Frame._focus_after_save_error(frame, frame)
    assert tree.focused == 1


def test_during_a_batch_the_message_is_over_its_window_and_focus_goes_back_to_it(boxes):
    batch = _Control(top_level=True)
    frame, tree = _frame(depth=0, before=None, batch=batch)
    Frame._report_save_error(frame, "Trip.idtw", _winerror5())
    assert boxes[0][0] is batch
    assert batch.focused == 1 and tree.focused == 0


def test_a_file_in_use_is_not_called_read_only():
    exc = PermissionError(13, "The process cannot access the file")
    exc.winerror = 32
    text = Frame._save_error_text("Trip.idtw", exc)
    assert "in use by another program" in text and "read-only" not in text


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


def test_focus_falls_back_to_the_current_modes_list(boxes):
    frame, tree = _frame(depth=0, before=None)
    Frame._report_save_error(frame, "Trip.idtw", OSError(errno.ENOSPC, "No space left"))
    assert tree.focused == 1
