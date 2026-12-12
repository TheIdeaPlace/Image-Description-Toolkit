"""A save never writes a workspace into another one without the person's say-so.

Found in 4.9.2 acceptance testing: load the same folder into a new workspace, start
processing, and press Enter at each prompt. The proposed name is the folder's, so the save
went into the earlier bundle and replaced its descriptions with the new workspace's empty
ones, silently. The fix is one guard in gui_workspace_to_bundle, which every save goes
through. These tests need no window and no wxPython; the GUI flow is in
test_bundle_overwrite_guard_gui.py.
"""

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT), str(_ROOT / "imagedescriber")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from idt_core.gui_bridge import BundleExistsError, gui_workspace_to_bundle  # noqa: E402
from idt_core.workspace import Workspace  # noqa: E402
from imagedescriber.workspace_manager import (  # noqa: E402
    bundle_exists, bundle_path_for, existing_bundle_for_source, unused_bundle_name,
)

pytestmark = pytest.mark.unit


def _gui_dict(photo: Path, description: str = "", desc_id: str = "") -> dict:
    descriptions = []
    if description:
        # Each description its own id unless the test says otherwise (an edit keeps its id).
        descriptions = [{"id": desc_id or description, "text": description, "model": "m",
                         "prompt_style": "narrative",
                         "created": "2026-12-11T10:00:00", "provider": "ollama"}]
    return {"directory_paths": [str(photo.parent)], "items": {str(photo): {
        "file_path": str(photo), "item_type": "image", "descriptions": descriptions}}}


# ----- "merge": Yes to "Save into it?" adds and removes nothing ----- #

def test_merge_keeps_what_was_there_and_adds_this_workspaces(tmp_path, photo):
    root = tmp_path / "idt"
    gui_workspace_to_bundle(_gui_dict(photo, "A red door."), root / "Pics", copy_images=False,
                            existing="refuse")
    gui_workspace_to_bundle(_gui_dict(photo), root / "Pics", copy_images=False,
                            existing="merge")
    assert "A red door." in _description_in(root / "Pics.idtw"), "an empty save blanks nothing"
    gui_workspace_to_bundle(_gui_dict(photo, "A blue door."), root / "Pics", copy_images=False,
                            existing="merge")
    saved = _description_in(root / "Pics.idtw")
    assert "A red door." in saved and "A blue door." in saved


def test_merge_takes_an_edited_description(tmp_path, photo):
    root = tmp_path / "idt"
    gui_workspace_to_bundle(_gui_dict(photo, "A red door.", desc_id="d1"), root / "Pics",
                            copy_images=False, existing="refuse")
    gui_workspace_to_bundle(_gui_dict(photo, "A red door, ajar.", desc_id="d1"), root / "Pics",
                            copy_images=False, existing="merge")
    saved = _description_in(root / "Pics.idtw")
    assert "A red door, ajar." in saved and '"A red door."' not in saved


def test_merge_keeps_both_workspaces_folders(tmp_path, photo):
    root = tmp_path / "idt"
    other = tmp_path / "Other" / "b.jpg"
    other.parent.mkdir()
    other.write_bytes(b"\xff\xd8\xff\xd9")
    gui_workspace_to_bundle(_gui_dict(other, "A cat."), root / "Pics", copy_images=False,
                            existing="refuse")
    ws = gui_workspace_to_bundle(_gui_dict(photo, "A dog."), root / "Pics", copy_images=False,
                                 existing="merge")
    folders = {Path(s["path"]).name for s in Workspace.open(ws.path).sources}
    assert folders == {"Other", "Pics"}


def test_replace_still_writes_this_workspaces_descriptions(tmp_path, photo):
    """The open workspace saved onto its own bundle: a deleted description stays deleted."""
    root = tmp_path / "idt"
    gui_workspace_to_bundle(_gui_dict(photo, "A red door."), root / "Pics", copy_images=False,
                            existing="refuse")
    gui_workspace_to_bundle(_gui_dict(photo), root / "Pics", copy_images=False,
                            existing="replace")
    assert "A red door." not in _description_in(root / "Pics.idtw")


@pytest.fixture
def photo(tmp_path):
    p = tmp_path / "Pics" / "a.jpg"
    p.parent.mkdir()
    p.write_bytes(b"\xff\xd8\xff\xd9")
    return p


def _description_in(bundle: Path) -> str:
    return "".join(s.read_text(encoding="utf-8") for s in (bundle / "descriptions").rglob("*.json"))


# ----- where a save lands ----- #

@pytest.mark.parametrize("name", ["Trip", "Trip.idtw", "Trip.IDTW"])
def test_bundle_path_for_matches_where_workspace_open_writes(tmp_path, name):
    expected = bundle_path_for(tmp_path, name)
    written = Workspace.open(tmp_path / name).path
    assert written == expected


def test_an_existing_bundle_folder_without_the_extension_is_found(tmp_path):
    """Workspace.open writes into a bundle folder named "Trip" as it is; so must the check."""
    bare = tmp_path / "Trip"
    Workspace.create(bare)            # creates Trip.idtw ...
    (tmp_path / "Trip.idtw").rename(bare)   # ... renamed to a bare folder that is a bundle
    assert Workspace.is_bundle(bare)
    written = Workspace.open(bare).path
    assert bundle_path_for(tmp_path, "Trip") == written == bare.resolve()
    assert bundle_exists(tmp_path, "Trip")


def test_the_first_free_name_is_offered(tmp_path):
    assert unused_bundle_name(tmp_path, "Trip") == "Trip"
    Workspace.create(tmp_path / "Trip")
    assert unused_bundle_name(tmp_path, "Trip") == "Trip (2)"
    Workspace.create(tmp_path / "Trip (2)")
    assert unused_bundle_name(tmp_path, "Trip.idtw") == "Trip (3)"


# ----- the one guard ----- #

def test_a_new_workspace_is_refused_where_one_already_exists(tmp_path, photo):
    root = tmp_path / "idt"
    gui_workspace_to_bundle(_gui_dict(photo, "A red door."), root / "Pics", copy_images=False,
                            existing="refuse")
    with pytest.raises(BundleExistsError):
        gui_workspace_to_bundle(_gui_dict(photo), root / "Pics", copy_images=False,
                                existing="refuse")
    assert "A red door." in _description_in(root / "Pics.idtw"), "the earlier description is kept"


def test_replacing_needs_to_be_asked_for(tmp_path, photo):
    root = tmp_path / "idt"
    gui_workspace_to_bundle(_gui_dict(photo, "A red door."), root / "Pics", copy_images=False,
                            existing="refuse")
    gui_workspace_to_bundle(_gui_dict(photo, "A blue door."), root / "Pics", copy_images=False,
                            existing="replace")
    assert "A blue door." in _description_in(root / "Pics.idtw")


def test_every_caller_has_to_say_what_it_expects(tmp_path, photo):
    with pytest.raises(TypeError):
        gui_workspace_to_bundle(_gui_dict(photo), tmp_path / "X")     # no existing=
    with pytest.raises(ValueError):
        gui_workspace_to_bundle(_gui_dict(photo), tmp_path / "X", existing="overwrite")


# ----- --showgui resumes the workspace for the same folder ----- #

def test_the_workspace_for_this_folder_is_found_to_resume(tmp_path, photo):
    root = tmp_path / "idt"
    ws = Workspace.create(root / "Pics")
    ws.sources = [{"path": str(photo.parent), "recursive": True}]
    ws.save_manifest()
    found = existing_bundle_for_source(root, photo.parent)
    assert found == (ws.path, False)


def test_a_relative_path_finds_the_workspace_too(tmp_path, photo, monkeypatch):
    root = tmp_path / "idt"
    ws = Workspace.create(root / "Pics")
    ws.sources = [{"path": str(photo.parent.resolve()), "recursive": True}]
    ws.save_manifest()
    monkeypatch.chdir(tmp_path)
    assert existing_bundle_for_source(root, Path("Pics")) == (ws.path, False)


@pytest.mark.skipif(sys.platform not in ("win32", "darwin"),
                    reason="Linux file systems are case-sensitive")
def test_a_path_typed_in_other_letter_case_finds_the_workspace(tmp_path, photo):
    root = tmp_path / "idt"
    ws = Workspace.create(root / "Pics")
    ws.sources = [{"path": str(photo.parent), "recursive": True}]
    ws.save_manifest()
    found = existing_bundle_for_source(root, Path(str(photo.parent).upper()))
    # The same folder, though macOS spells it as typed ("PICS.idtw") and compares paths
    # with case, so compare the folders, not the text.
    assert found is not None
    assert found[0].samefile(ws.path) and found[1] is False


def test_a_same_named_workspace_for_another_folder_is_not_resumed(tmp_path, photo):
    root = tmp_path / "idt"
    ws = Workspace.create(root / "Pics")
    ws.sources = [{"path": str(tmp_path / "elsewhere" / "Pics"), "recursive": True}]
    ws.save_manifest()
    assert existing_bundle_for_source(root, photo.parent) is None
    assert existing_bundle_for_source(root, tmp_path / "nothing") is None
