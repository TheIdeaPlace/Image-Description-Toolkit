"""Command-line fixes from the 4.9.0 bug bash that were triaged for later.

#458  stdin mode named the workspace after the wrong folder when folders
      shared a prefix (...\\p\\a and ...\\p\\ab), hung on pictures from two
      drives, and ignored --limit, --embed and --show-descriptions.
#459  --workspace .\\relws (or ./relws) went under the workspace root, not
      the current folder.
#461  idt watch --quiet output reached a pipe only when 8 KB had built up.
#466  idt models with no Ollama said "ollama (0 models available)", status ok.
#470  status --all --json rows had other fields than status --json.
#471  an unreachable network path printed a raw "[WinError 1326]".
#473  "Missing: N referenced original(s)" counted extracted video frames.

Everything here is windowless: the CLI runs in-process with a fake provider.
"""
import io
import json
import os
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import cli.main as cli_main  # noqa: E402
from idt_core.providers.base import DescriptionResult  # noqa: E402

pytestmark = pytest.mark.unit


class FakeProvider:
    def __init__(self, *_a, **_k):
        self.calls = 0

    provider_name = "ollama"
    model_name = "fake"

    def describe(self, image_bytes, mime_type, prompt):
        self.calls += 1
        return DescriptionResult(text=f"A picture, number {self.calls}.",
                                 provider="ollama", model="fake")


def _jpeg(path: Path) -> Path:
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (16, 16), (120, 80, 200)).save(path, "JPEG")
    return path


@pytest.fixture
def idt_home(tmp_path, monkeypatch):
    from idt_core import config as cfg_mod

    root = tmp_path / "wsroot"
    config_file = tmp_path / ".idt" / "config.json"
    config_file.parent.mkdir(parents=True)
    config_file.write_text(json.dumps({"workspace_root": str(root)}), encoding="utf-8")
    monkeypatch.setattr(cfg_mod, "_CONFIG_FILE", config_file)
    monkeypatch.setattr(cli_main, "_make_provider", lambda *a, **k: FakeProvider())
    monkeypatch.setattr(cli_main, "_set_console_title", lambda *_a, **_k: None)
    return root


def run_idt(monkeypatch, *argv) -> int:
    monkeypatch.setattr(sys, "argv", ["idt", *[str(a) for a in argv]])
    try:
        cli_main.main()
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    return 0


DESCRIBE = ("--provider", "ollama", "--model", "fake", "--no-export", "--no-metadata")


def _stdin(monkeypatch, lines):
    data = ("\n".join(str(p) for p in lines) + "\n").encode("utf-8")
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data), encoding="utf-8"))


# --------------------------------------------------------------------------- #
# #458                                                                         #
# --------------------------------------------------------------------------- #

def test_common_ancestor_compares_whole_folder_names(tmp_path):
    p = tmp_path / "p"
    got = cli_main._common_ancestor([p / "a" / "x.jpg", p / "ab" / "y.jpg"])
    assert got == p


def test_common_ancestor_of_one_picture_is_its_folder(tmp_path):
    assert cli_main._common_ancestor([tmp_path / "a" / "x.jpg"]) == tmp_path / "a"


def test_common_ancestor_of_pictures_in_one_folder(tmp_path):
    got = cli_main._common_ancestor([tmp_path / "a" / "x.jpg", tmp_path / "a" / "y.jpg"])
    assert got == tmp_path / "a"


@pytest.mark.skipif(os.name != "nt", reason="UNC paths are Windows-only")
def test_common_ancestor_on_a_share_ignores_case():
    got = cli_main._common_ancestor([Path(r"\\NAS\Photos\2026\a.jpg"),
                                     Path(r"\\nas\photos\2026\b\c.jpg")])
    assert str(got).lower() == r"\\nas\photos\2026"


@pytest.mark.skipif(os.name != "nt", reason="drive letters are Windows-only")
def test_common_ancestor_across_drives_uses_the_first_folder():
    """It used to climb from C:\\ to C:\\ for ever."""
    got = cli_main._common_ancestor([Path(r"C:\pics\a.jpg"), Path(r"D:\more\b.jpg")])
    assert got == Path(r"C:\pics")


def test_stdin_workspace_is_named_for_the_shared_folder(tmp_path, idt_home, monkeypatch):
    p = tmp_path / "p"
    _stdin(monkeypatch, [_jpeg(p / "a" / "x.jpg"), _jpeg(p / "ab" / "y.jpg")])
    assert run_idt(monkeypatch, "describe", "-", *DESCRIBE) == 0
    assert (idt_home / "p.idtw").is_dir()
    assert not (idt_home / "a.idtw").exists()


def test_stdin_mode_takes_limit(tmp_path, idt_home, monkeypatch):
    """--limit counts pictures still to describe, as in folder mode: a second run
    with the same pipe describes the next ones."""
    from idt_core.workspace import Workspace
    pics = [_jpeg(tmp_path / "in" / f"{n}.jpg") for n in "abc"]
    _stdin(monkeypatch, pics)
    assert run_idt(monkeypatch, "describe", "-", "--limit", "2", *DESCRIBE) == 0
    st = Workspace.open(idt_home / "in.idtw").status()
    assert (st["total"], st["described"]) == (3, 2)

    _stdin(monkeypatch, pics)
    assert run_idt(monkeypatch, "describe", "-", "--limit", "2", *DESCRIBE) == 0
    st = Workspace.open(idt_home / "in.idtw").status()
    assert (st["total"], st["described"]) == (3, 3)


def test_stdin_limit_names_the_workspace_from_every_path(tmp_path, idt_home, monkeypatch):
    p = tmp_path / "p"
    _stdin(monkeypatch, [_jpeg(p / "a" / "1.jpg"), _jpeg(p / "a" / "2.jpg"),
                         _jpeg(p / "b" / "3.jpg")])
    assert run_idt(monkeypatch, "describe", "-", "--limit", "2", *DESCRIBE) == 0
    assert (idt_home / "p.idtw").is_dir()
    assert not (idt_home / "a.idtw").exists()


def test_stdin_quiet_embed_keeps_stdout_tab_separated(tmp_path, idt_home, monkeypatch,
                                                      capsys):
    """The embed summary goes to stderr, so a pipe gets only path<TAB>description."""
    _stdin(monkeypatch, [_jpeg(tmp_path / "in" / "a.jpg")])
    rc = run_idt(monkeypatch, "describe", "-", "--quiet", "--embed", *DESCRIBE)
    captured = capsys.readouterr()
    assert rc == 0
    lines = [ln for ln in captured.out.splitlines() if ln]
    assert lines and all(ln.count("\t") == 1 for ln in lines), captured.out
    assert "Embedded 1 image." in captured.err


def test_stdin_mode_shows_descriptions(tmp_path, idt_home, monkeypatch, capsys):
    _stdin(monkeypatch, [_jpeg(tmp_path / "in" / "a.jpg")])
    assert run_idt(monkeypatch, "describe", "-", "--show-descriptions", *DESCRIBE) == 0
    assert "A picture, number 1." in capsys.readouterr().out


def test_stdin_mode_embeds(tmp_path, idt_home, monkeypatch):
    seen = []
    monkeypatch.setattr(cli_main, "_do_embed_workspace",
                        lambda ws, **k: seen.append(ws.path))
    _stdin(monkeypatch, [_jpeg(tmp_path / "in" / "a.jpg")])
    assert run_idt(monkeypatch, "describe", "-", "--embed", *DESCRIBE) == 0
    assert seen == [idt_home / "in.idtw"]


# --------------------------------------------------------------------------- #
# #459                                                                         #
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("typed,bare", [
    ("trip", True), ("my trip", True),
    ("./trip", False), (".\\trip", False), ("sub/trip", False), ("sub\\trip", False),
    ("~/trip", False), ("~", False), ("trip.idtw", False),
    ("D:trip", os.name != "nt"), ("D:\\trip", False), ("my.trip", True), ("trip.", True),
])
def test_bare_name_is_what_was_typed(typed, bare):
    assert cli_main._is_bare_workspace_name(typed) is bare


@pytest.mark.parametrize("typed", ["./relws", ".\\relws"] if os.name == "nt" else ["./relws"])
def test_dot_relative_workspace_lands_in_the_current_folder(typed, tmp_path, idt_home,
                                                            monkeypatch):
    monkeypatch.chdir(tmp_path)
    ws = cli_main._open_or_create_workspace(tmp_path, typed)
    assert ws.path.resolve().parent == tmp_path.resolve()
    assert not idt_home.joinpath("relws.idtw").exists()


@pytest.mark.parametrize("typed", ["./", ".", "..", "~", "~/"])
def test_a_folder_is_refused_as_a_workspace_name(typed, tmp_path, idt_home, monkeypatch,
                                                  capsys):
    """"./" used to crash with "has an empty name"; "~" made <home>.idtw beside the
    home folder."""
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exc:
        cli_main._open_or_create_workspace(tmp_path, typed)
    assert exc.value.code == 2
    assert "is a folder, not a workspace name" in capsys.readouterr().err


def test_bare_name_still_goes_under_the_workspace_root(tmp_path, idt_home):
    ws = cli_main._open_or_create_workspace(tmp_path, "relws")
    assert ws.path.parent == idt_home


def test_download_takes_a_dot_relative_folder(tmp_path, idt_home, monkeypatch):
    monkeypatch.chdir(tmp_path)
    ws = cli_main._resolve_download_workspace("https://example.com/a", "./my-images")
    assert ws.path.resolve().parent == tmp_path.resolve()


# --------------------------------------------------------------------------- #
# #461                                                                         #
# --------------------------------------------------------------------------- #

class _FlushRecorder(io.StringIO):
    """stdout that remembers what had been written at each flush."""

    def __init__(self):
        super().__init__()
        self.flushed = []

    def flush(self):
        self.flushed.append(self.getvalue())
        super().flush()


def test_watch_quiet_flushes_each_line(tmp_path, idt_home, monkeypatch):
    src = tmp_path / "watched"
    _jpeg(src / "a.jpg")
    out = _FlushRecorder()
    monkeypatch.setattr(sys, "stdout", out)

    def stop(_seconds):
        raise KeyboardInterrupt

    import time
    monkeypatch.setattr(time, "sleep", stop)
    rc = run_idt(monkeypatch, "watch", src, "--quiet", "--provider", "ollama",
                 "--model", "fake", "--no-metadata")
    assert rc == 0
    line = f"{src / 'a.jpg'}\tA picture, number 1."
    assert any(line in seen for seen in out.flushed), out.flushed


def test_stdin_quiet_flushes_each_line(tmp_path, idt_home, monkeypatch):
    pic = _jpeg(tmp_path / "in" / "a.jpg")
    _stdin(monkeypatch, [pic])
    out = _FlushRecorder()
    monkeypatch.setattr(sys, "stdout", out)
    assert run_idt(monkeypatch, "describe", "-", "--quiet", *DESCRIBE) == 0
    assert any("A picture, number 1." in seen for seen in out.flushed)


# --------------------------------------------------------------------------- #
# #466                                                                         #
# --------------------------------------------------------------------------- #

def test_models_says_ollama_is_not_running(monkeypatch, capsys):
    from idt_core.providers import ollama as ollama_mod

    def refuse(self, raise_errors=False):
        if raise_errors:
            raise ConnectionError("Failed to connect to Ollama.")
        return []

    monkeypatch.setattr(ollama_mod.OllamaProvider, "list_models", refuse)
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    assert run_idt(monkeypatch, "models", "--provider", "ollama",
                   "--ollama-host", "http://127.0.0.1:59999") == 0
    out = capsys.readouterr().out
    assert "0 models" not in out
    assert "not running at http://127.0.0.1:59999" in out


def test_models_json_marks_ollama_unavailable(monkeypatch, capsys):
    from idt_core.providers import ollama as ollama_mod

    def refuse(self, raise_errors=False):
        raise ConnectionError("Failed to connect to Ollama.")

    monkeypatch.setattr(ollama_mod.OllamaProvider, "list_models", refuse)
    run_idt(monkeypatch, "models", "--provider", "ollama", "--json")
    got = json.loads(capsys.readouterr().out)["ollama"]
    assert got["status"] == "unavailable" and got["models"] == []


def test_ollama_list_models_stays_quiet_by_default():
    """ImageDescriber and the chat picker rely on an empty list, not an error."""
    from idt_core.providers.ollama import OllamaProvider
    p = OllamaProvider(model="x", host="http://127.0.0.1:59999")
    assert p.list_models() == []
    with pytest.raises(ConnectionError):
        p.list_models(raise_errors=True)


# --------------------------------------------------------------------------- #
# #470                                                                         #
# --------------------------------------------------------------------------- #

def test_status_all_rows_match_status(tmp_path, idt_home, monkeypatch, capsys):
    src = tmp_path / "Pics"
    _jpeg(src / "a.jpg")
    assert run_idt(monkeypatch, "describe", src, *DESCRIBE) == 0
    capsys.readouterr()
    bundle = idt_home / "Pics.idtw"

    run_idt(monkeypatch, "status", bundle, "--json")
    one = json.loads(capsys.readouterr().out)
    run_idt(monkeypatch, "status", idt_home, "--all", "--json")
    rows = json.loads(capsys.readouterr().out)
    assert rows == [one]


def test_status_all_text_names_each_workspace(tmp_path, idt_home, monkeypatch, capsys):
    src = tmp_path / "Pics"
    _jpeg(src / "a.jpg")
    run_idt(monkeypatch, "describe", src, *DESCRIBE)
    capsys.readouterr()
    run_idt(monkeypatch, "status", idt_home, "--all")
    out = capsys.readouterr().out
    assert "Pics" in out and "1/    1" in out


# --------------------------------------------------------------------------- #
# #471                                                                         #
# --------------------------------------------------------------------------- #

def _winerror(code, filename=r"\\nas\photos"):
    class WinErr(OSError):
        winerror = code
    return WinErr(13, "raw Windows words", filename)


def test_sign_in_error_is_in_words():
    words = cli_main._error_words(_winerror(1326))
    assert "WinError" not in words
    assert words.startswith(r"Windows needs a user name and password for \\nas\photos.")
    assert words.endswith("(Windows error 1326: raw Windows words)")


def test_another_user_name_is_its_own_message():
    words = cli_main._error_words(_winerror(1219))
    assert "already connected" in words and "sign in" not in words
    assert words.endswith("(Windows error 1219: raw Windows words)")


def test_unreachable_error_is_in_words():
    words = cli_main._error_words(_winerror(67))
    assert words.startswith(r"can't reach \\nas\photos. Check the name,")
    assert words.endswith("(Windows error 67: raw Windows words)")


def test_unnamed_location_still_reads():
    assert "that network location" in cli_main._error_words(_winerror(67, None))


def test_other_errors_are_unchanged():
    assert cli_main._error_words(ValueError("bad value")) == "bad value"
    assert cli_main._error_words(_winerror(5)) == str(_winerror(5))


def test_main_prints_the_words(monkeypatch, capsys):
    def boom(_args):
        raise _winerror(1326)

    monkeypatch.setattr(cli_main, "cmd_status", boom)
    parser = cli_main.build_parser
    monkeypatch.setattr(cli_main, "build_parser", lambda: _with_func(parser(), boom))
    assert run_idt(monkeypatch, "status", r"\\nas\photos") == 1
    assert "Windows needs a user name and password" in capsys.readouterr().err


def _with_func(parser, func):
    parse = parser.parse_args

    def parse_args(*a, **k):
        ns = parse(*a, **k)
        ns.func = func
        return ns

    parser.parse_args = parse_args
    return parser


# --------------------------------------------------------------------------- #
# #473                                                                         #
# --------------------------------------------------------------------------- #

class _Item:
    def __init__(self, parent_video=None):
        self.parent_video = parent_video


@pytest.mark.parametrize("originals,frames,words", [
    (1, 0, "1 original"), (3, 0, "3 originals"), (0, 1, "1 video frame"),
    (0, 4, "4 video frames"), (2, 1, "2 originals and 1 video frame"),
])
def test_missing_words(originals, frames, words):
    missing = [_Item() for _ in range(originals)] + [_Item("clip.mp4") for _ in range(frames)]
    assert cli_main._missing_words(missing) == words


def test_describe_reports_missing_frames_as_frames(tmp_path, idt_home, monkeypatch, capsys):
    src = tmp_path / "Pics"
    _jpeg(src / "a.jpg")
    assert run_idt(monkeypatch, "describe", src, *DESCRIBE) == 0
    from idt_core.workspace import Workspace
    ws = Workspace.open(idt_home / "Pics.idtw")
    frame = _jpeg(ws.derived_dir("frames") / "clip_0001.jpg")
    item = ws.add_image(frame, copy=False)
    item.parent_video = str(src / "clip.mp4")
    ws.save_item(item)
    ws.save_manifest()
    frame.unlink()
    capsys.readouterr()

    run_idt(monkeypatch, "describe", src, *DESCRIBE)
    out = capsys.readouterr().out
    assert "1 video frame not found on disk" in out
    assert "original" not in out.split("Missing:")[1].splitlines()[0]


# --------------------------------------------------------------------------- #
# Second review                                                                #
# --------------------------------------------------------------------------- #

def test_stdin_progress_counts_only_what_will_be_described(tmp_path, idt_home, monkeypatch):
    import idt_core.progress as progress_mod

    totals = []
    real = progress_mod.Progress

    class Recording(real):
        def __init__(self, total, *a, **k):
            totals.append(total)
            super().__init__(total, *a, **k)

    monkeypatch.setattr(progress_mod, "Progress", Recording)
    pics = [_jpeg(tmp_path / "in" / f"{n}.jpg") for n in "abcde"]
    _stdin(monkeypatch, pics)
    assert run_idt(monkeypatch, "describe", "-", "--limit", "2", *DESCRIBE) == 0
    assert totals == [2]


def test_dot_inside_a_bundle_opens_that_bundle(tmp_path, idt_home, monkeypatch):
    from idt_core.workspace import Workspace
    ws = Workspace.create(tmp_path / "t", name="t")
    monkeypatch.chdir(ws.path)
    assert cli_main._workspace_arg_path(".", None).resolve() == ws.path.resolve()


@pytest.mark.parametrize("typed,example", [(".", "./trip"), ("./", "./trip"),
                                           (".\\", ".\\trip"), ("~", "~/trip")])
def test_the_refusal_suggests_a_path_in_that_folder(typed, example, tmp_path, idt_home,
                                                    monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    if typed == ".\\" and os.name != "nt":
        pytest.skip("a backslash is a file name character off Windows")
    with pytest.raises(SystemExit):
        cli_main._workspace_arg_path(typed, None)
    assert f"such as {example!r}" in capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt", reason="a colon is a drive letter on Windows")
def test_a_colon_is_just_a_name_off_windows():
    assert cli_main._is_bare_workspace_name("a:b") is True
