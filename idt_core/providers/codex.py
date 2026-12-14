"""
Codex provider — image descriptions from OpenAI's models through the ``codex``
CLI, billed to the user's ChatGPT subscription (Plus/Pro/Business) instead of
an API key.

Every request is one ``codex exec`` run: a fresh, unsaved (``--ephemeral``)
session in an empty scratch folder, with the picture attached by ``--image``
and the prompt on standard input, never on the command line.

What a run looks like (``codex exec --json``, measured with Codex 0.172 on a
ChatGPT sign-in; the lines are in ``pytest_tests/fixtures/codex_exec/``)::

    {"type":"thread.started","thread_id":"..."}
    {"type":"turn.started"}
    {"type":"item.completed","item":{"id":"item_0","type":"agent_message","text":"..."}}
    {"type":"turn.completed","usage":{"input_tokens":13318,"cached_input_tokens":8448,
                                      "output_tokens":18,"reasoning_output_tokens":0}}

A failure ends with ``{"type":"turn.failed","error":{"message":...}}`` after
one or more ``{"type":"error","message":...}`` events; a warning arrives as an
``item.completed`` whose item is ``{"type":"error"}``. The answer comes whole,
in one ``agent_message``: there are no text deltas, so nothing here streams.

Overhead. A plain ``codex exec`` carries Codex's agent instructions and tool
definitions: about 18,100 input tokens for a 64-pixel picture. Replacing the
instructions with a two-line one (``model_instructions_file``) brought that to
about 13,300; the rest is tool definitions, which ``exec`` has no switch for.

Billing guard. The point is "never touch API credits", so:

* nothing runs unless ``codex login status`` says "Logged in using ChatGPT",
  asked before every request (it answers in about 50 ms);
* ``OPENAI_*``, ``AZURE_OPENAI_*``, ``CODEX_API_KEY`` and the other variables
  app-kit's ``cli_agents.codex_child_environment`` names are stripped from the
  child, so an API key set for other tools can't be used;
* ``--ignore-user-config`` keeps ``~/.codex/config.toml`` out of the run: a
  ``model_provider`` there could point Codex at another endpoint or account,
  and its ``notify`` program would otherwise run once per picture. The sign-in
  still comes from ``CODEX_HOME``;
* a run whose events show the OpenAI API (``api.openai.com``, an API-key
  error) rather than the ChatGPT backend is stopped at once and raised as a
  sign-in error, which stops a batch.

One gap: ``codex login status`` and ``codex app-server`` (the model list)
still read ``config.toml``; ``login status`` doesn't take
``--ignore-user-config`` (measured: "unexpected argument"). A setting there
that changed which sign-in is used could make the check and the run disagree.
The run-time check above is the backstop for that.

``forced_login_method = "chatgpt"`` was tried and deliberately not used: with
an API-key sign-in, Codex answers it by logging the user out, which is a
change to the user's Codex setup that IDT has no business making.

Finding the native ``codex`` program, the child's environment, the sign-in
check, the model list (``codex app-server``) and the process tree come from
app-kit's ``theideaplace_appkit.cli_agents`` and ``codex_app_server``. The
wording the user sees stays here.

This runs as whoever is signed in to Codex on the machine. It is for a person
using their own subscription, not for serving other users.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

# Absolute and at module level, so PyInstaller bundles them (they're also in every spec's
# hiddenimports). A third-party package, so the same import works from source and frozen.
from theideaplace_appkit import cli_agents, codex_app_server

from .base import BaseProvider, DescriptionResult

__all__ = [
    "CodexError",
    "CodexProvider",
    "CodexModelError",
    "CodexSignInError",
    "CodexVersionError",
    "DEFAULT_MODEL",
    "build_command",
    "check_subscription",
    "default_model",
    "find_codex",
    "is_available",
    "list_models_live",
    "missing_message",
    "require_codex",
    "run_codex",
]

#: No fixed default: Codex's own default model is the one its model list marks
#: (``default_model``). Empty means "let Codex choose" (no ``--model``).
DEFAULT_MODEL = ""

#: Replaces Codex's agent instructions, which are written for coding work.
DESCRIBE_INSTRUCTIONS = (
    "You describe images. Follow the user's instructions about the image and "
    "reply with only the description itself, no preamble. Do not run commands "
    "or use tools."
)

DESCRIBE_TIMEOUT_SECONDS = 300

#: How long ``codex login status`` may take before it counts as not answering.
LOGIN_STATUS_TIMEOUT_SECONDS = 30

#: How long listing the models through ``codex app-server`` may take.
MODEL_LIST_TIMEOUT_SECONDS = 20.0

_INSTALL_HINT = (
    "Codex is not installed, or IDT couldn't find its program. Install the Codex "
    "CLI (npm install -g @openai/codex, or from https://developers.openai.com/codex), "
    "then run: codex login"
)

_LOGIN_ADVICE = "Run: codex login, and sign in with your ChatGPT account"

#: Where a run's own messages show it is on the OpenAI API, billed to an API
#: key, rather than the ChatGPT backend (chatgpt.com/backend-api/codex).
#: Measured: an API-key sign-in fails with "... url: https://api.openai.com/v1/
#: responses ... auth error code: invalid_api_key", and a forced ChatGPT login
#: with "ChatGPT login is required, but an API key is currently being used".
_API_KEY_SIGNS = re.compile(
    r"api\.openai\.com|platform\.openai\.com/account/api-keys|invalid_api_key"
    r"|an API key is currently being used",
    re.IGNORECASE,
)

#: What ``codex login status`` says, measured with Codex 0.172, when its home
#: holds an API key: "API key configured - sk-...", then "Authentication is
#: checked when you send a request."
_API_KEY_STATUS = re.compile(r"^api key|authentication is checked when you send",
                             re.IGNORECASE)

#: What an older Codex's argument parser says about an option it doesn't know
#: (measured: `codex login status --ignore-user-config` on 0.172 prints
#: "error: unexpected argument '--ignore-user-config' found").
_TOO_OLD = re.compile(r"unexpected argument|unrecognized subcommand|unknown option",
                      re.IGNORECASE)

#: The only items a describing run should produce. Anything else (a command,
#: a file change, an MCP or web-search call) means the model went for a tool.
_ALLOWED_ITEMS = frozenset({"agent_message", "reasoning", "error", "todo_list"})

#: Measured: "The 'x' model is not supported when using Codex with a ChatGPT account."
_UNSUPPORTED_MODEL = re.compile(r"model is not supported", re.IGNORECASE)


class CodexError(RuntimeError):
    """Codex is missing, signed out, on the wrong account type, or a run failed."""


class CodexSignInError(CodexError):
    """Codex is signed out, or signed in some way other than a ChatGPT account.

    Decided from ``codex login status`` or from a run that shows it is on the
    OpenAI API, never from a guess. Every request fails or would bill an API
    account until the user runs ``codex login``, so a batch stops on it.
    """

    #: Read by ``pipeline.is_setup_failure``: ``idt describe`` stops the run on
    #: the first one instead of failing each remaining image.
    setup = True


class CodexVersionError(CodexError):
    """The Codex CLI is too old to take IDT's options. Every picture would fail
    the same way, so a batch stops on it."""

    setup = True


class CodexModelError(CodexError):
    """The chosen model isn't one Codex offers on a ChatGPT account. Every
    picture would fail the same way, so a batch stops on it."""

    setup = True


# ---------------------------------------------------------------------------
# Locating and checking the CLI
# ---------------------------------------------------------------------------


def find_codex() -> Optional[str]:
    """Path to the native ``codex`` program, or None.

    ``cli_agents.find_codex`` only ever returns a native program: never the
    npm ``codex.cmd`` shim (cmd.exe re-reads its arguments) or its Node script,
    and it looks in the npm, installer and Codex app folders by name, since an
    app started from the Finder or a desktop menu doesn't get the shell's PATH.
    """
    return cli_agents.find_codex()


def missing_message() -> str:
    """Why no usable ``codex`` was found, in IDT's words."""
    return _INSTALL_HINT


def require_codex(codex: Optional[str] = None) -> str:
    """``codex`` if given, else the native program's path; raises CodexError
    naming the fix when there isn't one."""
    found = codex or find_codex()
    if not found:
        raise CodexError(missing_message())
    return found


def is_available() -> bool:
    """True if the CLI is installed. Says nothing about sign-in; cheap."""
    return find_codex() is not None


def _child_env() -> dict:
    """The child's environment: ``cli_agents.codex_child_environment()``, which
    drops every ``OPENAI_*`` and ``AZURE_OPENAI_*`` variable, ``CODEX_API_KEY``,
    ``CODEX_BASE_URL`` and the rest of its list."""
    return cli_agents.codex_child_environment()


def check_subscription(codex: Optional[str] = None) -> None:
    """Raise unless Codex is signed in with a ChatGPT account.

    An API-key sign-in would bill an API account, which is exactly what this
    provider exists to avoid, so it is refused rather than warned about. Not
    cached: ``codex login status`` answers in about 50 ms, so it is asked
    before every request, and a switch to an API key mid-batch is caught at
    the next picture.
    """
    codex = require_codex(codex)
    status = cli_agents.check_codex_login(codex, timeout=LOGIN_STATUS_TIMEOUT_SECONDS)
    if not status.known:
        problem, detail = status.problem, status.detail
        if problem == cli_agents.MISSING:
            raise CodexError(missing_message())
        if problem == cli_agents.TIMED_OUT:
            raise CodexError(f"Could not run 'codex login status': no answer within {detail}")
        if problem == cli_agents.NOT_STARTED:
            raise CodexError(f"Could not run 'codex login status': {detail}")
        # Measured: with an API key in CODEX_HOME's auth.json, Codex 0.172 prints
        # "API key configured - sk-..." and then "Authentication is checked when
        # you send a request.", neither of which app-kit recognizes as a status
        # line; its detail is the last line, with nothing after " - " kept.
        if _API_KEY_STATUS.search(detail):
            raise CodexSignInError(
                "Codex is set to use an API key, not a ChatGPT sign-in, so it would "
                f"bill an API account. {_LOGIN_ADVICE}")
        # Anything else unrecognized: a ChatGPT sign-in can't be confirmed, and
        # nothing runs until it can, so this stops a batch too.
        raise CodexSignInError(
            f"Codex didn't report a ChatGPT sign-in (it said: {detail}). {_LOGIN_ADVICE}")
    if not status.logged_in:
        raise CodexSignInError(f"Codex is not signed in. {_LOGIN_ADVICE}")
    if not status.chatgpt:
        how = "an API key" if status.method == "api_key" else "something other than ChatGPT"
        raise CodexSignInError(
            f"Codex is signed in with {how}, not a ChatGPT account, so it would bill an "
            f"API account. {_LOGIN_ADVICE}")


# ---------------------------------------------------------------------------
# Models, from `codex app-server`
# ---------------------------------------------------------------------------


def list_models_live(timeout: float = MODEL_LIST_TIMEOUT_SECONDS) -> List[dict]:
    """The models Codex offers that take pictures, as catalog records
    (``{"id", "name", "created", "description", "recommended",
    "supports_vision"}``), in Codex's own order. Raises when Codex is missing
    or the list can't be read. **Blocking**: starts ``codex app-server``.

    Codex lists what it offers, not what the account is entitled to; a model
    the plan doesn't include fails with a clear message on first use.
    """
    models = codex_app_server.list_models(
        require_codex(), timeout=timeout, client_name="idt",
        client_title="Image Description Toolkit")
    records = []
    for model in models:
        if not model.takes_images:
            continue
        records.append({
            "id": model.model,
            "name": model.display_name,
            # The catalog orders live-only models newest first; equal stamps keep
            # Codex's own order, which puts its default first.
            "created": 0,
            "description": ("Codex's default; uses your ChatGPT plan" if model.is_default
                            else "Uses your ChatGPT plan"),
            "recommended": bool(model.is_default),
            "supports_vision": True,
        })
    return records


def default_model() -> str:
    """Codex's default model, from the model list (cached, else asked now), or
    "" if it can't be told, which lets Codex choose."""
    try:
        from . import catalog

        entries = catalog.cached_models("codex")
        if not entries:
            entries = catalog.refresh_models("codex") or []
        for entry in entries:
            if entry.recommended:
                return entry.id
        return entries[0].id if entries else ""
    except Exception:  # noqa: BLE001 - a default must never stop a run
        return ""


# ---------------------------------------------------------------------------
# Running one request
# ---------------------------------------------------------------------------


def _toml_string(value: str) -> str:
    """``value`` as a TOML basic string, for a ``-c key=value`` override.
    JSON's string escapes are valid TOML ones."""
    return json.dumps(value)


def build_command(codex: str, model: str, image_path: str, instructions_file: str,
                  effort: Optional[str] = None) -> List[str]:
    """The ``codex exec`` command line. The prompt goes on standard input
    (the trailing ``-``), never here.

    ``--image=`` is written joined: ``--image`` takes several values, so a
    separate value would also swallow the ``-`` after it.
    """
    cmd = [
        codex, "exec",
        "--json",
        "--ephemeral",
        "--skip-git-repo-check",
        "--sandbox", "read-only",
        "--ignore-user-config",
        "--ignore-rules",
        "--color", "never",
        "-c", f"model_instructions_file={_toml_string(instructions_file)}",
        f"--image={image_path}",
    ]
    if model:
        cmd += ["--model", model]
    if effort:
        cmd += ["-c", f"model_reasoning_effort={_toml_string(effort)}"]
    cmd.append("-")
    return cmd


_EFFORT_MAP = {"minimal": "low", "low": "low", "medium": "medium", "high": "high"}


def describe_settings(model: str, opts) -> Optional[str]:
    """The reasoning effort for a description, from GenerationOptions, or None
    for the model's own default.

    Codex takes a reasoning effort and nothing else: no sampling settings and
    no output limit. "Minimal" and "thinking off" ask for low, the least every
    Codex model takes.
    """
    from ..generation import THINKING_OFF, THINKING_ON, GenerationOptions, note_dropped

    opts = opts or GenerationOptions()
    for setting in ("temperature", "top_p", "top_k", "repeat_penalty"):
        if getattr(opts, setting) is not None:
            note_dropped("codex", model, setting, "Codex takes no sampling settings")
    if opts.max_output_tokens is not None:
        note_dropped("codex", model, "max_output_tokens", "Codex takes no output limit")
    if opts.extra:
        note_dropped("codex", model, ", ".join(map(str, opts.extra)),
                     "Codex takes no extra settings")
    effort = _EFFORT_MAP.get(opts.effort) if opts.effort else None
    if effort is None and opts.thinking == THINKING_OFF:
        effort = "low"
    elif effort is None and opts.thinking == THINKING_ON:
        note_dropped("codex", model, "thinking on",
                     "Codex decides how much to reason; set an effort level instead")
    return effort


def usage_tokens(usage: Optional[dict]) -> Tuple[int, int]:
    """(input, output) tokens from a ``turn.completed`` event's ``usage``.
    ``cached_input_tokens`` is part of ``input_tokens``, and reasoning is part
    of ``output_tokens``, as in OpenAI's own usage records."""
    usage = usage or {}
    return int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)


def _event_message(event: dict) -> str:
    """The message an ``error`` or ``turn.failed`` event carries."""
    if event.get("type") == "turn.failed":
        error = event.get("error")
        return str(error.get("message") or "") if isinstance(error, dict) else str(error or "")
    return str(event.get("message") or "")


def _api_key_problem() -> CodexSignInError:
    # The server's own text isn't repeated: it can hold part of a key.
    return CodexSignInError(
        "Codex used an API key for this request, not your ChatGPT sign-in, so it was "
        f"stopped. {_LOGIN_ADVICE}")


def run_codex(
    prompt: str,
    image_path: str,
    model: str,
    *,
    instructions: str = DESCRIBE_INSTRUCTIONS,
    effort: Optional[str] = None,
    timeout: Optional[float] = None,
    codex: Optional[str] = None,
) -> Iterator[Tuple[str, object]]:
    """Run one ``codex exec`` request and yield what comes back.

    Yields ``("message", str)`` for each ``agent_message`` the run completes,
    then exactly one ``("result", {"text": str, "usage": dict})``, where
    ``text`` is the last message. Raises CodexError when the turn fails or no
    result arrives, CodexSignInError the moment an event shows the run is on
    an API key, and CodexModelError when the model isn't offered on ChatGPT.

    A generator so a caller can cancel: closing it kills the run in the
    ``finally``. The child runs in a ``cli_agents.ProcessTree``, so a cancel or
    timeout ends everything it started, not just ``codex`` itself.
    """
    codex = require_codex(codex)

    # An empty scratch directory as the working directory, so Codex does not
    # pick up whatever project (and AGENTS.md) the app happens to run in.
    scratch = tempfile.mkdtemp(prefix="idt-codex-")
    instructions_file = Path(scratch) / "instructions.txt"
    # Hidden and started suspended on Windows until it is in a kill-on-close job;
    # its own process group elsewhere.
    tree = cli_agents.ProcessTree()
    try:
        instructions_file.write_text(instructions, encoding="utf-8")
        proc = subprocess.Popen(
            build_command(codex, model, image_path, str(instructions_file), effort=effort),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
            cwd=scratch, env=_child_env(), **tree.popen_kwargs(),
        )
    except OSError as exc:
        tree.close()
        shutil.rmtree(scratch, ignore_errors=True)
        raise CodexError(f"Could not start Codex: {exc}")
    try:
        tree.attach(proc)
    except OSError as exc:
        # attach has already killed a child it couldn't resume.
        tree.close()
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            stream.close()
        proc.wait()
        shutil.rmtree(scratch, ignore_errors=True)
        raise CodexError(f"Could not start Codex: {exc}")

    stderr_lines: List[str] = []
    timed_out = threading.Event()

    def feed_stdin():
        # Separate thread, so a long prompt can't deadlock against the child
        # filling its stdout pipe before it has read all of stdin.
        try:
            proc.stdin.write(prompt)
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

    text: Optional[str] = None
    usage: Optional[dict] = None
    failure: Optional[str] = None
    last_error = ""
    tool_used: Optional[str] = None
    finished = False   # stdout ended on its own, rather than an error, Stop or refusal
    try:
        for line in proc.stdout:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind in ("error", "turn.failed"):
                message = _event_message(event)
                if _API_KEY_SIGNS.search(message):
                    # The finally below kills the run before Codex retries.
                    raise _api_key_problem()
                if kind == "turn.failed":
                    failure = message or last_error or "the request failed"
                else:
                    last_error = message
            elif kind in ("item.started", "item.updated", "item.completed"):
                item = event.get("item")
                if not isinstance(item, dict):
                    continue
                item_type = item.get("type")
                if item_type not in _ALLOWED_ITEMS:
                    # A command, file change, tool or web search: a picture's own
                    # text may have asked for it. The finally below kills the run
                    # before anything it read can come back as a description.
                    tool_used = str(item_type)
                    break
                if kind != "item.completed":
                    continue
                if item_type == "agent_message":
                    text = str(item.get("text") or "")
                    yield ("message", text)
                elif item_type == "error" and _API_KEY_SIGNS.search(
                        str(item.get("message") or "")):
                    raise _api_key_problem()
            elif kind == "turn.completed":
                usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
        # Not after a break for a tool: that run is killed below.
        finished = tool_used is None
    finally:
        if timer:
            timer.cancel()
        # No proc.poll() here: outside Windows it reaps the child, after which
        # cli_agents rightly refuses to signal its process group.
        if not finished or timed_out.is_set():
            tree.kill()
            # Ends the child even if the tree couldn't (no job on Windows and a
            # failed taskkill); harmless when it has already gone. Kept after
            # tree.kill(): outside Windows Popen.kill() polls first, so it reaps
            # an exited child, and tree.close() would then skip the group.
            try:
                proc.kill()
            except OSError:
                pass
        # Before wait(), on every path: closing the job (Windows) or killing the
        # process group (elsewhere) ends anything the run left behind.
        tree.close()
        proc.wait()
        shutil.rmtree(scratch, ignore_errors=True)

    if timed_out.is_set():
        raise CodexError(f"Codex did not finish within {int(timeout)}s")
    if tool_used is not None:
        raise CodexError(
            f"Codex started to use a tool ({tool_used}) instead of only describing the "
            "picture, so it was stopped. Text in the picture may have asked for it.")
    if failure is not None:
        if _UNSUPPORTED_MODEL.search(failure):
            raise CodexModelError(f"Codex: {failure} Choose another Codex model.")
        raise CodexError(f"Codex: {failure}")
    if usage is None or text is None:
        stderr_thread.join(timeout=5)
        detail = (last_error or "".join(stderr_lines).strip()[-500:]
                  or f"exit code {proc.returncode}")
        if _API_KEY_SIGNS.search(detail):
            raise _api_key_problem()
        if _TOO_OLD.search(detail):
            # An older Codex that doesn't know one of the options: every picture
            # would fail the same way, so a batch stops here.
            raise CodexVersionError(
                f"This version of Codex is too old for IDT ({detail[:200]}). "
                "Update the Codex CLI (npm install -g @openai/codex), then try again.")
        raise CodexError(f"Codex returned no result: {detail}")
    yield ("result", {"text": text, "usage": usage})


# ---------------------------------------------------------------------------
# Image description
# ---------------------------------------------------------------------------


# Pictures over 5 MB are scaled down first, as for Claude: fewer bytes to send,
# and well inside what OpenAI's models take.
from .claude import fit_image  # noqa: E402

_EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif",
               "image/webp": ".webp"}


class CodexProvider(BaseProvider):
    """One image, one prompt, one description, through the ChatGPT subscription."""

    def __init__(self, model: str = DEFAULT_MODEL, check_auth: bool = True,
                 options=None):
        self._codex = require_codex()
        if check_auth:
            check_subscription(self._codex)
        self._model = model or default_model()
        #: GenerationOptions; None means automatic.
        self._options = options

    @property
    def provider_name(self) -> str:
        return "codex"

    @property
    def model_name(self) -> str:
        return self._model

    def describe(self, image_bytes: bytes, mime_type: str, prompt: str) -> DescriptionResult:
        # Every request: a sign-in switched to an API key mid-batch stops here,
        # before anything is sent.
        check_subscription(self._codex)
        image_bytes, mime_type = fit_image(image_bytes, mime_type)
        effort = describe_settings(self._model, self._options)
        folder = tempfile.mkdtemp(prefix="idt-codex-image-")
        try:
            image_path = Path(folder) / ("image" + _EXTENSIONS.get(mime_type, ".jpg"))
            image_path.write_bytes(image_bytes)
            result = None
            try:
                for kind, value in run_codex(prompt, str(image_path), self._model,
                                             effort=effort, timeout=DESCRIBE_TIMEOUT_SECONDS,
                                             codex=self._codex):
                    if kind == "result":
                        result = value
            except (CodexSignInError, CodexModelError, CodexVersionError):
                raise
            except CodexError as exc:
                # A sign-in that expired mid-batch shows up as an ordinary
                # failed run. Ask Codex whether it is still signed in, so the
                # caller gets a CodexSignInError it can stop the batch on.
                try:
                    check_subscription(self._codex)
                except CodexSignInError as signed_out:
                    raise signed_out from exc
                except CodexError:
                    pass   # status unreadable: report the original failure
                raise
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        text = (result or {}).get("text", "").strip()
        if not text:
            raise CodexError("Codex: the answer was empty")
        input_tokens, output_tokens = usage_tokens(result.get("usage"))
        return DescriptionResult(
            text=text,
            model=self._model,
            provider="codex",
            input_tokens=input_tokens or None,
            output_tokens=output_tokens or None,
        )
