"""Findings from 4.9.2 build 3's acceptance testing, through ImageDescriber's own methods.

- A cancelled save at "Save before closing?" went on to close (or open) and lost the work.
- Process Current Image showed an older message naming ~/Documents/idt.
- `idt describe --showgui` kept to a workspace made without "Search subdirectories" and
  missed new photos in subfolders that `idt describe` picks up.

No window: the frame is a stand-in object and every dialog is replaced.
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
import shared.wx_common as wx_common  # noqa: E402

Frame = imagedescriber_wx.ImageDescriberFrame


# ----- a cancelled save stops the close ----- #

def _unsaved(on_save):
    return SimpleNamespace(modified=True, Raise=lambda: None, SetFocus=lambda: None,
                           on_save=on_save)


@pytest.fixture
def answer_yes(monkeypatch):
    monkeypatch.setattr(wx_common, "ask_yes_no_cancel", lambda *a, **k: wx.ID_YES)


def test_yes_then_cancel_in_the_save_window_doesnt_close(answer_yes):
    window = _unsaved(on_save=lambda event: False)
    assert wx_common.ModifiedStateMixin.confirm_unsaved_changes(window) is False


def test_yes_and_a_save_goes_on(answer_yes):
    window = _unsaved(on_save=lambda event: True)
    assert wx_common.ModifiedStateMixin.confirm_unsaved_changes(window) is True


def test_a_save_that_doesnt_say_is_judged_by_whether_it_saved(answer_yes):
    window = _unsaved(on_save=lambda event: None)       # still modified afterwards
    assert wx_common.ModifiedStateMixin.confirm_unsaved_changes(window) is False

    def saves(event):
        window.modified = False
    window.on_save = saves
    assert wx_common.ModifiedStateMixin.confirm_unsaved_changes(window) is True


@pytest.mark.parametrize("answer, expected", [("ID_NO", True), ("ID_CANCEL", False)])
def test_no_discards_and_cancel_stays(monkeypatch, answer, expected):
    monkeypatch.setattr(wx_common, "ask_yes_no_cancel", lambda *a, **k: getattr(wx, answer))
    window = _unsaved(on_save=lambda event: pytest.fail("No and Cancel don't save"))
    assert wx_common.ModifiedStateMixin.confirm_unsaved_changes(window) is expected


def test_imagedescribers_save_says_when_the_save_window_was_cancelled():
    frame = SimpleNamespace(workspace_file=None,
                            _prompt_and_create_bundle=lambda title: False)
    assert Frame.on_save_workspace(frame, None) is False
    frame._prompt_and_create_bundle = lambda title: True
    assert Frame.on_save_workspace(frame, None) is True
    frame.on_save_workspace = lambda event: Frame.on_save_workspace(frame, event)
    assert Frame.on_save(frame, None) is True


@pytest.mark.parametrize("changed", [{}, {"a.jpg": {}}])     # no progress window; one
def test_a_failed_save_into_the_open_workspace_counts_as_not_saved(tmp_path, changed):
    """OneDrive holding a file, or a full disk: the close must not go ahead."""
    from idt_core.workspace import Workspace
    bundle = Workspace.create(tmp_path / "Trip").path
    frame = SimpleNamespace(
        workspace_file=bundle,
        workspace=SimpleNamespace(to_dict=lambda: {"items": {}}),
        _checkpointer=SimpleNamespace(snapshot_seq=lambda: 0),
        _items_needing_save=lambda items: changed,
        _save_bundle=lambda **k: False,
        _run_with_progress=lambda stage, total, work: work(lambda *a: None),
    )
    assert Frame.on_save_workspace(frame, None) is False
    frame._save_bundle = lambda **k: True
    assert Frame.on_save_workspace(frame, None) is True


# ----- one save message for every processing command ----- #

def test_the_message_names_the_real_workspace_folder(monkeypatch, tmp_path):
    shown = []
    monkeypatch.setattr(imagedescriber_wx, "get_default_workspaces_root",
                        lambda: tmp_path / "My workspaces")
    monkeypatch.setattr(wx, "MessageBox", lambda text, *a, **k: shown.append(text) or wx.YES)
    assert Frame._ask_before_choosing_bundle(SimpleNamespace()) is True
    assert str(tmp_path / "My workspaces") in shown[0]
    assert "~/Documents/idt" not in shown[0]


@pytest.mark.parametrize("answer, goes_on", [("YES", True), ("NO", False), ("CANCEL", False)])
def test_escape_backs_out_of_the_message(monkeypatch, answer, goes_on):
    """A Yes/No box on Windows ignores Escape; with Cancel, Escape backs out like No."""
    styles = []
    monkeypatch.setattr(wx, "MessageBox", lambda text, caption, style, *a, **k:
                        styles.append(style) or getattr(wx, answer))
    assert Frame._ask_before_choosing_bundle(SimpleNamespace()) is goes_on
    assert styles[0] & wx.CANCEL


def test_no_processing_command_keeps_its_own_copy_of_the_message():
    source = (_ROOT / "imagedescriber" / "imagedescriber_wx.py").read_text(encoding="utf-8")
    assert source.count("Before processing") == 1
    # One helper asks, after Processing Options (#569); both batch commands call it.
    assert source.count("self._ask_before_choosing_bundle()") == 1
    assert source.count("self._save_new_workspace_before_processing()") >= 2


# ----- --showgui scans subfolders, as idt describe does ----- #

@pytest.mark.parametrize("resume", [None, ("Trip.idtw", False)])
def test_showgui_scans_subfolders_whatever_the_workspace_recorded(resume, tmp_path):
    loads = []
    frame = SimpleNamespace(
        workspace=SimpleNamespace(batch_state=None,
                                  directory_scan_recursive={str(tmp_path): False}),
        workspace_file=Path("Trip.idtw"),
        load_workspace=lambda bundle: None,
        load_directory=lambda path, **k: loads.append(k),
        autostart_batch=lambda **k: None,
    )
    Frame.open_and_autostart(frame, tmp_path, resume)
    assert loads and all(k.get("recursive") is True for k in loads), loads
