"""Every provider picker shows the #578 names, in order, with keys behind them.

Driven through the real dialogs: Processing Options, the chat window, the
Follow-up Question dialog, the Prompt Editor, Configure's default provider and
IDT Chat. Each shows "OpenAI (API key)", "OpenAI (ChatGPT plan, via Codex)",
"Claude (API key)" and "Claude (Claude plan, via Claude Code)", opens on the
provider a setting saved under its old key names, and hands back the key.

Every provider is reported as available, so these run on any machine. Nothing
here starts a provider or touches the network.
"""

import json
import os
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT), str(_ROOT / "imagedescriber"), str(_ROOT / "chatapp")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

REQUIRE_WX = os.environ.get("IDT_REQUIRE_WX") == "1"

try:
    import wx
except ImportError as _exc:  # pragma: no cover
    if REQUIRE_WX:
        raise
    wx = None
    _WX_ERROR = str(_exc)

pytestmark = pytest.mark.unit

if wx is None:  # pragma: no cover
    pytest.skip(f"wxPython unavailable: {_WX_ERROR}", allow_module_level=True)

import ai_providers  # noqa: E402
from idt_core.providers import catalog, claude_code, windows_ai  # noqa: E402

OLLAMA = "Ollama"
OPENAI = "OpenAI (API key)"
CODEX = "OpenAI (ChatGPT plan, via Codex)"
CLAUDE = "Claude (API key)"
CLAUDE_CODE = "Claude (Claude plan, via Claude Code)"

#: Every provider, in the order every list shows them.
ALL = [OLLAMA, OPENAI, CODEX, CLAUDE, CLAUDE_CODE, "Apple Intelligence", "Windows AI", "MLX"]

#: A saved key, and the item a picker must open on for it.
SAVED = [("ollama", OLLAMA), ("openai", OPENAI), ("codex", CODEX),
         ("claude", CLAUDE), ("claude-code", CLAUDE_CODE)]


@pytest.fixture(scope="module")
def wx_app():
    app = wx.App()
    yield app
    app.Destroy()


@pytest.fixture(autouse=True)
def everything_runs_here(monkeypatch):
    for instance in ai_providers.get_all_providers().values():
        monkeypatch.setattr(instance, "is_available", lambda: True)
    monkeypatch.setattr(claude_code, "is_available", lambda: True)
    monkeypatch.setattr(windows_ai, "is_available", lambda: True)
    monkeypatch.setattr(catalog, "_api_key_for", lambda _p: "test-key")
    monkeypatch.setattr(
        catalog, "_fetch",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no network in tests")),
    )
    catalog.invalidate()
    yield
    catalog.invalidate()


@pytest.fixture
def frame(wx_app):
    f = wx.Frame(None)
    yield f
    f.Destroy()


def _strings(choice):
    return [choice.GetString(i) for i in range(choice.GetCount())]


# --- Processing Options ------------------------------------------------------

def test_processing_options_lists_the_new_names_in_order(frame):
    import dialogs_wx

    dlg = dialogs_wx.ProcessingOptionsDialog({"default_provider": "ollama"},
                                             cached_ollama_models=[], parent=frame)
    try:
        assert _strings(dlg.provider_choice) == ALL
    finally:
        dlg.Destroy()


@pytest.mark.parametrize("saved, shown", SAVED)
def test_processing_options_opens_on_the_saved_provider(frame, saved, shown):
    import dialogs_wx

    dlg = dialogs_wx.ProcessingOptionsDialog({"default_provider": saved},
                                             cached_ollama_models=[], parent=frame)
    try:
        assert dlg.provider_choice.GetStringSelection() == shown
        assert dlg.get_config()["provider"] == saved
    finally:
        dlg.Destroy()


# --- Chat window -------------------------------------------------------------

def test_chat_window_lists_the_new_names_in_order(frame):
    """Chat leaves out what can't hold a conversation: Codex and Windows AI."""
    import chat_window_wx

    dlg = chat_window_wx.ChatDialog(frame, {"default_provider": "ollama"},
                                    cached_ollama_models=[])
    try:
        assert _strings(dlg.provider_choice) == [OLLAMA, OPENAI, CLAUDE, CLAUDE_CODE,
                                                 "Apple Intelligence", "MLX"]
        assert dlg.provider_choice.SetStringSelection(CLAUDE)
        dlg.on_provider_changed(None)
        assert dlg.get_selections()["provider"] == "claude"
    finally:
        dlg.Destroy()


# --- Follow-up Question -------------------------------------------------------

def test_followup_lists_names_not_keys(frame):
    import dialogs_wx

    dlg = dialogs_wx.FollowupQuestionDialog(
        frame, "claude", "claude-sonnet-5", "preview", {}, cached_ollama_models=[],
        # As the caller passes them: keys, in get_available_providers() order.
        available_providers=["ollama", "openai", "claude", "claude-code", "codex", "mlx"])
    try:
        assert _strings(dlg.provider_choice) == [OLLAMA, OPENAI, CODEX, CLAUDE,
                                                 CLAUDE_CODE, "MLX"]
    finally:
        dlg.Destroy()


@pytest.mark.parametrize("saved, shown", SAVED)
def test_followup_opens_on_the_original_provider_and_returns_its_key(frame, saved, shown):
    import dialogs_wx

    dlg = dialogs_wx.FollowupQuestionDialog(
        frame, saved, "", "preview", {}, cached_ollama_models=[],
        available_providers=["ollama", "openai", "claude", "claude-code", "codex"])
    try:
        assert dlg.provider_choice.GetStringSelection() == shown
        assert dlg.get_values()["provider"] == saved
        # The "Original:" line names the provider as the list does.
        labels = [w.GetLabel() for w in dlg.GetChildren() if isinstance(w, wx.StaticText)]
        assert any(label.startswith(f"Original: {shown} - ") for label in labels), labels
    finally:
        dlg.Destroy()


def test_followup_returns_the_key_of_a_provider_the_user_switches_to(frame):
    import dialogs_wx

    dlg = dialogs_wx.FollowupQuestionDialog(
        frame, "openai", "gpt-5.2", "preview", {}, cached_ollama_models=[],
        available_providers=["ollama", "openai", "claude", "claude-code", "codex"])
    try:
        assert dlg.provider_choice.SetStringSelection(CLAUDE_CODE)
        dlg.on_provider_changed(None)
        values = dlg.get_values()
        assert values["provider"] == "claude-code"
        assert values["model"] in ("haiku", "sonnet", "opus")
    finally:
        dlg.Destroy()


# --- Prompt Editor -------------------------------------------------------------

def _prompt_editor_config(default_provider):
    """Write the user's settings file the Prompt Editor reads (the test's scratch dir)."""
    from idt_core.config_loader import get_user_config_dir

    user = get_user_config_dir()
    user.mkdir(parents=True, exist_ok=True)
    shipped = json.loads((_ROOT / "scripts" / "image_describer_config.json")
                         .read_text(encoding="utf-8"))
    shipped["default_provider"] = default_provider
    path = user / "image_describer_config.json"
    path.write_text(json.dumps(shipped), encoding="utf-8")
    return path


@pytest.fixture
def no_message_boxes(monkeypatch):
    import prompt_editor_dialog

    def _no_message(*args, **_kwargs):
        raise AssertionError(f"a message box opened: {args}")
    for name in ("show_error", "show_warning", "show_info"):
        if hasattr(prompt_editor_dialog, name):
            monkeypatch.setattr(prompt_editor_dialog, name, _no_message)
    monkeypatch.setattr(wx, "MessageBox", _no_message)


def test_prompt_editor_lists_the_new_names_in_order(frame, no_message_boxes):
    import prompt_editor_dialog

    _prompt_editor_config("ollama")
    dlg = prompt_editor_dialog.PromptEditorDialog(frame)
    try:
        # Windows AI keeps the typed name this list has always shown.
        assert _strings(dlg.provider_combo) == [
            OLLAMA, OPENAI, CODEX, CLAUDE, CLAUDE_CODE, "Apple Intelligence", "Windows-AI", "MLX"]
    finally:
        dlg.Destroy()


@pytest.mark.parametrize("saved, shown", SAVED)
def test_prompt_editor_opens_on_the_saved_provider_and_saves_the_key(
        frame, no_message_boxes, saved, shown):
    import prompt_editor_dialog

    path = _prompt_editor_config(saved)
    dlg = prompt_editor_dialog.PromptEditorDialog(frame)
    try:
        assert dlg.provider_combo.GetStringSelection() == shown
        assert dlg._selected_provider() == saved
        assert dlg.save_config_internal() is True
        assert json.loads(path.read_text(encoding="utf-8"))["default_provider"] == saved
    finally:
        dlg.Destroy()


# --- Configure -------------------------------------------------------------------

def test_configure_lists_the_default_provider_by_the_new_names_in_order(wx_app, monkeypatch):
    from types import SimpleNamespace

    import configure_dialog

    monkeypatch.setattr(configure_dialog.platform, "system", lambda: "Linux")
    meta = configure_dialog.ConfigureDialog.build_settings_metadata(
        SimpleNamespace(_get_ollama_models=lambda: []))
    info = meta["AI Model Settings"]["default_provider"]
    dlg = configure_dialog.SettingEditDialog(None, "default_provider", "codex", info)
    try:
        assert _strings(dlg.editor) == [OLLAMA, OPENAI, CODEX, CLAUDE, CLAUDE_CODE]
        assert dlg.editor.GetStringSelection() == CODEX
        assert dlg.GetValue() == "codex"
    finally:
        dlg.Destroy()


# --- IDT Chat ----------------------------------------------------------------------

@pytest.fixture
def idt_chat(monkeypatch):
    import chat_app_wx

    for check in ("_mlx_is_usable", "_claude_code_is_usable", "_apple_is_usable"):
        monkeypatch.setattr(chat_app_wx.ProviderDialog, check, staticmethod(lambda: True))
    return chat_app_wx


def test_idt_chat_lists_the_new_names_in_order(frame, idt_chat):
    """IDT Chat has no Codex: Codex can't hold a conversation."""
    dlg = idt_chat.ProviderDialog(frame, "ollama", "")
    try:
        assert _strings(dlg.provider_choice) == [OLLAMA, OPENAI, CLAUDE, CLAUDE_CODE,
                                                 "Apple Intelligence", "MLX"]
    finally:
        dlg.Destroy()


@pytest.mark.parametrize("saved, shown", [s for s in SAVED if s[0] != "codex"])
def test_idt_chat_opens_on_the_saved_provider_and_returns_its_key(frame, idt_chat, saved, shown):
    dlg = idt_chat.ProviderDialog(frame, saved, "")
    try:
        assert dlg.provider_choice.GetStringSelection() == shown
        assert dlg.get_selection()[0] == saved
    finally:
        dlg.Destroy()
