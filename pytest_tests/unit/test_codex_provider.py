"""The Codex provider: OpenAI's models on the user's ChatGPT subscription via the `codex` CLI.

Nothing here runs the real CLI or spends any of a subscription. The subprocess tests
swap the program for a small Python script that is handed the real command line and
answers with the JSONL events a real ``codex exec --json`` run printed, recorded in
``pytest_tests/fixtures/codex_exec/`` (Codex 0.172 on a ChatGPT sign-in, 12/14/2026):

* ``describe_ok.jsonl``: thread.started, turn.started, item.completed (agent_message),
  turn.completed (usage).
* ``unsupported_model.jsonl``: a model ChatGPT doesn't offer; an item.completed warning
  (type "error"), then error and turn.failed.
* ``api_key_signin.jsonl``: Codex's home holding an API key (a fake one) instead of a
  ChatGPT sign-in; repeated error events naming api.openai.com, then turn.failed.

So the real Popen, pipes, process tree and kill code are exercised.
"""
import json
import os
import shutil
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from theideaplace_appkit import cli_agents, codex_app_server

from idt_core.providers import catalog, codex
from idt_core.providers.codex import (
    CodexError,
    CodexModelError,
    CodexProvider,
    CodexSignInError,
    build_command,
    run_codex,
)

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_FIXTURES = _ROOT / "pytest_tests" / "fixtures" / "codex_exec"
_IMAGEDESCRIBER = _ROOT / "imagedescriber"
if str(_IMAGEDESCRIBER) not in sys.path:
    sys.path.insert(0, str(_IMAGEDESCRIBER))


def _status(**fields):
    return cli_agents.CodexLoginStatus(**fields)


_CHATGPT = dict(known=True, logged_in=True, method="chatgpt", text="Logged in using ChatGPT")


@pytest.fixture
def signed_in(monkeypatch):
    """Codex found and signed in with ChatGPT; records each sign-in check."""
    checks = []

    def check(executable=None, run=None, timeout=20):
        checks.append(executable)
        return _status(**_CHATGPT, executable=executable or "")

    monkeypatch.setattr(codex, "find_codex", lambda: "codex")
    monkeypatch.setattr(cli_agents, "check_codex_login", check)
    return checks


# ---------------------------------------------------------------------------
# Billing guard: environment, sign-in
# ---------------------------------------------------------------------------

#: Each would move a run off the ChatGPT sign-in or point it at another endpoint.
_OFF_SUBSCRIPTION = ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_ORG_ID", "CODEX_API_KEY",
                     "CODEX_BASE_URL", "AZURE_OPENAI_API_KEY", "AZURE_API_KEY")


def test_child_environment_cannot_reach_an_api_account(monkeypatch):
    for name in _OFF_SUBSCRIPTION:
        monkeypatch.setenv(name, "set-by-test")
    # Windows treats names case-insensitively, so the strip does too.
    monkeypatch.setenv("openai_api_key", "lower-case")
    monkeypatch.setenv("CODEX_HOME", "kept")   # where the sign-in lives
    env = codex._child_env()
    upper = {k.upper() for k in env}
    for name in _OFF_SUBSCRIPTION:
        assert name not in upper
    assert "PATH" in upper and "CODEX_HOME" in upper


def test_find_codex_goes_through_cli_agents(monkeypatch):
    monkeypatch.setattr(cli_agents, "find_codex", lambda: "/opt/homebrew/bin/codex")
    assert codex.find_codex() == "/opt/homebrew/bin/codex"
    assert codex.is_available()
    assert codex.require_codex() == "/opt/homebrew/bin/codex"
    assert codex.require_codex("given") == "given"


def test_an_npm_shim_is_never_run(tmp_path, monkeypatch):
    """Only codex.cmd on PATH: refused, and the message names the fix."""
    shim = tmp_path / "codex.cmd"
    shim.write_text('@node "%~dp0\\node_modules\\@openai\\codex\\bin\\codex.js" %*\n',
                    encoding="utf-8")
    monkeypatch.setattr("shutil.which", lambda name, *a, **k: str(shim))
    monkeypatch.setattr(cli_agents, "codex_native_candidates", lambda: [])
    assert codex.find_codex() is None and not codex.is_available()
    with pytest.raises(CodexError, match="codex login"):
        codex.require_codex()


def test_a_chatgpt_sign_in_is_accepted(signed_in):
    codex.check_subscription()
    assert signed_in == ["codex"]


@pytest.mark.parametrize("fields, words", [
    (dict(known=True, text="Not logged in"), "not signed in"),
    (dict(known=True, logged_in=True, method="api_key",
          text="Logged in using an API key"), "API key"),
    (dict(known=True, logged_in=True, method="other", text="Logged in"), "not a ChatGPT"),
    # Measured: an API key in auth.json makes Codex 0.172 print "API key configured -
    # sk-..." then "Authentication is checked when you send a request."; app-kit reads
    # that as no answer and reports the last line.
    (dict(known=False, problem=cli_agents.NO_ANSWER,
          detail="Authentication is checked when you send a request."), "API key"),
    (dict(known=False, problem=cli_agents.NO_ANSWER, detail="API key configured"), "API key"),
    # Anything else that isn't a ChatGPT sign-in is refused too, and stops a batch.
    (dict(known=False, problem=cli_agents.NO_ANSWER, detail="something odd"),
     "didn't report a ChatGPT sign-in"),
])
def test_anything_but_a_chatgpt_sign_in_is_refused(monkeypatch, fields, words):
    monkeypatch.setattr(cli_agents, "check_codex_login", lambda *a, **k: _status(**fields))
    with pytest.raises(CodexSignInError, match=words) as err:
        codex.check_subscription("codex")
    assert "codex login" in str(err.value)
    assert "sk-" not in str(err.value)


@pytest.mark.parametrize("problem, detail, words", [
    (cli_agents.TIMED_OUT, "30 seconds", "no answer within 30 seconds"),
    (cli_agents.NOT_STARTED, "access denied", "access denied"),
])
def test_a_status_that_cannot_be_read_is_not_a_sign_in_error(monkeypatch, problem, detail,
                                                              words):
    monkeypatch.setattr(cli_agents, "check_codex_login",
                        lambda *a, **k: _status(known=False, problem=problem, detail=detail))
    with pytest.raises(CodexError, match=words) as err:
        codex.check_subscription("codex")
    assert not isinstance(err.value, CodexSignInError)


def test_sign_in_and_model_errors_stop_a_batch():
    from idt_core.pipeline import is_setup_failure

    assert is_setup_failure(CodexSignInError("signed out"))
    assert is_setup_failure(CodexModelError("no such model"))
    assert not is_setup_failure(CodexError("a run failed"))


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------

def test_command_line_is_read_only_ephemeral_and_keeps_the_prompt_off_it():
    cmd = build_command("codex", "gpt-6-luna", "C:/t/image.png", "C:/t/instructions.txt",
                        effort="low")
    assert cmd[:2] == ["codex", "exec"]
    for flag in ("--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config"):
        assert flag in cmd
    assert cmd[cmd.index("--sandbox") + 1] == "read-only"
    assert cmd[cmd.index("--model") + 1] == "gpt-6-luna"
    # Joined: a separate value would let --image swallow the "-" after it.
    assert "--image=C:/t/image.png" in cmd
    assert cmd[-1] == "-", "the prompt is read from standard input"
    assert 'model_instructions_file="C:/t/instructions.txt"' in cmd
    assert 'model_reasoning_effort="low"' in cmd
    # Never: with an API-key sign-in Codex answers it by logging the user out.
    assert not any("forced_login_method" in part for part in cmd)
    assert "--dangerously-bypass-approvals-and-sandbox" not in cmd


def test_no_model_lets_codex_choose():
    cmd = build_command("codex", "", "i.png", "x.txt")
    assert "--model" not in cmd and "-m" not in cmd
    assert not any("model_reasoning_effort" in part for part in cmd)


def test_windows_paths_survive_the_toml_override():
    cmd = build_command("codex", "m", "i.png", "C:\\Users\\A B\\instr.txt")
    assert 'model_instructions_file="C:\\\\Users\\\\A B\\\\instr.txt"' in cmd


@pytest.mark.parametrize("given, effort", [
    ({}, None), ({"effort": "minimal"}, "low"), ({"effort": "high"}, "high"),
    ({"thinking": "off"}, "low"), ({"thinking": "on"}, None),
    ({"thinking": "off", "effort": "medium"}, "medium"),
])
def test_effort_from_generation_settings(given, effort):
    from idt_core.generation import GenerationOptions

    assert codex.describe_settings("m", GenerationOptions(**given)) == effort


def test_unusable_settings_are_noted_not_sent(monkeypatch):
    from idt_core import generation
    from idt_core.generation import GenerationOptions

    noted = []
    monkeypatch.setattr(generation, "note_dropped", lambda *a: noted.append(a[2]))
    codex.describe_settings("m", GenerationOptions(temperature=0.2, max_output_tokens=300))
    assert noted == ["temperature", "max_output_tokens"]


# ---------------------------------------------------------------------------
# A fake codex speaking the recorded protocol
# ---------------------------------------------------------------------------

FAKE_CODEX = textwrap.dedent(r'''
    import json, os, subprocess, sys, time
    argv = sys.argv[1:]
    prompt = sys.stdin.read()
    mode = prompt.split(":", 1)[1].split()[0] if prompt.startswith("MODE:") else "ok"
    record = os.environ.get("IDT_FAKE_CODEX_RECORD")
    image = next((a.split("=", 1)[1] for a in argv if a.startswith("--image=")), "")
    instructions = next((a.split("=", 1)[1] for a in argv
                         if a.startswith("model_instructions_file=")), "")
    if record:
        with open(record, "w", encoding="utf-8") as fh:
            json.dump({"argv": argv, "prompt": prompt, "cwd": os.getcwd(),
                       "env": sorted(k.upper() for k in os.environ),
                       "image": open(image, "rb").read().hex() if image else "",
                       "instructions": open(json.loads(instructions), encoding="utf-8").read()
                                       if instructions else ""}, fh)
    fixtures = os.environ["IDT_FAKE_CODEX_FIXTURES"]
    def out(line):
        sys.stdout.write(line if line.endswith("\n") else line + "\n"); sys.stdout.flush()
    def replay(name):
        for line in open(os.path.join(fixtures, name), encoding="utf-8"):
            if line.strip():
                out(line)
    if mode == "ok":
        replay("describe_ok.jsonl")
    elif mode == "unsupported":
        replay("unsupported_model.jsonl"); sys.exit(1)
    elif mode == "apikey":
        lines = [l for l in open(os.path.join(fixtures, "api_key_signin.jsonl"),
                                 encoding="utf-8") if l.strip()]
        for line in lines[:3]:
            out(line)
        time.sleep(60)          # Codex retrying: the run must not wait for this
        for line in lines[3:]:
            out(line)
    elif mode == "warnfirst":
        # The fixture's websocket fallback warning, an item.completed of type error.
        lines = [l for l in open(os.path.join(fixtures, "api_key_signin.jsonl"),
                                 encoding="utf-8") if '"item.completed"' in l]
        out('{"type":"turn.started"}'); out(lines[0]); time.sleep(60)
    elif mode == "tool":
        out('{"type":"turn.started"}')
        out('{"type":"item.started","item":{"id":"item_1","type":"command_execution",'
            '"command":"dir C:\\\\Users","status":"in_progress"}}')
        time.sleep(60)
        out('{"type":"item.completed","item":{"id":"item_2","type":"agent_message",'
            '"text":"secret file list"}}')
    elif mode == "old":
        sys.stderr.write("error: unexpected argument '--ignore-rules' found\n"); sys.exit(2)
    elif mode == "crash":
        sys.stderr.write("boom from fake codex\n"); sys.exit(3)
    elif mode == "hang":
        out('{"type":"turn.started"}'); time.sleep(120)
    elif mode == "slow":
        out('{"type":"item.completed","item":{"id":"item_0","type":"agent_message",'
            '"text":"Partial."}}')
        time.sleep(120)
    elif mode == "grandchild":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        open(os.environ["IDT_FAKE_CODEX_PID"], "w").write(str(child.pid))
        out('{"type":"item.completed","item":{"id":"item_0","type":"agent_message",'
            '"text":"started"}}')
        time.sleep(120)
    elif mode == "grandchild_done":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        open(os.environ["IDT_FAKE_CODEX_PID"], "w").write(str(child.pid))
        replay("describe_ok.jsonl")
''')


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    """The real command line, run by a fake codex: argv[0] is swapped for the script."""
    script = tmp_path / "fake_codex.py"
    script.write_text(FAKE_CODEX, encoding="utf-8")
    real = codex.build_command

    def command(codex_path, model, image_path, instructions_file, effort=None):
        return [sys.executable, str(script)] + real(
            codex_path, model, image_path, instructions_file, effort=effort)[1:]

    monkeypatch.setattr(codex, "build_command", command)
    monkeypatch.setenv("IDT_FAKE_CODEX_FIXTURES", str(_FIXTURES))
    record = tmp_path / "record.json"
    monkeypatch.setenv("IDT_FAKE_CODEX_RECORD", str(record))
    image = tmp_path / "pic.png"
    image.write_bytes(b"\x89PNG fake")
    return SimpleNamespace(script=script, record=record, image=str(image), tmp=tmp_path)


def _run(fake, mode="ok", **kwargs):
    prompt = f"MODE:{mode}"
    return list(run_codex(prompt, fake.image, "gpt-6-luna", codex="codex", **kwargs))


def test_a_recorded_run_gives_the_answer_and_usage(fake_cli):
    events = _run(fake_cli)
    assert events[0] == ("message", "A small red square sits slightly left of center on a "
                                    "white background.")
    kind, result = events[-1]
    assert kind == "result"
    assert result["text"].startswith("A small red square")
    assert codex.usage_tokens(result["usage"]) == (13318, 18)


def test_the_child_gets_the_prompt_on_stdin_and_a_scrubbed_environment(fake_cli, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-arrive")
    monkeypatch.setenv("CODEX_API_KEY", "should-not-arrive")
    tricky = 'MODE:ok Say "hi" & echo %PATH% | more'
    list(run_codex(tricky, fake_cli.image, "gpt-6-luna", codex="codex"))
    seen = json.loads(fake_cli.record.read_text(encoding="utf-8"))
    assert seen["prompt"] == tricky
    assert not any(tricky in arg for arg in seen["argv"])
    assert "OPENAI_API_KEY" not in seen["env"] and "CODEX_API_KEY" not in seen["env"]
    assert seen["image"] == (b"\x89PNG fake").hex()
    assert seen["instructions"] == codex.DESCRIBE_INSTRUCTIONS
    # An empty scratch folder, removed afterwards: no project's AGENTS.md is read.
    assert Path(seen["cwd"]).name.startswith("idt-codex-")
    assert not Path(seen["cwd"]).exists()


def test_an_unsupported_model_stops_with_a_model_error(fake_cli):
    with pytest.raises(CodexModelError, match="not supported when using Codex with a "
                                              "ChatGPT account"):
        _run(fake_cli, "unsupported")


def test_a_run_on_an_api_key_is_stopped_at_once(fake_cli):
    """Codex retries a refused key for a minute; the first event naming the OpenAI API
    ends the run, as a sign-in error a batch stops on. No part of a key is repeated."""
    started = time.monotonic()
    events = []
    with pytest.raises(CodexSignInError) as err:
        for item in run_codex("MODE:apikey", fake_cli.image, "m", codex="codex"):
            events.append(item)
    assert time.monotonic() - started < 30
    assert events == []
    assert "sk-" not in str(err.value) and "codex login" in str(err.value)


def test_an_api_key_warning_item_also_stops_the_run(fake_cli):
    started = time.monotonic()
    with pytest.raises(CodexSignInError):
        _run(fake_cli, "warnfirst")
    assert time.monotonic() - started < 30


def test_a_run_that_starts_a_command_is_killed(fake_cli, recording_tree):
    """Text in a picture could ask for a command; the run ends before its output can
    come back as a description."""
    started = time.monotonic()
    with pytest.raises(CodexError, match="command_execution") as err:
        _run(fake_cli, "tool")
    assert time.monotonic() - started < 30
    assert not isinstance(err.value, CodexSignInError)
    assert recording_tree[-2:] == ["kill", "close"]


def test_an_older_codex_stops_a_batch(fake_cli):
    from idt_core.pipeline import is_setup_failure

    with pytest.raises(codex.CodexVersionError, match="Update the Codex CLI") as err:
        _run(fake_cli, "old")
    assert is_setup_failure(err.value)


def test_no_result_reports_stderr(fake_cli):
    with pytest.raises(CodexError, match="boom from fake codex"):
        _run(fake_cli, "crash")


def test_timeout_kills_the_run(fake_cli):
    started = time.monotonic()
    with pytest.raises(CodexError, match="did not finish within"):
        _run(fake_cli, "hang", timeout=2)
    assert time.monotonic() - started < 20


def test_closing_the_generator_stops_the_run(fake_cli):
    gen = run_codex("MODE:slow", fake_cli.image, "m", codex="codex")
    started = time.monotonic()
    assert next(gen) == ("message", "Partial.")
    gen.close()
    assert time.monotonic() - started < 20


class _RecordingTree(cli_agents.ProcessTree):
    calls = []

    def popen_kwargs(self):
        _RecordingTree.calls.append("popen_kwargs")
        return super().popen_kwargs()

    def attach(self, process):
        _RecordingTree.calls.append("attach")
        super().attach(process)

    def kill(self):
        _RecordingTree.calls.append("kill")
        super().kill()

    def close(self):
        _RecordingTree.calls.append("close")
        super().close()


@pytest.fixture
def recording_tree(monkeypatch):
    _RecordingTree.calls = []
    monkeypatch.setattr(cli_agents, "ProcessTree", _RecordingTree)
    return _RecordingTree.calls


def test_the_run_is_a_process_tree_closed_when_done(fake_cli, recording_tree):
    _run(fake_cli)
    assert recording_tree[:2] == ["popen_kwargs", "attach"]
    assert recording_tree[-1] == "close" and "kill" not in recording_tree


def test_a_cancel_kills_the_tree(fake_cli, recording_tree):
    gen = run_codex("MODE:slow", fake_cli.image, "m", codex="codex")
    next(gen)
    gen.close()
    assert recording_tree[-2:] == ["kill", "close"]


def test_an_api_key_refusal_kills_the_tree(fake_cli, recording_tree):
    with pytest.raises(CodexSignInError):
        _run(fake_cli, "apikey")
    assert recording_tree[-2:] == ["kill", "close"]


def test_a_program_that_wont_start_closes_the_tree(tmp_path, monkeypatch, recording_tree):
    monkeypatch.setattr(codex, "build_command",
                        lambda *a, **k: [str(tmp_path / "no-such-program.exe")])
    with pytest.raises(CodexError, match="Could not start Codex"):
        list(run_codex("x", "i.png", "m", codex="codex"))
    assert recording_tree[-1] == "close" and "attach" not in recording_tree


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000 | 0x00100000, False, pid)
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 0x102   # WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii") as fh:
            return fh.read().split()[2] != "Z"
    except OSError:
        pass
    import subprocess

    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                           capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


def _wait_gone(pid: int) -> bool:
    deadline = time.monotonic() + 15
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    return not _alive(pid)


def test_a_grandchild_ends_with_a_cancelled_run(fake_cli, monkeypatch):
    """What codex starts ends with it: a Job Object on Windows, a process group elsewhere."""
    pid_file = fake_cli.tmp / "grandchild.pid"
    monkeypatch.setenv("IDT_FAKE_CODEX_PID", str(pid_file))
    gen = run_codex("MODE:grandchild", fake_cli.image, "m", codex="codex")
    assert next(gen) == ("message", "started")
    pid = int(pid_file.read_text(encoding="utf-8"))
    gen.close()
    assert _wait_gone(pid)


def test_a_grandchild_ends_with_a_finished_run(fake_cli, monkeypatch):
    pid_file = fake_cli.tmp / "grandchild.pid"
    monkeypatch.setenv("IDT_FAKE_CODEX_PID", str(pid_file))
    events = _run(fake_cli, "grandchild_done")
    assert events[-1][0] == "result"
    assert _wait_gone(int(pid_file.read_text(encoding="utf-8")))


# ---------------------------------------------------------------------------
# describe()
# ---------------------------------------------------------------------------

def test_describe_returns_the_text_and_tokens(fake_cli, signed_in, monkeypatch):
    monkeypatch.setattr(codex, "default_model", lambda: "gpt-6.2-sol")
    provider = CodexProvider()
    assert provider.model_name == "gpt-6.2-sol"
    result = provider.describe(b"\xff\xd8jpeg", "image/jpeg", "MODE:ok")
    assert result.text.startswith("A small red square")
    assert (result.input_tokens, result.output_tokens) == (13318, 18)
    assert result.provider == "codex" and result.model == "gpt-6.2-sol"
    seen = json.loads(fake_cli.record.read_text(encoding="utf-8"))
    assert seen["image"] == b"\xff\xd8jpeg".hex()
    assert seen["argv"][seen["argv"].index("--model") + 1] == "gpt-6.2-sol"
    # Once when made, once before the request.
    assert len(signed_in) == 2


def test_describe_checks_the_sign_in_before_every_request(signed_in, monkeypatch):
    """Switched to an API key after the batch started: refused before anything is sent."""
    provider = CodexProvider(model="m")
    ran = []
    monkeypatch.setattr(codex, "run_codex", lambda *a, **k: ran.append(1) or iter(()))
    monkeypatch.setattr(cli_agents, "check_codex_login", lambda *a, **k: _status(
        known=True, logged_in=True, method="api_key", text="Logged in using an API key"))
    with pytest.raises(CodexSignInError):
        provider.describe(b"x", "image/png", "describe")
    assert ran == []


def test_a_failure_while_signed_out_becomes_a_sign_in_error(signed_in, monkeypatch):
    provider = CodexProvider(model="m")
    answers = iter([_status(**_CHATGPT), _status(known=True, text="Not logged in")])
    monkeypatch.setattr(cli_agents, "check_codex_login", lambda *a, **k: next(answers))

    def failing(*a, **k):
        raise CodexError("Codex: unexpected status 401 Unauthorized")
        yield  # pragma: no cover

    monkeypatch.setattr(codex, "run_codex", failing)
    with pytest.raises(CodexSignInError, match="not signed in"):
        provider.describe(b"x", "image/png", "describe")


def test_a_failure_while_signed_in_stays_an_ordinary_error(signed_in, monkeypatch):
    provider = CodexProvider(model="m")

    def failing(*a, **k):
        raise CodexError("Codex: usage limit reached")
        yield  # pragma: no cover

    monkeypatch.setattr(codex, "run_codex", failing)
    with pytest.raises(CodexError, match="usage limit") as err:
        provider.describe(b"x", "image/png", "describe")
    assert not isinstance(err.value, CodexSignInError)


def test_an_api_key_run_ends_an_idt_describe_run_after_one_image(fake_cli, signed_in,
                                                                   monkeypatch):
    from PIL import Image

    from idt_core.pipeline import RunOptions, WorkspacePipeline
    from idt_core.workspace import Workspace

    runs = []
    real = codex.run_codex

    def counting(prompt, *a, **k):
        runs.append(1)
        return real("MODE:apikey", *a, **k)

    monkeypatch.setattr(codex, "run_codex", counting)
    src = fake_cli.tmp / "Pics"
    src.mkdir()
    for n in range(4):
        Image.new("RGB", (8, 8), (n * 40, 0, 0)).save(src / f"{n}.jpg", "JPEG")
    ws = Workspace.create(fake_cli.tmp / "WS")
    ws.add_source_folder(src, recursive=True)
    pipeline = WorkspacePipeline(ws, CodexProvider(model="m"))
    events = list(pipeline.run(RunOptions(prompt_name="none", prompt_text="",
                                          extract_metadata=False)))
    assert len(runs) == 1, "the other three images aren't sent"
    assert len(events) == 1 and "API key" in events[0].error
    assert pipeline.halted and pipeline.not_tried == 3


# ---------------------------------------------------------------------------
# Models, through codex app-server and the catalog
# ---------------------------------------------------------------------------

_LISTED = (
    codex_app_server.CodexModel("gpt-6.2-sol", "GPT-6.2-Sol", ("low", "medium"), "low", True),
    codex_app_server.CodexModel("gpt-6-luna", "GPT-6-Luna", ("low",), "low", False),
    codex_app_server.CodexModel("text-only", "Text Only", (), "", False,
                                input_modalities=("text",)),
)


@pytest.fixture
def listed(monkeypatch):
    calls = []

    def list_models(executable=None, **kwargs):
        calls.append(executable)
        return _LISTED

    monkeypatch.setattr(codex_app_server, "list_models", list_models)
    monkeypatch.setattr(codex, "find_codex", lambda: "codex")
    catalog.invalidate("codex")
    yield calls
    catalog.invalidate("codex")


def test_the_live_list_keeps_only_models_that_take_pictures(listed):
    records = codex.list_models_live()
    assert [r["id"] for r in records] == ["gpt-6.2-sol", "gpt-6-luna"]
    assert records[0]["recommended"] and not records[1]["recommended"]
    assert listed == ["codex"]


def test_the_catalog_lists_codex_models_with_their_own_details(listed):
    assert catalog.cached_models("codex") == []           # nothing until it is read
    assert catalog.is_stale("codex")
    entries = catalog.refresh_models("codex")
    assert [e.id for e in entries] == ["gpt-6.2-sol", "gpt-6-luna"]
    first = catalog.cached_models("codex")[0]
    assert first.name == "GPT-6.2-Sol" and first.recommended and first.supports_vision
    assert "ChatGPT plan" in first.description
    assert catalog.model_display_name("codex", "gpt-6-luna") == "GPT-6-Luna"
    # What a picker says: the name, not "new — details unknown".
    assert first.display() == "GPT-6.2-Sol" and first.is_known
    assert not catalog.is_stale("codex")
    assert codex.default_model() == "gpt-6.2-sol"


def test_an_expired_codex_list_is_still_shown(listed, monkeypatch):
    """No built-in list to fall back on, so an old listing beats an empty picker."""
    from idt_core.providers import model_cache

    catalog.refresh_models("codex")
    catalog.invalidate("codex")
    monkeypatch.setattr(catalog, "CACHE_TTL_SECONDS", 0.0)
    path = model_cache.path_for("codex")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["fetched_at"] -= 3600
    path.write_text(json.dumps(data), encoding="utf-8")
    assert [e.id for e in catalog.cached_models("codex")] == ["gpt-6.2-sol", "gpt-6-luna"]
    assert catalog.is_stale("codex")


def test_no_listing_without_codex(monkeypatch):
    monkeypatch.setattr(codex, "find_codex", lambda: None)
    catalog.invalidate("codex")
    assert not catalog.is_stale("codex")
    assert catalog.refresh_models("codex") is None
    assert codex.default_model() == ""


# ---------------------------------------------------------------------------
# Registry, chat, pricing
# ---------------------------------------------------------------------------

def test_registered_as_a_keyless_describe_only_provider():
    from idt_core.keys import requires_api_key
    from idt_core.providers.registry import (
        can_chat, capabilities_for, chat_providers, display_name, runs_on_command_line,
        uses_prompt,
    )

    caps = capabilities_for("codex")
    assert caps.provider == "codex" and display_name("codex") == "Codex"
    assert caps.supports_images and not caps.streaming
    assert not caps.requires_api_key and not requires_api_key("codex")
    assert not can_chat("codex") and "codex" not in chat_providers()
    assert uses_prompt("codex") and runs_on_command_line("codex")
    assert capabilities_for("Codex CLI").provider == "codex"


def test_chat_says_plainly_that_codex_cannot_chat():
    from idt_core.chat.providers import create_chat_provider

    with pytest.raises(ValueError, match="Codex describes pictures but can't chat"):
        create_chat_provider("codex", "gpt-6.2-sol")


def test_priced_as_the_chatgpt_plan():
    """Not "your plan", which the batch window words as "covered by your Claude plan"."""
    from idt_core.pricing import estimate

    assert estimate("codex", "gpt-6.2-sol", 13318, 18) == (None, "ChatGPT plan")
    source = (_IMAGEDESCRIBER / "batch_progress_dialog.py").read_text(encoding="utf-8")
    assert '"ChatGPT plan": "covered by your ChatGPT plan"' in source


# ---------------------------------------------------------------------------
# The command line: --provider, idt models, idt describe
# ---------------------------------------------------------------------------

def test_provider_flag_accepts_codex():
    from cli.main import _provider_arg

    assert _provider_arg("codex") == "codex"
    assert _provider_arg("Codex") == "codex"


def _models_args(**kwargs):
    defaults = dict(provider="codex", json_out=True, refresh=False, all_models=False,
                    ollama_host="http://localhost:11434")
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def test_idt_models_lists_codex_models(listed, signed_in, capsys):
    from cli.main import cmd_models

    cmd_models(_models_args())
    out = json.loads(capsys.readouterr().out)
    assert out == {"codex": {"status": "ok", "models": ["gpt-6.2-sol", "gpt-6-luna"],
                             "note": "gpt-6.2-sol is Codex's default"}}


def test_idt_models_says_codex_is_missing(monkeypatch, capsys):
    from cli.main import cmd_models

    monkeypatch.setattr(codex, "find_codex", lambda: None)
    cmd_models(_models_args())
    entry = json.loads(capsys.readouterr().out)["codex"]
    assert entry["status"] == "unavailable" and "codex login" in entry["error"]


def test_idt_models_refuses_an_api_key_sign_in(monkeypatch, capsys):
    from cli.main import cmd_models

    monkeypatch.setattr(codex, "find_codex", lambda: "codex")
    monkeypatch.setattr(cli_agents, "check_codex_login", lambda *a, **k: _status(
        known=True, logged_in=True, method="api_key", text="Logged in using an API key"))
    cmd_models(_models_args())
    entry = json.loads(capsys.readouterr().out)["codex"]
    assert entry["status"] == "unavailable" and "API key" in entry["error"]


def test_cli_make_provider_exits_cleanly_when_signed_out(monkeypatch, capsys):
    from cli.main import _make_provider

    monkeypatch.setattr(codex, "find_codex", lambda: "codex")
    monkeypatch.setattr(cli_agents, "check_codex_login",
                        lambda *a, **k: _status(known=True, text="Not logged in"))
    with pytest.raises(SystemExit):
        _make_provider("codex", "gpt-6.2-sol", "http://localhost:11434")
    assert "codex login" in capsys.readouterr().err


def test_cli_default_model_is_codex_own(listed):
    from cli.main import _provider_default_model

    assert _provider_default_model("codex") == "gpt-6.2-sol"


# ---------------------------------------------------------------------------
# ImageDescriber: pickers and error kinds (no windows)
# ---------------------------------------------------------------------------

def test_imagedescriber_offers_codex_only_when_installed(monkeypatch):
    import ai_providers

    monkeypatch.setattr(ai_providers._codex_provider, "is_available", lambda: True)
    assert dict(ai_providers.provider_picker_choices()).get("codex") == \
        "OpenAI (ChatGPT plan, via Codex)"
    assert ai_providers.provider_key("OpenAI (ChatGPT plan, via Codex)") == "codex"
    assert ai_providers.provider_key("Codex") == "codex"     # the name before #578
    monkeypatch.setattr(ai_providers._codex_provider, "is_available", lambda: False)
    assert "codex" not in dict(ai_providers.provider_picker_choices())


def test_imagedescriber_chat_leaves_codex_out(monkeypatch):
    import ai_providers

    monkeypatch.setattr(ai_providers._codex_provider, "is_available", lambda: True)
    keys = [k for k, _ in ai_providers.provider_picker_choices(needs_prompt=True,
                                                                needs_chat=True)]
    assert "codex" not in keys and "ollama" in keys
    # A follow-up question is a description with a prompt, which Codex can do.
    assert "codex" in dict(ai_providers.provider_picker_choices(needs_prompt=True))


@pytest.mark.parametrize("error, kind", [
    (CodexSignInError("Codex is not signed in. Run: codex login"), "UNAVAILABLE"),
    (CodexModelError("Codex: model is not supported"), "UNAVAILABLE"),
    (codex.CodexVersionError("This version of Codex is too old"), "UNAVAILABLE"),
    (CodexError(codex.missing_message()), "UNAVAILABLE"),
    (CodexError("Codex did not finish within 300s"), "TIMEOUT"),
    (CodexError("Codex: usage limit reached"), "UNKNOWN"),
    # A slow or unstartable `codex login status` may pass next time: it doesn't stop a
    # batch, as it doesn't in `idt describe`.
    (CodexError("Could not run 'codex login status': no answer within 30 seconds"),
     "UNKNOWN"),
    (CodexError("Could not run 'codex login status': access denied"), "UNKNOWN"),
])
def test_imagedescriber_error_kinds(monkeypatch, tmp_path, error, kind):
    import ai_providers
    from ai_providers import ErrorKind, ProviderError

    picture = tmp_path / "p.png"
    from PIL import Image

    Image.new("RGB", (4, 4)).save(picture)

    class Failing:
        def __init__(self, *a, **k):
            pass

        def describe(self, *a):
            raise error

    monkeypatch.setattr(codex, "CodexProvider", Failing)
    with pytest.raises(ProviderError) as info:
        # Unwrapped: the retry decorator would wait between attempts.
        ai_providers.CodexProvider.describe_image.__wrapped__(
            ai_providers._codex_provider, str(picture), "describe", "m")
    assert info.value.kind == getattr(ErrorKind, kind)
