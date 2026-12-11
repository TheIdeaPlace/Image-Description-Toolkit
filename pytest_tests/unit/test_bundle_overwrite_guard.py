"""Saving under an existing workspace name asks first; the automatic save never overwrites.

Found in 4.9.2 acceptance testing: load the same folder into a new workspace, start
processing, and press Enter at each prompt. The proposed name is the folder's, so the save
went into the earlier bundle and replaced its descriptions with the new workspace's empty
ones, silently. The same was true of the automatic save after a batch.
"""

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT), str(_ROOT / "imagedescriber")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from imagedescriber.workspace_manager import (  # noqa: E402
    bundle_exists, bundle_path_for, unused_bundle_name,
)

pytestmark = pytest.mark.unit


def _bundle(parent: Path, name: str) -> Path:
    path = parent / f"{name}.idtw"
    path.mkdir(parents=True)
    (path / "manifest.json").write_text("{}", encoding="utf-8")
    return path


def test_the_bundle_path_adds_idtw_once(tmp_path):
    assert bundle_path_for(tmp_path, "Trip") == tmp_path / "Trip.idtw"
    assert bundle_path_for(tmp_path, "Trip.idtw") == tmp_path / "Trip.idtw"
    assert bundle_path_for(tmp_path, "Trip.IDTW") == tmp_path / "Trip.IDTW"


def test_an_existing_bundle_is_seen_with_or_without_the_extension(tmp_path):
    _bundle(tmp_path, "Trip")
    assert bundle_exists(tmp_path, "Trip")
    assert bundle_exists(tmp_path, "Trip.idtw")
    assert not bundle_exists(tmp_path, "Other")


def test_the_first_free_name_is_offered(tmp_path):
    assert unused_bundle_name(tmp_path, "Trip") == "Trip"
    _bundle(tmp_path, "Trip")
    assert unused_bundle_name(tmp_path, "Trip") == "Trip (2)"
    _bundle(tmp_path, "Trip (2)")
    assert unused_bundle_name(tmp_path, "Trip.idtw") == "Trip (3)"


def test_saving_under_the_free_name_keeps_the_earlier_descriptions(tmp_path):
    """The data-loss case itself: a second workspace for the same folder, saved under the
    name the automatic save now picks, leaves the first bundle's description alone."""
    from idt_core.gui_bridge import gui_workspace_to_bundle

    photo = tmp_path / "Pics" / "a.jpg"
    photo.parent.mkdir()
    photo.write_bytes(b"\xff\xd8\xff\xd9")
    described = {"directory_paths": [str(photo.parent)], "items": {str(photo): {
        "file_path": str(photo), "item_type": "image",
        "descriptions": [{"id": "1", "text": "A red door.", "model": "m", "prompt_style": "narrative",
                          "created": "2026-12-11T10:00:00", "provider": "ollama"}]}}}
    empty = {"directory_paths": [str(photo.parent)], "items": {str(photo): {
        "file_path": str(photo), "item_type": "image", "descriptions": []}}}
    root = tmp_path / "idt"
    first = gui_workspace_to_bundle(described, root / "Pics", copy_images=False)
    second = gui_workspace_to_bundle(empty, root / unused_bundle_name(root, "Pics"),
                                     copy_images=False)
    assert second.path.name == "Pics (2).idtw"
    sidecars = list((first.path / "descriptions").rglob("*.json"))
    assert sidecars and "A red door." in sidecars[0].read_text(encoding="utf-8")


wx = pytest.importorskip("wx", reason="wxPython not installed in this environment")


class _FakeDialog:
    shown = []
    answer = None

    def __init__(self, parent, message, caption, style):
        self.message, self.caption, self.style = message, caption, style

    def ShowModal(self):
        _FakeDialog.shown.append(self)
        return _FakeDialog.answer

    def Destroy(self):
        pass


@pytest.fixture
def frame_class(monkeypatch):
    import imagedescriber_wx
    _FakeDialog.shown = []
    monkeypatch.setattr(imagedescriber_wx.wx, "MessageDialog", _FakeDialog)
    return imagedescriber_wx.ImageDescriberFrame


class _Self:
    workspace_file = None


def test_replacing_asks_with_no_as_the_default(frame_class, tmp_path):
    _bundle(tmp_path, "Trip")
    _FakeDialog.answer = wx.ID_NO
    assert frame_class._confirm_replace_bundle(_Self(), "Trip", str(tmp_path)) is False
    dlg = _FakeDialog.shown[-1]
    assert dlg.style & wx.NO_DEFAULT and dlg.style & wx.YES_NO
    assert "Trip" in dlg.message and "Replace it?" in dlg.message
    _FakeDialog.answer = wx.ID_YES
    assert frame_class._confirm_replace_bundle(_Self(), "Trip", str(tmp_path)) is True


def test_saving_the_open_workspace_onto_itself_is_not_asked(frame_class, tmp_path):
    me = _Self()
    me.workspace_file = _bundle(tmp_path, "Trip")
    assert frame_class._confirm_replace_bundle(me, "Trip", str(tmp_path)) is True
    assert _FakeDialog.shown == []


def test_both_save_paths_use_the_guard():
    source = (_ROOT / "imagedescriber" / "imagedescriber_wx.py").read_text(encoding="utf-8")
    prompt = source[source.index("def _prompt_and_create_bundle"):]
    prompt = prompt[:prompt.index("\n    def ", 10)]
    assert "bundle_exists(" in prompt and "_confirm_replace_bundle(" in prompt
    auto = source[source.index("def _auto_save_bundle"):]
    auto = auto[:auto.index("\n    def ", 10)]
    assert "unused_bundle_name(" in auto
