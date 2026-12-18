"""One place to resolve an API key, over app-kit's shared key code.

The lookup and the system store are app-kit's ``theideaplace_appkit.ai.keys``
and ``ai.secrets`` (TheIdeaPlace/app-kit#51), shared with The Chat Place.
This module keeps IDT's own places and IDT's API, so its callers don't change.

Resolution order, first hit wins:

1. Environment variable: ``ANTHROPIC_API_KEY``, ``OPENAI_API_KEY``,
   ``OLLAMA_API_KEY``
2. The system's credential store, which is where :func:`set_api_key` writes:
   Windows Credential Manager, the macOS Keychain, or the Secret Service on
   Linux (through ``secret-tool``, when it's installed)
3. ``image_describer_config.json`` -> ``api_keys`` (what the GUI's
   Tools -> Configure Settings used to write), matched case-insensitively
4. Legacy plain-text files: ``claude.txt``, ``anthropic.txt``,
   ``openai_api_key.txt``, ``openai.txt``, searched in the working directory
   and next to a frozen executable

Providers needing no key (Ollama, MLX) return None, and that is not an error.

Saved keys stay where they are. IDT has always kept each key under the name
"Image Description Toolkit" and the provider's IDT name ("claude", "openai",
"ollama.com"): on Windows the credential target "Image Description
Toolkit/claude" with user name "idt", on a Mac the Keychain service "Image
Description Toolkit" with that account. On Windows and Linux app-kit's
``SecretStore`` reads and writes exactly those, so nothing has to be moved or
entered again. On a Mac IDT keeps using the ``security`` tool, so its
Keychain items keep trusting that tool and no IDT program is asked for
permission (see :class:`_MacSecurityToolStore`). What changed there is that a
key is saved through ``security -i`` on standard input, no longer
``security add-generic-password -w <key>``, which put it on a command line.

Nothing here logs or prints a key, or any prefix of one.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import List, Optional

from theideaplace_appkit.ai import keys as _shared_keys
from theideaplace_appkit.ai import secrets as _secrets

__all__ = [
    "resolve_api_key",
    "requires_api_key",
    "missing_key_message",
    "set_api_key",
    "store_api_key",
    "delete_api_key",
    "key_source",
    "credential_store_name",
    "ENV_VARS",
]

#: Canonical provider name -> environment variable.
#: "ollama.com" is not a chat provider: it is the hosted web-search API used
#: by the chat tools, kept distinct from "ollama" (which needs no key at all).
ENV_VARS = {
    "claude": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "ollama.com": "OLLAMA_API_KEY",
}

#: Canonical provider name -> legacy plain-text filenames, in priority order.
_LEGACY_FILES = {
    "claude": ("claude.txt", "anthropic.txt"),
    "openai": ("openai_api_key.txt", "openai.txt"),
}

#: Spellings that have appeared as keys in image_describer_config.json.
_CONFIG_ALIASES = {
    "claude": ("claude", "anthropic", "Claude", "Anthropic", "ANTHROPIC"),
    "openai": ("openai", "OpenAI", "OPENAI", "open_ai"),
    "ollama.com": ("ollama.com", "ollama_com", "ollama cloud", "ollama_cloud"),
}

#: The name every saved key is kept under: the start of each Windows target,
#: the Keychain service and the Secret Service ``service`` attribute. Tests
#: point this at a scratch name so they never touch a real stored key.
_CRED_SERVICE = "Image Description Toolkit"

#: The user name IDT has always written its Windows credentials with.
_CRED_USER = "idt"


def _canonical(provider: str) -> str:
    try:
        from .providers.registry import capabilities_for

        name = capabilities_for(provider).provider
        if name != "unknown":
            return name
    except ImportError:  # pragma: no cover
        pass
    return (provider or "").strip().lower()


def requires_api_key(provider: str) -> bool:
    """True if this provider cannot work without a key."""
    try:
        from .providers.registry import capabilities_for

        return capabilities_for(provider).requires_api_key
    except ImportError:  # pragma: no cover
        return _canonical(provider) in ENV_VARS


# ---------------------------------------------------------------------------
# The system's credential store
# ---------------------------------------------------------------------------

#: What a key may hold to go through ``security -i``: printable ASCII with no
#: spaces, quotes or backslashes. Every Anthropic, OpenAI and Ollama key fits.
_SECURITY_SAFE = re.compile(r"[!#-\[\]-~]{1,1000}")


class _MacSecurityToolStore:
    """The macOS Keychain through the ``security`` tool, as IDT has always
    used it, with app-kit's ``SecretStore`` interface (load, save, delete).

    Why not app-kit's Security-framework store: a Keychain item trusts the
    program that created it. IDT's items were created by ``/usr/bin/security``,
    so every IDT program (idt, ImageDescriber, IDT Chat) reads them through
    that tool without a prompt. Read through the framework, each item would
    ask each program for permission, once per key, on the UI thread, and an
    item the framework creates would ask the other two programs and older
    versions of IDT. Through ``security``, keys saved before and after this
    change behave the same, with no prompts.

    The key never goes on a command line: ``save`` sends the
    ``add-generic-password`` command to ``security -i`` on standard input,
    and ``load`` reads it from standard output.
    """

    _TIMEOUT = 15

    def __init__(self, service: str):
        self.service = service

    def _run(self, args, stdin: Optional[str] = None):
        import subprocess

        return subprocess.run(["security", *args], input=stdin, capture_output=True,
                              text=True, timeout=self._TIMEOUT)

    def load(self, name: str) -> Optional[str]:
        try:
            done = self._run(["find-generic-password", "-s", self.service, "-a", name, "-w"])
        except Exception:  # noqa: BLE001 - an unreadable store reads as nothing kept
            return None
        if done.returncode != 0:
            return None
        return done.stdout.strip() or None

    def save(self, name: str, value: str) -> None:
        if not _SECURITY_SAFE.fullmatch(value or "") or not _SECURITY_SAFE.fullmatch(name):
            raise ValueError("That key has characters the Keychain tool can't take.")
        if '"' in self.service or "\\" in self.service:
            raise ValueError("The Keychain service name can't hold quotes.")
        # -U updates an existing item instead of failing on it.
        command = (f'add-generic-password -U -s "{self.service}" -a "{name}" '
                   f'-w "{value}"\n')
        try:
            self._run(["-i"], stdin=command)
        except Exception as exc:  # noqa: BLE001
            raise _secrets.SecretStoreError(
                f"The Keychain tool didn't run: {type(exc).__name__}") from None
        # security -i doesn't reliably report a failed command in its exit
        # code, so the save counts only if the key reads back.
        if self.load(name) != value:
            raise _secrets.SecretStoreError("The Keychain didn't keep the key.")

    def delete(self, name: str) -> bool:
        try:
            done = self._run(["delete-generic-password", "-s", self.service, "-a", name])
        except Exception as exc:  # noqa: BLE001
            raise _secrets.SecretStoreError(
                f"The Keychain tool didn't run: {type(exc).__name__}") from None
        return done.returncode == 0


#: Whether the Secret Service answered (None: not asked yet). True is kept for
#: the process; False only for ``_NO_SERVICE_RECHECK`` seconds, so a keyring
#: that starts after IDT, or a check that timed out, is found again rather
#: than sending every key to the config file until the next launch.
_secret_service_state: Optional[bool] = None
_secret_service_checked_at = 0.0
_NO_SERVICE_RECHECK = 60.0


def _secret_service_running() -> bool:
    """Whether Linux's Secret Service answers, not just whether ``secret-tool``
    is installed. With the tool but no service (WSL, an SSH session, a desktop
    without a keyring daemon) every save would fail and no key could be kept
    anywhere; treated as no store, keys go to the config file as before.

    One ``secret-tool search`` for an entry nobody has, without ``--unlock``,
    so a locked keyring answers without a prompt. Nothing found is a clean
    exit with no message; a missing service is a D-Bus error on standard
    error. Up to five seconds the first time, then cached (see above)."""
    global _secret_service_state, _secret_service_checked_at
    import time

    stale = (_secret_service_state is False
             and time.monotonic() - _secret_service_checked_at > _NO_SERVICE_RECHECK)
    if _secret_service_state is None or stale:
        _secret_service_checked_at = time.monotonic()
        try:
            done = _secrets._secret_tool(
                ["search", "service", _CRED_SERVICE, "account", "idt-service-check"],
                timeout=5)
            _secret_service_state = (done.returncode == 0
                                     or not (done.stderr or b"").strip())
        except Exception:  # noqa: BLE001 - didn't run or timed out: no service
            _secret_service_state = False
    return _secret_service_state


def _store():
    """IDT's store, or None when this computer has none (Linux without
    ``secret-tool`` or a running Secret Service): app-kit's ``SecretStore`` on
    Windows and Linux, the ``security`` tool on a Mac (see
    :class:`_MacSecurityToolStore`). Built on each call: it holds no state
    beyond its names, and tests change ``_CRED_SERVICE``."""
    try:
        if sys.platform == "darwin":
            return _MacSecurityToolStore(_CRED_SERVICE)
        store = _secrets.SecretStore(_CRED_SERVICE, user_name=_CRED_USER)
        if not store.available():
            return None
        if sys.platform != "win32" and not _secret_service_running():
            return None
        return store
    except Exception:  # noqa: BLE001 - a store that can't be set up is no store
        return None


class _PresenceOnly:
    """A store that says whether a key is there without reading it, for
    :func:`key_source`. On Linux reading a locked keyring raises an unlock
    prompt and waits up to two minutes, on the UI thread of a settings
    window; ``has`` never prompts and gives up after five seconds."""

    def __init__(self, store):
        self._store = store

    def load(self, name: str) -> Optional[str]:
        has = getattr(self._store, "has", None)
        if has is None:
            # A store with no way to check: reading is the only answer, and a
            # missing method mustn't read as "no key".
            return self._store.load(name)
        return "kept" if has(name) else None


def credential_store_name() -> str:
    """Human name of the system's store, for "Keys are saved to ...", or ""
    when this computer has none."""
    if _store() is None:
        return ""
    name = _secrets.store_name()
    return "the Secret Service" if name == "Secret Service" else name


# ---------------------------------------------------------------------------
# IDT's own places: the config file and the old key files
# ---------------------------------------------------------------------------

def _search_dirs() -> List[Path]:
    dirs = [Path.cwd()]
    if getattr(sys, "frozen", False):
        dirs.append(Path(sys.executable).parent)
    return dirs


def _from_config(name: str) -> Optional[str]:
    try:
        from .config_loader import load_json_config

        loaded = load_json_config("image_describer_config.json")
    except Exception:
        return None

    # idt_core.config_loader returns (config, path, source); the older
    # scripts/ loader returns just the dict. Accept both -- assuming the dict
    # shape made every config-file-only key crash resolution with
    # "'tuple' object has no attribute 'get'".
    config = loaded[0] if isinstance(loaded, tuple) else loaded
    if not isinstance(config, dict):
        return None

    keys = config.get("api_keys") or {}
    if not isinstance(keys, dict):
        return None

    for alias in _CONFIG_ALIASES.get(name, (name,)):
        value = keys.get(alias)
        if isinstance(value, str) and value.strip():
            return value.strip()

    # Last resort: case-insensitive scan, so an unanticipated capitalisation
    # does not silently behave as "no key configured".
    lowered = {str(k).lower(): v for k, v in keys.items()}
    for alias in _CONFIG_ALIASES.get(name, (name,)):
        value = lowered.get(alias.lower())
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _from_legacy_file(name: str) -> Optional[str]:
    for directory in _search_dirs():
        for filename in _LEGACY_FILES.get(name, ()):
            path = directory / filename
            try:
                if path.is_file():
                    # utf-8-sig: a key file saved by PowerShell 5 starts with a
                    # byte-order mark, which strip() keeps, and the API refuses.
                    value = path.read_text(encoding="utf-8-sig").strip()
                    if value:
                        return value
            except OSError:
                continue
    return None


def _idt_name(shared_name: str) -> str:
    """app-kit's provider name ("anthropic") -> IDT's ("claude")."""
    return _shared_keys.STORE_ENTRIES.get(shared_name, shared_name)


#: The places after the store, as app-kit's ``extra_sources``: each is called
#: with app-kit's provider name and labelled the way ``key_source`` reports it.
_EXTRA_SOURCES = (
    ("config file", lambda shared: _from_config(_idt_name(shared))),
    ("legacy file", lambda shared: _from_legacy_file(_idt_name(shared))),
)


def resolve_api_key(provider: str) -> Optional[str]:
    """Return the API key for ``provider``, or None if there is none to find.

    None is the correct answer for Ollama and MLX. For providers that do need a
    key, None means the caller should fail with :func:`missing_key_message`
    rather than letting the SDK raise something less actionable.
    """
    name = _canonical(provider)
    if name not in ENV_VARS:
        return None
    return _shared_keys.resolve_api_key(name, _store(), _EXTRA_SOURCES)


def key_source(provider: str) -> Optional[str]:
    """Where the resolved key comes from, for settings UIs.

    One of "environment", "credential store", "config file", "legacy file",
    or None when no key is found. Asks app-kit with the same sources, in the
    same order, as :func:`resolve_api_key`. One difference, on Linux: the
    store is only asked whether the key is there (:class:`_PresenceOnly`),
    so a locked keyring doesn't hold up the settings window with an unlock
    prompt. So with a locked keyring whose prompt is then dismissed, this
    says "credential store" while resolution, which has to read the key,
    goes on to the config file or finds none.
    """
    name = _canonical(provider)
    if name not in ENV_VARS:
        return None
    store = _store()
    if store is not None and sys.platform not in ("win32", "darwin"):
        store = _PresenceOnly(store)
    return _shared_keys.key_source(name, store, _EXTRA_SOURCES)


def clean_key(value) -> str:
    """The key as typed or pasted, with every space and line break taken out.
    No provider's key holds one, and one pasted inside a key (a wrapped line)
    made the Mac's Keychain tool refuse it, reported as the Keychain's fault."""
    return "".join((value or "").split())


# ---------------------------------------------------------------------------
# Saving and forgetting
# ---------------------------------------------------------------------------

def set_api_key(provider: str, value: str) -> bool:
    """Store ``value`` in the system's credential store under ``provider``.

    Returns False when this computer has no store or the write failed --
    callers decide whether to fall back to the config file. Never logs the
    value.
    """
    name = _canonical(provider)
    value = clean_key(value)
    if name not in ENV_VARS or not value:
        return False
    store = _store()
    if store is None:
        return False
    try:
        _shared_keys.save_api_key(store, name, value)
        return True
    except Exception:  # noqa: BLE001 - SecretStoreError's text never holds the key
        return False


def delete_api_key(provider: str) -> bool:
    """Remove ``provider``'s key from the system's credential store. True if
    one was there and is gone."""
    name = _canonical(provider)
    if name not in ENV_VARS:
        return False
    store = _store()
    if store is None:
        return False
    try:
        return bool(_shared_keys.delete_api_key(store, name))
    except Exception:  # noqa: BLE001
        return False


def store_api_key(provider: str, value: str) -> str:
    """Store a key preferring the system's store, falling back to the config file.

    Returns where the key landed -- ``"credential store"`` or ``"config
    file"`` -- or ``""`` when it wasn't saved. The fallback exists only for
    computers with no store (Linux without ``secret-tool``): a settings
    dialog that can only refuse to save is worse than the plaintext config
    the app has always supported. When there is a store and it refuses the
    key (a locked keyring, a full Credential Manager), nothing is written:
    a plaintext copy would sit outranked by the old key in the store, and
    the person would be told it was saved.
    """
    name = _canonical(provider)
    value = clean_key(value)
    if not name or not value:
        return ""

    if credential_store_name():
        return "credential store" if set_api_key(name, value) else ""

    try:
        import json

        from .config_loader import writable_config_path

        # The user's own file, as saved -- not load_json_config's result, which
        # has the shipped defaults filled in (writing that back would freeze
        # them) and may come from {app}\scripts, which an upgrade replaces. A
        # file holding only api_keys is fine: the rest is filled in on read.
        path = writable_config_path("image_describer_config.json")
        try:
            config = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            config = {}
        if not isinstance(config, dict):
            config = {}
        keys = config.get("api_keys")
        if not isinstance(keys, dict):
            keys = config["api_keys"] = {}
        keys[name] = value
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config, indent=2), encoding="utf-8")
        return "config file"
    except Exception:
        return ""


def missing_key_message(provider: str) -> str:
    """An error message that names the variable to set."""
    name = _canonical(provider)
    var = ENV_VARS.get(name, "the provider's API key")
    where = ("ImageDescriber, Preferences, API Keys" if sys.platform == "darwin"
             else "Tools, Configure Settings, API Keys")
    return (
        f"No API key found for {provider}. Set the {var} environment variable, "
        f"or add it in ImageDescriber under {where}."
    )
