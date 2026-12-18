"""`idt chat` inconsistencies from the 4.9.0 bug bash (#472).

- It always started Ollama, whatever the default provider was.
- A reply with no text (only thinking) exited 0.
- `--provider Windows-AI` got argparse's list of choices, not "can't chat".
"""
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import cli.main as cli_main  # noqa: E402
from idt_core.chat.events import ChatDelta, ChatFinished, ChatThinking  # noqa: E402

pytestmark = pytest.mark.unit


def run_idt(monkeypatch, *argv) -> int:
    monkeypatch.setattr(sys, "argv", ["idt", *[str(a) for a in argv]])
    monkeypatch.setattr(cli_main, "_set_console_title", lambda *_a, **_k: None)
    try:
        cli_main.main()
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    return 0


# --------------------------------------------------------------------------- #
# Providers that can't chat                                                    #
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("typed,name", [("Windows-AI", "Windows AI"),
                                        ("windows-ai", "Windows AI"),
                                        ("codex", "Codex")])
def test_a_describing_only_provider_says_it_cant_chat(typed, name, monkeypatch, capsys):
    assert run_idt(monkeypatch, "chat", "--provider", typed, "-m", "hi", "--no-save") == 2
    err = capsys.readouterr().err
    assert err.startswith(f"Error: {name} can't chat; it only describes pictures.")
    assert "invalid choice" not in err


def test_an_unknown_provider_is_named(monkeypatch, capsys):
    assert run_idt(monkeypatch, "chat", "--provider", "foo", "-m", "hi", "--no-save") == 2
    assert "there's no provider called 'foo'" in capsys.readouterr().err


@pytest.mark.parametrize("typed,canonical", [
    ("ollama", "ollama"), ("anthropic", "claude"), ("Claude", "claude"),
    ("claude-code", "claude-code"), ("openai", "openai"), ("apple", "apple"),
])
def test_chat_providers_are_accepted_in_any_spelling(typed, canonical):
    assert cli_main._chat_provider_or_exit(typed) == canonical


# --------------------------------------------------------------------------- #
# The default provider                                                         #
# --------------------------------------------------------------------------- #

def _default(monkeypatch, provider):
    from idt_core import config as cfg_mod

    class Cfg:
        default_provider = provider

    monkeypatch.setattr(cfg_mod.UserConfig, "load", classmethod(lambda cls: Cfg()))


@pytest.mark.parametrize("configured,used", [
    ("claude", "claude"), ("anthropic", "claude"), ("openai", "openai"),
    ("claude-code", "claude-code"), ("ollama", "ollama"),
    ("windows-ai", "ollama"), ("codex", "ollama"), ("mlx", "ollama"), ("", "ollama"),
])
def test_chat_starts_with_the_default_provider_when_it_can_chat(configured, used, monkeypatch):
    _default(monkeypatch, configured)
    assert cli_main._chat_default_provider() == used


def test_chat_without_provider_uses_the_default(monkeypatch, capsys):
    """End to end as far as the key check: the configured Claude is what's asked for."""
    _default(monkeypatch, "claude")
    import idt_core.keys as keys
    monkeypatch.setattr(keys, "resolve_api_key", lambda *_a, **_k: None)
    monkeypatch.setattr(cli_main, "_chat_default_model", lambda canonical: "m")
    assert run_idt(monkeypatch, "chat", "-m", "hi", "--no-save") == 1
    err = capsys.readouterr().err
    assert "Claude" in err or "claude" in err.lower()
    assert "ollama" not in err.lower()


# --------------------------------------------------------------------------- #
# An empty reply                                                               #
# --------------------------------------------------------------------------- #

class _Engine:
    def __init__(self, events):
        self.events = events

    def send(self, *_a, **_k):
        yield from self.events


def _finished():
    return ChatFinished(message=None)


def test_a_reply_with_only_thinking_fails(capsys):
    engine = _Engine([ChatThinking("hmm"), ChatThinking("more"), _finished()])
    assert cli_main._chat_stream_turn(engine, "hi", None) is False
    err = capsys.readouterr().err
    assert "finished without an answer" in err
    assert "--max-tokens" in err and "--no-think" in err


def test_a_blank_reply_fails_without_the_thinking_hint(capsys):
    engine = _Engine([ChatDelta("  \n"), _finished()])
    assert cli_main._chat_stream_turn(engine, "hi", None) is False
    err = capsys.readouterr().err
    assert "finished without an answer." in err and "--no-think" not in err


def test_a_reply_with_text_succeeds(capsys):
    engine = _Engine([ChatThinking("hmm"), ChatDelta("Hello."), _finished()])
    assert cli_main._chat_stream_turn(engine, "hi", None) is True
    captured = capsys.readouterr()
    assert "Hello." in captured.out and "without an answer" not in captured.err


def test_one_shot_empty_reply_exits_1(monkeypatch):
    import idt_core.chat as chat_mod
    import idt_core.chat.providers as providers

    monkeypatch.setattr(providers, "create_chat_provider", lambda *a, **k: object())
    monkeypatch.setattr(chat_mod, "ChatEngine",
                        lambda *a, **k: _Engine([ChatThinking("x"), _finished()]))
    monkeypatch.setattr(cli_main, "_chat_default_model", lambda canonical: "m")
    assert run_idt(monkeypatch, "chat", "--provider", "ollama", "-m", "hi", "--no-save") == 1


# --------------------------------------------------------------------------- #
# Second review                                                                #
# --------------------------------------------------------------------------- #

def test_quiet_still_gets_the_thinking_hint(capsys):
    engine = _Engine([ChatThinking("hmm"), _finished()])
    assert cli_main._chat_stream_turn(engine, "hi", None, quiet=True) is False
    assert "--no-think" in capsys.readouterr().err


def test_show_thinking_without_thinking_gets_no_hint(capsys):
    engine = _Engine([_finished()])
    assert cli_main._chat_stream_turn(engine, "hi", None, show_thinking=True) is False
    err = capsys.readouterr().err
    assert "finished without an answer." in err and "--no-think" not in err


def test_passing_over_the_default_says_so(monkeypatch, capsys):
    _default(monkeypatch, "codex")
    assert cli_main._chat_default_provider() == "ollama"
    assert "Codex, can't chat here, so idt chat is using Ollama" in capsys.readouterr().err


def test_passing_over_the_default_is_quiet_with_quiet(monkeypatch, capsys):
    _default(monkeypatch, "windows-ai")
    assert cli_main._chat_default_provider(quiet=True) == "ollama"
    assert capsys.readouterr().err == ""


def test_a_resumed_conversation_names_its_own_provider(capsys):
    with pytest.raises(SystemExit) as exc:
        cli_main._chat_provider_or_exit("mlx", resumed=True)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "this conversation used MLX" in err and "--provider" in err


def test_chat_providers_come_from_the_registry():
    from idt_core.providers.registry import can_chat, runs_on_command_line
    assert cli_main._CHAT_PROVIDERS[0] == "ollama"
    assert all(can_chat(p) and runs_on_command_line(p) for p in cli_main._CHAT_PROVIDERS)
    assert "codex" not in cli_main._CHAT_PROVIDERS
    assert "windows-ai" not in cli_main._CHAT_PROVIDERS
