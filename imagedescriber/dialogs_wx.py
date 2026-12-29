"""
wxPython Dialog classes for Image Describer

This module contains all dialog windows used in the Image Describer wxPython application.
All dialogs use shared utilities and follow accessibility best practices.
"""

import os
import sys
import json
import logging
from pathlib import Path
from typing import List, Dict, Optional, Any, Callable

import wx
import platform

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

# Import shared utilities
from shared.wx_common import (
    show_error,
    show_warning,
    show_info,
    ask_yes_no,
    select_directory_dialog,
    open_file_dialog,
    save_file_dialog,
    number_field,
    refuse_bad_number,
    set_screen_reader_name,
    NoFocusPanel,
)
from shared.number_entry import (validate_number, VIDEO_INTERVAL_RANGE,
                                 SCENE_THRESHOLD_RANGE)
from shared.mac_accessibility import (
    set_accessible_help as set_mac_accessible_help,
    set_accessible_name as set_mac_accessible_name,
)

try:
    from idt_core.config_loader import load_json_config
except ImportError:
    load_json_config = None

# Get logger for this module
logger = logging.getLogger(__name__)

# Import data models (framework-independent) from same directory
try:
    from .data_models import ImageDescription, ImageItem, ImageWorkspace
except ImportError:
    # Fallback for direct execution
    from data_models import ImageDescription, ImageItem, ImageWorkspace

try:
    from idt_core.config import DEFAULT_OLLAMA_MODEL
except ImportError:
    DEFAULT_OLLAMA_MODEL = DEFAULT_OLLAMA_MODEL


# "claude-code" -> "Claude Code". idt_core imports the same way in dev and
# frozen builds, so no try/except fallback is needed.
from idt_core.providers.registry import display_name as _display_provider  # noqa: E402
# "claude-haiku-5-5" -> "Claude Haiku 5.5": the name is what's spoken.
from idt_core.providers.catalog import model_display_name as _display_model  # noqa: E402
# What a provider picker shows ("codex" -> "OpenAI (ChatGPT plan, via Codex)"),
# and the order pickers list providers in (#578).
from idt_core.providers.registry import picker_label as _provider_label  # noqa: E402
from idt_core.providers.registry import PICKER_PROVIDERS as _PICKER_PROVIDERS  # noqa: E402


# Picker label -> provider key ("Claude (API key)" -> "claude"). Not
# .lower(): that only works while every label is its key in title case.
try:
    from ai_providers import provider_key as _provider_key  # frozen mode
    from ai_providers import provider_uses_prompt as _uses_prompt
except ImportError:
    from imagedescriber.ai_providers import provider_key as _provider_key  # dev mode
    from imagedescriber.ai_providers import provider_uses_prompt as _uses_prompt


def set_accessible_name(widget, name):
    """Name a widget for screen readers, on both platforms.

    This used to call ``widget.SetAccessibleName()`` behind a ``hasattr``
    guard. **wxPython has no such method** -- the guard was always False, so
    every one of the calls in this file did nothing at all, on Windows as much
    as on macOS. The dialogs looked carefully labelled and were not.

    ``SetName`` is the method that exists, and it is what NVDA and Narrator
    read. macOS needs the name pushed to NSAccessibility on top, because wx
    carries it nowhere there.
    """
    try:
        widget.SetName(name)
    except (AttributeError, RuntimeError):
        return
    set_mac_accessible_name(widget, name)   # no-op off macOS


def set_accessible_description(widget, desc):
    """Attach a longer explanation, where the platform has somewhere for it.

    Same story as above: ``SetAccessibleDescription`` does not exist in
    wxPython either. macOS does have somewhere to put this -- the control's
    accessibility help, read after its name -- and Windows has no wx-level
    equivalent, so there it stays a no-op. Kept rather than deleted because the
    call sites carry real explanations worth speaking.
    """
    set_mac_accessible_help(widget, desc)


class DirectorySelectionDialog(wx.Dialog):
    """Dialog for selecting directory with options for recursive search and multiple directories"""
    
    def __init__(self, existing_directories: List[str], parent=None):
        super().__init__(
            parent,
            title="Select Image Directory",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER
        )
        
        self.selected_directory = ""
        self.recursive_search = False
        self.add_to_existing = False
        
        self.init_ui(existing_directories)
        self.SetSize((600, 500))
        self.Centre()
        
        # Set initial focus to browse button for accessibility
        wx.CallAfter(self.browse_btn.SetFocus)
    
    def init_ui(self, existing_directories: List[str]):
        """Initialize the dialog UI"""
        main_sizer = wx.BoxSizer(wx.VERTICAL)
        
        # Directory selection group
        dir_box = wx.StaticBox(self, label="Directory Selection")
        dir_sizer = wx.StaticBoxSizer(dir_box, wx.VERTICAL)
        
        self.dir_label = wx.StaticText(self, label="No directory selected")
        set_accessible_name(self.dir_label, "Selected directory")
        dir_sizer.Add(self.dir_label, 0, wx.ALL | wx.EXPAND, 5)
        
        self.browse_btn = wx.Button(self, label="&Browse for Directory...")
        set_accessible_name(self.browse_btn, "Browse for directory")
        set_accessible_description(self.browse_btn, "Open directory chooser to select an image directory")
        self.browse_btn.Bind(wx.EVT_BUTTON, self.on_browse)
        dir_sizer.Add(self.browse_btn, 0, wx.ALL | wx.EXPAND, 5)
        
        main_sizer.Add(dir_sizer, 0, wx.ALL | wx.EXPAND, 10)
        
        # Options group
        options_box = wx.StaticBox(self, label="Options")
        options_sizer = wx.StaticBoxSizer(options_box, wx.VERTICAL)
        
        self.recursive_cb = wx.CheckBox(self, label="&Search subdirectories recursively")
        self.recursive_cb.SetToolTip("When checked, searches all subdirectories for images")
        set_accessible_name(self.recursive_cb, "Search subdirectories recursively")
        options_sizer.Add(self.recursive_cb, 0, wx.ALL, 5)
        
        self.add_to_existing_cb = wx.CheckBox(self, label="&Add to existing workspace")
        set_accessible_name(self.add_to_existing_cb, "Add to existing workspace")
        if existing_directories:
            tip = "Add to existing directories:\n" + "\n".join([Path(d).name for d in existing_directories[:5]])
            self.add_to_existing_cb.SetToolTip(tip)
        else:
            self.add_to_existing_cb.SetToolTip("No existing directories in workspace")
            self.add_to_existing_cb.Enable(False)
        self.add_to_existing_cb.Bind(wx.EVT_CHECKBOX, self.on_add_to_existing_changed)
        options_sizer.Add(self.add_to_existing_cb, 0, wx.ALL, 5)
        
        main_sizer.Add(options_sizer, 0, wx.ALL | wx.EXPAND, 10)
        
        # Existing directories display
        self.existing_sizer = None  # Store reference for show/hide
        self.existing_list = None  # Store listbox reference
        if existing_directories:
            existing_box = wx.StaticBox(
                self,
                label=f"Current Workspace Directories ({len(existing_directories)})"
            )
            self.existing_sizer = wx.StaticBoxSizer(existing_box, wx.VERTICAL)
            
            # Use accessible ListBox instead of ScrolledWindow with StaticText
            # This allows screen readers to read each directory name properly
            self.existing_list = wx.ListBox(
                self,
                size=(-1, 150),
                name="Current workspace directories",
                style=wx.LB_SINGLE | wx.LB_NEEDED_SB
            )
            
            # Add directory names to listbox
            for directory in existing_directories:
                self.existing_list.Append(str(Path(directory).name), directory)
            
            self.existing_sizer.Add(self.existing_list, 1, wx.EXPAND | wx.ALL, 5)
            main_sizer.Add(self.existing_sizer, 1, wx.ALL | wx.EXPAND, 10)
            
            # Initially hide the existing directories list
            self.existing_sizer.ShowItems(False)
            self.existing_list.Show(False)
        
        # Dialog buttons
        btn_sizer = self.CreateButtonSizer(wx.OK | wx.CANCEL)
        main_sizer.Add(btn_sizer, 0, wx.ALL | wx.EXPAND, 10)
        
        self.SetSizer(main_sizer)
        
        # Update button state (disable OK until directory selected)
        self.update_ok_button()
        
        # Enable tab traversal for all controls
        self.browse_btn.SetCanFocus(True)
        self.recursive_cb.SetCanFocus(True)
        self.add_to_existing_cb.SetCanFocus(True)
    
    def on_browse(self, event):
        """Browse for directory"""
        dir_path = select_directory_dialog(self, "Select Image Directory")
        if dir_path:
            self.selected_directory = dir_path
            self.dir_label.SetLabel(str(Path(dir_path).name))
            self.dir_label.SetToolTip(dir_path)
            self.update_ok_button()
    
    def on_add_to_existing_changed(self, event):
        """Handle add to existing checkbox state change"""
        if self.existing_sizer and self.existing_list:
            # Show/hide existing directories list based on checkbox state
            show = self.add_to_existing_cb.GetValue()
            self.existing_sizer.ShowItems(show)
            self.existing_list.Show(show)
            self.Layout()
    
    def update_ok_button(self):
        """Enable/disable OK button based on selection"""
        ok_btn = self.FindWindowById(wx.ID_OK)
        if ok_btn:
            ok_btn.Enable(bool(self.selected_directory))
    
    def get_selection(self):
        """Get the user's selections"""
        return {
            'directory': self.selected_directory,
            'recursive': self.recursive_cb.GetValue(),
            'add_to_existing': self.add_to_existing_cb.GetValue()
        }


class ApiKeyDialog(wx.Dialog):
    """Dialog for entering API key file path"""
    
    def __init__(self, provider_name: str, parent=None):
        super().__init__(
            parent,
            title=f"{provider_name} API Key",
            style=wx.DEFAULT_DIALOG_STYLE
        )
        
        self.api_key_file = ""
        self.init_ui(provider_name)
        self.SetSize((500, 200))
        self.Centre()
    
    def init_ui(self, provider_name: str):
        """Initialize the dialog UI"""
        main_sizer = wx.BoxSizer(wx.VERTICAL)
        
        # Instructions
        info_text = wx.StaticText(
            self,
            label=f"{provider_name} requires an API key.\n"
                  f"Please select your API key file (or enter the API key directly):"
        )
        main_sizer.Add(info_text, 0, wx.ALL, 10)
        
        # File selection
        file_sizer = wx.BoxSizer(wx.HORIZONTAL)
        
        self.file_text = wx.TextCtrl(self, name="Configuration file path")
        self.file_text.SetHint("Path to API key file or API key")
        file_sizer.Add(self.file_text, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 5)
        
        browse_btn = wx.Button(self, label="Browse...")
        browse_btn.Bind(wx.EVT_BUTTON, self.on_browse)
        file_sizer.Add(browse_btn, 0, wx.ALIGN_CENTER_VERTICAL)
        
        main_sizer.Add(file_sizer, 0, wx.ALL | wx.EXPAND, 10)
        
        # Dialog buttons
        btn_sizer = self.CreateButtonSizer(wx.OK | wx.CANCEL)
        main_sizer.Add(btn_sizer, 0, wx.ALL | wx.EXPAND, 10)
        
        self.SetSizer(main_sizer)
    
    def on_browse(self, event):
        """Browse for API key file"""
        file_path = open_file_dialog(
            self,
            "Select API Key File",
            None,
            "Text files (*.txt)|*.txt|All files (*.*)|*.*"
        )
        if file_path:
            self.file_text.SetValue(file_path)
    
    def get_api_key_file(self):
        """Get the API key file path or key"""
        return self.file_text.GetValue().strip()


# ---------------------------------------------------------------------------
# Module-level helper — shared by ProcessingOptionsDialog and
# FollowupQuestionDialog to build the contextual description shown below the
# model dropdown.
# ---------------------------------------------------------------------------

def _known_thinking_model(model: str) -> bool:
    """From the capability probe ImageDescriber already made when it listed the
    models. Never a request of its own: these run on the UI thread on every
    arrow press, where one localhost request measured over 2 seconds (#392)."""
    try:
        from ai_providers import _ollama_provider
        return _ollama_provider.known_thinking_model(model)
    except Exception:                                               # noqa: BLE001
        return False


def _ollama_thinking_hint(model_id: str, installed=None) -> str:
    """Why a thinking model is slow, and the faster edition if installed (#392)."""
    try:
        from idt_core.providers.ollama import thinking_hint
        return thinking_hint(model_id, installed or [],
                             can_think=_known_thinking_model(model_id))
    except Exception:                                               # noqa: BLE001
        return ""


def _append_ollama_models(combo, models) -> None:
    """Fill a describe picker: thinking models flagged, the model name as data."""
    try:
        from idt_core.providers.ollama import picker_label
    except Exception:                                               # noqa: BLE001
        picker_label = None
    for model in sorted(models):
        label = model
        if picker_label is not None:
            label = picker_label(model, can_think=_known_thinking_model(model))
        combo.Append(label, model)


def _select_by_data(combo, value) -> bool:
    for i in range(combo.GetCount()):
        if combo.GetClientData(i) == value:
            combo.SetSelection(i)
            return True
    return False


def _get_model_description_text(provider: str, model_id: str, installed=None) -> str:
    """Return a one-or-two-line guidance string for the selected model.

    Format (paid providers):
        [★ Recommended | ] <cost tier> | <description>
        [⚠ <notes>]

    Returns an empty string if metadata is unavailable.
    """
    provider = (provider or "").lower()

    if provider == "mlx":
        _mlx_descriptions = {
            "mlx-community/Qwen3-VL-4B-Instruct-4bit":
                "★ Recommended · Alibaba Qwen3-VL · 4 B params · ~3.1 GB download\n"
                "Current best quality/speed balance for on-device captioning (2026). "
                "Upgraded visual perception, OCR and spatial reasoning over Qwen2.5-VL. "
                "Runs comfortably on 16 GB Apple Silicon. Best default for most users.",
            "mlx-community/Qwen3-VL-8B-Instruct-4bit":
                "Alibaba Qwen3-VL · 8 B params · ~5.8 GB download\n"
                "Higher quality than the 4B with richer, more accurate descriptions. "
                "16 GB+ Apple Silicon recommended. Choose when quality matters more than speed.",
            "mlx-community/Qwen2-VL-2B-Instruct-4bit":
                "Alibaba Qwen2-VL · 2 B params · ~1.5 GB download\n"
                "Fastest Qwen option (~35 tok/s on M-series). Solid all-round descriptions "
                "in very short time. Good starting point for large batches.",
            "mlx-community/Qwen2.5-VL-3B-Instruct-4bit":
                "Alibaba Qwen2.5-VL · 3 B params · ~2.0 GB download\n"
                "Updated Qwen2.5 architecture with improved instruction-following over the 2B. "
                "Good balance of speed and description quality.",
            "mlx-community/Qwen2.5-VL-7B-Instruct-4bit":
                "Alibaba Qwen2.5-VL · 7 B params · ~4.5 GB download\n"
                "Best quality of the Qwen family. Noticeably more detailed and accurate "
                "descriptions than the 3B. Recommended when quality matters more than speed.",
            "mlx-community/gemma-3-4b-it-qat-4bit":
                "Google Gemma 3 · 4 B params · ~2.5 GB download · QAT quantization\n"
                "Quantization-Aware Training gives better accuracy at 4-bit than standard PTQ. "
                "Produces natural, fluent English prose. Strong at scene and context description.",
            "mlx-community/gemma-3-12b-it-4bit":
                "Google Gemma 3 · 12 B params · ~8.0 GB download\n"
                "Noticeably richer descriptions than the 4B with still-reasonable speed. "
                "Recommended for 16 GB+ Apple Silicon Macs wanting better quality without cloud cost.",
            "mlx-community/gemma-3-27b-it-4bit":
                "Google Gemma 3 · 27 B params · ~16.8 GB download\n"
                "Highest quality Gemma option for on-device inference. Requires 32 GB+ Apple Silicon. "
                "Best choice when description quality is the top priority and cloud cost should be zero.",
            "mlx-community/phi-3.5-vision-instruct-4bit":
                "Microsoft Phi-3.5 Vision · 3.8 B params · ~2.5 GB download\n"
                "Excels at reading text within images (signs, labels, documents) and producing "
                "structured, detail-oriented descriptions. Good choice for images with text.",
            "mlx-community/SmolVLM-Instruct-4bit":
                "HuggingFace SmolVLM · 2 B params · ~0.5 GB download\n"
                "Smallest and fastest model (~42 tok/s). Descriptions are shorter and more "
                "concise than larger models. Best for quick previews or very large batches.",
            "mlx-community/Llama-3.2-11B-Vision-Instruct-4bit":
                "Meta Llama 3.2 Vision · 11 B params · ~6.5 GB download\n"
                "⚠ Very slow on 16 GB RAM (~1–2 tok/s; ~8–10 min per image). "
                "Best results on 32 GB+ Apple Silicon. Highest potential quality of the set.",
        }
        if model_id and model_id in _mlx_descriptions:
            return _mlx_descriptions[model_id]
        # Fallback for unknown/custom models
        return (
            f"{model_id} — " if model_id else ""
        ) + (
            "Metal GPU inference on Apple Silicon. No API key or cloud cost. "
            "macOS only. Models download once to ~/.cache/huggingface/hub/."
        )

    if provider == "ollama":
        if not model_id:
            return "Local Ollama models have no API cost. Requires Ollama running locally."
        text = f"{model_id} — Local AI model running via Ollama. No API key or cloud cost."
        hint = _ollama_thinking_hint(model_id, installed)
        return f"{text}\n{hint}" if hint else text

    if provider == "apple":
        from idt_core.providers import catalog

        entry = catalog.model_entry(provider, model_id)
        # The catalog entry already says it is local, free and offline, so the
        # note adds what a picker cannot see: the machine requirement and the
        # one-time setup step, which needs an administrator.
        parts = [entry.description] if entry.description else []
        parts.append("Needs macOS 27 on Apple Silicon, with the terms accepted "
                     "once via 'sudo fm license'")
        return " | ".join(parts)

    if provider == "windows-ai":
        from idt_core.providers import catalog

        entry = catalog.model_entry(provider, model_id)
        # The catalog entry already says where it runs and what it costs; add
        # that the prompt below isn't used.
        parts = [entry.description] if entry.description else []
        parts.append("Takes no prompt")
        return " | ".join(parts)

    if provider == "claude-code":
        from idt_core.providers import catalog

        entry = catalog.model_entry(provider, model_id)
        parts = ["★ Recommended"] if entry.recommended else []
        if entry.description:
            parts.append(entry.description)
        parts.append("Uses your Claude subscription through Claude Code; no API key or API charges")
        return " | ".join(parts)

    if provider == "codex":
        from idt_core.providers import catalog

        entry = catalog.model_entry(provider, model_id)
        # The entry's description already says it uses the ChatGPT plan.
        parts = [entry.description] if entry.description else []
        parts.append("Through Codex; no API key or API charges")
        return " | ".join(parts)

    if provider in ("openai", "claude"):
        # Read through the model catalog so a model the API lists but we ship no
        # metadata for says so plainly, rather than falling back to a generic
        # "see the pricing page" line that reads as though we knew nothing was
        # unusual about it (issue #267).
        from idt_core.providers import catalog

        entry = catalog.model_entry(provider, model_id)
        vendor = "OpenAI" if provider == "openai" else "Anthropic Claude"
        pricing = ("openai.com/api/pricing" if provider == "openai"
                   else "anthropic.com/pricing")

        if entry.source == "live":
            return (
                f"{model_id} — newly released {vendor} model. IDT has no recorded "
                f"context window or cost for it yet, so token budgeting uses a "
                f"conservative default. See {pricing} for cost details."
            )

        parts: list[str] = []
        if entry.recommended:
            parts.append("★ Recommended")
        if entry.cost:
            parts.append(entry.cost)
        if entry.description:
            parts.append(entry.description)
        if entry.source == "retired":
            parts.append("no longer offered by the API for this account")
        if not parts:
            return f"{model_id} — {vendor} model. See {pricing} for cost details."
        return " | ".join(parts)

    return ""


class FollowupQuestionDialog(wx.Dialog):
    """Dialog for asking follow-up questions with model selection"""
    
    def __init__(self, parent, original_provider: str, original_model: str, 
                 description_preview: str, config: dict, cached_ollama_models=None,
                 available_providers=None):
        super().__init__(
            parent,
            title="Ask Follow-up Question",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER
        )
        
        # A follow-up question is a prompt. A description made by a provider
        # that takes none (Windows AI) is followed up with another provider,
        # chosen afresh: carrying its kind over as a model would mean nothing.
        # What the description was made with, for the "Original:" line.
        self._made_with = (original_provider, original_model)
        if original_provider and not _uses_prompt(original_provider):
            original_provider, original_model = "", ""
        self.original_provider = original_provider
        self.original_model = original_model
        self.config = config
        self.cached_ollama_models = cached_ollama_models  # Use cached models to avoid blocking
        # Only show providers that are actually configured/available on this
        # machine. The caller normally passes this; the fallback is used when
        # its own lookup raised. That fallback used to be a hardcoded list
        # including "mlx", which put MLX back in front of Windows users
        # whenever the caller's try/except fired (issue #271).
        if not available_providers:
            try:
                from ai_providers import provider_picker_choices
            except ImportError:
                from imagedescriber.ai_providers import provider_picker_choices
            available_providers = [key for key, _ in provider_picker_choices(needs_prompt=True)]
        self.available_providers = [p for p in available_providers if _uses_prompt(p)]
        self.question = ""
        self.selected_provider = original_provider
        self.selected_model = original_model
        
        self.init_ui(description_preview)
        self.SetSize((600, 500))
        self.Centre()
    
    def init_ui(self, description_preview: str):
        """Initialize the dialog UI"""
        main_sizer = wx.BoxSizer(wx.VERTICAL)
        
        # Show existing description preview
        desc_box = wx.StaticBox(self, label="Existing Description (preview)")
        desc_sizer = wx.StaticBoxSizer(desc_box, wx.VERTICAL)
        
        desc_text = wx.TextCtrl(
            self,
            value=description_preview,
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_WORDWRAP
        )
        desc_text.SetMinSize((550, 100))
        set_accessible_name(desc_text, "Existing description preview")
        desc_sizer.Add(desc_text, 0, wx.ALL | wx.EXPAND, 5)
        
        main_sizer.Add(desc_sizer, 0, wx.ALL | wx.EXPAND, 10)
        
        # Model selection section
        model_box = wx.StaticBox(self, label="AI Model for Follow-up")
        model_sizer = wx.StaticBoxSizer(model_box, wx.VERTICAL)
        
        # Show the original model by its name, for every provider.
        made_with_provider, made_with_model = self._made_with
        original_model_display = _display_model(made_with_provider, made_with_model)
        original_label = wx.StaticText(
            self,
            # The picker's name for the provider, so the line matches the list
            # below it (#578).
            label=f"Original: {_provider_label(made_with_provider)} - {original_model_display}"
        )
        original_label.SetFont(original_label.GetFont().MakeItalic())
        model_sizer.Add(original_label, 0, wx.ALL, 5)
        
        # Provider selection
        provider_sizer = wx.BoxSizer(wx.HORIZONTAL)
        provider_label = wx.StaticText(self, label="&Provider:")
        provider_sizer.Add(provider_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 5)
        
        # Build provider list; ensure the original provider is always present so
        # the pre-selection below never silently picks the wrong entry. The
        # list shows picker labels, in picker order; the keys stay behind them
        # in self._provider_keys, which is what get_values() returns (#578).
        keys = []
        for provider in self.available_providers:
            key = _provider_key(provider)
            if key not in keys:
                keys.append(key)
        order = [key for key, _ in _PICKER_PROVIDERS]
        keys.sort(key=lambda k: order.index(k) if k in order else len(order))
        original_key = _provider_key(self.original_provider) if self.original_provider else ""
        if original_key and original_key not in keys:
            keys.insert(0, original_key)
        self._provider_keys = keys
        self.provider_choice = wx.Choice(self, choices=[_provider_label(k) for k in keys])
        if original_key in keys:
            self.provider_choice.SetSelection(keys.index(original_key))
        elif self.provider_choice.GetCount():
            self.provider_choice.SetSelection(0)
        self.provider_choice.Bind(wx.EVT_CHOICE, self.on_provider_changed)
        set_accessible_name(self.provider_choice, "AI provider")
        provider_sizer.Add(self.provider_choice, 1, wx.EXPAND)
        
        model_sizer.Add(provider_sizer, 0, wx.ALL | wx.EXPAND, 5)
        
        # Model name input
        model_name_sizer = wx.BoxSizer(wx.HORIZONTAL)
        model_label = wx.StaticText(self, label="&Model:")
        model_name_sizer.Add(model_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 5)
        
        # ACCESSIBILITY FIX: Use wx.Choice instead of wx.ComboBox to avoid macOS VoiceOver crash
        # wx.ComboBox causes pointer authentication trap in objc_opt_respondsToSelector
        # when accessibility queries parent hierarchy during selection changes
        self.model_combo = wx.Choice(self)
        set_accessible_name(self.model_combo, "Model name")
        self.model_combo.Bind(wx.EVT_CHOICE, self.on_model_changed)
        model_name_sizer.Add(self.model_combo, 1, wx.EXPAND)

        model_sizer.Add(model_name_sizer, 0, wx.ALL | wx.EXPAND, 5)

        # Model description — read-only hint updated whenever provider or model changes.
        # Must have a visible border so it appears in the keyboard tab order for VoiceOver.
        self.model_desc_text = wx.TextCtrl(
            self,
            style=wx.TE_READONLY | wx.TE_MULTILINE | wx.TE_WORDWRAP | wx.TE_NO_VSCROLL,
            name="Model description"
        )
        self.model_desc_text.SetMinSize((-1, 52))
        # set_accessible_name is SetName (plus macOS), which a Windows edit box
        # ignores: NVDA said "edit read only multi line moondream..." with no
        # name (#418). An accessible object gives it one there.
        set_accessible_name(self.model_desc_text, "Model description")
        set_screen_reader_name(self.model_desc_text, "Model description")
        model_sizer.Add(self.model_desc_text, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 5)

        main_sizer.Add(model_sizer, 0, wx.ALL | wx.EXPAND, 10)

        # Populate models for current provider
        self.populate_models()

        # Question input
        question_box = wx.StaticBox(self, label="Your Follow-up Question")
        question_sizer = wx.StaticBoxSizer(question_box, wx.VERTICAL)

        self.question_text = wx.TextCtrl(
            self,
            value="",
            style=wx.TE_MULTILINE | wx.TE_WORDWRAP,
            name="Follow-up question"
        )
        self.question_text.SetMinSize((550, 120))
        self.question_text.SetHint("Enter your question about this image...")
        set_accessible_name(self.question_text, "Follow-up question")
        question_sizer.Add(self.question_text, 1, wx.ALL | wx.EXPAND, 5)
        
        main_sizer.Add(question_sizer, 1, wx.ALL | wx.EXPAND, 10)
        
        # Dialog buttons
        btn_sizer = self.CreateButtonSizer(wx.OK | wx.CANCEL)
        main_sizer.Add(btn_sizer, 0, wx.ALL | wx.EXPAND, 10)
        
        self.SetSizer(main_sizer)
        
        # Set focus to question input
        wx.CallAfter(self.question_text.SetFocus)
    
    def _selected_provider(self) -> str:
        """The key of the provider the picker shows: the list shows labels."""
        index = self.provider_choice.GetSelection()
        if 0 <= index < len(self._provider_keys):
            return self._provider_keys[index]
        return _provider_key(self.provider_choice.GetStringSelection())

    def on_provider_changed(self, event):
        """Handle provider change - update available models"""
        self.populate_models()
        # update_model_description() is called at the end of populate_models()

    def on_model_changed(self, event):
        """Handle model selection change - refresh description hint"""
        self.update_model_description()

    def update_model_description(self):
        """Refresh the description text below the model choice widget."""
        if not hasattr(self, 'model_desc_text'):
            return
        provider = self._selected_provider()
        selection = self.model_combo.GetSelection()
        model_id = ""
        if selection != wx.NOT_FOUND:
            try:
                client_data = self.model_combo.GetClientData(selection)
                model_id = client_data if client_data is not None else self.model_combo.GetStringSelection()
            except Exception:
                model_id = self.model_combo.GetStringSelection()
        text = _get_model_description_text(provider, model_id,
                                           getattr(self, 'cached_ollama_models', None))
        self.model_desc_text.ChangeValue(text)

    def populate_models(self):
        """Populate model choice based on selected provider - uses cached models to avoid blocking UI"""
        provider = self._selected_provider()

        # Capture current selection by API ID (client data) before clearing.
        # On the very first call the combo is empty, so fall back to original_model
        # so the dialog pre-selects the model that was used for the existing description.
        current_selection = self.model_combo.GetSelection()
        if current_selection != wx.NOT_FOUND:
            try:
                cd = self.model_combo.GetClientData(current_selection)
                current_model_id = cd if cd is not None else self.model_combo.GetStringSelection()
            except Exception:
                current_model_id = self.model_combo.GetStringSelection()
        else:
            # First call — default to the model used for the original description
            current_model_id = self.original_model

        # A model id only means anything within its own provider. The captured
        # id above belongs to whichever provider was showing a moment ago, so
        # once the user switches, carrying it forward would put (and select) an
        # OpenAI model in the Claude list.
        previous_provider = getattr(self, '_populated_provider', None)
        if previous_provider is None:
            same_provider = bool(self.original_provider) and \
                provider == _provider_key(self.original_provider)
        else:
            same_provider = provider == previous_provider
        keep_current = [current_model_id] if (same_provider and current_model_id) else []
        self._populated_provider = provider

        # Clear choices
        self.model_combo.Clear()
        
        try:
            if provider == "ollama":
                # Use cached models if available; otherwise query Ollama live (same as
                # ProcessingOptionsDialog) and cache the result to avoid repeated calls.
                models = None
                if self.cached_ollama_models is not None:
                    models = self.cached_ollama_models
                else:
                    try:
                        from ai_providers import get_available_providers
                        providers = get_available_providers()
                        if 'ollama' in providers:
                            models = providers['ollama'].get_available_models()
                            self.cached_ollama_models = models
                    except Exception:
                        pass

                if models:
                    _append_ollama_models(self.model_combo, models)
                else:
                    # Last-resort static fallback when Ollama is unreachable
                    for model in [DEFAULT_OLLAMA_MODEL, "llava", "llama3.2-vision", "moondream"]:
                        self.model_combo.Append(model)
                        
            elif provider in ("openai", "claude", "claude-code", "codex", "apple"):
                # Live-backed list from the model catalog (issue #267), read
                # from its cache so this stays instant on the UI thread.
                # `keep` holds on to the model already selected, so one the
                # provider has retired cannot disappear and quietly move the
                # user to a different model mid-dialog.
                try:
                    from ai_providers import list_models
                except ImportError:
                    from imagedescriber.ai_providers import list_models
                for entry in list_models(provider, keep=keep_current):
                    # Display name shown, API id as client data — the client
                    # data is what get_values() returns and what gets sent.
                    self.model_combo.Append(entry.display(), entry.id)

            elif provider == "mlx":
                try:
                    from ai_providers import MLXProvider
                except ImportError:
                    from imagedescriber.ai_providers import MLXProvider
                for model in MLXProvider.KNOWN_MODELS:
                    self.model_combo.Append(model)
        except Exception as e:
            logger.warning(f"Error populating models: {e}")

        # Restore selection: prefer matching by API ID via client data, then by display string.
        selected = False
        if current_model_id:
            for i in range(self.model_combo.GetCount()):
                try:
                    cd = self.model_combo.GetClientData(i)
                    if cd == current_model_id:
                        self.model_combo.SetSelection(i)
                        selected = True
                        break
                except Exception:
                    pass
                if not selected and self.model_combo.GetString(i) == current_model_id:
                    self.model_combo.SetSelection(i)
                    selected = True
                    break

        if not selected:
            if self.model_combo.GetCount() > 0:
                self.model_combo.SetSelection(0)
            else:
                # Last-resort: insert a placeholder entry for the original model
                try:
                    from ai_providers import CLAUDE_MODEL_METADATA
                    display = CLAUDE_MODEL_METADATA.get(self.original_model, {}).get("name", self.original_model)
                    self.model_combo.Append(display, self.original_model)
                    self.model_combo.SetSelection(0)
                except Exception:
                    pass

        # Always refresh the description hint after loading models
        self.update_model_description()

    def get_values(self):
        """Get the question and selected model/provider.
        Returns the API model ID (client data), not the friendly display name."""
        selection = self.model_combo.GetSelection()
        if selection != wx.NOT_FOUND:
            try:
                client_data = self.model_combo.GetClientData(selection)
                model = client_data if client_data is not None else self.model_combo.GetStringSelection()
            except Exception:
                # Items added without client data (Ollama, OpenAI) raise a C++ assertion
                model = self.model_combo.GetStringSelection()
        else:
            model = self.model_combo.GetStringSelection()
        return {
            'question': self.question_text.GetValue().strip(),
            # The key, not the label shown: callers look the provider up by it.
            'provider': self._selected_provider(),
            'model': model
        }


def geocode_setting(config: Dict[str, Any]) -> bool:
    """The Geocode setting: the flat key whenever it's there, False included, else
    Configure's nested setting. "or" read a saved False as missing and fell back to the
    shipped default, on, so Apply could never turn geocoding off (4.9.2 testing). A plain
    function: --showgui's autostart reads it with no dialog open."""
    if 'geocode_enabled' in config:
        return bool(config['geocode_enabled'])
    return bool(config.get('metadata', {}).get('geocoding', {}).get('enabled', False))


class ProcessingOptionsDialog(wx.Dialog):
    """Dialog for configuring processing options"""
    
    def __init__(self, current_config: Dict[str, Any], cached_ollama_models=None, parent=None,
                 on_apply: Optional[Callable[[dict], None]] = None):
        super().__init__(
            parent,
            title="Processing Options",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER
        )

        self.config = current_config.copy()
        self.cached_ollama_models = cached_ollama_models  # Use cached models if available
        # Optional parent callback invoked with get_config() when the user clicks
        # Apply. It applies the current options live while the dialog stays open.
        # When None, no Apply button is shown.
        self._on_apply = on_apply
        self.init_ui()
        self._size_to_content()
        self.Centre()

    @staticmethod
    def _scrolled_page(parent):
        """A tab page that scrolls when the window is shorter than its content. wx scrolls a
        control into view when it receives focus, so Tab never moves focus out of sight."""
        page = wx.ScrolledWindow(parent, style=wx.TAB_TRAVERSAL | wx.VSCROLL)
        page.SetScrollRate(0, 20)
        return page

    def _tab_for_key(self, key_code: int) -> int:
        """The page whose label's "&" letter is ``key_code``, or -1."""
        letter = chr(key_code).lower() if 0 < key_code < 0x110000 else ""
        for page in range(self.notebook.GetPageCount()):
            label = self.notebook.GetPageText(page)
            at = label.find("&")
            if 0 <= at < len(label) - 1 and label[at + 1].lower() == letter:
                return page
        return -1

    def _on_tab_mnemonic(self, event):
        """Alt+G and Alt+I: open that tab and put focus on its first control, as a
        dialog's tab mnemonics do in Windows' own property sheets. Windows only: on the
        Mac, Option+letter types a character."""
        if (sys.platform != "darwin" and event.AltDown() and not event.ControlDown()
                and not event.ShiftDown() and not event.MetaDown()):
            page = self._tab_for_key(event.GetKeyCode())
            if page >= 0:
                self.notebook.SetSelection(page)
                wx.CallAfter(self._focus_first_control, self.notebook.GetPage(page))
                return
        event.Skip()

    @staticmethod
    def _first_control(window):
        """The first control in ``window``, in creation order, that takes focus, or None.
        Labels and static boxes don't, so it's the first thing Tab would reach."""
        for child in window.GetChildren():
            if child.IsShown() and child.IsEnabled() and child.AcceptsFocus():
                return child
            found = ProcessingOptionsDialog._first_control(child)
            if found is not None:
                return found
        return None

    @staticmethod
    def _focus_first_control(panel) -> None:
        """Focus on the first control on ``panel`` that takes it."""
        try:
            target = ProcessingOptionsDialog._first_control(panel)
            (target or panel).SetFocus()
        except RuntimeError:                    # closed meanwhile
            pass

    def _size_to_content(self):
        """Size the dialog to its tallest tab, at least 600 by 400, and no bigger than the
        screen it opens on; on a screen too short for the content, each tab scrolls.

        A fixed 600 by 400 cut off the AI Model tab's Prompt style list and custom prompt box
        (on CI the content needed 675 by 635): Tab still reached them, but they were drawn
        below the window's edge, so a keyboard user saw focus disappear (4.9.2 acceptance
        testing)."""
        pages = [self.notebook.GetPage(i) for i in range(self.notebook.GetPageCount())]
        # A scrolled page's best size is small; make Fit measure each page's full content.
        for page in pages:
            page.SetMinSize(page.GetSizer().CalcMin())
        self.Fit()
        width, height = self.GetSize()
        width, height = max(width, 600), max(height, 400)
        # Then let the pages shrink and scroll if the screen is shorter than that.
        for page in pages:
            page.SetMinSize(wx.DefaultSize)
        # The screen the dialog will appear on: its parent's, not wherever it was created.
        anchor = self.GetParent() or self
        index = wx.Display.GetFromWindow(anchor)
        area = wx.Display(index if index != wx.NOT_FOUND else 0).GetClientArea()
        self.SetMinSize((min(600, area.width), min(400, area.height)))
        self.SetSize((min(width, area.width), min(height, area.height)))
        self.Layout()
        for page in pages:
            page.FitInside()
    
    def init_ui(self):
        """Initialize the dialog UI"""
        main_sizer = wx.BoxSizer(wx.VERTICAL)
        
        # Create notebook for tabs
        self.notebook = wx.Notebook(self, style=wx.NB_TOP)
        set_accessible_name(self.notebook, "Processing options tabs")
        
        # General tab
        general_panel = self.create_general_panel(self.notebook)
        self.notebook.AddPage(general_panel, "&General")
        
        # AI Model tab
        ai_panel = self.create_ai_panel(self.notebook)
        # Alt+I: Alt+A is the stock Apply button's, and pressing it pressed Apply, so this
        # tab had no key that reached it (4.9.2 acceptance testing).
        self.notebook.AddPage(ai_panel, "A&I Model")
        # Nothing on Windows acts on a notebook tab's "&": Alt+G and Alt+I did nothing,
        # though both screen readers announce them (4.9.2 testing, 7 of 7). The dialog
        # handles them, from the same letters the labels show.
        self.Bind(wx.EVT_CHAR_HOOK, self._on_tab_mnemonic)

        main_sizer.Add(self.notebook, 1, wx.ALL | wx.EXPAND, 10)

        # Dialog buttons. Apply commits the current options without closing
        # (via the parent callback); only shown when a callback was supplied.
        button_flags = wx.OK | wx.CANCEL
        if self._on_apply is not None:
            button_flags |= wx.APPLY
        btn_sizer = self.CreateButtonSizer(button_flags)
        main_sizer.Add(btn_sizer, 0, wx.ALL | wx.EXPAND, 10)

        # FindWindow (not FindWindowById) is scoped to this dialog's children,
        # so we never bind to an Apply button belonging to another open window.
        apply_btn = self.FindWindow(wx.ID_APPLY)
        if apply_btn is not None:
            apply_btn.Bind(wx.EVT_BUTTON, self.on_apply)

        self.SetSizer(main_sizer)
        
        # Set focus to AI provider control (the key area for user interaction)
        # Use CallAfter to ensure UI is fully initialized
        # CRITICAL: Must happen AFTER populate_models_for_provider to avoid race condition
        wx.CallAfter(self._set_initial_focus)
    
    def _set_initial_focus(self):
        """Set initial focus to AI provider choice on AI Model tab"""
        # Switch to AI Model tab (index 1)
        self.notebook.SetSelection(1)
        # CRITICAL: Don't set focus immediately after tab switch on macOS
        # The accessibility system needs time to process the tab change
        # Use CallAfter to defer focus setting to next event cycle
        wx.CallAfter(self.provider_choice.SetFocus)
    
    def create_general_panel(self, parent):
        """Create general options panel"""
        panel = self._scrolled_page(parent)
        sizer = wx.BoxSizer(wx.VERTICAL)
        
        # Batch processing
        batch_box = wx.StaticBox(panel, label="Batch Processing")
        batch_sizer = wx.StaticBoxSizer(batch_box, wx.VERTICAL)
        
        self.skip_existing_cb = wx.CheckBox(
            panel,
            label="&Skip images that already have descriptions"
        )
        self.skip_existing_cb.SetValue(self.config.get('skip_existing', False))
        set_accessible_name(self.skip_existing_cb, "Skip images that already have descriptions")
        batch_sizer.Add(self.skip_existing_cb, 0, wx.ALL, 5)

        sizer.Add(batch_sizer, 0, wx.ALL | wx.EXPAND, 10)

        # Context enrichment
        context_box = wx.StaticBox(panel, label="Context Enrichment")
        context_sizer = wx.StaticBoxSizer(context_box, wx.VERTICAL)

        self.geocode_cb = wx.CheckBox(
            panel,
            label="Ge&ocode GPS coordinates to city/state (requires internet)",
            name="Geocode GPS coordinates to city/state"
        )
        self.geocode_cb.SetValue(geocode_setting(self.config))
        self.geocode_cb.SetToolTip(
            "When an image has GPS coordinates, look up the city and state via OpenStreetMap "
            "and include them in the AI prompt context. Results are cached locally."
        )
        context_sizer.Add(self.geocode_cb, 0, wx.ALL, 5)

        context_note = wx.StaticText(
            panel,
            # The place is the only thing sent to the model (prompt_context);
            # the date and camera are saved with each description but never
            # sent. The old note said they were always included (#487 review).
            label="With geocoding on, the place is sent to the AI. The date and "
                  "camera are saved with each description but never sent."
        )
        context_sizer.Add(context_note, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)

        sizer.Add(context_sizer, 0, wx.ALL | wx.EXPAND, 10)

        # Embedding
        embed_box = wx.StaticBox(panel, label="Embedding")
        embed_sizer = wx.StaticBoxSizer(embed_box, wx.VERTICAL)

        self.embed_after_process_cb = wx.CheckBox(
            panel,
            label="&Embed description into workspace after processing",
            name="Embed description after processing"
        )
        self.embed_after_process_cb.SetValue(self.config.get('embed_after_process', False))
        self.embed_after_process_cb.SetToolTip(
            "After each image is processed, copy it to the workspace's embedded/ folder "
            "with the AI description written into the image metadata. "
            "Originals are never modified. Requires an open workspace bundle (.idtw)."
        )
        embed_sizer.Add(self.embed_after_process_cb, 0, wx.ALL, 5)

        embed_note = wx.StaticText(
            panel,
            label="Copies go to workspace/embedded/. Originals are never modified."
        )
        embed_sizer.Add(embed_note, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)

        sizer.Add(embed_sizer, 0, wx.ALL | wx.EXPAND, 10)

        # Workspace storage
        storage_box = wx.StaticBox(panel, label="Workspace Storage")
        storage_sizer = wx.StaticBoxSizer(storage_box, wx.VERTICAL)

        self.copy_originals_cb = wx.CheckBox(
            panel,
            label="&Copy original images into the workspace",
            name="Copy original images into the workspace"
        )
        # Default from the shared idt config (~/.idt/config.json), falling back to
        # this dialog's config dict. Off means reference originals in place.
        _copy_default = self.config.get('copy_originals', None)
        if _copy_default is None:
            try:
                from idt_core.config import UserConfig
                _copy_default = UserConfig.load().copy_originals
            except Exception:
                _copy_default = False
        self.copy_originals_cb.SetValue(bool(_copy_default))
        self.copy_originals_cb.SetToolTip(
            "When on, the workspace bundle keeps its own copy of every image, so it is "
            "self-contained and can be moved to another computer. When off, the workspace "
            "references your originals in place. Either way, originals are never modified."
        )
        storage_sizer.Add(self.copy_originals_cb, 0, wx.ALL, 5)

        storage_note = wx.StaticText(
            panel,
            label="Off = reference originals in place. On = self-contained, portable workspace (uses more disk)."
        )
        storage_sizer.Add(storage_note, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)

        sizer.Add(storage_sizer, 0, wx.ALL | wx.EXPAND, 10)

        panel.SetSizer(sizer)
        return panel

    def create_ai_panel(self, parent):
        """Create AI model options panel"""
        panel = self._scrolled_page(parent)
        sizer = wx.BoxSizer(wx.VERTICAL)
        
        # Provider selection
        provider_box = wx.StaticBox(panel, label="AI Provider")
        provider_sizer = wx.StaticBoxSizer(provider_box, wx.VERTICAL)
        
        provider_label = wx.StaticText(panel, label="&Provider:")
        provider_sizer.Add(provider_label, 0, wx.ALL, 5)
        
        # Providers that cannot run on this machine are left out rather than
        # offered and then failing when picked — MLX is Apple Silicon only, and
        # this list used to include it on Windows (issue #271).
        try:
            from ai_providers import provider_picker_choices
        except ImportError:
            from imagedescriber.ai_providers import provider_picker_choices
        # One call, so the keys and the names shown always line up.
        picker_choices = provider_picker_choices()
        provider_keys = [key for key, _ in picker_choices]
        self.provider_choice = wx.Choice(
            panel, choices=[label for _, label in picker_choices]
        )
        # Set from default_provider in config (case-insensitive match).
        # Looked up in the list actually built, not a fixed {name: index} map —
        # that map assumed MLX was always present at index 3, so filtering the
        # list would have silently pointed every provider at the wrong entry.
        default_provider = self.config.get('default_provider', 'ollama').lower()
        try:
            self.provider_choice.SetSelection(provider_keys.index(default_provider))
        except ValueError:
            # Configured provider isn't offered here (e.g. an .idtw saved on a
            # Mac with MLX, opened on Windows). Fall back to the first entry.
            self.provider_choice.SetSelection(0)
        self.provider_choice.Bind(wx.EVT_CHOICE, self.on_provider_changed)
        set_accessible_name(self.provider_choice, "AI provider")
        provider_sizer.Add(self.provider_choice, 0, wx.ALL | wx.EXPAND, 5)
        
        sizer.Add(provider_sizer, 0, wx.ALL | wx.EXPAND, 10)
        
        # Model selection
        model_box = wx.StaticBox(panel, label="Model")
        model_sizer = wx.StaticBoxSizer(model_box, wx.VERTICAL)
        
        model_label = wx.StaticText(panel, label="&Model name:")
        model_sizer.Add(model_label, 0, wx.ALL, 5)
        
        # ACCESSIBILITY FIX: Use wx.Choice instead of wx.ComboBox to avoid macOS VoiceOver crash
        self.model_combo = wx.Choice(panel)
        set_accessible_name(self.model_combo, "Model name")
        self.model_combo.Bind(wx.EVT_CHOICE, self.on_model_changed)
        model_sizer.Add(self.model_combo, 0, wx.ALL | wx.EXPAND, 5)

        # Model description — read-only hint that updates whenever the provider or model changes.
        # Must have a visible border so it appears in the keyboard tab order for VoiceOver.
        self.model_desc_text = wx.TextCtrl(
            panel,
            style=wx.TE_READONLY | wx.TE_MULTILINE | wx.TE_WORDWRAP | wx.TE_NO_VSCROLL,
            name="Model description"
        )
        self.model_desc_text.SetMinSize((-1, 52))
        # set_accessible_name is SetName (plus macOS), which a Windows edit box
        # ignores: NVDA said "edit read only multi line moondream..." with no
        # name (#418). An accessible object gives it one there.
        set_accessible_name(self.model_desc_text, "Model description")
        set_screen_reader_name(self.model_desc_text, "Model description")
        model_sizer.Add(self.model_desc_text, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 5)

        sizer.Add(model_sizer, 0, wx.ALL | wx.EXPAND, 10)
        
        # Prompt style
        prompt_box = wx.StaticBox(panel, label="Prompt Style")
        prompt_sizer = wx.StaticBoxSizer(prompt_box, wx.VERTICAL)
        
        prompt_label = wx.StaticText(panel, label="P&rompt style:")
        self.prompt_label = prompt_label
        prompt_sizer.Add(prompt_label, 0, wx.ALL, 5)
        
        self.prompt_choice = wx.Choice(panel, choices=[])
        set_accessible_name(self.prompt_choice, "Prompt style")
        prompt_sizer.Add(self.prompt_choice, 0, wx.ALL | wx.EXPAND, 5)
        
        # Load prompts from config file
        wx.CallAfter(self.load_prompts)
        
        sizer.Add(prompt_sizer, 0, wx.ALL | wx.EXPAND, 10)
        
        # Custom prompt override
        custom_prompt_box = wx.StaticBox(panel, label="Custom Prompt (Optional)")
        custom_prompt_sizer = wx.StaticBoxSizer(custom_prompt_box, wx.VERTICAL)
        
        custom_prompt_label = self.custom_prompt_label = wx.StaticText(
            panel,
            label="Enter a c&ustom prompt to override the selected style:"
        )
        custom_prompt_sizer.Add(custom_prompt_label, 0, wx.ALL, 5)
        
        self.custom_prompt_input = wx.TextCtrl(
            panel,
            value=self.config.get('custom_prompt', ''),
            style=wx.TE_MULTILINE | wx.TE_WORDWRAP,
            name="Custom prompt override"
        )
        self.custom_prompt_input.SetMinSize((400, 80))
        set_accessible_name(self.custom_prompt_input, "Custom prompt override")
        set_accessible_description(
            self.custom_prompt_input,
            "Leave blank to use the selected prompt style, or enter a custom prompt here"
        )
        custom_prompt_sizer.Add(self.custom_prompt_input, 0, wx.ALL | wx.EXPAND, 5)
        
        # Help text
        help_text = wx.StaticText(
            panel,
            label="Leave blank to use selected style; fill in to override with custom prompt"
        )
        help_text.SetFont(help_text.GetFont().MakeItalic())
        custom_prompt_sizer.Add(help_text, 0, wx.ALL, 5)
        
        sizer.Add(custom_prompt_sizer, 0, wx.ALL | wx.EXPAND, 10)
        
        panel.SetSizer(sizer)
        
        # CRITICAL: Populate models IMMEDIATELY, not deferred
        # CallAfter was causing race condition with focus management
        # Do this synchronously so model list is ready before any focus changes
        self.populate_models_for_provider()
        
        return panel
    
    def on_provider_changed(self, event):
        """Handle provider selection change - populate available models"""
        self.populate_models_for_provider()
        # update_model_description() is invoked at the end of populate_models_for_provider()

    def on_model_changed(self, event):
        """Handle model selection change - refresh description hint"""
        self.update_model_description()

    def update_model_description(self):
        """Refresh the description text below the model choice widget."""
        if not hasattr(self, 'model_desc_text'):
            return
        provider = _provider_key(self.provider_choice.GetStringSelection())
        selection = self.model_combo.GetSelection()
        model_id = ""
        if selection != wx.NOT_FOUND:
            try:
                client_data = self.model_combo.GetClientData(selection)
                model_id = client_data if client_data is not None else self.model_combo.GetStringSelection()
            except Exception:
                model_id = self.model_combo.GetStringSelection()
        text = _get_model_description_text(provider, model_id,
                                           getattr(self, 'cached_ollama_models', None))
        self.model_desc_text.ChangeValue(text)
        self._show_prompt_use(provider)
    
    def _show_prompt_use(self, provider: str) -> None:
        """Say on the prompt controls when the chosen provider won't use them.

        They stay enabled -- disabled controls drop out of the tab order, and a
        screen reader user would lose them without knowing why -- but their
        labels say so, and the run records the prompt as none. The labels, not
        the controls' names: on Windows a screen reader names a choice or edit
        box from the label before it, and SetName never reaches it.
        """
        if not hasattr(self, 'prompt_label'):
            return
        note = "" if _uses_prompt(provider) else f" (not used by {_display_provider(provider)})"
        self.prompt_label.SetLabel("P&rompt style" + note + ":")
        self.custom_prompt_label.SetLabel(
            "Enter a c&ustom prompt to override the selected style" + note + ":")
        self.prompt_label.GetParent().Layout()

    def _select_model_id(self, model_id) -> bool:
        """Select the entry whose API id is ``model_id``. True if one matched.

        By client data rather than by display string: the label is a friendly
        name ("Claude Opus 5") while everything stored in config and sent to the
        API is the id, so matching on the visible text finds nothing for every
        Claude model.
        """
        if not model_id:
            return False
        for i in range(self.model_combo.GetCount()):
            try:
                data = self.model_combo.GetClientData(i)
            except Exception:
                data = None
            if (data or self.model_combo.GetString(i)) == model_id:
                self.model_combo.SetSelection(i)
                return True
        return False

    def populate_models_for_provider(self):
        """Populate model list based on selected provider"""
        provider = _provider_key(self.provider_choice.GetStringSelection())
        
        # Clear the model choices (wx.Choice is safe with VoiceOver, no focus workaround needed)
        self.model_combo.Clear()
        
        try:
            if provider == "ollama":
                # Use cached models if available, otherwise query Ollama
                models = None
                if self.cached_ollama_models is not None:
                    # Use cached models for instant loading
                    models = self.cached_ollama_models
                else:
                    # Auto-populate cache on first use (slower, but only happens once)
                    from ai_providers import get_available_providers
                    providers = get_available_providers()
                    if 'ollama' in providers:
                        ollama_provider = providers['ollama']
                        models = ollama_provider.get_available_models()
                        # Cache for next time (update passed reference)
                        self.cached_ollama_models = models
                
                if models:
                    # Sorted, thinking models flagged; the name is the item's data.
                    _append_ollama_models(self.model_combo, models)
                    # Set default if in list
                    default_model = self.config.get('default_model', 'minicpm-v4.6')
                    if not _select_by_data(self.model_combo, default_model):
                        self.model_combo.SetSelection(0)
                else:
                    self.model_combo.Append(DEFAULT_OLLAMA_MODEL)
                    self.model_combo.SetSelection(0)
            elif provider in ("openai", "claude", "claude-code", "codex", "apple", "windows-ai"):
                # Live-backed list from the model catalog (issue #267), read
                # from its cache so this stays instant on the UI thread.
                try:
                    from ai_providers import list_models
                except ImportError:
                    from imagedescriber.ai_providers import list_models

                # Only carry the configured model over as `keep` when it belongs
                # to THIS provider. A model id is meaningless outside its own
                # provider, so passing it unconditionally put "gpt-5.2" into the
                # Claude list -- and selected it -- the moment the user switched
                # provider in this dialog.
                configured = self.config.get('default_model', '')
                # The settings call it default_provider; 'provider' is what some
                # callers pass. Reading only 'provider' meant the configured model
                # was never reselected from the real settings.
                configured_provider = str(self.config.get('provider')
                                          or self.config.get('default_provider', '')).lower()
                keep = [configured] if configured_provider == provider else []

                entries = list_models(provider, keep=keep)
                for entry in entries:
                    # Display name shown, API id as client data.
                    self.model_combo.Append(entry.display(), entry.id)

                # Prefer the configured default, then the first entry -- the
                # catalog keeps the curated best-first order. This used to be a
                # hardcoded SetStringSelection("gpt-4o") for OpenAI, which
                # quietly defaulted every new batch to a legacy model.
                if not (keep and self._select_model_id(configured)):
                    if self.model_combo.GetCount() > 0:
                        self.model_combo.SetSelection(0)
            elif provider == "mlx":
                # Show known MLX models; user can also type any HuggingFace repo ID
                try:
                    from ai_providers import MLXProvider as _MLXProvider
                except ImportError:
                    try:
                        from imagedescriber.ai_providers import MLXProvider as _MLXProvider
                    except ImportError:
                        _MLXProvider = None
                mlx_models = _MLXProvider.KNOWN_MODELS if _MLXProvider else [
                    "mlx-community/Qwen3-VL-4B-Instruct-4bit",
                    "mlx-community/Qwen3-VL-8B-Instruct-4bit",
                    "mlx-community/Qwen2-VL-2B-Instruct-4bit",
                    "mlx-community/Qwen2.5-VL-3B-Instruct-4bit",
                    "mlx-community/Qwen2.5-VL-7B-Instruct-4bit",
                ]
                default_mlx = self.config.get('default_model', mlx_models[0])
                for model in mlx_models:
                    self.model_combo.Append(model)
                if default_mlx in mlx_models:
                    self.model_combo.SetStringSelection(default_mlx)
                elif mlx_models:
                    self.model_combo.SetSelection(0)
        except Exception as e:
            print(f"Error populating models: {e}")
            default = self.config.get('default_model', 'minicpm-v4.6')
            if default not in [self.model_combo.GetString(i) for i in range(self.model_combo.GetCount())]:
                self.model_combo.Append(default)
            if default:
                self.model_combo.SetStringSelection(default)

        # Always refresh the description hint after loading models
        self.update_model_description()

    def load_prompts(self):
        """Load available prompt styles from config file

        Uses load_json_config() (same as the CLI and main window) so the prompt
        list reflects the same config that will be used when describing images.
        find_config_file() was previously used here but it does not check the
        user config dir (%APPDATA%/IDT on Windows), leading to a mismatch.
        """
        self.prompt_choice.Clear()
        prompts_added = False
        default_style = "narrative"

        # Load using config_loader for consistent resolution with CLI / main window
        try:
            if load_json_config is None:
                raise ImportError("config_loader.load_json_config not available")
            cfg, config_path, _ = load_json_config('image_describer_config.json')
            if cfg and config_path:
                logger.debug(f"Loading prompts from: {config_path}")

                prompts = cfg.get('prompt_variations', {})
                default_style = cfg.get('default_prompt_style', 'narrative')
                
                if prompts:
                    for prompt_name in prompts.keys():
                        self.prompt_choice.Append(prompt_name)
                        prompts_added = True
                    logger.debug(f"Loaded {len(prompts)} prompts, default={default_style}")
                else:
                    logger.warning(f"Config file has no prompt_variations: {config_path}")
            else:
                logger.warning(f"Config file not found: image_describer_config.json")
        except json.JSONDecodeError as e:
            logger.error(f"Invalid JSON in config file: {e}")
        except Exception as e:
            logger.error(f"Error loading prompts from config: {e}", exc_info=True)
        
        # Fallback to hardcoded prompts if config load failed
        if not prompts_added:
            logger.info("Using fallback hardcoded prompts")
            fallback_prompts = ["narrative", "detailed", "concise", "technical", "artistic"]
            for prompt in fallback_prompts:
                self.prompt_choice.Append(prompt)
            default_style = "narrative"
        
        # Select default prompt style
        if self.prompt_choice.GetCount() > 0:
            default_idx = self.prompt_choice.FindString(default_style)
            if default_idx != wx.NOT_FOUND:
                self.prompt_choice.SetSelection(default_idx)
                logger.debug(f"Selected default prompt: {default_style}")
            else:
                self.prompt_choice.SetSelection(0)
                logger.debug(f"Default prompt '{default_style}' not found, using first item")
    
    def get_config(self):
        """Get the configured options.
        Returns the API model ID (client data for Claude models), not the friendly display name."""
        selection = self.model_combo.GetSelection()
        if selection != wx.NOT_FOUND:
            try:
                client_data = self.model_combo.GetClientData(selection)
                model = client_data if client_data is not None else self.model_combo.GetStringSelection()
            except Exception:
                # Items added without client data (Ollama, OpenAI) raise a C++ assertion
                model = self.model_combo.GetStringSelection()
        else:
            model = self.model_combo.GetStringSelection()
        return {
            'skip_existing': self.skip_existing_cb.GetValue(),
            'geocode_enabled': self.geocode_cb.GetValue(),
            'embed_after_process': self.embed_after_process_cb.GetValue(),
            'copy_originals': self.copy_originals_cb.GetValue(),
            'provider': _provider_key(self.provider_choice.GetStringSelection()),
            'model': model,
            'prompt_style': self.prompt_choice.GetStringSelection(),
            'custom_prompt': self.custom_prompt_input.GetValue(),
        }

    def on_apply(self, event):
        """Apply the current options without closing the dialog.

        Hands the current selections to the parent-supplied callback so they take
        effect immediately while the dialog stays open for further tweaking.
        """
        if self._on_apply is None:
            return
        try:
            self._on_apply(self.get_config())
        except Exception as e:
            logger.error("Processing options Apply callback failed: %s", e, exc_info=True)
            wx.MessageBox(
                f"Could not apply the processing options:\n{e}",
                "Apply Failed", wx.OK | wx.ICON_ERROR, self)
            return
        # No confirmation box: Windows' own Apply buttons show none, and focus stays on
        # Apply. A failure still says so, above.


class ImageDetailDialog(wx.Dialog):
    """Dialog for viewing image details and metadata"""
    
    def __init__(self, image_item: ImageItem, parent=None):
        super().__init__(
            parent,
            title=f"Image Details - {Path(image_item.file_path).name}",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER
        )
        
        self.image_item = image_item
        self.init_ui()
        self.SetSize((700, 600))
        self.Centre()
    
    def init_ui(self):
        """Initialize the dialog UI"""
        main_sizer = wx.BoxSizer(wx.VERTICAL)
        
        # Create notebook for tabs
        self.detail_notebook = wx.Notebook(self, style=wx.NB_TOP)
        set_accessible_name(self.detail_notebook, "Image detail tabs")
        
        # Details tab
        details_panel = self.create_details_panel(self.detail_notebook)
        self.detail_notebook.AddPage(details_panel, "&Details")
        
        # Descriptions tab
        desc_panel = self.create_descriptions_panel(self.detail_notebook)
        self.detail_notebook.AddPage(desc_panel, "D&escriptions")
        
        main_sizer.Add(self.detail_notebook, 1, wx.ALL | wx.EXPAND, 10)
        
        # Dialog buttons
        btn_sizer = self.CreateButtonSizer(wx.CLOSE)
        main_sizer.Add(btn_sizer, 0, wx.ALL | wx.EXPAND, 10)
        
        self.SetSizer(main_sizer)
    
    def create_details_panel(self, parent):
        """Create details panel"""
        panel = wx.Panel(parent)
        sizer = wx.BoxSizer(wx.VERTICAL)
        
        # File info
        file_path = Path(self.image_item.file_path)
        info_text = wx.TextCtrl(
            panel,
            name="File information",
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_WORDWRAP,
            value=f"File: {file_path.name}\n"
                  f"Path: {file_path.parent}\n"
                  f"Type: {self.image_item.item_type}\n"
                  f"Descriptions: {len(self.image_item.descriptions)}"
        )
        sizer.Add(info_text, 1, wx.ALL | wx.EXPAND, 10)
        
        panel.SetSizer(sizer)
        return panel
    
    def create_descriptions_panel(self, parent):
        """Create descriptions panel"""
        panel = wx.Panel(parent)
        sizer = wx.BoxSizer(wx.VERTICAL)
        
        if not self.image_item.descriptions:
            no_desc_label = wx.StaticText(panel, label="No descriptions yet")
            sizer.Add(no_desc_label, 0, wx.ALL, 10)
        else:
            # List descriptions
            for i, desc in enumerate(self.image_item.descriptions, 1):
                desc_box = wx.StaticBox(panel, label=f"Description {i}")
                desc_sizer = wx.StaticBoxSizer(desc_box, wx.VERTICAL)
                
                # Metadata
                meta_text = (f"Model: {_display_model(desc.provider, desc.model)}\n"
                             f"Prompt: {desc.prompt_style}\nCreated: {desc.created}")
                meta_label = wx.StaticText(panel, label=meta_text)
                desc_sizer.Add(meta_label, 0, wx.ALL, 5)
                
                # Description text
                desc_text = wx.TextCtrl(
                    panel,
                    name="Description text",
                    style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_WORDWRAP,
                    value=desc.text,
                    size=(-1, 100)
                )
                desc_sizer.Add(desc_text, 0, wx.ALL | wx.EXPAND, 5)
                
                sizer.Add(desc_sizer, 0, wx.ALL | wx.EXPAND, 5)
        
        panel.SetSizer(sizer)
        return panel


class VideoExtractionDialog(wx.Dialog):
    """Dialog for configuring video frame extraction settings"""

    # Text fields checked on OK, not spin boxes, which clamped a typed value to
    # their limit when focus left them (#406). Same ranges as Configure.
    TIME_INFO = {"type": "float", "range": list(VIDEO_INTERVAL_RANGE)}
    SCENE_INFO = {"type": "float", "range": list(SCENE_THRESHOLD_RANGE)}

    def __init__(self, parent=None, video_path: str = "", defaults: Optional[dict] = None):
        super().__init__(
            parent,
            title="Extract Video Frames",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER
        )

        self.video_path = video_path

        # Open at what Configure saved (video_frame_extractor_config.json),
        # not at fixed values: accepting the dialog as it opened used to
        # replace a saved 2-second interval with 5 (#437).
        initial = self.initial_settings(defaults)
        self.extraction_mode = initial["extraction_mode"]
        self.time_interval = initial["time_interval_seconds"]
        self.scene_threshold = initial["scene_change_threshold"]
        self.process_after_extraction = True

        self.init_ui()
        self.SetSize((520, 450))
        self.Centre()

        # Set initial focus to the selected extraction mode for accessibility
        focus = self.scene_radio if self.extraction_mode == "scene_change" else self.time_radio
        wx.CallAfter(focus.SetFocus)

    @staticmethod
    def initial_settings(defaults: Optional[dict]) -> dict:
        """The mode, interval and threshold the dialog opens at.

        Saved values that aren't usable numbers fall back to the shipped
        defaults rather than opening the dialog on something it would refuse.
        """
        defaults = defaults or {}
        mode = defaults.get("extraction_mode")
        if mode not in ("time_interval", "scene_change"):
            mode = "time_interval"

        def usable(key, info, fallback):
            value = defaults.get(key)
            if value is None or isinstance(value, bool):
                return fallback
            number, error = validate_number(info, str(value))
            return fallback if error else float(number)

        return {
            "extraction_mode": mode,
            "time_interval_seconds": usable("time_interval_seconds",
                                            VideoExtractionDialog.TIME_INFO, 5.0),
            "scene_change_threshold": usable("scene_change_threshold",
                                             VideoExtractionDialog.SCENE_INFO, 30.0),
        }
    
    def init_ui(self):
        """Initialize the dialog UI"""
        panel = wx.Panel(self)
        main_sizer = wx.BoxSizer(wx.VERTICAL)
        
        # Video info
        if self.video_path:
            video_name = Path(self.video_path).name
            info_label = wx.StaticText(panel, label=f"Video: {video_name}")
            info_label.SetFont(info_label.GetFont().Bold())
            main_sizer.Add(info_label, 0, wx.ALL, 10)
        
        # Extraction mode selection
        mode_box = wx.StaticBox(panel, label="Extraction Mode")
        mode_sizer = wx.StaticBoxSizer(mode_box, wx.VERTICAL)
        
        self.time_radio = wx.RadioButton(
            panel,
            label="Time Interval",
            style=wx.RB_GROUP,
            name="Time interval extraction mode"
        )
        mode_sizer.Add(self.time_radio, 0, wx.ALL, 5)
        
        # Time interval input
        time_panel = wx.Panel(panel)
        time_sizer = wx.BoxSizer(wx.HORIZONTAL)
        low, high = VIDEO_INTERVAL_RANGE
        time_label = wx.StaticText(time_panel, label=f"Interval (seconds, {low:g} to {high:g}):")
        self.time_input = number_field(time_panel, self.TIME_INFO, self.time_interval,
                                       "Time interval in seconds")
        time_sizer.Add(time_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 5)
        time_sizer.Add(self.time_input, 0, wx.ALIGN_CENTER_VERTICAL)
        time_panel.SetSizer(time_sizer)
        mode_sizer.Add(time_panel, 0, wx.LEFT | wx.BOTTOM, 25)
        
        mode_sizer.AddSpacer(10)
        
        self.scene_radio = wx.RadioButton(
            panel,
            label="Scene Change Detection",
            name="Scene change detection mode"
        )
        mode_sizer.Add(self.scene_radio, 0, wx.ALL, 5)
        if self.extraction_mode == "scene_change":
            self.scene_radio.SetValue(True)
        else:
            self.time_radio.SetValue(True)
        
        # Scene threshold input
        scene_panel = wx.Panel(panel)
        scene_sizer = wx.BoxSizer(wx.HORIZONTAL)
        low, high = SCENE_THRESHOLD_RANGE
        scene_label = wx.StaticText(scene_panel, label=f"Sensitivity ({low:g} to {high:g}, lower = more frames):")
        self.scene_input = number_field(scene_panel, self.SCENE_INFO, self.scene_threshold,
                                        "Scene change threshold")
        scene_sizer.Add(scene_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 5)
        scene_sizer.Add(self.scene_input, 0, wx.ALIGN_CENTER_VERTICAL)
        scene_panel.SetSizer(scene_sizer)
        mode_sizer.Add(scene_panel, 0, wx.LEFT | wx.BOTTOM, 25)
        
        main_sizer.Add(mode_sizer, 0, wx.ALL | wx.EXPAND, 10)
        
        # Processing option
        self.process_checkbox = wx.CheckBox(
            panel,
            label="Process extracted frames automatically",
            name="Auto-process frames checkbox"
        )
        self.process_checkbox.SetValue(True)
        main_sizer.Add(self.process_checkbox, 0, wx.ALL, 10)
        
        # Help text
        help_text = (
            "Time Interval: Extract one frame every N seconds of video.\n"
            "Scene Change: Use adaptive detection to find key frames automatically.\n"
            "  Threshold controls sensitivity (lower = more frames).\n"
            "  The detector adapts to each video, so exact frame count varies.\n\n"
            "Extracted frames will appear in the workspace list after the video."
        )
        help_label = wx.StaticText(panel, label=help_text)
        help_label.SetForegroundColour(wx.Colour(100, 100, 100))
        main_sizer.Add(help_label, 0, wx.ALL, 10)
        
        # Buttons
        btn_sizer = wx.BoxSizer(wx.HORIZONTAL)
        btn_sizer.AddStretchSpacer()
        
        cancel_btn = wx.Button(panel, wx.ID_CANCEL, "Cancel")
        ok_btn = wx.Button(panel, wx.ID_OK, "Extract Frames")
        ok_btn.SetDefault()
        ok_btn.Bind(wx.EVT_BUTTON, self._on_ok)
        
        btn_sizer.Add(cancel_btn, 0, wx.ALL, 5)
        btn_sizer.Add(ok_btn, 0, wx.ALL, 5)
        
        main_sizer.Add(btn_sizer, 0, wx.ALL | wx.EXPAND, 10)
        
        panel.SetSizer(main_sizer)
        
        # Bind radio button events to enable/disable inputs
        self.time_radio.Bind(wx.EVT_RADIOBUTTON, self.on_mode_changed)
        self.scene_radio.Bind(wx.EVT_RADIOBUTTON, self.on_mode_changed)
        
        # Initialize enabled states
        self.on_mode_changed(None)
    
    def on_mode_changed(self, event):
        """Enable/disable inputs based on selected mode"""
        time_mode = self.time_radio.GetValue()
        self.time_input.Enable(time_mode)
        self.scene_input.Enable(not time_mode)
    
    def get_settings(self) -> dict:
        """Get extraction settings from dialog
        
        Returns:
            Dictionary with extraction settings
        """
        mode = "time_interval" if self.time_radio.GetValue() else "scene_change"
        
        settings = {
            "extraction_mode": mode,
            "process_after_extraction": self.process_checkbox.GetValue()
        }
        
        if mode == "time_interval":
            settings["time_interval_seconds"] = self._checked(self.time_input, self.TIME_INFO,
                                                              self.time_interval)
        else:
            settings["scene_change_threshold"] = self._checked(self.scene_input, self.SCENE_INFO,
                                                               self.scene_threshold)

        return settings

    @staticmethod
    def _checked(control, info, fallback):
        """The field's number; _on_ok has refused anything else."""
        value, error = validate_number(info, control.GetValue())
        return fallback if error else value

    def _on_ok(self, event):
        """Refuse a number that can't be used, saying the range; keep the dialog open."""
        control, info = ((self.time_input, self.TIME_INFO) if self.time_radio.GetValue()
                         else (self.scene_input, self.SCENE_INFO))
        ok, _value = refuse_bad_number(self, control, info, "Extract Video Frames")
        if ok:
            event.Skip()


class _DrawnHint(NoFocusPanel):
    """A line of grey text drawn on a panel, for sight only.

    A wx.StaticText is read by NVDA as part of the dialog's text when the
    dialog opens, so the selected style's description was heard there and
    again from the focused style (found with NVDA in the Windows VM, #428).
    Drawn text has no accessible text, and the panel is never a Tab stop.
    """

    def __init__(self, parent):
        super().__init__(parent)
        self._text = ""
        self.SetMinSize((-1, 3 * self.GetCharHeight() + 6))
        self.Bind(wx.EVT_PAINT, self._on_paint)
        self.Bind(wx.EVT_SIZE, lambda e: (self.Refresh(), e.Skip()))

    def SetLabel(self, text):
        self._text = text
        self.Refresh()

    def GetLabel(self):
        return self._text

    def _on_paint(self, event):
        from wx.lib.wordwrap import wordwrap
        dc = wx.PaintDC(self)
        dc.SetFont(self.GetFont())
        dc.SetTextForeground(wx.Colour(108, 117, 125))
        width = max(50, self.GetClientSize().width - 4)
        dc.DrawText(wordwrap(self._text, width, dc), 2, 2)


class ExportHtmlGalleryDialog(wx.Dialog):
    """Dialog for configuring and initiating an HTML gallery export.

    Collects output folder, gallery title, layout style, and display options.
    The OK button is disabled until a valid output folder is entered.
    """

    _STYLES = [
        ('card_grid',     '&Card Grid',
         'Thumbnails with their descriptions; each photo opens in a full-screen viewer'),
        ('photo_essay',   '&Photo Essay',
         'Full-width alternating image and description — magazine-style layout'),
        ('lightbox_grid', '&Lightbox Grid',
         'Thumbnails only; each photo opens with its description in a full-screen viewer'),
        ('simple_list',   '&Simple List',
         'Linear list with full images and descriptions — maximum accessibility, no JavaScript'),
    ]

    def __init__(self, parent=None):
        super().__init__(
            parent,
            title='Export HTML Gallery',
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        self._style_radios: dict = {}
        self._init_ui()
        # At least tall enough for every control: a fixed height can cut off the
        # buttons at larger text sizes.
        best = self.GetBestSize()
        self.SetSize((max(580, best.width), max(700, best.height)))
        self.Centre()
        # Opens on the style choice (#428), the first thing to decide.
        wx.CallAfter(self._selected_style_radio().SetFocus)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _init_ui(self):
        main_sizer = wx.BoxSizer(wx.VERTICAL)

        # ---- Output folder ----
        out_box = wx.StaticBox(self, label='Output Folder')
        out_sizer = wx.StaticBoxSizer(out_box, wx.VERTICAL)

        path_row = wx.BoxSizer(wx.HORIZONTAL)
        self._path_ctrl = wx.TextCtrl(self, name='Output folder path')
        set_accessible_name(self._path_ctrl, 'Output folder path')
        set_accessible_description(
            self._path_ctrl,
            'Type or browse to the folder where the gallery will be saved'
        )
        path_row.Add(self._path_ctrl, 1, wx.EXPAND | wx.RIGHT, 6)

        self._browse_btn = wx.Button(self, label='&Browse...')
        set_accessible_name(self._browse_btn, 'Browse for output folder')
        self._browse_btn.Bind(wx.EVT_BUTTON, self._on_browse)
        path_row.Add(self._browse_btn, 0)

        out_sizer.Add(path_row, 0, wx.ALL | wx.EXPAND, 6)
        main_sizer.Add(out_sizer, 0, wx.ALL | wx.EXPAND, 10)

        # ---- Gallery title ----
        title_box = wx.StaticBox(self, label='Gallery Title')
        title_sizer = wx.StaticBoxSizer(title_box, wx.VERTICAL)

        self._title_ctrl = wx.TextCtrl(self, value='Image Gallery', name='Gallery title')
        set_accessible_name(self._title_ctrl, 'Gallery title')
        title_sizer.Add(self._title_ctrl, 0, wx.ALL | wx.EXPAND, 6)

        main_sizer.Add(title_sizer, 0, wx.ALL | wx.EXPAND, 10)

        # ---- Gallery style ----
        style_box = wx.StaticBox(self, label='Gallery Style')
        style_sizer = wx.StaticBoxSizer(style_box, wx.VERTICAL)

        # Each style's description is part of its screen reader name, so it's
        # read when that style is reached. It used to sit in a text line under
        # every button, and all four were read in a row as the dialog opened,
        # before anything that could be acted on (#428, NVDA bug bash).
        for i, (value, label, description) in enumerate(self._STYLES):
            rb_style = wx.RB_GROUP if i == 0 else 0
            plain = label.replace("&", "")
            rb = wx.RadioButton(self, label=label, style=rb_style)
            set_screen_reader_name(rb, f'{plain}, {description}')
            rb.SetToolTip(description)
            rb.Bind(wx.EVT_RADIOBUTTON, self._on_style_changed)
            style_sizer.Add(rb, 0, wx.LEFT | wx.TOP, 6)
            self._style_radios[value] = rb

        # One line, for sight: the selected style's description. Drawn, not
        # a StaticText, so it isn't read again as dialog text on opening.
        self._style_hint = _DrawnHint(self)
        style_sizer.Add(self._style_hint, 0, wx.ALL | wx.EXPAND, 8)

        self._style_radios['card_grid'].SetValue(True)
        self._show_style_hint()
        main_sizer.Add(style_sizer, 0, wx.ALL | wx.EXPAND, 10)

        # ---- Descriptions ----
        desc_sel_box = wx.StaticBox(self, label='Descriptions')
        desc_sel_sizer = wx.StaticBoxSizer(desc_sel_box, wx.VERTICAL)

        self._desc_newest_rb = wx.RadioButton(
            self, label='&Newest only', style=wx.RB_GROUP,
            name='Show newest description only'
        )
        self._desc_newest_rb.SetValue(True)
        set_accessible_name(self._desc_newest_rb, 'Show newest description only')
        desc_sel_sizer.Add(self._desc_newest_rb, 0, wx.LEFT | wx.TOP, 6)

        self._desc_oldest_rb = wx.RadioButton(
            self, label='Oldest onl&y',
            name='Show oldest description only'
        )
        set_accessible_name(self._desc_oldest_rb, 'Show oldest description only')
        desc_sel_sizer.Add(self._desc_oldest_rb, 0, wx.LEFT | wx.TOP, 4)

        self._desc_all_rb = wx.RadioButton(
            self, label='&All descriptions (show all with attribution)',
            name='Show all descriptions with attribution'
        )
        set_accessible_name(self._desc_all_rb, 'Show all descriptions with attribution')
        desc_sel_sizer.Add(self._desc_all_rb, 0, wx.LEFT | wx.TOP | wx.BOTTOM, 6)

        main_sizer.Add(desc_sel_sizer, 0, wx.ALL | wx.EXPAND, 10)

        # ---- Options ----
        opts_box = wx.StaticBox(self, label='Options')
        opts_sizer = wx.StaticBoxSizer(opts_box, wx.VERTICAL)

        # The date is on by default. Location and camera are a separate choice,
        # off by default, as a gallery is often published (#597).
        self._date_cb = wx.CheckBox(
            self, label='Include the &date each photo was taken',
            name='Include the date each photo was taken'
        )
        set_accessible_name(self._date_cb, 'Include the date each photo was taken')
        self._date_cb.SetValue(True)
        opts_sizer.Add(self._date_cb, 0, wx.ALL, 6)

        self._metadata_cb = wx.CheckBox(
            self, label='&Include location and camera',
            name='Include location and camera'
        )
        set_accessible_name(self._metadata_cb, 'Include location and camera')
        opts_sizer.Add(self._metadata_cb, 0, wx.ALL, 6)

        self._open_browser_cb = wx.CheckBox(
            self, label='&Open in browser after export',
            name='Open in browser after export'
        )
        set_accessible_name(self._open_browser_cb, 'Open in browser after export')
        self._open_browser_cb.SetValue(True)
        opts_sizer.Add(self._open_browser_cb, 0, wx.ALL, 6)

        main_sizer.Add(opts_sizer, 0, wx.ALL | wx.EXPAND, 10)

        # ---- Buttons ----
        btn_sizer = self.CreateButtonSizer(wx.OK | wx.CANCEL)
        main_sizer.Add(btn_sizer, 0, wx.ALL | wx.EXPAND, 10)

        self.SetSizer(main_sizer)

        self._path_ctrl.Bind(wx.EVT_TEXT, self._on_path_changed)
        self._update_ok_button()

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    def _on_browse(self, event):
        dir_path = select_directory_dialog(self, 'Select Output Folder for HTML Gallery')
        if dir_path:
            self._path_ctrl.SetValue(dir_path)

    def _on_path_changed(self, event):
        self._update_ok_button()

    def _update_ok_button(self):
        ok_btn = self.FindWindowById(wx.ID_OK)
        if ok_btn:
            ok_btn.Enable(bool(self._path_ctrl.GetValue().strip()))

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def _selected_style(self) -> str:
        for value, rb in self._style_radios.items():
            if rb.GetValue():
                return value
        return 'card_grid'

    def _selected_style_radio(self) -> wx.RadioButton:
        return self._style_radios[self._selected_style()]

    def _show_style_hint(self) -> None:
        descriptions = {value: description for value, _label, description in self._STYLES}
        self._style_hint.SetLabel(descriptions[self._selected_style()])

    def _on_style_changed(self, event):
        self._show_style_hint()
        event.Skip()

    def get_options(self) -> dict:
        """Return the user's selections as a dict ready for gallery_exporter."""
        selected_style = self._selected_style()
        if self._desc_all_rb.GetValue():
            desc_sel = 'all'
        elif self._desc_oldest_rb.GetValue():
            desc_sel = 'oldest'
        else:
            desc_sel = 'newest'
        return {
            'output_dir':            self._path_ctrl.GetValue().strip(),
            'title':                 self._title_ctrl.GetValue().strip() or 'Image Gallery',
            'style':                 selected_style,
            'include_date':          self._date_cb.GetValue(),
            'include_metadata':      self._metadata_cb.GetValue(),
            'open_in_browser':       self._open_browser_cb.GetValue(),
            'description_selection': desc_sel,
        }


# ---------------------------------------------------------------------------
# Refresh Folder from Disk dialog
# ---------------------------------------------------------------------------

# Lazy import of workers to avoid circular deps (dialogs <-> workers).
# FolderRescanWorker and EVT_RESCAN_COMPLETE are imported at first use.
_rescan_imports_done = False
FolderRescanWorker = None
EVT_RESCAN_COMPLETE = None
EVT_RESCAN_FAILED = None


def _ensure_rescan_imports():
    global _rescan_imports_done, FolderRescanWorker, EVT_RESCAN_COMPLETE, EVT_RESCAN_FAILED
    if _rescan_imports_done:
        return
    _rescan_imports_done = True
    try:
        from .workers_wx import FolderRescanWorker as _FRW, EVT_RESCAN_COMPLETE as _ERC, EVT_RESCAN_FAILED as _ERF
        FolderRescanWorker = _FRW
        EVT_RESCAN_COMPLETE = _ERC
        EVT_RESCAN_FAILED = _ERF
    except ImportError:
        try:
            from workers_wx import FolderRescanWorker as _FRW, EVT_RESCAN_COMPLETE as _ERC, EVT_RESCAN_FAILED as _ERF
            FolderRescanWorker = _FRW
            EVT_RESCAN_COMPLETE = _ERC
            EVT_RESCAN_FAILED = _ERF
        except ImportError:
            logger.error("Could not import FolderRescanWorker")


class RescanFolderDialog(wx.Dialog):
    """Dialog for rescanning a folder to detect new/missing images.

    Shows a summary of changes found (new files, missing files, unchanged)
    and lets the user choose what to do about missing files before applying.

    Attributes after ShowModal() == wx.ID_OK:
        new_files:      List[Path]  — files on disk but not yet in workspace
        missing_paths:  List[str]   — paths in workspace but no longer on disk
        handle_missing: str         — 'keep' or 'remove'
    """

    def __init__(self, parent, folder_path: str, existing_items: dict):
        super().__init__(
            parent,
            title="Refresh Folder from Disk",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER
        )
        _ensure_rescan_imports()

        self.folder_path = folder_path
        self.existing_items = existing_items

        # Results populated by the worker
        self.new_files: list = []
        self.missing_paths: list = []
        self.handle_missing: str = "keep"

        self._build_ui()
        self.SetSize((520, 360))
        self.Centre()

        # Start the scan immediately
        self._start_scan()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self):
        sizer = wx.BoxSizer(wx.VERTICAL)

        # Folder path display
        folder_sizer = wx.BoxSizer(wx.HORIZONTAL)
        folder_sizer.Add(
            wx.StaticText(self, label="Folder:"),
            0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4
        )
        path_label = wx.StaticText(self, label=self.folder_path)
        path_label.Wrap(460)
        folder_sizer.Add(path_label, 1, wx.ALIGN_CENTER_VERTICAL)
        sizer.Add(folder_sizer, 0, wx.ALL, 10)

        # Status / results text
        self._status_label = wx.StaticText(self, label="Scanning…")
        sizer.Add(self._status_label, 0, wx.LEFT | wx.RIGHT, 10)

        # Indeterminate gauge shown while scanning
        self._gauge = wx.Gauge(self, range=100, style=wx.GA_HORIZONTAL | wx.GA_SMOOTH,
                               name="Scan progress")
        sizer.Add(self._gauge, 0, wx.EXPAND | wx.ALL, 10)

        # ---- Options (hidden until scan completes) ----
        self._options_panel = wx.Panel(self)
        opt_sizer = wx.BoxSizer(wx.VERTICAL)

        missing_box = wx.StaticBox(self._options_panel, label="Missing files")
        missing_sizer = wx.StaticBoxSizer(missing_box, wx.VERTICAL)

        self._keep_rb = wx.RadioButton(
            self._options_panel,
            label="Keep in workspace with [!] indicator (recommended)",
            style=wx.RB_GROUP,
            name="Keep missing files"
        )
        self._remove_rb = wx.RadioButton(
            self._options_panel,
            label="Remove from workspace",
            name="Remove missing files"
        )
        self._keep_rb.SetValue(True)
        missing_sizer.Add(self._keep_rb, 0, wx.ALL, 4)
        missing_sizer.Add(self._remove_rb, 0, wx.ALL, 4)
        opt_sizer.Add(missing_sizer, 0, wx.EXPAND | wx.ALL, 4)
        self._options_panel.SetSizer(opt_sizer)
        self._options_panel.Show(False)
        sizer.Add(self._options_panel, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 6)

        # Spacer
        sizer.Add((0, 0), 1)

        # Button row
        btn_sizer = wx.StdDialogButtonSizer()
        self._apply_btn = wx.Button(self, wx.ID_OK, label="Apply")
        self._apply_btn.Enable(False)
        cancel_btn = wx.Button(self, wx.ID_CANCEL)
        btn_sizer.AddButton(self._apply_btn)
        btn_sizer.AddButton(cancel_btn)
        btn_sizer.Realize()
        sizer.Add(btn_sizer, 0, wx.EXPAND | wx.ALL, 10)

        self.SetSizer(sizer)

        # Wire up Apply button
        self._apply_btn.Bind(wx.EVT_BUTTON, self._on_apply)
        # Bind rescan events (the worker posts to parent_window = self)
        if EVT_RESCAN_COMPLETE:
            self.Bind(EVT_RESCAN_COMPLETE, self._on_rescan_complete)
        if EVT_RESCAN_FAILED:
            self.Bind(EVT_RESCAN_FAILED, self._on_rescan_failed)

    # ------------------------------------------------------------------
    # Scanning
    # ------------------------------------------------------------------

    def _start_scan(self):
        if FolderRescanWorker is None:
            self._status_label.SetLabel("Error: rescan worker unavailable.")
            return
        self._gauge_timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_timer, self._gauge_timer)
        self._gauge_timer.Start(80)  # Pulse every 80 ms
        worker = FolderRescanWorker(
            parent_window=self,
            folder_path=self.folder_path,
            existing_items=self.existing_items,
            recursive=True,
        )
        worker.start()

    def _on_timer(self, event):
        self._gauge.Pulse()

    def _on_rescan_complete(self, event):
        self._gauge_timer.Stop()
        self._gauge.Show(False)

        self.new_files = event.new_files
        self.missing_paths = event.missing_paths
        unchanged = event.unchanged_count

        n_new = len(self.new_files)
        n_miss = len(self.missing_paths)

        parts = []
        if n_new:
            noun = "image" if n_new == 1 else "images"
            parts.append(f"{n_new} new {noun}")
        if n_miss:
            noun = "file" if n_miss == 1 else "files"
            parts.append(f"{n_miss} missing {noun}")
        if unchanged:
            noun = "file" if unchanged == 1 else "files"
            parts.append(f"{unchanged} unchanged {noun}")
        if not parts:
            parts.append("No changes found")

        self._status_label.SetLabel(", ".join(parts) + ".")

        # Show options if there are missing files
        if n_miss > 0:
            self._options_panel.Show(True)
            self.Layout()

        # Always enable Apply so user can click OK even when there's nothing to do
        self._apply_btn.Enable(True)
        self._apply_btn.SetFocus()
        self.Fit()

    def _on_rescan_failed(self, event):
        self._gauge_timer.Stop()
        self._gauge.Show(False)
        self._status_label.SetLabel(f"Scan error: {event.error}")
        self.Layout()

    # ------------------------------------------------------------------
    # Apply
    # ------------------------------------------------------------------

    def _on_apply(self, event):
        self.handle_missing = "remove" if self._remove_rb.GetValue() else "keep"
        self.EndModal(wx.ID_OK)


class EmbedDescriptionsDialog(wx.Dialog):
    """Dialog for embedding AI descriptions into image file metadata.

    Presents two modes:
      - Copy mode (default): creates copies of images in an output folder with
        descriptions embedded. Originals are never modified.
      - In-place mode: embeds directly into the original image files.
        Requires an explicit confirmation checkbox.
    """

    def __init__(self, parent, image_count: int,
                 default_output_dir: Optional[Path] = None):
        super().__init__(
            parent,
            title='Embed Descriptions into Images',
            style=wx.DEFAULT_DIALOG_STYLE,
        )
        self._image_count = image_count
        self._default_output_dir = default_output_dir
        self._output_dir: Optional[Path] = None
        self._init_ui()
        self.SetSize((520, -1))
        self.Fit()
        self.Centre()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _init_ui(self):
        main_sizer = wx.BoxSizer(wx.VERTICAL)

        intro = wx.StaticText(
            self,
            label=f"Embed AI descriptions as metadata in {self._image_count} image(s).\n"
                  "The description text will be stored in the image file so it travels\n"
                  "with the image when copied, shared, or posted.\n\n"
                  "Supported formats: JPEG, TIFF, PNG, WebP",
        )
        main_sizer.Add(intro, 0, wx.ALL, 12)

        # ---- Description selection ----
        desc_sel_box = wx.StaticBox(self, label='Which Description to Embed')
        desc_sel_sizer = wx.StaticBoxSizer(desc_sel_box, wx.VERTICAL)

        self._latest_rb = wx.RadioButton(
            self, label='&Latest description (recommended)',
            style=wx.RB_GROUP, name='Latest description'
        )
        self._latest_rb.SetValue(True)
        desc_sel_sizer.Add(self._latest_rb, 0, wx.LEFT | wx.TOP | wx.RIGHT, 8)

        latest_note = wx.StaticText(
            self, label="   Uses the most recently added description for each image."
        )
        desc_sel_sizer.Add(latest_note, 0, wx.LEFT | wx.BOTTOM, 8)

        self._all_rb = wx.RadioButton(
            self, label='All &descriptions combined',
            name='All descriptions combined'
        )
        desc_sel_sizer.Add(self._all_rb, 0, wx.LEFT | wx.TOP | wx.RIGHT, 8)

        all_note = wx.StaticText(
            self,
            label="   Joins all descriptions for each image with a separator\n"
                  "   (useful when you have both AI and manual descriptions)."
        )
        desc_sel_sizer.Add(all_note, 0, wx.LEFT | wx.BOTTOM, 8)

        main_sizer.Add(desc_sel_sizer, 0, wx.ALL | wx.EXPAND, 10)

        # ---- Mode selection ----
        mode_box = wx.StaticBox(self, label='Write Mode')
        mode_sizer = wx.StaticBoxSizer(mode_box, wx.VERTICAL)

        self._copy_rb = wx.RadioButton(
            self, label='&Create copies with descriptions embedded (recommended)',
            style=wx.RB_GROUP, name='Copy mode'
        )
        self._copy_rb.SetValue(True)
        mode_sizer.Add(self._copy_rb, 0, wx.LEFT | wx.TOP | wx.RIGHT, 8)

        copy_note = wx.StaticText(
            self,
            label="   Copies are saved to an output folder. Your original files\n"
                  "   are not modified.",
        )
        mode_sizer.Add(copy_note, 0, wx.LEFT | wx.BOTTOM, 8)

        self._inplace_rb = wx.RadioButton(
            self, label='Embed into &original files', name='In-place mode'
        )
        mode_sizer.Add(self._inplace_rb, 0, wx.LEFT | wx.TOP | wx.RIGHT, 8)

        self._confirm_check = wx.CheckBox(
            self,
            label='I understand this modifies my original image files',
            name='Confirm in-place modification'
        )
        self._confirm_check.Enable(False)
        mode_sizer.Add(self._confirm_check, 0, wx.LEFT | wx.BOTTOM, 24)

        main_sizer.Add(mode_sizer, 0, wx.ALL | wx.EXPAND, 10)

        # ---- Output folder (copy mode only) ----
        self._out_box = wx.StaticBox(self, label='Output Folder')
        out_sizer = wx.StaticBoxSizer(self._out_box, wx.VERTICAL)

        default_out = str(
            self._default_output_dir
            if self._default_output_dir
            else Path.home() / 'Pictures' / 'IDT_Embedded'
        )
        path_row = wx.BoxSizer(wx.HORIZONTAL)
        self._path_ctrl = wx.TextCtrl(self, value=default_out, name='Output folder path')
        set_accessible_name(self._path_ctrl, 'Output folder path')
        path_row.Add(self._path_ctrl, 1, wx.EXPAND | wx.RIGHT, 6)

        self._browse_btn = wx.Button(self, label='&Browse...')
        set_accessible_name(self._browse_btn, 'Browse for output folder')
        self._browse_btn.Bind(wx.EVT_BUTTON, self._on_browse)
        path_row.Add(self._browse_btn, 0)

        out_sizer.Add(path_row, 0, wx.ALL | wx.EXPAND, 6)
        main_sizer.Add(out_sizer, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

        # ---- Buttons ----
        btn_sizer = wx.StdDialogButtonSizer()
        self._ok_btn = wx.Button(self, wx.ID_OK, label='&Embed')
        self._ok_btn.SetDefault()
        btn_sizer.AddButton(self._ok_btn)
        cancel_btn = wx.Button(self, wx.ID_CANCEL)
        btn_sizer.AddButton(cancel_btn)
        btn_sizer.Realize()
        main_sizer.Add(btn_sizer, 0, wx.ALL | wx.ALIGN_RIGHT, 10)

        self.SetSizer(main_sizer)

        # Bindings
        self._copy_rb.Bind(wx.EVT_RADIOBUTTON, self._on_mode_change)
        self._inplace_rb.Bind(wx.EVT_RADIOBUTTON, self._on_mode_change)
        self._confirm_check.Bind(wx.EVT_CHECKBOX, self._on_confirm_change)
        self._ok_btn.Bind(wx.EVT_BUTTON, self._on_ok)

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    def _on_mode_change(self, event):
        in_place = self._inplace_rb.GetValue()
        self._confirm_check.Enable(in_place)
        self._path_ctrl.Enable(not in_place)
        self._browse_btn.Enable(not in_place)
        if in_place:
            self._confirm_check.SetValue(False)
            self._ok_btn.Enable(False)
        else:
            self._ok_btn.Enable(True)

    def _on_confirm_change(self, event):
        if self._inplace_rb.GetValue():
            self._ok_btn.Enable(self._confirm_check.GetValue())

    def _on_browse(self, event):
        dlg = wx.DirDialog(
            self, 'Choose output folder for embedded image copies',
            defaultPath=self._path_ctrl.GetValue(),
            style=wx.DD_DEFAULT_STYLE | wx.DD_NEW_DIR_BUTTON
        )
        if dlg.ShowModal() == wx.ID_OK:
            self._path_ctrl.SetValue(dlg.GetPath())
        dlg.Destroy()

    def _on_ok(self, event):
        if self._copy_rb.GetValue():
            path_str = self._path_ctrl.GetValue().strip()
            if not path_str:
                wx.MessageBox(
                    "Please enter an output folder path.",
                    "Output folder required",
                    wx.OK | wx.ICON_WARNING, self
                )
                return
            self._output_dir = Path(path_str)
        self.EndModal(wx.ID_OK)

    # ------------------------------------------------------------------
    # Result accessors
    # ------------------------------------------------------------------

    def get_mode(self) -> str:
        """Return 'copy' or 'inplace'."""
        return 'inplace' if self._inplace_rb.GetValue() else 'copy'

    def get_output_dir(self) -> Optional[Path]:
        """Return the chosen output directory (copy mode only, else None)."""
        return self._output_dir

    def get_description_selection(self) -> str:
        """Return 'latest' or 'all'."""
        return 'all' if self._all_rb.GetValue() else 'latest'
