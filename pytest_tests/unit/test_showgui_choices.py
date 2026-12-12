"""`idt describe --showgui` carries on with a workspace's provider, model and prompt, as
plain `idt describe` does.

Found in 4.9.2 acceptance testing: --showgui without --model passed nothing on, so
ImageDescriber used its own default model, which the PC didn't have ("model
'minicpm-v4.6' not found"). Plain `idt describe` on the same workspace used the model it
was described with and worked. No window here: the launch itself is replaced.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from cli import main as cli_main  # noqa: E402
from idt_core import config as cfg_mod  # noqa: E402
from idt_core.gui_bridge import gui_workspace_to_bundle  # noqa: E402
from idt_core.workspace import Workspace, WorkspaceDefaults  # noqa: E402

pytestmark = pytest.mark.unit


@pytest.fixture
def root(tmp_path, monkeypatch):
    """The workspace root, with a configured default the workspace must win over."""
    root = tmp_path / "idt"
    cfg = cfg_mod.UserConfig()
    cfg.default_provider, cfg.default_model = "ollama", "minicpm-v4.6"
    cfg.workspace_root = str(root)
    monkeypatch.setattr(cfg_mod.UserConfig, "load", classmethod(lambda cls, *a, **k: cfg))
    return root


@pytest.fixture
def trip(tmp_path):
    folder = tmp_path / "Trip"
    folder.mkdir()
    (folder / "a.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    return folder


def _described(root: Path, folder: Path, provider="ollama", model="moondream:latest",
               prompt="narrative", sources=None) -> Workspace:
    photo = folder / "a.jpg"
    ws = gui_workspace_to_bundle(
        {"directory_paths": [str(folder)], "items": {str(photo): {
            "file_path": str(photo), "item_type": "image", "descriptions": [{
                "id": "1", "text": "A red door.", "model": model, "prompt_style": prompt,
                "created": "2026-12-11T10:00:00", "provider": provider}]}}},
        root / folder.name, copy_images=False, existing="refuse")
    # The provider, model and prompt are left to the save to record from the description.
    ws.sources = [{"path": str(s), "recursive": True} for s in (sources or [folder.resolve()])]
    ws.save_manifest()
    return ws


def test_a_save_from_imagedescriber_records_what_described_it(root, trip):
    ws = Workspace.open(_described(root, trip, provider="claude", model="claude-haiku-5-5",
                                   prompt="detailed").path)
    assert ws.has_any_descriptions
    assert (ws.defaults.provider, ws.defaults.model, ws.defaults.prompt_name) == (
        "claude", "claude-haiku-5-5", "detailed")


def test_the_newest_description_is_the_one_recorded():
    from idt_core.gui_bridge import record_described_with
    ws = SimpleNamespace(has_any_descriptions=False,
                         defaults=WorkspaceDefaults())
    record_described_with(ws, [
        {"text": "Newer.", "provider": "ollama", "model": "moondream:latest",
         "prompt_style": "brief", "created": "2026-12-11T10:00:00"},
        {"text": "Older.", "provider": "openai", "model": "gpt-5-mini",
         "prompt_style": "detailed", "created": "2026-12-01T10:00:00"},
        {"text": "Typed by hand.", "provider": "", "model": "",
         "prompt_style": "", "created": "2026-12-12T10:00:00"},
    ])
    assert ws.has_any_descriptions
    assert (ws.defaults.provider, ws.defaults.model, ws.defaults.prompt_name) == (
        "ollama", "moondream:latest", "brief")


def test_no_descriptions_records_none():
    from idt_core.gui_bridge import record_described_with
    from idt_core.workspace import WorkspaceDefaults
    ws = SimpleNamespace(has_any_descriptions=True, defaults=WorkspaceDefaults())
    record_described_with(ws, [{"text": "  ", "provider": "ollama"}])
    assert ws.has_any_descriptions is False
    assert ws.defaults == WorkspaceDefaults()


def _args(**given):
    base = dict(provider=None, model=None, prompt=None, prompt_text=None, geocode=False,
                copy_originals=None, quiet=True)
    base.update(given)
    return SimpleNamespace(**base)


def test_the_workspaces_model_is_carried_on(root, trip):
    _described(root, trip)
    chosen = cli_main._showgui_choices(trip, _args())
    assert (chosen.provider, chosen.model, chosen.prompt) == (
        "ollama", "moondream:latest", "narrative")


def test_what_is_typed_still_wins(root, trip):
    _described(root, trip)
    chosen = cli_main._showgui_choices(trip, _args(model="llava:7b", prompt="brief"))
    assert (chosen.provider, chosen.model, chosen.prompt) == ("ollama", "llava:7b", "brief")


def test_a_model_is_never_sent_to_another_provider(root, trip):
    """--provider openai on an Ollama workspace: OpenAI's own default, not moondream."""
    _described(root, trip)
    chosen = cli_main._showgui_choices(trip, _args(provider="openai"))
    assert chosen.provider == "openai"
    assert chosen.model and chosen.model != "moondream:latest"


def test_without_a_described_workspace_imagedescriber_chooses(root, trip):
    args = _args()
    assert cli_main._showgui_choices(trip, args) is args


def test_a_same_named_workspace_for_another_folder_is_not_used(root, trip, tmp_path):
    _described(root, trip, sources=[tmp_path / "elsewhere" / "Trip"])
    args = _args()
    assert cli_main._showgui_choices(trip, args) is args


def test_imagedescriber_is_given_the_choice_in_its_own_names(root, trip, monkeypatch):
    """The command line says "anthropic"; ImageDescriber knows Claude as "claude"."""
    _described(root, trip, provider="claude", model="claude-haiku-5-5", prompt="detailed")
    ran = []
    monkeypatch.setattr(cli_main, "_resolve_gui_launch", lambda: ["ImageDescriber"])
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda cmd, *a, **k: ran.append(cmd)
                        or SimpleNamespace(returncode=0))
    with pytest.raises(SystemExit):
        cli_main._launch_gui_describe(trip, cli_main._showgui_choices(trip, _args()))
    cmd = ran[0]
    assert cmd[cmd.index("--provider") + 1] == "claude"
    assert cmd[cmd.index("--model") + 1] == "claude-haiku-5-5"
    assert cmd[cmd.index("--prompt") + 1] == "detailed"


@pytest.mark.parametrize("name, gui", [("anthropic", "claude"), ("windows-ai", "windows-ai"),
                                       ("ollama", "ollama"), ("bogus", "bogus")])
def test_provider_names_for_imagedescriber(name, gui):
    assert cli_main._gui_provider_name(name) == gui
