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


def _desc(provider, model="", prompt="", created="2026-12-11T10:00:00", text="A door.",
          **metadata):
    return {"text": text, "provider": provider, "model": model, "prompt_style": prompt,
            "created": created, "metadata": metadata}


@pytest.fixture
def blank(tmp_path):
    """A new workspace, with "narrative" as the prompt a run chose earlier."""
    ws = Workspace.create(tmp_path / "Blank")
    ws.defaults.prompt_name = "narrative"
    return ws


def test_the_newest_description_is_the_one_recorded(blank):
    from idt_core.gui_bridge import record_described_with
    record_described_with(blank, [
        _desc("ollama", "moondream:latest", "brief", "2026-12-11T10:00:00"),
        _desc("openai", "gpt-5-mini", "detailed", "2026-12-01T10:00:00"),
        _desc("", created="2026-12-12T10:00:00", text="Typed by hand."),
    ])
    assert blank.has_any_descriptions
    assert (blank.defaults.provider, blank.defaults.model, blank.defaults.prompt_name) == (
        "ollama", "moondream:latest", "brief")


@pytest.mark.parametrize("recorded", [False, True])
def test_no_descriptions_leaves_the_record_as_it_was(blank, recorded):
    """An empty description records nothing, and doesn't forget an earlier run either."""
    from idt_core.gui_bridge import record_described_with
    before = WorkspaceDefaults(**vars(blank.defaults))
    blank.has_any_descriptions = recorded
    record_described_with(blank, [_desc("ollama", text="  ")])
    assert blank.has_any_descriptions is recorded
    assert blank.defaults == before


def test_newest_is_by_time_not_text(blank):
    """The command line stamps UTC with an offset, ImageDescriber local time without one.
    A description from three hours ago in UTC must not beat one from now in local time."""
    from datetime import datetime, timedelta, timezone
    from idt_core.gui_bridge import record_described_with
    now_local = datetime.now()
    earlier_utc = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    record_described_with(blank, [
        _desc("ollama", "moondream:latest", "brief", earlier_utc),
        _desc("openai", "gpt-5-mini", "detailed", now_local.isoformat()),
    ])
    assert blank.defaults.provider == "openai"


def test_an_imagedescriber_only_provider_isnt_recorded(blank):
    """An MLX workspace would stop `idt describe` ("can't use 'mlx'") rather than carry on."""
    from idt_core.gui_bridge import record_described_with
    record_described_with(blank, [_desc("mlx", "some-mlx-model", "brief")])
    assert not blank.has_any_descriptions, "nothing a later run can carry on with"
    assert blank.defaults.provider != "mlx"
    assert blank.defaults.model != "some-mlx-model"


def test_an_mlx_description_doesnt_hide_an_earlier_one_that_can_carry_on(blank):
    from idt_core.gui_bridge import record_described_with
    record_described_with(blank, [
        _desc("ollama", "moondream:latest", "brief", "2026-12-10T10:00:00"),
        _desc("mlx", "some-mlx-model", "detailed", "2026-12-11T10:00:00"),
    ])
    assert blank.has_any_descriptions
    assert (blank.defaults.provider, blank.defaults.model) == ("ollama", "moondream:latest")


@pytest.mark.parametrize("provider", ["mlx", ""])     # only ImageDescriber; typed by hand
def test_nothing_to_carry_on_with_leaves_the_configured_default(root, trip, monkeypatch,
                                                                 provider):
    """The review's case: with openai configured, an MLX-only or typed-only workspace
    passed "ollama minicpm-v4.6", the factory defaults, to ImageDescriber."""
    cfg = cfg_mod.UserConfig.load()
    cfg.default_provider, cfg.default_model = "openai", "gpt-5-mini"
    _described(root, trip, provider=provider, model="some-model")
    args = _args()
    chosen = cli_main._showgui_choices(trip, args)
    assert chosen is args, "nothing passed on: ImageDescriber's own choice applies"
    ws = Workspace.for_source(root, trip)
    assert cli_main._choose_provider_and_model(_args(), ws, cfg)[0] == "openai"


def test_windows_ai_leaves_the_prompt_alone(blank):
    """Windows AI's descriptions say "none"; a later provider must not inherit it."""
    from idt_core.gui_bridge import record_described_with
    record_described_with(blank, [_desc("windows-ai", "accessible", "none")])
    assert (blank.defaults.provider, blank.defaults.model) == ("windows-ai", "accessible")
    assert blank.defaults.prompt_name == "narrative"


def test_apples_fallback_style_isnt_taken_for_the_chosen_prompt(blank):
    from idt_core.gui_bridge import record_described_with
    record_described_with(blank, [
        _desc("apple", "system", "technical", prompt_fallback_from="artistic")])
    assert blank.defaults.prompt_name == "artistic"


def test_the_command_line_and_imagedescriber_record_alike(tmp_path):
    """One writer: a run recorded by either is read back the same way."""
    from idt_core.gui_bridge import record_described_with
    by_cli = Workspace.create(tmp_path / "Cli")
    by_cli.record_prompt("anthropic", "detailed")
    by_cli.record_described_with("anthropic", "claude-haiku-5-5")
    by_gui = Workspace.create(tmp_path / "Gui")
    record_described_with(by_gui, [_desc("claude", "claude-haiku-5-5", "detailed")])
    pick = lambda ws: (ws.defaults.provider, ws.defaults.model, ws.defaults.prompt_name)
    assert pick(by_cli) == pick(by_gui) == ("claude", "claude-haiku-5-5", "detailed")
    assert cli_main._cli_provider(by_cli.defaults.provider) == "anthropic"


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


def test_an_older_mlx_workspace_is_left_to_imagedescriber(root, trip):
    """Saved as MLX by an earlier 4.9 ImageDescriber: --showgui opens it rather than stop
    with "can't use 'mlx'"."""
    ws = Workspace.open(_described(root, trip).path)
    ws.defaults.provider, ws.defaults.model = "mlx", "some-mlx-model"
    ws.has_any_descriptions = True
    ws.save_manifest()
    args = _args()
    assert cli_main._showgui_choices(trip, args) is args


def test_the_checkpointer_records_only_a_picture_whose_newest_can_carry_on():
    from idt_core.gui_bridge import _newest_with_text
    older = _desc("ollama", "moondream:latest", created="2026-12-10T10:00:00")
    newer = _desc("mlx", "some-mlx-model", created="2026-12-11T10:00:00")
    blank_text = _desc("openai", "gpt-5-mini", created="2026-12-12T10:00:00", text=" ")
    assert _newest_with_text([older, newer, blank_text]) is newer
    assert _newest_with_text([]) is None


# ----- geocoding is carried on with the model (4.9.2 build 4) ----- #

@pytest.mark.parametrize("given, recorded, known, described, expected", [
    (True, False, True, True, True), (False, True, True, True, False),   # what's typed wins
    (None, True, True, True, True), (None, False, True, True, False),    # else the workspace's
    (None, True, True, False, None),                                     # once it has descriptions
    (None, False, False, True, None),     # saved before 4.9.2: False may mean "unrecorded"
])
def test_geocoding_resolves_like_the_model(blank, given, recorded, known, described, expected):
    blank.geocode_enabled, blank.geocode_known = recorded, known
    blank.has_any_descriptions = described
    assert cli_main._resolve_geocode(_args(geocode=given), blank) is expected


def test_a_save_from_imagedescriber_records_whether_it_geocoded(blank):
    from idt_core.gui_bridge import record_described_with
    record_described_with(blank, [_desc("ollama", "moondream:latest")])   # before 4.9.2
    assert blank.geocode_known is False, "an older description doesn't say"
    record_described_with(blank, [_desc("ollama", "moondream:latest", geocode=True)])
    assert (blank.geocode_enabled, blank.geocode_known) == (True, True)
    record_described_with(blank, [_desc("ollama", "moondream:latest", geocode=False)])
    assert (blank.geocode_enabled, blank.geocode_known) == (False, True)
    blank.save_manifest()
    reopened = Workspace.open(blank.path)
    assert reopened.geocode_known is True


def test_an_older_workspace_leaves_geocoding_to_imagedescriber(root, trip, monkeypatch):
    """A workspace ImageDescriber saved before 4.9.2 says geocode_enabled False whether or
    not it geocoded, so --showgui passes neither flag and Processing Options decides."""
    ws = Workspace.open(_described(root, trip).path)
    ws.geocode_enabled, ws.geocode_known = False, False
    ws.save_manifest()
    assert cli_main._showgui_choices(trip, _args(geocode=None)).geocode is None


@pytest.mark.parametrize("recorded, flag", [(True, "--geocode"), (False, "--no-geocode")])
def test_showgui_passes_the_workspaces_geocoding_on(root, trip, monkeypatch, recorded, flag):
    ws = Workspace.open(_described(root, trip).path)
    ws.record_geocode(recorded)
    ws.save_manifest()
    ran = []
    monkeypatch.setattr(cli_main, "_resolve_gui_launch", lambda: ["ImageDescriber"])
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda cmd, *a, **k: ran.append(cmd)
                        or SimpleNamespace(returncode=0))
    with pytest.raises(SystemExit):
        cli_main._launch_gui_describe(trip, cli_main._showgui_choices(trip, _args(geocode=None)))
    assert flag in ran[0]
    assert ({"--geocode", "--no-geocode"} - {flag}).isdisjoint(ran[0])


def test_without_a_workspace_imagedescribers_own_geocoding_applies(root, trip, monkeypatch):
    ran = []
    monkeypatch.setattr(cli_main, "_resolve_gui_launch", lambda: ["ImageDescriber"])
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda cmd, *a, **k: ran.append(cmd)
                        or SimpleNamespace(returncode=0))
    with pytest.raises(SystemExit):
        cli_main._launch_gui_describe(trip, cli_main._showgui_choices(trip, _args(geocode=None)))
    assert "--geocode" not in ran[0] and "--no-geocode" not in ran[0]


def test_the_command_line_takes_no_geocode():
    parser = cli_main.build_parser()
    ns = parser.parse_args(["describe", "x", "--no-geocode"])
    assert ns.geocode is False
    assert parser.parse_args(["describe", "x"]).geocode is None


# ----- one space before the first word is dropped ----- #

@pytest.mark.parametrize("raw, tidy", [
    (" The image depicts a door.", "The image depicts a door."),
    ("\n\n The image depicts a door.  ", "The image depicts a door."),
    ("    indented code", "    indented code"),        # deeper indentation kept (#424)
    ("  two spaces kept", "  two spaces kept"),
    (" ", ""),
])
def test_one_space_before_the_first_word_is_dropped(raw, tidy):
    from idt_core.workspace import tidy_description_text
    assert tidy_description_text(raw) == tidy


# --------------------------------------------------------------------------- #
# Options ImageDescriber can't be given are refused, not dropped (#468)        #
# --------------------------------------------------------------------------- #

_REFUSED_CASES = [
    (["--workspace", "Other"], "--workspace"),
    (["--stdin"], "--stdin"),
    (["--project", "x"], "--project"),
    (["--ollama-host", "http://box:11434"], "--ollama-host"),
    (["--think"], "--think"),
    (["--no-think"], "--no-think"),
    (["--temperature", "0.2"], "--temperature"),
    (["--max-tokens", "300"], "--max-tokens"),
    (["--prompt-text", "Say what's there."], "--prompt-text"),
    (["--no-metadata"], "--no-metadata"),
    (["--redescribe"], "--redescribe"),
    (["--limit", "2"], "--limit"),
    (["--embed"], "--embed"),
    (["--no-video"], "--no-video"),
    (["--video-interval", "2"], "--video-interval"),
    (["--no-export"], "--no-export"),
    (["--show-descriptions"], "--show-descriptions"),
]


def _parse(*extra, source="Trip"):
    return cli_main.build_parser().parse_args(["describe", source, "--showgui", *extra])


def test_every_refused_option_is_a_describe_option():
    """The table names real flags, so a renamed option can't slip through."""
    flags = {s for a in cli_main.build_parser()._subparsers._group_actions[0]
             .choices["describe"]._actions for s in a.option_strings}
    assert {flag for flag, _given in cli_main._SHOWGUI_REFUSED} <= flags


def test_defaults_refuse_nothing():
    assert cli_main._showgui_refused_options(_parse()) == []


def test_what_imagedescriber_takes_is_not_refused():
    args = _parse("--provider", "claude", "--model", "claude-fable-5-2", "--prompt",
                  "narrative", "--no-geocode", "--copy-originals", "--quiet")
    assert cli_main._showgui_refused_options(args) == []


@pytest.mark.parametrize("extra,flag", _REFUSED_CASES, ids=[f for _e, f in _REFUSED_CASES])
def test_each_option_is_refused(extra, flag):
    assert cli_main._showgui_refused_options(_parse(*extra)) == [flag]


def test_stdin_by_dash_is_refused():
    assert cli_main._showgui_refused_options(_parse(source="-")) == ["--stdin"]


def test_the_run_stops_with_a_usage_error_before_anything_opens(trip, monkeypatch, capsys):
    launched = []
    monkeypatch.setattr(cli_main, "_launch_gui_describe", lambda *a: launched.append(a))
    monkeypatch.setattr(cli_main, "_cmd_describe_stdin", lambda *a: launched.append(a))
    args = _parse("--limit", "2", "--embed", "--temperature", "0", source=str(trip))
    with pytest.raises(SystemExit) as stop:
        cli_main.cmd_describe(args)
    assert stop.value.code == cli_main.EXIT_USAGE
    assert launched == []
    err = capsys.readouterr().err
    assert "--showgui can't use --temperature, --limit and --embed." in err
    assert "run without --showgui" in err


def test_showgui_with_stdin_no_longer_reads_stdin(monkeypatch, capsys):
    read = []
    monkeypatch.setattr(cli_main, "_cmd_describe_stdin", lambda *a: read.append(a))
    with pytest.raises(SystemExit):
        cli_main.cmd_describe(_parse(source="-"))
    assert read == []


@pytest.mark.parametrize("items,text", [([], ""), (["a"], "a"), (["a", "b"], "a and b"),
                                        (["a", "b", "c"], "a, b and c")])
def test_and_list(items, text):
    assert cli_main._and_list(items) == text


def test_every_describe_option_is_passed_refused_or_harmless():
    """A new describe option has to be put somewhere, or --showgui would drop it
    without a word again (#468)."""
    desc = cli_main.build_parser()._subparsers._group_actions[0].choices["describe"]
    by_flag = {s: a.dest for a in desc._actions for s in a.option_strings}
    refused = {by_flag[flag] for flag, _given in cli_main._SHOWGUI_REFUSED}
    passed = {"provider", "model", "prompt", "geocode", "copy_originals"}  # _launch_gui_describe
    harmless = {"help", "source", "showgui", "quiet"}
    unplaced = {a.dest for a in desc._actions} - refused - passed - harmless
    assert not unplaced, f"--showgui neither passes nor refuses: {sorted(unplaced)}"


def test_a_provider_without_a_model_gets_that_providers_model(root, trip):
    """No described workspace: ImageDescriber would pair --provider openai with its
    own default model, an Ollama one (#468)."""
    chosen = cli_main._showgui_choices(trip, _args(provider="openai"))
    assert chosen.provider == "openai"
    assert chosen.model and chosen.model != "minicpm-v4.6"


def test_a_typed_model_without_a_workspace_is_left_alone(root, trip):
    args = _args(provider="openai", model="gpt-6-luna")
    assert cli_main._showgui_choices(trip, args) is args
