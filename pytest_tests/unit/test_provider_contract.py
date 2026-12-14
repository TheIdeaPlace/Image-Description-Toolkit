"""Every AIProvider subclass, driven through real failures.

Issue #228. The previous guard here scanned ai_providers.py for string literals
that already contained the words "status code" and checked those classified
correctly. A provider that invented its own wording was invisible to it -- the
exact defect that shipped: OllamaProvider returned "Error: HTTP 500", which
contains no "status code", so the scanner had nothing to look at and
retry_on_api_error treated every Ollama 5xx as permanent for nine months.

This file inverts the check. Instead of asking "does the wording that exists
look right", it enumerates AIProvider's subclasses at runtime and demands that
each one be driven through an injected 200 / 429 / 500 / 401 / timeout and
classify the way it claims to. A provider added later cannot opt out: with no
driver registered, test_every_provider_subclass_has_a_fault_injection_driver
fails and names it.

The strongest test in here is _500_then_200: it asserts a description comes
back after a transient failure. That fails if the wording is wrong, if the
retry decorator is missing, or if a delegating provider forgets to delegate --
three separate ways the bug could recur, caught by one assertion.
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT / "imagedescriber"))

from ai_providers import (  # noqa: E402
    AIProvider,
    AppleProvider,
    ClaudeCodeProvider,
    ClaudeProvider,
    CodexProvider,
    ErrorKind,
    MLXProvider,
    OllamaCloudProvider,
    OllamaProvider,
    WindowsAIProvider,
    OpenAIProvider,
    ProviderError,
    RETRYABLE_KINDS,
    retry_on_api_error,
    _is_retryable_error,
    format_provider_error,
    kind_for_status,
)


# ===========================================================================
# Fault injection
#
# An "outcome script" is a list consumed one entry per API call:
#   ("ok", text)      -- a successful description
#   ("http", status)  -- an HTTP failure with that status
#   ("timeout", None) -- a transport timeout
#   ("garbage", None) -- a response the provider cannot parse
# Each driver knows how to make its provider's transport produce them.
# ===========================================================================

OK = "a cluttered desk with a coffee cup"


class _ScriptExhausted(AssertionError):
    pass


class _Script:
    """Pops outcomes in order; the last one repeats forever."""

    def __init__(self, outcomes):
        if not outcomes:
            raise _ScriptExhausted("an outcome script needs at least one entry")
        self._outcomes = list(outcomes)
        self.calls = 0

    def next(self):
        self.calls += 1
        if len(self._outcomes) > 1:
            return self._outcomes.pop(0)
        return self._outcomes[0]


# -- fake SDK exceptions ----------------------------------------------------
# Named to match what classify_provider_exception keys off, so the drivers
# exercise the same branches the real SDKs trigger.

class RateLimitError(Exception):
    status_code = 429


class AuthenticationError(Exception):
    status_code = 401


class APIStatusError(Exception):
    def __init__(self, message, status_code):
        super().__init__(message)
        self.status_code = status_code


class APITimeoutError(Exception):
    pass


def _sdk_exception(status):
    if status == 429:
        return RateLimitError(f"rate limited (status {status})")
    if status == 401:
        return AuthenticationError(f"invalid api key (status {status})")
    return APIStatusError(f"upstream said {status}", status)


# ===========================================================================
# Drivers -- one per AIProvider subclass
# ===========================================================================

class ProviderDriver:
    """Knows how to build a provider whose transport does what we say.

    Every AIProvider subclass needs one of these. That requirement is the
    mechanism: a new provider with no driver fails the suite by name, so its
    author cannot skip declaring how it fails.
    """

    provider_class = None

    #: False for on-device providers, which have no remote to return a status.
    #: Must carry a reason -- "it doesn't apply" has to be argued, not assumed.
    speaks_http = True
    no_http_reason = ""

    def build(self, monkeypatch, tmp_path, outcomes):
        """Return (provider, script). script.calls counts transport calls."""
        raise NotImplementedError


class _OllamaDriver(ProviderDriver):
    provider_class = OllamaProvider

    def _make(self, monkeypatch, outcomes):
        """Fake the ollama SDK client: ImageDescriber describes through
        idt_core's provider, which uses it, since issue #392."""
        import httpx
        import ollama

        script = _Script(outcomes)

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def show(self, _name):
                # The capability probe behind `think`; not a describe call.
                return SimpleNamespace(capabilities=["completion", "vision"],
                                       model_info={"general.architecture": "x"},
                                       parameters="")

            def chat(self, **_kwargs):
                kind, value = script.next()
                if kind == "ok":
                    return SimpleNamespace(
                        message=SimpleNamespace(content=value, thinking=None),
                        done_reason="stop", prompt_eval_count=10, eval_count=5)
                if kind == "http":
                    raise ollama.ResponseError(f"status {value}", value)
                if kind == "timeout":
                    # What the SDK's httpx transport really raises.
                    raise httpx.ReadTimeout("timed out")
                if kind == "garbage":
                    # The SDK fails to parse an unreadable body.
                    raise ValueError("Expecting value: line 1 column 1 (char 0)")
                raise _ScriptExhausted(kind)

        monkeypatch.setattr(ollama, "Client", FakeClient)
        return script

    def build(self, monkeypatch, tmp_path, outcomes):
        script = self._make(monkeypatch, outcomes)
        return OllamaProvider(), script


class _OllamaCloudDriver(_OllamaDriver):
    """Cloud models are served through the same local endpoint.

    OllamaCloudProvider.describe_image carries no @retry_on_api_error of its
    own -- it delegates to OllamaProvider, which has one. That is fine, and the
    500-then-200 case is what proves the delegation is still in place.
    """

    provider_class = OllamaCloudProvider

    def build(self, monkeypatch, tmp_path, outcomes):
        script = self._make(monkeypatch, outcomes)
        return OllamaCloudProvider(), script


class _OpenAIDriver(ProviderDriver):
    provider_class = OpenAIProvider

    def build(self, monkeypatch, tmp_path, outcomes):
        script = _Script(outcomes)

        def create(**_kwargs):
            kind, value = script.next()
            if kind == "ok":
                return SimpleNamespace(
                    id="resp_1",
                    model="gpt-4o",
                    choices=[SimpleNamespace(
                        message=SimpleNamespace(content=value, role="assistant"),
                        finish_reason="stop",
                    )],
                    usage=SimpleNamespace(
                        prompt_tokens=10, completion_tokens=5, total_tokens=15),
                )
            if kind == "http":
                raise _sdk_exception(value)
            if kind == "timeout":
                raise APITimeoutError("Request timed out.")
            if kind == "garbage":
                # A response shaped nothing like the SDK's -- attribute access
                # inside describe_image blows up and must not escape.
                return SimpleNamespace(choices=[])
            raise _ScriptExhausted(kind)

        provider = OpenAIProvider(api_key="sk-test-not-a-real-key")
        provider.client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        return provider, script


class _ClaudeDriver(ProviderDriver):
    provider_class = ClaudeProvider

    def build(self, monkeypatch, tmp_path, outcomes):
        script = _Script(outcomes)

        def create(**_kwargs):
            kind, value = script.next()
            if kind == "ok":
                return SimpleNamespace(
                    content=[SimpleNamespace(text=value)],
                    usage=SimpleNamespace(input_tokens=10, output_tokens=5),
                )
            if kind == "http":
                raise _sdk_exception(value)
            if kind == "timeout":
                raise APITimeoutError("Request timed out.")
            if kind == "garbage":
                return SimpleNamespace(content=[SimpleNamespace()])
            raise _ScriptExhausted(kind)

        provider = ClaudeProvider(api_key="sk-ant-test-not-a-real-key")
        provider.client = SimpleNamespace(
            messages=SimpleNamespace(create=create))
        return provider, script


class _MLXDriver(ProviderDriver):
    provider_class = MLXProvider
    speaks_http = False
    no_http_reason = (
        "MLX runs mlx-vlm on the local Metal GPU. There is no remote, so no "
        "HTTP status exists to classify. Its failures are exceptions, which "
        "are covered by the success/timeout/garbage cases below."
    )

    def build(self, monkeypatch, tmp_path, outcomes):
        script = _Script(outcomes)

        def generate(*_args, **_kwargs):
            kind, value = script.next()
            if kind == "ok":
                return SimpleNamespace(
                    text=value, prompt_tokens=10,
                    generation_tokens=5, generation_tps=1.0, prompt_tps=1.0)
            if kind == "timeout":
                raise APITimeoutError("Metal command buffer timeout")
            if kind == "http":
                raise APIStatusError(f"upstream said {value}", value)
            if kind == "garbage":
                raise RuntimeError("Unrecognized video processor")
            raise _ScriptExhausted(kind)

        # These names only exist when mlx_vlm imported, i.e. never on CI.
        for name, value in (
            ("HAS_MLX_VLM", True),
            ("_mlx_generate", generate),
            ("_mlx_load", lambda _m: (object(), object())),
            ("_mlx_load_config", lambda _m: {}),
            ("_mlx_apply_chat_template", lambda *a, **k: "prompt"),
        ):
            monkeypatch.setattr(f"ai_providers.{name}", value, raising=False)
        monkeypatch.setattr("ai_providers.platform.system", lambda: "Darwin")

        provider = MLXProvider()
        monkeypatch.setattr(
            provider, "_to_jpeg_tempfile",
            lambda p: str(tmp_path / "converted.jpg"))
        monkeypatch.setattr(provider, "_patch_transformers_video_bug",
                            lambda: None)
        return provider, script


class _ClaudeCodeDriver(ProviderDriver):
    provider_class = ClaudeCodeProvider
    speaks_http = False
    no_http_reason = (
        "Claude Code runs the `claude` CLI as a subprocess. The CLI owns the "
        "HTTP connection and its own retries, and reports failure as text in "
        "its result record, never as a status code. Its failures are covered "
        "by the success/timeout/garbage cases below."
    )

    def build(self, monkeypatch, tmp_path, outcomes):
        from idt_core.providers import claude_code
        from idt_core.providers.claude_code import ClaudeCodeError

        script = _Script(outcomes)

        def run_claude(content, model, system_prompt, **_kwargs):
            kind, value = script.next()
            if kind == "ok":
                yield ("result", {"result": value, "is_error": False,
                                  "usage": {"input_tokens": 10, "output_tokens": 5}})
                return
            if kind == "timeout":
                raise ClaudeCodeError("Claude Code did not finish within 300s")
            if kind == "garbage":
                raise ClaudeCodeError("Claude Code returned no result: exit code 1")
            if kind == "http":
                yield ("result", {"result": f"API Error: {value}", "is_error": True})
                return
            raise _ScriptExhausted(kind)

        # No CLI, no sign-in, no subprocess: the transport is run_claude.
        monkeypatch.setattr(claude_code, "find_claude", lambda: "claude")
        monkeypatch.setattr(claude_code, "check_subscription", lambda *a, **k: None)
        monkeypatch.setattr(claude_code, "run_claude", run_claude)
        return ClaudeCodeProvider(), script


class _CodexDriver(ProviderDriver):
    provider_class = CodexProvider
    speaks_http = False
    no_http_reason = (
        "Codex runs the `codex` CLI as a subprocess. The CLI owns the HTTP "
        "connection and its own retries, and reports failure as text in its "
        "error and turn.failed events, never as a status code. Its failures are "
        "covered by the success/timeout/garbage cases below."
    )

    def build(self, monkeypatch, tmp_path, outcomes):
        from idt_core.providers import codex
        from idt_core.providers.codex import CodexError

        script = _Script(outcomes)

        def run_codex(prompt, image_path, model, **_kwargs):
            kind, value = script.next()
            if kind == "ok":
                yield ("result", {"text": value,
                                  "usage": {"input_tokens": 10, "output_tokens": 5}})
                return
            if kind == "timeout":
                raise CodexError("Codex did not finish within 300s")
            if kind == "garbage":
                raise CodexError("Codex returned no result: exit code 1")
            if kind == "http":
                raise CodexError(f"Codex: unexpected status {value}")
            raise _ScriptExhausted(kind)

        # No CLI, no sign-in, no subprocess: the transport is run_codex.
        monkeypatch.setattr(codex, "find_codex", lambda: "codex")
        monkeypatch.setattr(codex, "check_subscription", lambda *a, **k: None)
        monkeypatch.setattr(codex, "run_codex", run_codex)
        return CodexProvider(), script


class _AppleDriver(ProviderDriver):
    provider_class = AppleProvider
    speaks_http = False
    no_http_reason = (
        "Apple Intelligence talks to a local `fm serve` over a Unix socket on "
        "this machine. There is no remote, no account and no rate limiter, so "
        "401, 429, 502 and 503 cannot arise; the statuses that can (a 400 for a "
        "bad request) are permanent and surface as message text. Its real "
        "failure modes -- server start timeout, unreadable response -- are "
        "covered by the timeout and garbage cases below."
    )

    def build(self, monkeypatch, tmp_path, outcomes):
        from idt_core.providers import apple
        from idt_core.providers.apple import AppleFMError

        script = _Script(outcomes)

        def post_chat(_payload, **_kwargs):
            kind, value = script.next()
            if kind == "ok":
                return {"choices": [{"message": {"content": value},
                                     "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
            if kind == "timeout":
                raise AppleFMError(
                    "Apple Intelligence server did not start within 45s: no response")
            if kind == "garbage":
                raise AppleFMError(
                    "Apple Intelligence returned an unreadable response: '<html>'")
            if kind == "http":
                raise AppleFMError(
                    f"Apple Intelligence returned HTTP {value}: invalid_request_error")
            raise _ScriptExhausted(kind)

        # No macOS check, no subprocess, no socket: the transport is post_chat.
        monkeypatch.setattr(apple, "check_ready", lambda *a, **k: None)
        monkeypatch.setattr(apple, "post_chat", post_chat)
        return AppleProvider(), script


class _WindowsAIDriver(ProviderDriver):
    provider_class = WindowsAIProvider
    speaks_http = False
    no_http_reason = (
        "Windows AI talks to its own helper process on this PC over stdin and "
        "stdout. There is no remote, no account and no rate limiter, so 401 and "
        "429 cannot arise; the helper's failures arrive as codes, of which the "
        "transient ones (the helper restarting the model, or dying) are marked "
        "503 and retried -- covered here by the garbage case, which restarts "
        "the helper, and the timeout case."
    )

    def build(self, monkeypatch, tmp_path, outcomes):
        from idt_core.providers import windows_ai
        from idt_core.providers.windows_ai import WindowsAIError

        script = _Script(outcomes)

        class FakeHelper:
            def request(self, kind, mime_type, image_bytes, timeout=None):
                outcome, value = script.next()
                if outcome == "ok":
                    return value
                if outcome == "timeout":
                    raise WindowsAIError(
                        "Windows AI didn't describe the picture within 180 seconds.", timeout=True)
                if outcome == "garbage":
                    raise WindowsAIError(
                        "The Windows AI helper gave an answer IDT can't read: <html>", status_code=503)
                raise _ScriptExhausted(outcome)

        # No Windows check, no helper process: the transport is the helper's request.
        monkeypatch.setattr(windows_ai, "check_ready", lambda *a, **k: {"state": "Ready"})
        monkeypatch.setattr(windows_ai, "_helper", FakeHelper())
        return WindowsAIProvider(), script


DRIVERS = [
    _OllamaDriver(),
    _OllamaCloudDriver(),
    _OpenAIDriver(),
    _ClaudeDriver(),
    _ClaudeCodeDriver(),
    _CodexDriver(),
    _AppleDriver(),
    _WindowsAIDriver(),
    _MLXDriver(),
]

HTTP_DRIVERS = [d for d in DRIVERS if d.speaks_http]


def _driver_id(driver):
    return driver.provider_class.__name__


def _all_subclasses(cls):
    for sub in cls.__subclasses__():
        yield sub
        yield from _all_subclasses(sub)


@pytest.fixture
def image(tmp_path, monkeypatch):
    """A file on disk, with retries instant and api_errors.log out of the repo."""
    monkeypatch.setattr("ai_providers.time.sleep", lambda _s: None)
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "img.jpg"
    path.write_bytes(b"\xff\xd8\xff\xe0not-a-real-jpeg")
    (tmp_path / "converted.jpg").write_bytes(path.read_bytes())
    return str(path)


def _describe(driver, monkeypatch, tmp_path, image_path, outcomes):
    """Run describe_image, returning its description. Failures propagate."""
    provider, script = driver.build(monkeypatch, tmp_path, outcomes)
    result = provider.describe_image(image_path, "describe this", "test-model")
    return result, script


def _describe_expecting_failure(driver, monkeypatch, tmp_path, image_path,
                                outcomes):
    """Run describe_image and return the ProviderError it must raise.

    Providers signal failure by raising, not by returning a string. Anything
    that comes back normally here is a provider that swallowed a failure and
    handed back something a caller would store as the image's description --
    the defect in issue #230 -- so that is a test failure, not a pass.
    """
    provider, script = driver.build(monkeypatch, tmp_path, outcomes)
    try:
        result = provider.describe_image(image_path, "describe this",
                                         "test-model")
    except ProviderError as exc:
        return exc, script

    pytest.fail(
        f"{type(provider).__name__}.describe_image returned "
        f"{result!r} instead of raising ProviderError. A caller cannot tell "
        "that apart from a description."
    )


# ===========================================================================
# The gate: no provider may exist without a driver
# ===========================================================================

def test_every_provider_subclass_has_a_fault_injection_driver():
    """A new provider must declare how it fails, or the suite fails.

    This is the check the old literal-scanning test could not make. Adding a
    GeminiProvider that returns "Error: upstream returned HTTP 503 - retry
    later" -- byte-for-byte the same class of defect as the original bug --
    left the previous suite fully green.
    """
    registered = {d.provider_class for d in DRIVERS}
    missing = sorted(
        cls.__name__ for cls in _all_subclasses(AIProvider)
        if cls not in registered and not getattr(cls, "__abstractmethods__", None)
    )
    assert not missing, (
        "These AIProvider subclasses have no fault-injection driver, so nothing "
        "verifies that their failures are classified correctly:\n  "
        + "\n  ".join(missing)
        + "\n\nAdd a ProviderDriver subclass for each in "
        "pytest_tests/unit/test_provider_contract.py and append it to DRIVERS. "
        "The driver only has to make the provider's transport return a given "
        "HTTP status; the assertions below are shared."
    )


def test_drivers_that_skip_http_give_a_reason():
    """"HTTP doesn't apply to me" has to be argued, not assumed."""
    for driver in DRIVERS:
        if not driver.speaks_http:
            assert driver.no_http_reason.strip(), (
                f"{_driver_id(driver)} opts out of the HTTP status matrix "
                "without saying why. State the reason in no_http_reason."
            )


# ===========================================================================
# The classification matrix, per provider
# ===========================================================================

@pytest.mark.parametrize("driver", HTTP_DRIVERS, ids=_driver_id)
@pytest.mark.parametrize("status,should_retry", [
    (500, True),    # the original bug
    (502, True),    # ollama.com's cloud vision backend, ~50% of the time
    (503, True),
    (429, True),    # rate limit
    (401, False),   # bad key -- retrying burns time and never succeeds
    (400, False),   # malformed request
])
def test_http_status_classifies_correctly(driver, status, should_retry,
                                          monkeypatch, tmp_path, image):
    """The raised error must classify the way the status implies.

    Retryability is now a field on the exception rather than something
    inferred from wording, so this checks the field AND the rendered message
    -- the message is what ends up in logs and in the failure event.
    """
    err, _ = _describe_expecting_failure(driver, monkeypatch, tmp_path, image,
                                         [("http", status)])

    assert err.status_code == status, (
        f"{_driver_id(driver)} lost the status code: got {err.status_code!r}"
    )
    assert err.is_retryable is should_retry, (
        f"{_driver_id(driver)} classified HTTP {status} as "
        f"{'retryable' if err.is_retryable else 'permanent'} (kind={err.kind!r}); "
        f"a {status} is {'transient' if should_retry else 'permanent'}."
    )
    assert _is_retryable_error(str(err)) is should_retry, (
        f"the rendered message disagrees with the exception: {str(err)!r}"
    )


@pytest.mark.parametrize("driver", HTTP_DRIVERS, ids=_driver_id)
def test_five_hundred_then_two_hundred_returns_a_description(
        driver, monkeypatch, tmp_path, image):
    """The single most important assertion in this file.

    This is what a user experiences: one flaky call, then a good one. It fails
    if the error wording drifts, if @retry_on_api_error is missing from a new
    provider, or if a delegating provider stops delegating.
    """
    result, script = _describe(driver, monkeypatch, tmp_path, image,
                               [("http", 500), ("ok", OK)])

    assert result == OK, (
        f"{_driver_id(driver)} gave up after one 500 and returned {result!r}. "
        "A transient server error must be retried."
    )
    assert script.calls == 2, f"expected exactly one retry, saw {script.calls} calls"


@pytest.mark.parametrize("driver", HTTP_DRIVERS, ids=_driver_id)
def test_a_401_is_not_retried(driver, monkeypatch, tmp_path, image):
    """Retrying a bad API key wastes the user's time on every image."""
    _, script = _describe_expecting_failure(driver, monkeypatch, tmp_path,
                                            image, [("http", 401)])
    assert script.calls == 1, (
        f"{_driver_id(driver)} retried a 401 {script.calls} times"
    )


@pytest.mark.parametrize("driver", HTTP_DRIVERS, ids=_driver_id)
def test_a_persistent_500_gives_up_and_reports_it(
        driver, monkeypatch, tmp_path, image):
    """Retries are bounded, and the final failure still reads as transient.

    Callers use that to tell "the model refused" from "the service was down",
    which decides whether re-running the batch is worth anything.
    """
    err, script = _describe_expecting_failure(driver, monkeypatch, tmp_path,
                                              image, [("http", 500)])
    assert script.calls == 4, (
        f"expected initial attempt + 3 retries, saw {script.calls}"
    )
    assert err.is_retryable, (
        f"{_driver_id(driver)} lost the transient marker on the final "
        f"attempt: kind={err.kind!r}"
    )


@pytest.mark.parametrize("driver", DRIVERS, ids=_driver_id)
def test_success_returns_the_description_unchanged(
        driver, monkeypatch, tmp_path, image):
    result, script = _describe(driver, monkeypatch, tmp_path, image,
                               [("ok", OK)])
    assert result == OK
    assert script.calls == 1, "a successful call must not be repeated"
    assert not _is_retryable_error(result), (
        "a real description was mistaken for a transient error -- it would be "
        "thrown away and re-requested"
    )


@pytest.mark.parametrize("driver", DRIVERS, ids=_driver_id)
def test_timeout_is_treated_as_transient(driver, monkeypatch, tmp_path, image):
    err, _ = _describe_expecting_failure(driver, monkeypatch, tmp_path, image,
                                         [("timeout", None)])
    assert err.is_retryable, (
        f"{_driver_id(driver)} reported a timeout as permanent: "
        f"kind={err.kind!r} message={str(err)!r}"
    )


@pytest.mark.parametrize("driver", DRIVERS, ids=_driver_id)
def test_malformed_response_raises_rather_than_returning_junk(
        driver, monkeypatch, tmp_path, image):
    """An unparseable response is a failure and must be raised as one.

    This used to assert the opposite -- that a garbage response came back as a
    string -- which was the bug: workers_wx stored exactly such a string as the
    image's description. It must still not escape as some *other* exception
    type, because a caller can only reasonably handle ProviderError.
    """
    err, _ = _describe_expecting_failure(driver, monkeypatch, tmp_path, image,
                                         [("garbage", None)])
    assert str(err), f"{_driver_id(driver)} raised an error with no message"
    assert err.kind in ErrorKind.ALL, f"unrecognised kind {err.kind!r}"


# ===========================================================================
# The formatter is the contract
# ===========================================================================

@pytest.mark.parametrize("kind", ErrorKind.ALL)
@pytest.mark.parametrize("status_code", [None, 429, 500, 503, 401, 400])
def test_formatter_output_always_classifies_as_its_kind(kind, status_code):
    """format_provider_error and _is_retryable_error must never disagree.

    The whole point of routing every provider through one formatter is that
    this can be checked exhaustively instead of hoping each author remembered
    the convention. When a numeric status is supplied it decides; without one,
    the kind does.
    """
    text = format_provider_error(
        provider="Test", kind=kind, status_code=status_code,
        message="something went wrong", timestamp="2026-07-28 12:00:00,000")

    if kind == ErrorKind.UNAVAILABLE:
        # No request was made, so a status code is meaningless and the
        # formatter ignores it. A provider that is not configured will not
        # become configured by trying again.
        expected = False
    elif status_code is not None:
        expected = kind_for_status(status_code) in RETRYABLE_KINDS
    else:
        expected = kind in RETRYABLE_KINDS

    assert _is_retryable_error(text) is expected, (
        f"kind={kind} status={status_code} produced {text!r}, which "
        f"_is_retryable_error reads as {not expected}"
    )


def test_kind_for_status_covers_the_boundaries():
    assert kind_for_status(429) == ErrorKind.RATE_LIMIT
    assert kind_for_status(401) == ErrorKind.AUTH
    assert kind_for_status(403) == ErrorKind.AUTH
    assert kind_for_status(400) == ErrorKind.INVALID_REQUEST
    assert kind_for_status(499) == ErrorKind.INVALID_REQUEST
    assert kind_for_status(500) == ErrorKind.SERVER_ERROR
    assert kind_for_status(599) == ErrorKind.SERVER_ERROR
    assert kind_for_status(None) == ErrorKind.UNKNOWN
    assert kind_for_status("nonsense") == ErrorKind.UNKNOWN


def test_decorator_retries_a_raised_provider_error_by_its_kind(monkeypatch):
    """A raised ProviderError needs no string parsing: the kind decides."""
    monkeypatch.setattr("ai_providers.time.sleep", lambda _s: None)
    calls = []

    @retry_on_api_error(max_retries=3, base_delay=0)
    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise ProviderError("upstream down", status_code=503,
                                provider="Ollama")
        return OK

    assert flaky() == OK
    assert len(calls) == 3


def test_decorator_does_not_retry_a_permanent_provider_error(monkeypatch):
    monkeypatch.setattr("ai_providers.time.sleep", lambda _s: None)
    calls = []

    @retry_on_api_error(max_retries=3, base_delay=0)
    def denied():
        calls.append(1)
        raise ProviderError("bad key", status_code=401, provider="OpenAI API")

    with pytest.raises(ProviderError):
        denied()
    assert len(calls) == 1, "a 401 must not be retried"


def test_decorator_survives_an_exception_whose_status_code_is_none(monkeypatch):
    """`hasattr(e,'status_code') and e.status_code >= 500` raised TypeError.

    It happened inside the except block, so the real failure was replaced by
    "'>=' not supported between instances of 'NoneType' and 'int'". Any
    on-device or unclassified ProviderError carries status_code=None.
    """
    monkeypatch.setattr("ai_providers.time.sleep", lambda _s: None)

    class Weird(Exception):
        status_code = None

    @retry_on_api_error(max_retries=1, base_delay=0)
    def boom():
        raise Weird("no status here")

    with pytest.raises(Weird):
        boom()


def test_provider_error_carries_the_status_as_a_field():
    """The decorator's exception branch reads e.status_code -- no parsing."""
    err = ProviderError("boom", status_code=503, provider="Ollama")
    assert err.status_code == 503
    assert err.kind == ErrorKind.SERVER_ERROR
    assert err.is_retryable is True
    assert _is_retryable_error(err.as_description()) is True

    denied = ProviderError("nope", status_code=401, provider="X")
    assert denied.is_retryable is False


def test_no_provider_writes_a_status_code_string_by_hand():
    """Wording lives in format_provider_error, and only there.

    Two commits two weeks apart disagreed about this wording while both looked
    correct in review. Keeping every "(status code: ...)" literal inside one
    function is what makes that impossible rather than unlikely.
    """
    src = (_ROOT / "imagedescriber" / "ai_providers.py").read_text(
        encoding="utf-8")

    # Everything from the status-token helper down to the retry decorator is
    # the error-formatting layer: the formatter itself, the predicate, and the
    # two raise helpers, whose docstrings quote the wording they exist to own.
    formatter_start = src.index("def _status_token(")
    formatter_end = src.index("def retry_on_api_error(")
    allowed = src[formatter_start:formatter_end]

    offenders = []
    for lineno, line in enumerate(src.splitlines(), start=1):
        if "status code:" not in line:
            continue
        stripped = line.strip()
        if stripped.startswith("#") or line in allowed:
            continue
        # Docstrings and the classifier's own regexes describe the format
        # rather than emitting it.
        if 'r"status code' in line or '"(status code' in line:
            continue
        offenders.append(f"  line {lineno}: {stripped}")

    assert not offenders, (
        "these lines build a status-code string outside format_provider_error:\n"
        + "\n".join(offenders)
        + "\n\nCall format_provider_error(provider=..., kind=..., "
          "status_code=...) instead."
    )
