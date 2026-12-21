"""
Anthropic Claude provider.
Reads ANTHROPIC_API_KEY from the environment (standard SDK behavior).
"""
from __future__ import annotations

import base64
from typing import Optional, Tuple

from .base import BaseProvider, DescriptionResult

#: The API refuses images over 5 MB once base64-encoded, and base64 grows the
#: payload by a third. Shared with the Claude Code provider and chat
#: attachments; it lives here so the Claude API path needs nothing from app-kit.
MAX_IMAGE_BYTES = 3_700_000

#: Long edge for a downscaled image. The API resizes anything larger to about
#: this before the model sees it, so nothing visible is lost.
FIT_LONG_EDGE = 1568

#: Claude refuses a picture with either side over this many pixels, whatever
#: its size in bytes ("At least one of the image dimensions exceed max allowed
#: size: 8000 pixels"). A panorama can be well under the byte limit and still
#: over it: one failed in a 4.9.0 test run, 11/18/2026.
MAX_IMAGE_SIDE = 8000

#: The picture types the API takes. Anything else (a BMP or TIFF that reached
#: here unconverted) is sent as a JPEG rather than refused.
ACCEPTED_TYPES = frozenset({"image/jpeg", "image/png", "image/gif", "image/webp"})


def fit_image(image_bytes: bytes, mime_type: str) -> Tuple[bytes, str]:
    """``(bytes, mime)`` Claude will take; unchanged when it already is.

    A 24 or 48 MP phone JPEG, or a large PNG scan, is over the byte limit, a
    panorama can be over the side limit, and either would otherwise fail on
    every attempt.
    """
    try:
        from idt_core.converter import fit_image as _fit
    except ImportError:   # frozen mode
        from converter import fit_image as _fit

    return _fit(image_bytes, mime_type, MAX_IMAGE_BYTES, FIT_LONG_EDGE,
                max_side=MAX_IMAGE_SIDE, accepted_types=ACCEPTED_TYPES)

# The list below is no longer the source of truth for *which* models exist --
# `catalog.py` asks `GET /v1/models` that, and this list is the offline fallback
# plus the metadata layer (issue #267). It is still the source of truth for
# context_window / max_output / cost / recommended, and for display order, none
# of which the API reports.
#
# All Claude models support vision natively. Updated December 2026: Opus 5.6
# and Sonnet 5.6 added (released 12/21/2026). November 2026: the 5.5
# models and Fable 5.1/5.2 added, limits and prices checked against
# GET /v1/models and Anthropic's price list. The Mythos models (verified
# organizations only) and Opus 4.1 (retired) are no longer offered offline,
# but keep their metadata below so workspaces that used them still show a name.
CLAUDE_MODELS = [
    # Current generation — the default first, then by price
    "claude-haiku-5-5",
    "claude-sonnet-5-6",
    "claude-opus-5-6",
    "claude-fable-5-2",
    # Earlier 5.x
    "claude-sonnet-5-5",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-sonnet-5",
    "claude-fable-5-1",
    "claude-fable-5",
    # 4.x (still supported)
    "claude-opus-4-8",
    "claude-opus-4-7",
    "claude-opus-4-6",
    "claude-sonnet-4-6",
    "claude-haiku-4-5-20251001",
    # Legacy (users may have old descriptions referencing them)
    "claude-opus-4-5-20251101",
    "claude-sonnet-4-5-20250929",
]

#: Haiku 5.5: in a side-by-side test of the Detailed prompt (11/17/2026) it
#: cost about $1 per 1,000 images against $30 for Opus 5.5, and its
#: descriptions were close enough on everyday pictures not to justify the
#: difference. Opus, Sonnet and Fable are a choice away for pictures that need them.
DEFAULT_MODEL = "claude-haiku-5-5"

#: Cost buckets, from the input price per million tokens: $ under $1,
#: $$ under $3, $$$ under $6, $$$$ above.
CLAUDE_MODEL_METADATA: dict = {
    # --- Opus and Sonnet 5.6, Haiku 5.5, Fable 5.2 ---
    "claude-opus-5-6": {
        "name": "Claude Opus 5.6",
        "description": "Most capable Opus; detailed, accurate descriptions",
        "generation": "5.6", "context_window": 1000000, "max_output": 128000,
        "supports_vision": True, "cost": "$$$", "recommended": True,
    },
    "claude-sonnet-5-6": {
        "name": "Claude Sonnet 5.6",
        "description": "Best balance of speed, quality and price",
        "generation": "5.6", "context_window": 1000000, "max_output": 128000,
        "supports_vision": True, "cost": "$$", "recommended": True,
    },
    "claude-opus-5-5": {
        "name": "Claude Opus 5.5",
        "description": "Previous Opus; Opus 5.6 costs the same",
        "generation": "5.5", "context_window": 1000000, "max_output": 128000,
        "supports_vision": True, "cost": "$$$", "recommended": False,
    },
    "claude-sonnet-5-5": {
        "name": "Claude Sonnet 5.5",
        "description": "Previous Sonnet; Sonnet 5.6 costs the same",
        "generation": "5.5", "context_window": 1000000, "max_output": 128000,
        "supports_vision": True, "cost": "$$", "recommended": False,
    },
    "claude-haiku-5-5": {
        "name": "Claude Haiku 5.5",
        "description": "Fastest and cheapest; good for large batches",
        "generation": "5.5", "context_window": 1000000, "max_output": 128000,
        "supports_vision": True, "cost": "$", "recommended": True,
    },
    "claude-fable-5-2": {
        "name": "Claude Fable 5.2",
        "description": "Anthropic's most capable model; slowest and most expensive",
        "generation": "5.2", "context_window": 1000000, "max_output": 128000,
        "supports_vision": True, "cost": "$$$$", "recommended": False,
    },
    # --- Earlier generation 5 ---
    "claude-opus-5": {
        "name": "Claude Opus 5",
        "description": "Previous Opus; prefer Opus 5.6, which costs less",
        "generation": "5.0", "context_window": 1000000, "max_output": 128000,
        "supports_vision": True, "cost": "$$$", "recommended": False,
    },
    "claude-sonnet-5": {
        "name": "Claude Sonnet 5",
        "description": "Previous Sonnet; prefer Sonnet 5.6",
        "generation": "5.0", "context_window": 1000000, "max_output": 128000,
        "supports_vision": True, "cost": "$$", "recommended": False,
    },
    "claude-fable-5-1": {
        "name": "Claude Fable 5.1",
        "description": "Previous Fable; prefer Fable 5.2, which costs less",
        "generation": "5.1", "context_window": 1000000, "max_output": 128000,
        "supports_vision": True, "cost": "$$$$", "recommended": False,
    },
    "claude-fable-5": {
        "name": "Claude Fable 5",
        "description": "First Fable; prefer Fable 5.2, which costs less",
        "generation": "5.0", "context_window": 1000000, "max_output": 128000,
        "supports_vision": True, "cost": "$$$$", "recommended": False,
    },
    # Not in the offline list (verified organizations only); kept so a
    # workspace described with one still shows its name.
    "claude-mythos-5": {
        "name": "Claude Mythos 5",
        "description": "Verified organizations only",
        "generation": "5.0", "context_window": 1000000, "max_output": 128000,
        "supports_vision": True, "cost": "$$$$", "recommended": False,
    },
    "claude-mythos-preview": {
        "name": "Claude Mythos (Preview)",
        "description": "Verified organizations only",
        "generation": "5.0", "context_window": 1000000, "max_output": 128000,
        "supports_vision": True, "cost": "$$$$", "recommended": False,
    },
    # --- Generation 4.x (still supported) ---
    "claude-opus-4-8": {
        "name": "Claude Opus 4.8",
        "description": "Most capable 4.x model",
        "generation": "4.8", "context_window": 1000000, "max_output": 128000,
        "supports_vision": True, "cost": "$$$", "recommended": False,
    },
    "claude-opus-4-7": {
        "name": "Claude Opus 4.7",
        "description": "High intelligence, strong value",
        "generation": "4.7", "context_window": 1000000, "max_output": 128000,
        "supports_vision": True, "cost": "$$$", "recommended": False,
    },
    "claude-opus-4-6": {
        "name": "Claude Opus 4.6",
        "description": "Intelligent model for agents and complex coding",
        "generation": "4.6", "context_window": 1000000, "max_output": 128000,
        "supports_vision": True, "cost": "$$$", "recommended": False,
    },
    "claude-sonnet-4-6": {
        "name": "Claude Sonnet 4.6",
        "description": "Best combination of speed and intelligence (4.x)",
        "generation": "4.6", "context_window": 1000000, "max_output": 128000,
        "supports_vision": True, "cost": "$$$", "recommended": False,
    },
    "claude-haiku-4-5-20251001": {
        "name": "Claude Haiku 4.5",
        "description": "Previous Haiku; prefer Haiku 5.5, which costs less",
        "generation": "4.5", "context_window": 200000, "max_output": 64000,
        "supports_vision": True, "cost": "$$", "recommended": False,
    },
    # --- Legacy (not recommended for new work) ---
    "claude-opus-4-5-20251101": {
        "name": "Claude Opus 4.5",
        "description": "Legacy — prefer Claude Opus 5.6",
        "generation": "4.5", "context_window": 200000, "max_output": 64000,
        "supports_vision": True, "cost": "$$$", "recommended": False,
    },
    "claude-sonnet-4-5-20250929": {
        "name": "Claude Sonnet 4.5",
        "description": "Legacy — prefer Claude Sonnet 5.6",
        "generation": "4.5", "context_window": 200000, "max_output": 64000,
        "supports_vision": True, "cost": "$$$", "recommended": False,
    },
    # Retired; not in the offline list, kept for old workspaces.
    "claude-opus-4-1-20250805": {
        "name": "Claude Opus 4.1",
        "description": "Retired — prefer Claude Opus 5.6",
        "generation": "4.1", "context_window": 200000, "max_output": 32000,
        "supports_vision": True, "cost": "$$$$", "recommended": False,
    },
}


def get_claude_model_info(model_id: str) -> dict:
    return CLAUDE_MODEL_METADATA.get(model_id, {"name": model_id, "supports_vision": True})


def format_claude_model_for_display(model_id: str, include_description: bool = False) -> str:
    info = get_claude_model_info(model_id)
    name = info.get("name", model_id)
    if include_description and "description" in info:
        return f"{name} ({info['description']})"
    return name


# `get_claude_api_id_from_display` was removed here. It mapped a display name
# back to an API id by scanning CLAUDE_MODEL_METADATA, falling through to
# returning its argument unchanged. Harmless while every model was in that dict;
# actively wrong once the catalog can list models that are not, because the
# fallback would hand a *display string* to the API as a model id. It had no
# callers -- every picker stores the api id as wx client data, which is the
# right way to do this -- so it went rather than being fixed into a trap that
# works until it doesn't.


# Alias kept for import compatibility
DEV_CLAUDE_MODELS = CLAUDE_MODELS


# ---------------------------------------------------------------------------
# Live listing
# ---------------------------------------------------------------------------

#: Pages of the models endpoint. The account's list is short enough that this is
#: really a "fetch it all in one request" number with headroom.
_PAGE_SIZE = 100

#: Bound on how many pages we will walk. A malformed pagination response that
#: kept reporting another page would otherwise spin forever on a worker thread,
#: where nothing would ever surface it.
_MAX_PAGES = 20


def list_models_live(client=None, api_key: Optional[str] = None,
                     timeout: float = 8.0) -> list:
    """Ask the API which Claude models this account can use.

    Returns ``{"id", "name", "created"}`` records -- the shape ``catalog`` merges
    and ``model_cache`` stores. Deliberately *not* ``ModelEntry``: building those
    is the catalog's job, and keeping it there is what stops a live response from
    ever constructing an entry that could shadow curated limits.

    ``client`` is injectable so tests never reach the network, matching
    ``ollama._show(client=...)``.

    Raises rather than swallowing. The caller (``catalog.refresh_models``) has
    the cache to fall back on and the negative-TTL bookkeeping to do, and it
    cannot do either if a failure arrives disguised as an empty list.
    """
    if client is None:
        import anthropic

        client = anthropic.Anthropic(api_key=api_key, timeout=timeout)

    out: list = []
    seen: set = set()
    page = client.models.list(limit=_PAGE_SIZE)

    for _ in range(_MAX_PAGES):
        for model in getattr(page, "data", None) or []:
            model_id = str(getattr(model, "id", "") or "")
            # `type` is "model" for real entries; anything else is a shape we
            # do not recognise and should not be putting in a picker.
            if not model_id or getattr(model, "type", "model") != "model":
                continue
            if model_id in seen:
                continue
            seen.add(model_id)
            out.append({
                "id": model_id,
                "name": str(getattr(model, "display_name", "") or "").strip(),
                "created": _created_timestamp(model),
            })

        has_next = getattr(page, "has_next_page", None)
        try:
            if not (callable(has_next) and has_next()):
                break
            page = page.get_next_page()
        except Exception:
            # Pagination is a convenience here, not a requirement -- the first
            # page already holds every model any real account has. Losing the
            # rest is better than losing the whole refresh.
            break

    return out


def _created_timestamp(model) -> float:
    """`created_at` as a sortable number, or 0 when it is missing or odd.

    The SDK hands back a ``datetime``; older or stubbed shapes may give a string
    or a number. This is only ever an ordering signal for models we have no
    metadata for, so an unparseable value costs a position in the list, nothing
    more.
    """
    raw = getattr(model, "created_at", None)
    if raw is None:
        return 0.0
    timestamp = getattr(raw, "timestamp", None)
    if callable(timestamp):
        try:
            return float(timestamp())
        except (ValueError, OSError, OverflowError):
            return 0.0
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 0.0


# ---------------------------------------------------------------------------
# Generation settings (issue #392)
# ---------------------------------------------------------------------------

#: Description cap when the user sets none. On current models thinking is on
#: by default and counts against max_tokens, so the old 1024/2048 left little
#: room once the model had reasoned.
DESCRIBE_MAX_OUTPUT_TOKENS = 4096

#: Parameters dropped and retried without when a model rejects them, with the
#: words that identify each in an error (effort is nested in output_config).
OPTIONAL_PARAMS = {"output_config": ("effort", "output_config"),
                   "thinking": ("thinking",)}

_EFFORT_MAP = {"minimal": "low", "low": "low", "medium": "medium", "high": "high"}

#: The smallest thinking budget the API takes.
_MIN_THINKING_BUDGET = 1024


def thinking_fallbacks(max_tokens: int) -> tuple:
    """Thinking settings to try when a model refuses ``{"type": "adaptive"}``.

    Older models, Claude Haiku 4.5 among them, think only with a token budget,
    so Thinking On came back as "sent again without thinking" and no thinking
    happened (real-service check of the installed build, 11/16/2026). Half the
    output limit goes to thinking, leaving the other half for the answer; the
    API's smallest budget is 1,024, so below a 2,048 limit there's no room for
    both and thinking is dropped as before (a 1,024 budget under a 1,100 limit
    left nothing for the description).
    """
    budget = max_tokens // 2
    if budget < _MIN_THINKING_BUDGET:
        return ()
    return ({"type": "enabled", "budget_tokens": budget},)


def describe_request_params(model: str, opts) -> dict:
    """Messages-API keyword arguments (all but ``messages``) for a description.

    Shared by idt_core's provider and ImageDescriber's. Claude's current API
    takes no sampling settings (temperature/top_p/top_k return a 400), so those
    are dropped with a note. Thinking cannot be switched off on current models
    (``disabled`` is a 400 on the current Claude models); low effort is the
    closest every model accepts, so "thinking off" means effort low.
    """
    from ..generation import THINKING_OFF, THINKING_ON, GenerationOptions, note_dropped

    opts = opts or GenerationOptions()
    params = {"model": model,
              "max_tokens": opts.max_output_tokens or DESCRIBE_MAX_OUTPUT_TOKENS}
    for setting in ("temperature", "top_p", "top_k"):
        if getattr(opts, setting) is not None:
            note_dropped("claude", model, setting,
                         "Claude's API no longer takes sampling settings")
    if opts.repeat_penalty is not None:
        note_dropped("claude", model, "repeat_penalty", "Claude has no such setting")

    effort = _EFFORT_MAP.get(opts.effort) if opts.effort else None
    if opts.thinking == THINKING_ON:
        params["thinking"] = {"type": "adaptive"}
    elif opts.thinking == THINKING_OFF and effort is None:
        effort = "low"
    if effort:
        params["output_config"] = {"effort": effort}
    params.update(_extra_body(opts))
    return params


def response_text(message) -> str:
    """The answer text of a Messages response: its text blocks, joined.

    Not ``content[0].text``: with thinking on -- the default on current models
    -- the first block is a thinking block, which has no ``text``.
    """
    parts = []
    for block in getattr(message, "content", None) or []:
        if getattr(block, "type", "text") == "text" and getattr(block, "text", None):
            parts.append(block.text)
    return "".join(parts)


def empty_answer_error(model: str, stop_reason, max_tokens: int) -> Exception:
    """The error for a response with no description text, by why it stopped.

    Every empty answer is an error: saving the blank would mark the picture
    described. A refusal is about the picture, so it is a DeclinedError.
    """
    from .base import DeclinedError, EmptyAnswerError

    if stop_reason == "refusal":
        return DeclinedError(f"Claude ({model}) declined to describe this picture.")
    if stop_reason == "max_tokens":
        return EmptyAnswerError(
            f"Claude ({model}) used its whole output allowance ({max_tokens} tokens) "
            f"thinking, before writing a description. Raise the output limit or "
            f"lower the effort in the generation settings.")
    return EmptyAnswerError(
        f"Claude ({model}) returned no description (stop reason: {stop_reason or 'none'}).")


def _extra_body(opts) -> dict:
    """Unknown settings go in the request body, not as SDK keyword arguments.

    ``create()`` has fixed keyword arguments, so an unknown one -- a typo, or
    an Ollama option copied into this provider's section -- is a TypeError
    that fails every image. In the body, the API answers with a 400 naming
    the key, which send_with_fallback can act on.
    """
    extra = dict(getattr(opts, "extra", None) or {})
    return {"extra_body": extra} if extra else {}


class ClaudeProvider(BaseProvider):
    def __init__(self, model: str = DEFAULT_MODEL, api_key: Optional[str] = None,
                 options=None):
        try:
            import anthropic
        except ImportError:
            raise ImportError(
                "anthropic package is required for Claude: pip install anthropic"
            )
        self._model = model
        #: GenerationOptions; None means automatic.
        self._options = options
        # No key given: the shared lookup (environment, then the credential store
        # Configure saves to, then the config file). Leaving it to the SDK read
        # only ANTHROPIC_API_KEY, so `idt describe` failed with "Missing
        # credentials" for a key saved in Configure (real-service check, 11/16/2026).
        if not api_key:
            from ..keys import resolve_api_key
            api_key = resolve_api_key("claude")
        self._client = __import__("anthropic").Anthropic(api_key=api_key)

    @property
    def provider_name(self) -> str:
        return "anthropic"

    @property
    def model_name(self) -> str:
        return self._model

    def describe(self, image_bytes: bytes, mime_type: str, prompt: str) -> DescriptionResult:
        from ..generation import send_with_fallback, with_extra_body

        # Claude rejects images over 5 MB; a phone photo often is. Same limits
        # Claude Code uses.
        image_bytes, mime_type = fit_image(image_bytes, mime_type)
        b64 = base64.standard_b64encode(image_bytes).decode("ascii")
        params = describe_request_params(self._model, self._options)
        params["messages"] = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": mime_type,
                            "data": b64,
                        },
                    },
                    {"type": "text", "text": prompt},
                ],
            }
        ]
        message = send_with_fallback(self._client.messages.create, params,
                                     with_extra_body(OPTIONAL_PARAMS, params),
                                     "claude", self._model,
                                     fallback_values={"thinking":
                                                      thinking_fallbacks(params["max_tokens"])})
        text = response_text(message)
        stop_reason = getattr(message, "stop_reason", None)
        truncated = stop_reason == "max_tokens"
        if not text.strip():
            raise empty_answer_error(self._model, stop_reason, params["max_tokens"])
        return DescriptionResult(
            text=text,
            model=self._model,
            provider="anthropic",
            input_tokens=message.usage.input_tokens,
            output_tokens=message.usage.output_tokens,
            truncated=truncated,
        )
