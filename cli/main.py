#!/usr/bin/env python3
"""
idt — Image Description Toolkit CLI

Usage:
  idt guideme                       Interactive setup wizard (start here)
  idt describe <directory> [options]
  idt download <url> [directory] [options]
  idt status   <directory>
  idt show     <directory|image>
  idt embed    <directory> [options]
  idt export   <directory> [options]
  idt watch    <directory> [options]
  idt combine  <directory> [options]
  idt video    <directory> [options]
  idt models   [--provider NAME]
  idt prompts
  idt config   [--set key=value]
  idt update
  idt --help

Run "idt <command> --help" for command-specific options.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import Optional

# Allow running as "python cli/main.py" during development without installing
_here = Path(__file__).parent.parent
if str(_here) not in sys.path:
    sys.path.insert(0, str(_here))


def _set_console_title(title: str) -> None:
    """Update the Windows console title bar. No-op on non-Windows or on error."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.kernel32.SetConsoleTitleW(title)
    except Exception:
        pass


# ------------------------------------------------------------------ #
# Provider factory                                                     #
# ------------------------------------------------------------------ #

def _resolve_model(provider: str, model: Optional[str],
                   explicit: Optional[str] = None) -> Optional[str]:
    """Deal with a configured default model that belongs to a different provider.

    ``default_model`` is global while ``--provider`` is per-run, so on a machine
    whose default is an Ollama model, ``idt describe --provider apple`` asked
    Apple Intelligence for "moondream" and got an HTTP 400 per image.

    Two providers, two answers, because the certainty differs:

    * **apple** has exactly one model, ``system``. Any other name is wrong with
      no ambiguity, and there is only one thing it could have meant, so it is
      corrected silently.
    * **claude-code** offers three tier aliases but the CLI also takes full
      model ids, and takes new ones as Anthropic ships them. A name we do not
      recognise may still be perfectly valid, so substituting one would risk
      silently running a cheaper model than the user asked for. It warns and
      sends the name through unchanged.

    * **windows-ai** has four fixed models, its description kinds (case is
      ignored: "Brief" is brief). A name passed with --model (``explicit``) that
      isn't one is a mistake worth stopping for, before a whole batch runs as
      something else; one inherited from config or the workspace belonged to
      another provider, so it quietly becomes the default kind, as for apple.
      The reverse holds too: a kind inherited by another provider is dropped,
      so that provider uses its own default rather than ask for "accessible".

    Everything else is left alone: a wrong-looking model name elsewhere might
    simply be one this build has not heard of.
    """
    from idt_core.providers.windows_ai import DEFAULT_MODEL as _KIND, WINDOWS_AI_MODELS

    if provider == "windows-ai":
        kind = (model or "").strip().lower()
        if kind in WINDOWS_AI_MODELS:
            return kind
        if explicit:
            print(f"Error: Windows AI has no model {explicit!r}. Its models are the kinds of "
                  f"description: {', '.join(WINDOWS_AI_MODELS)}.", file=sys.stderr)
            sys.exit(2)
        return _KIND

    if provider == "apple":
        from idt_core.providers.apple import APPLE_MODELS, DEFAULT_MODEL

        if model not in APPLE_MODELS:
            return DEFAULT_MODEL

    if model and not explicit and model.strip().lower() in WINDOWS_AI_MODELS:
        # Inherited from a Windows AI run (a workspace's saved model): a kind, not a model.
        return None

    if provider == "claude-code" and model:
        from idt_core.providers.claude_code import CLAUDE_CODE_MODELS

        if model not in CLAUDE_CODE_MODELS:
            # Once, before the run, rather than as a wall of identical failures
            # afterwards: without this the CLI refuses every image with a
            # message about model catalogs and `behavesAs` rows, which says
            # nothing about the actual mistake.
            print(
                f"Warning: model {model!r} is not one Claude Code offers "
                f"({', '.join(CLAUDE_CODE_MODELS)}). It came from your "
                "configured default_model, which is shared across providers. "
                "Sending it anyway -- pass --model to choose deliberately.",
                file=sys.stderr,
            )
    return model


def _make_provider(provider: str, model: Optional[str], ollama_host: str,
                   options=None):
    """Instantiate the requested provider with a clear error if deps are missing.

    ``options`` is a GenerationOptions (saved settings plus command flags).
    Each provider maps it onto what its models take, and notes in the run log
    anything it had to leave out (issue #392).
    """
    if options is not None and provider == "windows-ai" and not options.is_automatic():
        # "Windows-AI", not the key: a screen reader says "windows-ai" as
        # "windows eye" (see _provider_arg).
        print("Note: Windows-AI takes no generation settings; they were ignored.",
              file=sys.stderr)

    api_key = None
    if provider in ("anthropic", "openai"):
        # Once, up front, as `idt chat` does. Without it Claude failed on every
        # picture with the SDK's "Could not resolve authentication method"
        # (#467), and OpenAI with its own SDK wording.
        from idt_core.keys import missing_key_message, resolve_api_key
        key_name = "claude" if provider == "anthropic" else "openai"
        api_key = resolve_api_key(key_name)
        if not api_key:
            shown = "Claude" if provider == "anthropic" else "OpenAI"
            print(f"Error: {missing_key_message(shown)}", file=sys.stderr)
            sys.exit(1)

    if provider == "anthropic":
        from idt_core.providers.claude import ClaudeProvider, DEFAULT_MODEL
        return ClaudeProvider(model=model or DEFAULT_MODEL, api_key=api_key,
                              options=options)

    if provider == "apple":
        from idt_core.providers.apple import AppleProvider, DEFAULT_MODEL
        try:
            return AppleProvider(model=model or DEFAULT_MODEL, options=options)
        except RuntimeError as exc:
            # Wrong macOS, no /usr/bin/fm, or the terms not accepted. All three
            # carry their own fix, so the message is printed as-is.
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)

    if provider == "claude-code":
        from idt_core.providers.claude_code import ClaudeCodeProvider, DEFAULT_MODEL
        try:
            return ClaudeCodeProvider(model=model or DEFAULT_MODEL, options=options)
        except RuntimeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)

    if provider == "codex":
        from idt_core.providers.codex import CodexProvider
        try:
            return CodexProvider(model=model or "", options=options)
        except RuntimeError as exc:
            # Missing, signed out, or signed in with an API key: each names its fix.
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)

    if provider == "windows-ai":
        from idt_core.providers.windows_ai import DEFAULT_MODEL, WindowsAIProvider, prepare
        try:
            provider_obj = WindowsAIProvider(model=model or DEFAULT_MODEL)
            # The model may need downloading the first time. Done here, once, with a
            # message, rather than silently inside the first image's request.
            from idt_core.providers.windows_ai import readiness
            if readiness().get("state") != "Ready":
                print("Getting Windows' image description model ready "
                      "(the first time, Windows may download it)...", file=sys.stderr)
                prepare()
            return provider_obj
        except RuntimeError as exc:
            # Not Windows, not a Copilot+ PC, the helper missing, or the feature turned off.
            # Each carries its own fix, so the message is printed as-is.
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)

    if provider == "ollama":
        from idt_core.providers.ollama import OllamaProvider, DEFAULT_MODEL
        return OllamaProvider(model=model or DEFAULT_MODEL, host=ollama_host,
                              options=options)

    if provider == "openai":
        from idt_core.providers.openai_provider import OpenAIProvider, DEFAULT_MODEL
        return OpenAIProvider(model=model or DEFAULT_MODEL, api_key=api_key,
                              options=options)

    print(f"Unknown provider: {provider!r}", file=sys.stderr)
    print(f"Valid providers: {', '.join(_PROVIDER_CHOICES_SHOWN)}", file=sys.stderr)
    sys.exit(1)


from cli.prompt_use import prompt_label as _prompt_label, uses_prompt as _uses_prompt  # noqa: E402


def _resolve_prompt(args, project_config, provider: Optional[str] = None) -> tuple[str, str]:
    """
    Return (prompt_name, prompt_text).
    Priority: --prompt-text > --prompt > project default > user config default.

    For a provider that takes no prompt, returns its recorded name and no text, and warns once
    if a prompt was asked for explicitly rather than silently ignoring it.
    """
    from idt_core.config import UserConfig, BUILT_IN_PROMPTS, DEFAULT_PROMPT_NAME

    if not _uses_prompt(provider):
        from idt_core.providers.windows_ai import PROMPT_NAME

        # PROMPT_NAME is what guideme passes on for this provider: not a prompt asked for.
        asked = getattr(args, "prompt", None)
        if getattr(args, "prompt_text", None) or (asked and asked != PROMPT_NAME):
            print(
                "Note: Windows AI takes no prompt, so --prompt and --prompt-text are ignored. "
                "Its models are the kinds of description: choose one with --model.",
                file=sys.stderr,
            )
        return (PROMPT_NAME, "")

    if getattr(args, "prompt_text", None):
        return ("custom", args.prompt_text)

    user_cfg = UserConfig.load()
    # Accept either a WorkspaceDefaults (.prompt_name) or legacy ProjectConfig
    # (.default_prompt_name).
    cfg_default = None
    if project_config is not None:
        cfg_default = (
            getattr(project_config, "prompt_name", None)
            or getattr(project_config, "default_prompt_name", None)
        )
    explicit = getattr(args, "prompt", None)
    name = explicit or cfg_default or user_cfg.default_prompt_name

    # Names match regardless of case ("Simple" is simple: Configure offered it
    # capitalised). An unknown name used to be accepted silently, the default
    # prompt's text sent, and the typo saved as the prompt (4.9.0 guru bug
    # bash, S5). Asked for with --prompt, that's an error; inherited from a
    # workspace or the config, it's a warning and the default prompt.
    known = user_cfg.list_prompts()
    canonical = _match_prompt_name(name, known)
    if canonical is None:
        names = ", ".join(sorted(known))
        if explicit:
            print(f"Error: there's no prompt called {explicit!r}. The prompts are: {names}. "
                  "`idt prompts` shows them with their text.", file=sys.stderr)
            sys.exit(2)
        fallback = DEFAULT_PROMPT_NAME if DEFAULT_PROMPT_NAME in known else next(iter(known), "")
        print(f"Warning: the saved prompt {name!r} doesn't exist; using {fallback!r}. "
              f"The prompts are: {names}.", file=sys.stderr)
        canonical = fallback
    return (canonical, known.get(canonical, ""))


def _match_prompt_name(name: Optional[str], known: dict) -> Optional[str]:
    """The prompt's real name for ``name`` (any case), or None."""
    if not name:
        return None
    if name in known:
        return name
    lowered = name.strip().lower()
    return next((k for k in known if k.lower() == lowered), None)


_PROVIDER_CHOICES = ("anthropic", "apple", "claude-code", "codex", "ollama", "openai",
                     "windows-ai")


def _provider_choices_shown() -> list:
    from idt_core.providers.registry import typed_name

    return [typed_name(p) for p in _PROVIDER_CHOICES]


_PROVIDER_CHOICES_SHOWN = _provider_choices_shown()
_PROVIDER_METAVAR = "{" + ",".join(_PROVIDER_CHOICES_SHOWN) + "}"


def _cli_provider(name: Optional[str]) -> Optional[str]:
    """The command line's key for any name of a provider, or None if unknown.

    ImageDescriber and Configure save Claude as "claude"; the command line's
    key is "anthropic". Before 4.9 the CLI took a workspace's or config's
    provider as it was, so `idt describe` on any workspace ImageDescriber had
    described with Claude stopped with "Unknown provider: 'claude'" (4.9.0
    guru bug bash, B1). Every provider name reaching the CLI goes through here.
    """
    from idt_core.providers.registry import capabilities_for

    key = (name or "").strip().lower()
    if not key:
        return None
    canonical = capabilities_for(key).provider
    if canonical == "claude":
        return "anthropic"
    if canonical in _PROVIDER_CHOICES:
        return canonical
    return key if key in _PROVIDER_CHOICES else None


def _provider_arg(value: str) -> str:
    """``--provider``'s type: the provider key for any spelling of it.

    Case is ignored; Claude answers to claude as well as anthropic; Windows AI
    answers to Windows-AI, WindowsAI and "Windows AI" as well as its key -- the
    help shows Windows-AI, since a screen reader says a lowercase "ai" as a
    word. This replaces argparse's ``choices``, whose error message would list
    the keys rather than the names shown.
    """
    key = _cli_provider(value)
    if key is None:
        raise argparse.ArgumentTypeError(
            f"invalid choice: {value!r} (choose from {', '.join(_PROVIDER_CHOICES_SHOWN)})")
    return key


def _model_belongs_to(provider: str, model: Optional[str]) -> bool:
    """True when IDT knows ``model`` as one of ``provider``'s (its built-in list)."""
    if not model:
        return False
    try:
        from idt_core.providers.catalog import model_entry

        return model_entry(provider, model).source == "curated"
    except Exception:  # noqa: BLE001 - a guess must never stop a run
        return False


def _model_owner(model: Optional[str]) -> str:
    """The provider IDT knows ``model`` as one of; "ollama" when none claims it."""
    for provider in ("anthropic", "openai", "claude-code", "apple", "windows-ai"):
        if _model_belongs_to(provider, model):
            return provider
    return "ollama"


def _resolve_geocode(args, ws) -> Optional[bool]:
    """--geocode or --no-geocode if given; otherwise the workspace's own setting once a
    run has recorded it, as with its provider and model; otherwise None, unknown.

    Unknown includes every workspace ImageDescriber saved before 4.9.2: its manifest says
    False whether or not it geocoded. The command line treats unknown as off, as before;
    --showgui passes nothing, so ImageDescriber's own setting applies."""
    given = getattr(args, "geocode", None)
    if given is not None:
        return bool(given)
    if ws is not None and ws.has_any_descriptions and getattr(ws, "geocode_known", False):
        return bool(ws.geocode_enabled)
    return None


def _choose_provider_and_model(args, ws, user_cfg) -> tuple:
    """(provider key, model or None) for a describing run.

    Provider: --provider, else the workspace's (once it has descriptions), else
    the configured default. A model saved for one provider is never sent to
    another (4.9.0 guru bug bash, B2: `--provider anthropic` sent the Ollama
    default, and Anthropic answered 404 for every picture). So an inherited
    model is used only when it came with the same provider, or IDT knows it as
    one of that provider's; otherwise the provider's own default applies.
    """
    described = ws is not None and ws.has_any_descriptions   # None: no workspace yet
    ws_raw = ws.defaults.provider if described else ""
    ws_model = ws.defaults.model if described else ""
    ws_provider = _cli_provider(ws_raw)
    cfg_provider = _cli_provider(user_cfg.default_provider)
    provider_set_here = "default_provider" in user_cfg.user_set
    shown = ", ".join(_PROVIDER_CHOICES_SHOWN)
    if ws_raw and ws_provider is None and not args.provider:
        print(f"Error: this workspace was described with {ws_raw!r}, which the command line "
              f"can't use. Choose one with --provider ({shown}).", file=sys.stderr)
        sys.exit(1)   # a run that can't start; 2 is kept for usage errors
    if user_cfg.default_provider and cfg_provider is None and not (args.provider or ws_provider):
        if provider_set_here:
            print(f"Error: the default provider {user_cfg.default_provider!r} isn't one the "
                  f"command line can use. Set another with `idt config --set "
                  f"default_provider=...` ({shown}), or choose with --provider.", file=sys.stderr)
            sys.exit(1)
        # Configure's default can be one only ImageDescriber runs (MLX): the
        # command line carries on with Ollama rather than refuse every run
        # (#455 review).
        print(f"Note: Configure's default provider, {user_cfg.default_provider!r}, works only "
              f"in ImageDescriber; using Ollama. Choose another with --provider.",
              file=sys.stderr)
    provider = args.provider or ws_provider or cfg_provider or "ollama"

    # Whose model is the configured one? Configure's default_model is the
    # Ollama model ("used when default_provider is ollama"), never another
    # provider's: pairing it with Configure's Claude default sent an Ollama
    # name to Anthropic (#455 review). A model set with `idt config` goes with
    # the provider set there too, else with whichever provider IDT knows it
    # as one of; failing that, it's an Ollama model (Ollama's are open-ended).
    cfg_model = user_cfg.default_model
    if "default_model" not in user_cfg.user_set:
        cfg_owner = "ollama"
    elif getattr(user_cfg, "default_model_provider", None):
        # Recorded when the model was set, so a later provider change doesn't
        # carry it to the wrong provider (#455 re-review).
        cfg_owner = _cli_provider(user_cfg.default_model_provider) or _model_owner(cfg_model)
    else:
        cfg_owner = _model_owner(cfg_model)

    model = args.model
    if not model:
        for candidate, owner in ((ws_model, ws_provider), (cfg_model, cfg_owner)):
            if candidate and (owner == provider or _model_belongs_to(provider, candidate)):
                model = candidate
                break
    model = _resolve_model(provider, model, explicit=args.model)
    # Named now rather than left to the provider, so the run's header says which.
    return provider, model or _provider_default_model(provider)


def _provider_default_model(provider: str) -> Optional[str]:
    """A provider's own default model (what it uses when given none)."""
    if provider == "codex":
        # No fixed default: the one Codex's model list marks (cached, else asked).
        from idt_core.providers.codex import default_model

        return default_model() or None
    modules = {"anthropic": "claude", "openai": "openai_provider", "ollama": "ollama",
               "claude-code": "claude_code", "apple": "apple", "windows-ai": "windows_ai"}
    name = modules.get(provider)
    if not name:
        return None
    try:
        import importlib

        return getattr(importlib.import_module(f"idt_core.providers.{name}"), "DEFAULT_MODEL", None)
    except ImportError:
        return None


def _provider_args(p: argparse.ArgumentParser) -> None:
    """Add the standard provider/model/ollama-host arguments."""
    p.add_argument(
        "--provider", type=_provider_arg, metavar=_PROVIDER_METAVAR,
        help="AI provider (default: from config, else ollama). "
             "claude-code uses your Claude subscription via the claude CLI; "
             "codex uses your ChatGPT subscription via the codex CLI; "
             "apple runs Apple Intelligence on this Mac (macOS 27); "
             "Windows-AI runs Windows' own model on a Copilot+ PC (its models are "
             "the description kinds accessible, detailed, brief and diagram, and it "
             "takes no prompt)",
    )
    p.add_argument("--model", metavar="NAME", help="Model name")
    p.add_argument(
        "--ollama-host", metavar="URL", default="http://127.0.0.1:11434",
        help="Ollama server URL (default: http://127.0.0.1:11434)",
    )
    _generation_args(p)


def _generation_args(p: argparse.ArgumentParser) -> None:
    """Optional generation overrides. Unset means automatic: IDT's defaults for
    the provider and model, then any saved settings (issue #392)."""
    g = p.add_argument_group(
        "generation settings",
        "Leave these out to use IDT's defaults for the chosen model. A setting the "
        "provider or model cannot take is skipped, and the log says so.")
    g.add_argument("--think", dest="thinking", action="store_const", const="on",
                   default=None,
                   help="Let a reasoning model think before describing (slower)")
    g.add_argument("--no-think", dest="thinking", action="store_const", const="off",
                   help="Ask a reasoning model not to think. The default for Ollama "
                        "descriptions; for Claude and OpenAI, which cannot switch "
                        "reasoning off, it means the least effort the model takes")
    g.add_argument("--temperature", type=_non_negative_float, metavar="F",
                   help="Sampling temperature, 0 or more")
    g.add_argument("--max-tokens", type=_positive_int, metavar="N",
                   help="Cap on the length of each description, in tokens")


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a whole number, got {value!r}")
    if number <= 0:
        raise argparse.ArgumentTypeError(f"must be greater than 0, got {number}")
    return number


def _non_negative_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a number, got {value!r}")
    if number < 0:
        raise argparse.ArgumentTypeError(f"must be 0 or more, got {number:g}")
    return number


def _float_in_range(low: float, high: float):
    """An argparse type: a number from low to high. The ranges are ImageDescriber's
    (idt_core.video), so the two tools take the same values; outside them video
    extraction quietly took every frame."""
    def _check(value: str) -> float:
        try:
            number = float(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"expected a number, got {value!r}")
        if not (low <= number <= high):   # also refuses nan
            raise argparse.ArgumentTypeError(
                f"must be from {low:g} to {high:g}, got {number:g}")
        return number
    return _check


def _size_arg(value: str) -> str:
    """An argparse type for --min-size: WIDTHxHEIGHT, both whole numbers of 0 or
    more. Anything else was ignored without a word ("wide", "200")."""
    parts = value.lower().split("x")
    try:
        ok = len(parts) == 2 and all(int(p) >= 0 for p in parts)
    except ValueError:
        ok = False
    if not ok:
        raise argparse.ArgumentTypeError(
            f"use WIDTHxHEIGHT in pixels, e.g. 200x200; got {value!r}")
    return value


class _KeepLinesFormatter(argparse.HelpFormatter):
    """Wraps a one-line description as usual, but prints text that has its own
    line breaks (the exit codes epilog) as written."""
    def _fill_text(self, text, width, indent):
        if "\n" in text:
            return "".join(indent + line for line in text.splitlines(keepends=True))
        return super()._fill_text(text, width, indent)


def _video_interval(value: str) -> float:
    from idt_core.video import VIDEO_INTERVAL_RANGE
    return _float_in_range(*VIDEO_INTERVAL_RANGE)(value)


def _scene_threshold(value: str) -> float:
    from idt_core.video import SCENE_THRESHOLD_RANGE
    return _float_in_range(*SCENE_THRESHOLD_RANGE)(value)


def _generation_options(args, provider_name: str):
    """Saved settings for the provider, with this command's flags on top."""
    from idt_core.generation import GenerationOptions, user_options

    overrides = GenerationOptions.from_dict({
        "thinking": getattr(args, "thinking", None),
        "temperature": getattr(args, "temperature", None),
        "max_output_tokens": getattr(args, "max_tokens", None),
    })
    # The CLI calls Claude "anthropic" internally; settings use the public name.
    key = "claude" if provider_name == "anthropic" else provider_name
    return user_options(key).merged(overrides)


def _prompt_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--prompt", metavar="NAME",
                   help="Named prompt to use (see 'idt prompts')")
    p.add_argument("--prompt-text", metavar="TEXT",
                   help="Custom prompt text (overrides --prompt)")


def _metadata_args(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--no-metadata", dest="extract_metadata", action="store_false",
        default=True,
        help="Don't read EXIF data (date, camera, GPS) from the images; --geocode then "
             "has nothing to work with",
    )
    # None when neither is given: a workspace already described carries on with its own
    # setting, as it does with its provider and model (4.9.2 testing).
    p.add_argument(
        "--geocode", action="store_true", default=None,
        help="Turn GPS coordinates into a place name and add it to the prompt (requires "
             "internet; about 1s per new location). Without it, nothing from EXIF is "
             "added to the prompt. A workspace described before keeps its own setting "
             "unless you give --geocode or --no-geocode",
    )
    p.add_argument(
        "--no-geocode", dest="geocode", action="store_false",
        help="Don't geocode, even if the workspace was described with geocoding",
    )


# ------------------------------------------------------------------ #
# Workspace resolution                                                 #
# ------------------------------------------------------------------ #

def _mirror_source_path(source: Path, root: Path) -> Path:
    """
    Derive the workspace path for a source directory.

    Uses just the leaf name of the source, placed flat under root:
      C:\\Photos\\Vacation\\2026\\06   → root/06
      \\\\ford\\home\\Photos\\06       → root/06
      /home/kelly/Photos/Vacation      → root/Vacation

    This keeps workspace paths short and human-readable. The idt root
    (~/Documents/idt/) acts as the organizer; the bundle name comes from
    the most specific part of the source path.
    """
    name = source.resolve().name or source.name
    if not name:
        name = "workspace"
    return root / name


def _is_bare_workspace_name(workspace_arg: str) -> bool:
    """A bare name ("trip") goes under the workspace root. Anything written as a
    path ("./trip", ".\\trip", "~/trip", "trip.idtw") is taken as a path, relative
    to the current folder (#459). Path(".\\trip").parent is ".", the same as a
    bare name's, so this looks at what was typed rather than the parsed path."""
    from idt_core.workspace import BUNDLE_EXT

    if BUNDLE_EXT in workspace_arg or workspace_arg.startswith("~"):
        return False
    if workspace_arg in (".", ".."):
        return False                                   # a folder, refused below
    if os.name == "nt" and len(workspace_arg) > 1 and workspace_arg[1] == ":":
        return False                                   # a drive: D:trip, D:\\trip
    return not any(sep in workspace_arg for sep in ("/", "\\"))


def _workspace_arg_path(workspace_arg: str, cfg) -> Path:
    if _is_bare_workspace_name(workspace_arg):
        return cfg.workspace_root_path() / workspace_arg
    from idt_core.workspace import Workspace

    path = Path(workspace_arg).expanduser()
    if Workspace.is_bundle(path):
        return path                                    # "." standing in a bundle
    # ".", "./", "~" or a drive root names a folder, not a workspace in it: a
    # workspace there would be made beside it, as "<home>.idtw" (#459 review).
    if path.name in ("", ".", "..") or path.resolve() == Path.home().resolve():
        example = workspace_arg.rstrip("/\\") + ("\\" if "\\" in workspace_arg else "/") + "trip"
        print(f"Error: {workspace_arg!r} is a folder, not a workspace name. Give a name "
              f"for the workspace, such as {example!r}.", file=sys.stderr)
        sys.exit(EXIT_USAGE)
    return path


def _open_or_create_workspace(source: Path, workspace_arg: Optional[str]):
    """
    Resolve the .idtw bundle for a describe run.
      --workspace PATH  (contains separator or ends in .idtw) → that exact path
      --workspace NAME  (bare name)                           → NAME.idtw in default workspace root
      (omitted)                                               → mirrored path under ~/Documents/idt
    """
    from idt_core.workspace import Workspace, BUNDLE_EXT
    from idt_core.config import UserConfig

    cfg = UserConfig.load()
    if workspace_arg:
        wp = _workspace_arg_path(workspace_arg, cfg)
    else:
        wp = _mirror_source_path(source, cfg.workspace_root_path())

    # Seed a brand-new workspace's copy preference from the user config default.
    # An existing workspace keeps whatever preference it already recorded.
    resolved = wp if Workspace.is_bundle(wp) else wp.with_name(wp.name + BUNDLE_EXT)
    was_new = not Workspace.is_bundle(resolved)
    ws = Workspace.open(wp)
    if was_new:
        ws.copy_originals = cfg.copy_originals
        ws.save_manifest()
    return ws


def _resolve_download_workspace(url: str, workspace_arg: Optional[str]):
    """
    Resolve the .idtw bundle for `idt download`, mirroring _open_or_create_workspace:
      <arg> PATH  (contains separator or ends in .idtw) → that exact path
      <arg> NAME  (bare name)                           → NAME.idtw in default workspace root
      (omitted)                                          → <domain>.idtw under ~/Documents/idt
    Downloads accumulate in the same per-domain (or explicitly named) workspace across
    runs, same as local-folder workspaces do for `idt describe`.
    """
    from idt_core.workspace import Workspace, BUNDLE_EXT
    from idt_core.downloader import domain_name
    from idt_core.config import UserConfig

    cfg = UserConfig.load()
    if workspace_arg:
        wp = _workspace_arg_path(workspace_arg, cfg)
    else:
        wp = cfg.workspace_root_path() / domain_name(url)

    resolved = wp if Workspace.is_bundle(wp) else wp.with_name(wp.name + BUNDLE_EXT)
    was_new = not Workspace.is_bundle(resolved)
    ws = Workspace.open(wp)
    if was_new:
        ws.copy_originals = cfg.copy_originals
        ws.save_manifest()
    return ws


def _find_workspace(arg: str):
    """
    For read commands: locate an existing bundle from a user-supplied path.
    Accepts a .idtw bundle directly, a source folder with a sibling bundle,
    or a source folder whose mirrored bundle exists under ~/Documents/idt.
    Returns a Workspace or None.
    """
    from idt_core.workspace import Workspace
    from idt_core.config import UserConfig

    p = Path(arg).expanduser().resolve()

    # Direct bundle path
    if Workspace.is_bundle(p):
        return Workspace.open(p)

    # Old-style sibling bundle (backwards compatibility)
    sibling = p.parent / (p.name + ".idtw")
    if Workspace.is_bundle(sibling):
        return Workspace.open(sibling)

    # New default: mirrored path under workspace root
    root = UserConfig.load().workspace_root_path()
    mirrored = _mirror_source_path(p, root)
    candidate = mirrored.with_name(mirrored.name + ".idtw")
    if Workspace.is_bundle(candidate):
        return Workspace.open(candidate)

    return None


# ------------------------------------------------------------------ #
# describe                                                             #
# ------------------------------------------------------------------ #

def _mac_app_roots() -> tuple:
    """Where a Mac keeps apps: the shared Applications folder, then the user's."""
    return (Path("/Applications"), Path.home() / "Applications")


def _resolve_gui_launch() -> Optional[list]:
    """Return the command prefix that launches the ImageDescriber GUI, or None.

    Frozen: a sibling ImageDescriber executable next to idt(.exe), or the macOS
    app bundle. Development: the GUI script run with the current interpreter.
    """
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable)
        # A symlinked idt (/usr/local/bin/idt -> the IDT folder) is looked for
        # beside its target as well as beside the link.
        exe_dirs = [exe.parent]
        try:
            real_dir = exe.resolve().parent
        except OSError:
            real_dir = exe.parent
        if real_dir != exe.parent:
            exe_dirs.append(real_dir)
        for exe_dir in exe_dirs:
            candidates = [exe_dir / "ImageDescriber.exe", exe_dir / "ImageDescriber"]
            # The standalone Windows zips unzip to separate folders (idt\ and
            # ImageDescriber\), so also look inside an ImageDescriber folder
            # beside or within idt's.
            for folder in (exe_dir.parent / "ImageDescriber", exe_dir / "ImageDescriber"):
                candidates.append(folder / "ImageDescriber.exe")
            for cand in candidates:
                if cand.is_file():   # is_file: "ImageDescriber" may be that folder
                    return [str(cand)]
            app_bin = exe_dir / "ImageDescriber.app" / "Contents" / "MacOS" / "ImageDescriber"
            if app_bin.exists():
                return [str(app_bin)]
        if sys.platform == "darwin":
            # INSTALL_CLI_TO_PATH.sh copies idt to /usr/local/bin, away from the app,
            # so also look where the disk image says to put the IDT folder (#201).
            # Both IDT folders before a bare ImageDescriber.app, which may be an old one.
            roots = _mac_app_roots()
            apps = ([root / "IDT" / "ImageDescriber.app" for root in roots]
                    + [root / "ImageDescriber.app" for root in roots])
            for app in apps:
                app_bin = app / "Contents" / "MacOS" / "ImageDescriber"
                if app_bin.exists():
                    return [str(app_bin)]
        return None
    gui = Path(__file__).resolve().parent.parent / "imagedescriber" / "imagedescriber_wx.py"
    if gui.exists():
        return [sys.executable, str(gui)]
    return None


def _gui_provider_name(name: str) -> str:
    """ImageDescriber's name for a provider: the registry's ("claude", "windows-ai"),
    where the command line says "anthropic". An unknown name is passed on as it is."""
    from idt_core.providers.registry import capabilities_for

    canonical = capabilities_for(name).provider
    return name if canonical == "unknown" else canonical


def _showgui_choices(source: Path, args):
    """``args`` with the provider, model and prompt `idt describe` would use, for the
    --showgui hand-off.

    When the folder already has a described workspace, a plain `idt describe` carries on
    with its provider, model and prompt unless they're given. --showgui passed on only what
    was typed, so ImageDescriber fell back to its own default model, which may not be
    installed: "model 'minicpm-v4.6' not found" in 4.9.2 acceptance testing. The same
    rules as plain describe are used here, so the two can't differ. Without a described
    workspace, ImageDescriber's own defaults apply, except that a --provider given without
    --model gets the model plain describe would choose for it.
    """
    from idt_core.config import UserConfig
    from idt_core.providers.registry import runs_on_command_line
    from idt_core.workspace import Workspace

    user_cfg = UserConfig.load()
    ws = Workspace.for_source(user_cfg.workspace_root_path(), source)
    if ws is None or not ws.has_any_descriptions:
        if getattr(args, "provider", None) and not getattr(args, "model", None):
            # A provider with no model: ImageDescriber would pair it with its own
            # default model, an Ollama one, so `--provider claude` sent an Ollama
            # name to Claude (#468). The model plain describe would use instead.
            chosen = argparse.Namespace(**vars(args))
            chosen.provider, chosen.model = _choose_provider_and_model(args, None, user_cfg)
            return chosen
        return args
    if not getattr(args, "provider", None) and not runs_on_command_line(ws.defaults.provider):
        # An earlier 4.9 ImageDescriber recorded MLX, which only ImageDescriber runs: let
        # it carry on there rather than stop where the command line can't.
        return args
    chosen = argparse.Namespace(**vars(args))
    chosen.provider, model = _choose_provider_and_model(args, ws, user_cfg)
    chosen.model = model or getattr(args, "model", None)
    if (_uses_prompt(chosen.provider) and not getattr(args, "prompt", None)
            and not getattr(args, "prompt_text", None)):
        chosen.prompt = _resolve_prompt(args, ws.defaults, chosen.provider)[0] or None
    chosen.geocode = _resolve_geocode(args, ws)
    return chosen


#: describe's options ImageDescriber can't be given, as (flag, given?) pairs:
#: --showgui used to drop them without a word (#468). Each "given?" compares
#: with the option's default in build_parser, so a test there keeps the two
#: in step.
_SHOWGUI_REFUSED = (
    ("--workspace", lambda a: a.workspace is not None),
    ("--stdin", lambda a: a.stdin or a.source == "-"),
    ("--project", lambda a: a.project is not None),
    ("--ollama-host", lambda a: a.ollama_host != "http://127.0.0.1:11434"),
    ("--think", lambda a: a.thinking == "on"),
    ("--no-think", lambda a: a.thinking == "off"),
    ("--temperature", lambda a: a.temperature is not None),
    ("--max-tokens", lambda a: a.max_tokens is not None),
    ("--prompt-text", lambda a: a.prompt_text is not None),
    ("--no-metadata", lambda a: a.extract_metadata is False),
    ("--redescribe", lambda a: a.redescribe),
    ("--limit", lambda a: a.limit is not None),
    ("--embed", lambda a: a.embed),
    ("--no-video", lambda a: a.no_video),
    ("--video-interval", lambda a: a.video_interval != 5.0),
    ("--no-export", lambda a: a.no_export),
    ("--show-descriptions", lambda a: a.show_descriptions),
)


def _showgui_refused_options(args) -> list:
    """The options given with --showgui that ImageDescriber can't be passed."""
    return [flag for flag, given in _SHOWGUI_REFUSED if given(args)]


def _and_list(items) -> str:
    """"a", "a and b", "a, b and c"."""
    items = list(items)
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _launch_gui_describe(source: Path, args) -> None:
    """Launch the GUI on *source*, auto-starting the batch with this run's options.

    Blocks until the GUI exits and exits with its return code, so the invocation is
    one process lifetime — closing the GUI ends the command.
    """
    import subprocess

    launch = _resolve_gui_launch()
    if launch is None:
        if sys.platform == "darwin":
            print("Error: --showgui needs ImageDescriber, and it wasn't found beside idt or "
                  "in the IDT folder in Applications. Install the full Image Description "
                  "Toolkit, not only the command-line tool.", file=sys.stderr)
        else:
            print("Error: --showgui needs ImageDescriber, and it wasn't found beside idt or "
                  "in an ImageDescriber folder next to it. Install the full Image Description "
                  "Toolkit, or unzip ImageDescriber next to idt's folder.", file=sys.stderr)
        sys.exit(1)

    cmd = launch + [str(source), "--autostart"]
    if getattr(args, "provider", None):
        cmd += ["--provider", _gui_provider_name(args.provider)]
    if getattr(args, "model", None):
        cmd += ["--model", args.model]
    if getattr(args, "prompt", None):
        cmd += ["--prompt", args.prompt]
    # Off is passed as well as on; neither leaves ImageDescriber's own setting in charge.
    _geocode = getattr(args, "geocode", None)
    if _geocode is True:
        cmd += ["--geocode"]
    elif _geocode is False:
        cmd += ["--no-geocode"]
    _copy = getattr(args, "copy_originals", None)
    if _copy is True:
        cmd += ["--copy-originals"]
    elif _copy is False:
        cmd += ["--no-copy-originals"]

    if not getattr(args, "quiet", False):
        print(f"Launching ImageDescriber on {source} …")
    result = subprocess.run(cmd)
    sys.exit(result.returncode)


#: Exit codes of the describing commands (describe, download --describe,
#: video --describe, watch). A script can tell a clean run from a partial one.
EXIT_OK = 0        # everything tried was described, or there was nothing to do
EXIT_FAILED = 1    # nothing was described and something failed, or the run couldn't start
EXIT_USAGE = 2     # an invalid option (argparse's own code), refused before anything runs
EXIT_PARTIAL = 3   # some pictures were described and some failed

#: The --help text for those codes, shared so the commands can't drift apart.
EXIT_CODES_HELP = (
    "exit codes:\n"
    "  0  every picture tried was described, or there was nothing to describe\n"
    "  1  nothing was described and at least one picture failed, or the run\n"
    "     couldn't start (no API key, provider not reachable)\n"
    "  2  an option was wrong (--limit 0, say); nothing was run\n"
    "  3  some pictures were described and some failed"
)


def _describe_exit_code(described: int, failed: int) -> int:
    """The exit code for a describing run: 0, 1 or 3 (see EXIT_CODES_HELP).
    Pictures skipped on purpose (declined before, missing originals in a
    folder run) are neither."""
    if failed <= 0:
        return EXIT_OK
    return EXIT_PARTIAL if described > 0 else EXIT_FAILED


def cmd_describe(args):
    """Describe a folder, workspace or stdin list. Returns the exit code
    (_describe_exit_code); main() exits with it. Called from guideme too,
    which carries on afterwards, hence a return rather than sys.exit."""
    from idt_core.pipeline import WorkspacePipeline, RunOptions
    from idt_core.progress import Progress
    from idt_core.config import UserConfig

    if getattr(args, "showgui", False):
        refused = _showgui_refused_options(args)
        if refused:
            print(f"Error: --showgui can't use {_and_list(refused)}. "
                  "It takes only --provider, --model, --prompt, --geocode or "
                  "--no-geocode, --copy-originals or --no-copy-originals, and "
                  "--quiet.\n"
                  "Leave the others out, or run without --showgui.", file=sys.stderr)
            sys.exit(EXIT_USAGE)

    stdin_mode = getattr(args, "stdin", False) or args.source == "-"
    if stdin_mode:
        return _cmd_describe_stdin(args)
    if args.source is None:
        # Optional only so --stdin can stand alone (#500).
        print("Error: give a folder of pictures or a workspace to describe, "
              "or --stdin to read picture paths.\n  idt describe <folder>",
              file=sys.stderr)
        sys.exit(EXIT_USAGE)

    source = Path(args.source).resolve()

    # --showgui: hand the whole run to the GUI. The GUI IS the invocation from here —
    # it opens on the directory, auto-starts the batch, and shows live progress; when
    # it closes, this command returns. We do NOT also run a headless pipeline.
    if getattr(args, "showgui", False):
        if not source.is_dir():
            print("Error: --showgui requires a source directory.", file=sys.stderr)
            sys.exit(EXIT_USAGE)
        from idt_core.workspace import Workspace
        if Workspace.is_bundle(source):
            # ImageDescriber opens a workspace but doesn't start describing it,
            # so --showgui with one would open a window that does nothing.
            print("Error: --showgui takes a folder of pictures, not a workspace.\n"
                  f"To carry on with this workspace, run without --showgui:\n"
                  f"  idt describe \"{source}\"\n"
                  "or open it in ImageDescriber and choose Process > Process "
                  "Undescribed Images (Entire Workspace).", file=sys.stderr)
            sys.exit(EXIT_USAGE)
        _launch_gui_describe(source, _showgui_choices(source, args))
        return

    # Allow passing a workspace bundle directly to resume an interrupted run.
    # The user may not remember the original source folder but always has the bundle.
    from idt_core.workspace import Workspace
    if Workspace.is_bundle(source):
        ws = Workspace.open(source)
        source = None  # no source folder to scan
    elif not source.is_dir():
        print(f"Error: not a directory or workspace bundle: {source}", file=sys.stderr)
        sys.exit(1)
    else:
        ws = _open_or_create_workspace(source, getattr(args, "workspace", None))
    user_cfg = UserConfig.load()
    args.geocode = bool(_resolve_geocode(args, ws))

    # Only inherit provider/model from the workspace manifest if this workspace
    # has previously had at least one successful description.  Without this guard,
    # a completely-failed run that already saved its provider would override the
    # user's default on every subsequent run — even after changing the default.
    provider_name, model = _choose_provider_and_model(args, ws, user_cfg)
    prompt_name, prompt_text = _resolve_prompt(args, ws.defaults if ws.has_any_descriptions else None, provider_name)

    # Resolve the effective copy setting: explicit --copy-originals/--no-copy-originals
    # flag for this run overrides the workspace's stored preference.
    _copy_flag = getattr(args, "copy_originals", None)
    if _copy_flag is not None:
        ws.copy_originals = _copy_flag

    # Add this run's source images to the bundle (idempotent; originals never modified).
    # copy_originals decides whether they are copied in or referenced in place.
    # Skipped when the user passed a workspace bundle directly (source is None).
    if not args.quiet:
        if source:
            print(f"Source:     {source}")
        print(f"Workspace:  {ws.path}")
        print(f"Copy mode:  {'copy originals into workspace' if ws.copy_originals else 'reference in place'}")
    # Videos whose frames couldn't be extracted: failures, for the exit code.
    videos_failed = 0
    if source is not None:
        added = ws.add_source_folder(source, recursive=True, copy=ws.copy_originals)

        # Extract video frames and add them to the workspace (opt out with --no-video)
        if not getattr(args, "no_video", False):
            videos_failed = _extract_videos_into_workspace(ws, source, args)

    if not args.quiet:
        total_items = len(ws.media_items())
        print(f"Images:     {total_items} in workspace")
        print(f"Provider:   {provider_name}  model: {model}")
        print(f"Prompt:     {_prompt_label(provider_name, model, prompt_name)}")
        if args.extract_metadata:
            gcstr = " + geocoding" if args.geocode else ""
            print(f"Metadata:   EXIF extraction enabled{gcstr}")
        print()

    # Record this invocation so users can find the exact command later.
    # When called from guideme, _command_parts holds the full built command.
    from datetime import datetime, timezone
    _parts = getattr(args, "_command_parts", None) or (["idt"] + sys.argv[1:])
    _ts = datetime.now(timezone.utc).isoformat()
    ws.cli_commands.append({"command": shlex.join(_parts), "timestamp": _ts})

    # Save prompt/geocode now; provider+model only saved after a successful run
    # so a completely-failed run doesn't poison the workspace with a bad provider.
    ws.record_prompt(provider_name, prompt_name)
    ws.save_manifest()

    provider = _make_provider(provider_name, model, args.ollama_host,
                              options=_generation_options(args, provider_name))

    options = RunOptions(
        prompt_name=prompt_name,
        prompt_text=prompt_text,
        redescribe=args.redescribe,
        limit=args.limit,
        extract_metadata=args.extract_metadata,
        geocode=args.geocode,
    )

    # Checking every referenced original for existence walks the whole library,
    # which is slow on a network share. Say so rather than leaving the previous
    # stage's title up while it runs.
    _set_console_title("IDT - Preparing (checking images)")

    all_items = ws.media_items()

    # Reference-mode originals may have moved or been deleted since they were added.
    # Mark those missing, skip them, and report the count in the summary rather than
    # letting each one fail as a read error mid-batch.
    missing = [i for i in all_items if not ws.image_path(i).exists()]
    for m in missing:
        if not m.is_missing:
            m.is_missing = True
            ws.save_item(m)
    available = [i for i in all_items if not i.is_missing]
    if missing and not args.quiet:
        print(f"Missing:    {_missing_words(missing)} not found on disk — skipping")

    queue = available if args.redescribe else [i for i in available if not i.described]
    pipeline = WorkspacePipeline(ws, provider)
    queue = pipeline.plan_queue(queue, options)
    if args.limit:
        queue = queue[: args.limit]
    if pipeline.previously_declined and not args.quiet:
        print(f"Declined:   {pipeline.previously_declined} picture(s) that {provider_name} / "
              f"{model} declined before are left out. {_ask_again_hint(provider_name)}")
    retrying = sum(1 for i in queue if (i.extra or {}).get("failed")) if not args.redescribe else 0
    if retrying and not args.quiet:
        print(f"Retrying:   {retrying} picture(s) that failed before, after the rest.")

    if not queue:
        if not args.quiet:
            st = ws.status()
            n = st["described"]
            if pipeline.previously_declined:
                print(f"Nothing left to describe: {n} described, and the rest were declined before.")
            else:
                print(f"All {n} image{'s are' if n != 1 else ' is'} already described.")
            print("Use --redescribe to generate additional descriptions.")
        # A folder of videos whose frames couldn't be written has nothing to
        # describe, and that's a failure, not "nothing to do".
        return _describe_exit_code(0, videos_failed)

    progress = Progress(total=len(queue), quiet=args.quiet)
    progress.start(f"{provider_name} / {model}")

    _total = len(queue)
    _set_console_title(f"IDT - Describing Images (0%, 0 of {_total})")

    described = errors = 0

    _show = getattr(args, "show_descriptions", False)
    for event in pipeline.run(options):
        if event.skipped:
            progress.skip(event.item.display_name, event.error)
        elif event.success:
            described += 1
            extra = ""
            if not args.quiet and event.metadata:
                # Display only — includes the camera, which prompt_context() omits.
                ctx = event.metadata.display_context()
                if ctx:
                    extra = f"  [{ctx}]"
            progress.update(event.item.display_name, success=True, note=extra)
            if _show and event.item.descriptions:
                print(event.item.descriptions[-1].text)
                print()
        else:
            errors += 1
            progress.update(event.item.display_name, success=False, error=event.error)
        _done = described + errors + pipeline.skipped
        _pct = int(_done / _total * 100) if _total else 0
        _set_console_title(f"IDT - Describing Images ({_pct}%, {_done} of {_total})")

    progress.summary(described=described, errors=errors, skipped=pipeline.skipped,
                     not_tried=pipeline.not_tried)
    _report_halt(pipeline, ws, redescribe=args.redescribe, declined_announced=True)
    if missing and not args.quiet:
        print(f"Skipped {_missing_words(missing)} not found on disk.")
    if pipeline.halted:
        _set_console_title(f"IDT - Stopped early ({described} of {_total} described)")
    else:
        _set_console_title(f"IDT - Image Description Complete ({described} of {_total})")

    if described > 0:
        ws.record_described_with(provider_name, model, geocode=bool(args.geocode))
        ws.save_manifest()

    if args.embed and described > 0:
        print()
        _do_embed_workspace(ws, force=False, dry_run=False, quiet=args.quiet)

    # Auto-export HTML report (default on; opt out with --no-export)
    if not getattr(args, "no_export", False) and described > 0:
        _auto_export_workspace(ws, args.quiet)

    return _describe_exit_code(described, errors + videos_failed)


def _missing_words(missing) -> str:
    """"3 originals and 2 video frames": a frame IDT extracted isn't an original,
    so it isn't counted as one (#473)."""
    frames = sum(1 for i in missing if getattr(i, "parent_video", None))
    originals = len(missing) - frames
    parts = []
    if originals:
        parts.append(f"{originals} original{'s' if originals != 1 else ''}")
    if frames:
        parts.append(f"{frames} video frame{'s' if frames != 1 else ''}")
    return " and ".join(parts)


def _ask_again_hint(provider_name: str) -> str:
    """How to get pictures a provider declined asked again. Asking the same way gets the
    same answer, and --redescribe redoes every picture, which on a large library is the
    expensive way."""
    if _uses_prompt(provider_name):
        other = "another prompt style or model"
    else:
        other = "another --model (it takes no prompt)"
    return (f"To try them again, use {other}, or another provider; --redescribe also "
            "does, but describes every picture again.")


#: The most of the failure that the stop message repeats; each image's line already showed it all.
_HALT_REASON_CHARS = 300


def _report_halt(pipeline, ws, redescribe: bool, watching: bool = False,
                 declined_announced: bool = False) -> None:
    """Say why a describing run stopped early, if it did, and how to carry on. On stderr, so
    --quiet still shows it and the tab-separated output on stdout stays clean. Also says
    why any video frames were skipped, and, unless the caller already did, that pictures
    declined before were left out."""
    declined = getattr(pipeline, "previously_declined", 0)
    if declined and not declined_announced:
        name = pipeline.provider.provider_name
        print(f"{declined} picture(s) that {name} declined before were left out. "
              f"{_ask_again_hint(name)}", file=sys.stderr, flush=True)
    if getattr(pipeline, "skipped", 0):
        if redescribe:
            again = ("They keep any earlier descriptions; to try them again, run: "
                     f'idt describe "{ws.path}" --redescribe')
        else:
            again = ("They stay undescribed, and describing the workspace again tries them "
                     "again.")
        print(f"{pipeline.skipped} video frame(s) were skipped: the frames before them from "
              f"the same video failed, or were declined, the same way. {again}",
              file=sys.stderr, flush=True)
    if not pipeline.halted:
        return
    reason = pipeline.halted
    if len(reason) > _HALT_REASON_CHARS:
        reason = reason[:_HALT_REASON_CHARS].rstrip() + "…"
    lines = [f"Why it stopped: {reason}"]
    if pipeline.halted_by_refusals:
        lines.append("Describing again with the same prompt will be declined the same way; "
                     "try another prompt style or provider.")
    if watching:
        lines.append("Still watching for new images. To describe the ones this batch didn't "
                     f'reach, run later: idt describe "{ws.path}"')
    elif redescribe:
        # They still have their earlier descriptions (a download's alt text, or the
        # description being replaced), so a plain describe would skip them.
        lines.append("The images not tried keep their earlier descriptions. To describe them, fix "
                     f'the problem, then run: idt describe "{ws.path}" --redescribe '
                     "(this describes every image in the workspace again).")
    else:
        lines.append(f'To carry on, fix the problem, then run: idt describe "{ws.path}"')
    print("\n".join(lines), file=sys.stderr, flush=True)


def _extract_one_video_into_workspace(ws, video: Path, opts,
                                      source_root: Path = None) -> list:
    """
    Extract one video's frames into ws.derived_dir()/frames_relpath(...) and
    register the video (reference item) plus each frame (extracted_frame item)
    in the workspace. Frames a previous run extracted completely, with the same
    options, are reused instead. Returns the frame WorkspaceItems (for
    describing), whose ``reused`` attribute says which happened.

    Raises ImportError if opencv-python is not installed.
    """
    from idt_core.video import extract_frames_to_dir, extraction_signature
    from idt_core.workspace import (
        WorkspaceItem, choose_frames_relpath, claim_frames_dir,
    )

    # Register the video as a reference-mode item (no copy — videos are large).
    #
    # subfolder must be set here explicitly. This is the one place an item is
    # built by hand instead of through add_image(), so it was missed when the
    # four inline subfolder computations were unified on
    # source_relative_subfolder() -- and add_source_folder() defaults to
    # include_videos=False, so nothing else ever assigned one.
    #
    # The result was a CLI bundle whose photos grouped under "07" while its
    # videos carried subfolder=None and hung off the tree root, so the folder
    # node held only part of the folder. The GUI's own scan
    # (on_files_discovered) anchors every discovered file including videos, so
    # the same folder opened as two different shapes depending on which side
    # created the workspace.
    from idt_core.workspace import source_relative_subfolder

    video_subfolder = (
        source_relative_subfolder(video, source_root) if source_root else None
    )

    video_wi = ws.get_item(video.name, video_subfolder)

    # One folder per video (see frames_relpath): keyed by name alone, two
    # same-named videos in different folders overwrote each other's frames.
    # A video extracted before (by an older version, into frames/<stem>)
    # keeps its folder: a new one would re-add every frame as a new,
    # undescribed item and describe them all again.
    frames_rel = _previous_frames_rel(ws, video_wi, video)
    if frames_rel is None:
        frames_rel = choose_frames_relpath(ws.derived_dir(), video, video_subfolder)
    frames_dir = ws.derived_dir() / frames_rel

    # Already extracted: reuse the frames rather than read the whole video again. A
    # large library on a network share spent its first half hour re-extracting
    # videos on every run (10/8/2026). Only when the frames were made with the same
    # options (so `idt video --interval 1` after `--interval 5` still extracts), the
    # read reached the end of the video (a share dropping out mid-read looks like
    # the end), and every recorded frame is still in its folder. Bundles from before
    # the options were recorded, and ImageDescriber's, are extracted once more.
    signature = extraction_signature(opts)
    extra = (video_wi.extra or {}) if video_wi else {}
    existing = [frames_dir / Path(p).name for p in extra.get("extracted_frames") or []]
    reused = bool(existing) and extra.get("extraction") == signature \
        and all(f.is_file() for f in existing)
    claim_frames_dir(frames_dir, video)   # keeps the folder's owner record current
    short, short_stop = False, None
    if reused:
        frame_paths_on_disk, complete = existing, True
    else:
        result = extract_frames_to_dir(video, frames_dir, opts)
        frame_paths_on_disk, complete = result.frame_paths, result.complete
        if not complete:
            # Some files always end before the frame count their container gives
            # (a clip trimmed without re-encoding keeps its full sample table). A
            # read that stops at the same frame twice is the real end, not a share
            # dropping out, which won't stop at the same place again.
            stop = {"signature": signature, "frames_read": result.frames_read}
            if extra.get("extraction_short") == stop:
                complete = True
            else:
                short = True
                short_stop = stop

    if video_wi is None:
        video_wi = WorkspaceItem(
            image=video.name,
            source_path=str(video),
            storage="reference",
            item_type="video",
            subfolder=video_subfolder,
            is_missing=not video.exists(),
        )
        ws.save_item(video_wi)
    video_gui_path = str(ws.image_path(video_wi))

    frame_items = []
    frame_paths = []
    for frame_path in frame_paths_on_disk:
        # Frames already live in derived/frames/ — reference them there rather
        # than copying into images/ (that would duplicate every frame).
        frame_wi = ws.add_image(frame_path, subfolder=frames_rel, copy=False)
        frame_wi.item_type = "extracted_frame"
        frame_wi.parent_video = video_gui_path
        ws.save_item(frame_wi)
        frame_items.append(frame_wi)
        frame_paths.append(str(ws.image_path(frame_wi)))

    # Store the frame list on the video so the GUI can show the frame count, and
    # how they were made, so the next run can tell whether to reuse them. An
    # extraction cut short records no options, so the next run extracts again.
    video_wi.extra["extracted_frames"] = frame_paths
    if complete:
        video_wi.extra["extraction"] = signature
        video_wi.extra.pop("extraction_short", None)
    else:
        video_wi.extra.pop("extraction", None)
        video_wi.extra["extraction_short"] = short_stop
    ws.save_item(video_wi)
    frame_items = _FrameItems(frame_items)
    frame_items.reused, frame_items.short = reused, short
    return frame_items


class _FrameItems(list):
    """A video's frame items, whether they were reused rather than extracted, and
    whether reading the video ended early (so it will be read again next time).
    Callers read the flags with getattr, so a plain list reads as neither."""
    reused = False
    short = False


def _frames_note(frame_items) -> str:
    """What to say after a video's frame count: reused, or read short."""
    if getattr(frame_items, "reused", False):
        return " (already extracted)"
    if getattr(frame_items, "short", False):
        return " (reading ended before the end of the video; it will be read again next time)"
    return ""


def _previous_frames_rel(ws, video_wi, video: Path):
    """The frames folder (relative to derived/) this video already uses, or None.

    Taken from the frames recorded on the video's item, and only if that
    folder still exists and does not belong to a different video.
    """
    from idt_core.workspace import frames_dir_taken
    if video_wi is None:
        return None
    recorded = (video_wi.extra or {}).get("extracted_frames") or []
    if not recorded:
        return None
    # Match on the part after "derived/", not the absolute path: a bundle
    # that has been moved still records its old location.
    parts = Path(recorded[0]).parent.parts
    lowered = [p.lower() for p in parts]
    # The bundle's own derived/frames/. A "derived/frames" pair can also
    # appear in the bundle's location or in a source subfolder, and the
    # bundle folder may have been renamed without its .idtw suffix, so try
    # each pair and take the first that names a folder in this bundle.
    for i in range(len(lowered) - 1):
        if lowered[i] != "derived" or lowered[i + 1] != "frames":
            continue
        rel_parts = parts[i + 1:]
        folder = ws.derived_dir().joinpath(*rel_parts)
        if folder.is_dir() and not frames_dir_taken(folder, video):
            return Path(*rel_parts).as_posix()
    return None


def _extract_videos_into_workspace(ws, source: Path, args) -> int:
    """Scan source for videos, extract frames, and add them to the workspace.
    Returns how many videos failed, which count towards the exit code. With
    opencv-python not installed, videos are skipped, not failed."""
    from idt_core.video import scan_videos, VideoExtractionOptions
    videos = list(scan_videos(source))
    if not videos:
        return 0
    failed = 0
    if not args.quiet:
        print(f"Videos:     {len(videos)} file(s) found — extracting frames")
    interval = getattr(args, "video_interval", 5.0)
    opts = VideoExtractionOptions(mode="interval", interval_seconds=interval)
    total_frames = 0
    reused_videos = 0
    cv_missing = False
    # Extraction can run for many minutes on a large library, and until it
    # finishes cmd_describe has not reached its own title updates. Without this
    # the window still reads whatever the dispatcher set on startup -- "IDT -
    # Setup Wizard" for a guideme run -- for the entire extraction, which reads
    # as a hung wizard rather than work in progress.
    _set_console_title(f"IDT - Extracting Video Frames (0 of {len(videos)})")
    for _n, video in enumerate(videos, start=1):
        try:
            frame_items = _extract_one_video_into_workspace(ws, video, opts, source)
            total_frames += len(frame_items)
            _set_console_title(
                f"IDT - Extracting Video Frames ({_n} of {len(videos)}, "
                f"{total_frames} frames)"
            )
            if getattr(frame_items, "reused", False):
                reused_videos += 1
            if not args.quiet:
                note = _frames_note(frame_items)
                print(f"  {video.name}: {len(frame_items)} frames{note}")
        except ImportError:
            cv_missing = True
            break
        except Exception as exc:
            # To stderr even with --quiet: a video whose frames can't be
            # written (a full disk, say) mustn't vanish from the run unnoticed.
            failed += 1
            print(f"  {video.name}: skipped ({exc})", file=sys.stderr)
    if cv_missing and not args.quiet:
        print("  Skipping video extraction: opencv-python not installed")
        print("  Install with: pip install opencv-python")
    elif total_frames and not args.quiet:
        if reused_videos:
            print(f"  {total_frames} frames in the workspace ({reused_videos} of "
                  f"{len(videos)} videos already extracted)")
        else:
            print(f"  {total_frames} frames added to workspace")
    if not args.quiet:
        print()
    return failed


def _auto_export_workspace(ws, quiet: bool) -> None:
    """Generate HTML report and tell the user where to find it."""
    try:
        from idt_core.exporter import export_workspace_html
        html_path = export_workspace_html(ws)
        if not quiet:
            print()
            print(f"Report:     {html_path}")
            print(f"Logs:       {ws.logs_dir}")
    except Exception as exc:
        if not quiet:
            print(f"\nWarning: could not generate HTML report: {exc}")


def _cmd_describe_stdin(args):
    """
    Describe image paths read from stdin, one per line, into a .idtw workspace.
    Pipeline use: get_nyt_images.bat | idt describe - --prompt aialttext
    """
    from idt_core.workspace import source_relative_subfolder
    from idt_core.pipeline import WorkspacePipeline, RunOptions
    from idt_core.progress import Progress
    from idt_core.config import UserConfig

    import io
    stdin = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8-sig")
    paths = [
        Path(line.strip()).resolve()
        for line in stdin
        if line.strip() and not line.strip().startswith("#")
    ]
    if not paths:
        print("No image paths received on stdin.", file=sys.stderr)
        sys.exit(1)

    missing = [p for p in paths if not p.exists()]
    for p in missing:
        print(f"Warning: not found: {p}", file=sys.stderr)
    paths = [p for p in paths if p.exists()]
    if not paths:
        sys.exit(EXIT_FAILED)

    source = Path(getattr(args, "project", None) or "").resolve() if getattr(args, "project", None) else _common_ancestor(paths)
    ws = _open_or_create_workspace(source, getattr(args, "workspace", None))
    args.geocode = bool(_resolve_geocode(args, ws))
    user_cfg = UserConfig.load()

    provider_name, model = _choose_provider_and_model(args, ws, user_cfg)
    prompt_name, prompt_text = _resolve_prompt(args, ws.defaults if ws.has_any_descriptions else None, provider_name)
    provider = _make_provider(provider_name, model, args.ollama_host,
                              options=_generation_options(args, provider_name))

    # Add each stdin image to the workspace (idempotent), mirroring its position
    # under the common source root as a subfolder. copy_originals decides copy vs
    # reference; originals are never modified either way.
    items = []
    for img_path in paths:
        items.append(ws.add_image(
            img_path,
            subfolder=source_relative_subfolder(img_path, source),
            copy=ws.copy_originals,
        ))

    if not args.quiet:
        print(f"Workspace: {ws.path}")
        print(f"Provider:  {provider_name}  model: {model}")
        print(f"Images:    {len(items)} from stdin")
        print()

    ws.record_prompt(provider_name, prompt_name)
    ws.save_manifest()

    # --limit counts pictures still to describe, as in folder mode: every path is
    # added and names the workspace, and run_items cuts the queue (#458 review).
    options = RunOptions(
        prompt_name=prompt_name,
        prompt_text=prompt_text,
        redescribe=args.redescribe,
        limit=getattr(args, "limit", None),
        extract_metadata=args.extract_metadata,
        geocode=args.geocode,
    )
    pipeline = WorkspacePipeline(ws, provider)
    # Counted from what will be described, not every path piped in: --limit and
    # pictures described before leave some out (#458 review).
    progress = Progress(total=len(pipeline.items_queue(items, options)), quiet=args.quiet)
    described = errors = 0

    for event in pipeline.run_items(items, options):
        if event.skipped:
            progress.skip(event.item.display_name, event.error)
        elif event.success:
            described += 1
            progress.update(event.item.display_name, success=True)
            if args.quiet and event.item.descriptions:
                # Pipeline-friendly output: original source path TAB description
                print(f"{event.item.source_path}\t{event.item.descriptions[-1].text}",
                      flush=True)
            elif getattr(args, "show_descriptions", False) and event.item.descriptions:
                print(event.item.descriptions[-1].text)
                print()
        else:
            errors += 1
            progress.update(event.item.display_name, success=False, error=event.error)

    progress.summary(described=described, errors=errors, skipped=pipeline.skipped,
                     not_tried=pipeline.not_tried)
    _report_halt(pipeline, ws, redescribe=args.redescribe)

    if described > 0:
        ws.record_described_with(provider_name, model, geocode=bool(args.geocode))
        ws.save_manifest()

    if getattr(args, "embed", False) and described > 0:
        # With --quiet, stdout carries only the tab-separated lines.
        out = sys.stderr if args.quiet else sys.stdout
        print(file=out)
        _do_embed_workspace(ws, force=False, dry_run=False, quiet=args.quiet, out=out)

    # A path piped in that doesn't exist was asked for and not described, so it
    # counts as a failure (unlike a folder run's missing originals, which the
    # user never named).
    return _describe_exit_code(described, errors + len(missing))


def _common_ancestor(paths: list[Path]) -> Path:
    """The deepest folder holding every path. Compared by whole path parts, so
    ...\\p\\a and ...\\p\\ab share ...\\p, not ...\\p\\a (#458). Pictures on different
    drives share no folder: the first one's folder is used, and the others sit
    at the top of the workspace."""
    if not paths:
        raise ValueError("No paths given")
    parents = [str(p.parent) for p in paths]
    try:
        return Path(os.path.commonpath(parents))
    except ValueError:
        return paths[0].parent


# ------------------------------------------------------------------ #
# download                                                             #
# ------------------------------------------------------------------ #

def cmd_download(args):
    """
    Download images from a URL into a workspace, and optionally describe them.

    idt download https://example.com/news --max 20 --describe --prompt aialttext
    """
    from idt_core.downloader import download_into_workspace
    from idt_core.config import UserConfig

    cfg = UserConfig.load()
    ws = _resolve_download_workspace(args.url, args.directory)

    if not args.quiet:
        print(f"URL:       {args.url}")
        print(f"Workspace: {ws.path}")
        print()

    min_w = min_h = 0
    if args.min_size:
        parts = args.min_size.lower().split("x")
        if len(parts) == 2:
            try:
                min_w, min_h = int(parts[0]), int(parts[1])
            except ValueError:
                print("Invalid --min-size format (use WIDTHxHEIGHT, e.g. 200x200)", file=sys.stderr)
                sys.exit(EXIT_USAGE)

    def _on_progress(i: int, total: int, url: str) -> None:
        if not args.quiet:
            pct = int(i / total * 100) if total else 0
            print(f"  {i} of {total}  {pct}%  {url[:60]}", end="\r", flush=True)

    try:
        result = download_into_workspace(
            ws, args.url,
            min_width=min_w, min_height=min_h,
            timeout=args.timeout, max_images=args.max_images,
            on_progress=_on_progress,
        )
    except ImportError as e:
        print(f"Error: {e}", file=sys.stderr)
        print("Install with: pip install requests beautifulsoup4", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        import requests
        if not isinstance(e, requests.exceptions.RequestException):
            raise
        from idt_core.downloader import fetch_error_text
        print(f"Error: Couldn't download images from {args.url}. {fetch_error_text(e)}",
              file=sys.stderr)
        sys.exit(1)

    if not args.quiet:
        print()  # clear progress line

    print(f"Downloaded: {result.downloaded} images  skipped: {result.skipped}  failed: {result.failed}")
    print(f"Location:  {ws.derived_dir(result.subfolder)}")

    # Explicit --preserve-alt-text/--no-preserve-alt-text overrides the user's
    # configured default (`idt config --set preserve_alt_text=...`, on by default).
    preserve_alt_text = (
        args.preserve_alt_text if args.preserve_alt_text is not None else cfg.preserve_alt_text
    )
    n_alt = sum(1 for i in result.items if i.alt_text)
    if n_alt and not args.quiet:
        suffix = " (saved as a description)" if preserve_alt_text else ""
        print(f"Alt texts: {n_alt} images had existing alt text from the site{suffix}")

    # Record alt text as its own description before describing, so it shows up in
    # history alongside the AI-generated one — filtered to reject bare filenames
    # used as alt text (matches the old GUI's "Website Alt Text" heuristic).
    if preserve_alt_text:
        from idt_core.workspace import WorkspaceDescription
        for item in result.items:
            alt = item.alt_text
            if alt and len(alt) >= 3 and " " in alt:
                item.add_description(WorkspaceDescription.create(
                    text=alt, model="Website Alt Text", provider="website", prompt_name="alt_text",
                ))
                ws.save_item(item)

    # Auto-describe the downloaded images if requested
    if args.describe and result.downloaded > 0:
        print()
        from idt_core.pipeline import WorkspacePipeline, RunOptions
        from idt_core.progress import Progress

        # Only inherit provider/model from the workspace once it has a real
        # description history (same guard cmd_describe uses).
        provider_name, model = _choose_provider_and_model(args, ws, cfg)
        prompt_name, prompt_text = _resolve_prompt(args, ws.defaults if ws.has_any_descriptions else None, provider_name)
        provider = _make_provider(provider_name, model, args.ollama_host,
                              options=_generation_options(args, provider_name))

        if not args.quiet:
            print(f"Describing {result.downloaded} images with {provider_name} / {model}...")
            print()

        options = RunOptions(
            prompt_name=prompt_name,
            prompt_text=prompt_text,
            extract_metadata=False,  # downloaded images don't have EXIF
            # Freshly downloaded images should always get an AI description,
            # even when a "Website Alt Text" description was just seeded above
            # (otherwise the undescribed-only queue would skip every image whose
            # alt text we preserved). Scoped to just this batch via run_items(),
            # so it never touches other, already-described images sharing this
            # workspace.
            redescribe=args.redescribe,
        )
        progress = Progress(total=result.downloaded, quiet=args.quiet)
        described = errors = 0
        pipeline = WorkspacePipeline(ws, provider)

        for event in pipeline.run_items(result.items, options):
            if event.skipped:
                progress.skip(event.item.display_name, event.error)
            elif event.success:
                described += 1
                progress.update(event.item.display_name, success=True)
            else:
                errors += 1
                progress.update(event.item.display_name, success=False, error=event.error)

        progress.summary(described=described, errors=errors, skipped=pipeline.skipped,
                     not_tried=pipeline.not_tried)
        _report_halt(pipeline, ws, redescribe=args.redescribe)

        if described > 0:
            ws.record_described_with(provider_name, model)
            ws.save_manifest()

        if described > 0 and args.embed:
            print()
            _do_embed_workspace(ws, force=False, dry_run=False, quiet=args.quiet)

        return _describe_exit_code(described, errors)
    return EXIT_OK


# ------------------------------------------------------------------ #
# video                                                                #
# ------------------------------------------------------------------ #

def cmd_video(args):
    """
    Extract frames from video files and optionally describe them.

    idt video ~/Movies/concert.mp4 --interval 5 --describe
    idt video ~/Movies/events/ --scene 30 --describe --prompt detailed
    """
    from idt_core.video import VideoExtractionOptions, scan_videos
    from idt_core.scanner import is_video

    source = Path(args.source).resolve()
    if not source.exists():
        print(f"Error: not found: {source}", file=sys.stderr)
        sys.exit(1)

    # Frames and descriptions land in a .idtw workspace under the workspace root
    # (~/Documents/idt), the same model idt describe uses — never a sibling .idt/.
    ws = _open_or_create_workspace(
        source if source.is_dir() else source.parent, getattr(args, "workspace", None)
    )

    # Find videos to process
    if source.is_file():
        if not is_video(source):
            print(f"Error: not a video file: {source}", file=sys.stderr)
            sys.exit(1)
        videos = [source]
    else:
        videos = list(scan_videos(source))
        if not videos:
            print(f"No video files found in: {source}", file=sys.stderr)
            sys.exit(1)

    mode = "scene" if args.scene else "interval"
    opts = VideoExtractionOptions(
        mode=mode,
        interval_seconds=args.interval,
        scene_threshold=args.scene,
        max_frames=args.max_frames,
    )

    if not args.quiet:
        print(f"Source:    {source}")
        print(f"Workspace: {ws.path}")
        print(f"Videos:    {len(videos)}")
        print(f"Mode:      {mode}  ({'every ' + str(args.interval) + 's' if mode == 'interval' else 'threshold ' + str(args.scene)})")
        print()

    all_frame_items = []
    videos_ok = videos_failed = 0
    for video in videos:
        if not args.quiet:
            print(f"  Extracting frames: {video.name}")
        try:
            frame_items = _extract_one_video_into_workspace(ws, video, opts, source)
            all_frame_items.extend(frame_items)
            videos_ok += 1
            if not args.quiet:
                where = (Path(frame_items[0].source_path).parent if frame_items
                         else ws.derived_dir("frames"))
                note = _frames_note(frame_items)
                print(f"    {len(frame_items)} frames{note} -> {where}")
        except ImportError as e:
            print(f"Error: {e}", file=sys.stderr)
            print("Install with: pip install opencv-python", file=sys.stderr)
            sys.exit(1)
        except Exception as e:
            videos_failed += 1
            print(f"  Error processing {video.name}: {e}", file=sys.stderr)

    total_frames = len(all_frame_items)
    if not args.quiet:
        print(f"\nExtracted {total_frames} frames total.")

    if args.describe and total_frames > 0:
        print()
        from idt_core.pipeline import WorkspacePipeline, RunOptions
        from idt_core.progress import Progress
        from idt_core.config import UserConfig

        user_cfg = UserConfig.load()
        provider_name, model = _choose_provider_and_model(args, ws, user_cfg)
        prompt_name, prompt_text = _resolve_prompt(args, ws.defaults if ws.has_any_descriptions else None, provider_name)
        provider = _make_provider(provider_name, model, args.ollama_host,
                              options=_generation_options(args, provider_name))

        if not args.quiet:
            print(f"Describing {total_frames} frames with {provider_name} / {model}...")
            print()

        ws.record_prompt(provider_name, prompt_name)
        ws.save_manifest()

        options = RunOptions(
            prompt_name=prompt_name,
            prompt_text=prompt_text,
            extract_metadata=False,  # extracted frames carry no EXIF
            redescribe=args.redescribe,
        )
        progress = Progress(total=total_frames, quiet=args.quiet)
        described = errors = 0
        pipeline = WorkspacePipeline(ws, provider)
        for event in pipeline.run_items(all_frame_items, options):
            if event.skipped:
                progress.skip(event.item.display_name, event.error)
            elif event.success:
                described += 1
                progress.update(event.item.display_name, success=True)
            else:
                errors += 1
                progress.update(event.item.display_name, success=False, error=event.error)
        progress.summary(described=described, errors=errors, skipped=pipeline.skipped,
                     not_tried=pipeline.not_tried)
        _report_halt(pipeline, ws, redescribe=args.redescribe)

        if described > 0:
            ws.record_described_with(provider_name, model)
            ws.save_manifest()

        # A video whose frames couldn't be extracted is a failure too.
        return _describe_exit_code(described, errors + videos_failed)
    if args.describe:
        # Nothing to describe: fails only if a video couldn't be read.
        return _describe_exit_code(0, videos_failed)
    return _describe_exit_code(videos_ok, videos_failed)


# ------------------------------------------------------------------ #
# status                                                               #
# ------------------------------------------------------------------ #

def cmd_status(args):
    source = Path(args.source).resolve()

    # If given a parent dir, scan for all workspaces/projects underneath it
    if args.all:
        _cmd_status_all(source, args)
        return

    ws = _find_workspace(args.source)
    if ws is not None:
        st = ws.status()
        if args.json_out:
            print(json.dumps(st, indent=2, ensure_ascii=False))
            return
        pct = int(st["described"] / st["total"] * 100) if st["total"] else 0
        print(f"Workspace:   {st['path']}")
        if st["sources"]:
            print(f"Sources:     {', '.join(st['sources'])}")
        print(f"Total:       {st['total']}")
        print(f"Described:   {st['described']}  ({pct}%)")
        print(f"Remaining:   {st['undescribed']}")
        if ws.cli_commands:
            print()
            print("Commands run:")
            for entry in ws.cli_commands:
                ts = entry.get("timestamp", "")[:16].replace("T", " ")
                print(f"  [{ts}]  {entry.get('command', '')}")
        return

    # Legacy fallback: an old sibling .idt/ project
    from idt_core.project import Project
    if not source.is_dir():
        print(f"Error: no workspace found at: {source}", file=sys.stderr)
        sys.exit(1)
    project = Project.open(source)
    st = project.status()
    if args.json_out:
        print(json.dumps(st, indent=2, ensure_ascii=False))
        return
    pct = int(st["described"] / st["total"] * 100) if st["total"] else 0
    print(f"Source:      {st['source']}")
    print(f"Project:     {st['idt_dir']}  (legacy .idt — re-run 'idt describe' to migrate)")
    print(f"Total:       {st['total']}")
    print(f"Described:   {st['described']}  ({pct}%)")
    print(f"Remaining:   {st['undescribed']}")


def _cmd_status_all(root: Path, args) -> None:
    """Find all .idtw bundles (and legacy .idt/ projects) under root and summarize them."""
    from idt_core.project import Project
    from idt_core.workspace import Workspace

    rows = []

    # New-style .idtw bundles
    for bundle in sorted(root.rglob("*.idtw")):
        if not Workspace.is_bundle(bundle):
            continue
        try:
            # The same fields as `idt status --json` gives for one workspace (#470).
            rows.append(Workspace.open(bundle).status())
        except Exception:
            continue

    # Legacy sibling .idt/ projects
    for idt_dir in sorted(root.rglob("*.idt")):
        source = idt_dir.parent / idt_dir.stem
        if not source.is_dir():
            continue
        try:
            st = Project.open(source).status()
            rows.append(st)
        except Exception:
            continue

    if not rows:
        print(f"No IDT workspaces found under: {root}")
        return

    if args.json_out:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return

    total_images = sum(r["total"] for r in rows)
    total_desc = sum(r["described"] for r in rows)
    print(f"Projects found: {len(rows)}  under {root}")
    print(f"Total images:   {total_images}  Described: {total_desc}  ({int(total_desc/total_images*100) if total_images else 0}%)")
    print()
    for r in rows:
        pct = int(r["described"] / r["total"] * 100) if r["total"] else 0
        # A workspace row names its bundle; a legacy .idt row, its source folder.
        label = r.get("name") or Path(r["source"]).name
        print(f"  {label:40s}  {r['described']:5d}/{r['total']:5d}  {pct:3d}%")


# ------------------------------------------------------------------ #
# show                                                                 #
# ------------------------------------------------------------------ #

def cmd_show(args):
    target = Path(args.target).resolve()

    if target.is_file():
        _show_file(target, args)
    elif target.is_dir() or Path(args.target).suffix.lower() == ".idtw":
        _show_directory(target, args)
    else:
        print(f"Error: not found: {target}", file=sys.stderr)
        sys.exit(1)


def _show_file(target: Path, args):
    from idt_core.workspace import Workspace
    from idt_core.project import Project
    from idt_core.image_item import ImageItem

    # Prefer a .idtw bundle.  Walk up the tree checking two things each level:
    # 1. Whether candidate itself is a bundle (target is inside the bundle's images/)
    # 2. Whether a sibling bundle exists whose items reference this file as source_path
    candidate = target.parent
    keys = _original_keys(target, getattr(args, "target", None))
    while True:
        # Case 1: target lives inside a bundle (e.g. 09.idtw/images/photo.jpg)
        if Workspace.is_bundle(candidate):
            ws = Workspace.open(candidate)
            for item in ws.items():
                if item.image == target.name:
                    _print_item(item, args)
                    return
        # Case 2: sibling bundle whose workspace was created from the same source folder
        sibling = candidate.parent / (candidate.name + ".idtw")
        # Matched on the original's path only: the same file name in another of
        # the folder's subfolders is a different picture.
        if Workspace.is_bundle(sibling):
            item = _item_for_original(Workspace.open(sibling), keys)
            if item is not None:
                _print_item(item, args)
                return
        # Legacy sibling .idt/ project
        idt_dir = candidate.parent / (candidate.name + ".idt")
        if idt_dir.is_dir():
            project = Project.open(candidate)
            sidecar = project.sidecar_path(target)
            if sidecar.exists():
                _print_item(ImageItem.load(sidecar), args)
                return
        if candidate == candidate.parent:
            break
        candidate = candidate.parent

    # Last resort: the workspace is at a mirrored location under the workspace root
    # (~/Documents/idt/<folder>.idtw), named after the folder that was described,
    # which may be any ancestor of the picture: describing Photos takes in
    # Photos/nested/outdoor.png. Try each ancestor's workspace, and match on the
    # picture's original path only. A workspace is named after a folder's leaf
    # name alone, so the one found for "nested" may be another folder's entirely;
    # matching on file name too printed a different picture's description.
    item = _find_in_mirrored_workspaces(target, keys)
    if item is not None:
        _print_item(item, args)
        return

    if not args.quiet:
        print(f"No description found for: {target.name}", file=sys.stderr)
    sys.exit(1)


def _path_key(p) -> str:
    """A path as a workspace records an original (absolute, links not resolved),
    in the case the OS compares in."""
    import os
    return os.path.normcase(os.path.abspath(str(p)))


def _original_keys(target: Path, typed: Optional[str] = None) -> set:
    """The ways a workspace may have recorded ``target`` as an original.

    ``typed`` is the path as the user gave it: originals are recorded by absolute
    path without resolving links, so a mapped drive (which resolves to its UNC
    path) still matches the way it was described."""
    keys = {_path_key(target)}
    if typed:
        keys.add(_path_key(Path(typed).expanduser()))
    return keys


def _item_for_original(ws, keys: set):
    """The item in ``ws`` whose original is one of ``keys`` (_original_keys), or None."""
    for item in ws.items():
        if item.source_path and _path_key(item.source_path) in keys:
            return item
    return None


def _find_in_mirrored_workspaces(target: Path, keys: set):
    """The workspace item whose original is ``target`` (``keys``, from
    _original_keys), from the workspace of ``target``'s folder or of any folder
    above it; None if there's none."""
    seen = set()
    folder = target.parent
    while True:
        ws = _find_workspace(str(folder))
        if ws is not None and _path_key(ws.path) not in seen:
            seen.add(_path_key(ws.path))
            item = _item_for_original(ws, keys)
            if item is not None:
                return item
        if folder == folder.parent:
            return None
        folder = folder.parent


def _show_directory(target: Path, args):
    # Prefer a .idtw bundle (the target itself, or its sibling)
    ws = _find_workspace(str(target))
    if ws is not None:
        items = [i for i in ws.items() if i.described]
        if not items:
            if not args.quiet:
                print("No described images in this workspace yet.")
                print(f"Run:  idt describe {target}")
            return
        for item in items:
            _print_item(item, args)
            if not args.json_out:
                print()
        return

    # Legacy fallback
    from idt_core.project import Project
    project = Project.open(target)
    items = list(project.described())
    if not items:
        if not args.quiet:
            print("No described images in this project yet.")
            print(f"Run:  idt describe {target}")
        return

    for item in items:
        _print_item(item, args)
        if not args.json_out:
            print()


def _desc_when(desc) -> str:
    """Timestamp accessor that works for both Description (.timestamp) and
    WorkspaceDescription (.created)."""
    return getattr(desc, "timestamp", None) or getattr(desc, "created", "") or ""


def _stored_provider(name):
    from idt_core.providers.registry import stored_name

    return stored_name(name)


def _print_item(item, args):
    from idt_core.description_text import strip_usage_line

    desc = item.active_description
    # ImageDescriber appends a "[Token Usage: ... | Time: ...]" line to the
    # text it stores; it stays in ImageDescriber, not in what idt shows.
    text = strip_usage_line(desc.text) if desc else None
    if args.json_out:
        out = {
            "file": item.display_name,
            "source": str(item.source_path),
            "described": item.described,
            "description": text,
            "model": desc.model if desc else None,
            # One name per provider, as the exports and combine (#464).
            "provider": _stored_provider(desc.provider) if desc else None,
            "timestamp": _desc_when(desc) if desc else None,
            "metadata_context": desc.metadata_context if desc else None,
        }
        if item.metadata:
            out["metadata"] = item.metadata
        if item.alt_text:
            out["alt_text"] = item.alt_text
        print(json.dumps(out, ensure_ascii=False))
        return

    if not desc:
        print(f"{item.display_name}: not described")
        return

    print(f"File:      {item.display_name}")
    from idt_core.providers.registry import display_name

    print(f"Model:     {desc.model}  ({display_name(desc.provider)})")
    if desc.metadata_context:
        print(f"Context:   {desc.metadata_context}")
    if item.alt_text:
        print(f"Alt text:  {item.alt_text}")
    when = _desc_when(desc)
    if when:
        print(f"Date:      {when[:10]}")
    if desc.output_tokens:
        print(f"Tokens:    {desc.output_tokens} out")
    print()
    print(text)


# ------------------------------------------------------------------ #
# embed                                                                #
# ------------------------------------------------------------------ #

def _do_embed_workspace(ws, force: bool, dry_run: bool, quiet: bool, out=None) -> None:
    """Embed each described image's active description into a copy in <bundle>/embedded/."""
    from datetime import datetime, timezone
    from idt_core.embedder import embed_image_file

    out_dir = ws.path / "embedded"
    described = [i for i in ws.items() if i.described]
    pending = [i for i in described if force or not i.embedded_at]

    n = 0
    from idt_core.scanner import is_heic

    errors = []
    for item in pending:
        desc = item.active_description
        if not desc:
            continue
        if dry_run:
            n += 1
            continue
        try:
            src = ws.image_path(item)
            orig_name = Path(item.source_path).name if item.source_path else item.image
            sub = item.subfolder
            if is_heic(src):
                converted = ws.derived_dir("converted") / Path(item.image).with_suffix(".jpg").name
                if converted.exists():
                    src = converted
                out_name = Path(orig_name).stem + ".jpg"
            else:
                out_name = orig_name
            dst = out_dir / sub / out_name if (sub and sub not in (".", "")) else out_dir / out_name
            embed_image_file(src, desc.text, dst)
            item.embedded_at = datetime.now(timezone.utc).isoformat()
            ws.save_item(item)
            n += 1
        except Exception as exc:
            errors.append(f"{item.display_name}: {exc}")

    out = out or sys.stdout
    verb = "Would embed" if dry_run else "Embedded"
    print(f"{verb} {n} image{'s' if n != 1 else ''}.", end="", file=out)
    if errors:
        print(f"  {len(errors)} error(s).", end="", file=out)
    print(file=out)
    if not dry_run and not quiet and n > 0:
        print(f"Embedded copies: {out_dir}", file=out)


def cmd_embed(args):
    source = Path(args.source).resolve()
    ws = _find_workspace(args.source)
    if ws is None and not source.is_dir():
        print(f"Error: not a workspace or directory: {source}", file=sys.stderr)
        sys.exit(1)
    if ws is None:
        # Source folder given but no bundle exists yet — describe must run first
        print("No workspace found. Run 'idt describe' on this folder first.")
        return

    described = [i for i in ws.items() if i.described]
    if not described:
        print("No described images found. Run 'idt describe' first.")
        return

    if not args.quiet:
        pending = [i for i in described if args.force or not i.embedded_at]
        already = len(described) - len(pending)
        print(f"Workspace: {ws.path}")
        print(f"Output:    {ws.path / 'embedded'}")
        print(f"To embed:  {len(pending)}")
        if already:
            print(f"Already embedded: {already}  (use --force to re-embed)")
        if args.dry_run:
            print("\nDry run — no files will be written.")
        print()

    _do_embed_workspace(ws, force=args.force, dry_run=args.dry_run, quiet=args.quiet)


# ------------------------------------------------------------------ #
# export                                                               #
# ------------------------------------------------------------------ #

def cmd_export(args):
    fmt = args.format
    ws = _find_workspace(args.source)

    try:
        if ws is not None:
            from idt_core.exporter import (
                export_workspace_html, export_workspace_csv, export_workspace_txt,
            )
            exporters = {"html": export_workspace_html, "csv": export_workspace_csv,
                         "txt": export_workspace_txt}
            if fmt not in exporters:
                print(f"Unknown format: {fmt!r}", file=sys.stderr)
                sys.exit(1)
            out = exporters[fmt](ws)
        else:
            # Legacy .idt/ project fallback
            from idt_core.project import Project
            from idt_core.exporter import export_html, export_csv, export_txt
            source = Path(args.source).resolve()
            if not source.is_dir():
                print(f"Error: no workspace found at: {source}", file=sys.stderr)
                sys.exit(1)
            project = Project.open(source)
            exporters = {"html": export_html, "csv": export_csv, "txt": export_txt}
            if fmt not in exporters:
                print(f"Unknown format: {fmt!r}", file=sys.stderr)
                sys.exit(1)
            out = exporters[fmt](project)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    print(str(out)) if args.quiet else print(f"Exported {fmt.upper()}: {out}")


# ------------------------------------------------------------------ #
# combine                                                              #
# ------------------------------------------------------------------ #

def _photo_date(item, desc=None) -> str:
    """When the picture was taken, as ISO text, for `combine --sort date`
    (#463). In order: the date `idt describe` recorded on the item (EXIF
    DateTimeOriginal, then DateTimeDigitized, then DateTime, then the file's
    modified time); the same date ImageDescriber recorded with the
    description (it keeps it in the description's metadata, which a bundle
    holds in ``extra``); an EXIF date or modified time an older ImageDescriber
    saved on the item; the picture file's modified time. "" when there's none
    (the file is gone)."""
    from datetime import datetime

    meta = getattr(item, "metadata", None)
    if isinstance(meta, dict) and meta.get("datetime_iso"):
        return str(meta["datetime_iso"])
    for holder in (getattr(desc, "extra", None), getattr(desc, "metadata", None)):
        if isinstance(holder, dict):
            inner = holder.get("metadata", holder)
            if isinstance(inner, dict) and inner.get("datetime_iso"):
                return str(inner["datetime_iso"])
    if getattr(item, "exif_datetime", None):
        return str(item.exif_datetime)
    mtime = getattr(item, "file_mtime", None)
    if not isinstance(mtime, (int, float)):
        # --no-metadata runs, downloads and video frames record no date.
        try:
            mtime = Path(item.source_path).stat().st_mtime
        except (OSError, TypeError, ValueError, AttributeError):
            mtime = None
    if isinstance(mtime, (int, float)):
        try:
            return datetime.fromtimestamp(mtime).isoformat()
        except (OverflowError, OSError, ValueError):
            pass
    return ""


def _tsv_field(value):
    """A TSV field on one line: each run of line breaks and tabs becomes one
    space. Backslashes are left alone, so Windows paths read as they are; CSV
    is the format that keeps a description's line breaks."""
    if not isinstance(value, str) or not _TSV_BREAKS.search(value):
        return value
    return re.sub(f" *(?:{_TSV_BREAKS.pattern})+ *", " ", value).strip()


#: Tab, and every character str.splitlines() breaks a line at.
_TSV_BREAKS = re.compile(r"[\t\n\v\f\r\x1c-\x1e\x85\u2028\u2029]")


def cmd_combine(args):
    """
    Merge descriptions from multiple .idt/ projects into a single CSV or TSV.

    Walks the input directory looking for *.idt/ project mirrors.
    Useful for building a complete picture across many directories.

    idt combine ~/Pictures/ --output all_descriptions.csv
    idt combine ~/Pictures/ --format tsv | sort -k3 > sorted.tsv
    """
    import csv
    from idt_core.description_text import strip_usage_line
    from idt_core.project import Project
    from idt_core.providers.registry import stored_name
    from idt_core.workspace import Workspace

    root = Path(args.directory).resolve()
    if not root.is_dir():
        print(f"Error: not a directory: {root}", file=sys.stderr)
        sys.exit(1)

    rows = []

    def _add(item, desc, container):
        rows.append({
            "file": item.display_name,
            "source_path": str(item.source_path),
            "workspace": str(container),
            "description": strip_usage_line(desc.text),
            "model": desc.model,
            "provider": stored_name(desc.provider),   # one name per provider (#464)
            "prompt_name": desc.prompt_name,
            "timestamp": _desc_when(desc),
            "metadata_context": desc.metadata_context or "",
            "input_tokens": desc.input_tokens or "",
            "output_tokens": desc.output_tokens or "",
            "alt_text": getattr(item, "alt_text", "") or "",
            "photo_date": _photo_date(item, desc),
        })

    # New-style .idtw bundles
    for bundle in sorted(root.rglob("*.idtw")):
        if not Workspace.is_bundle(bundle):
            continue
        try:
            ws = Workspace.open(bundle)
            for item in ws.items():
                if item.described:
                    _add(item, item.active_description, bundle)
        except Exception as e:
            print(f"Warning: could not read {bundle}: {e}", file=sys.stderr)

    # Legacy .idt/ projects
    for idt_dir in sorted(root.rglob("*.idt")):
        source = idt_dir.parent / idt_dir.stem
        if not source.is_dir():
            continue
        try:
            for item in Project.open(source).described():
                if item.active_description:
                    _add(item, item.active_description, source)
        except Exception as e:
            print(f"Warning: could not read {idt_dir}: {e}", file=sys.stderr)

    if not rows:
        print(f"No described images found under: {root}")
        return

    sort_key = args.sort
    if sort_key == "date":
        # When the photo was taken (#463); pictures with no date go last, and
        # pictures taken at the same moment in the order they were described.
        rows.sort(key=lambda r: (not r["photo_date"], r["photo_date"], r["timestamp"]))
    elif sort_key == "file":
        rows.sort(key=lambda r: r["file"].lower())
    else:
        rows.sort(key=lambda r: r["timestamp"])

    delimiter = "\t" if args.format == "tsv" else ","
    if args.format == "tsv":
        # One record per line, so `sort` and `cut` work on it (#462). CSV keeps
        # line breaks inside its quoted fields, as the format allows.
        rows = [{k: _tsv_field(v) for k, v in row.items()} for row in rows]

    # TSV has no quoting: a description quoting a sign ("Open") is written as
    # it reads, not wrapped in quotes with the inner ones doubled.
    style = (dict(delimiter="\t", quoting=csv.QUOTE_NONE, quotechar=None)
             if args.format == "tsv" else dict(delimiter=delimiter))

    def _write(stream, lineterminator="\r\n"):
        writer = csv.DictWriter(stream, fieldnames=list(rows[0].keys()),
                                lineterminator=lineterminator, **style)
        writer.writeheader()
        writer.writerows(rows)

    if args.output:
        out_path = Path(args.output).resolve()
        with open(out_path, "w", newline="", encoding="utf-8") as f:
            # TSV is for line tools, which would keep a CR on the last column;
            # CSV keeps its standard CR LF.
            _write(f, lineterminator="\n" if args.format == "tsv" else "\r\n")
        print(f"Combined {len(rows)} descriptions → {out_path}")
    else:
        # Text-mode stdout turns "\n" into the system's line ending; "\r\n" came
        # out as CR CR LF on Windows and left a CR on each line elsewhere.
        _write(sys.stdout, lineterminator="\n")


# ------------------------------------------------------------------ #
# models                                                               #
# ------------------------------------------------------------------ #

def _api_model_results(provider: str, args) -> dict:
    """Model listing for one of the API-backed providers (Claude, OpenAI).

    Cache-first, like every picker: whatever the catalog already knows is the
    answer, and a refresh is attempted only when the cache has expired or
    ``--refresh`` asked for one. That keeps `idt models` fast on the common path
    and, more importantly, keeps it working with no network at all.
    """
    from idt_core.keys import ENV_VARS, key_source, resolve_api_key
    from idt_core.providers import catalog

    if not resolve_api_key(provider):
        # Resolved through keys.py rather than os.environ: this used to check
        # the environment variable directly and so reported "no key" for anyone
        # whose key lived in the Windows Credential Manager or the config file.
        return {"status": "no_key", "models": [], "details": [],
                "env_var": ENV_VARS.get(provider, "")}

    refreshed = None
    if getattr(args, "refresh", False):
        catalog.invalidate(provider)
        refreshed = catalog.refresh_models(
            provider, include_all=getattr(args, "all_models", False), force=True
        )
    elif catalog.is_stale(provider):
        refreshed = catalog.refresh_if_stale(
            provider, include_all=getattr(args, "all_models", False)
        )

    entries = catalog.cached_models(provider)
    return {
        "status": "live" if refreshed is not None else "cached",
        "models": [entry.id for entry in entries],
        "details": [
            {
                "id": entry.id,
                "name": entry.name,
                "source": entry.source,
                "context_window": entry.context_window,
                "max_output": entry.max_output,
                "recommended": entry.recommended,
            }
            for entry in entries
        ],
        "key_source": key_source(provider) or "",
    }


def cmd_models(args):
    """
    Check which AI models are available.

    idt models                      — check all providers
    idt models --provider ollama    — list Ollama models
    idt models --provider anthropic — list Claude models for this account
    idt models --provider claude-code — Claude on your subscription
    idt models --provider codex     — OpenAI models on your ChatGPT subscription
    idt models --provider apple     — Apple Intelligence on this Mac
    idt models --provider Windows-AI — Windows AI on this Copilot+ PC
    idt models --refresh            — ignore the cache and ask the APIs now
    idt models --all                — skip the OpenAI chat-model filter
    """
    results = {}

    # Ollama
    if not args.provider or args.provider == "ollama":
        try:
            from idt_core.providers.ollama import OllamaProvider, DEFAULT_MODEL
            provider_inst = OllamaProvider(model=DEFAULT_MODEL, host=args.ollama_host)
            models = provider_inst.list_models(raise_errors=True)
            results["ollama"] = {"status": "ok", "models": models}
        except ConnectionError:
            # The client's ConnectionError: nothing answered at the host (#466).
            from idt_core.providers.ollama import _resolve_host
            host = _resolve_host(args.ollama_host)
            results["ollama"] = {
                "status": "unavailable", "models": [],
                "error": f"not running at {host}. Start Ollama, or install it from "
                         "https://ollama.com/download.",
            }
        except Exception as e:
            results["ollama"] = {"status": "error", "error": str(e)}

    # Anthropic / OpenAI. Both go through the model catalog, which asks the
    # provider's own /v1/models endpoint and merges the answer with our curated
    # metadata (issue #267).
    for name, canonical in (("anthropic", "claude"), ("openai", "openai")):
        if args.provider and args.provider != name:
            continue
        try:
            results[name] = _api_model_results(canonical, args)
        except Exception as e:                                  # noqa: BLE001
            results[name] = {"status": "error", "error": str(e), "models": []}

    # Claude Code: no model listing to fetch -- the CLI resolves tier aliases --
    # but whether it is installed and signed in to a subscription is exactly
    # what someone running this wants to know.
    if not args.provider or args.provider == "claude-code":
        results["claude-code"] = _claude_code_model_results()

    # Codex: whether it is installed and signed in to ChatGPT, and the models
    # its app-server lists (cached for a day, like Claude's and OpenAI's).
    if not args.provider or args.provider == "codex":
        results["codex"] = _codex_model_results(args)

    # Apple Intelligence: one on-device model and nothing to fetch, but whether
    # this Mac can run it -- macOS version, the license, Apple Intelligence
    # being switched on -- is the whole question someone is asking here.
    if not args.provider or args.provider == "apple":
        results["apple"] = _apple_model_results()

    # Windows AI: the same question for a Copilot+ PC -- Windows, the helper, the NPU,
    # the feature switched on. Its "models" are its four description kinds.
    if not args.provider or args.provider == "windows-ai":
        results["windows-ai"] = _windows_ai_model_results()

    if args.json_out:
        print(json.dumps(results, indent=2))
        return

    from idt_core.providers.registry import typed_name

    for key, info in results.items():
        provider = typed_name(key)
        status = info["status"]
        models = info.get("models", [])
        if status == "ok":
            print(f"\n{provider} ({len(models)} models available):")
            for m in models:
                print(f"    {m}")
            if info.get("note"):
                print(f"    ({info['note']})")
        elif status in ("live", "cached"):
            freshness = "from the API" if status == "live" else "cached"
            print(f"\n{provider} ({len(models)} models, {freshness}):")
            for detail in info.get("details", []):
                label = detail["name"] or detail["id"]
                notes = []
                if detail["source"] == "live":
                    notes.append("new — details unknown")
                if detail["recommended"]:
                    notes.append("recommended")
                suffix = f"  ({', '.join(notes)})" if notes else ""
                if label != detail["id"]:
                    print(f"    {detail['id']}  —  {label}{suffix}")
                else:
                    print(f"    {detail['id']}{suffix}")
        elif status == "no_key":
            env_var = info.get("env_var") or "the provider's API key"
            print(f"\n{provider}: no API key ({env_var} not set)")
        elif status == "unavailable":
            print(f"\n{provider}: {info.get('error', 'not available')}")
        else:
            print(f"\n{provider}: error — {info.get('error', 'unknown')}")


def _claude_code_model_results() -> dict:
    """``idt models`` entry for Claude Code: its models, and whether it can run."""
    from idt_core.providers.claude_code import (
        CLAUDE_CODE_MODELS, ClaudeCodeError, check_subscription, is_available,
        missing_message,
    )

    if not is_available():
        # Names the fix: not installed, or an older npm install IDT can't run.
        return {"status": "unavailable", "models": [], "error": missing_message()}
    try:
        check_subscription(force=True)
    except ClaudeCodeError as exc:
        return {"status": "unavailable", "models": [], "error": str(exc)}
    return {"status": "ok", "models": list(CLAUDE_CODE_MODELS)}


def _codex_model_results(args) -> dict:
    """``idt models`` entry for Codex: whether it can run, and its models."""
    from idt_core.providers import catalog
    from idt_core.providers.codex import CodexError, check_subscription, is_available, \
        missing_message

    if not is_available():
        return {"status": "unavailable", "models": [], "error": missing_message()}
    try:
        check_subscription()
    except CodexError as exc:
        return {"status": "unavailable", "models": [], "error": str(exc)}
    if getattr(args, "refresh", False):
        catalog.invalidate("codex")
        catalog.refresh_models("codex", force=True)
    else:
        catalog.refresh_if_stale("codex")
    entries = catalog.cached_models("codex")
    if not entries:
        return {"status": "unavailable", "models": [],
                "error": "Codex is signed in, but its model list couldn't be read. "
                         "Try again with: idt models --provider codex --refresh"}
    result = {"status": "ok", "models": [entry.id for entry in entries]}
    default = next((entry.id for entry in entries if entry.recommended), "")
    if default:
        result["note"] = f"{default} is Codex's default"
    return result


def _windows_ai_model_results() -> dict:
    """``idt models`` entry for Windows AI: whether this PC can run it."""
    from idt_core.providers.windows_ai import (
        WINDOWS_AI_MODELS, WindowsAIError, check_ready, is_available,
    )

    if not is_available():
        return {"status": "unavailable", "models": [],
                "error": "Windows AI needs a Copilot+ PC with Windows 11 24H2 or later. "
                         "IDT's installer sets it up on one"}
    try:
        report = check_ready()
    except WindowsAIError as exc:
        return {"status": "unavailable", "models": [], "error": str(exc)}
    result = {"status": "ok", "models": list(WINDOWS_AI_MODELS)}
    if report.get("state") != "Ready":
        result["note"] = "Windows gets the model ready on first use, downloading it if need be"
    return result


def _apple_model_results() -> dict:
    """``idt models`` entry for Apple Intelligence: whether this Mac can run it."""
    from idt_core.providers.apple import (
        APPLE_MODELS, AppleFMError, check_ready, is_available,
    )

    if not is_available():
        return {"status": "unavailable", "models": [],
                "error": "Apple Intelligence needs macOS 27 on an Apple Silicon Mac"}
    try:
        check_ready()
    except AppleFMError as exc:
        return {"status": "unavailable", "models": [], "error": str(exc)}
    return {"status": "ok", "models": list(APPLE_MODELS)}


# ------------------------------------------------------------------ #
# chat                                                                 #
# ------------------------------------------------------------------ #

def _chat_default_model(provider: str) -> str:
    """Canonical default model for a provider.

    For the API providers this is the module default, *if the account still has
    it*. A hardcoded default that the provider has since retired is the exact
    failure issue #267 is about: it looks fine until the first request comes back
    as an API error. When the catalog knows the default is gone, the first
    recommended model that does exist is used instead.
    """
    if provider == "claude-code":
        from idt_core.providers.claude_code import DEFAULT_MODEL

        return DEFAULT_MODEL
    if provider == "apple":
        from idt_core.providers.apple import DEFAULT_MODEL

        return DEFAULT_MODEL
    if provider in ("claude", "openai"):
        if provider == "claude":
            from idt_core.providers.claude import DEFAULT_MODEL
        else:
            from idt_core.providers.openai_provider import DEFAULT_MODEL

        try:
            from idt_core.providers import catalog

            entries = catalog.cached_models(provider)
            if any(entry.id == DEFAULT_MODEL for entry in entries):
                return DEFAULT_MODEL
            for entry in entries:
                if entry.recommended:
                    return entry.id
            if entries:
                return entries[0].id
        except Exception:
            # The catalog is an improvement on the module default, never a
            # prerequisite for having one.
            pass
        return DEFAULT_MODEL
    from idt_core.providers.ollama import OllamaProvider, DEFAULT_MODEL
    try:
        # Chat-capable models, not vision-capable ones: this default is for
        # `idt chat`, where a text-only model is a perfectly good pick.
        available = OllamaProvider(model=DEFAULT_MODEL).list_chat_models()
        if available:
            return available[0]
    except Exception:
        # Ollama may not be running, or may not be installed at all. Fall
        # through to the module default so `idt chat --model X` still works
        # without a live service to enumerate.
        pass
    return DEFAULT_MODEL


#: The providers `idt chat` can talk to, by canonical name. "anthropic" is
#: accepted for Claude, as everywhere on the command line.
def _command_line_chat_providers() -> tuple:
    from idt_core.providers.registry import COMMAND_LINE_PROVIDERS, can_chat

    order = ("ollama", "claude", "claude-code", "openai", "apple")
    allowed = {p for p in COMMAND_LINE_PROVIDERS if can_chat(p)}
    return tuple(p for p in order if p in allowed) + tuple(sorted(allowed - set(order)))


_CHAT_PROVIDERS = _command_line_chat_providers()


def _chat_default_provider(quiet: bool = False) -> str:
    """The configured default provider when it can chat here, else Ollama (#472).
    `idt chat` used to start Ollama whatever the default was."""
    from idt_core.config import UserConfig
    from idt_core.providers.registry import capabilities_for, display_name

    try:
        configured = UserConfig.load().default_provider
    except Exception:                                            # noqa: BLE001
        return "ollama"
    canonical = capabilities_for(configured).provider
    if canonical in _CHAT_PROVIDERS:
        return canonical
    if (configured or "").strip() and not quiet:
        print(f"Note: the default provider, {display_name(configured)}, can't chat here, "
              "so idt chat is using Ollama. Use --provider to choose another.",
              file=sys.stderr)
    return "ollama"


def _chat_provider_or_exit(provider_name: str, resumed: bool = False) -> str:
    """The canonical name of a provider `idt chat` can use, or a usage error that
    says why not: one that only describes pictures says so, rather than argparse's
    list of choices (#472)."""
    from idt_core.providers.registry import capabilities_for, display_name, typed_name

    canonical = capabilities_for(provider_name).provider
    if canonical in _CHAT_PROVIDERS:
        return canonical
    choices = ", ".join(_CHAT_PROVIDERS)
    if resumed:
        # The name came from the saved conversation (IDT Chat offers MLX on a
        # Mac), not from what was typed.
        print(f"Error: this conversation used {display_name(provider_name)}, which idt chat "
              f"can't use. To continue it here, add --provider with one of {choices}.",
              file=sys.stderr)
        sys.exit(EXIT_USAGE)
    if canonical != "unknown" and not capabilities_for(canonical).chat:
        print(f"Error: {display_name(canonical)} can't chat; it only describes pictures. "
              f"idt chat works with {choices}.", file=sys.stderr)
    elif canonical != "unknown":
        print(f"Error: idt chat can't use {display_name(canonical)}. "
              f"It works with {choices}.", file=sys.stderr)
    else:
        print(f"Error: there's no provider called {typed_name(provider_name)!r}. "
              f"idt chat works with {choices}.", file=sys.stderr)
    sys.exit(EXIT_USAGE)


def _chat_stream_turn(engine, text, options, quiet=False, attachments=(),
                      show_thinking=False):
    """Run one turn, printing deltas as they arrive.

    Ctrl+C cancels the turn rather than the program: the generator is closed,
    the provider's stream is released, and whatever text arrived is kept.
    Returns True if the turn completed, False if it was cancelled or failed.
    """
    from idt_core.chat import (
        ChatCancelled, ChatDelta, ChatFailed, ChatFinished, ChatRetrying,
        ChatStarted, ChatThinking, ChatToolCall, ChatToolResult,
    )

    generator = engine.send(text, attachments, options)
    completed = False
    thinking_noted = False
    answered = False
    thought = False
    try:
        for event in generator:
            if isinstance(event, ChatDelta):
                answered = answered or bool(event.text.strip())
                sys.stdout.write(event.text)
                sys.stdout.flush()
            elif isinstance(event, ChatThinking):
                thought = thought or bool(event.text.strip())
                # Thinking goes to stderr so piping stdout still yields only
                # the answer. Without --show-thinking, one note explains the
                # silence instead of pages of scratch work.
                if show_thinking:
                    sys.stderr.write(event.text)
                    sys.stderr.flush()
                elif not thinking_noted and not quiet:
                    print("[thinking…]", file=sys.stderr)
                    thinking_noted = True
            elif isinstance(event, ChatStarted):
                if event.dropped_messages and not quiet:
                    print(
                        f"[dropped {event.dropped_messages} oldest turn(s) to fit "
                        f"the context window]",
                        file=sys.stderr,
                    )
            elif isinstance(event, ChatToolCall):
                if not quiet:
                    print(f"[{event.describe()}]", file=sys.stderr)
            elif isinstance(event, ChatToolResult):
                if not quiet and event.summary:
                    print(f"[{event.summary}]", file=sys.stderr)
            elif isinstance(event, ChatRetrying):
                print(
                    f"\n[{event.error} — retrying, attempt {event.attempt}]",
                    file=sys.stderr,
                )
            elif isinstance(event, ChatFailed):
                print(f"\nError: {event.error}", file=sys.stderr)
            elif isinstance(event, (ChatFinished, ChatCancelled)):
                completed = isinstance(event, ChatFinished)
                print()
                if completed and not answered:
                    # A reply with no text isn't an answer (#472). A thinking model
                    # can spend the whole --max-tokens budget thinking.
                    hint = (" It spent the reply thinking: a larger --max-tokens, or "
                            "--no-think, may help." if thought else "")
                    print(f"Error: the model finished without an answer.{hint}",
                          file=sys.stderr)
                    completed = False
    except KeyboardInterrupt:
        generator.close()
        print("\n[stopped — partial response kept]", file=sys.stderr)
    return completed


def cmd_chat(args):
    """
    Talk to an AI model from the terminal.

    idt chat                                   — interactive session
    idt chat --message "explain HEIC"          — one-shot
    idt chat --provider claude --system "Be terse."
    idt chat --provider claude-code            — Claude on your subscription
    idt chat --provider apple                  — Apple Intelligence, on this Mac
    idt chat --list                            — saved conversations
    idt chat --resume chat_a1b2c3              — continue one
    """
    from idt_core.chat import (
        ChatEngine, ChatOptions, ChatSession, DirectoryChatStore,
    )
    from idt_core.chat.providers import create_chat_provider
    from idt_core.keys import missing_key_message, requires_api_key, resolve_api_key
    from idt_core.providers.registry import capabilities_for

    store = None if args.no_save else DirectoryChatStore()

    if args.list_sessions:
        sessions = DirectoryChatStore().list_sessions()
        if not sessions:
            print("No saved conversations.")
            return
        print(f"{len(sessions)} saved conversation(s):\n")
        for session in sessions:
            turns = sum(1 for m in session.messages if m.role == "user")
            stamp = (session.modified or "")[:16].replace("T", " ")
            print(f"  {session.id}  {stamp}  {turns:>3} turn(s)  "
                  f"{session.display_title()}")
        return

    # Resume or start fresh.
    if args.resume:
        session = DirectoryChatStore().load(args.resume)
        if session is None:
            print(f"Error: no saved conversation with id {args.resume!r}",
                  file=sys.stderr)
            sys.exit(1)
    else:
        session = ChatSession()

    provider_name = (args.provider or session.provider
                     or _chat_default_provider(quiet=args.quiet))
    canonical = _chat_provider_or_exit(
        provider_name, resumed=bool(not args.provider and session.provider))

    model = args.model or (session.model if not args.provider else "") \
        or _chat_default_model(canonical)

    if args.system is not None:
        session.system_prompt = args.system

    api_key = resolve_api_key(canonical)
    if requires_api_key(canonical) and not api_key:
        print(f"Error: {missing_key_message(canonical)}", file=sys.stderr)
        sys.exit(1)

    provider = create_chat_provider(canonical, model, api_key)
    engine = ChatEngine(session, provider, store)

    web_search = bool(getattr(args, "web_search", False))
    if web_search:
        from idt_core.chat.tools import missing_web_key_message, web_search_available

        if canonical != "ollama":
            print("Warning: --web-search only works with --provider ollama; "
                  "ignoring it.", file=sys.stderr)
            web_search = False
        elif not web_search_available():
            # Warn now, at the prompt, rather than mid-answer via a failed
            # tool call — but keep going: the model can still chat without it.
            print(f"Warning: {missing_web_key_message()}", file=sys.stderr)

    temperature = args.temperature
    if temperature is not None and canonical in ("claude", "claude-code"):
        # Current Claude models do not use sampling parameters, and the
        # anthropic SDK removed the argument entirely in 1.0.0. Say so here
        # rather than letting the flag look like it did something.
        print("Warning: --temperature is not supported by Claude models; "
              "ignoring it.", file=sys.stderr)
        temperature = None

    options = ChatOptions(
        max_output_tokens=args.max_tokens,
        temperature=temperature,
        web_search=web_search,
        thinking=getattr(args, "thinking", None),
    )
    show_thinking = bool(getattr(args, "show_thinking", False))

    # Attachments, prepared through the same code the GUIs use so limits,
    # HEIC conversion and provider support behave identically everywhere.
    attachments = []
    if args.attach:
        from idt_core.chat import prepare_attachments

        attachments, _converted, errors = prepare_attachments(
            args.attach, canonical)
        for problem in errors:
            print(f"Warning: {problem}", file=sys.stderr)
        if not attachments and not args.message:
            print("Error: no attachments could be prepared", file=sys.stderr)
            sys.exit(1)

    # One-shot.
    if args.message:
        ok = _chat_stream_turn(engine, args.message, options, quiet=args.quiet,
                               attachments=attachments,
                               show_thinking=show_thinking)
        if store and not args.quiet:
            print(f"[saved as {session.id}]", file=sys.stderr)
        sys.exit(0 if ok else 1)

    # Interactive.
    print(f"idt chat — {canonical} / {model}")
    if session.messages:
        print(f"Resumed {session.id} ({len(session.messages)} messages)")
    print("Type your message and press Enter. Ctrl+C stops a reply; "
          "Ctrl+D or /quit exits.\n")

    while True:
        try:
            line = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        if line in ("/quit", "/exit"):
            break
        if line == "/system":
            print(session.system_prompt or "(no system prompt)")
            continue
        if line.startswith("/system "):
            session.system_prompt = line[len("/system "):].strip()
            print(f"[system prompt set]")
            continue
        if line == "/tokens":
            print(f"context {session.context_tokens:,} · "
                  f"billed {session.billed_tokens:,}")
            continue
        # Attachments ride along with the first message only; the model has
        # seen them by the second turn and re-sending would just re-upload.
        _chat_stream_turn(engine, line, options, quiet=args.quiet,
                          attachments=attachments,
                          show_thinking=show_thinking)
        attachments = []

    if store and session.messages:
        print(f"Saved as {session.id}", file=sys.stderr)


# ------------------------------------------------------------------ #
# watch                                                                #
# ------------------------------------------------------------------ #

def cmd_watch(args):
    import time
    from idt_core.workspace import source_relative_subfolder
    from idt_core.pipeline import WorkspacePipeline, RunOptions
    from idt_core.scanner import scan_images
    from idt_core.config import UserConfig

    source = Path(args.source).resolve()
    if not source.is_dir():
        print(f"Error: not a directory: {source}", file=sys.stderr)
        sys.exit(1)

    # New images described here land in a .idtw workspace under the workspace root
    # (~/Documents/idt), the same model idt describe uses — never a sibling .idt/.
    ws = _open_or_create_workspace(source, getattr(args, "workspace", None))
    args.geocode = bool(_resolve_geocode(args, ws))
    user_cfg = UserConfig.load()

    provider_name, model = _choose_provider_and_model(args, ws, user_cfg)
    prompt_name, prompt_text = _resolve_prompt(args, ws.defaults if ws.has_any_descriptions else None, provider_name)
    provider = _make_provider(provider_name, model, args.ollama_host,
                              options=_generation_options(args, provider_name))

    if not args.quiet:
        print(f"Watching:  {source}")
        print(f"Workspace: {ws.path}")
        print(f"Provider:  {provider_name}  model: {model}")
        print(f"Interval:  {args.interval}s  prompt: {_prompt_label(provider_name, model, prompt_name)}")
        print("Press Ctrl+C to stop.\n", flush=True)

    ws.record_prompt(provider_name, prompt_name)
    ws.save_manifest()
    options = RunOptions(
        prompt_name=prompt_name,
        prompt_text=prompt_text,
        extract_metadata=getattr(args, "extract_metadata", True),
        geocode=getattr(args, "geocode", False),
    )

    # Every picture described or failed since the watch started, for the exit code.
    totals = {"described": 0, "failed": 0}

    def _describe(new_items) -> None:
        pipeline = WorkspacePipeline(ws, provider)
        for event in pipeline.run_items(new_items, options):
            if event.skipped:
                if not args.quiet:
                    print(f"Skipped: {event.item.display_name} ({event.error})", flush=True)
            elif event.success:
                totals["described"] += 1
                desc = event.item.active_description
                if not args.quiet:
                    print(f"Described: {event.item.display_name}", flush=True)
                    if desc:
                        preview = desc.text[:120] + ("..." if len(desc.text) > 120 else "")
                        print(f"  {preview}\n", flush=True)
                elif desc:
                    # Flushed: a pipe gets each line as it comes, not when 8 KB has built up (#461).
                    print(f"{event.item.source_path}\t{desc.text}", flush=True)
            else:
                totals["failed"] += 1
                print(f"Error: {event.item.display_name}: {event.error}", file=sys.stderr,
                      flush=True)
        _report_halt(pipeline, ws, redescribe=False, watching=True)
        if any(i.described for i in new_items):
            ws.record_described_with(provider_name, model, geocode=bool(args.geocode))
            ws.save_manifest()

    def _add_source_images(paths) -> list:
        added = []
        for p in sorted(paths):
            added.append(ws.add_image(
                p,
                subfolder=source_relative_subfolder(p, source),
                copy=ws.copy_originals,
            ))
        return added

    try:
        # Initial pass: add everything currently in the folder and describe what's new.
        known = set(scan_images(source))
        initial = [i for i in _add_source_images(known) if not i.described]
        if initial:
            _describe(initial)

        # Poll loop
        while True:
            remaining = args.interval
            while remaining > 0:
                if not args.quiet and remaining % 30 == 0:
                    print(f"  ... next scan in {remaining}s", flush=True)
                time.sleep(min(5, remaining))
                remaining -= 5

            current = set(scan_images(source))
            new_paths = current - known
            known |= current
            if new_paths:
                new_items = [i for i in _add_source_images(new_paths) if not i.described]
                if new_items:
                    _describe(new_items)
    except KeyboardInterrupt:
        if not args.quiet:
            print("\nWatcher stopped.")
    # Stopping with Ctrl+C is how a watch ends, so the code reports what it did.
    return _describe_exit_code(totals["described"], totals["failed"])


# ------------------------------------------------------------------ #
# prompts                                                              #
# ------------------------------------------------------------------ #

def cmd_prompts(args):
    from idt_core.config import UserConfig

    user_cfg = UserConfig.load()
    all_prompts = user_cfg.list_prompts()

    if args.json_out:
        print(json.dumps(all_prompts, indent=2, ensure_ascii=False))
        return

    print("Available prompts:\n")
    for name, text in all_prompts.items():
        marker = " (custom)" if name in user_cfg.custom_prompts else ""
        print(f"  {name}{marker}")
        preview = text[:80] + ("..." if len(text) > 80 else "")
        print(f"    {preview}\n")


# ------------------------------------------------------------------ #
# config                                                               #
# ------------------------------------------------------------------ #

#: Prices for `idt stats`, {model: (input, output)} in USD per million tokens.
#: The table itself is app-kit's (theideaplace_appkit.ai.prices), shared with
#: ImageDescriber through idt_core/pricing.py and checked weekly in app-kit
#: against the providers' pricing pages.
from idt_core import pricing as _pricing  # noqa: E402

def __getattr__(name):
    """``STATS_COST_TABLE``: a read-only view of idt_core.pricing for tests and
    scripts; `idt stats` prices through _pricing.cost_of, so changing it
    changes nothing. Built when asked for (PEP 562), not at import, so a
    missing or broken prices.json fails `idt stats`, not `idt version` and
    every other command."""
    if name == "STATS_COST_TABLE":
        return _pricing.flat_prices()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

#: Descriptions that aren't AI output and cost nothing: a web page's alt text,
#: saved as a description by `idt download` and ImageDescriber's download.
_STATS_NOT_AI_PROVIDERS = {"website"}

#: Providers that never report token counts, so a description without them
#: isn't missing anything.
_STATS_NO_TOKEN_PROVIDERS = {"windows-ai"}

def _stats_rates(model: str):
    """List price for a model; a dated snapshot ("gpt-5-mini-2025-08-07") is
    priced as its model."""
    return _pricing.rates_for(model)


def stats_token_rows(items) -> list:
    """Tokens and cost per (provider, model), across EVERY description.

    Not only each picture's current description: a picture described twice,
    say with Haiku 5.5 and then Haiku 4.5, was paid for twice, and counting
    just the latest left the first run's cost out entirely (11/17/2026).
    Providers are grouped by their canonical name, so "anthropic" from the
    command line and "claude" from ImageDescriber are one row.

    Web-page alt text saved as a description is left out: it isn't AI output
    and cost nothing.

    Returns dicts sorted by provider then model, each with: provider (the
    canonical lowercase name, as before), provider_name (for display), model,
    descriptions, pictures, input_tokens, output_tokens, missing_tokens
    (descriptions with no input count, from a provider that reports them),
    cost (float or None), cost_is_partial (True when some descriptions had no
    token counts, so the cost is a floor) and cost_note (why there's no cost
    or why it's partial, else "").
    """
    from idt_core.providers.registry import capabilities_for, display_name

    rows: dict = {}
    for item in items:
        descs = list(getattr(item, "descriptions", None) or [])
        if not descs and getattr(item, "active_description", None):
            descs = [item.active_description]
        seen_here = set()
        for desc in descs:
            raw = (desc.provider or "unknown").strip()
            if raw.lower() in _STATS_NOT_AI_PROVIDERS:
                continue
            canonical = capabilities_for(raw).provider
            provider = raw.lower() if canonical == "unknown" else canonical
            key = (provider, desc.model or "unknown")
            row = rows.setdefault(key, {"descriptions": 0, "pictures": 0, "input_tokens": 0,
                                        "output_tokens": 0, "missing_tokens": 0})
            row["descriptions"] += 1
            if key not in seen_here:
                row["pictures"] += 1
                seen_here.add(key)
            if desc.input_tokens:
                row["input_tokens"] += desc.input_tokens
            elif provider not in _STATS_NO_TOKEN_PROVIDERS:
                row["missing_tokens"] += 1
            if desc.output_tokens:
                row["output_tokens"] += desc.output_tokens

    out = []
    for (provider, model), row in sorted(rows.items()):
        note = _pricing.no_charge_note(provider, model)
        cost = None
        partial = False
        if not note:
            rates = _stats_rates(model)
            if rates is None:
                note = "no price"
            elif row["missing_tokens"] >= row["descriptions"]:
                note = "no token data"
            else:
                # Totals over many descriptions: the standard rates, never a
                # long-context rate meant for one long prompt.
                cost = _pricing.cost_of(model, row["input_tokens"], row["output_tokens"],
                                        one_request=False)
                if row["missing_tokens"]:
                    partial = True
                    note = f"{row['missing_tokens']} without token counts"
        out.append({"provider": provider,
                    "provider_name": display_name(provider) if provider != "unknown" else "unknown",
                    "model": model, **row, "cost": cost, "cost_is_partial": partial,
                    "cost_note": note})
    return out


def cmd_stats(args):
    """
    Show progress and token/cost breakdown across one or more workspaces.

    idt stats Vacation.idtw
    idt stats ~/Documents/idt/ --all
    idt stats Vacation.idtw --json
    """
    from idt_core.project import Project
    from idt_core.workspace import Workspace

    root = Path(args.source).resolve()

    # workspace_rows: [(name, total, described, undescribed), ...]
    workspace_rows = []
    # Items whose descriptions are added up for tokens and cost. Unlike the
    # progress counts, this includes whole-video descriptions: they were paid
    # for too. Chats are stored apart and aren't counted.
    described_items = []

    def _collect_ws(ws):
        st = ws.status()
        workspace_rows.append((ws.name, st["total"], st["described"], st["undescribed"]))
        described_items.extend(i for i in ws.items() if i.described)

    def _collect_proj(pr):
        all_items = list(pr.items())
        desc_items = list(pr.described())
        total = len(all_items)
        described = len(desc_items)
        workspace_rows.append((str(pr.source_dir), total, described, total - described))
        described_items.extend(pr.described(include_videos=True))

    if args.all:
        for bundle in sorted(root.rglob("*.idtw")):
            if Workspace.is_bundle(bundle):
                try:
                    _collect_ws(Workspace.open(bundle))
                except Exception:
                    pass
        for idt_dir in sorted(root.rglob("*.idt")):
            source = idt_dir.parent / idt_dir.stem
            if source.is_dir():
                try:
                    _collect_proj(Project.open(source))
                except Exception:
                    pass
        if not workspace_rows:
            print(f"No IDT workspaces found under: {root}")
            return
    else:
        ws = _find_workspace(args.source)
        if ws is not None:
            _collect_ws(ws)
        else:
            if not root.is_dir():
                print(f"Error: not a directory: {root}", file=sys.stderr)
                sys.exit(1)
            _collect_proj(Project.open(root))

    # Tokens and cost across every description, not only each picture's
    # current one: every description was paid for.
    rows = stats_token_rows(described_items)
    grand_descs = sum(r["descriptions"] for r in rows)
    grand_in = sum(r["input_tokens"] for r in rows)
    grand_out = sum(r["output_tokens"] for r in rows)
    no_token_count = sum(r["missing_tokens"] for r in rows)
    priced = [r["cost"] for r in rows if r["cost"] is not None]
    grand_cost = sum(priced) if priced else None
    # The total is a floor when any paid row is missing token counts.
    grand_partial = any(r["cost_is_partial"] or r["cost_note"] == "no token data" for r in rows)

    if args.json_out:
        grand_total = sum(r[1] for r in workspace_rows)
        grand_described = sum(r[2] for r in workspace_rows)
        token_rows = [{
            "provider": r["provider"], "provider_name": r["provider_name"],
            "model": r["model"],
            # Pictures with at least one description by this model. Before
            # 4.9 it counted only pictures whose current description it was.
            "images": r["pictures"],
            "descriptions": r["descriptions"],
            "input_tokens": r["input_tokens"],
            "output_tokens": r["output_tokens"],
            "estimated_cost_usd": round(r["cost"], 4) if r["cost"] is not None else None,
            "cost_is_partial": r["cost_is_partial"],
            "cost_note": r["cost_note"],
        } for r in rows]
        print(json.dumps({
            "workspaces": [
                {"name": r[0], "total": r[1], "described": r[2], "undescribed": r[3]}
                for r in workspace_rows
            ],
            "grand_total": grand_total,
            "grand_described": grand_described,
            "token_breakdown": token_rows,
            "total_estimated_cost_usd": round(grand_cost, 4) if grand_cost is not None else None,
            "total_cost_is_partial": grand_partial,
        }, indent=2))
        return

    # ── Progress section ────────────────────────────────────────────────
    grand_total = sum(r[1] for r in workspace_rows)
    grand_described = sum(r[2] for r in workspace_rows)
    pct = int(100 * grand_described / grand_total) if grand_total else 0

    print(f"Progress: {grand_described:,} of {grand_total:,} images described ({pct}%)")
    if len(workspace_rows) > 1:
        print()
        print(f"  {'Workspace':<40} {'Total':>6} {'Done':>6} {'Left':>6} {'%':>4}")
        print("  " + "-" * 60)
        for name, total, described, undescribed in workspace_rows:
            ws_pct = int(100 * described / total) if total else 0
            print(f"  {name:<40} {total:>6,} {described:>6,} {undescribed:>6,} {ws_pct:>3}%")

    if not rows:
        return

    # ── Token/cost section ──────────────────────────────────────────────
    print()
    print(f"Token usage: {grand_descs:,} descriptions of {grand_described:,} images, "
          f"every description counted")
    if no_token_count:
        print(f"  (No token data for {no_token_count} description(s) — token counts may not be recorded for all runs)")
    print()

    def _cost_text(r):
        if r["cost"] is None:
            return r["cost_note"]
        text = f"${r['cost']:.4f}"
        return f"at least {text} ({r['cost_note']})" if r["cost_is_partial"] else text

    # Column widths fit the longest name ("Apple Intelligence", dated model IDs).
    pw = max([len("Provider")] + [len(r["provider_name"]) for r in rows]) + 2
    mw = max([len("Model")] + [len(r["model"]) for r in rows]) + 2
    print(f"{'Provider':<{pw}}{'Model':<{mw}}{'Descr.':>7} {'Input tok':>11} {'Output tok':>11}  Est. cost")
    rule = "-" * (pw + mw + 7 + 1 + 11 + 1 + 11 + 2 + 12)
    print(rule)

    for r in rows:
        in_str = f"{r['input_tokens']:,}" if r["input_tokens"] else "n/a"
        out_str = f"{r['output_tokens']:,}" if r["output_tokens"] else "n/a"
        print(f"{r['provider_name']:<{pw}}{r['model']:<{mw}}{r['descriptions']:>7} "
              f"{in_str:>11} {out_str:>11}  {_cost_text(r)}")

    if len(rows) > 1:
        total_in_str = f"{grand_in:,}" if grand_in else "n/a"
        total_out_str = f"{grand_out:,}" if grand_out else "n/a"
        total_cost = ""
        if grand_cost is not None:
            total_cost = (f"at least ${grand_cost:.4f}" if grand_partial
                          else f"${grand_cost:.4f}")
        print(rule)
        print(f"{'TOTAL':<{pw}}{'':<{mw}}{grand_descs:>7} {total_in_str:>11} {total_out_str:>11}  {total_cost}")


def cmd_config(args):
    from idt_core.config import UserConfig

    cfg = UserConfig.load()

    if args.set_value:
        key, _, value = args.set_value.partition("=")
        key = key.strip()
        value = value.strip()
        if key == "default_provider":
            # Any name of a provider (claude, Windows AI...) is stored as its key;
            # one this version doesn't know is refused rather than saved to break
            # every later run (4.9.0 guru bug bash, B1).
            provider_key = _cli_provider(value)
            if provider_key is None:
                print(f"Error: {value!r} isn't a provider. Choose from: "
                      f"{', '.join(_PROVIDER_CHOICES_SHOWN)}.", file=sys.stderr)
                sys.exit(1)
            value = provider_key
            cfg.set_default("default_provider", value)
        elif key == "default_model":
            cfg.set_default("default_model", value)
            # Record whose model this is, so a later change of default provider
            # doesn't send it to the wrong one (#455 re-review): the provider IDT
            # knows it as one of, else the default provider in effect now.
            owner = _model_owner(value)
            if owner == "ollama":
                owner = _cli_provider(cfg.default_provider) or "ollama"
            cfg.default_model_provider = owner
        elif key in ("default_prompt_name", "default_prompt"):
            known = cfg.list_prompts()
            name = _match_prompt_name(value, known)
            if name is None:
                print(f"Error: there's no prompt called {value!r}. The prompts are: "
                      f"{', '.join(sorted(known))}.", file=sys.stderr)
                sys.exit(1)
            key, value = "default_prompt_name", name
            cfg.set_default("default_prompt_name", value)
        elif key == "workspace_root":
            cfg.workspace_root = value or None
        elif key == "preserve_alt_text":
            cfg.preserve_alt_text = value.strip().lower() not in ("false", "0", "no", "off")
        else:
            print(f"Unknown config key: {key!r}", file=sys.stderr)
            print("Valid keys: default_provider, default_model, default_prompt_name, "
                  "workspace_root, preserve_alt_text", file=sys.stderr)
            sys.exit(1)
        cfg.save()
        print(f"Set {key} = {value}")
        return

    from idt_core.config import DEFAULTS_FROM_CONFIGURE

    def _source(k):
        # Set here, from Configure's saved settings, or IDT's shipped default.
        if k in cfg.user_set:
            return "  (set with idt config)"
        return "  (from Configure)" if DEFAULTS_FROM_CONFIGURE else "  (default)"

    print(f"Config file:      {Path.home() / '.idt' / 'config.json'}")
    print(f"default_provider: {_cli_provider(cfg.default_provider) or cfg.default_provider}"
          f"{_source('default_provider')}")
    # Unless set here, the default model is Configure's Ollama model, which is
    # used only with Ollama; other providers use their own default.
    model_note = "" if "default_model" in cfg.user_set else ", used with Ollama"
    print(f"default_model:    {cfg.default_model}{_source('default_model')[:-1]}{model_note})")
    print(f"default_prompt:   {cfg.default_prompt_name}{_source('default_prompt_name')}")
    print(f"workspace_root:   {cfg.workspace_root_path()}")
    print(f"preserve_alt_text: {cfg.preserve_alt_text}")
    if cfg.custom_prompts:
        print(f"custom_prompts:   {', '.join(cfg.custom_prompts.keys())}")


# ------------------------------------------------------------------ #
# guideme                                                              #
# ------------------------------------------------------------------ #

def cmd_guideme(args):
    from cli.guide import run_guide
    run_guide()


def cmd_version(args):
    try:
        from idt_core import __version__ as _v
        print(f"idt {_v}")
    except Exception:
        print("idt (version unknown)")
    print(f"Python {sys.version.split()[0]}")
    if getattr(sys, "frozen", False):
        print(f"Binary: {sys.executable}")
    # Deliberately no update check here: `idt version` should be instant and work
    # offline. Use `idt update` to check.


def cmd_update(args):
    """Report whether a newer release exists. Notify-only by design.

    Downloading and running the installer is the GUI's job (Help > Check for
    Updates); the installer updates idt and ImageDescriber together, so there is
    no separate CLI-only download to offer.
    """
    from idt_core import updater

    installed = updater.current_version()
    if not installed:
        print("Couldn't determine the installed version, so there is nothing to compare.")
        print(f"Releases: {updater.RELEASES_PAGE}")
        return
    print(f"Installed: idt {installed}")
    try:
        info = updater.check_for_update()
    except Exception as exc:
        # Plain words first (#416); the exception goes to stderr for whoever needs it.
        print(updater.describe_check_error(exc))
        print(f"Releases: {updater.RELEASES_PAGE}")
        print(f"Detail: {exc}", file=sys.stderr)
        return

    if info is None:
        print("You are up to date.")
        return

    print(f"Available: idt {info['version']}")
    print("")
    print(f"Download:  {info.get('url') or info.get('page_url') or updater.RELEASES_PAGE}")
    print("Installing it updates both idt and ImageDescriber.")


# ------------------------------------------------------------------ #
# Argument parser                                                      #
# ------------------------------------------------------------------ #

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="idt",
        description="Image Description Toolkit — AI-powered image descriptions for accessibility",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  idt guideme                                            # start here — interactive wizard
  idt describe ~/Pictures/Vacation/
  idt describe ~/Pictures/Vacation/ --provider anthropic --model claude-opus-5-6
  idt describe ~/Pictures/Vacation/ --provider ollama --model minicpm-v4.6
  idt describe ~/Pictures/Vacation/ --prompt concise --limit 10 --embed
  idt describe ~/Pictures/Vacation/ --geocode            # add city/state to prompt context
  idt describe ~/Pictures/Web/ --prompt aialttext --quiet
  idt download https://example.com/news --max 20 --describe --prompt aialttext
  idt download https://example.com/gallery ~/Photos/web --max 50
  idt status ~/Pictures/Vacation/
  idt status ~/Pictures/ --all                          # show all projects under a directory
  idt show ~/Pictures/Vacation/morning.jpg
  idt show ~/Pictures/Vacation/ --json | python -c "import sys,json; [print(r['description']) for r in map(json.loads, sys.stdin)]"
  idt embed ~/Pictures/Vacation/
  idt embed ~/Pictures/Vacation/ --dry-run
  idt export ~/Pictures/Vacation/
  idt export ~/Pictures/Vacation/ --format csv
  idt combine ~/Pictures/ --output all_descriptions.csv
  idt combine ~/Pictures/ --sort file --format tsv > by_file.tsv
  idt video ~/Movies/concert.mp4 --interval 5 --describe
  idt video ~/Movies/ --scene 30 --describe --prompt detailed
  idt watch ~/Downloads/ --interval 60 --prompt aialttext
  get_nyt_images.bat | idt describe - --prompt aialttext --provider anthropic
  idt models
  idt models --provider ollama
  idt prompts
  idt stats ~/Pictures/Vacation/
  idt stats ~/Pictures/ --all                           # across entire photo library
  idt config --set default_provider=anthropic
  idt config --set default_model=claude-opus-5-6
  idt update                                            # is a newer release out?

Supported providers:
  anthropic  Claude (API key saved in ImageDescriber's Configure, or ANTHROPIC_API_KEY)
  openai     OpenAI GPT models (API key saved in Configure, or OPENAI_API_KEY)
  ollama     Local models via Ollama (no API key)
  apple      Apple Intelligence on this Mac (macOS 27, no API key)
  claude-code  Claude on your Claude subscription, via the claude CLI
  codex      OpenAI models on your ChatGPT subscription, via the codex CLI
  Windows-AI Windows AI on a Copilot+ PC (no API key; describes only, no prompt)
        """,
    )
    try:
        from idt_core import __version__ as _idt_version
    except Exception:  # noqa: BLE001
        _idt_version = "unknown"
    # `idt --version` as well as `idt version` (guru bug bash Q4: docs used it).
    parser.add_argument("--version", action="version", version=f"idt {_idt_version}")

    sub = parser.add_subparsers(dest="command", metavar="command")
    sub.required = True

    # ---------------------------------------------------------------- #
    # describe                                                           #
    # ---------------------------------------------------------------- #
    p_desc = sub.add_parser(
        "describe",
        help="Generate AI descriptions for images in a directory",
        description=(
            "Describe images in a directory. Creates a .idtw workspace bundle "
            "that holds the descriptions (and, with --copy-originals, copies of "
            "the images). Your original files are never modified. By default the "
            "bundle is named '<folder>.idtw' and created under the workspace root "
            "(~/Documents/idt — see 'idt config'); use --workspace to choose a "
            "different name or location."
        ),
        epilog=EXIT_CODES_HELP,
        formatter_class=_KeepLinesFormatter,
    )
    p_desc.add_argument(
        "source", nargs="?",
        help="Directory containing images, or '-' to read image paths from stdin "
             "(may be left out with --stdin)",
    )
    p_desc.add_argument("--workspace", "-w", metavar="NAME|PATH",
                        help="Workspace bundle to create/use. Bare name -> under the "
                             "workspace root; path or .idtw -> that exact location. "
                             "Default: '<source-folder>.idtw' under the workspace root.")
    p_desc.add_argument("--stdin", action="store_true",
                        help="Read image paths from stdin (same as passing '-' as source)")
    p_desc.add_argument("--project", metavar="DIR",
                        help="Project root when reading from stdin")
    _provider_args(p_desc)
    _prompt_args(p_desc)
    _metadata_args(p_desc)
    p_desc.add_argument("--redescribe", action="store_true",
                        help="Generate a new description even for already-described images")
    p_desc.add_argument("--limit", type=_positive_int, metavar="N",
                        help="Stop after describing N images (1 or more)")
    p_desc.add_argument("--embed", action="store_true",
                        help="Automatically embed descriptions into image copies after describing")
    p_desc.add_argument("--copy-originals", dest="copy_originals", action="store_true", default=None,
                        help="Copy source images into the workspace (self-contained, portable). "
                             "Overrides the workspace/config default for this run.")
    p_desc.add_argument("--no-copy-originals", dest="copy_originals", action="store_false",
                        help="Reference originals in place instead of copying them into the workspace.")
    p_desc.add_argument("--no-video", action="store_true",
                        help="Skip automatic video frame extraction (videos are included by default)")
    p_desc.add_argument("--video-interval", type=_video_interval, default=5.0, metavar="SECONDS",
                        help="Seconds between extracted video frames, 0.5 to 60 (default: 5.0)")
    p_desc.add_argument("--no-export", action="store_true",
                        help="Skip automatic HTML report generation after describing")
    p_desc.add_argument("--showgui", action="store_true",
                        help="Run this describe in the ImageDescriber GUI instead of the console: "
                             "the GUI opens on the directory, starts the batch, and shows live "
                             "progress. Closing the GUI ends the command. Takes only "
                             "--provider, --model, --prompt, --geocode/--no-geocode, "
                             "--copy-originals/--no-copy-originals and --quiet with it.")
    p_desc.add_argument("--show-descriptions", action="store_true", dest="show_descriptions",
                        help="Print each description to the screen as it is generated")
    p_desc.add_argument("--quiet", "-q", action="store_true",
                        help="Minimal output; in stdin mode, prints each image's full path, "
                             "a tab, then its description")
    p_desc.set_defaults(func=cmd_describe)

    # ---------------------------------------------------------------- #
    # download                                                           #
    # ---------------------------------------------------------------- #
    p_dl = sub.add_parser(
        "download",
        help="Download images from a URL",
        description=(
            "Download images from a web page into a .idtw workspace (see 'idt describe "
            "--help' for the workspace model). Captures HTML alt text alongside each "
            "image. Use --describe to describe downloaded images immediately."
        ),
        epilog=EXIT_CODES_HELP.replace("exit codes:", "exit codes, with --describe:"),
        formatter_class=_KeepLinesFormatter,
    )
    p_dl.add_argument("url", help="URL to download images from")
    p_dl.add_argument("directory", nargs="?",
                      help="Workspace name or path (default: derived from the URL's "
                           "domain, under the workspace root — see 'idt config')")
    p_dl.add_argument("--max", dest="max_images", type=int, metavar="N",
                      help="Maximum number of images to download")
    p_dl.add_argument("--min-size", metavar="WxH", type=_size_arg,
                      help="Minimum image size to download (e.g. 200x200)")
    p_dl.add_argument("--timeout", type=int, default=30,
                      help="Request timeout in seconds (default: 30)")
    p_dl.add_argument("--describe", action="store_true",
                      help="Describe downloaded images immediately")
    p_dl.add_argument("--embed", action="store_true",
                      help="Embed descriptions after describing (requires --describe)")
    p_dl.add_argument("--preserve-alt-text", dest="preserve_alt_text", action="store_true", default=None,
                      help="Save existing HTML alt text as an additional description. "
                           "Overrides the configured default for this run (see 'idt config').")
    p_dl.add_argument("--no-preserve-alt-text", dest="preserve_alt_text", action="store_false",
                      help="Do not save alt text as a description; keep it only as prompt context")
    p_dl.add_argument("--redescribe", dest="redescribe", action="store_true", default=True,
                      help="Generate an AI description even for images whose alt text was "
                           "preserved as a description (default: on)")
    p_dl.add_argument("--no-redescribe", dest="redescribe", action="store_false",
                      help="Skip AI description for images that already have a description "
                           "(e.g. preserved alt text)")
    _provider_args(p_dl)
    _prompt_args(p_dl)
    p_dl.add_argument("--quiet", "-q", action="store_true", help="Minimal output")
    p_dl.set_defaults(func=cmd_download)

    # ---------------------------------------------------------------- #
    # video                                                              #
    # ---------------------------------------------------------------- #
    p_vid = sub.add_parser(
        "video",
        help="Extract frames from video files and optionally describe them",
        description=(
            "Extract frames from video files into a .idtw workspace's "
            "derived/frames/ folder (under the workspace root — see 'idt config'). "
            "Supports interval mode (one frame every N seconds) and scene-change "
            "detection. Use --describe to describe the extracted frames."
        ),
        epilog=(EXIT_CODES_HELP + "\n"
                "A video whose frames can't be extracted counts as a failure. Without\n"
                "--describe, the codes count videos extracted instead of pictures."),
        formatter_class=_KeepLinesFormatter,
    )
    p_vid.add_argument("source", help="Video file or directory containing video files")
    p_vid.add_argument("--workspace", "-w", metavar="NAME|PATH",
                       help="Workspace to extract into (bare name → under the workspace "
                            "root; path/.idtw → that location). Default: mirrored from the source.")
    p_vid.add_argument(
        "--interval", type=_video_interval, default=5.0, metavar="SECONDS",
        help="Extract one frame every N seconds, 0.5 to 60 (default: 5.0)",
    )
    p_vid.add_argument(
        "--scene", type=_scene_threshold, default=0.0, metavar="THRESHOLD",
        help="Scene-change extraction; threshold 1 to 100, lower=more sensitive (e.g. --scene 30). "
             "Mutually exclusive with --interval.",
    )
    p_vid.add_argument("--max-frames", type=int, metavar="N",
                       help="Maximum frames to extract per video")
    p_vid.add_argument("--describe", action="store_true",
                       help="Describe extracted frames after extraction")
    p_vid.add_argument("--redescribe", action="store_true",
                       help="Re-describe frames that already have a description")
    _provider_args(p_vid)
    _prompt_args(p_vid)
    p_vid.add_argument("--quiet", "-q", action="store_true", help="Minimal output")
    p_vid.set_defaults(func=cmd_video)

    # ---------------------------------------------------------------- #
    # status                                                             #
    # ---------------------------------------------------------------- #
    p_status = sub.add_parser("status", help="Show description progress for a project")
    p_status.add_argument("source", help="Source directory")
    p_status.add_argument("--all", action="store_true",
                          help="Show all IDT projects found under this directory")
    p_status.add_argument("--json", dest="json_out", action="store_true",
                          help="Output as JSON")
    p_status.set_defaults(func=cmd_status)

    # ---------------------------------------------------------------- #
    # show                                                               #
    # ---------------------------------------------------------------- #
    p_show = sub.add_parser(
        "show",
        help="Print descriptions to stdout",
        description="Print the description for one image or all images in a directory.",
    )
    p_show.add_argument("target", help="Image file or source directory")
    p_show.add_argument("--json", dest="json_out", action="store_true",
                        help="Output as JSON (one object per line)")
    p_show.add_argument("--quiet", "-q", action="store_true",
                        help="Leave out the 'No description found' messages; descriptions "
                             "print as usual, with their File, Model and Date lines")
    p_show.set_defaults(func=cmd_show)

    # ---------------------------------------------------------------- #
    # embed                                                              #
    # ---------------------------------------------------------------- #
    p_embed = sub.add_parser(
        "embed",
        help="Write descriptions into image metadata copies",
        description=(
            "Copy described images to <bundle>.idtw/embedded/ and write the description "
            "into the copy's metadata: for JPEG, EXIF UserComment and XMP dc:description; "
            "for PNG, a Description text chunk and XMP; for WebP, EXIF UserComment; for "
            "TIFF, the ImageDescription and XPComment tags. Source files are never "
            "modified. HEIC files are converted to JPEG in the copy."
        ),
    )
    p_embed.add_argument("source", help="Source directory")
    p_embed.add_argument("--force", action="store_true",
                         help="Re-embed even for already-embedded images")
    p_embed.add_argument("--dry-run", action="store_true",
                         help="Show what would be embedded without writing")
    p_embed.add_argument("--quiet", "-q", action="store_true")
    p_embed.set_defaults(func=cmd_embed)

    # ---------------------------------------------------------------- #
    # export                                                             #
    # ---------------------------------------------------------------- #
    p_export = sub.add_parser(
        "export",
        help="Export descriptions to HTML, CSV, or plain text",
        description=("Generate a report from described images. Output goes to "
                     "<bundle>.idtw/reports/."),
    )
    p_export.add_argument("source", help="Source directory")
    p_export.add_argument("--format", choices=["html", "csv", "txt"], default="html",
                          help="Output format (default: html)")
    p_export.add_argument("--quiet", "-q", action="store_true",
                          help="Print only the output file path")
    p_export.set_defaults(func=cmd_export)

    # ---------------------------------------------------------------- #
    # combine                                                            #
    # ---------------------------------------------------------------- #
    p_combine = sub.add_parser(
        "combine",
        help="Merge descriptions from multiple projects into one CSV",
        description=(
            "Walk a directory tree, find every .idtw workspace (and any older .idt/ "
            "project), and merge every described image, with its active description, "
            "into a single CSV or TSV file. Useful for analysis across a whole photo library."
        ),
    )
    p_combine.add_argument("directory", help="Root directory to search for IDT projects")
    p_combine.add_argument("--output", metavar="FILE",
                           help="Output file (default: stdout)")
    p_combine.add_argument("--format", choices=["csv", "tsv"], default="csv",
                           help="Output format (default: csv). In TSV, each description "
                                "is on one line, with its line breaks and tabs turned into "
                                "spaces, so sort and cut work on it. CSV keeps line breaks "
                                "inside quoted fields")
    p_combine.add_argument("--sort", choices=["date", "file", "timestamp"],
                           default="timestamp",
                           help="Sort order (default: timestamp, when each description was "
                                "made). 'date' sorts by when the photo was taken (its EXIF "
                                "date, else the file's date; the photo_date column), with "
                                "undated photos last")
    p_combine.set_defaults(func=cmd_combine)

    # ---------------------------------------------------------------- #
    # models                                                             #
    # ---------------------------------------------------------------- #
    p_models = sub.add_parser(
        "models",
        help="Show available AI models for each provider",
    )
    p_models.add_argument("--provider", type=_provider_arg, metavar=_PROVIDER_METAVAR,
                          help="Show only this provider")
    p_models.add_argument("--ollama-host", metavar="URL",
                          default="http://127.0.0.1:11434")
    p_models.add_argument("--json", dest="json_out", action="store_true",
                          help="Output as JSON")
    p_models.add_argument("--refresh", action="store_true",
                          help="Ignore the cache and ask the APIs now")
    p_models.add_argument("--all", dest="all_models", action="store_true",
                          help="Include every model the API reports, skipping "
                               "the filter that hides non-chat OpenAI models")
    p_models.set_defaults(func=cmd_models)

    # ---------------------------------------------------------------- #
    # chat                                                             #
    # ---------------------------------------------------------------- #
    p_chat = sub.add_parser(
        "chat",
        help="Talk to an AI model from the terminal",
        description=(
            "Multi-turn chat with Ollama, Claude, Claude Code (your Claude "
            "subscription), Apple Intelligence (on-device) or OpenAI. Responses stream "
            "as they arrive. Ctrl+C stops a reply and keeps what arrived; "
            "Ctrl+D or /quit exits. Conversations are saved to ~/.idt/chats "
            "and share their format with ImageDescriber's chat items."
        ),
    )
    p_chat.add_argument("--provider", metavar="NAME",
                        help="Which backend to talk to: ollama, claude, claude-code, "
                             "openai or apple (default: the default provider, when it "
                             "can chat, else ollama)")
    p_chat.add_argument("--model", help="Model id (default: the provider's default)")
    p_chat.add_argument("--system", metavar="TEXT",
                        help="System prompt for the conversation")
    p_chat.add_argument("--message", "-m", metavar="TEXT",
                        help="Send one message and exit instead of going interactive")
    p_chat.add_argument("--attach", metavar="PATH", action="append", default=[],
                        help=("Attach a file to the first message. Repeat for "
                              "several. HEIC is converted to JPEG."))
    p_chat.add_argument("--resume", metavar="ID",
                        help="Continue a saved conversation")
    p_chat.add_argument("--list", dest="list_sessions", action="store_true",
                        help="List saved conversations and exit")
    p_chat.add_argument("--no-save", action="store_true",
                        help="Do not write the conversation to disk")
    p_chat.add_argument("--max-tokens", type=_positive_int, metavar="N",
                        help="Cap the reply length, in tokens")
    p_chat.add_argument("--temperature", type=float, metavar="F",
                        help="Sampling temperature (not supported by Claude)")
    p_chat.add_argument("--web-search", action="store_true",
                        help=("Let the model search the web (Ollama only; "
                              "needs a free ollama.com API key in "
                              "OLLAMA_API_KEY)"))
    p_chat.add_argument("--think", dest="thinking", action="store_const",
                        const=True, default=None,
                        help="Turn thinking on, for models that can think")
    p_chat.add_argument("--no-think", dest="thinking", action="store_const",
                        const=False,
                        help="Turn thinking off for faster answers. Claude and OpenAI, "
                             "which can't switch it off, use the least effort they take")
    p_chat.add_argument("--show-thinking", action="store_true",
                        help="Stream the model's thinking to stderr (only Ollama models "
                             "send it)")
    p_chat.add_argument("--quiet", "-q", action="store_true",
                        help="Suppress status notes on stderr")
    p_chat.set_defaults(func=cmd_chat)

    # ---------------------------------------------------------------- #
    # watch                                                              #
    # ---------------------------------------------------------------- #
    p_watch = sub.add_parser(
        "watch",
        help="Monitor a directory and describe new images automatically",
        description=(
            "Describes undescribed images, then polls for new arrivals. "
            "Press Ctrl+C to stop."
        ),
        epilog=(EXIT_CODES_HELP + "\n"
                "Counted over the whole watch, when you stop it with Ctrl+C."),
        formatter_class=_KeepLinesFormatter,
    )
    p_watch.add_argument("source", help="Directory to watch")
    p_watch.add_argument("--workspace", "-w", metavar="NAME|PATH",
                         help="Workspace to describe into (bare name → under the workspace "
                              "root; path/.idtw → that location). Default: mirrored from the source.")
    p_watch.add_argument("--interval", type=_positive_int, default=30, metavar="SECONDS",
                         help="Polling interval in seconds (default: 30)")
    _provider_args(p_watch)
    _prompt_args(p_watch)
    _metadata_args(p_watch)
    p_watch.add_argument("--quiet", "-q", action="store_true",
                         help="Output tab-separated filename/description for piping")
    p_watch.set_defaults(func=cmd_watch)

    # ---------------------------------------------------------------- #
    # prompts                                                            #
    # ---------------------------------------------------------------- #
    p_prompts = sub.add_parser("prompts", help="List available prompts")
    p_prompts.add_argument("--json", dest="json_out", action="store_true")
    p_prompts.set_defaults(func=cmd_prompts)

    # ---------------------------------------------------------------- #
    # stats                                                              #
    # ---------------------------------------------------------------- #
    p_stats = sub.add_parser(
        "stats",
        help="Show token usage and cost estimates for a project",
        description=(
            "Summarise token counts and estimated API costs across every description, "
            "broken down by provider and model. A picture described twice counts "
            "twice, since both were paid for. Models that run on your computer "
            "(Ollama, Windows AI, Apple Intelligence, MLX) show 'no charge'; Claude "
            "Code shows 'your plan' and Codex 'ChatGPT plan'."
        ),
    )
    p_stats.add_argument("source", help="Source directory (or parent directory with --all)")
    p_stats.add_argument("--all", action="store_true",
                         help="Scan entire directory tree for IDT projects")
    p_stats.add_argument("--json", dest="json_out", action="store_true",
                         help="Output as JSON")
    p_stats.set_defaults(func=cmd_stats)

    # ---------------------------------------------------------------- #
    # config                                                             #
    # ---------------------------------------------------------------- #
    p_config = sub.add_parser("config", help="View or set default configuration")
    p_config.add_argument("--set", dest="set_value", metavar="KEY=VALUE",
                          help="Set a config value. Keys: default_provider, default_model, "
                               "default_prompt_name, workspace_root, preserve_alt_text. "
                               "With no options, shows every value")
    p_config.set_defaults(func=cmd_config)

    # ---------------------------------------------------------------- #
    # guideme                                                            #
    # ---------------------------------------------------------------- #
    p_guideme = sub.add_parser(
        "guideme",
        help="Interactive setup wizard — pick provider, model, directory, and run",
        description=(
            "Step-by-step wizard that asks you to choose a provider, model, image "
            "source, prompt style, and metadata options, then shows you the exact "
            "command and optionally runs it. Screen-reader friendly — no ANSI, no "
            "spinners, numbered choices throughout. Takes no options: it uses your "
            "saved Generation settings. To override them for one run, use 'idt "
            "describe' with --think, --no-think, --temperature or --max-tokens."
        ),
    )
    p_guideme.set_defaults(func=cmd_guideme)

    p_version = sub.add_parser("version", help="Print version information")
    p_version.set_defaults(func=cmd_version)

    p_update = sub.add_parser(
        "update",
        help="Check whether a newer release is available",
        description=(
            "Checks GitHub for a newer release and prints where to get it. "
            "The installer updates both idt and ImageDescriber."
        ),
    )
    p_update.set_defaults(func=cmd_update)

    return parser


# ------------------------------------------------------------------ #
# Entry point                                                          #
# ------------------------------------------------------------------ #

def _show_provider_warnings() -> None:
    """Print provider warnings (a model ignoring "thinking off", a cut-off
    description) on stderr as plain sentences. The run log captures them too,
    with the INFO notices, while a run is open (idt_core/logger.py). Without
    an explicit handler they would stop reaching the screen once the run log
    attaches one, because Python's last-resort printing only applies to loggers
    with no handlers at all."""
    import logging

    source = logging.getLogger("idt_core.providers")
    if any(getattr(h, "_idt_console", False) for h in source.handlers):
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setLevel(logging.WARNING)
    handler.setFormatter(logging.Formatter("%(message)s"))
    handler._idt_console = True  # type: ignore[attr-defined]
    source.addHandler(handler)


#: Windows errors for a network location that wants a sign-in first.
_WINERROR_SIGN_IN = {86, 1244, 1326}
#: Already connected to that server under another user name.
_WINERROR_OTHER_USER = 1219
#: Windows errors for a network location that can't be reached, or is misnamed.
_WINERROR_UNREACHABLE = {53, 59, 64, 67, 121, 1222, 1231, 1232}


def _error_words(exc: BaseException) -> str:
    """What the last-resort error line says. A network path that wants a sign-in
    or can't be reached says so in words, not as Windows' raw "[WinError 1326]
    The user name or password is incorrect" (#471). Anything else is as before."""
    code = getattr(exc, "winerror", None) if isinstance(exc, OSError) else None
    known = _WINERROR_SIGN_IN | _WINERROR_UNREACHABLE | {_WINERROR_OTHER_USER}
    if code not in known:
        return str(exc)
    where = exc.filename or "that network location"
    # The code and Windows' own words stay at the end: they're what gets searched for.
    raw = f"(Windows error {code}: {(exc.strerror or '').strip().rstrip('.')})"
    if code in _WINERROR_SIGN_IN:
        words = (f"Windows needs a user name and password for {where}. Open it in "
                 "File Explorer and sign in, then try again.")
    elif code == _WINERROR_OTHER_USER:
        words = (f"Windows is already connected to the server for {where} under another "
                 "user name. Disconnect that connection, or use the same user name, "
                 "then try again.")
    else:
        words = (f"can't reach {where}. Check the name, and that the computer or drive "
                 "it's on is turned on and connected, then try again.")
    return f"{words} {raw}"


def main():
    # Ensure stdout/stderr can emit any Unicode character on Windows (cp1252 is the
    # default and chokes on arrows, curly quotes, etc. found in AI descriptions).
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    _set_console_title("IDT - Image Description Toolkit")
    _show_provider_warnings()
    parser = build_parser()
    args = parser.parse_args()
    # A mistyped --prompt is refused before anything is created: checked later,
    # it left a new, empty workspace behind (#455 review).
    if getattr(args, "prompt", None) and not getattr(args, "prompt_text", None):
        from idt_core.config import UserConfig

        known = UserConfig.load().list_prompts()
        if _match_prompt_name(args.prompt, known) is None:
            from idt_core.providers.windows_ai import PROMPT_NAME as _WIN_PROMPT

            if args.prompt != _WIN_PROMPT:
                parser.error(f"there's no prompt called {args.prompt!r}. The prompts are: "
                             f"{', '.join(sorted(known))}. `idt prompts` shows them.")
    _cmd_titles = {
        "describe": "IDT - Describing Images",
        "download": "IDT - Downloading Images",
        "video":    "IDT - Extracting Video Frames",
        "export":   "IDT - Exporting Descriptions",
        "embed":    "IDT - Embedding Descriptions",
        "combine":  "IDT - Combining Descriptions",
        "watch":    "IDT - Watching for New Images",
        "guideme":  "IDT - Setup Wizard",
        "chat":     "IDT - Chat",
    }
    cmd = getattr(args, "command", None)
    if cmd and cmd in _cmd_titles:
        _set_console_title(_cmd_titles[cmd])
    try:
        # The describing commands return their exit code (_describe_exit_code);
        # the rest return None, which is 0.
        rc = args.func(args)
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        sys.exit(130)
    except Exception as exc:
        print(f"Error: {_error_words(exc)}", file=sys.stderr)
        sys.exit(1)
    if isinstance(rc, int) and not isinstance(rc, bool) and rc:
        sys.exit(rc)


if __name__ == "__main__":
    main()
