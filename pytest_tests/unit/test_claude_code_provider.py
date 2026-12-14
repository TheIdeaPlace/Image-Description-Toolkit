"""The Claude Code provider: Claude on the user's subscription via the `claude` CLI.

Nothing here runs the real CLI or spends any of a subscription. The subprocess
tests swap the command for a small Python script that speaks the CLI's
stream-json protocol, so the real Popen / pipe / kill code is exercised.
"""
import json
import os
import sys
import textwrap
import time
from types import SimpleNamespace

import pytest
from theideaplace_appkit import cli_agents

from idt_core.providers import claude_code
from idt_core.providers.claude_code import (
    ClaudeCodeError,
    ClaudeCodeProvider,
    ClaudeCodeSignInError,
    build_command,
    result_error,
    run_claude,
    usage_tokens,
)


@pytest.fixture(autouse=True)
def _fresh_subscription_cache(monkeypatch):
    monkeypatch.setattr(claude_code, "_subscription_confirmed", False)


# ---------------------------------------------------------------------------
# Billing guard
# ---------------------------------------------------------------------------

#: Each would move billing off the subscription or point the child elsewhere; the
#: last three are a host Claude Code session's, which can make a child hang.
_OFF_SUBSCRIPTION = (
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
    "ANTHROPIC_FOUNDRY_API_KEY",
    "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_SDK_HAS_HOST_AUTH_REFRESH",
)


def test_child_environment_cannot_reach_an_api_account(monkeypatch):
    for name in _OFF_SUBSCRIPTION:
        monkeypatch.setenv(name, "set-by-test")
    # Windows treats names case-insensitively, so the strip does too.
    monkeypatch.setenv("anthropic_api_key", "lower-case")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "kept")   # a setting the person chose
    env = claude_code._child_env({"CLAUDE_CODE_MAX_OUTPUT_TOKENS": "500"})
    upper = {k.upper() for k in env}
    for name in _OFF_SUBSCRIPTION:
        assert name not in upper
    assert "PATH" in upper
    assert env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "500"
    assert "CLAUDE_CONFIG_DIR" in upper


def test_child_environment_is_app_kits(monkeypatch):
    seen = []
    monkeypatch.setattr(cli_agents, "claude_child_environment",
                        lambda env=None: seen.append(1) or {"PATH": "p"})
    assert claude_code._child_env({"X": "1"}) == {"PATH": "p", "X": "1"}
    assert seen == [1]


# ---------------------------------------------------------------------------
# Finding claude, through app-kit's cli_agents
# ---------------------------------------------------------------------------

def test_find_claude_goes_through_cli_agents(monkeypatch):
    monkeypatch.setattr(cli_agents, "find_claude",
                        lambda: cli_agents.ClaudeLookup("/opt/homebrew/bin/claude"))
    assert claude_code.find_claude() == "/opt/homebrew/bin/claude"
    assert claude_code.is_available()
    assert claude_code.require_claude() == "/opt/homebrew/bin/claude"
    assert claude_code.require_claude("given") == "given"


def test_an_npm_shim_is_never_run(tmp_path, monkeypatch):
    """Only a claude.cmd on PATH, with no native program behind it: refused, and the
    message names it and the native installer."""
    shim = tmp_path / "claude.cmd"
    shim.write_text('@"%~dp0\\node_modules\\@anthropic-ai\\claude-code\\cli.js" %*\n',
                    encoding="utf-8")
    monkeypatch.setattr("shutil.which", lambda name, *a, **k: str(shim))
    monkeypatch.setattr(cli_agents, "claude_native_candidates", lambda: [])
    assert claude_code.find_claude() is None
    assert not claude_code.is_available()
    with pytest.raises(ClaudeCodeError) as err:
        claude_code.require_claude()
    message = str(err.value)
    assert str(shim) in message and "npm" in message
    assert cli_agents.claude_install_command() in message
    assert "claude auth login" in message


def test_nothing_found_gives_the_install_hint(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name, *a, **k: None)
    monkeypatch.setattr(cli_agents, "claude_native_candidates", lambda: [])
    with pytest.raises(ClaudeCodeError, match="claude.com/claude-code"):
        claude_code.require_claude()


def test_a_native_program_on_path_is_found(tmp_path, monkeypatch):
    """This system's own Python stands in for claude: a real native program."""
    import shutil

    name = "claude.exe" if sys.platform == "win32" else "claude"
    fake = tmp_path / name
    shutil.copy2(sys.executable, fake)
    monkeypatch.setattr("shutil.which", lambda n, *a, **k: str(fake))
    monkeypatch.setattr(cli_agents, "claude_native_candidates", lambda: [])
    assert claude_code.find_claude() == str(fake)


# ---------------------------------------------------------------------------
# Sign-in, through cli_agents.check_claude_sign_in
# ---------------------------------------------------------------------------

def _sign_in(monkeypatch, **fields):
    seen = {}

    def check(executable=None, run=None, timeout=20):
        seen.update(executable=executable, timeout=timeout)
        return cli_agents.ClaudeSignIn(**fields)

    monkeypatch.setattr(cli_agents, "check_claude_sign_in", check)
    return seen


def test_auth_status_reads_cli_agents(monkeypatch):
    seen = _sign_in(monkeypatch, known=True, logged_in=True, auth_method="claude.ai",
                    subscription_type="max", email="a@example.com")
    status = claude_code.auth_status("C:/bin/claude.exe")
    assert status["loggedIn"] is True and status["authMethod"] == "claude.ai"
    assert status["subscriptionType"] == "max"
    assert seen == {"executable": "C:/bin/claude.exe",
                    "timeout": claude_code.AUTH_STATUS_TIMEOUT_SECONDS}
    claude_code.check_subscription("C:/bin/claude.exe")


@pytest.mark.parametrize("method", ["oauth_token", "api_key", "third_party", ""])
def test_only_a_claude_ai_sign_in_is_accepted(monkeypatch, method):
    """Stricter than ClaudeSignIn.subscription, which also takes "oauth_token"."""
    _sign_in(monkeypatch, known=True, logged_in=True, auth_method=method)
    with pytest.raises(ClaudeCodeSignInError, match="would bill an API account"):
        claude_code.check_subscription("claude")


def test_signed_out_is_a_sign_in_error(monkeypatch):
    _sign_in(monkeypatch, known=True, logged_in=False, auth_method="claude.ai")
    with pytest.raises(ClaudeCodeSignInError, match="not signed in"):
        claude_code.check_subscription("claude")


@pytest.mark.parametrize("problem, detail, expected", [
    (cli_agents.TIMED_OUT, "60 seconds", "no answer within 60 seconds"),
    (cli_agents.NOT_STARTED, "Access is denied", "Could not run 'claude auth status': Access"),
    (cli_agents.TOO_OLD, "unknown command 'auth'", "claude update"),
    (cli_agents.UNREADABLE, "exit code 1", "Could not read 'claude auth status'"),
    (cli_agents.NO_ANSWER, "exit code 2", "Could not read 'claude auth status'"),
])
def test_status_that_cannot_be_read_is_not_a_sign_in_error(monkeypatch, problem, detail,
                                                           expected):
    """Unknown isn't signed out: a batch keeps going, reporting the original failure."""
    _sign_in(monkeypatch, known=False, problem=problem, detail=detail)
    with pytest.raises(ClaudeCodeError, match=expected) as err:
        claude_code.check_subscription("claude")
    assert not isinstance(err.value, ClaudeCodeSignInError)


@pytest.mark.parametrize("event, problem", [
    ({"type": "system", "subtype": "init", "apiKeySource": "none"}, False),
    ({"type": "system", "subtype": "init"}, False),
    ({"type": "system", "subtype": "init", "apiKeySource": "none",
      "tokenSource": "claude.ai"}, False),
    ({"type": "system", "subtype": "init", "apiKeySource": "ANTHROPIC_API_KEY"}, True),
    ({"type": "system", "subtype": "init", "apiKeySource": "none",
      "tokenSource": "ANTHROPIC_AUTH_TOKEN"}, True),
])
def test_init_event_problem(event, problem):
    message = claude_code.init_event_problem(event)
    assert bool(message) is problem
    if problem:
        assert "would bill an API account" in message
        assert (event.get("tokenSource") or event["apiKeySource"]) in message


def test_init_event_problem_refuses_other_events():
    """cli_agents raises for anything but an init event, so it can't read as go-ahead."""
    with pytest.raises(ValueError):
        claude_code.init_event_problem({"type": "result"})


def test_command_never_uses_bare_mode():
    """--bare accepts only API-key auth, which is the one thing to avoid."""
    cmd = build_command("claude", "haiku", "prompt.txt")
    assert "--bare" not in cmd
    # Overhead controls: no tools, own system prompt, no saved session.
    assert cmd[cmd.index("--tools") + 1] == ""
    # From a file, never argv: claude.cmd would hand argv to cmd.exe.
    assert cmd[cmd.index("--system-prompt-file") + 1] == "prompt.txt"
    assert "--system-prompt" not in cmd
    # The user's own hooks (read-aloud, notifications) must not fire per image.
    assert json.loads(cmd[cmd.index("--settings") + 1]) == {"disableAllHooks": True}
    assert cmd[cmd.index("--setting-sources") + 1] == "project,local"
    assert "--no-session-persistence" in cmd
    assert "--include-partial-messages" not in cmd
    assert "--include-partial-messages" in build_command("claude", "haiku", "s", partial=True)


@pytest.mark.parametrize("status, expected", [
    ({"loggedIn": False, "authMethod": "none"}, "not signed in"),
    ({"loggedIn": True, "authMethod": "api_key"}, "would bill an API account"),
    ({"loggedIn": True, "authMethod": "console"}, "would bill an API account"),
])
def test_anything_but_a_subscription_login_is_refused(monkeypatch, status, expected):
    monkeypatch.setattr(claude_code, "auth_status", lambda claude=None: status)
    with pytest.raises(ClaudeCodeError, match=expected):
        claude_code.check_subscription("claude")


def test_subscription_check_runs_once_per_process(monkeypatch):
    calls = []

    def status(claude=None):
        calls.append(1)
        return {"loggedIn": True, "authMethod": "claude.ai"}

    monkeypatch.setattr(claude_code, "auth_status", status)
    claude_code.check_subscription("claude")
    claude_code.check_subscription("claude")
    assert len(calls) == 1
    claude_code.check_subscription("claude", force=True)
    assert len(calls) == 2


def test_missing_cli_names_the_fix(monkeypatch):
    monkeypatch.setattr(cli_agents, "find_claude",
                        lambda: cli_agents.ClaudeLookup(None, cli_agents.CLAUDE_NOT_FOUND))
    with pytest.raises(ClaudeCodeError, match="claude.com/claude-code"):
        ClaudeCodeProvider()


# ---------------------------------------------------------------------------
# Result records
# ---------------------------------------------------------------------------

def test_result_error_and_usage():
    ok = {"result": "A desk.", "is_error": False,
          "usage": {"input_tokens": 18, "cache_read_input_tokens": 1000,
                    "cache_creation_input_tokens": 858, "output_tokens": 300}}
    assert result_error(ok) is None
    assert usage_tokens(ok) == (1876, 300)

    auth = {"result": "Failed to authenticate: OAuth session expired", "is_error": True}
    assert "claude auth login" in result_error(auth)
    assert result_error({"result": "", "is_error": False, "subtype": "success"})


# ---------------------------------------------------------------------------
# The subprocess, through a fake CLI
# ---------------------------------------------------------------------------

FAKE_CLI = textwrap.dedent('''
    import json, sys, time
    msg = json.loads(sys.stdin.readline())
    content = msg["message"]["content"]
    mode = content[-1]["text"]
    # Echo what arrived so tests can see the payload survived the pipe.
    kinds = ",".join(b["type"] for b in content)
    if mode == "hang":
        time.sleep(60)
    if mode == "crash":
        sys.stderr.write("boom from fake cli\\n")
        sys.exit(3)
    def out(obj):
        sys.stdout.write(json.dumps(obj) + "\\n"); sys.stdout.flush()
    init = {"type": "system", "subtype": "init", "apiKeySource": "none",
            "tokenSource": "claude.ai"}
    if mode == "apikey":
        init["apiKeySource"] = "ANTHROPIC_API_KEY"
    if mode == "token":
        init["tokenSource"] = "ANTHROPIC_AUTH_TOKEN"
    out(init)
    # Another system event: must not be taken for the init event.
    out({"type": "system", "subtype": "status", "apiKeySource": "ANTHROPIC_API_KEY"})
    for piece in ["Hello", " there"]:
        out({"type": "stream_event", "event": {"type": "content_block_delta",
             "delta": {"type": "text_delta", "text": piece}}})
        if mode == "slow":
            time.sleep(30)
    out({"type": "result", "subtype": "success", "is_error": False,
         "result": "Hello there [" + kinds + "]",
         "usage": {"input_tokens": 7, "output_tokens": 2}})
''')


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    script = tmp_path / "fake_claude.py"
    script.write_text(FAKE_CLI, encoding="utf-8")
    monkeypatch.setattr(
        claude_code, "build_command",
        lambda claude, model, system_prompt, partial=False, effort=None:
            [sys.executable, str(script)],
    )
    return script


def _text(mode):
    return [{"type": "text", "text": mode}]


def test_system_prompt_reaches_the_cli_through_a_file(tmp_path, monkeypatch):
    """Characters cmd.exe would mangle arrive intact, because they never touch argv."""
    script = tmp_path / "echo_cli.py"
    script.write_text(textwrap.dedent('''
        import json, sys
        sys.stdin.readline()
        prompt = open(sys.argv[1], encoding="utf-8").read()
        print(json.dumps({"type": "result", "is_error": False, "result": prompt}))
    '''), encoding="utf-8")
    monkeypatch.setattr(
        claude_code, "build_command",
        lambda claude, model, prompt_file, partial=False, effort=None:
            [sys.executable, str(script), prompt_file],
    )
    tricky = 'Say "hi" & echo %PATH% | more'
    events = list(run_claude(_text("ok"), "haiku", tricky, claude="x"))
    assert events[-1][1]["result"] == tricky


def test_oversized_images_are_shrunk_below_the_api_limit():
    import io

    from PIL import Image

    noisy = Image.frombytes("RGB", (3000, 2400), os.urandom(3000 * 2400 * 3))
    buf = io.BytesIO()
    noisy.save(buf, format="PNG")
    assert len(buf.getvalue()) > claude_code.MAX_IMAGE_BYTES
    data, mime = claude_code.fit_image(buf.getvalue(), "image/png")
    assert mime == "image/jpeg" and len(data) <= claude_code.MAX_IMAGE_BYTES
    fitted = Image.open(io.BytesIO(data))
    assert max(fitted.size) == claude_code.FIT_LONG_EDGE
    small = b"\xff\xd8small"
    assert claude_code.fit_image(small, "image/jpeg") == (small, "image/jpeg")


def test_run_streams_deltas_then_one_result(fake_cli):
    events = list(run_claude(_text("ok"), "haiku", "sys", partial=True, claude="x"))
    deltas = [v for k, v in events if k == "delta"]
    results = [v for k, v in events if k == "result"]
    assert deltas == ["Hello", " there"]
    assert len(results) == 1 and results[0]["result"].startswith("Hello there")


def test_a_large_image_payload_crosses_the_pipe(fake_cli):
    """Several MB on stdin must not deadlock against the child's stdout."""
    big = claude_code.image_block(os.urandom(3 * 1024 * 1024), "image/jpeg")
    events = list(run_claude([big] + _text("ok"), "haiku", "sys", claude="x"))
    assert events[-1][1]["result"].endswith("[image,text]")


def test_no_result_reports_stderr(fake_cli):
    with pytest.raises(ClaudeCodeError, match="boom from fake cli"):
        list(run_claude(_text("crash"), "haiku", "sys", claude="x"))


def test_timeout_kills_the_process(fake_cli):
    start = time.monotonic()
    with pytest.raises(ClaudeCodeError, match="did not finish within"):
        list(run_claude(_text("hang"), "haiku", "sys", timeout=2, claude="x"))
    assert time.monotonic() - start < 20


def test_closing_the_generator_stops_the_process(fake_cli):
    """Stop in a chat window is gen.close(); it must not wait out the reply."""
    gen = run_claude(_text("slow"), "haiku", "sys", partial=True, claude="x")
    start = time.monotonic()
    assert next(gen) == ("delta", "Hello")
    gen.close()
    assert time.monotonic() - start < 20


@pytest.mark.parametrize("mode, source", [("apikey", "ANTHROPIC_API_KEY"),
                                          ("token", "ANTHROPIC_AUTH_TOKEN")])
def test_an_init_event_off_the_subscription_stops_the_run(fake_cli, monkeypatch, mode, source):
    """auth status said claude.ai, but the run itself is about to use a key: stopped
    before any answer, as a sign-in error a batch halts on."""
    monkeypatch.setattr(claude_code, "_subscription_confirmed", True)
    events = []
    with pytest.raises(ClaudeCodeSignInError, match=source):
        for item in run_claude(_text(mode), "haiku", "sys", partial=True, claude="x"):
            events.append(item)
    assert events == []
    assert claude_code._subscription_confirmed is False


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
    list(run_claude(_text("ok"), "haiku", "sys", claude="x"))
    assert recording_tree[:2] == ["popen_kwargs", "attach"]
    assert recording_tree[-1] == "close" and "kill" not in recording_tree


def test_a_cancel_kills_the_tree(fake_cli, recording_tree):
    gen = run_claude(_text("slow"), "haiku", "sys", partial=True, claude="x")
    next(gen)
    gen.close()
    assert recording_tree[-2:] == ["kill", "close"]


def test_a_timeout_kills_the_tree(fake_cli, recording_tree):
    with pytest.raises(ClaudeCodeError, match="did not finish within"):
        list(run_claude(_text("hang"), "haiku", "sys", timeout=2, claude="x"))
    assert "kill" in recording_tree and recording_tree[-1] == "close"


def test_a_grandchild_ends_with_a_cancelled_run(tmp_path, monkeypatch):
    """What claude starts ends with it: a Job Object on Windows, a process group elsewhere."""
    pid_file = tmp_path / "grandchild.pid"
    script = tmp_path / "parent_cli.py"
    script.write_text(textwrap.dedent(f'''
        import json, subprocess, sys, time
        sys.stdin.readline()
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        open({str(pid_file)!r}, "w", encoding="utf-8").write(str(child.pid))
        print(json.dumps({{"type": "stream_event", "event": {{"type": "content_block_delta",
              "delta": {{"type": "text_delta", "text": "started"}}}}}}), flush=True)
        time.sleep(120)
    '''), encoding="utf-8")
    monkeypatch.setattr(
        claude_code, "build_command",
        lambda claude, model, prompt_file, partial=False, effort=None:
            [sys.executable, str(script)],
    )
    gen = run_claude(_text("ok"), "haiku", "sys", partial=True, claude="x")
    assert next(gen) == ("delta", "started")
    pid = int(pid_file.read_text(encoding="utf-8"))
    gen.close()
    deadline = time.monotonic() + 15
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not _alive(pid)


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000 | 0x00100000, False, pid)  # QUERY_LIMITED | SYNCHRONIZE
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
    # A zombie still answers kill(pid, 0); it is ended, just not reaped by its parent
    # (which was killed too, leaving it to init).
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii") as fh:
            return fh.read().split()[2] != "Z"
    except OSError:
        pass
    import subprocess

    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                           capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


# ---------------------------------------------------------------------------
# describe()
# ---------------------------------------------------------------------------

def _stub_run(monkeypatch, result, seen=None):
    def fake(content, model, system_prompt, **kwargs):
        if seen is not None:
            seen.update(content=content, model=model, system=system_prompt, **kwargs)
        yield ("result", result)

    monkeypatch.setattr(claude_code, "find_claude", lambda: "claude")
    monkeypatch.setattr(claude_code, "check_subscription", lambda *a, **k: None)
    monkeypatch.setattr(claude_code, "run_claude", fake)


def test_describe_sends_the_image_inline_and_returns_tokens(monkeypatch):
    seen = {}
    _stub_run(monkeypatch, {"result": " A red bike. ", "is_error": False,
                            "usage": {"input_tokens": 1876, "output_tokens": 250}}, seen)
    result = ClaudeCodeProvider(model="sonnet").describe(b"\xff\xd8jpeg", "image/png", "Describe")
    assert result.text == "A red bike."
    assert (result.input_tokens, result.output_tokens) == (1876, 250)
    assert result.provider == "claude-code" and seen["model"] == "sonnet"
    image, text = seen["content"]
    assert image["type"] == "image" and image["source"]["media_type"] == "image/png"
    assert text == {"type": "text", "text": "Describe"}
    assert seen["timeout"] == claude_code.DESCRIBE_TIMEOUT_SECONDS


def test_describe_raises_on_an_error_result(monkeypatch):
    _stub_run(monkeypatch, {"result": "You've hit your limit", "is_error": True})
    with pytest.raises(ClaudeCodeError, match="hit your limit"):
        ClaudeCodeProvider().describe(b"x", "image/jpeg", "Describe")


# ---------------------------------------------------------------------------
# Chat
# ---------------------------------------------------------------------------

from idt_core.chat.claude_code import (  # noqa: E402
    TRANSCRIPT_NOTE, ClaudeCodeChatProvider, format_for_claude_code,
)
from idt_core.chat.messages import Attachment, ChatMessage  # noqa: E402
from idt_core.providers.base import ChatDelta, ChatRequest, ChatUsage  # noqa: E402


def test_a_single_turn_is_sent_as_is():
    system, blocks = format_for_claude_code([ChatMessage(role="user", content="Hi")], "Be terse.")
    assert system == "Be terse."
    assert blocks == [{"type": "text", "text": "Hi"}]


def test_history_travels_as_a_labelled_transcript(tmp_path):
    photo = tmp_path / "p.png"
    photo.write_bytes(b"\x89PNG fake")
    messages = [
        ChatMessage(role="system", content="ignored here"),
        ChatMessage(role="user", content="What is this?",
                    attachments=[Attachment(path=str(photo), media_type="image/png")]),
        ChatMessage(role="assistant", content="A cat."),
        ChatMessage(role="user", content="What colour?"),
    ]
    system, blocks = format_for_claude_code(messages)
    assert TRANSCRIPT_NOTE in system
    kinds = [b["type"] for b in blocks]
    assert kinds == ["image", "text", "text", "text"]
    assert blocks[1]["text"] == "User:\nWhat is this?"
    assert blocks[2]["text"] == "Assistant:\nA cat."
    assert blocks[3]["text"] == "User:\nWhat colour?"


def test_chat_yields_deltas_then_usage(monkeypatch):
    def fake(content, model, system_prompt, **kwargs):
        assert kwargs["partial"] is True
        yield ("delta", "Tea")
        yield ("delta", "l.")
        yield ("result", {"result": "Teal.", "is_error": False, "stop_reason": "end_turn",
                          "usage": {"input_tokens": 272, "output_tokens": 52}})

    monkeypatch.setattr("idt_core.chat.claude_code.require_claude", lambda: "claude")
    monkeypatch.setattr("idt_core.chat.claude_code.check_subscription", lambda *a, **k: None)
    monkeypatch.setattr("idt_core.chat.claude_code.run_claude", fake)
    items = list(ClaudeCodeChatProvider("haiku").chat(
        ChatRequest(messages=[ChatMessage(role="user", content="Colour?")], model="haiku")))
    assert [i.text for i in items if isinstance(i, ChatDelta)] == ["Tea", "l."]
    assert items[-1] == ChatUsage(input_tokens=272, output_tokens=52, stop_reason="end_turn")


def test_chat_error_result_raises(monkeypatch):
    def fake(*a, **k):
        yield ("result", {"result": "Failed to authenticate", "is_error": True})

    monkeypatch.setattr("idt_core.chat.claude_code.require_claude", lambda: "claude")
    monkeypatch.setattr("idt_core.chat.claude_code.check_subscription", lambda *a, **k: None)
    monkeypatch.setattr("idt_core.chat.claude_code.run_claude", fake)
    with pytest.raises(ClaudeCodeError, match="claude auth login"):
        list(ClaudeCodeChatProvider().chat(
            ChatRequest(messages=[ChatMessage(role="user", content="x")], model="haiku")))


@pytest.mark.parametrize("name", ["claude-code", "Claude Code", "claude_code", "CLAUDECODE"])
def test_chat_factory_resolves_claude_code(name):
    from idt_core.chat.providers import create_chat_provider

    provider = create_chat_provider(name, "haiku", api_key="ignored")
    assert isinstance(provider, ClaudeCodeChatProvider)
    assert provider.provider_name == "claude-code"


# ---------------------------------------------------------------------------
# Registry, catalog, keys, token budget
# ---------------------------------------------------------------------------

def test_registered_as_a_keyless_streaming_provider():
    from idt_core.keys import requires_api_key, resolve_api_key
    from idt_core.providers.registry import capabilities_for, display_name

    caps = capabilities_for("claude-code")
    assert caps.provider == "claude-code"
    assert caps.streaming and caps.system_prompt and caps.supports_images
    assert not caps.requires_api_key
    assert not requires_api_key("claude-code")
    assert resolve_api_key("claude-code") is None
    assert display_name("claude-code") == "Claude Code"


def test_catalog_lists_the_tier_aliases_with_limits():
    from idt_core.chat.tokens import context_window_for
    from idt_core.providers import catalog

    ids = [e.id for e in catalog.cached_models("claude-code")]
    assert ids == ["haiku", "sonnet", "opus"]
    entry = catalog.model_entry("claude-code", "haiku")
    assert entry.context_window == 200000 and entry.supports_vision
    assert context_window_for("claude-code", "sonnet") == 200000


# ---------------------------------------------------------------------------
# CLI wiring
# ---------------------------------------------------------------------------

def test_cli_chat_default_model_is_not_an_ollama_model():
    from cli.main import _chat_default_model

    assert _chat_default_model("claude-code") == "haiku"


def test_cli_make_provider_exits_cleanly_when_signed_out(monkeypatch, capsys):
    from cli.main import _make_provider

    monkeypatch.setattr(claude_code, "find_claude", lambda: "claude")
    monkeypatch.setattr(claude_code, "auth_status",
                        lambda claude=None: {"loggedIn": False, "authMethod": "none"})
    with pytest.raises(SystemExit):
        _make_provider("claude-code", "haiku", "http://localhost:11434")
    assert "claude auth login" in capsys.readouterr().err


def test_idt_models_reports_claude_code_status(monkeypatch, capsys):
    from cli.main import cmd_models

    monkeypatch.setattr(claude_code, "find_claude", lambda: "claude")
    monkeypatch.setattr(claude_code, "auth_status",
                        lambda claude=None: {"loggedIn": True, "authMethod": "claude.ai"})
    args = SimpleNamespace(provider="claude-code", json_out=True, refresh=False,
                           all=False, ollama_host="http://localhost:11434")
    cmd_models(args)
    out = json.loads(capsys.readouterr().out)
    assert out == {"claude-code": {"status": "ok", "models": ["haiku", "sonnet", "opus"]}}


# ---------------------------------------------------------------------------
# PR #557 review: setup failure, OAuth token, older npm installs, process cleanup
# ---------------------------------------------------------------------------

def test_a_sign_in_error_is_a_setup_failure():
    """idt describe stops on the first one rather than failing each remaining image."""
    from idt_core.pipeline import is_setup_failure

    assert is_setup_failure(ClaudeCodeSignInError("signed out"))
    assert not is_setup_failure(ClaudeCodeError("a run failed"))


def test_init_event_with_a_setup_token_is_refused():
    """cli_agents counts CLAUDE_CODE_OAUTH_TOKEN as the subscription; IDT accepts only
    a claude.ai sign-in, as check_subscription does."""
    message = claude_code.init_event_problem(
        {"type": "system", "subtype": "init", "apiKeySource": "none",
         "tokenSource": "CLAUDE_CODE_OAUTH_TOKEN"})
    assert message and "CLAUDE_CODE_OAUTH_TOKEN" in message
    assert "claude auth login" in message


INIT_REFUSING_CLI = textwrap.dedent('''
    import json, sys
    sys.stdin.readline()
    print(json.dumps({"type": "system", "subtype": "init",
                      "apiKeySource": "ANTHROPIC_API_KEY"}), flush=True)
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False,
                      "result": "billed to a key"}), flush=True)
''')


def test_an_init_refusal_ends_an_idt_describe_run_after_one_image(tmp_path, monkeypatch):
    from PIL import Image

    from idt_core.pipeline import RunOptions, WorkspacePipeline
    from idt_core.workspace import Workspace

    script = tmp_path / "refusing_cli.py"
    script.write_text(INIT_REFUSING_CLI, encoding="utf-8")
    runs = []

    def command(claude, model, prompt_file, partial=False, effort=None):
        runs.append(model)
        return [sys.executable, str(script)]

    monkeypatch.setattr(claude_code, "build_command", command)
    monkeypatch.setattr(claude_code, "find_claude", lambda: "claude")
    src = tmp_path / "Pics"
    src.mkdir()
    for n in range(4):
        Image.new("RGB", (8, 8), (n * 40, 0, 0)).save(src / f"{n}.jpg", "JPEG")
    ws = Workspace.create(tmp_path / "WS")
    ws.add_source_folder(src, recursive=True)
    pipeline = WorkspacePipeline(ws, ClaudeCodeProvider(check_auth=False))
    events = list(pipeline.run(RunOptions(prompt_name="none", prompt_text="",
                                          extract_metadata=False)))
    assert len(runs) == 1, "the other three images aren't sent"
    assert len(events) == 1 and "ANTHROPIC_API_KEY" in events[0].error
    assert "ANTHROPIC_API_KEY" in pipeline.halted and pipeline.not_tried == 3


def test_idt_models_names_an_older_npm_install(tmp_path, monkeypatch, capsys):
    from cli.main import cmd_models

    shim = tmp_path / "claude.cmd"
    shim.write_text('@node "%~dp0/node_modules/@anthropic-ai/claude-code/cli.js" %*',
                    encoding="utf-8")
    monkeypatch.setattr("shutil.which", lambda name, *a, **k: str(shim))
    monkeypatch.setattr(cli_agents, "claude_native_candidates", lambda: [])
    args = SimpleNamespace(provider="claude-code", json_out=True, refresh=False,
                           all=False, ollama_host="http://localhost:11434")
    cmd_models(args)
    entry = json.loads(capsys.readouterr().out)["claude-code"]
    assert entry["status"] == "unavailable"
    assert "npm" in entry["error"] and cli_agents.claude_install_command() in entry["error"]


def test_a_program_that_wont_start_closes_the_tree(tmp_path, monkeypatch, recording_tree):
    monkeypatch.setattr(
        claude_code, "build_command",
        lambda claude, model, prompt_file, partial=False, effort=None:
            [str(tmp_path / "no-such-program.exe")],
    )
    with pytest.raises(ClaudeCodeError, match="Could not start Claude Code"):
        list(run_claude(_text("ok"), "haiku", "sys", claude="x"))
    assert recording_tree[-1] == "close" and "attach" not in recording_tree


class _UnattachableTree(cli_agents.ProcessTree):
    closed = False

    def attach(self, process):
        # As cli_agents does when it can't resume a suspended child.
        process.kill()
        raise OSError("could not resume")

    def close(self):
        _UnattachableTree.closed = True
        super().close()


def test_a_failed_attach_reports_and_cleans_up(fake_cli, monkeypatch):
    _UnattachableTree.closed = False
    monkeypatch.setattr(cli_agents, "ProcessTree", _UnattachableTree)
    with pytest.raises(ClaudeCodeError, match="Could not start Claude Code: could not resume"):
        list(run_claude(_text("ok"), "haiku", "sys", claude="x"))
    assert _UnattachableTree.closed


class _PowerlessTree(cli_agents.ProcessTree):
    """A tree whose kill and close do nothing: no job on Windows, taskkill failing."""

    def kill(self):
        pass

    def close(self):
        pass


def test_a_cancel_ends_the_child_even_when_the_tree_cannot(fake_cli, monkeypatch):
    monkeypatch.setattr(cli_agents, "ProcessTree", _PowerlessTree)
    gen = run_claude(_text("slow"), "haiku", "sys", partial=True, claude="x")
    next(gen)
    started = time.monotonic()
    gen.close()
    assert time.monotonic() - started < 15, "proc.kill() ends the child; wait() didn't hang"


def test_a_grandchild_ends_with_a_finished_run(tmp_path, monkeypatch):
    """A run that ends normally also ends what it started, on every platform: the tree is
    closed before the child is reaped, so the process group can still be signalled."""
    pid_file = tmp_path / "grandchild.pid"
    script = tmp_path / "parent_cli.py"
    script.write_text(textwrap.dedent(f'''
        import json, subprocess, sys
        sys.stdin.readline()
        # Its own streams, so the run's stdout ends when the parent exits.
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        open({str(pid_file)!r}, "w", encoding="utf-8").write(str(child.pid))
        print(json.dumps({{"type": "result", "subtype": "success", "is_error": False,
                           "result": "done"}}), flush=True)
    '''), encoding="utf-8")
    monkeypatch.setattr(
        claude_code, "build_command",
        lambda claude, model, prompt_file, partial=False, effort=None:
            [sys.executable, str(script)],
    )
    started = time.monotonic()
    events = list(run_claude(_text("ok"), "haiku", "sys", claude="x"))
    assert events[-1][0] == "result"
    assert time.monotonic() - started < 60
    pid = int(pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 15
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not _alive(pid)
