"""Provider lists say what each provider is and bills (#578). No windows.

The names are display only: saved settings, workspaces, reports and the
command line keep the keys, so every label has to map back to its key, and
every key saved by an older version has to find its label.
"""

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT), str(_ROOT / "imagedescriber")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from idt_core.providers import registry  # noqa: E402

pytestmark = pytest.mark.unit

#: The order and the names every provider list shows.
EXPECTED = [
    ("ollama", "Ollama"),
    ("openai", "OpenAI (API key)"),
    ("codex", "OpenAI (ChatGPT plan, via Codex)"),
    ("claude", "Claude (API key)"),
    ("claude-code", "Claude (Claude plan, via Claude Code)"),
    ("apple", "Apple Intelligence"),
    ("windows-ai", "Windows AI"),
    ("mlx", "MLX"),
]


def test_the_table_is_in_order_with_the_new_names():
    assert list(registry.PICKER_PROVIDERS) == EXPECTED


@pytest.mark.parametrize("key, label", EXPECTED)
def test_every_label_maps_back_to_its_key(key, label):
    assert registry.picker_label(key) == label
    assert registry.picker_key(label) == key
    assert registry.picker_key(key) == key


@pytest.mark.parametrize("saved, label", [
    # Keys as saved by older versions, in any case, and the old aliases.
    ("claude", "Claude (API key)"),
    ("anthropic", "Claude (API key)"),
    ("Claude", "Claude (API key)"),
    ("claude-code", "Claude (Claude plan, via Claude Code)"),
    ("claude_code", "Claude (Claude plan, via Claude Code)"),
    ("codex", "OpenAI (ChatGPT plan, via Codex)"),
    ("openai", "OpenAI (API key)"),
    ("OpenAI", "OpenAI (API key)"),
])
def test_a_saved_key_finds_its_label(saved, label):
    assert registry.picker_label(saved) == label


@pytest.mark.parametrize("old, key", [
    ("Claude Code", "claude-code"), ("Codex", "codex"), ("OpenAI", "openai"),
    ("Claude", "claude"), ("Windows AI", "windows-ai"), ("Windows-AI", "windows-ai"),
])
def test_the_names_lists_showed_before_still_resolve(old, key):
    assert registry.picker_key(old) == key


def test_a_provider_no_list_shows_gets_its_display_name():
    assert registry.picker_label("ollama_cloud") == registry.display_name("ollama_cloud")


def test_the_keys_and_the_command_line_names_do_not_change():
    """Display only: reports and the command line still use the plain names."""
    assert registry.display_name("claude-code") == "Claude Code"
    assert registry.display_name("codex") == "Codex"
    assert registry.display_name("openai") == "OpenAI"
    assert registry.display_name("claude") == "Claude"
    for key, _label in EXPECTED:
        assert key in registry.list_providers()


def test_imagedescriber_pickers_use_the_table(monkeypatch):
    import ai_providers

    # Every provider runnable, so nothing is filtered out.
    for name in ("_claude_code_provider", "_codex_provider", "_apple_provider",
                 "_windows_ai_provider", "_mlx_provider"):
        monkeypatch.setattr(getattr(ai_providers, name), "is_available", lambda: True)
    assert ai_providers.provider_picker_choices() == EXPECTED
    for key, label in EXPECTED:
        assert ai_providers.provider_key(label) == key
    assert ai_providers.provider_key("Ollama Cloud") == "ollama_cloud"
    assert ai_providers.provider_key("ollama_cloud") == "ollama_cloud"
    # Names pickers showed before #578 still resolve.
    for old, key in (("Claude Code", "claude-code"), ("Codex", "codex"),
                     ("OpenAI", "openai"), ("Claude", "claude"), ("anthropic", "claude")):
        assert ai_providers.provider_key(old) == key
