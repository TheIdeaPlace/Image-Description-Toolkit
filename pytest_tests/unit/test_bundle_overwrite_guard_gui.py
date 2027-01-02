"""ImageDescriber's save flow asks before it replaces a workspace, and Enter never does.

The 4.9.2 acceptance finding: load a folder that already has a workspace, start
processing, press Enter at each prompt, and the earlier workspace's descriptions were
gone. These tests drive the real save methods with stand-in dialogs that answer the way a
person pressing keys would. No window is created: the frame is a plain stand-in object and
every dialog is replaced, so these run wherever wxPython is installed.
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

from idt_core.gui_bridge import gui_workspace_to_bundle  # noqa: E402

Frame = imagedescriber_wx.ImageDescriberFrame


# ----- stand-ins ----- #

class _Script:
    """What the person does at each dialog, in order, and what each dialog showed."""

    def __init__(self, parent_dir, names=(), answers=()):
        self.parent_dir = str(parent_dir)
        self.names = list(names)        # per name prompt: None = Enter (accept), str = typed, False = Cancel
        self.answers = list(answers)    # per "Workspace Name Taken": wx.ID_OK (Yes) / ID_CANCEL
        self.proposed = []              # the name each prompt offered
        self.questions = []             # the text of each such question
        self.labels = []                # the buttons' labels


def _install_dialogs(monkeypatch, script):
    class DirDialog:
        def __init__(self, *a, **k): pass
        def ShowModal(self): return wx.ID_OK
        def GetPath(self): return script.parent_dir
        def Destroy(self): pass

    class TextEntryDialog:
        def __init__(self, parent, message, caption="", value=""):
            self.value = value
            script.proposed.append(value)
            self.step = script.names.pop(0)

        def ShowModal(self):
            return wx.ID_CANCEL if self.step is False else wx.ID_OK

        def GetValue(self):
            return self.value if self.step is None else self.step

        def Destroy(self): pass

    class MessageDialog:
        def __init__(self, parent, message, caption="", style=0):
            script.questions.append(message)
            assert caption == "Workspace Name Taken"
            assert style & wx.CANCEL, "Escape needs a Cancel button to act on"
            assert not style & wx.YES_NO, "no way to save into it"

        def SetOKCancelLabels(self, ok, cancel):
            script.labels.append((ok, cancel))
            return True

        def ShowModal(self): return script.answers.pop(0)
        def Destroy(self): pass

    monkeypatch.setattr(wx, "DirDialog", DirDialog)
    monkeypatch.setattr(wx, "TextEntryDialog", TextEntryDialog)
    monkeypatch.setattr(wx, "MessageDialog", MessageDialog)
    monkeypatch.setattr(imagedescriber_wx, "show_error",
                        lambda *a, **k: pytest.fail(f"unexpected error box: {a}"))


def _gui_dict(photo: Path, description: str = "") -> dict:
    descriptions = []
    if description:
        # Each description its own id, as real ones have (a timestamp).
        descriptions = [{"id": description, "text": description, "model": "m",
                         "prompt_style": "narrative",
                         "created": "2026-12-11T10:00:00", "provider": "ollama"}]
    return {"directory_paths": [str(photo.parent)], "items": {str(photo): {
        "file_path": str(photo), "item_type": "image", "descriptions": descriptions}}}


def _frame(photo: Path, root: Path, monkeypatch, description: str = ""):
    """A stand-in for ImageDescriberFrame with what the save methods use, and nothing else."""
    monkeypatch.setattr(imagedescriber_wx, "get_default_workspaces_root", lambda: root)
    frame = SimpleNamespace(
        workspace=SimpleNamespace(directory_paths=[str(photo.parent)],
                                  to_dict=lambda: _gui_dict(photo, description),
                                  items={str(photo): SimpleNamespace(descriptions=[])}),
        workspace_file=None,
        _checkpointer=SimpleNamespace(snapshot_seq=lambda: 0),
        _ensure_workspace=lambda: None,
        _resolve_copy_originals=lambda: False,
        _run_with_progress=lambda stage, total, work: work(lambda *a: None),
        _remember_saved=lambda *a, **k: None,
        _recheckpoint_since=lambda *a: None,
        _propose_workspace_name_from_content=lambda: "Untitled",
        update_window_title=lambda *a: None,
        clear_modified=lambda: None,
        SetStatusText=lambda *a: None,
    )
    frame._confirm_replace_bundle = lambda name, parent: Frame._confirm_replace_bundle(
        frame, name, parent)
    return frame


@pytest.fixture
def photo(tmp_path):
    p = tmp_path / "Pics" / "a.jpg"
    p.parent.mkdir()
    p.write_bytes(b"\xff\xd8\xff\xd9")
    return p


@pytest.fixture
def earlier(tmp_path, photo):
    """An earlier workspace for the same folder, with a description in it."""
    root = tmp_path / "idt"
    gui_workspace_to_bundle(_gui_dict(photo, "A red door."), root / "Pics", copy_images=False,
                            existing="refuse")
    return root


def _description_in(bundle: Path) -> str:
    return "".join(s.read_text(encoding="utf-8") for s in (bundle / "descriptions").rglob("*.json"))


# ----- Save before processing ----- #

def test_enter_enter_enter_keeps_the_earlier_workspace(earlier, photo, monkeypatch):
    """The acceptance finding: Enter at the name, Enter at the question (Yes, a different
    name), Enter at the free name offered. The new workspace goes to "Pics (2)"."""
    script = _Script(earlier, names=[None, None], answers=[wx.ID_OK])
    _install_dialogs(monkeypatch, script)
    frame = _frame(photo, earlier, monkeypatch)

    assert Frame._prompt_and_create_bundle(frame) is True

    assert script.proposed == ["Pics", "Pics (2)"]
    assert "Pics.idtw already exists" in script.questions[0]
    assert script.questions[0].endswith("Save this one under a different name?")
    yes = "Yes" if sys.platform == "darwin" else "&Yes"    # a Mac button has no mnemonic
    assert script.labels == [(yes, "Cancel")]
    assert "A red door." in _description_in(earlier / "Pics.idtw")
    assert Path(frame.workspace_file).name == "Pics (2).idtw"


@pytest.mark.parametrize("answer", ["ID_CANCEL", "ID_CLOSE"])
def test_cancel_or_escape_at_the_question_saves_nothing(earlier, photo, monkeypatch, answer):
    script = _Script(earlier, names=[None], answers=[getattr(wx, answer)])
    _install_dialogs(monkeypatch, script)
    frame = _frame(photo, earlier, monkeypatch)

    assert Frame._prompt_and_create_bundle(frame) is False

    assert sorted(p.name for p in earlier.iterdir()) == ["Pics.idtw"]
    assert "A red door." in _description_in(earlier / "Pics.idtw")
    assert frame.workspace_file is None


def test_there_is_no_way_to_save_into_another_workspace(earlier, photo, monkeypatch):
    """Every way of saving one workspace into another erased the other's descriptions
    somewhere (4.9.2 testing and review), so the question only offers a different name."""
    script = _Script(earlier, names=[None, None], answers=[wx.ID_OK])
    _install_dialogs(monkeypatch, script)
    frame = _frame(photo, earlier, monkeypatch, description="A blue door.")

    assert Frame._prompt_and_create_bundle(frame) is True

    saved = _description_in(earlier / "Pics.idtw")
    assert "A red door." in saved and "A blue door." not in saved
    assert "A blue door." in _description_in(earlier / "Pics (2).idtw")


def test_a_typed_name_that_is_also_taken_is_asked_about_too(earlier, photo, monkeypatch):
    script = _Script(earlier, names=["Pics.idtw", "Mine"], answers=[wx.ID_OK])
    _install_dialogs(monkeypatch, script)
    frame = _frame(photo, earlier, monkeypatch)

    assert Frame._prompt_and_create_bundle(frame) is True

    assert len(script.questions) == 1
    assert Path(frame.workspace_file).name == "Mine.idtw"
    assert "A red door." in _description_in(earlier / "Pics.idtw")


def test_a_free_name_is_not_asked_about(tmp_path, photo, monkeypatch):
    root = tmp_path / "idt"
    script = _Script(root, names=[None])
    _install_dialogs(monkeypatch, script)
    frame = _frame(photo, root, monkeypatch)

    assert Frame._prompt_and_create_bundle(frame) is True
    assert script.questions == []
    assert Path(frame.workspace_file).name == "Pics.idtw"


def test_saving_the_open_workspace_onto_itself_is_not_asked(earlier, photo, monkeypatch):
    frame = _frame(photo, earlier, monkeypatch)
    frame.workspace_file = earlier / "Pics.idtw"
    monkeypatch.setattr(wx, "MessageDialog", lambda *a, **k: pytest.fail("asked"))
    assert Frame._confirm_replace_bundle(frame, "Pics", earlier) == "replace"


# ----- Saving after a batch, without asking ----- #

def test_the_silent_save_after_a_batch_never_lands_in_an_existing_workspace(
        earlier, photo, monkeypatch):
    _install_dialogs(monkeypatch, _Script(earlier))
    frame = _frame(photo, earlier, monkeypatch)

    Frame._auto_save_bundle(frame)

    assert Path(frame.workspace_file).name == "Pics (2).idtw"
    assert "A red door." in _description_in(earlier / "Pics.idtw")


def test_the_interrupted_batch_question_is_skipped_once_for_an_autostart():
    frame = SimpleNamespace(_skip_resume_prompt=True)    # no workspace: asking would fail
    assert Frame.prompt_resume_batch(frame) is None
    assert frame._skip_resume_prompt is False


# ----- A different workspace is never saved over the open one's bundle ----- #

def test_a_new_workspace_forgets_the_bundle_the_last_one_was_saved_in():
    """Load Directory over an open workspace used to keep its path, so the next save wrote
    the new pictures into the old bundle."""
    prop = Frame.__dict__["workspace"]
    titles = []
    frame = SimpleNamespace(workspace_file=Path("Trip.idtw"),
                            update_window_title=lambda *a: titles.append(a))
    first = object()
    prop.fset(frame, first)
    assert frame.workspace_file is None
    assert titles == [("ImageDescriber", "Untitled")]

    frame.workspace_file = Path("Trip.idtw")    # opening a bundle sets it right after
    prop.fset(frame, first)                     # the same workspace again: kept
    assert frame.workspace_file == Path("Trip.idtw")
    assert prop.fget(frame) is first
