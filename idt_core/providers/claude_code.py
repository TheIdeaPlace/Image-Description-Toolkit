"""
Claude Code provider — image descriptions and chat through the ``claude`` CLI,
billed to the user's Claude subscription (Pro/Max) instead of an API key.

Every request is one ``claude -p`` run: a fresh, unsaved session, so images
never pile up in a context window between requests.

Overhead. A default ``claude -p`` carries Claude Code's full system prompt and
tool definitions, and opening an image with the Read tool costs extra turns —
about 17,700 input tokens and 3 turns per image when measured. Instead the
content goes in as Messages-API content blocks on stdin (``--input-format
stream-json``), with a short system prompt (from a file) and no tools: one turn, and an
image costs about what it costs through the API (1,876 input tokens for a
12-megapixel photo, measured).

Billing guard. The point is "never touch API credits", so nothing runs unless
``claude auth status`` reports a claude.ai login; every variable that would
reroute the child onto an API key, a cloud provider or another endpoint is
stripped from its environment; and a run whose ``system/init`` event shows an
API key or a token that isn't the subscription is stopped as soon as Claude
Code reports it. The init event only arrives after the message has been
written, so one request may already have gone out by then; the batch stops on
that first run rather than repeating it.
``--bare`` is deliberately not used: bare mode accepts *only* API-key auth.

Finding the native ``claude`` program, the child's environment, the sign-in
check, the init-event check and the process tree come from app-kit's
``theideaplace_appkit.cli_agents``, shared with The Chat Place. The wording the
user sees, and the rule of accepting only a claude.ai sign-in, stay here.

This runs as whoever is signed in to Claude Code on the machine. It is for a
person using their own subscription, not for serving other users.
"""
from __future__ import annotations

import base64
import json
import re
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Iterator, List, Optional, Sequence, Tuple

# Absolute and at module level, so PyInstaller bundles it (it's also in every spec's
# hiddenimports). A third-party package, so the same import works from source and frozen.
from theideaplace_appkit import cli_agents

from .base import BaseProvider, DescriptionResult

__all__ = [
    "CLAUDE_CODE_MODELS",
    "DEFAULT_MODEL",
    "ClaudeCodeError",
    "ClaudeCodeProvider",
    "ClaudeCodeSignInError",
    "auth_status",
    "check_subscription",
    "find_claude",
    "is_available",
    "missing_message",
    "require_claude",
    "run_claude",
    "usage_tokens",
]

#: Aliases the CLI resolves to the current model of each tier, so the list
#: never goes stale when a new Haiku/Sonnet/Opus ships.
CLAUDE_CODE_MODELS = ["haiku", "sonnet", "opus"]
DEFAULT_MODEL = "haiku"

#: Picker metadata, read by ``catalog`` like the other providers' tables.
#: Limits are deliberately the conservative ones Claude Code applies by
#: default (200K context, 32K output), not the larger figures some of these
#: models reach through the API.
CLAUDE_CODE_MODEL_METADATA: dict = {
    "haiku": {
        "name": "Haiku (subscription)",
        "description": "Fastest; uses the least of your plan's usage",
        "context_window": 200000, "max_output": 32000,
        "supports_vision": True, "cost": "$", "recommended": True,
    },
    "sonnet": {
        "name": "Sonnet (subscription)",
        "description": "More detail and better at reading text in images",
        "context_window": 200000, "max_output": 32000,
        "supports_vision": True, "cost": "$$", "recommended": True,
    },
    "opus": {
        "name": "Opus (subscription)",
        "description": "Most capable; uses your plan's usage fastest",
        "context_window": 200000, "max_output": 32000,
        "supports_vision": True, "cost": "$$$", "recommended": False,
    },
}

#: Replaces Claude Code's default system prompt, which is written for coding
#: work and is most of the per-request overhead.
DESCRIBE_SYSTEM_PROMPT = (
    "You describe images. Follow the user's instructions about the image and "
    "reply with only the description itself, no preamble."
)
CHAT_SYSTEM_PROMPT = "You are a helpful assistant."

DESCRIBE_TIMEOUT_SECONDS = 300

#: Diagnostic hook: when set, each run's result record (tokens, turns,
#: API-equivalent cost) is appended to this JSONL file. Used to measure how
#: much of a subscription allowance a batch takes.
STATS_ENV = "IDT_CLAUDE_CODE_STATS"

_INSTALL_HINT = (
    "Claude Code is not installed or not on PATH. "
    "Install it from https://claude.com/claude-code, then run: claude auth login"
)

#: How long ``claude auth status`` may take before it counts as not answering.
AUTH_STATUS_TIMEOUT_SECONDS = 60


#: Sign-in wording in the CLI's own failure text, used only to add advice.
#: Whole words: a bare "log in" substring also matched "backlog in".
_SIGN_IN_WORDING = re.compile(r"\bauthenticat|\boauth\b|\blog ?in\b", re.IGNORECASE)


class ClaudeCodeError(RuntimeError):
    """Claude Code is missing, signed out, on the wrong account type, or a run failed."""


class ClaudeCodeSignInError(ClaudeCodeError):
    """Claude Code is signed out, or signed in to something other than claude.ai.

    Decided from ``claude auth status``, never from an error's wording. Every
    request fails until the user runs ``claude auth login``, so a batch should
    stop on it rather than try each remaining image.
    """

    #: Read by ``pipeline.is_setup_failure``: ``idt describe`` stops the run on
    #: the first one instead of failing each remaining image.
    setup = True


# ---------------------------------------------------------------------------
# Locating and checking the CLI
# ---------------------------------------------------------------------------


def find_claude() -> Optional[str]:
    """Path to the native ``claude`` program, or None.

    ``cli_agents.find_claude`` only ever returns a native program: never an npm
    ``claude.cmd`` shim (cmd.exe re-reads its arguments) or a Node script, and it
    looks in the Homebrew, npm and native installers' folders by name, since an
    app started from the Finder or a desktop menu doesn't get the shell's PATH.
    """
    return cli_agents.find_claude().path


def missing_message() -> str:
    """Why no usable ``claude`` was found, in IDT's words."""
    lookup = cli_agents.find_claude()
    if lookup.reason == cli_agents.CLAUDE_IS_SCRIPT:
        return (
            f"The claude found at {lookup.refused} is an older npm install, which IDT "
            "can't run safely. Install Claude Code's native version, then run: "
            f"claude auth login. The install command is: {cli_agents.claude_install_command()}"
        )
    return _INSTALL_HINT


def require_claude(claude: Optional[str] = None) -> str:
    """``claude`` if given, else the native program's path; raises ClaudeCodeError
    naming the fix when there isn't one."""
    found = claude or find_claude()
    if not found:
        raise ClaudeCodeError(missing_message())
    return found


def is_available() -> bool:
    """True if the CLI is installed. Says nothing about sign-in; cheap."""
    return find_claude() is not None


def _child_env(extra: Optional[dict] = None) -> dict:
    """The child's environment: ``cli_agents.claude_child_environment()`` (no API
    keys, other endpoints, Bedrock, Vertex or Foundry, or variables a host Claude
    Code session injects, CLAUDECODE among them), plus ``extra``."""
    env = cli_agents.claude_child_environment()
    if extra:
        env.update(extra)
    return env


def _status_problem(sign_in) -> str:
    """IDT's message for a ``claude auth status`` that couldn't be asked or read."""
    problem, detail = sign_in.problem, sign_in.detail
    if problem == cli_agents.TIMED_OUT:
        return f"Could not run 'claude auth status': no answer within {detail}"
    if problem == cli_agents.NOT_STARTED:
        return f"Could not run 'claude auth status': {detail}"
    if problem == cli_agents.TOO_OLD:
        return ("This version of Claude Code is too old to report its sign-in "
                f"({detail}). Update it with: claude update")
    return f"Could not read 'claude auth status': {detail}"


def auth_status(claude: Optional[str] = None) -> dict:
    """``claude auth status`` as a dict (``loggedIn``, ``authMethod``,
    ``apiProvider``, ``subscriptionType``, ``email``), from
    ``cli_agents.check_claude_sign_in``. Raises ClaudeCodeError if it can't be
    asked or read."""
    claude = require_claude(claude)
    sign_in = cli_agents.check_claude_sign_in(claude, timeout=AUTH_STATUS_TIMEOUT_SECONDS)
    if not sign_in.known:
        raise ClaudeCodeError(_status_problem(sign_in))
    return {
        "loggedIn": sign_in.logged_in,
        "authMethod": sign_in.auth_method,
        "apiProvider": sign_in.api_provider,
        "subscriptionType": sign_in.subscription_type,
        "email": sign_in.email,
    }


#: Set once a subscription login has been confirmed in this process, so chat
#: does not spend a second on ``claude auth status`` before every turn. A login
#: that lapses later still fails loudly: the run itself reports the error.
_subscription_confirmed = False


def _forget_subscription() -> None:
    """Ask ``claude auth status`` again next time."""
    global _subscription_confirmed
    _subscription_confirmed = False


def check_subscription(claude: Optional[str] = None, force: bool = False) -> None:
    """Raise ClaudeCodeError unless Claude Code is signed in to claude.ai.

    Any other auth method (an API key, a cloud provider) would bill something
    other than the subscription, which is exactly what this provider exists
    to avoid, so it is refused rather than warned about. This is stricter than
    ``cli_agents.ClaudeSignIn.subscription``, which also accepts
    ``"oauth_token"`` (a ``claude setup-token`` token); IDT accepts only a
    claude.ai sign-in, on purpose.
    """
    global _subscription_confirmed
    if _subscription_confirmed and not force:
        return
    status = auth_status(claude)
    if not isinstance(status, dict):
        raise ClaudeCodeError(f"Could not read 'claude auth status': {status!r}")
    if not status.get("loggedIn"):
        _subscription_confirmed = False
        raise ClaudeCodeSignInError("Claude Code is not signed in. Run: claude auth login")
    method = status.get("authMethod")
    if method != "claude.ai":
        _subscription_confirmed = False
        raise ClaudeCodeSignInError(
            f"Claude Code is signed in with '{method}', not a claude.ai "
            "subscription, so it would bill an API account. Run: claude auth login"
        )
    _subscription_confirmed = True


# ---------------------------------------------------------------------------
# Running one request
# ---------------------------------------------------------------------------


def build_command(claude: str, model: str, system_prompt_file: str,
                  partial: bool = False, effort: Optional[str] = None) -> List[str]:
    """The ``claude -p`` command line.

    The system prompt travels in a file, never as an argument: a long one
    would hit Windows' 32K command-line limit. (``find_claude`` never returns
    an npm ``claude.cmd``, whose arguments cmd.exe would re-read, but the file
    keeps the prompt off the command line whatever ``claude`` is.)

    ``disableAllHooks`` and ``--setting-sources project,local`` keep the
    user's own Claude Code setup out of every request: a Stop hook in
    ~/.claude/settings.json (read-aloud, notifications) would otherwise fire
    once per image. The working directory is an empty scratch folder, so the
    project and local sources are empty too.
    """
    cmd = [
        claude, "-p",
        "--model", model,
        "--system-prompt-file", system_prompt_file,
        "--settings", '{"disableAllHooks": true}',
        "--setting-sources", "project,local",
        "--tools", "",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--verbose",  # the CLI requires it for stream-json output
    ]
    if partial:
        cmd.append("--include-partial-messages")
    if effort:
        cmd += ["--effort", effort]
    return cmd


_EFFORT_MAP = {"minimal": "low", "low": "low", "medium": "medium", "high": "high"}


def describe_settings(model: str, opts) -> Tuple[Optional[str], Optional[int]]:
    """``(effort, max_output_tokens)`` for a description, from GenerationOptions.

    Claude Code takes an effort level and an output cap (through
    CLAUDE_CODE_MAX_OUTPUT_TOKENS); no sampling settings. As for the Claude
    API, "thinking off" means low effort, the closest every model accepts.
    Measured on a Surface Laptop 7: effort barely changed time per photo
    (6-9 s on Haiku, Sonnet and Opus), so automatic leaves it alone.
    """
    from ..generation import THINKING_OFF, THINKING_ON, GenerationOptions, note_dropped

    opts = opts or GenerationOptions()
    for setting in ("temperature", "top_p", "top_k", "repeat_penalty"):
        if getattr(opts, setting) is not None:
            note_dropped("claude-code", model, setting, "Claude Code takes no sampling settings")
    if opts.extra:
        note_dropped("claude-code", model, ", ".join(map(str, opts.extra)),
                     "Claude Code takes no extra settings")
    effort = _EFFORT_MAP.get(opts.effort) if opts.effort else None
    if effort is None and opts.thinking == THINKING_OFF:
        effort = "low"
    elif effort is None and opts.thinking == THINKING_ON:
        note_dropped("claude-code", model, "thinking on",
                     "Claude Code decides when to think; set an effort level instead")
    return effort, opts.max_output_tokens


def _record_stats(data: dict) -> None:
    path = os.environ.get(STATS_ENV)
    if not path:
        return
    keep = {k: data.get(k) for k in (
        "num_turns", "duration_ms", "duration_api_ms", "total_cost_usd", "usage", "is_error",
    )}
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(keep) + "\n")
    except OSError:
        # Diagnostics only: an unwritable stats file must not fail a description.
        pass


def result_error(data: dict) -> Optional[str]:
    """The failure message from a ``result`` record, or None on success."""
    text = (data.get("result") or "").strip()
    if not data.get("is_error") and text:
        return None
    message = text or data.get("subtype") or "no response"
    # Advice only. Whether a failure stops a batch is decided by
    # ClaudeCodeProvider.describe asking `claude auth status`.
    if _SIGN_IN_WORDING.search(message):
        message += " — run: claude auth login"
    return f"Claude Code: {message}"


def init_event_problem(event: dict) -> Optional[str]:
    """IDT's message when a stream-json ``system/init`` event shows the run is
    about to use an API key or a token that isn't a claude.ai sign-in, else None.

    Only an init event may be passed: ``cli_agents.claude_uses_api_key`` raises
    ValueError for any other. ``claude auth status`` can report a claude.ai
    sign-in while a settings file's ``env`` still hands Claude Code a key, which
    only the init event shows.

    ``cli_agents`` counts a ``CLAUDE_CODE_OAUTH_TOKEN`` (a ``claude setup-token``
    token) as the subscription; IDT refuses it here too, as ``check_subscription``
    refuses ``oauth_token``, so both checks follow the same rule.
    """
    token_source = event.get("tokenSource")
    if cli_agents.claude_uses_api_key(event):
        source = event.get("apiKeySource")
        if source in (None, "", "none"):
            source = token_source
    elif token_source == "CLAUDE_CODE_OAUTH_TOKEN":
        return (
            "Claude Code is set to use a CLAUDE_CODE_OAUTH_TOKEN, not a claude.ai "
            "sign-in. Remove that token from Claude Code's settings or environment, "
            "then run: claude auth login"
        )
    else:
        return None
    return (
        f"Claude Code is set to use '{source}', not a claude.ai subscription, so it "
        "would bill an API account. Remove that key from Claude Code's settings or "
        "environment, then run: claude auth login"
    )


def usage_tokens(data: dict) -> Tuple[int, int]:
    """(input, output) tokens from a ``result`` record; cached input counts."""
    usage = data.get("usage") or {}
    input_tokens = (
        (usage.get("input_tokens") or 0)
        + (usage.get("cache_read_input_tokens") or 0)
        + (usage.get("cache_creation_input_tokens") or 0)
    )
    return input_tokens, usage.get("output_tokens") or 0


def run_claude(
    content: Sequence[dict],
    model: str,
    system_prompt: str,
    *,
    partial: bool = False,
    timeout: Optional[float] = None,
    max_output_tokens: Optional[int] = None,
    claude: Optional[str] = None,
    effort: Optional[str] = None,
) -> Iterator[Tuple[str, object]]:
    """Run one ``claude -p`` request and yield what comes back.

    ``content`` is a list of Messages-API content blocks (text, image,
    document) forming one user turn. Yields ``("delta", str)`` for each piece
    of answer text when ``partial`` is set, then exactly one
    ``("result", dict)``; raises ClaudeCodeError when no result arrives.

    A generator so chat can stream and cancel: closing it kills the process in
    the ``finally``, the same contract as the SDK-backed chat providers. The
    child runs in a ``cli_agents.ProcessTree``, so a cancel or timeout ends
    everything it started, not just ``claude`` itself.

    Raises ClaudeCodeSignInError, before any answer, if the run's ``system/init``
    event shows an API key or a token that isn't the subscription. That event
    comes after the message is written, so a request may already have gone.
    """
    claude = require_claude(claude)

    message = {"type": "user", "message": {"role": "user", "content": list(content)}}
    payload = json.dumps(message) + "\n"
    extra_env = {}
    if max_output_tokens:
        extra_env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(int(max_output_tokens))

    # An empty scratch directory as the working directory, so Claude Code does
    # not pick up whatever project (and CLAUDE.md) the app happens to run in.
    scratch = tempfile.mkdtemp(prefix="idt-cc-")
    prompt_file = Path(scratch) / "system_prompt.txt"
    # Hidden and started suspended on Windows until it is in a kill-on-close job;
    # its own process group elsewhere.
    tree = cli_agents.ProcessTree()
    try:
        prompt_file.write_text(system_prompt, encoding="utf-8")
        proc = subprocess.Popen(
            build_command(claude, model, str(prompt_file), partial, effort=effort),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
            cwd=scratch, env=_child_env(extra_env), **tree.popen_kwargs(),
        )
    except OSError as exc:
        tree.close()
        shutil.rmtree(scratch, ignore_errors=True)
        raise ClaudeCodeError(f"Could not start Claude Code: {exc}")
    try:
        tree.attach(proc)
    except OSError as exc:
        # attach has already killed a child it couldn't resume.
        tree.close()
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            stream.close()
        proc.wait()
        shutil.rmtree(scratch, ignore_errors=True)
        raise ClaudeCodeError(f"Could not start Claude Code: {exc}")

    stderr_lines: List[str] = []
    timed_out = threading.Event()

    def feed_stdin():
        # Separate thread: a large image payload must not deadlock against
        # the child filling its stdout pipe before it has read all of stdin.
        try:
            proc.stdin.write(payload)
            proc.stdin.close()
        except (OSError, ValueError):
            # The process died or was killed (timeout, Stop) before reading
            # everything; the reader loop reports that, not this thread.
            pass

    def drain_stderr():
        for line in proc.stderr:
            stderr_lines.append(line)

    def on_timeout():
        timed_out.set()
        tree.kill()

    stderr_thread = threading.Thread(target=drain_stderr, daemon=True)
    threads = [threading.Thread(target=feed_stdin, daemon=True), stderr_thread]
    for t in threads:
        t.start()
    timer = threading.Timer(timeout, on_timeout) if timeout else None
    if timer:
        timer.daemon = True
        timer.start()

    result = None
    finished = False   # stdout ended on its own, rather than an error, Stop or init refusal
    try:
        for line in proc.stdout:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "system" and event.get("subtype") == "init":
                problem = init_event_problem(event)
                if problem:
                    # The finally below kills the run. Claude Code sends init only
                    # after reading the message, so a request may already be out.
                    _forget_subscription()
                    raise ClaudeCodeSignInError(problem)
            elif kind == "stream_event" and partial:
                inner = event.get("event") or {}
                if inner.get("type") == "content_block_delta":
                    delta = inner.get("delta") or {}
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        yield ("delta", delta["text"])
            elif kind == "result":
                result = event
        finished = True
    finally:
        if timer:
            timer.cancel()
        # No proc.poll() here: outside Windows it reaps the child, after which
        # cli_agents rightly refuses to signal its process group.
        if not finished or timed_out.is_set():
            tree.kill()
            # Ends the child even if the tree couldn't (no job on Windows and a
            # failed taskkill); harmless when it has already gone. Keep it
            # after tree.kill(): outside Windows Popen.kill() polls first, so
            # it reaps an exited child, and tree.close() below then skips the
            # process group. tree.kill() has already signalled the group.
            try:
                proc.kill()
            except OSError:
                pass
        # Before wait(), on every path: closing the job (Windows) or killing the
        # process group (elsewhere) ends anything the run left behind. A child
        # that has already exited keeps its exit code.
        tree.close()
        proc.wait()
        shutil.rmtree(scratch, ignore_errors=True)

    if timed_out.is_set():
        raise ClaudeCodeError(f"Claude Code did not finish within {int(timeout)}s")
    if result is None:
        # The process has exited, so its stderr is at its end; let the reader catch up.
        stderr_thread.join(timeout=5)
        detail = "".join(stderr_lines).strip()[:500] or f"exit code {proc.returncode}"
        raise ClaudeCodeError(f"Claude Code returned no result: {detail}")
    _record_stats(result)
    yield ("result", result)


# ---------------------------------------------------------------------------
# Image description
# ---------------------------------------------------------------------------


# The image limits and fit_image live in providers.claude, so the Claude API
# path doesn't import app-kit; re-exported here for existing callers.
from .claude import (  # noqa: E402
    ACCEPTED_TYPES, FIT_LONG_EDGE, MAX_IMAGE_BYTES, MAX_IMAGE_SIDE, fit_image,
)


def image_block(image_bytes: bytes, mime_type: str) -> dict:
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": mime_type,
            "data": base64.standard_b64encode(image_bytes).decode("ascii"),
        },
    }


class ClaudeCodeProvider(BaseProvider):
    """One image, one prompt, one description, through the subscription."""

    def __init__(self, model: str = DEFAULT_MODEL, check_auth: bool = True,
                 options=None):
        self._model = model or DEFAULT_MODEL
        #: GenerationOptions; None means automatic.
        self._options = options
        self._claude = require_claude()
        if check_auth:
            check_subscription(self._claude)

    @property
    def provider_name(self) -> str:
        return "claude-code"

    @property
    def model_name(self) -> str:
        return self._model

    def describe(self, image_bytes: bytes, mime_type: str, prompt: str) -> DescriptionResult:
        image_bytes, mime_type = fit_image(image_bytes, mime_type)
        content = [image_block(image_bytes, mime_type), {"type": "text", "text": prompt}]
        data = None
        effort, max_output_tokens = describe_settings(self._model, self._options)
        for kind, value in run_claude(
            content, self._model, DESCRIBE_SYSTEM_PROMPT,
            timeout=DESCRIBE_TIMEOUT_SECONDS, claude=self._claude,
            effort=effort, max_output_tokens=max_output_tokens,
        ):
            if kind == "result":
                data = value
        error = result_error(data)
        if error:
            # A sign-in that expired mid-batch shows up here as an ordinary
            # failed run. Ask the CLI whether it is still signed in, so the
            # caller gets a ClaudeCodeSignInError it can stop the batch on.
            try:
                check_subscription(self._claude, force=True)
            except ClaudeCodeSignInError:
                raise ClaudeCodeSignInError(error)
            except ClaudeCodeError:
                pass   # status unreadable: report the original failure
            raise ClaudeCodeError(error)
        input_tokens, output_tokens = usage_tokens(data)
        return DescriptionResult(
            text=data["result"].strip(),
            model=self._model,
            provider="claude-code",
            input_tokens=input_tokens or None,
            output_tokens=output_tokens or None,
        )
