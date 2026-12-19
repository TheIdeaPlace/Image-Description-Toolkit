"""
Provider capability registry — the single source of truth for what each
provider can do.

This replaces ``models/provider_configs.py``, which was deleted in commit
16e089b when the legacy ``models/`` tree was removed.  Its loss was silent:
callers imported it inside a ``try/except ImportError`` and fell back to stubs
that reported "no capabilities", which is why the chat window's Attach Files
button disappeared on every provider.

Capabilities come in two flavours:

* **Provider-level** — streaming, system-prompt support, attachment MIME types,
  whether an API key is needed.  Answered by :func:`capabilities_for`.
* **Model-level** — context window and max output tokens.  These vary per model,
  so they are read from the per-provider ``*_MODEL_METADATA`` dicts by
  :func:`model_limits`.  **Unknown values are returned as ``None``, never as a
  guess** — callers decide their own fallback.

Provider names are matched case-insensitively, so ``"claude"``, ``"Claude"``
and ``"CLAUDE"`` all resolve to the same entry.  The GUI lowercases provider
names (``ChatDialog.get_selections``) while the old config keyed them by
display name; case-insensitivity is what made that work, so it is preserved.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

__all__ = [
    "ProviderCapabilities",
    "TEXT_ATTACHMENT_MIME_TYPES",
    "is_text_media_type",
    "capabilities_for",
    "display_name",
    "stored_name",
    "list_providers",
    "PICKER_PROVIDERS",
    "picker_label",
    "picker_key",
    "can_chat",
    "chat_providers",
    "supports_attachments",
    "supported_attachments",
    "attachment_wildcard",
    "accepted_extensions",
    "model_limits",
]

#: THE text-attachment table: extension → media type. Everything else about
#: text attachments derives from this one dict — the MIME tuple below, the
#: file-dialog wildcard globs, and the extension map in chat/attachments.py —
#: so adding a new text extension is a one-line change here, not three
#: parallel edits held together by a comment.
#:
#: These files are inlined into the message text by the chat formatters
#: rather than uploaded, which is why every provider can accept them:
#: the provider never sees a file, just a longer prompt.
TEXT_EXTENSION_MIME_TYPES: Dict[str, str] = {
    ".txt": "text/plain",
    ".log": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".html": "text/html",
    ".htm": "text/html",
    ".css": "text/css",
    ".js": "text/javascript",
    ".py": "text/x-python",
    ".json": "application/json",
    ".xml": "application/xml",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
}

#: Derived: the media types providers declare. ``application/*`` entries are
#: structured text (JSON and friends) that would not match a ``text/`` prefix.
TEXT_ATTACHMENT_MIME_TYPES: Tuple[str, ...] = tuple(
    dict.fromkeys(TEXT_EXTENSION_MIME_TYPES.values())
)


def is_text_media_type(media_type: str) -> bool:
    """True for media types the chat formatters inline as text."""
    return media_type.startswith("text/") or media_type in TEXT_ATTACHMENT_MIME_TYPES


#: ~1 MB of UTF-8 is roughly 250k estimated tokens — already beyond most
#: context windows. Anything larger is a mistake worth telling the user about
#: at attach time instead of as an API error mid-conversation.
DEFAULT_MAX_TEXT_BYTES = 1024 * 1024


@dataclass(frozen=True)
class ProviderCapabilities:
    """What a provider supports, independent of which model is selected."""

    provider: str
    #: Name shown to people. ``provider.title()`` got most of these right by
    #: accident and "claude-code" wrong ("Claude-Code").
    display_name: str = ""
    streaming: bool = False
    system_prompt: bool = False
    requires_api_key: bool = False
    is_local: bool = False
    attachment_mime_types: Tuple[str, ...] = ()
    #: Published per-file upload limits, in bytes. ``None`` means "no limit
    #: documented", not "unlimited" -- callers should let the API report the
    #: error rather than inventing a threshold.
    max_image_bytes: Optional[int] = None
    max_document_bytes: Optional[int] = None
    #: Whether its chat scales every picture to fit the API's limits before
    #: sending it (Claude: encoding.encode_attachment_claude -> fit_image).
    #: Then a picture's file size is no reason to refuse it at attach time;
    #: it only has to be a picture that can be read.
    fits_images: bool = False
    #: Text attachments are inlined into the prompt by our own formatters, so
    #: unlike the limits above this one is our choice, not the API's. It keeps
    #: a stray multi-megabyte log from producing a prompt no model can take.
    max_text_bytes: Optional[int] = DEFAULT_MAX_TEXT_BYTES
    #: Whether it can hold a conversation. False for a provider that only describes images
    #: (Windows AI takes a picture and returns a description; it takes no prompt and can't
    #: answer a question). Chat surfaces offer only providers with this set: see
    #: :func:`chat_providers`.
    chat: bool = True
    #: Whether a prompt shapes its descriptions. False for Windows AI, whose model takes none:
    #: its runs record the prompt as "none", and anything that is only a prompt (a follow-up
    #: question, a rename, testing a prompt) can't use it.
    uses_prompt: bool = True

    def size_limit_for(self, media_type: str) -> Optional[int]:
        """Upload limit for a MIME type, or None if none is documented."""
        if media_type.startswith("image/"):
            return self.max_image_bytes
        if is_text_media_type(media_type):
            return self.max_text_bytes
        return self.max_document_bytes

    def accepts(self, media_type: str) -> bool:
        return media_type in self.attachment_mime_types

    @property
    def supports_attachments(self) -> bool:
        return bool(self.attachment_mime_types)

    @property
    def supports_images(self) -> bool:
        return any(m.startswith("image/") for m in self.attachment_mime_types)

    @property
    def supports_text(self) -> bool:
        """Accepts text-shaped files (inlined into the prompt at send time)."""
        return any(is_text_media_type(m) for m in self.attachment_mime_types)

    @property
    def supports_documents(self) -> bool:
        """Accepts document *uploads* (e.g. PDF) — text files don't count,
        they are inlined rather than uploaded."""
        return any(
            not m.startswith("image/") and not is_text_media_type(m)
            for m in self.attachment_mime_types
        )


_IMAGE_MIMES: Tuple[str, ...] = (
    "image/jpeg",
    "image/png",
    "image/gif",
    "image/webp",
)

# Attachment lists carried over verbatim from the deleted provider_configs.py
# so this is a restoration, not a redesign.  Entries for providers that no
# longer exist (HuggingFace/Florence-2, Object Detection, Grounding DINO,
# Copilot+ PC, Enhanced Ollama) were dropped — those subsystems were removed
# in commits 3026be1 and 16e089b.
_REGISTRY: Dict[str, ProviderCapabilities] = {
    "ollama": ProviderCapabilities(
        provider="ollama",
        display_name="Ollama",
        streaming=True,
        system_prompt=True,
        requires_api_key=False,
        is_local=True,
        attachment_mime_types=_IMAGE_MIMES + TEXT_ATTACHMENT_MIME_TYPES,
    ),
    "ollama cloud": ProviderCapabilities(
        provider="ollama cloud",
        display_name="Ollama Cloud",
        streaming=True,
        system_prompt=True,
        # Authenticates via Ollama Cloud login rather than an API key field.
        requires_api_key=False,
        is_local=False,
        # Empty in the original config, annotated "no vision support".
        # Preserved rather than re-derived; revisit with a capability probe.
        attachment_mime_types=(),
    ),
    "openai": ProviderCapabilities(
        provider="openai",
        display_name="OpenAI",
        streaming=True,
        system_prompt=True,
        requires_api_key=True,
        is_local=False,
        # PDFs go up as `file` content parts in the chat completions API.
        attachment_mime_types=_IMAGE_MIMES
        + ("application/pdf",)
        + TEXT_ATTACHMENT_MIME_TYPES,
        # OpenAI's documented cap is 32 MB of file content per request.
        max_document_bytes=32 * 1024 * 1024,
    ),
    "claude": ProviderCapabilities(
        provider="claude",
        display_name="Claude",
        streaming=True,
        system_prompt=True,
        requires_api_key=True,
        is_local=False,
        # Claude accepts PDFs as native document blocks.
        attachment_mime_types=_IMAGE_MIMES
        + ("application/pdf",)
        + TEXT_ATTACHMENT_MIME_TYPES,
        # Anthropic's published per-file limits. Pictures over the image
        # limit are scaled to fit when sent (fits_images).
        max_image_bytes=5 * 1024 * 1024,
        max_document_bytes=32 * 1024 * 1024,
        fits_images=True,
    ),
    "claude-code": ProviderCapabilities(
        provider="claude-code",
        display_name="Claude Code",
        streaming=True,
        system_prompt=True,
        # Runs on the user's Claude subscription through the `claude` CLI;
        # signing in there replaces an API key.
        requires_api_key=False,
        is_local=False,
        # PDFs are left out until verified through the CLI's stream-json input.
        attachment_mime_types=_IMAGE_MIMES + TEXT_ATTACHMENT_MIME_TYPES,
        max_image_bytes=5 * 1024 * 1024,
        fits_images=True,
    ),
    "codex": ProviderCapabilities(
        provider="codex",
        display_name="Codex",
        # `codex exec --json` hands back the answer whole, in one agent_message
        # event; there are no text deltas (measured with Codex 0.172).
        streaming=False,
        # The instructions file replaces Codex's own instructions.
        system_prompt=True,
        # Runs on the user's ChatGPT subscription through the `codex` CLI;
        # signing in there replaces an API key.
        requires_api_key=False,
        is_local=False,
        # Pictures go to `codex exec --image`. Pictures over 5 MB are scaled
        # down first, as for Claude.
        attachment_mime_types=_IMAGE_MIMES,
        fits_images=True,
        # Describes pictures only for now: no chat (no deltas to stream, and
        # `--image` puts every picture ahead of the prompt, so a transcript's
        # pictures would lose their place).
        chat=False,
    ),
    "apple": ProviderCapabilities(
        provider="apple",
        display_name="Apple Intelligence",
        streaming=True,
        system_prompt=True,
        # Runs on the machine's own Neural Engine: no account, no key, no cost.
        requires_api_key=False,
        is_local=True,
        # Images and text only. PDFs are left out because the on-device model
        # takes no document uploads -- one would fail the turn, not degrade.
        attachment_mime_types=_IMAGE_MIMES + TEXT_ATTACHMENT_MIME_TYPES,
    ),
    "mlx": ProviderCapabilities(
        provider="mlx",
        display_name="MLX",
        # MLX generates in one shot; the chat engine adapts it by yielding a
        # single delta so consumers cannot tell the difference.
        streaming=False,
        # Depends on the individual model's chat template. True for every
        # model currently in MLXProvider.KNOWN_MODELS.
        system_prompt=True,
        requires_api_key=False,
        is_local=True,
        attachment_mime_types=_IMAGE_MIMES,
    ),
    "windows-ai": ProviderCapabilities(
        provider="windows-ai",
        display_name="Windows AI",
        # Windows' own model on a Copilot+ PC's NPU: no account, no key, no cost.
        requires_api_key=False,
        is_local=True,
        # Describes pictures only: no prompt, no conversation, so no chat and no attachments.
        chat=False,
        uses_prompt=False,
    ),
}

# Aliases for names the GUI and config files use for the same provider.
_ALIASES: Dict[str, str] = {
    "anthropic": "claude",
    "apple intelligence": "apple",
    "apple_intelligence": "apple",
    "foundation models": "apple",
    "claude code": "claude-code",
    "claude_code": "claude-code",
    "claudecode": "claude-code",
    "codex cli": "codex",
    "openai codex": "codex",
    "ollama_cloud": "ollama cloud",
    "ollamacloud": "ollama cloud",
    "open ai": "openai",
    "windows ai": "windows-ai",
    "windows_ai": "windows-ai",
    "windowsai": "windows-ai",
}

_UNKNOWN = ProviderCapabilities(provider="unknown")


def _canonical(provider_name: str) -> str:
    key = (provider_name or "").strip().lower()
    return _ALIASES.get(key, key)


def capabilities_for(provider_name: str) -> ProviderCapabilities:
    """Return capabilities for ``provider_name``.

    Unknown providers get a conservative all-False record rather than raising,
    so a new or misspelled provider degrades to "no extras" instead of
    crashing a GUI event handler (where wx would swallow the traceback).
    """
    return _REGISTRY.get(_canonical(provider_name), _UNKNOWN)


def display_name(provider_name: str) -> str:
    """Human-readable provider name: "claude-code" -> "Claude Code".

    Unknown names fall back to title case, which is what every caller did
    before this existed.
    """
    caps = capabilities_for(provider_name)
    return caps.display_name or (provider_name or "").strip().title()


def stored_name(provider_name: str) -> str:
    """The one name a provider is recorded and exported under: the registry's
    ("anthropic" -> "claude"), so the command line and ImageDescriber agree
    (#464). An unregistered name comes back as it was, trimmed."""
    caps = capabilities_for(provider_name)
    return caps.provider if caps is not _UNKNOWN else (provider_name or "").strip()


#: How a provider is written where a person types it (``--provider``). Keys are
#: lowercase, which reads fine for "claude-code" but not "windows-ai": a screen
#: reader says the lowercase "ai" as a word. Every spelling is accepted on the way
#: in -- lookups ignore case -- so this only changes what is shown.
_TYPED_NAMES: Dict[str, str] = {"windows-ai": "Windows-AI"}


def typed_name(provider_name: str) -> str:
    """The provider as someone would type it: "windows-ai" -> "Windows-AI".

    Unregistered names, and providers without a typed form of their own, come
    back unchanged.
    """
    return _TYPED_NAMES.get(_canonical(provider_name), provider_name)


#: Provider order in the GUI pickers, and the name each picker shows (#578).
#: The same company's providers sit together, and each says what it bills: an
#: API key, or the user's ChatGPT or Claude plan through that company's own
#: command-line app. Display only: saved settings, workspaces, reports and the
#: command line keep the keys. Ollama first because it is the free local
#: option the docs tell people to start with.
PICKER_PROVIDERS: Tuple[Tuple[str, str], ...] = (
    ("ollama", "Ollama"),
    ("openai", "OpenAI (API key)"),
    ("codex", "OpenAI (ChatGPT plan, via Codex)"),
    ("claude", "Claude (API key)"),
    ("claude-code", "Claude (Claude plan, via Claude Code)"),
    ("apple", "Apple Intelligence"),
    ("windows-ai", "Windows AI"),
    ("mlx", "MLX"),
)


def picker_label(provider_name: str) -> str:
    """What a provider picker shows for a provider: "codex" -> "OpenAI (ChatGPT
    plan, via Codex)". A provider no picker lists gets its display name."""
    canonical = _canonical(provider_name)
    for key, label in PICKER_PROVIDERS:
        if key == canonical:
            return label
    return display_name(provider_name)


def picker_key(value: str) -> str:
    """The provider key for a picker label, or for a key or alias as typed:
    "Claude (Claude plan, via Claude Code)" -> "claude-code". Anything else
    comes back canonicalised (lowercase, aliases resolved)."""
    text = (value or "").strip()
    for key, label in PICKER_PROVIDERS:
        if text == label:
            return key
    return _canonical(text)


def list_providers() -> List[str]:
    """Canonical names of every registered provider."""
    return sorted(_REGISTRY)


#: Providers `idt describe` can run, by canonical name. The rest (MLX, Ollama Cloud) run
#: only in ImageDescriber. The command line's own keys are in cli/main.py's
#: _PROVIDER_CHOICES, where Claude is "anthropic".
COMMAND_LINE_PROVIDERS = ("apple", "claude", "claude-code", "codex", "ollama", "openai",
                          "windows-ai")


def runs_on_command_line(provider_name: str) -> bool:
    """True if `idt describe` can run this provider."""
    return capabilities_for(provider_name).provider in COMMAND_LINE_PROVIDERS


def can_chat(provider_name: str) -> bool:
    """True if the provider can hold a conversation. Unknown names are given the benefit of the
    doubt, as :func:`capabilities_for` gives them an all-default record."""
    return capabilities_for(provider_name).chat


def uses_prompt(provider_name: str) -> bool:
    """True if a prompt shapes the provider's descriptions. Unknown names are given the benefit
    of the doubt, as :func:`capabilities_for` gives them an all-default record."""
    return capabilities_for(provider_name).uses_prompt


def chat_providers() -> List[str]:
    """Canonical names of the providers that can chat: what a chat surface should offer."""
    return [name for name in list_providers() if _REGISTRY[name].chat]


def supported_attachments(provider_name: str) -> List[str]:
    """MIME types this provider accepts as chat attachments."""
    return list(capabilities_for(provider_name).attachment_mime_types)


def supports_attachments(provider_name: str) -> bool:
    """True if this provider accepts any file attachments in chat."""
    return capabilities_for(provider_name).supports_attachments


def _text_mime_globs() -> Dict[str, str]:
    """MIME → "*.ext;*.ext" derived from TEXT_EXTENSION_MIME_TYPES."""
    groups: Dict[str, List[str]] = {}
    for extension, mime in TEXT_EXTENSION_MIME_TYPES.items():
        groups.setdefault(mime, []).append(f"*{extension}")
    return {mime: ";".join(globs) for mime, globs in groups.items()}


# MIME type -> file extension globs for wx.FileDialog wildcards. Text entries
# derive from TEXT_EXTENSION_MIME_TYPES; only binary kinds are listed here.
_MIME_TO_EXTENSIONS: Dict[str, str] = {
    "image/jpeg": "*.jpg;*.jpeg",
    "image/png": "*.png",
    "image/gif": "*.gif",
    "image/webp": "*.webp",
    "image/bmp": "*.bmp",
    "image/tiff": "*.tif;*.tiff",
    "application/pdf": "*.pdf",
    **_text_mime_globs(),
}


def accepted_extensions(provider_name: str) -> List[str]:
    """File extensions this provider's attachments can have, dots included.

    For error messages: ".jpg, .png, .txt" reads better than the MIME subtype
    soup ("jpeg, plain, x-python") that used to be shown.
    """
    out: List[str] = []
    for mime in supported_attachments(provider_name):
        for glob in _MIME_TO_EXTENSIONS.get(mime, "").split(";"):
            ext = glob.replace("*", "").strip()
            if ext and ext not in out:
                out.append(ext)
    return out


def attachment_wildcard(provider_name: str) -> str:
    """Build a ``wx.FileDialog`` wildcard string for this provider.

    Produces an "All supported" group first, then per-kind groups, then
    all-files.  Falls back to a plain all-files wildcard when the provider
    accepts no attachments.

    Contains no wx import — it only formats the string wx expects.
    """
    mimes = supported_attachments(provider_name)
    if not mimes:
        return "All files (*.*)|*.*"

    image_exts: List[str] = []
    text_exts: List[str] = []
    doc_exts: List[str] = []
    for mime in mimes:
        exts = _MIME_TO_EXTENSIONS.get(mime)
        if not exts:
            continue
        if mime.startswith("image/"):
            image_exts.append(exts)
        elif is_text_media_type(mime):
            text_exts.append(exts)
        else:
            doc_exts.append(exts)

    groups: List[str] = []
    all_exts = ";".join(image_exts + text_exts + doc_exts)
    if all_exts:
        groups.append(f"All supported ({all_exts})|{all_exts}")
    if image_exts:
        joined = ";".join(image_exts)
        groups.append(f"Images ({joined})|{joined}")
    if text_exts:
        joined = ";".join(text_exts)
        groups.append(f"Text files ({joined})|{joined}")
    if doc_exts:
        joined = ";".join(doc_exts)
        groups.append(f"Documents ({joined})|{joined}")
    groups.append("All files (*.*)|*.*")
    return "|".join(groups)


def model_limits(provider_name: str, model: str) -> Tuple[Optional[int], Optional[int]]:
    """Return ``(context_window, max_output_tokens)`` for a specific model.

    Either element is ``None`` when the value is not recorded. Callers must
    supply their own fallback rather than relying on a guess from this module.

    Delegates to :mod:`idt_core.providers.catalog`, which holds the curated
    tables and the live-listing merge in one place.  Two properties of that
    delegation are load-bearing and are asserted in the tests:

    * **Curated metadata wins.**  A live listing contributes which models exist,
      never what their limits are.  If a fetched entry could shadow a recorded
      ``context_window``, the chat token budgeter would silently fall back to a
      flat guess with nothing to notice.
    * **No I/O.**  ``tokens.context_window_for`` calls this on every chat turn,
      so ``catalog.model_entry`` answers from the curated tables alone -- not a
      network call, and not even a ``stat()`` of the model cache.
    """
    try:
        from .catalog import model_entry
    except ImportError:  # pragma: no cover - catalog always ships
        return (None, None)

    entry = model_entry(provider_name, model)
    return (entry.context_window, entry.max_output)
