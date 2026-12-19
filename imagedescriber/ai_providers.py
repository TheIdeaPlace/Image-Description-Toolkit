"""
AI Provider classes for Image Describer

This module contains all AI provider implementations including
Ollama, OpenAI, Claude, and MLX providers.
"""

import os
import re
import sys
import requests
import json
import base64
import time
import random
import functools
from typing import List, Dict, Optional
from pathlib import Path
import platform
import subprocess
import logging

# Import PIL for image processing (PNG to JPEG conversion)
try:
    from PIL import Image
    import io
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

# Add project root to sys.path for shared module imports
# Works in both development mode (running script) and frozen mode (PyInstaller exe)
if getattr(sys, 'frozen', False):
    # Frozen mode - executable directory is base
    _project_root = Path(sys.executable).parent
else:
    # Development mode - use __file__ relative path
    _project_root = Path(__file__).parent.parent

if str(_project_root) not in sys.path:
    sys.path.insert(0, str(_project_root))

# Try to import Windows Runtime for Copilot+ PC support (Windows only)
try:
    import winrt
    from winrt.windows.ai.machinelearning import LearningModelDeviceKind
    HAS_WINRT = True and platform.system() == "Windows"
except ImportError:
    winrt = None
    LearningModelDeviceKind = None
    HAS_WINRT = False

# Try to import AI provider SDKs at module level (required for PyInstaller)
try:
    import anthropic
    HAS_ANTHROPIC = True
except ImportError:
    anthropic = None
    HAS_ANTHROPIC = False

try:
    import openai
    HAS_OPENAI = True
except ImportError:
    openai = None
    HAS_OPENAI = False

# DEVELOPMENT MODE: Disabled to show real installed models
# Use check_models.py to see what's installed
# Use manage_models.py to install/remove models
# Users should see only models they actually have, not hardcoded lists
DEV_MODE_HARDCODED_MODELS = False

# Hardcoded model lists based on system query results
DEV_OLLAMA_MODELS = [
    "minicpm-v4.6:latest",
    "llama3.2-vision:latest",
    "llava-llama3:latest",
    "llava:latest",
    "bakllava:latest",
    "mistral-small3.1:latest",
    "gemma3:latest",
    "moondream:latest",
]

DEV_OLLAMA_CLOUD_MODELS = [
    "gpt-oss:20b-cloud",
    "deepseek-v3.1:671b-cloud", 
    "gpt-oss:120b-cloud",
    "qwen3-coder:480b-cloud"
]

from idt_core.providers.openai_provider import OPENAI_MODELS as DEV_OPENAI_MODELS
from idt_core.providers.claude import (
    CLAUDE_MODELS as DEV_CLAUDE_MODELS,
    CLAUDE_MODEL_METADATA,
    get_claude_model_info,
    format_claude_model_for_display,
)

# ---------------------------------------------------------------------------
# Model listing for the GUI
# ---------------------------------------------------------------------------
#
# Everything in imagedescriber/ reaches model information through this module
# rather than importing idt_core directly, and that indirection is load-bearing:
# these files are imported flat in a frozen build (`from ai_providers import X`)
# and as a package in development, so every new direct idt_core import inside a
# dialog is another hidden import that works locally and fails only in the
# packaged app.
#
# DEV_CLAUDE_MODELS and DEV_OPENAI_MODELS above are now the *curated* lists --
# the offline fallback and the metadata layer, not the live answer. They stay
# for compatibility, but a caller that wants what the account can actually use
# should call list_models() (issue #267).


def list_models(provider: str, keep=()) -> list:
    """Models available for a provider, as ModelEntry records.

    Never blocks: this reads the catalog's cache, so it is safe to call
    directly from a wx event handler. Refreshing from the API happens on a
    worker thread at startup and behind the Refresh AI Models menu item.

    ``keep`` names models that must appear whatever the listing says -- pass the
    user's current selection, so a model the provider has retired cannot vanish
    out from under a dialog and silently move them to a different one.
    """
    try:
        from idt_core.providers import catalog

        return catalog.cached_models(provider, keep=[k for k in keep if k])
    except Exception as exc:                                    # noqa: BLE001
        # Local logger, not a module-level one: this file has no module-scope
        # `logger` and adding a reference to one would be a NameError at call
        # time -- inside a wx handler, where it surfaces as a control that
        # silently does nothing. See the worked example in CLAUDE.md.
        logging.getLogger(__name__).warning(
            f"Could not list {provider} models: {exc}"
        )
        return []


def model_info(provider: str, model_id: str):
    """Everything known about one model, as a ModelEntry. Never raises."""
    from idt_core.providers import catalog

    return catalog.model_entry(provider, model_id)


def refresh_models_from_apis(providers=("claude", "openai", "codex")) -> dict:
    """Refresh the cached model lists. **Blocking -- worker threads only.**

    Codex's list comes from ``codex app-server`` rather than an API; the catalog
    skips it when Codex isn't installed.

    Returns ``{provider: count}`` for providers that actually refreshed, so a
    caller can report what changed. Providers with no key, a fresh cache, or an
    unreachable endpoint are simply absent from the result; none of those is an
    error worth interrupting anyone about.
    """
    from idt_core.providers import catalog

    refreshed = {}
    for provider in providers:
        try:
            entries = catalog.refresh_if_stale(provider)
            if entries is not None:
                refreshed[provider] = len(entries)
        except Exception as exc:                                # noqa: BLE001
            logging.getLogger(__name__).debug(
                f"Model refresh for {provider} failed: {exc}"
            )
    return refreshed


def _shared_api_key(provider_name: str) -> Optional[str]:
    """Key from idt_core.keys: env -> OS credential store -> config -> legacy.

    Consulted before this module's own per-provider lookups so a key saved
    through any IDT surface (the chat app's API Keys dialog, the describer's
    settings, the credential store directly) reaches these providers too.
    Note this puts the environment ahead of the config file, matching chat
    and the CLI — the old GUI-only order had the config winning.
    """
    try:
        from idt_core.keys import resolve_api_key
        return resolve_api_key(provider_name)
    except Exception:
        return None


def sort_claude_models(models: List[str]) -> List[str]:
    """
    Sort Claude models by tier (haiku -> sonnet -> opus) then by version.
    
    This puts cheaper models first and groups by capability tier,
    making it easier for users to find the right model for their budget.
    """
    def get_sort_key(model: str) -> tuple:
        # Extract tier and version from model name
        # Examples: claude-haiku-4-5-20251001, claude-3-5-sonnet-20241022
        lower = model.lower()
        
        # Determine tier (lower number = shown first)
        if 'haiku' in lower:
            tier = 0
        elif 'sonnet' in lower:
            tier = 1
        elif 'opus' in lower:
            tier = 2
        else:
            tier = 3  # Unknown tier goes last
        
        # Extract version numbers for sorting within tier
        # claude-haiku-4-5 -> (4, 5)
        # claude-3-5-haiku -> (3, 5)
        import re
        version_match = re.search(r'(\d+)[-.](\d+)', model)
        if version_match:
            major = int(version_match.group(1))
            minor = int(version_match.group(2))
        else:
            major, minor = 0, 0
        
        # Sort by tier first, then by version descending (newer first)
        return (tier, -major, -minor, model)
    
    return sorted(models, key=get_sort_key)


def _is_retryable_error(result: str) -> bool:
    """True when a provider's error string describes a transient failure.

    Providers report failures by RETURNING a string rather than raising, so the
    only signal available is the wording. Every provider must therefore spell a
    transient failure as "(status code: NNN)" for 5xx/429, "(status code:
    timeout)", or "(status code: transient)".

    This is an implicit contract between each provider's describe_image() and the
    retry decorator, and it has silently broken twice: Ollama used "Error: HTTP
    500", and OpenAI/Claude strings did not start with "Error:" as the old guard
    required. Both meant zero retries on a fully transient failure.

    Do not hand-write these strings. Call format_provider_error(), which is the
    single place the wording is decided and is verified against this function for
    every error kind. test_provider_contract.py asserts both halves.
    """
    if not isinstance(result, str):
        return False
    lowered = result.lower()

    # A numeric status is a fact and outranks everything else. Checking the
    # bare word "timeout" first made "Invalid request - upstream timeout
    # (status code: 400)" retryable, so a permanently malformed request was
    # re-sent four times per image.
    match = re.search(r"status code:\s*(\d{3})", lowered)
    if match:
        status = int(match.group(1))
        return status >= 500 or status == 429

    if re.search(r"status code:\s*transient", lowered):
        return True
    # Fallback for failures with no status at all (transport-level timeouts).
    return "timeout" in lowered


# ---------------------------------------------------------------------------
# Structured provider errors
#
# The nine-month Ollama retry bug (issue #228) existed because the contract
# between a provider's describe_image() and retry_on_api_error() was expressed
# only in prose: "spell a transient failure like this". Two commits two weeks
# apart disagreed about the wording and nothing noticed.
#
# Everything below exists so that wording is decided in exactly one place:
#   * ProviderError            -- carries status_code as a field, not English
#   * classify_provider_exception -- SDK exception -> (kind, status_code)
#   * format_provider_error    -- (kind, status_code) -> the user-visible string
#
# A provider must never build an error string by hand. The kind determines
# retryability, and format_provider_error guarantees the emitted string
# classifies that way under _is_retryable_error.
# ---------------------------------------------------------------------------

class ErrorKind:
    """The failure categories every provider maps its errors onto."""
    RATE_LIMIT = "rate_limit"
    AUTH = "auth"
    INVALID_REQUEST = "invalid_request"
    SERVER_ERROR = "server_error"
    TIMEOUT = "timeout"
    #: The request never reached the provider: no internet, DNS failure,
    #: connection refused. Retryable like a server error, but worded so the
    #: user checks their connection rather than blaming the provider (#476).
    CONNECTION = "connection"
    #: The provider cannot run at all -- no API key, SDK missing, wrong OS.
    #: Distinct from AUTH: nothing was ever sent, so there is no status code
    #: and no request to blame. Permanently non-retryable; retrying a provider
    #: that is not configured burns the whole batch to no effect.
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"

    ALL = ("rate_limit", "auth", "invalid_request", "server_error",
           "timeout", "connection", "unavailable", "unknown")


#: Kinds worth another attempt. This is the ONLY definition of that policy;
#: _is_retryable_error must agree with it for every string the formatter emits.
RETRYABLE_KINDS = frozenset({
    ErrorKind.RATE_LIMIT,
    ErrorKind.SERVER_ERROR,
    ErrorKind.TIMEOUT,
    ErrorKind.CONNECTION,
})

#: Status placeholder used when a retryable failure has no numeric HTTP status
#: (e.g. a transport-level error). _is_retryable_error recognises it.
_TRANSIENT_TOKEN = "transient"


def kind_for_status(status_code) -> str:
    """Map an HTTP status onto an ErrorKind."""
    try:
        status = int(status_code)
    except (TypeError, ValueError):
        return ErrorKind.UNKNOWN
    if status == 429:
        return ErrorKind.RATE_LIMIT
    if status in (401, 403):
        return ErrorKind.AUTH
    if status >= 500:
        return ErrorKind.SERVER_ERROR
    if status >= 400:          # 5xx already returned above
        return ErrorKind.INVALID_REQUEST
    return ErrorKind.UNKNOWN


class ProviderError(Exception):
    """A provider failure with the HTTP status attached as a field.

    retry_on_api_error's exception branch already inspects e.status_code, so
    raising this is retried on its own merits without any string parsing.
    """

    def __init__(self, message: str, status_code=None, provider: str = "",
                 kind: Optional[str] = None, raw_message: Optional[str] = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.provider = provider
        self.kind = kind or kind_for_status(status_code)
        # The provider's own text, before formatting adds a timestamp. Two
        # identical failures compare equal on this; on .message they never do.
        self.raw_message = message if raw_message is None else raw_message

    @property
    def is_retryable(self) -> bool:
        return self.kind in RETRYABLE_KINDS

    def as_description(self, timestamp: Optional[str] = None) -> str:
        """Render as the string describe_image returns to its caller."""
        return format_provider_error(
            provider=self.provider,
            kind=self.kind,
            status_code=self.status_code,
            message=self.message,
            timestamp=timestamp,
        )


def classify_provider_exception(exc: BaseException):
    """Map an SDK/transport exception onto (kind, status_code).

    OpenAIProvider and ClaudeProvider used to carry byte-identical copies of
    this branching. Two copies is two chances to drift; this is one.
    """
    if isinstance(exc, ProviderError):
        return exc.kind, exc.status_code

    error_type = type(exc).__name__
    error_msg = str(exc)

    status_code = getattr(exc, "status_code", None)
    if not isinstance(status_code, int):
        status_code = None

    if 'RateLimitError' in error_type or status_code == 429:
        return ErrorKind.RATE_LIMIT, status_code
    # A dropped connection, or 408/409 (which the SDKs themselves retry), is
    # transient. Its message is just "Connection error.", so without this it
    # classified UNKNOWN and was never retried by retry_on_api_error.
    # With no status at all the request never left the machine, so it is
    # worded as a connection problem, not a server error (#476).
    if 'APIConnectionError' in error_type and status_code is None:
        return ErrorKind.CONNECTION, status_code
    if 'APIConnectionError' in error_type or status_code in (408, 409):
        return ErrorKind.SERVER_ERROR, status_code
    if 'AuthenticationError' in error_type or status_code == 401:
        return ErrorKind.AUTH, status_code
    if 'InvalidRequestError' in error_type or status_code == 400:
        return ErrorKind.INVALID_REQUEST, status_code
    if status_code is not None and status_code >= 500:
        return ErrorKind.SERVER_ERROR, status_code
    # 'Timeout' in the type covers httpx's ReadTimeout/ConnectTimeout, whose
    # message is just "timed out" -- the ollama SDK raises those (issue #392).
    if 'Timeout' in error_type or 'timeout' in error_msg.lower() \
            or 'timed out' in error_msg.lower():
        return ErrorKind.TIMEOUT, status_code
    return ErrorKind.UNKNOWN, status_code


def _status_token(kind: str, status_code) -> str:
    """The text that goes inside "(status code: ...)".

    A numeric status when we have one; otherwise a placeholder chosen so the
    resulting string still classifies as the kind intends.
    """
    if isinstance(status_code, int):
        return str(status_code)
    if status_code:                       # a non-empty string status
        return str(status_code)
    if kind == ErrorKind.TIMEOUT:
        return "timeout"
    if kind in RETRYABLE_KINDS:
        return _TRANSIENT_TOKEN
    return "unknown"


def format_provider_error(provider: str, kind: str, status_code=None,
                          message: str = "",
                          timestamp: Optional[str] = None) -> str:
    """Build the user-visible failure string for a provider.

    THE single place a provider failure becomes English. Every provider calls
    this; none writes "(status code: ...)" by hand. That is what makes the
    retry contract checkable rather than a convention people remember.

    The wording is unchanged from what each provider emitted before it was
    centralised, so logs and saved descriptions stay comparable.
    """
    if timestamp is None:
        from datetime import datetime
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S,%f")[:-3]

    token = _status_token(kind, status_code)
    suffix = f"(status code: {token}) - ({timestamp})"

    if kind == ErrorKind.RATE_LIMIT:
        return f"Rate limit exceeded {suffix}"
    if kind == ErrorKind.AUTH:
        return f"Authentication failed - check API key {suffix}"
    if kind == ErrorKind.INVALID_REQUEST:
        return f"Invalid request - {message} {suffix}"
    if kind == ErrorKind.SERVER_ERROR:
        return f"Server error from {provider} {suffix}"
    if kind == ErrorKind.CONNECTION:
        name = provider[:-4] if provider.endswith(" API") else provider
        return (f"Couldn't connect to {name}. Check your internet connection. "
                f"{suffix}")
    if kind == ErrorKind.TIMEOUT:
        return f"Request timeout - try again later {suffix}"
    if kind == ErrorKind.UNAVAILABLE:
        # No request was made, so a status code would be a fiction. The "Error:"
        # prefix is retained because is_provider_error() recognises it and
        # these strings predate the formatter.
        return f"Error: {message}"
    return f"Error generating description: {message} {suffix}"


def is_provider_error(result) -> bool:
    """True when a describe_image() return value is a failure, not a description.

    Callers previously had no way to ask this. workers_wx.py tested only that
    the result was non-empty, so "Rate limit exceeded (status code: 429) - (...)"
    was accepted as the image's description: written into the workspace, counted
    in the "X of Y described" stats and exported to HTML, with no failure event
    raised and nothing in the log (issue #230).

    Every failure string is built by format_provider_error, which always emits
    "(status code: ...)", so that marker is a reliable signal rather than a
    guess. The remaining cases are the availability messages providers return
    before they ever reach the network ("Error: OpenAI API key not configured").

    This is a stopgap. The real fix is for describe_image to RAISE, so that a
    failure cannot be mistaken for a description by construction -- a caller
    that forgets to ask this question still gets it wrong.
    """
    if not isinstance(result, str):
        return False
    return "(status code: " in result or result.startswith("Error:")


def provider_error_from_exception(exc: BaseException, provider: str,
                                  timestamp: Optional[str] = None) -> str:
    """Convenience: classify an exception and format it in one step."""
    kind, status_code = classify_provider_exception(exc)
    return format_provider_error(
        provider=provider,
        kind=kind,
        status_code=status_code,
        message=str(exc),
        timestamp=timestamp,
    )


def unavailable_message(provider: str, has_key: bool, has_sdk: bool = True) -> str:
    """Why an API-key provider cannot run, and where to fix it (#477).

    The SDKs are bundled with every build, so for a user the cause is almost
    always the missing key. Saying "or SDK not installed" sent people looking
    for something they could not install. Worded without arrows: a screen
    reader reads "→" as "right arrow".
    """
    if has_key and not has_sdk:
        return f"The {provider} SDK is not installed."
    if has_key:
        # A key, but the client failed to start (a proxy or base URL setting)
        return f"The {provider} client couldn't start. See the log for why."
    if sys.platform == "darwin":
        where = "ImageDescriber, Preferences, on the API Keys tab"
    else:
        where = "Tools, Configure Settings, on the API Keys tab"
    return f"No {provider} API key. Add one in {where}."


def raise_provider_error(provider: str, kind: str, status_code=None,
                         message: str = "", timestamp: Optional[str] = None):
    """Signal a provider failure the only way callers cannot ignore.

    describe_image() used to RETURN these strings. That made a failure
    indistinguishable from a description by type, and it cost twice:

      * retry_on_api_error had to infer "transient" from wording. Ollama said
        "Error: HTTP 500" while the decorator matched "status code: 5", so
        every Ollama 5xx was permanent for nine months (issue #228).
      * workers_wx checked only that the result was non-empty, so an error
        string was stored as the image's description, counted in the
        "X of Y described" stats and exported to HTML (issue #230).

    Raising removes the class of bug rather than guarding against it: a caller
    that forgets to handle failure now gets a traceback instead of silently
    recording nonsense. The message reads exactly as the returned string did,
    so logs and saved diagnostics stay comparable.
    """
    raise ProviderError(
        format_provider_error(provider=provider, kind=kind,
                              status_code=status_code, message=message,
                              timestamp=timestamp),
        status_code=status_code,
        provider=provider,
        kind=kind,
        raw_message=message,
    )


def raise_provider_error_from_exception(exc: BaseException, provider: str,
                                        timestamp: Optional[str] = None):
    """Classify an SDK/transport exception and re-raise it as a ProviderError."""
    kind, status_code = classify_provider_exception(exc)
    raise ProviderError(
        provider_error_from_exception(exc, provider, timestamp),
        status_code=status_code,
        provider=provider,
        kind=kind,
        raw_message=str(exc),
    ) from exc


#: Retries inside the OpenAI and Anthropic SDK clients. describe_image is
#: wrapped in retry_on_api_error, and the SDK's own 3 retries inside its 3 made
#: up to 16 attempts per failing image (issue #392 inventory). One SDK retry is
#: kept because only the SDK honours a rate limit's retry-after header; the
#: decorator's 2/4/8 s backoff is too short for a per-minute limit. At most 8.
_SDK_RETRIES = 1


def retry_on_api_error(max_retries=3, base_delay=1.0, max_delay=60.0, backoff_multiplier=2.0):
    """
    Retry decorator for API calls with exponential backoff.

    Args:
        max_retries: Maximum number of retry attempts
        base_delay: Initial delay between retries in seconds
        max_delay: Maximum delay between retries in seconds
        backoff_multiplier: Multiplier for exponential backoff
    """
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            last_exception = None
            
            for attempt in range(max_retries + 1):  # +1 for initial attempt
                try:
                    result = func(*args, **kwargs)
                    
                    # Check if result indicates a retryable error.
                    # Deliberately NOT gated on result.startswith("Error:") -- most
                    # OpenAI/Claude failures come back as "Rate limit exceeded
                    # (status code: 429) - ..." or "Server error from ... (status
                    # code: 500) - ...", which never matched that prefix, so 5xx and
                    # 429 from those providers silently skipped every retry.
                    if isinstance(result, str) and _is_retryable_error(result):
                        if attempt < max_retries:
                            delay = min(base_delay * (backoff_multiplier ** attempt), max_delay)
                            # Add jitter to prevent thundering herd
                            jitter = random.uniform(0.1, 0.5) * delay
                            sleep_time = delay + jitter

                            print(f"  [RETRY] Attempt {attempt + 1}/{max_retries + 1} failed, retrying in {sleep_time:.1f}s...")
                            time.sleep(sleep_time)
                            continue
                        else:
                            print(f"  [RETRY] All {max_retries + 1} attempts failed")
                            return result
                    
                    # Success or non-retryable error
                    if attempt > 0:
                        print(f"  [RETRY] Success on attempt {attempt + 1}")
                    return result
                    
                except Exception as e:
                    last_exception = e

                    error_type = type(e).__name__

                    if isinstance(e, ProviderError):
                        # The kind already encodes the retry policy; no parsing.
                        # no_retry: transient for the batch, but not worth
                        # repeating here -- e.g. a request that already waited
                        # out a 30-minute limit (issue #392 review).
                        is_retryable = e.is_retryable and not getattr(e, "no_retry", False)
                    else:
                        error_msg = str(e).lower()
                        # getattr, not hasattr: an exception may carry
                        # status_code = None (ProviderError does for on-device
                        # and unclassified failures). The old
                        # `hasattr(e, 'status_code') and e.status_code >= 500`
                        # raised TypeError comparing None to int -- inside the
                        # except block, so it replaced the real error with a
                        # confusing one.
                        status = getattr(e, 'status_code', None)
                        is_retryable = (
                            'timeout' in error_msg or
                            'connectionerror' in error_type.lower() or
                            'httperror' in error_type.lower() or
                            'ratelimiterror' in error_type.lower() or
                            (isinstance(status, int)
                             and (status >= 500 or status == 429))
                        )
                    
                    if is_retryable and attempt < max_retries:
                        delay = min(base_delay * (backoff_multiplier ** attempt), max_delay)
                        jitter = random.uniform(0.1, 0.5) * delay
                        sleep_time = delay + jitter
                        
                        print(f"  [RETRY] Attempt {attempt + 1}/{max_retries + 1} failed ({error_type}), retrying in {sleep_time:.1f}s...")
                        time.sleep(sleep_time)
                        continue
                    else:
                        # Non-retryable error or max retries reached
                        if attempt > 0:
                            print(f"  [RETRY] All {max_retries + 1} attempts failed")
                        raise e
            
            # This should not be reached, but just in case
            if last_exception:
                raise last_exception
            return None
            
        return wrapper
    return decorator


from abc import ABC, abstractmethod


class AIProvider(ABC):
    """Base class for AI providers"""

    #: True for a provider that decodes and sizes the original file itself, the way the CLI
    #: sends it. ImageDescriber's worker then passes the file as it is, rather than first
    #: shrinking a HEIC to a 2048-pixel JPEG and capping the size for cloud uploads (#530).
    prepares_own_images = False

    @abstractmethod
    def get_provider_name(self) -> str:
        """Return the name of this provider"""
        pass
    
    @abstractmethod
    def is_available(self) -> bool:
        """Check if this provider is available for use"""
        pass
    
    @abstractmethod
    def get_available_models(self) -> List[str]:
        """Get list of available models for this provider"""
        pass
    
    @abstractmethod
    def describe_image(self, image_path: str, prompt: str, model: str) -> str:
        """Generate description for an image"""
        pass


def _ollama_url(base_url: str) -> str:
    """``base_url`` with "localhost" replaced by 127.0.0.1 (see idt_core)."""
    try:
        from idt_core.providers.ollama import normalize_host
        return normalize_host(base_url) or base_url
    except Exception:                                               # noqa: BLE001
        return base_url


class OllamaProvider(AIProvider):
    """Ollama provider for local AI models"""
    
    def __init__(self, base_url: str = "http://127.0.0.1:11434"):
        # 127.0.0.1, never "localhost": on Windows "localhost" tries IPv6 first
        # and every request waited 2 s for it to fail (idt_core.providers.ollama).
        self.base_url = _ollama_url(base_url)
        # Describe requests time out in idt_core's provider
        # (OllamaProvider.DESCRIBE_TIMEOUT_SECONDS); listing uses its own.
        self._models_cache = None
        self._models_cache_time = 0
        self._cache_duration = 30  # Cache for 30 seconds
        # model name -> has vision. Outlives _models_cache: capabilities do not
        # change between runs of a model, and /api/show is one request each.
        self._vision_cache: Dict[str, bool] = {}
        # model name -> reports the `thinking` capability; filled by the same probe.
        self._thinking_cache: Dict[str, bool] = {}
        self.last_usage = None  # Token usage tracking (similar to OpenAI/Claude)

    def known_thinking_model(self, name: str) -> bool:
        """True if the last capability probe said ``name`` thinks. Never probes:
        called from pickers on the UI thread, where a request can take seconds."""
        return self._thinking_cache.get(name, False)

    def get_provider_name(self) -> str:
        return "Ollama"
    
    def is_available(self) -> bool:
        """Check if Ollama is available"""
        try:
            response = requests.get(f"{self.base_url}/api/tags", timeout=5)
            return response.status_code == 200
        except Exception:
            return False
    
    def get_available_models(self) -> List[str]:
        """Get list of available Ollama models"""
        # DEVELOPMENT MODE: Return hardcoded models for faster testing
        if DEV_MODE_HARDCODED_MODELS:
            return sorted(DEV_OLLAMA_MODELS.copy())
        
        # ORIGINAL DETECTION CODE (preserved for when dev mode is disabled)
        # Check cache first
        current_time = time.time()
        if (self._models_cache is not None and 
            current_time - self._models_cache_time < self._cache_duration):
            return sorted(self._models_cache)
            
        try:
            response = requests.get(f"{self.base_url}/api/tags", timeout=10)
            if response.status_code == 200:
                data = response.json()
                all_models = [model['name'] for model in data.get('models', [])]
                # Only models that can actually see images — Ollama accepts an
                # attached image for a text-only model and silently drops it, so
                # the model describes from the prompt alone (issue #227).
                local_models = sorted(
                    m for m in all_models if self._model_has_vision(m)
                )

                # Update cache
                self._models_cache = local_models
                self._models_cache_time = current_time
                return local_models
        except Exception:
            pass
        return []

    def _model_has_vision(self, name: str) -> bool:
        """True when Ollama reports `vision` for this model.

        Fails OPEN: only a successful query that omits `vision` excludes a model.
        A transient API error must never hide a working model from the picker.
        """
        cached = self._vision_cache.get(name)
        if cached is not None:
            return cached
        try:
            resp = requests.post(f"{self.base_url}/api/show",
                                 json={"model": name}, timeout=10)
            if resp.status_code != 200:
                return True
            caps = resp.json().get("capabilities")
            if caps is None:
                return True
            lowered = [str(c).lower() for c in caps]
            result = "vision" in lowered
        except Exception:
            return True
        self._vision_cache[name] = result
        # Same answer, kept for the describe pickers' "(thinks, slower)" flag
        # (issue #392), so they never make a request of their own on the UI thread.
        self._thinking_cache[name] = "thinking" in lowered
        if not result:
            logging.info(f"Ollama model {name!r} has no vision capability — "
                         f"not offered for description")
        return result
    
    @retry_on_api_error(max_retries=3, base_delay=2.0, max_delay=30.0)
    def describe_image(self, image_path: str, prompt: str, model: str) -> str:
        """Describe an image through idt_core's Ollama provider.

        This used to post to /api/generate itself, a second implementation
        that had drifted from the CLI's: it sent no generation options and no
        ``think``, so thinking models reasoned at their default on every image
        (issue #392). Now ImageDescriber, the CLI and the workspace pipeline
        share one Ollama code path, with the user's saved generation settings.
        """
        from idt_core.converter import load_for_api
        from idt_core.generation import user_options
        from idt_core.providers.ollama import OllamaProvider as _CoreProvider

        try:
            core = _CoreProvider(model=model, host=self.base_url,
                                 options=user_options("ollama"))
            image_bytes, mime_type = load_for_api(Path(image_path))
            result = core.describe(image_bytes, mime_type, prompt)
        except ProviderError:
            raise
        except Exception as e:
            logging.error("Ollama describe failed for %s with %s: %s: %s",
                          Path(image_path).name, model, type(e).__name__, e)
            kind, _status = classify_provider_exception(e)
            if kind == ErrorKind.TIMEOUT:
                # The request already waited the full limit. Retrying would
                # hold this image -- and the batch's Stop, which is checked
                # between images -- for four times as long.
                minutes = _CoreProvider.DESCRIBE_TIMEOUT_SECONDS // 60
                logging.error("Ollama did not answer within %d minutes; not retrying",
                              minutes)
                err = ProviderError(
                    provider_error_from_exception(e, "Ollama"),
                    status_code=None, provider="Ollama", kind=ErrorKind.TIMEOUT,
                    raw_message=str(e))
                err.no_retry = True
                raise err from e
            raise_provider_error_from_exception(e, "Ollama")

        self.last_usage = {
            'prompt_tokens': result.input_tokens or 0,
            'completion_tokens': result.output_tokens or 0,
            'total_tokens': (result.input_tokens or 0) + (result.output_tokens or 0),
            'thinking_chars': result.thinking_chars or 0,
            # None, not 'stop', when not truncated: the worker allows one
            # retry of an empty reply only when the reason is unknown.
            'finish_reason': 'length' if result.truncated else None,
            'model': model,
        }
        return result.text

    def get_last_token_usage(self) -> Optional[Dict]:
        """Return token usage from last API call (if available)"""
        return self.last_usage


class OpenAIProvider(AIProvider):
    """OpenAI provider for GPT models using official SDK"""
    
    def __init__(self, api_key: Optional[str] = None):
        # Try multiple sources for API key in order of preference:
        # 1. Explicitly passed key
        # 2. Shared resolver (env -> credential store -> config -> legacy)
        # 3. This module's own config/env/file lookups, kept as fallback
        self.api_key = api_key or _shared_api_key('openai') or self._load_api_key_from_config() or os.getenv('OPENAI_API_KEY') or self._load_api_key_from_file()
        self.timeout = 300
        
        # Initialize OpenAI client with SDK
        self.client = None
        if self.api_key and HAS_OPENAI:
            try:
                self.client = openai.OpenAI(
                    api_key=self.api_key,
                    timeout=self.timeout,
                    max_retries=_SDK_RETRIES
                )
            except Exception as e:
                print(f"Warning: Failed to initialize OpenAI client: {e}")
        elif self.api_key and not HAS_OPENAI:
            print("Warning: openai package not installed. Install with: pip install openai>=1.0.0")
        
        # Token usage tracking (for cost estimation and logging)
        self.last_usage = None
    
    def _load_api_key_from_config(self) -> Optional[str]:
        """Load API key with robust fallback for frozen executables"""
        import sys  # Ensure sys is available in this scope
        
        # 1. Try standard config_loader import
        load_json_config = None
        try:
            from idt_core.config_loader import load_json_config
            config, _, _ = load_json_config('image_describer_config.json')
            if config:
                api_keys = config.get('api_keys', {})
                for key in ['OpenAI', 'openai', 'OPENAI']:
                    if key in api_keys and api_keys[key]:
                        return api_keys[key].strip()
        except Exception:
            pass

        # 2. Manual Fallback
        try:
            from idt_core.config_loader import get_user_config_dir
            candidates = []
            if getattr(sys, 'frozen', False):
                base_dir = Path(sys.executable).parent
                candidates.append(base_dir / 'image_describer_config.json')
                candidates.append(base_dir / 'scripts' / 'image_describer_config.json')
                if hasattr(sys, '_MEIPASS'):
                    candidates.append(Path(sys._MEIPASS) / 'scripts' / 'image_describer_config.json')
            else:
                base_dir = Path(__file__).parent.parent
                candidates.append(base_dir / 'scripts' / 'image_describer_config.json')
            candidates.append(get_user_config_dir() / 'image_describer_config.json')

            candidates.append(Path.cwd() / 'image_describer_config.json')
            
            for path in candidates:
                if path.exists():
                    try:
                        with open(path, 'r', encoding='utf-8') as f:
                            data = json.load(f)
                            api_keys = data.get('api_keys', {})
                            for k in ['OpenAI', 'openai', 'OPENAI']:
                                if k in api_keys and api_keys[k]:
                                    return api_keys[k].strip()
                    except Exception:
                        continue
        except Exception:
            pass

        return None
    
    def _load_api_key_from_file(self) -> Optional[str]:
        """Load API key from openai.txt file"""
        try:
            with open('openai.txt', 'r', encoding='utf-8') as f:
                api_key = f.read().strip()
                return api_key if api_key else None
        except (FileNotFoundError, IOError):
            return None
    
    def get_provider_name(self) -> str:
        return "OpenAI"
    
    def is_available(self) -> bool:
        """Check if OpenAI is available (has API key and SDK)"""
        return bool(self.api_key and self.client)
    
    def reload_api_key(self, explicit_key: Optional[str] = None):
        """Reload API key from all sources and reinitialize client
        
        Call this after API keys are updated via Configure dialog to
        refresh the provider without restarting the application.
        
        Args:
            explicit_key: If provided, use this key directly instead of
                          re-reading from config.  This prevents a keyless
                          config file (e.g. via IDT_CONFIG_DIR) from
                          overwriting a key the caller has already loaded.
        """
        # Use the explicit key if supplied; otherwise re-read from all sources
        if explicit_key:
            self.api_key = explicit_key
        else:
            self.api_key = _shared_api_key('openai') or self._load_api_key_from_config() or os.getenv('OPENAI_API_KEY') or self._load_api_key_from_file()
        
        # Reinitialize client if we have a key
        self.client = None
        if self.api_key and HAS_OPENAI:
            try:
                self.client = openai.OpenAI(
                    api_key=self.api_key,
                    timeout=self.timeout,
                    max_retries=_SDK_RETRIES
                )
            except Exception as e:
                print(f"Warning: Failed to reinitialize OpenAI client: {e}")
    
    def get_available_models(self) -> List[str]:
        """Get list of available OpenAI models.

        Delegates to the model catalog (issue #267), which merges a live
        /v1/models listing with our curated metadata and caches the result.

        What this replaced is worth recording, because it looked like it was
        already doing the right thing: it *did* call `client.models.list()`, and
        then intersected the response with the hardcoded list. A live query that
        can only ever subtract from a static list cannot surface a new model --
        the one thing listing exists to do -- so every model released after the
        list was last edited stayed invisible while the code appeared to check.
        """
        if DEV_MODE_HARDCODED_MODELS:
            # Return in defined order (newest/best first) without sorting
            return DEV_OPENAI_MODELS.copy() if self.is_available() else []

        if not self.is_available():
            return []

        entries = list_models("openai")
        return [entry.id for entry in entries] or DEV_OPENAI_MODELS.copy()
    
    @retry_on_api_error(max_retries=3, base_delay=2.0, max_delay=30.0)
    def describe_image(self, image_path: str, prompt: str, model: str) -> str:
        """Generate description using OpenAI SDK with automatic retry and token tracking"""
        if not self.is_available():
            raise_provider_error(
                provider="OpenAI", kind=ErrorKind.UNAVAILABLE,
                message=unavailable_message("OpenAI", bool(self.api_key), HAS_OPENAI))
        
        try:
            # Normalise every image to a resized JPEG before sending to OpenAI.
            # Reasons:
            #   - PNG failure rate is 59% vs 26% for JPEG.
            #   - All full-size images (JPEG, HEIC, PNG …) are resized to ≤1600px to
            #     keep bandwidth low. The token count is tile-based server-side so the
            #     resize itself does not change the token bill, but it reduces upload
            #     time and avoids hitting per-request body-size limits.
            #   - gpt-4o-mini uses 2,833+5,667 tokens/tile (vs 85+170 for gpt-4o).
            #     Resizing a large image from ≥2048px to ≤1600px may reduce tile
            #     count from 9→4, saving ~28k tokens per image with that model.
            image_data = None
            file_ext = Path(image_path).suffix.lower()
            
            if HAS_PIL:
                # Attempt PIL-based conversion/resize for every format
                try:
                    img = Image.open(image_path)
                    
                    # Flatten alpha / convert to RGB
                    if img.mode in ('RGBA', 'LA', 'P'):
                        background = Image.new('RGB', img.size, (255, 255, 255))
                        if img.mode == 'P':
                            img = img.convert('RGBA')
                        background.paste(img, mask=img.split()[-1] if img.mode in ('RGBA', 'LA') else None)
                        img = background
                    elif img.mode != 'RGB':
                        img = img.convert('RGB')
                    
                    # Resize to ≤1600px on the longest side.  At 1600×1200 a photo
                    # maps to a 2×2 tile grid (4 tiles) under OpenAI's high-detail
                    # algorithm, which is the minimum for most landscape photos.
                    max_dim = 1600
                    if max(img.size) > max_dim:
                        img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
                    
                    # Encode as JPEG
                    buffer = io.BytesIO()
                    img.save(buffer, format='JPEG', quality=85, optimize=True)
                    image_data = base64.b64encode(buffer.getvalue()).decode('utf-8')
                    
                    logger = logging.getLogger(__name__)
                    logger.info(f"Prepared image for OpenAI ({img.size[0]}×{img.size[1]} JPEG, ext={file_ext}): {image_path}")
                except Exception as e:
                    # PIL failed (unsupported format, corrupt file, etc.) – fall back to raw read
                    logger = logging.getLogger(__name__)
                    logger.warning(f"PIL image preparation failed for {image_path}: {e} — sending raw bytes")
                    image_data = None
            
            # Fallback: read raw bytes (no PIL available, or PIL failed above)
            if image_data is None:
                with open(image_path, 'rb') as image_file:
                    image_data = base64.b64encode(image_file.read()).decode('utf-8')
            
            # The request's settings come from idt_core, shared with the CLI
            # (issue #392). This used to cap non-reasoning models at 300
            # tokens, cutting detailed descriptions off, and decided "reasoning
            # model" with a startswith list that missed newer families.
            from idt_core.generation import send_with_fallback, user_options, with_extra_body
            from idt_core.providers.openai_provider import (
                EFFORT_FALLBACK as _EFFORT_FALLBACK, OPTIONAL_PARAMS as _OPENAI_OPTIONAL,
                describe_request_params,
            )
            request_params = describe_request_params(model, user_options("openai"))
            request_params["messages"] = [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_data}"
                            }
                        }
                    ]
                }
            ]

            response = send_with_fallback(self.client.chat.completions.create, request_params,
                                          with_extra_body(_OPENAI_OPTIONAL, request_params),
                                          "openai", model, _EFFORT_FALLBACK)
            
            # Extract response details for comprehensive logging
            content = response.choices[0].message.content or ""
            finish_reason = response.choices[0].finish_reason
            response_id = response.id
            
            # DEBUG: Log raw response structure for debugging empty responses (Issue #91)
            logger = logging.getLogger(__name__)
            logger.debug(
                f"RAW RESPONSE | "
                f"id={response_id} | "
                f"model={response.model} | "
                f"choices[0].message.content={repr(content[:100] if content else content)} | "
                f"choices[0].message.role={response.choices[0].message.role} | "
                f"choices[0].finish_reason={finish_reason} | "
                f"usage.prompt_tokens={response.usage.prompt_tokens} | "
                f"usage.completion_tokens={response.usage.completion_tokens}"
            )
            
            # Store token usage for cost tracking and logging
            self.last_usage = {
                'prompt_tokens': response.usage.prompt_tokens,
                'completion_tokens': response.usage.completion_tokens,
                'total_tokens': response.usage.total_tokens,
                'model': model,
                'finish_reason': finish_reason,
                'response_id': response_id
            }
            
            # Log empty responses for debugging (Issue #91: 28% empty response rate with gpt-5-nano)
            logger = logging.getLogger(__name__)
            if not content.strip():
                logger.warning(
                    f"EMPTY RESPONSE from {model} | "
                    f"finish_reason={finish_reason} | "
                    f"completion_tokens={response.usage.completion_tokens} | "
                    f"prompt_tokens={response.usage.prompt_tokens} | "
                    f"response_id={response_id} | "
                    f"image={image_path}"
                )
            else:
                # Log successful responses at debug level
                logger.debug(
                    f"Success: {model} | "
                    f"finish_reason={finish_reason} | "
                    f"completion_tokens={response.usage.completion_tokens} | "
                    f"response_id={response_id}"
                )
            
            return content
                
        except ProviderError:
            # Raised by this method's own body. Re-raise unchanged;
            # the generic handler below would re-wrap it and lose the
            # kind and status_code it already carries.
            raise
        except Exception as e:
            # Enhanced error logging with detailed diagnostics
            from datetime import datetime
            import traceback
            
            # Get current timestamp for error logging
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S,%f")[:-3]
            
            # Extract detailed error information
            error_type = type(e).__name__
            error_msg = str(e)
            kind, classified_status = classify_provider_exception(e)

            # Log comprehensive error details for debugging
            error_details = {
                'timestamp': timestamp,
                'provider': 'OpenAI',
                'error_kind': kind,
                'model': model,
                'image_path': image_path,
                'error_type': error_type,
                'error_message': error_msg,
                'traceback': traceback.format_exc()
            }
            
            # Try to extract HTTP status code and response details if available
            status_code = None
            response_text = None
            if hasattr(e, 'status_code'):
                status_code = e.status_code
                error_details['status_code'] = status_code
            if hasattr(e, 'response') and e.response:
                try:
                    response_text = e.response.text if hasattr(e.response, 'text') else str(e.response)
                    error_details['response_text'] = response_text
                except Exception:
                    pass

            # Log to console with structured format for easy parsing
            print(f"[ERROR] OpenAI API failure - {timestamp}")
            print(f"  Image: {Path(image_path).name}")
            print(f"  Model: {model}")
            print(f"  Error Type: {error_type}")
            if status_code:
                print(f"  Status Code: {status_code}")
            print(f"  Error Message: {error_msg}")
            if response_text and len(response_text) < 500:
                print(f"  Response: {response_text}")
            
            # Also log to file if possible
            try:
                import json
                log_file = Path('api_errors.log')
                with open(log_file, 'a', encoding='utf-8') as f:
                    f.write(json.dumps(error_details) + '\n')
            except Exception as log_error:
                print(f"  Warning: Could not write to error log: {log_error}")
            
            if classified_status == 404:
                from idt_core.providers.openai_provider import shut_down_hint
                hint = shut_down_hint(model)
                if hint:
                    error_msg = f"{error_msg} {hint}"

            # One formatter, one classifier -- see format_provider_error.
            raise_provider_error(
                provider="OpenAI API",
                kind=kind,
                status_code=classified_status,
                message=error_msg,
                timestamp=timestamp,
            )

    def get_last_token_usage(self) -> Optional[Dict]:
        """Get token usage from last API call (for cost tracking and logging)"""
        return self.last_usage


class ClaudeProvider(AIProvider):
    """Anthropic Claude provider for Claude models using official SDK"""
    
    def __init__(self, api_key: Optional[str] = None):
        # Try multiple sources for API key in order of preference:
        # 1. Explicitly passed key
        # 2. Config file (image_describer_config.json)
        # 3. Environment variable  
        # 4. claude.txt file in current directory
        self.api_key = api_key or _shared_api_key('claude') or self._load_api_key_from_config() or os.getenv('ANTHROPIC_API_KEY') or self._load_api_key_from_file()
        self.timeout = 300
        
        # Initialize Anthropic client with SDK
        self.client = None
        if self.api_key and HAS_ANTHROPIC:
            try:
                self.client = anthropic.Anthropic(
                    api_key=self.api_key,
                    timeout=self.timeout,
                    max_retries=_SDK_RETRIES
                )
            except Exception as e:
                print(f"Warning: Failed to initialize Anthropic client: {e}")
        elif self.api_key and not HAS_ANTHROPIC:
            print("Warning: anthropic package not installed. Install with: pip install anthropic>=1.0.0")
        
        # Token usage tracking (for cost estimation and logging)
        self.last_usage = None
    
    def _load_api_key_from_config(self) -> Optional[str]:
        """Load API key with robust fallback for frozen executables"""
        import sys  # Ensure sys is available in this scope
        
        # 1. Try standard config_loader import
        load_json_config = None
        try:
            from idt_core.config_loader import load_json_config
            config, p, s = load_json_config('image_describer_config.json')
            if config:
                api_keys = config.get('api_keys', {})
                for key in ['Claude', 'claude', 'CLAUDE']:
                    if key in api_keys and api_keys[key]:
                        return api_keys[key].strip()
        except Exception:
            pass

        # 2. Manual Fallback
        try:
            from idt_core.config_loader import get_user_config_dir
            candidates = []
            if getattr(sys, 'frozen', False):
                base_dir = Path(sys.executable).parent
                candidates.append(base_dir / 'image_describer_config.json')
                candidates.append(base_dir / 'scripts' / 'image_describer_config.json')
                if hasattr(sys, '_MEIPASS'):
                    candidates.append(Path(sys._MEIPASS) / 'scripts' / 'image_describer_config.json')
            else:
                base_dir = Path(__file__).parent.parent
                candidates.append(base_dir / 'scripts' / 'image_describer_config.json')
            candidates.append(get_user_config_dir() / 'image_describer_config.json')

            candidates.append(Path.cwd() / 'image_describer_config.json')
            
            for path in candidates:
                if path.exists():
                    try:
                        with open(path, 'r', encoding='utf-8') as f:
                            data = json.load(f)
                            api_keys = data.get('api_keys', {})
                            for k in ['Claude', 'claude', 'CLAUDE']:
                                if k in api_keys and api_keys[k]:
                                    return api_keys[k].strip()
                    except Exception:
                        continue
        except Exception:
            pass

        return None
    
    def _load_api_key_from_file(self) -> Optional[str]:
        """Load API key from claude.txt file in current directory only"""
        try:
            with open('claude.txt', 'r', encoding='utf-8') as f:
                api_key = f.read().strip()
                return api_key if api_key else None
        except (FileNotFoundError, IOError):
            return None
    
    def get_provider_name(self) -> str:
        return "Claude"
    
    def is_available(self) -> bool:
        """Check if Claude is available (has API key and SDK)"""
        return bool(self.api_key and self.client)
    
    def reload_api_key(self, explicit_key: Optional[str] = None):
        """Reload API key from all sources and reinitialize client
        
        Call this after API keys are updated via Configure dialog to
        refresh the provider without restarting the application.
        
        Args:
            explicit_key: If provided, use this key directly instead of
                          re-reading from config.  This prevents a keyless
                          config file (e.g. via IDT_CONFIG_DIR) from
                          overwriting a key the caller has already loaded.
        """
        # Use the explicit key if supplied; otherwise re-read from all sources
        if explicit_key:
            self.api_key = explicit_key
        else:
            self.api_key = _shared_api_key('claude') or self._load_api_key_from_config() or os.getenv('ANTHROPIC_API_KEY') or self._load_api_key_from_file()
        
        # Reinitialize client if we have a key
        self.client = None
        if self.api_key and HAS_ANTHROPIC:
            try:
                self.client = anthropic.Anthropic(
                    api_key=self.api_key,
                    timeout=self.timeout,
                    max_retries=_SDK_RETRIES
                )
            except Exception as e:
                print(f"Warning: Failed to reinitialize Anthropic client: {e}")
    
    def get_available_models(self) -> List[str]:
        """Get list of available Claude models.

        This used to say "Claude doesn't have a models endpoint" and return the
        hardcoded list. It does have one -- `GET /v1/models` -- and the comment
        outlived the fact by long enough that nobody rechecked it. The catalog
        asks it now (issue #267).

        Still sorted haiku -> sonnet -> opus afterwards: that is this GUI's own
        cheapest-first ordering, deliberately different from the catalog's
        curated best-first order, and both are wanted where they are.
        """
        if DEV_MODE_HARDCODED_MODELS:
            # Use smart sorting: haiku -> sonnet -> opus (cheapest to most expensive)
            return sort_claude_models(DEV_CLAUDE_MODELS.copy()) if self.is_available() else []

        if not self.is_available():
            return []

        entries = list_models("claude")
        ids = [entry.id for entry in entries] or DEV_CLAUDE_MODELS.copy()
        return sort_claude_models(ids)
    
    @retry_on_api_error(max_retries=3, base_delay=2.0, max_delay=30.0)
    def describe_image(self, image_path: str, prompt: str, model: str) -> str:
        """Generate description using Claude SDK with automatic retry and token tracking"""
        if not self.is_available():
            raise_provider_error(
                provider="Claude", kind=ErrorKind.UNAVAILABLE,
                message=unavailable_message("Claude", bool(self.api_key), HAS_ANTHROPIC))
        
        try:
            # Determine media type from file extension
            ext = Path(image_path).suffix.lower()
            media_type_map = {
                '.jpg': 'image/jpeg',
                '.jpeg': 'image/jpeg',
                '.png': 'image/png',
                '.gif': 'image/gif',
                '.webp': 'image/webp',
                # Claude takes neither; named truly, fit_image converts them
                # to JPEG. Labelled image/jpeg, they were sent as they were
                # and refused (#487 review).
                '.bmp': 'image/bmp',
                '.tif': 'image/tiff',
                '.tiff': 'image/tiff',
            }
            media_type = media_type_map.get(ext, 'application/octet-stream')

            # Read the picture and fit it to Claude's limits, as `idt describe`
            # does: under its byte limit and no side over 8,000 pixels. Sent as
            # read, a panorama under the byte limit was refused for its width
            # (Kelly's 4.9.0 test run, 11/18/2026).
            with open(image_path, 'rb') as image_file:
                raw = image_file.read()
            from idt_core.providers.claude import fit_image as _claude_fit
            raw, media_type = _claude_fit(raw, media_type)
            image_data = base64.b64encode(raw).decode('utf-8')
            
            # The request's settings come from idt_core, shared with the CLI
            # (issue #392).
            from idt_core.generation import send_with_fallback, user_options, with_extra_body
            from idt_core.providers.claude import (
                OPTIONAL_PARAMS as _CLAUDE_OPTIONAL, describe_request_params,
                empty_answer_error as _claude_empty, response_text as _claude_text,
                thinking_fallbacks as _claude_thinking_fallbacks,
            )
            request_params = describe_request_params(model, user_options("claude"))
            request_params["messages"] = [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": media_type,
                                "data": image_data
                            }
                        },
                        {
                            "type": "text",
                            "text": prompt
                        }
                    ]
                }
            ]
            # The same budget fallback as idt describe and chat, so Thinking On
            # works with Claude Haiku 4.5 here too (#441 review).
            message = send_with_fallback(
                self.client.messages.create, request_params,
                with_extra_body(_CLAUDE_OPTIONAL, request_params), "claude", model,
                fallback_values={"thinking": _claude_thinking_fallbacks(
                    request_params["max_tokens"])})

            stop_reason = getattr(message, "stop_reason", None)
            # Store token usage for cost tracking and logging
            self.last_usage = {
                'prompt_tokens': message.usage.input_tokens,
                'completion_tokens': message.usage.output_tokens,
                'total_tokens': message.usage.input_tokens + message.usage.output_tokens,
                'model': model
            }

            # The text blocks, not content[0]: with thinking on -- the default
            # on current models -- the first block is a thinking block.
            text = _claude_text(message)
            if text.strip():
                return text
            # A full sentence naming Claude and what to do: it is read aloud.
            raise_provider_error(
                provider="Claude API", kind=ErrorKind.UNKNOWN,
                message=str(_claude_empty(model, stop_reason,
                                          request_params["max_tokens"])))
                
        except ProviderError:
            # Raised by this method's own body. Re-raise unchanged;
            # the generic handler below would re-wrap it and lose the
            # kind and status_code it already carries.
            raise
        except Exception as e:
            # Enhanced error logging with detailed diagnostics
            from datetime import datetime
            import traceback
            
            # Get current timestamp for error logging
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S,%f")[:-3]
            
            # Extract detailed error information
            error_type = type(e).__name__
            error_msg = str(e)
            kind, classified_status = classify_provider_exception(e)

            # Log comprehensive error details for debugging
            error_details = {
                'timestamp': timestamp,
                'provider': 'Claude',
                'error_kind': kind,
                'model': model,
                'image_path': image_path,
                'error_type': error_type,
                'error_message': error_msg,
                'traceback': traceback.format_exc()
            }
            
            # Try to extract HTTP status code and response details if available
            status_code = None
            response_text = None
            if hasattr(e, 'status_code'):
                status_code = e.status_code
                error_details['status_code'] = status_code
            if hasattr(e, 'response') and e.response:
                try:
                    response_text = e.response.text if hasattr(e.response, 'text') else str(e.response)
                    error_details['response_text'] = response_text
                except Exception:
                    pass

            # Log to console with structured format for easy parsing
            print(f"[ERROR] Claude API failure - {timestamp}")
            print(f"  Image: {Path(image_path).name}")
            print(f"  Model: {model}")
            print(f"  Error Type: {error_type}")
            if status_code:
                print(f"  Status Code: {status_code}")
            print(f"  Error Message: {error_msg}")
            if response_text and len(response_text) < 500:
                print(f"  Response: {response_text}")
            
            # Also log to file if possible
            try:
                import json
                log_file = Path('api_errors.log')
                with open(log_file, 'a', encoding='utf-8') as f:
                    f.write(json.dumps(error_details) + '\n')
            except Exception as log_error:
                print(f"  Warning: Could not write to error log: {log_error}")
            
            # One formatter, one classifier -- see format_provider_error.
            raise_provider_error(
                provider="Claude API",
                kind=kind,
                status_code=classified_status,
                message=error_msg,
                timestamp=timestamp,
            )

    def get_last_token_usage(self) -> Optional[Dict]:
        """Get token usage from last API call (for cost tracking and logging)"""
        return self.last_usage


class OllamaCloudProvider(AIProvider):
    """Ollama Cloud provider for large cloud-hosted models"""
    
    def __init__(self, base_url: str = "http://127.0.0.1:11434"):
        self.base_url = _ollama_url(base_url)
        self.last_usage = None  # copied from the OllamaProvider it delegates to
        self._models_cache = None
        self._models_cache_time = 0
        self._cache_duration = 30  # Cache for 30 seconds
        self.cloud_models = [
            "qwen3-coder:480b-cloud",
            "gpt-oss:120b-cloud", 
            "gpt-oss:20b-cloud",
            "deepseek-v3.1:671b-cloud"
        ]
    
    def get_provider_name(self) -> str:
        return "Ollama Cloud"
    
    def is_available(self) -> bool:
        """Check if Ollama is available and user is signed in for cloud models"""
        try:
            # First check if Ollama is running
            response = requests.get(f"{self.base_url}/api/tags", timeout=5)
            if response.status_code != 200:
                return False
            
            # Check if any cloud models are available (indicating user is signed in)
            data = response.json()
            available_models = [model['name'] for model in data.get('models', [])]
            
            # Check if any of our known cloud models are present
            for cloud_model in self.cloud_models:
                if cloud_model in available_models:
                    return True
            
            return False

        except Exception:
            return False
    
    def get_available_models(self) -> List[str]:
        """Get list of available Ollama cloud models"""
        # DEVELOPMENT MODE: Return hardcoded models for faster testing
        if DEV_MODE_HARDCODED_MODELS:
            return DEV_OLLAMA_CLOUD_MODELS.copy()
        
        # ORIGINAL DETECTION CODE (preserved for when dev mode is disabled)
        # Check cache first
        current_time = time.time()
        if (self._models_cache is not None and 
            current_time - self._models_cache_time < self._cache_duration):
            return self._models_cache
            
        try:
            response = requests.get(f"{self.base_url}/api/tags", timeout=10)
            if response.status_code == 200:
                data = response.json()
                available_models = [model['name'] for model in data.get('models', [])]
                
                # Filter for cloud models only
                cloud_models = [model for model in available_models if model.endswith('-cloud')]
                
                # Update cache
                self._models_cache = cloud_models
                self._models_cache_time = current_time
                return cloud_models
        except Exception:
            pass
        return []
    
    def describe_image(self, image_path: str, prompt: str, model: str) -> str:
        """Generate description using an Ollama Cloud model.

        This used to hard-refuse on the assumption that no cloud model supported
        vision ("as of Sep 2025"). That is stale — gemma4:cloud and
        gemma4:31b-cloud both report `vision` today. Cloud models are served
        through the same local Ollama endpoint, so delegate to OllamaProvider,
        which asks the API what each model can actually do (issue #227).
        """
        delegate = OllamaProvider(base_url=self.base_url)
        self.last_usage = None
        try:
            return delegate.describe_image(image_path, prompt, model)
        finally:
            # The worker reads last_usage from this object, not the delegate:
            # without the copy, cloud models reported no token counts, no
            # reasoning size and no finish_reason in ImageDescriber.
            self.last_usage = delegate.last_usage


# ---------------------------------------------------------------------------
# MLX Provider — Apple Metal inference via mlx-vlm
# macOS + Apple Silicon only; gracefully unavailable on other platforms.
# ---------------------------------------------------------------------------

# Module-level import attempt so PyInstaller can bundle the package when present.
try:
    import mlx_vlm as _mlx_vlm_module
    from mlx_vlm import load as _mlx_load, generate as _mlx_generate
    from mlx_vlm.utils import load_config as _mlx_load_config
    from mlx_vlm.prompt_utils import apply_chat_template as _mlx_apply_chat_template
    HAS_MLX_VLM = True
except ImportError:
    _mlx_vlm_module = None
    HAS_MLX_VLM = False


class MLXProvider(AIProvider):
    """Apple Metal (MLX) provider for on-device vision inference.

    Uses mlx-vlm to run Qwen3-VL and compatible models directly on the
    Apple Silicon GPU via the Metal framework.  No API key required.

    Availability:
        - macOS with Apple Silicon only
        - Requires:  pip install mlx-vlm

    Model lifecycle:
        The loaded model stays in unified memory for the lifetime of this
        instance (mirrors Ollama's hot-model behaviour).  Switching models
        triggers a reload; within a batch all calls reuse the same weights.

    HEIC / format handling:
        MLX requires a JPEG path on disk.  Any non-JPEG input (HEIC, PNG,
        TIFF …) is converted to a temporary JPEG and cleaned up after each
        call.  pillow-heif is used automatically when available.
    """

    # Known-good models from MLX Community Hub (tested with mlx-vlm).
    # Listed from smallest/fastest to largest/most capable.
    # Note: torch (CPU-only) must be installed for some model processors
    # (e.g. Phi-3.5-Vision) that use transformers return_tensors="pt" internally.
    # Qwen2-VL / Qwen2.5-VL / Qwen3-VL models work without torch.
    # Note: llava-1.5-7b-4bit is excluded — incompatible with transformers 5.x
    # (patch_size NoneType error in LLaVA processor, no upstream fix yet).
    # The first entry is the de-facto MLX default (used when the configured
    # default_model is not an MLX repo ID, e.g. the global Ollama default).
    KNOWN_MODELS: List[str] = [
        # -- Qwen3-VL family (Alibaba, 2026) — current best-quality local captioners --
        "mlx-community/Qwen3-VL-4B-Instruct-4bit",             # ~3.1 GB, RECOMMENDED Mac default — best quality/speed balance
        "mlx-community/Qwen3-VL-8B-Instruct-4bit",             # ~5.8 GB, higher quality, 16 GB+ Mac recommended
        # -- Qwen2.x family (Alibaba) — previous generation, kept for back-compat --
        "mlx-community/Qwen2-VL-2B-Instruct-4bit",             # ~1.5 GB, fastest Qwen
        "mlx-community/Qwen2.5-VL-3B-Instruct-4bit",           # ~2.0 GB
        "mlx-community/Qwen2.5-VL-7B-Instruct-4bit",           # ~4.5 GB, best Qwen2.x quality
        # -- Gemma family (Google) --
        "mlx-community/gemma-4-26b-a4b-it-4bit",                # ~14 GB, multimodal (text+image), 16 GB+ Mac recommended
        "mlx-community/gemma-3-4b-it-qat-4bit",                 # ~2.5 GB, QAT quantization, strong English
        "mlx-community/gemma-3-12b-it-4bit",                    # ~8.0 GB, 16 GB Mac recommended
        "mlx-community/gemma-3-27b-it-4bit",                    # ~16.8 GB, 32 GB+ Mac required
        # -- Phi family (Microsoft) --
        "mlx-community/phi-3.5-vision-instruct-4bit",           # ~2.5 GB, good at text/detail
        # -- SmolVLM (HuggingFace) --
        "mlx-community/SmolVLM-Instruct-4bit",                  # ~0.5 GB, very fast, shorter descriptions
        # -- Llama Vision (Meta) --
        "mlx-community/Llama-3.2-11B-Vision-Instruct-4bit",     # ~6.5 GB, slow on 16 GB RAM (~1-2 tok/s)
    ]

    # Tokens to generate per image — matches production Ollama num_predict setting.
    MAX_TOKENS = 600

    def __init__(self) -> None:
        self._model = None
        self._processor = None
        self._mlx_config = None
        self._loaded_model_id: Optional[str] = None
        self.last_usage: Optional[Dict] = None

    # ------------------------------------------------------------------
    # AIProvider interface
    # ------------------------------------------------------------------

    def get_provider_name(self) -> str:
        return "MLX"

    def is_available(self) -> bool:
        """MLX is only available on macOS (any version) with mlx-vlm installed."""
        if platform.system() != "Darwin":
            return False
        return HAS_MLX_VLM

    def get_available_models(self) -> List[str]:
        if not self.is_available():
            return []
        models = list(self.KNOWN_MODELS)
        for m in self._load_extra_models_from_config():
            if m not in models:
                models.append(m)
        return models

    def _load_extra_models_from_config(self) -> List[str]:
        """Return user-defined MLX model IDs from image_describer_config.json.

        The config key ``mlx_extra_models`` holds a list of HuggingFace model
        repo IDs (e.g. ``["mlx-community/gemma-4-26b-a4b-it-4bit"]``).
        Returns an empty list if the key is absent or the config cannot be read.
        """
        try:
            from idt_core.config_loader import load_json_config
            config, _, _ = load_json_config('image_describer_config.json')
            if not config:
                return []
            extras = config.get('mlx_extra_models', [])
            return [m for m in extras if isinstance(m, str) and m.strip()]
        except Exception:
            return []

    def describe_image(self, image_path: str, prompt: str, model: str) -> str:
        """Run Metal-accelerated vision inference and return a description string."""
        if not self.is_available():
            raise_provider_error(
                provider="MLX", kind=ErrorKind.UNAVAILABLE,
                message="MLX provider not available. Requires macOS with "
                        "Apple Silicon and: pip install mlx-vlm")

        temp_jpeg: Optional[str] = None
        try:
            # ---- apply transformers monkey-patch (safety net for some versions) ----
            self._patch_transformers_video_bug()

            # ---- load / recall model in unified memory ----
            self._ensure_model_loaded(model)

            # ---- resize + convert to JPEG for MLX ----
            # Always run through _to_jpeg_tempfile so full-resolution camera
            # JPEGs (4000×3000+) get downscaled before inference.  The method
            # already caps at max_dim=1024 and is a no-op resize for small images.
            path_obj = Path(image_path)
            temp_jpeg = self._to_jpeg_tempfile(image_path)
            if not temp_jpeg:
                raise_provider_error(
                    provider=f"MLX/{model}", kind=ErrorKind.INVALID_REQUEST,
                    message=f"could not prepare "
                            f"{path_obj.suffix.upper() or 'image'} for inference")
            use_path = temp_jpeg

            # ---- format prompt for the model's chat template ----
            # Prepend English instruction — Qwen2-VL is a Chinese-origin model and
            # will respond in Chinese unless explicitly told otherwise.
            english_prompt = f"Please respond in English only. {prompt}"
            formatted_prompt = _mlx_apply_chat_template(
                self._processor, self._mlx_config, english_prompt, num_images=1
            )

            # ---- run inference on Metal ----
            # The user's output cap applies; MLX takes nothing else from the
            # generation settings (issue #392), and says so once in the log.
            from idt_core.generation import note_dropped, user_options
            mlx_opts = user_options("mlx")
            for setting in ("temperature", "top_p", "top_k", "repeat_penalty",
                            "thinking", "effort"):
                if getattr(mlx_opts, setting) is not None:
                    note_dropped("mlx", model, setting, "not supported for MLX descriptions")
            t0 = time.time()
            output = _mlx_generate(
                self._model,
                self._processor,
                formatted_prompt,
                image=[use_path],
                max_tokens=mlx_opts.max_output_tokens or self.MAX_TOKENS,
                verbose=False,
            )
            elapsed = time.time() - t0

            # GenerationResult exposes .text, .generation_tokens, .generation_tps,
            # .prompt_tokens, and .prompt_tps (via mlx_lm GenerationResult dataclass)
            text = getattr(output, 'text', None) or str(output)
            tokens_in = getattr(output, 'prompt_tokens', 0) or 0
            tokens_out = getattr(output, 'generation_tokens', 0) or 0
            tps = getattr(output, 'generation_tps', 0.0) or 0.0
            prompt_tps = getattr(output, 'prompt_tps', 0.0) or 0.0

            self.last_usage = {
                'prompt_tokens': tokens_in,
                'completion_tokens': tokens_out,
                'total_tokens': tokens_in + tokens_out,
                'model': model,
                'elapsed_s': elapsed,
                'tokens_per_s': tps,
                'prompt_tokens_per_s': prompt_tps,
                'finish_reason': 'stop',     # assume stop; no length info from mlx-vlm
            }

            if not text or not text.strip():
                raise_provider_error(
                    provider=f"MLX/{model}", kind=ErrorKind.UNKNOWN,
                    message="returned an empty response")
            return text.strip()

        except ProviderError:
            # Raised by this method's own body. Re-raise unchanged;
            # the generic handler below would re-wrap it and lose the
            # kind and status_code it already carries.
            raise
        except Exception as exc:
            import traceback
            error_type = type(exc).__name__
            error_msg = str(exc)
            print(f"[ERROR] MLX inference error — {error_type}: {error_msg}")
            traceback.print_exc()
            # MLX runs on-device, so there is no HTTP status to report. It still
            # goes through the shared formatter: a provider that writes its own
            # error wording is exactly how the retry contract broke before.
            raise_provider_error_from_exception(exc, f"MLX/{model}")

        finally:
            if temp_jpeg:
                try:
                    Path(temp_jpeg).unlink()
                except Exception:
                    pass

    def get_last_token_usage(self) -> Optional[Dict]:
        return self.last_usage

    def reload_api_key(self, explicit_key: Optional[str] = None) -> None:
        """No-op — MLX requires no API key."""
        pass

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _ensure_model_loaded(self, model_id: str) -> None:
        """Load model weights into Metal unified memory if not already loaded.

        Subsequent calls with the same model_id are instant (no reload).
        A model switch triggers a full reload.
        """
        if self._loaded_model_id == model_id and self._model is not None:
            return

        print(f"  [MLX] Loading {model_id} into Metal memory …")
        t0 = time.time()
        self._model, self._processor = _mlx_load(model_id)
        self._mlx_config = _mlx_load_config(model_id)
        self._loaded_model_id = model_id
        dt = time.time() - t0
        print(f"  [MLX] Model ready in {dt:.1f}s (stays in Metal memory until exit)")

    @staticmethod
    def _patch_transformers_video_bug() -> None:
        """Work around a transformers bug present in some versions.

        transformers.models.auto.video_processing_auto.video_processor_class_from_name
        raises TypeError('argument of type NoneType is not iterable') when the
        extractors mapping is None.  This monkey-patch makes the call safe.
        The patch is idempotent — applying it multiple times is harmless.
        """
        try:
            import transformers.models.auto.video_processing_auto as _vpa
            _orig = _vpa.video_processor_class_from_name
            if getattr(_orig, '_mlx_patched', False):
                return  # already patched

            def _safe(class_name, extractors=None):
                try:
                    return _orig(class_name, extractors)
                except TypeError:
                    return None

            _safe._mlx_patched = True
            _vpa.video_processor_class_from_name = _safe
        except Exception:
            pass

    @staticmethod
    def _to_jpeg_tempfile(image_path: str) -> Optional[str]:
        """Convert any supported image (incl. HEIC) to a temp JPEG on disk.

        Returns the temp file path, or None on failure.
        The caller is responsible for unlinking the file when done.
        """
        try:
            # Enable HEIC support when pillow-heif is available
            try:
                import pillow_heif
                pillow_heif.register_heif_opener()
            except ImportError:
                pass

            from PIL import Image as _PILImage
            import tempfile

            max_dim = 1024
            quality = 85

            with _PILImage.open(image_path) as img:
                img = img.convert("RGB")
                w, h = img.size
                if max(w, h) > max_dim:
                    scale = max_dim / max(w, h)
                    img = img.resize((int(w * scale), int(h * scale)), _PILImage.LANCZOS)
                tmp = tempfile.NamedTemporaryFile(
                    suffix=".jpg", delete=False, prefix="mlx_idt_"
                )
                img.save(tmp, format="JPEG", quality=quality)
                tmp.close()
                return tmp.name
        except Exception as exc:
            print(f"  [MLX] JPEG conversion failed for {image_path}: {exc}")
            return None


class ClaudeCodeProvider(AIProvider):
    """Claude through the ``claude`` CLI, billed to the user's Claude subscription.

    A thin adapter over ``idt_core.providers.claude_code``, which owns the CLI
    invocation, the subscription check and the environment scrubbing that keeps
    requests off any API account. Needs no API key: signing in to Claude Code
    (``claude auth login``) is the setup step.
    """

    def __init__(self):
        self.last_usage = None

    def get_provider_name(self) -> str:
        return "Claude Code"

    def is_available(self) -> bool:
        """True when the CLI is installed. Sign-in is checked at first use,
        where a clear error can be shown, not on every picker refresh."""
        try:
            from idt_core.providers.claude_code import is_available
            return is_available()
        except Exception:                                   # noqa: BLE001
            return False

    def get_available_models(self) -> List[str]:
        if not self.is_available():
            return []
        from idt_core.providers.claude_code import CLAUDE_CODE_MODELS
        return list(CLAUDE_CODE_MODELS)

    # One retry, not the usual three: each attempt can take the full 300 s
    # CLI timeout, and the CLI already retries transient API errors itself.
    @retry_on_api_error(max_retries=1, base_delay=2.0, max_delay=30.0)
    def describe_image(self, image_path: str, prompt: str, model: str) -> str:
        from idt_core.converter import load_for_api
        from idt_core.providers.claude_code import (
            DEFAULT_MODEL, ClaudeCodeError, ClaudeCodeProvider as _CoreProvider,
            ClaudeCodeSignInError,
        )

        from idt_core.generation import user_options

        try:
            core = _CoreProvider(model=model or DEFAULT_MODEL,
                                 options=user_options("claude-code"))
            image_bytes, mime_type = load_for_api(Path(image_path))
            result = core.describe(image_bytes, mime_type, prompt)
        except ClaudeCodeSignInError as exc:
            # Confirmed by `claude auth status`. UNAVAILABLE, not AUTH: the
            # AUTH text is "check API key", wrong for a subscription sign-in,
            # and drops the CLI's own message. Both kinds stop a batch.
            raise_provider_error(provider="Claude Code", kind=ErrorKind.UNAVAILABLE,
                                 message=str(exc))
        except ClaudeCodeError as exc:
            message = str(exc)
            lowered = message.lower()
            if "did not finish within" in lowered:
                kind = ErrorKind.TIMEOUT
            elif "not signed in" in lowered or "not installed" in lowered \
                    or "claude auth login" in lowered or "claude update" in lowered:
                # Setup problems (signed out, missing, an older npm install, a
                # version too old to report its sign-in): retrying cannot help.
                kind = ErrorKind.UNAVAILABLE
            else:
                # Includes a used-up plan allowance, which resets in hours --
                # retrying within seconds would only repeat the failure.
                kind = ErrorKind.UNKNOWN
            raise_provider_error(provider="Claude Code", kind=kind, message=message)

        self.last_usage = {
            'prompt_tokens': result.input_tokens or 0,
            'completion_tokens': result.output_tokens or 0,
            'total_tokens': (result.input_tokens or 0) + (result.output_tokens or 0),
            'model': model,
        }
        return result.text


class CodexProvider(AIProvider):
    """OpenAI's models through the ``codex`` CLI, billed to the user's ChatGPT subscription.

    A thin adapter over ``idt_core.providers.codex``, which owns the CLI
    invocation, the sign-in check and the environment scrubbing that keeps
    requests off any API account. Needs no API key: signing in to Codex
    (``codex login``) is the setup step.
    """

    def __init__(self):
        self.last_usage = None

    def get_provider_name(self) -> str:
        return "Codex"

    def is_available(self) -> bool:
        """True when the CLI is installed. Sign-in is checked at first use,
        where a clear error can be shown, not on every picker refresh."""
        try:
            from idt_core.providers.codex import is_available
            return is_available()
        except Exception:                                   # noqa: BLE001
            return False

    def get_available_models(self) -> List[str]:
        """From the model catalog's cache (filled from ``codex app-server`` on a
        worker thread), so this never starts a process on the UI thread."""
        if not self.is_available():
            return []
        return [entry.id for entry in list_models("codex")]

    # One retry, not the usual three: each attempt can take the full 300 s
    # CLI timeout, and Codex already retries transient errors itself.
    @retry_on_api_error(max_retries=1, base_delay=2.0, max_delay=30.0)
    def describe_image(self, image_path: str, prompt: str, model: str) -> str:
        from idt_core.converter import load_for_api
        from idt_core.generation import user_options
        from idt_core.providers.codex import (
            CodexError, CodexProvider as _CoreProvider, missing_message,
        )

        try:
            core = _CoreProvider(model=model or "", options=user_options("codex"))
            image_bytes, mime_type = load_for_api(Path(image_path))
            result = core.describe(image_bytes, mime_type, prompt)
        except CodexError as exc:
            message = str(exc)
            if getattr(exc, "setup", False):
                # Signed out, an API key instead of ChatGPT, a model Codex doesn't
                # offer on ChatGPT, or a Codex too old for IDT's options.
                # UNAVAILABLE, not AUTH: the AUTH text is "check API key", wrong
                # for a subscription sign-in. Both kinds stop a batch.
                kind = ErrorKind.UNAVAILABLE
            elif "did not finish within" in message.lower():
                kind = ErrorKind.TIMEOUT
            elif message == missing_message():
                # Not installed: retrying cannot help. A `codex login status`
                # that was slow or couldn't start is not this: it may pass next
                # time, as `idt describe` treats it.
                kind = ErrorKind.UNAVAILABLE
            else:
                # Includes a used-up plan allowance, which resets in hours --
                # retrying within seconds would only repeat the failure.
                kind = ErrorKind.UNKNOWN
            raise_provider_error(provider="Codex", kind=kind, message=message)

        self.last_usage = {
            'prompt_tokens': result.input_tokens or 0,
            'completion_tokens': result.output_tokens or 0,
            'total_tokens': (result.input_tokens or 0) + (result.output_tokens or 0),
            'model': result.model or model,
        }
        return result.text


class AppleProvider(AIProvider):
    """Apple Intelligence — on-device descriptions through the macOS 27 ``fm`` CLI.

    A thin adapter over ``idt_core.providers.apple``, which owns the server
    lifecycle, the readiness checks and the wire format. Needs no API key and no
    account: images never leave the Mac.
    """

    # describe_image sends a HEIC's own bytes (macOS decodes it, #532) and anything else as
    # load_for_api reads it; the core provider scales only a picture over 10 MB, and Apple's
    # server resizes internally.
    prepares_own_images = True

    def __init__(self):
        self.last_usage = None

    def get_provider_name(self) -> str:
        return "Apple Intelligence"

    def is_available(self) -> bool:
        """True on an Apple Silicon Mac with macOS 27's ``fm`` present.

        The licence and whether Apple Intelligence is switched on are checked at
        first use, where the error can name the fix, rather than on every picker
        refresh -- both would cost a subprocess.
        """
        try:
            from idt_core.providers.apple import is_available
            return is_available()
        except Exception:                                   # noqa: BLE001
            return False

    def get_available_models(self) -> List[str]:
        if not self.is_available():
            return []
        from idt_core.providers.apple import APPLE_MODELS
        return list(APPLE_MODELS)

    # Two retries. The original reasoning ("one, because the model is local")
    # was about network flakiness, and missed that Apple's own model manager
    # drops requests: measured twice in a 90-image run, one recovering on the
    # second attempt. Attempts here cost seconds, not the 300 s a cloud call
    # can, so a third is cheap insurance against losing an image outright.
    # A second attempt
    # still covers a server that died between requests.
    @retry_on_api_error(max_retries=2, base_delay=1.0, max_delay=10.0)
    def describe_image(self, image_path: str, prompt: str, model: str) -> str:
        from idt_core.converter import load_for_api
        from idt_core.providers.apple import (
            DEFAULT_MODEL, AppleFMError, AppleProvider as _CoreProvider,
        )

        from idt_core.generation import user_options

        try:
            core = _CoreProvider(model=model or DEFAULT_MODEL,
                                 options=user_options("apple"))
            # A HEIC goes as it is: macOS decodes it, as `idt describe` sends it (#532).
            image_bytes, mime_type = load_for_api(Path(image_path),
                                                  keep_heic=getattr(core, "accepts_heic", False) is True)
            result = core.describe(image_bytes, mime_type, prompt)
        except AppleFMError as exc:
            message = str(exc)
            lowered = message.lower()
            status = getattr(exc, "status_code", None)
            if isinstance(status, int) and 500 <= status < 600:
                # Apple's model manager dropped the request; the provider marks
                # those 503 because they succeed on a retry. Read the status,
                # never the sentence: matching the wording would mean that
                # rewording a user-facing hint silently stops the retry and
                # starts losing images again, with nothing to catch it. That is
                # the defect issue #228 was about.
                kind = ErrorKind.SERVER_ERROR
            elif "did not start within" in lowered or "timed out" in lowered:
                # Server start, or the request itself. Both are worth one retry:
                # the model may simply have been paging in.
                kind = ErrorKind.TIMEOUT
            elif getattr(exc, "setup", False):
                # Setup problems, flagged where detected: no request can
                # succeed until the user acts, so a batch stops on these. Not
                # read from the wording: a server crash whose log tail mentions
                # /usr/bin/fm used to match here and would halt a batch.
                kind = ErrorKind.UNAVAILABLE
            else:
                # Includes a prompt too long for the 4,096-token window, which
                # is permanent: the same image and prompt would fail again.
                kind = ErrorKind.UNKNOWN
            raise_provider_error(provider="Apple Intelligence", kind=kind,
                                 status_code=status, message=message)

        self.last_usage = {
            'prompt_tokens': result.input_tokens or 0,
            'completion_tokens': result.output_tokens or 0,
            'total_tokens': (result.input_tokens or 0) + (result.output_tokens or 0),
            'model': result.model,
        }
        return result.text


def windows_ai_kind(model: str) -> str:
    """The description kind a Windows AI model name means. A name that isn't a kind came from
    another provider (the settings' default model), and can only have meant the default."""
    from idt_core.providers.windows_ai import DEFAULT_MODEL, normalise_kind

    try:
        return normalise_kind(model)
    except ValueError:
        return DEFAULT_MODEL


class WindowsAIProvider(AIProvider):
    """Windows AI: Windows' own on-device model on a Copilot+ PC.

    A thin adapter over ``idt_core.providers.windows_ai``, which owns the packaged helper that
    reaches the model, its readiness and the protocol. Needs no key and no account, and pictures
    never leave the PC. Its models are kinds of description and it takes no prompt: the prompt
    passed here is ignored, and the workers record it as "none".
    """

    # load_for_api decodes a HEIC at full size. The core provider scales a picture over 4 MB
    # down to 4096 pixels on its longer side; the helper scales anything else to 4096 itself.
    prepares_own_images = True

    def __init__(self):
        self.last_usage = None

    def get_provider_name(self) -> str:
        return "Windows AI"

    def is_available(self) -> bool:
        """True on Windows 11 24H2 or later with the helper installed. Whether this PC is a
        Copilot+ PC is checked at first use, where the error can say so: that costs a process."""
        try:
            from idt_core.providers.windows_ai import is_available
            return is_available()
        except Exception:                                   # noqa: BLE001
            return False

    def get_available_models(self) -> List[str]:
        if not self.is_available():
            return []
        from idt_core.providers.windows_ai import WINDOWS_AI_MODELS
        return list(WINDOWS_AI_MODELS)

    # One retry, for the helper restarting the model or itself (503), or a timeout (the
    # contract every adapter keeps): a second attempt usually works. Getting the model ready,
    # which can take many minutes, is decided here instead, so the retry can't multiply it:
    # a model that can't be made ready stops the batch.
    @retry_on_api_error(max_retries=1, base_delay=1.0, max_delay=10.0)
    def describe_image(self, image_path: str, prompt: str, model: str) -> str:
        from idt_core.converter import load_for_api
        from idt_core.providers.windows_ai import (
            WindowsAIProvider as _CoreProvider, WindowsAIError, check_ready, prepare,
        )

        kind = windows_ai_kind(model)
        core = _CoreProvider(model=kind, check=False)
        image_bytes, mime_type = load_for_api(Path(image_path))
        try:
            # Cheap once the model is ready (the report is cached); the first time on a PC
            # without it, Windows downloads it here, which can take minutes.
            prepare()
        except WindowsAIError as exc:
            # Not a Copilot+ PC, turned off, no helper, or the model can't be got ready: no
            # picture can be described until the person acts, so the batch stops, with the
            # reason (UNAVAILABLE keeps the message; a server error's wording would drop it).
            raise_provider_error(provider="Windows AI", kind=ErrorKind.UNAVAILABLE, message=str(exc))
        try:
            try:
                result = core.describe(image_bytes, mime_type, prompt)
            except WindowsAIError as exc:
                if exc.code != "not_ready":
                    raise
                # Ready once, not now: Windows dropped or is updating the model. Get it ready
                # again, then try this picture once more.
                try:
                    check_ready(force=True)
                    prepare()
                except WindowsAIError as again:
                    raise_provider_error(provider="Windows AI", kind=ErrorKind.UNAVAILABLE,
                                         message=str(again))
                result = core.describe(image_bytes, mime_type, prompt)
        except WindowsAIError as exc:
            status = exc.status_code
            if exc.timeout:
                kind_of_error = ErrorKind.TIMEOUT
            elif exc.setup:
                kind_of_error = ErrorKind.UNAVAILABLE
            elif isinstance(status, int) and 500 <= status < 600:
                # The helper restarted the model or itself, or gave an empty answer. Read from
                # the status, never the wording (issue #228).
                kind_of_error = ErrorKind.SERVER_ERROR
            else:
                # A refusal of this one picture (per_image, which the batch reads from the
                # exception this is raised from), or a stop: not retried, and the helper's
                # own words kept.
                kind_of_error = ErrorKind.UNKNOWN
            raise_provider_error(provider="Windows AI", kind=kind_of_error,
                                 status_code=status, message=str(exc))

        self.last_usage = None   # no tokens: nothing to count or pay for
        return result.text


# ---------------------------------------------------------------------------
# Global provider instances
# ---------------------------------------------------------------------------

_ollama_provider = OllamaProvider()
_ollama_cloud_provider = OllamaCloudProvider()
_openai_provider = OpenAIProvider()
_claude_provider = ClaudeProvider()
_claude_code_provider = ClaudeCodeProvider()
_codex_provider = CodexProvider()
_apple_provider = AppleProvider()
_windows_ai_provider = WindowsAIProvider()
_mlx_provider = MLXProvider()


def get_available_providers() -> Dict[str, AIProvider]:
    """Get all available AI providers"""
    providers = {}

    if _ollama_provider.is_available():
        providers['ollama'] = _ollama_provider

    if _ollama_cloud_provider.is_available():
        providers['ollama_cloud'] = _ollama_cloud_provider

    if _openai_provider.is_available():
        providers['openai'] = _openai_provider

    if _claude_provider.is_available():
        providers['claude'] = _claude_provider

    if _claude_code_provider.is_available():
        providers['claude-code'] = _claude_code_provider

    if _codex_provider.is_available():
        providers['codex'] = _codex_provider

    if _apple_provider.is_available():
        providers['apple'] = _apple_provider

    if _windows_ai_provider.is_available():
        providers['windows-ai'] = _windows_ai_provider

    if _mlx_provider.is_available():
        providers['mlx'] = _mlx_provider

    return providers


#: Provider order for the GUI pickers, and the display label for each. The
#: table lives in idt_core's registry so IDT Chat, which does not import this
#: module, shows the same names (#578).
from idt_core.providers.registry import PICKER_PROVIDERS as _PICKER_PROVIDERS  # noqa: E402
from idt_core.providers.registry import picker_label as provider_label  # noqa: E402,F401

#: Providers hidden from pickers when they cannot run on this machine. MLX
#: needs Apple Silicon; Claude Code needs the `claude` CLI installed; Apple
#: Intelligence needs macOS 27 on Apple Silicon; Windows AI needs Windows 11
#: 24H2 and its helper. All are settled outside this app -- unlike a missing
#: API key, nothing in a dialog can fix them.
_GATED_PROVIDERS = ("mlx", "claude-code", "codex", "apple", "windows-ai")


def provider_key(value: str) -> str:
    """The provider key for a picker label or key, e.g. "Claude (Claude plan,
    via Claude Code)" -> "claude-code".

    Dialogs used to derive the key with ``GetStringSelection().lower()``,
    which only works while every label is its key in title case. No label
    has been since Claude Code, so every picker read goes through here. The
    names pickers showed before #578 ("Claude Code", "Codex", "OpenAI") still
    resolve, through the registry's aliases.
    """
    text = (value or "").strip()
    for key, label in _PICKER_PROVIDERS:
        if text == label or text.lower() == key:
            return key
    # Anything else resolves through the registry's alias table, so an alias
    # added there reaches the GUI too. The one GUI key that differs from the
    # registry's canonical name is Ollama Cloud's.
    from idt_core.providers.registry import capabilities_for

    canonical = capabilities_for(text).provider
    if canonical == "unknown":
        return text.lower()
    return {"ollama cloud": "ollama_cloud"}.get(canonical, canonical)


def provider_uses_prompt(provider: str) -> bool:
    """True if a prompt shapes this provider's descriptions (a picker label or key).

    False for Windows AI, which takes none: its descriptions record the prompt
    as "none", and a picker for something that is only a prompt (a follow-up
    question, chat, a prompt test, a rename) leaves it out.
    """
    from idt_core.providers.registry import uses_prompt

    return uses_prompt(provider_key(provider))


def provider_picker_choices(title_case: bool = True, needs_prompt: bool = False,
                            needs_chat: bool = False) -> List[tuple]:
    """``[(key, label), ...]`` for a provider picker, minus what cannot run here.

    Every ImageDescriber provider dropdown goes through this. They used to
    hardcode the list, which is how MLX came to be offered on Windows, where
    it is impossible: MLX is Apple Silicon only, and choosing it could only
    ever fail (issue #271).

    Availability is asked of the provider itself rather than re-tested here.
    ``MLXProvider.is_available()`` checks the platform **and** whether
    ``mlx_vlm`` imports, and both halves matter: the PyInstaller specs can
    exclude mlx_vlm to keep the binary small, so a packaged macOS build on
    Apple Silicon can still be unable to run it. A platform check alone would
    offer a provider that raises the moment it is picked.

    Ollama is always listed even when the daemon is down — unlike MLX, it is
    installable on this machine, and hiding it would tell someone their setup
    is impossible when it is merely not running yet.

    ``needs_prompt`` is for pickers whose whole job is a prompt -- chat, a
    follow-up question, testing a prompt: it leaves out providers that take
    none (Windows AI), which would answer with a description of the picture.

    ``needs_chat`` is for the chat window, which holds a conversation through
    the chat engine: it leaves out providers that only describe (Windows AI,
    Codex).
    """
    from idt_core.providers.registry import can_chat

    try:
        available = set(get_available_providers())
    except Exception:                                       # noqa: BLE001
        # A picker with the full list is a bad day; a picker with no list at
        # all is a broken dialog. Degrade toward showing too much.
        logging.getLogger(__name__).warning(
            "Could not determine available providers; showing the full list"
        )
        available = {key for key, _ in _PICKER_PROVIDERS}

    out = []
    for key, label in _PICKER_PROVIDERS:
        # Only the platform-gated providers are filtered. A missing API key is
        # a fixable setup step the dialogs already explain, not a reason to
        # hide the provider and leave the user with no way to discover it.
        if key in _GATED_PROVIDERS and key not in available:
            continue
        if needs_prompt and not provider_uses_prompt(key):
            continue
        if needs_chat and not can_chat(provider_key(key)):
            continue
        out.append((key, label if title_case else key))
    return out


def get_all_providers() -> Dict[str, AIProvider]:
    """Get all AI providers (available and unavailable)"""
    return {
        'ollama': _ollama_provider,
        'ollama_cloud': _ollama_cloud_provider,
        'openai': _openai_provider,
        'claude': _claude_provider,
        'claude-code': _claude_code_provider,
        'codex': _codex_provider,
        'apple': _apple_provider,
        'windows-ai': _windows_ai_provider,
        'mlx': _mlx_provider,
    }