#!/usr/bin/env python3
"""
ImageDescriber (wxPython) - AI-Powered Image Description GUI

wxPython port of the Qt6 ImageDescriber with improved macOS VoiceOver accessibility.
Document-based workspace for processing images and generating AI descriptions.

Features:
- Document-based workspace (save/load projects)
- Individual and batch image processing
- Multiple descriptions per image with editing/deletion
- Video frame extraction with nested display
- HEIC conversion support
- Menu-driven accessible interface
- Built-in AI processing with configurable prompts
- Full keyboard navigation and screen reader support
"""

import sys
import os
import json
import logging
import re
import subprocess
from collections import Counter
import threading
from types import SimpleNamespace
import time
import base64
import tempfile
import shutil
import webbrowser
from pathlib import Path
from typing import List, Dict, Optional, Any
from datetime import datetime

# wx.dataview is needed for the macOS accessible tree control.
try:
    import wx.dataview as _wx_dv
except ImportError:
    _wx_dv = None

# Module-level logger — configured fully in main() once log file path is known.
# Must be at module scope so all class methods can use it.
logger = logging.getLogger(__name__)

# Add project root to path for shared module imports
# Works in both development mode (running script) and frozen mode (PyInstaller exe)
if getattr(sys, 'frozen', False):
    # Frozen mode - executable directory is base
    _project_root = Path(sys.executable).parent
    _imagedescriber_dir = _project_root  # In frozen mode, all modules are at exe level
else:
    # Development mode - use __file__ relative path
    _project_root = Path(__file__).parent.parent
    _imagedescriber_dir = Path(__file__).parent

if str(_project_root) not in sys.path:
    sys.path.insert(0, str(_project_root))
if str(_imagedescriber_dir) not in sys.path:
    sys.path.insert(0, str(_imagedescriber_dir))

import wx
import wx.lib.newevent

# Import shared utilities
try:
    from shared.wx_common import (
        find_scripts_directory,
        writable_scripts_directory,
        ConfigManager,
        ModifiedStateMixin,
        show_error,
        show_warning,
        show_info,
        ask_yes_no,
        ask_yes_no_cancel,
        open_file_dialog,
        save_file_dialog,
        select_directory_dialog,
        show_about_dialog,
        get_app_version,
        DescriptionListBox,  # NEW: Accessible listbox for descriptions with full text in screen readers
        NoFocusPanel,
    )
    from shared.exif_utils import extract_exif_datetime
    # Names controls for VoiceOver. wx cannot do it on macOS -- SetAccessible()
    # raises there and SetName() reaches no NSAccessibility attribute -- so
    # every text box, list and picker announces its contents and never its
    # label until this runs. Imported here rather than guarded separately so a
    # packaging mistake fails loudly instead of shipping an unlabelled app.
    from shared.mac_accessibility import (apply_accessible_names,
                                          clear_command_key_equivalents,
                                          install_dialog_naming)
except ImportError as e:
    print(f"ERROR: Could not import shared utilities: {e}")
    print("This is a critical error. ImageDescriber cannot function without shared utilities.")
    sys.exit(1)

# Optional imports with graceful fallback
try:
    import ollama
except ImportError:
    ollama = None

try:
    import cv2
except ImportError:
    cv2 = None

# Video metadata and EXIF embedding (GPS extraction from video files via ffprobe)
try:
    from idt_core.video import VideoMetadataExtractor, ExifEmbedder
except ImportError:
    VideoMetadataExtractor = None
    ExifEmbedder = None

# The one definition of how a scanned file maps to a tree folder — shared with
# the CLI so both tools group images identically. Imported at module scope: the
# scan handler calls it once per discovered file.
try:
    from idt_core.workspace import source_relative_subfolder
except ImportError:
    source_relative_subfolder = None

# Saves each described image while a batch runs. Module scope: the frame
# constructs one at startup.
from idt_core.gui_bridge import BundleCheckpointWriter  # noqa: E402
# "Prompt: custom" only for a prompt the user wrote: CLI descriptions store the
# named style's text too (bug bash S7).
from idt_core.gui_bridge import prompt_label as _prompt_label  # noqa: E402
# The batch window's cost meter. Module scope: the frame makes one at startup.
from idt_core.pricing import CostMeter  # noqa: E402
# Writes video frames; cv2.imwrite fails silently on non-ASCII paths on Windows.
from idt_core.video import write_frame  # noqa: E402
# The "[Token Usage: ... | Time: ...]" line stays in ImageDescriber's own views
# and comes off wherever a description leaves them (copy, export, embed, prompts).
from idt_core.description_text import strip_usage_line  # noqa: E402
from idt_core.markdown_html import markdown_to_safe_html  # noqa: E402


class ExtractionCancelled(Exception):
    """Frame extraction was stopped partway through a video."""


def _closing(cancel: threading.Event) -> bool:
    """True if this run was cancelled because the window is closing: it must
    not save (that would run inside the "save changes?" question) or show
    messages."""
    return bool(getattr(cancel, "closing", False))


def _claim_frames_dir_for(derived: Path, video_path: str, subfolder: Optional[str],
                          collides: bool) -> Path:
    """Choose and claim one video's frames folder from a _plan_frames_dirs plan.

    Reads the source video (size and fingerprint) and writes the folder's owner
    marker, so it is slow on a network share; it reads nothing from the
    workspace, so it can run on the extraction thread.
    """
    from idt_core.workspace import choose_frames_relpath, claim_frames_dir
    vp = Path(video_path)
    target = derived / choose_frames_relpath(derived, vp, subfolder, force_hash=collides)
    claim_frames_dir(target, vp)
    return target


try:
    import openai
except ImportError:
    openai = None

# Import integrated tools (PromptEditor and Configure dialogs)
try:
    from prompt_editor_dialog import PromptEditorDialog
except ImportError:
    PromptEditorDialog = None

try:
    from configure_dialog import ConfigureDialog
except ImportError:
    ConfigureDialog = None

try:
    from download_dialog import DownloadSettingsDialog
except ImportError:
    DownloadSettingsDialog = None

# Phase 3: Import batch progress dialog
try:
    from batch_progress_dialog import BatchProgressDialog, STOPPING_DOWNLOAD_LINE
except ImportError:
    BatchProgressDialog = None

# Workspace Statistics dialog
try:
    from workspace_stats_dialog import WorkspaceStatsDialog
except ImportError:
    WorkspaceStatsDialog = None

# Gallery HTML exporter
try:
    from idt_core import gallery_exporter
except ImportError:
    gallery_exporter = None

# Import chat feature components
try:
    from chat_window_wx import ChatDialog, ChatWindow, chat_window_title
except ImportError as e:
    import traceback
    # Write error to file for debugging frozen exe
    try:
        # encoding is explicit: a traceback can contain non-ASCII, and under the
        # Windows locale codepage the write would raise inside the except block
        # below, discarding the very diagnostic we are trying to capture.
        with open('chat_import_error.log', 'w', encoding='utf-8') as f:
            f.write(f"CHAT IMPORT ERROR: {e}\n")
            f.write(traceback.format_exc())
    except Exception:
        pass
    print(f"CHAT IMPORT ERROR: {e}")
    print(traceback.format_exc())
    ChatDialog = None
    ChatWindow = None

    def chat_window_title(name):
        return f"Chat: {name}"

# Import Viewer components
try:
    from viewer_components import ViewerPanel
except ImportError:
    ViewerPanel = None

try:
    from idt_core.config import DEFAULT_OLLAMA_MODEL
except ImportError:
    DEFAULT_OLLAMA_MODEL = "minicpm-v4.6"

try:
    from idt_core.metadata import MetadataExtractor, NominatimGeocoder
except ImportError:
    MetadataExtractor = None
    NominatimGeocoder = None

# Versioning utilities
try:
    from versioning import log_build_banner, get_full_version
except Exception:
    log_build_banner = None
    get_full_version = None

# Import refactored AI provider modules
# In frozen mode, modules are at top level; in dev mode, use relative imports
if getattr(sys, 'frozen', False):
    # Frozen: import directly without package prefix
    from ai_providers import (
        AIProvider, OllamaProvider, OpenAIProvider, ClaudeProvider,
        get_available_providers, get_all_providers
    )
    from data_models import ImageDescription, ImageItem, ImageWorkspace, WORKSPACE_VERSION
    from workspace_manager import (
        get_default_workspaces_root, get_next_untitled_name,
        is_untitled_workspace, propose_workspace_name_from_url,
        bundle_exists, unused_bundle_name, bundle_path_for, existing_bundle_for_source,
    )
    from dialogs_wx import (
        DirectorySelectionDialog,
        ApiKeyDialog,
        ProcessingOptionsDialog,
        geocode_setting,
        ImageDetailDialog,
        VideoExtractionDialog,
        ExportHtmlGalleryDialog,
        RescanFolderDialog,
        EmbedDescriptionsDialog,
    )
    from workers_wx import (
        ProcessingWorker,
        BatchProcessingWorker,
        WorkflowProcessWorker,
        VideoProcessingWorker,
        VideoDescriptionWorker,
        HEICConversionWorker,
        DirectoryScanWorker,
        FolderRescanWorker,
        EVT_PROGRESS_UPDATE,
        EVT_PROCESSING_COMPLETE,
        EVT_PROCESSING_FAILED,
        EVT_WORKFLOW_COMPLETE,
        EVT_WORKFLOW_FAILED,
        EVT_CONVERSION_COMPLETE,
        EVT_CONVERSION_FAILED,
        EVT_FILES_DISCOVERED,
        EVT_SCAN_PROGRESS,
        EVT_SCAN_COMPLETE,
        EVT_SCAN_FAILED,
        EVT_VIDEO_DESCRIPTION_COMPLETE,
        EVT_VIDEO_DESCRIPTION_FAILED,
        EVT_RESCAN_COMPLETE,
        EVT_RESCAN_FAILED,
    )
else:
    # Development: try relative imports first, fall back to absolute
    try:
        from .ai_providers import (
            AIProvider, OllamaProvider, OpenAIProvider, ClaudeProvider,
            get_available_providers, get_all_providers
        )
        from .data_models import ImageDescription, ImageItem, ImageWorkspace, WORKSPACE_VERSION
        from .workspace_manager import (
            get_default_workspaces_root, get_next_untitled_name,
            is_untitled_workspace, propose_workspace_name_from_url,
            bundle_exists, unused_bundle_name, bundle_path_for, existing_bundle_for_source,
        )
        from .dialogs_wx import (
            DirectorySelectionDialog,
            ApiKeyDialog,
            ProcessingOptionsDialog,
            geocode_setting,
            ImageDetailDialog,
            VideoExtractionDialog,
            ExportHtmlGalleryDialog,
            RescanFolderDialog,
            EmbedDescriptionsDialog,
        )
        from .workers_wx import (
            ProcessingWorker,
            BatchProcessingWorker,
            WorkflowProcessWorker,
            VideoProcessingWorker,
            VideoDescriptionWorker,
            HEICConversionWorker,
            DirectoryScanWorker,
            FolderRescanWorker,
            EVT_PROGRESS_UPDATE,
            EVT_PROCESSING_COMPLETE,
            EVT_PROCESSING_FAILED,
            EVT_WORKFLOW_COMPLETE,
            EVT_WORKFLOW_FAILED,
            EVT_CONVERSION_COMPLETE,
            EVT_CONVERSION_FAILED,
            EVT_FILES_DISCOVERED,
            EVT_SCAN_PROGRESS,
            EVT_SCAN_COMPLETE,
            EVT_SCAN_FAILED,
            EVT_VIDEO_DESCRIPTION_COMPLETE,
            EVT_VIDEO_DESCRIPTION_FAILED,
            EVT_RESCAN_COMPLETE,
            EVT_RESCAN_FAILED,
        )
    except ImportError as e_rel:
        print(f"[DEBUG] Relative import failed, trying absolute: {e_rel}")
        from ai_providers import (
            AIProvider, OllamaProvider, OpenAIProvider, ClaudeProvider,
            get_available_providers, get_all_providers
        )
        from data_models import ImageDescription, ImageItem, ImageWorkspace, WORKSPACE_VERSION
        from workspace_manager import (
            get_default_workspaces_root, get_next_untitled_name,
            is_untitled_workspace, propose_workspace_name_from_url,
            bundle_exists, unused_bundle_name, bundle_path_for, existing_bundle_for_source,
        )
        from dialogs_wx import (
            DirectorySelectionDialog,
            ApiKeyDialog,
            ProcessingOptionsDialog,
            geocode_setting,
            ImageDetailDialog,
            VideoExtractionDialog,
            ExportHtmlGalleryDialog,
            RescanFolderDialog,
            EmbedDescriptionsDialog,
        )
        from workers_wx import (
            ProcessingWorker,
            BatchProcessingWorker,
            WorkflowProcessWorker,
            VideoProcessingWorker,
            VideoDescriptionWorker,
            HEICConversionWorker,
            DirectoryScanWorker,
            FolderRescanWorker,
            EVT_PROGRESS_UPDATE,
            EVT_PROCESSING_COMPLETE,
            EVT_PROCESSING_FAILED,
            EVT_WORKFLOW_COMPLETE,
            EVT_WORKFLOW_FAILED,
            EVT_CONVERSION_COMPLETE,
            EVT_CONVERSION_FAILED,
            EVT_FILES_DISCOVERED,
            EVT_SCAN_PROGRESS,
            EVT_SCAN_COMPLETE,
            EVT_SCAN_FAILED,
            EVT_VIDEO_DESCRIPTION_COMPLETE,
            EVT_VIDEO_DESCRIPTION_FAILED,
            EVT_RESCAN_COMPLETE,
            EVT_RESCAN_FAILED,
        )

# NOTE: A "provider capabilities" import block lived here until August 2026.
# It imported provider_configs/model_options from the legacy models/ tree,
# which was deleted in commit 16e089b, so it always fell through to lambda
# stubs. None of the five names it defined (supports_prompts,
# supports_custom_prompts, get_provider_capabilities,
# get_all_options_for_provider, get_default_value) had a single call site in
# this file, so the whole block was removed rather than repointed.
# Provider capabilities now live in idt_core.providers.registry — import
# capabilities_for() from there if this module ever needs them.


# Custom events for thread communication
DescriptionCompleteEvent, EVT_DESCRIPTION_COMPLETE = wx.lib.newevent.NewEvent()
ProcessingProgressEvent, EVT_PROCESSING_PROGRESS = wx.lib.newevent.NewEvent()
ProcessingErrorEvent, EVT_PROCESSING_ERROR = wx.lib.newevent.NewEvent()


# "claude-code" -> "Claude Code". idt_core imports the same way in dev and
# frozen builds, so no try/except fallback is needed.
from idt_core.providers.registry import display_name as _display_provider  # noqa: E402
# "claude-haiku-5-5" -> "Claude Haiku 5.5" wherever a model is shown or spoken.
# Exports keep the ID: they're data, and the viewer reads them back.
from idt_core.providers.catalog import model_display_name as _display_model  # noqa: E402


def _format_chat_name(provider: str, model: str, dt=None) -> str:
    """Return a display name for a new chat session.

    Format: 'Chat - <Provider> <Model> - M/D/YYYY H:MMP'
    Follows the project date/time standard (no leading zeros, A/P suffix).
    """
    if dt is None:
        from datetime import datetime as _dt
        dt = _dt.now()
    hour = dt.hour % 12 or 12
    ampm = "A" if dt.hour < 12 else "P"
    date_str = f"{dt.month}/{dt.day}/{dt.year} {hour}:{dt.minute:02d}{ampm}"
    return f"Chat - {_display_provider(provider)} {model} - {date_str}"


def _added_text_head(added: str) -> str:
    """The start of text the editor added for display, up to its first line
    of substance: "\\n\\n---\\nProvider: Claude" for a details block, "Video
    Metadata" for a video's details. Found in the editor without the whole,
    it means the added text was edited (#484 review). A description may
    contain a "---" of its own, so the rule alone isn't enough.
    """
    lines = added.split("\n")
    for i, line in enumerate(lines):
        if line.strip() and line.strip() != "---":
            return "\n".join(lines[:i + 1])
    return added


def open_with_default_app(path: Path) -> None:
    """Open a file in whatever application the OS associates with it.

    Raises when the OS cannot open it: OSError on Windows (e.g. no app is
    associated with the file type), CalledProcessError from macOS `open`.
    """
    if sys.platform == 'win32':
        os.startfile(str(path))
    elif sys.platform == 'darwin':
        subprocess.run(['open', str(path)], check=True, capture_output=True)
    else:
        subprocess.Popen(['xdg-open', str(path)])


def format_image_metadata(metadata: dict) -> list:
    """Format image metadata (GPS, EXIF) for display

    Args:
        metadata: Dictionary containing datetime, location, camera, technical sections

    Returns:
        List of formatted metadata strings to display
    """
    if not metadata:
        return []

    lines = []

    # EXIF context injected into the AI prompt (idt_core path)
    if metadata.get('prompt_context'):
        lines.append(f"AI context: {metadata['prompt_context']}")

    # DateTime information
    if 'datetime_str' in metadata and metadata['datetime_str']:
        lines.append(f"Captured: {metadata['datetime_str']}")
    elif 'datetime' in metadata and metadata['datetime']:
        # Fallback to ISO format if formatted version not available
        lines.append(f"Date: {metadata['datetime']}")

    # GPS/Location information
    if 'location' in metadata and metadata['location']:
        loc_info = metadata['location']

        # Show city/state first if available (like command line version)
        city = loc_info.get('city') or loc_info.get('town')
        state = loc_info.get('state')
        country = loc_info.get('country')

        if city and state:
            lines.append(f"Location: {city}, {state}")
        elif city and country:
            lines.append(f"Location: {city}, {country}")
        elif state:
            lines.append(f"Location: {state}")
        elif country:
            lines.append(f"Location: {country}")

        # Show GPS coordinates after location name
        if 'latitude' in loc_info and 'longitude' in loc_info:
            lat = loc_info['latitude']
            lon = loc_info['longitude']
            lines.append(f"GPS: {lat:.6f}, {lon:.6f}")

    # Camera information
    if 'camera' in metadata and metadata['camera']:
        cam_info = metadata['camera']
        if 'Make' in cam_info and 'Model' in cam_info:
            lines.append(f"Camera: {cam_info['Make']} {cam_info['Model']}")
        elif 'Model' in cam_info:
            lines.append(f"Camera: {cam_info['Model']}")

    return lines


# =====================================================================
# macOS VoiceOver fix: DataViewTreeCtrl-backed image list
# =====================================================================
#
# wx.TreeCtrl on macOS does not post the NSAccessibility selection-change
# notifications that VoiceOver monitors, so arrow-key navigation is silent.
#
# wx.dataview.DataViewTreeCtrl wraps NSOutlineView natively with a
# complete Cocoa data-source / delegate that fires all required
# NSAccessibility events.  VoiceOver announces each item correctly.
#
# _DataViewTreeCtrlAdapter wraps DataViewTreeCtrl with the wx.TreeCtrl
# API used by ImageDescriberFrame. Only instantiated on macOS;
# Windows keeps the native wx.TreeCtrl unchanged.
# =====================================================================

if _wx_dv is not None:

    class _DVRootItem:
        """Sentinel for the implicit root of DataViewTreeCtrl.

        DataViewTreeCtrl uses NullDataViewItem (IsOk==False) as the implicit
        root.  This sentinel has IsOk()==True so that existing code such as
        ``if root.IsOk(): child, cookie = self.image_list.GetFirstChild(root)``
        keeps working without modification.
        """
        def IsOk(self) -> bool:
            return True
        def __eq__(self, other) -> bool:
            return isinstance(other, _DVRootItem)
        def __ne__(self, other) -> bool:
            return not isinstance(other, _DVRootItem)
        def __hash__(self) -> int:
            return hash("_DVRootItem")

    class _DataViewTreeCtrlAdapter(_wx_dv.DataViewTreeCtrl):
        """macOS tree control: DataViewTreeCtrl with a wx.TreeCtrl-compatible API.

        wx.dataview.DataViewTreeCtrl is backed by NSOutlineView and its Cocoa
        delegate posts NSAccessibilitySelectedRowsChangedNotification on every
        selection change — which is exactly what VoiceOver monitors to announce
        the focused item.  wx.TreeCtrl on macOS lacks this Cocoa delegate and
        is therefore silent to VoiceOver.

        Two item-creation methods are exposed:

        * AppendItem(parent, text)     — expandable container node.
          Use for folder nodes and video items that may gain children.
        * AppendLeafItem(parent, text) — leaf node (never has children).
          Use for regular images and extracted frames so that NSOutlineView
          does not display spurious expand triangles.
        """

        _ROOT = _DVRootItem()   # class-level singleton root sentinel

        def __init__(self, parent, name: str = "Images in workspace"):
            # DataViewTreeCtrl does not accept a 'name' keyword argument;
            # pass positional args only and set the accessible name via SetName.
            super().__init__(
                parent,
                wx.ID_ANY,
                wx.DefaultPosition,
                wx.DefaultSize,
                _wx_dv.DV_NO_HEADER | _wx_dv.DV_SINGLE | wx.NO_BORDER,
            )
            self.SetName(name)
            self._data: dict = {}           # DataViewItem → Python data (str | None)
            self._root_created: bool = False

        # ---- internal helpers ------------------------------------------------

        def _dv_item(self, item):
            """Convert _DVRootItem sentinel → NullDataViewItem for DV API calls."""
            if isinstance(item, _DVRootItem):
                return _wx_dv.NullDataViewItem
            return item

        def _sibling_at_offset(self, item, offset: int):
            """Return the sibling of item at (current_index + offset).

            Returns NullDataViewItem when no such sibling exists.
            Uses GetItemParent + GetNthChild because DataViewTreeCtrl does not
            expose GetPrevSibling(DataViewItem) / GetNextSibling(DataViewItem)
            — those names on wx.Window navigate the wxWidgets window tree.
            """
            parent = self.GetItemParent(item)
            dv_parent = self._dv_item(parent)
            count = self.GetChildCount(dv_parent)
            for i in range(count):
                child = self.GetNthChild(dv_parent, i)
                if child == item:
                    idx = i + offset
                    if 0 <= idx < count:
                        return self.GetNthChild(dv_parent, idx)
                    return _wx_dv.NullDataViewItem
            return _wx_dv.NullDataViewItem

        # ---- root API --------------------------------------------------------

        def AddRoot(self, label: str) -> "_DVRootItem":
            """Mark root as initialised; actual root is NullDataViewItem in DV."""
            self._root_created = True
            return self._ROOT

        def GetRootItem(self):
            """Return the root sentinel (IsOk True) after AddRoot has been called."""
            return self._ROOT if self._root_created else _wx_dv.NullDataViewItem

        # ---- item creation ---------------------------------------------------

        def AppendItem(self, parent, text: str) -> _wx_dv.DataViewItem:
            """Append an expandable container node (folder nodes, video items).

            Calls DataViewTreeCtrl.AppendContainer so that NSOutlineView can
            display expand/collapse indicators when children are present.
            For leaf items (images, frames) call AppendLeafItem instead.
            """
            item = super().AppendContainer(self._dv_item(parent), text)
            self._data[item] = None
            return item

        def AppendLeafItem(self, parent, text: str) -> _wx_dv.DataViewItem:
            """Append a leaf node (regular images, extracted frames).

            Calls DataViewTreeCtrl.AppendItem so NSOutlineView omits the
            expand indicator for items that will never have children.
            """
            item = super().AppendItem(self._dv_item(parent), text)
            self._data[item] = None
            return item

        def SetItemData(self, item, data) -> None:
            if not isinstance(item, _DVRootItem):
                self._data[item] = data

        def GetItemData(self, item):
            if isinstance(item, _DVRootItem):
                return None
            return self._data.get(item)

        def GetItemText(self, item) -> str:
            if isinstance(item, _DVRootItem):
                return ""
            return super().GetItemText(item)

        # ---- deletion --------------------------------------------------------

        def Delete(self, item) -> None:
            self._data.pop(item, None)
            self.DeleteItem(item)

        def DeleteAllItems(self) -> None:
            self._data.clear()
            super().DeleteAllItems()
            self._root_created = False

        # ---- selection -------------------------------------------------------

        def SelectItem(self, item) -> None:
            if item.IsOk() and not isinstance(item, _DVRootItem):
                self.Select(item)

        def GetSelection(self) -> _wx_dv.DataViewItem:
            return super().GetSelection()

        def EnsureVisible(self, item) -> None:
            """DataViewCtrl scrolls to selection automatically; no-op."""
            pass

        # ---- visible-item navigation -----------------------------------------

        def GetFirstVisibleItem(self) -> _wx_dv.DataViewItem:
            if self.GetChildCount(_wx_dv.NullDataViewItem) > 0:
                return self.GetNthChild(_wx_dv.NullDataViewItem, 0)
            return _wx_dv.NullDataViewItem

        def GetPrevVisible(self, item) -> _wx_dv.DataViewItem:
            if isinstance(item, _DVRootItem):
                return _wx_dv.NullDataViewItem
            prev = self._sibling_at_offset(item, -1)
            if prev.IsOk():
                while self.IsExpanded(prev) and self.GetChildCount(prev) > 0:
                    prev = self.GetNthChild(prev, self.GetChildCount(prev) - 1)
                return prev
            parent = self.GetItemParent(item)
            return parent if parent.IsOk() else _wx_dv.NullDataViewItem

        def GetNextVisible(self, item) -> _wx_dv.DataViewItem:
            if isinstance(item, _DVRootItem):
                return self.GetFirstVisibleItem()
            if self.IsExpanded(item) and self.GetChildCount(item) > 0:
                return self.GetNthChild(item, 0)
            next_sib = self._sibling_at_offset(item, +1)
            if next_sib.IsOk():
                return next_sib
            parent = self.GetItemParent(item)
            while parent.IsOk():
                ns = self._sibling_at_offset(parent, +1)
                if ns.IsOk():
                    return ns
                parent = self.GetItemParent(parent)
            return _wx_dv.NullDataViewItem

        # ---- child iteration (wx.TreeCtrl cookie-based API) ------------------

        def GetFirstChild(self, parent) -> tuple:
            """Return (first_child_item, cookie).  cookie is the child index int."""
            dv_parent = self._dv_item(parent)
            if self.GetChildCount(dv_parent) > 0:
                return self.GetNthChild(dv_parent, 0), 0
            return _wx_dv.NullDataViewItem, -1

        def GetNextChild(self, parent, cookie: int) -> tuple:
            """Return (next_child_item, cookie).  cookie is the child index int."""
            dv_parent = self._dv_item(parent)
            next_idx = cookie + 1
            if next_idx < self.GetChildCount(dv_parent):
                return self.GetNthChild(dv_parent, next_idx), next_idx
            return _wx_dv.NullDataViewItem, -1

        def ItemHasChildren(self, item) -> bool:
            return self.GetChildCount(self._dv_item(item)) > 0

        # ---- expand / collapse -----------------------------------------------

        def IsExpanded(self, item) -> bool:
            if isinstance(item, _DVRootItem):
                return True
            return super().IsExpanded(item)

        def Expand(self, item) -> None:
            if not isinstance(item, _DVRootItem):
                super().Expand(item)


#: The Descriptions list's one entry for a picture with no descriptions (#423).
NO_DESCRIPTIONS_ENTRY = "No descriptions yet"

#: The name prompt when saving a new workspace (#426).
WORKSPACE_NAME_PROMPT = "Workspace name (it is saved as a folder ending in .idtw):"


class ImageDescriberFrame(wx.Frame, ModifiedStateMixin):
    """Main application window for ImageDescriber"""

    # The workspace in memory and the bundle it saves to travel together. Assigning a
    # different workspace forgets the old bundle path, wherever that happens: Load
    # Directory, a new workspace, a paste or a chat that starts one. Before, ten places
    # replaced the workspace and only two cleared the path, so after Load Directory over an
    # open workspace the next save wrote the new, undescribed pictures into the old bundle
    # and erased its descriptions without asking (4.9.2 acceptance review). Code that opens
    # a bundle sets workspace_file right after assigning the workspace, as it always has.
    @property
    def workspace(self):
        return self.__dict__.get("_workspace")

    @workspace.setter
    def workspace(self, value):
        if value is not self.__dict__.get("_workspace") and self.__dict__.get("workspace_file"):
            self.__dict__["workspace_file"] = None
            try:
                self.update_window_title("ImageDescriber", "Untitled")
            except Exception:                                       # noqa: BLE001
                pass   # during construction, before the title machinery exists
        self.__dict__["_workspace"] = value

    def __init__(self):
        wx.Frame.__init__(
            self,
            None,
            title="ImageDescriber - AI-Powered Image Description",
            size=(1400, 900)
        )
        ModifiedStateMixin.__init__(self)

        # Application state - start with no workspace (old behavior)
        # Workspace will be created when user loads directory, opens file, or explicitly creates new
        self.workspace = None
        self.workspace_file = None
        self.current_directory = None
        self.processing_thread = None
        self.current_image_item = None
        self.current_filter = "all"  # View filter: all, described, undescribed
        self.search_filter_text = ""  # Text search filter for image list
        self.show_image_previews = True  # View option: show/hide image preview panel
        self.preview_source_image = None  # PIL image used to regenerate scaled preview on resize
        self.preview_placeholder_text = ""  # Message shown when no preview image is available
        self.processing_items = {}  # Track items being processed: {file_path: {provider, model}}
        self.batch_progress = None  # Track batch processing: {current: N, total: M, file_path: "..."}
        # Suppress main-frame list rebuilds while a batch is running; do one full
        # rebuild when the batch ends (natural completion or user stop). This keeps
        # the UI fully responsive on large collections (1000+ images).
        self._batch_active = False
        # Writes each described image to the open bundle as it finishes, so a
        # crash mid-batch loses at most the images still in flight.
        self._checkpointer = BundleCheckpointWriter()
        # file_path -> snapshot number of its last checkpoint (see _recheckpoint_since)
        self._changed_seq = {}
        # Run lifecycle (see _begin_run): cancel event while a run is extracting
        # or saving before describing, and the worker Stop left finishing its
        # last image.
        self._run_cancel: Optional[threading.Event] = None
        self._stopping_worker = None
        # Set just before on_close destroys the window; see _record_video.
        self._window_closing = False
        # What the run being prepared changed, so a failed start can undo
        # exactly that (see _abort_run).
        self._preparing_queue = None
        self._preparing_state = None
        # True while _save_bundle_with_progress pumps events, and the batch
        # completions that arrived meanwhile (see on_workflow_complete).
        self._progress_pump_depth = 0
        self._focus_before_progress = None     # see _report_save_error
        self._deferred_completions = []
        # Failed images and videos in the current batch (see on_worker_failed
        # and _extract_then_launch); reset by _reset_batch_failures.
        self._reset_batch_failures()
        # Guard against EVT_TREE_SEL_CHANGED firing during programmatic SelectItem() calls
        # inside refresh_image_list().  wx.TreeCtrl.SelectItem() fires the event unlike
        # wx.ListBox.SetSelection() which does not - so without this flag every list
        # rebuild would synchronously load a preview image on the main thread.
        self._refreshing_list = False
        # Per-batch token usage accumulation (reset each time a new batch starts)
        self._token_records = []   # list of {input, output, total, name} dicts
        self._cost_meter = CostMeter()   # the batch's running cost
        # Batch settings shown in the progress dialog Job Settings section
        self._batch_provider = ''
        self._batch_model = ''
        self._batch_prompt = ''

        # Phase 3: Batch processing management
        self.batch_worker: Optional[BatchProcessingWorker] = None  # Store worker reference
        self.video_worker = None  # Store VideoProcessingWorker reference to prevent GC
        self.video_desc_worker = None  # Store VideoDescriptionWorker reference
        self.download_worker = None  # Store DownloadProcessingWorker reference to prevent GC
        # "Save changes?" is open because the app is closing (_defer_download_event).
        self._asking_to_close = False
        self.scan_worker: Optional[DirectoryScanWorker] = None  # Store DirectoryScanWorker reference for async file loading
        self.followup_worker = None  # Store ProcessingWorker reference for follow-up questions
        self.batch_progress_dialog: Optional[BatchProgressDialog] = None  # Progress dialog
        self.batch_start_time: Optional[float] = None  # For avg time calculation
        self.batch_processing_times: List[float] = []  # Track times per image
        self.last_completed_image: Optional[str] = None  # Last image described (for progress dialog)
        self.last_completed_description: Optional[str] = None  # Last description (for progress dialog)



        # AI Model caching (for faster dialog loading)
        self.cached_ollama_models = None  # Will be populated on first use or manual refresh

        # Supported image extensions
        self.image_extensions = {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.heic'}
        self.video_extensions = {'.mp4', '.mov', '.avi', '.mkv', '.wmv', '.flv', '.webm', '.m4v', '.mpg', '.mpeg', '.3gp', '.3g2', '.mts', '.m2ts'}

        # Maps subfolder_key string -> absolute directory path for Refresh Folder feature
        # Populated during refresh_image_list(); keyed by the subfolder string used in the tree
        self._folder_abs_paths: dict = {}

        # Configuration
        self.load_config()

        # Setup UI
        self.init_ui()
        self.create_menu_bar()
        self.create_status_bar()

        # Publish every control's wx name to VoiceOver. One call covers the
        # window because the names are already there in the `name=` arguments;
        # what was missing is that nothing carried them to NSAccessibility.
        # No-op off macOS, where SetName is already read.
        apply_accessible_names(self)

        # And take back any Command chord wx gave a button because its
        # label carries a "&" mnemonic. Those beat the menu bar on
        # macOS; in IDT Chat one of them had taken Cmd+A from Select All.
        clear_command_key_equivalents(self)

        # Set initial focus to image list for keyboard navigation
        wx.CallAfter(self.image_list.SetFocus)
        # TODO: Tab order needs different approach (controls in different panels)

        # Bind events
        self.Bind(wx.EVT_CLOSE, self.on_close)
        self.Bind(EVT_DESCRIPTION_COMPLETE, self.on_description_complete)
        self.Bind(EVT_PROCESSING_PROGRESS, self.on_processing_progress)
        self.Bind(EVT_PROCESSING_ERROR, self.on_processing_error)

        # Bind worker events if available
        if EVT_PROGRESS_UPDATE:
            self.Bind(EVT_PROGRESS_UPDATE, self.on_worker_progress)
        if EVT_PROCESSING_COMPLETE:
            self.Bind(EVT_PROCESSING_COMPLETE, self.on_worker_complete)
        if EVT_PROCESSING_FAILED:
            self.Bind(EVT_PROCESSING_FAILED, self.on_worker_failed)
        if EVT_WORKFLOW_COMPLETE:
            self.Bind(EVT_WORKFLOW_COMPLETE, self.on_workflow_complete)
        if EVT_WORKFLOW_FAILED:
            self.Bind(EVT_WORKFLOW_FAILED, self.on_workflow_failed)
        if EVT_CONVERSION_COMPLETE:
            self.Bind(EVT_CONVERSION_COMPLETE, self.on_conversion_complete)
        if EVT_CONVERSION_FAILED:
            self.Bind(EVT_CONVERSION_FAILED, self.on_conversion_failed)
        if EVT_FILES_DISCOVERED:
            self.Bind(EVT_FILES_DISCOVERED, self.on_files_discovered)
        if EVT_SCAN_PROGRESS:
            self.Bind(EVT_SCAN_PROGRESS, self.on_scan_progress)
        if EVT_SCAN_COMPLETE:
            self.Bind(EVT_SCAN_COMPLETE, self.on_scan_complete)
        if EVT_SCAN_FAILED:
            self.Bind(EVT_SCAN_FAILED, self.on_scan_failed)

        # Folder rescan events
        if EVT_RESCAN_COMPLETE:
            self.Bind(EVT_RESCAN_COMPLETE, self.on_rescan_complete)
        if EVT_RESCAN_FAILED:
            self.Bind(EVT_RESCAN_FAILED, self.on_rescan_failed)

        # Video description events
        if EVT_VIDEO_DESCRIPTION_COMPLETE:
            self.Bind(EVT_VIDEO_DESCRIPTION_COMPLETE, self.on_video_description_complete)
        if EVT_VIDEO_DESCRIPTION_FAILED:
            self.Bind(EVT_VIDEO_DESCRIPTION_FAILED, self.on_video_description_failed)

        # Bind keyboard events for single-key shortcuts (matching Qt6 behavior)
        self.Bind(wx.EVT_CHAR_HOOK, self.on_key_press)

        # Update window title (no document name since no workspace yet)
        self.update_window_title("ImageDescriber", "")

        # Note: No initial workspace to save - user will create/open one

        # Log startup banner
        if log_build_banner:
            try:
                log_build_banner()
            except Exception:
                pass

        # Cache AI models on startup for faster dialog opening
        wx.CallAfter(self.refresh_ai_models_silent)

        # Silent update check. Delayed rather than CallAfter so it never competes
        # with the window actually appearing, and so a modal raised from it has a
        # shown frame to parent to.
        wx.CallLater(3000, self._auto_check_updates)

    # Note: update_window_title() is now provided by ModifiedStateMixin
    # It automatically handles the modified state indicator (*)
    # TODO: Implement proper tab order - requires controls to be siblings or NavigationEnabled

    def update_window_title(self, app_name="ImageDescriber", document_name=""):
        """Override to show processing status in title bar"""
        # Call parent for basic title formatting
        super().update_window_title(app_name, document_name)

        # Add processing status if items are being processed
        if self.processing_items:
            num_processing = len(self.processing_items)
            current_title = self.GetTitle()
            if num_processing == 1:
                self.SetTitle(f"{current_title} - Processing...")
            else:
                self.SetTitle(f"{current_title} - Processing {num_processing} items...")

    def load_config(self):
        """Load application configuration.

        Uses config_loader (not wx_common.find_config_file) so the user-written
        config in AppData is found before the bundled read-only template in
        _MEIPASS/scripts/.  wx_common.find_config_file returns _MEIPASS/scripts/
        first in onefile frozen builds - that copy has no API keys, so any key
        saved via Configure Settings was previously being silently ignored.
        """
        try:
            from idt_core.config_loader import load_json_config
            self.config, self.config_file, _ = load_json_config('image_describer_config.json')
        except Exception as e:
            print(f"Warning: Could not load config: {e}")
            self.config = {
                'default_provider': 'ollama',
                'default_model': DEFAULT_OLLAMA_MODEL,
                'default_prompt_style': 'narrative'
            }
            self.config_file = None

    def _persist_processing_options(self, options: dict) -> None:
        """Merge key processing options back into self.config so they stick for the session."""
        if 'geocode_enabled' in options:
            self.config['geocode_enabled'] = options['geocode_enabled']
        if 'copy_originals' in options:
            self.config['copy_originals'] = options['copy_originals']

    def get_api_key_for_provider(self, provider: str) -> str:
        """Get API key for a specific provider.

        The shared resolver comes first (env -> OS credential store -> config
        -> legacy files). Reading only ``self.config`` used to be enough, but
        Configure Settings now writes keys to the credential store and deletes
        the plaintext copy from the config file — so a user who had just saved
        a key was told by Generate Video Description that no key was set, and
        pointed back at the very screen where they set it.
        """
        try:
            from idt_core.keys import resolve_api_key
            shared = resolve_api_key(provider)
            if shared:
                return shared
        except Exception:
            pass    # fall through to the config-file lookups below

        api_keys = self.config.get('api_keys', {})
        # Try case-insensitive lookup
        for key in [provider, provider.capitalize(), provider.upper(), provider.lower()]:
            if key in api_keys and api_keys[key]:
                return api_keys[key]
        # Check for openai/OpenAI/OPENAI
        if provider.lower() == 'openai':
            for key in ['OpenAI', 'openai', 'OPENAI']:
                if key in api_keys and api_keys[key]:
                    return api_keys[key]
        # Check for claude/Claude/CLAUDE
        elif provider.lower() == 'claude':
            for key in ['Claude', 'claude', 'CLAUDE', 'Anthropic', 'anthropic']:
                if key in api_keys and api_keys[key]:
                    return api_keys[key]
        return None

    def get_video_metadata(self, video_path: str) -> Optional[dict]:
        """Extract metadata from video file using cv2.

        Returns dict with {fps, duration, total_frames} or None if extraction fails.
        """
        try:
            import cv2
            cap = cv2.VideoCapture(video_path)
            if not cap.isOpened():
                return None

            fps = cap.get(cv2.CAP_PROP_FPS)
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            duration = total_frames / fps if fps > 0 else 0

            cap.release()

            return {
                'fps': fps,
                'duration': duration,
                'total_frames': total_frames
            }
        except Exception:
            # Silently handle missing cv2, corrupted videos, network issues
            return None

    def _derived_dir(self, sub: str = "") -> Path:
        """Return a writable directory for derived files (frames, downloads) inside the bundle."""
        if self.workspace_file:
            base = Path(self.workspace_file) / "derived"
        else:
            # No bundle saved yet: fall back to a scratch area under the workspace
            # root (~/Documents/idt), NEVER ~/Downloads. Callers that write derived
            # files should call _ensure_saved_bundle() first so this rarely triggers.
            base = get_default_workspaces_root() / "_scratch" / "derived"
        result = base / sub if sub else base
        result.mkdir(parents=True, exist_ok=True)
        return result

    def get_workspace_directory(self) -> Path:
        """Return the root directory of the current workspace bundle.

        VideoProcessingWorker calls this to determine where to write extracted
        frames so they land inside the bundle, not in the source directory.
        """
        if self.workspace_file:
            return Path(self.workspace_file)
        # No bundle saved: scratch under the workspace root (~/Documents/idt),
        # never ~/Downloads. Extraction callers ensure a bundle first.
        return get_default_workspaces_root() / "_scratch"

    def _frames_dir_for_video(self, video_path: str) -> Path:
        """The folder one video's extracted frames go in. Main thread only.

        Unique per video, laid out by idt_core.workspace.frames_relpath exactly
        as the CLI does. It used to be derived/frames/<name>, so two videos
        with the same name in different folders (IMG_0001.MOV from two months)
        shared one folder: extracting the second cleared it, so the first's
        frames vanished ("file not found") or were overwritten with the second
        video's pictures and described as the first's.

        A short hash is added when the folder would still be shared: another
        video in this workspace with the same name and subfolder (compared
        case-insensitively, like the file systems they live on), or a folder
        already claimed by a different video. The folder is claimed here.
        """
        derived, plans = self._plan_frames_dirs([video_path])
        return _claim_frames_dir_for(derived, video_path, *plans[video_path])

    def _plan_frames_dirs(self, video_paths: list) -> tuple:
        """What choosing each video's frames folder needs from the workspace.
        Main thread only; touches no source file.

        Returns (derived dir, {video path: (subfolder, collides)}), to hand to
        _claim_frames_dir_for, which does the file work and may run on a worker
        thread. That work used to run here for every video before a batch's
        progress window appeared: it opens each source video to fingerprint
        it, and on a macOS network share (smbfs) each open costs tens of
        milliseconds, so 1,340 videos froze the window for almost two minutes
        (issue #342). One pass over the workspace finds the collisions; this
        was a scan of every item per video.
        """
        derived = self._derived_dir()
        fold = os.path.normcase if sys.platform != "darwin" else str.lower
        items = self.workspace.items if self.workspace else {}

        def key(path, sub):
            return (fold(Path(path).stem), fold(sub or ""))

        counts = Counter(
            key(p, getattr(i, 'subfolder', None))
            for p, i in items.items() if i.item_type == "video")
        plans = {}
        for vp in video_paths:
            item = items.get(str(vp))
            sub = getattr(item, 'subfolder', None) or None
            # Videos other than this one with the same name and subfolder.
            others = counts[key(vp, sub)] - (
                1 if item is not None and item.item_type == "video" else 0)
            plans[vp] = (sub, others > 0)
        return derived, plans

    def _frame_subfolder(self, frames_dir: Path) -> Optional[str]:
        """Sidecar subfolder for frames in `frames_dir` (e.g. frames/jan/IMG_0001).

        Frames from different videos often share file names (IMG_0001_0.00s.jpg);
        without a subfolder their sidecars collided at the bundle's top level.
        """
        try:
            # Forward slashes, as frames_relpath (and so the CLI) writes it.
            return Path(frames_dir).relative_to(self._derived_dir()).as_posix()
        except ValueError:
            return None

    def _extract_video_frames_sync(self, video_path: str, extraction_config: dict,
                                   cancel: Optional[threading.Event] = None,
                                   frames_dir: Optional[Path] = None) -> tuple:
        """Extract frames from video synchronously (for auto-extraction in Process All).

        Args:
            video_path: Path to video file
            extraction_config: Dict with extraction settings
            cancel: Set by Stop. Checked before each frame; raises
                ExtractionCancelled so a half-extracted video is never recorded
                as done (it is extracted again on the next run).
            frames_dir: Output folder, already claimed: by _claim_frames_dir_for
                on the extraction thread in a batch. Falls back to
                derived/frames/<name>.

        Returns:
            tuple: (list of extracted frame paths, video metadata dict)
        """
        try:
            import cv2
        except ImportError:
            raise Exception("OpenCV (cv2) not available. Please install opencv-python.")

        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            raise Exception(f"Could not open video file: {video_path}")

        # Get video properties
        fps = cap.get(cv2.CAP_PROP_FPS)
        if fps <= 0:
            # MPEG and some AVI containers report fps=0; fall back so
            # downstream arithmetic doesn't divide by zero or produce a
            # zero-frame range.
            print("Warning: Video FPS not detected (reported 0); using 1.0 fps fallback")
            fps = 1.0
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        duration = frame_count / fps

        video_metadata = {
            'fps': fps,
            'total_frames': frame_count,
            'duration': duration
        }

        # Create output directory in workspace (NOT in source directory)
        video_path_obj = Path(video_path)
        video_dir = (Path(frames_dir) if frames_dir is not None
                     else self._derived_dir("frames") / video_path_obj.stem)
        video_dir.mkdir(parents=True, exist_ok=True)

        # Clear any files from a previous extraction run so stale frames
        # (e.g. from a different mode or a previous failed run) can never
        # co-mingle with the current output.  Only jpg files are removed;
        # the directory itself is preserved.
        for _old in list(video_dir.glob("*.jpg")):
            try:
                _old.unlink()
            except OSError:
                pass

        # Extract GPS/date metadata from the source video via ffprobe (if available).
        # If ffprobe is absent or the video has no tags, this is a safe no-op and
        # frame extraction continues exactly as before.
        video_source_metadata = None
        if VideoMetadataExtractor is not None:
            try:
                _vme = VideoMetadataExtractor()
                if _vme.ffprobe_available:
                    video_source_metadata = _vme.extract_metadata(video_path_obj)
                    if video_source_metadata:
                        logger.debug(f"Video metadata: GPS={('gps' in video_source_metadata)}, Date={('datetime' in video_source_metadata)}")
                    else:
                        logger.debug("No GPS/date metadata in video")
                else:
                    logger.debug("ffprobe unavailable; video frames will have no GPS EXIF")
            except Exception as _e:
                logger.debug(f"Video metadata extraction failed (non-fatal): {_e}")

        extraction_mode = extraction_config.get("extraction_mode", "time_interval")
        logger.debug(f"Extracting {Path(video_path).name}: mode={extraction_mode}, duration={duration:.1f}s, fps={fps:.2f}")

        try:
            if extraction_mode == "scene_change":
                extracted_paths = self._extract_by_scene_detection(cap, fps, video_dir, extraction_config, video_path_obj, video_source_metadata, cancel)
            else:
                extracted_paths = self._extract_by_time_interval(cap, fps, video_dir, extraction_config, video_path_obj, video_source_metadata, cancel)
        finally:
            cap.release()
        return extracted_paths, video_metadata

    def _extract_by_time_interval(self, cap, fps: float, video_dir: Path, extraction_config: dict, video_path_obj: Path, video_source_metadata: dict = None, cancel: Optional[threading.Event] = None) -> list:
        """Extract frames at time intervals"""
        import cv2

        interval_seconds = extraction_config.get("time_interval_seconds", 5)
        start_time = extraction_config.get("start_time_seconds", 0)
        end_time = extraction_config.get("end_time_seconds")

        total_frames_in_video = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        frame_interval = max(1, int(fps * interval_seconds))  # Minimum 1 frame
        start_frame = int(fps * start_time)

        # Calculate end point (either user-specified or video end)
        if end_time:
            end_frame = int(fps * end_time)
        else:
            end_frame = total_frames_in_video

        logger.debug(f"Extracting frames: interval={interval_seconds}s, frames {start_frame}-{end_frame}")
        extracted_paths = []
        frame_num = start_frame
        extract_count = 0

        while frame_num < end_frame:
            if cancel is not None and cancel.is_set():
                raise ExtractionCancelled(video_path_obj.name)
            cap.set(cv2.CAP_PROP_POS_FRAMES, frame_num)
            ret, frame = cap.read()
            if not ret:
                break

            # Name frames by their timestamp in the video (e.g. Caddyshack_490.00s.jpg)
            # so the filename tells you how many seconds in the frame was taken —
            # matches the "Extract Video Frames" worker path.
            frame_time = frame_num / fps if fps > 0 else 0.0
            frame_filename = f"{video_path_obj.stem}_{frame_time:.2f}s.jpg"
            frame_path = video_dir / frame_filename
            write_frame(frame_path, frame)
            if video_source_metadata and ExifEmbedder is not None:
                try:
                    ExifEmbedder().embed_metadata(
                        frame_path, video_source_metadata,
                        frame_time=frame_time,
                        source_video_path=video_path_obj
                    )
                except Exception:
                    pass
            extracted_paths.append(str(frame_path))
            extract_count += 1
            frame_num += frame_interval

        return extracted_paths

    def _extract_by_scene_detection(self, cap, fps: float, video_dir: Path, extraction_config: dict, video_path_obj: Path, video_source_metadata: dict = None, cancel: Optional[threading.Event] = None) -> list:
        """Extract frames based on scene changes"""
        import cv2
        import numpy as np

        threshold = extraction_config.get("scene_change_threshold", 30.0)  # 0-100 scale
        min_duration = extraction_config.get("min_scene_duration_seconds", 1.0)
        # Empty in Configure saves None, which means no limit. It used to be
        # read as `or 50`, so "no limit" stopped at 50 frames (#437).
        max_frames = extraction_config.get("max_frames_per_video")

        print(f"Scene detection: threshold={threshold:.1f}%, min_duration={min_duration}s, "
              f"max_frames={max_frames or 'no limit'}")

        extracted_paths = []
        prev_frame = None
        last_extract_frame = -1
        # Guard: fps=1.0 fallback means min_frame_gap could be 1 actual frame;
        # force >= 1 so we never compare two identical frames.
        min_frame_gap = max(1, int(fps * min_duration)) if fps > 0 else 1
        frame_num = 0
        extract_count = 0

        while True:
            if cancel is not None and cancel.is_set():
                raise ExtractionCancelled(video_path_obj.name)
            ret, frame = cap.read()
            if not ret:
                break

            if max_frames and extract_count >= max_frames:
                print(f"Scene detection: reached max_frames cap ({max_frames})")
                break

            if prev_frame is not None:
                gray_current = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                gray_prev = cv2.cvtColor(prev_frame, cv2.COLOR_BGR2GRAY)
                diff = cv2.absdiff(gray_current, gray_prev)
                # Percentage of changed pixels — matches the 0-100 threshold scale
                change_score = (np.sum(diff > 30) / diff.size) * 100

                if (change_score > threshold and
                    frame_num - last_extract_frame >= min_frame_gap):

                    # Save frame, tagging the filename with its timestamp so you
                    # know how far into the video each scene change occurred.
                    frame_time = frame_num / fps if fps > 0 else 0.0
                    frame_filename = f"{video_path_obj.stem}_scene_{extract_count:04d}_{frame_time:.2f}s.jpg"
                    frame_path = video_dir / frame_filename
                    write_frame(frame_path, frame)
                    # Embed video GPS/date into frame EXIF if metadata is available
                    if video_source_metadata and ExifEmbedder is not None:
                        try:
                            ExifEmbedder().embed_metadata(
                                frame_path, video_source_metadata,
                                frame_time=frame_time,
                                source_video_path=video_path_obj
                            )
                        except Exception as _ee:
                            print(f"EXIF embed failed for {frame_filename} (non-fatal): {_ee}")
                    extracted_paths.append(str(frame_path))

                    last_extract_frame = frame_num
                    extract_count += 1

            prev_frame = frame.copy()
            frame_num += 1

        return extracted_paths

    def init_ui(self):
        """Initialize the user interface with dual mode support"""
        self.current_mode = "editor" # 'editor' or 'viewer'

        # Main content container
        self.main_content_panel = wx.Panel(self)
        self.content_sizer = wx.BoxSizer(wx.VERTICAL)

        # --- EDITOR MODE UI ---
        self.editor_container = wx.Panel(self.main_content_panel)
        self.editor_container.SetCanFocus(False)
        editor_sizer = wx.BoxSizer(wx.VERTICAL)

        # Create splitter for resizable panels
        splitter = wx.SplitterWindow(self.editor_container, style=wx.SP_LIVE_UPDATE)
        splitter.SetCanFocus(False)  # Keep focus on child controls for tab navigation

        # Left panel - Image list
        left_panel = self.create_image_list_panel(splitter)

        # Right panel - Description editor
        right_panel = self.create_description_panel(splitter)

        # Set up splitter
        splitter.SplitVertically(left_panel, right_panel, 400)
        splitter.SetMinimumPaneSize(200)

        editor_sizer.Add(splitter, 1, wx.EXPAND | wx.ALL, 5)
        self.editor_container.SetSizer(editor_sizer)

        # --- VIEWER MODE UI ---
        self.viewer_container = wx.Panel(self.main_content_panel)
        self.viewer_container.SetCanFocus(False)
        viewer_sizer = wx.BoxSizer(wx.VERTICAL)

        if ViewerPanel:
            self.viewer_panel = ViewerPanel(self.viewer_container, main_window=self)
            viewer_sizer.Add(self.viewer_panel, 1, wx.EXPAND)
        else:
            self.viewer_panel = None
            viewer_sizer.Add(wx.StaticText(self.viewer_container, label="Viewer component missing or failed to load"), 0, wx.ALL, 20)

        self.viewer_container.SetSizer(viewer_sizer)

        # Add both to content sizer mechanism
        self.content_sizer.Add(self.editor_container, 1, wx.EXPAND)
        self.content_sizer.Add(self.viewer_container, 1, wx.EXPAND)

        # Default to editor mode (Viewer hidden)
        self.viewer_container.Hide()
        self.content_sizer.Layout()

        self.main_content_panel.SetSizer(self.content_sizer)

    def switch_mode(self, mode, data=None):
        """Switch between Editor and Viewer modes.
        :param mode: 'editor' or 'viewer'
        :param data: Optional data to load (Path for directory, or just use current workspace)
        """
        if mode == self.current_mode and data is None:
            # If checking same mode without new data, do nothing
            return

        self.current_mode = mode

        if mode == 'viewer':
            self.editor_container.Hide()
            self.viewer_container.Show()

            if self.viewer_panel:
                if isinstance(data, Path):
                    # Load specific directory
                    self.viewer_panel.load_from_directory(data)
                elif data is not None:
                     # Attempt to load whatever object was passed if applicable (e.g. Workspace)
                    self.viewer_panel.load_from_workspace(data)
                elif self.workspace:
                    # Default: load current workspace
                    self.viewer_panel.load_from_workspace(self.workspace)
                else:
                    # Just show empty viewer
                    pass

            # Update menu checkmarks (if we stored references)
            # (Menu items are referenced in bind lambda, but we didn't store them as attributes
            #  but we can iterate or just rely on radio behavior if UI updates correctly)

        else: # editor
            self.viewer_container.Hide()
            self.editor_container.Show()

        self.main_content_panel.Layout()
        self.SetStatusText("Viewer mode" if mode == 'viewer' else "Editor mode", 0)
        # Move focus into the view now showing (#419). Hiding the other view
        # left focus on a hidden control, so a screen reader said nothing and
        # the switch sounded as if it hadn't happened (it took effect at once;
        # Kelly heard nothing for over 30 seconds, 11/18/2026). After the menu
        # closes, or focus returns to where the menu was opened from.
        wx.CallAfter(self._focus_current_mode)

    def _focus_current_mode(self):
        """Put keyboard focus on the main list of the mode that's showing."""
        if self.current_mode == 'viewer':
            target = getattr(self.viewer_panel, 'desc_list', None)
        else:
            target = getattr(self, 'image_list', None)
        try:
            if target is not None and target.IsShownOnScreen():
                target.SetFocus()
        except RuntimeError:
            pass  # window already destroyed (closing)

    def create_image_list_panel(self, parent):
        """Create the left panel with image list"""
        panel = wx.Panel(parent)
        panel.SetCanFocus(False)  # Avoid panel stealing focus
        sizer = wx.BoxSizer(wx.VERTICAL)

        # Label - stored as instance var so refresh_image_list can update count
        self.image_list_label = wx.StaticText(panel, label="Images:")
        sizer.Add(self.image_list_label, 0, wx.ALL, 5)

        # Search/filter bar (hidden by default, toggled via View > Find Images or Ctrl+F)
        self.search_panel = wx.Panel(panel)
        search_sizer = wx.BoxSizer(wx.HORIZONTAL)
        find_label = wx.StaticText(self.search_panel, label="Find:")
        search_sizer.Add(find_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 5)
        self.search_ctrl = wx.TextCtrl(
            self.search_panel, style=wx.TE_PROCESS_ENTER,
            name="Filter images by text"
        )
        self.search_ctrl.SetHint("e.g. house or garage and purpose")
        search_sizer.Add(self.search_ctrl, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, 4)
        clear_btn = wx.Button(self.search_panel, label="Clear", name="Clear search")
        search_sizer.Add(clear_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 5)
        self.search_panel.SetSizer(search_sizer)
        self.search_panel.Hide()
        sizer.Add(self.search_panel, 0, wx.EXPAND | wx.BOTTOM, 2)

        self.search_ctrl.Bind(wx.EVT_TEXT, self.on_search_text_changed)
        self.search_ctrl.Bind(wx.EVT_CHAR_HOOK, self.on_search_key)
        clear_btn.Bind(wx.EVT_BUTTON, self.on_clear_search)

        # Image list — platform-specific for VoiceOver accessibility:
        #
        # macOS: _DataViewTreeCtrlAdapter  (wraps DataViewTreeCtrl / NSOutlineView)
        #   Fires NSAccessibilitySelectedRowsChangedNotification on selection change,
        #   which VoiceOver monitors to announce the focused item.
        #   Uses AppendItem (container) for folders/videos and AppendLeafItem for
        #   images/frames so NSOutlineView only shows expand indicators where needed.
        #
        # Windows: wx.TreeCtrl  (native SysTreeView32)
        #   MSAA/UIA built into the Windows common control; works with NVDA/JAWS.
        if sys.platform == 'darwin' and _wx_dv is not None:
            self.image_list = _DataViewTreeCtrlAdapter(panel, name="Images in workspace")
            self._image_tree_root = self.image_list.AddRoot("Images")
            self.image_list.Bind(_wx_dv.EVT_DATAVIEW_SELECTION_CHANGED, self.on_image_selected)
            # Context menu for folder nodes (macOS: EVT_DATAVIEW_ITEM_CONTEXT_MENU)
            self.image_list.Bind(_wx_dv.EVT_DATAVIEW_ITEM_CONTEXT_MENU, self.on_tree_context_menu)
            # Double-click / Enter activation (macOS DataViewTreeCtrl)
            self.image_list.Bind(_wx_dv.EVT_DATAVIEW_ITEM_ACTIVATED, self.on_item_activated)
        else:
            # Windows / other: native TreeCtrl with expand/collapse
            self.image_list = wx.TreeCtrl(
                panel,
                name="Images in workspace",
                style=(wx.TR_DEFAULT_STYLE | wx.TR_HIDE_ROOT | wx.TR_SINGLE
                       | wx.TR_HAS_BUTTONS | wx.TR_FULL_ROW_HIGHLIGHT | wx.NO_BORDER)
            )
            self._image_tree_root = self.image_list.AddRoot("Images")
            self.image_list.Bind(wx.EVT_TREE_SEL_CHANGED, self.on_image_selected)
            # Context menu for folder nodes. EVT_TREE_ITEM_MENU, not
            # EVT_TREE_ITEM_RIGHT_CLICK: it fires for the Applications key and
            # Shift+F10 as well as a right-click (an unhandled right-click
            # becomes WM_CONTEXTMENU), so the menu opens once either way (#498).
            self.image_list.Bind(wx.EVT_TREE_ITEM_MENU, self.on_tree_context_menu)
            # Double-click / Enter activation (Windows TreeCtrl)
            self.image_list.Bind(wx.EVT_TREE_ITEM_ACTIVATED, self.on_item_activated)

        self.image_list.Bind(wx.EVT_CHAR_HOOK, self.on_image_list_key)
        sizer.Add(self.image_list, 1, wx.EXPAND | wx.ALL, 5)

        panel.SetSizer(sizer)
        return panel

    def create_description_panel(self, parent):
        """
        Create the right panel with image preview, descriptions list, and editor.

        Layout:
        - TOP: Side-by-side image preview and descriptions ListBox
        - BOTTOM: Description editor TextCtrl (for editing selected description)
        """
        panel = wx.Panel(parent)
        panel.SetCanFocus(False)  # Avoid panel stealing focus
        sizer = wx.BoxSizer(wx.VERTICAL)

        # Image info label
        self.image_info_label = wx.StaticText(panel, label="No image selected")
        sizer.Add(self.image_info_label, 0, wx.ALL, 5)

        # ===== TOP SECTION: PREVIEW + DESCRIPTION LIST (SIDE-BY-SIDE) =====
        top_row_sizer = wx.BoxSizer(wx.HORIZONTAL)

        # Left column: image preview section. Holds only a label and the
        # preview, so it's a NoFocusPanel too: a plain panel with nothing
        # focusable inside takes Tab itself.
        self.preview_container = NoFocusPanel(panel)
        self.preview_container.SetCanFocus(False)
        preview_sizer = wx.BoxSizer(wx.VERTICAL)

        self.image_preview_label = wx.StaticText(self.preview_container, label="Image Preview:")
        preview_sizer.Add(self.image_preview_label, 0, wx.ALL, 5)

        # Preview panel is centered and sized to current image aspect ratio.
        # Only painted on: never a Tab stop (see NoFocusPanel).
        self.image_preview_panel = NoFocusPanel(self.preview_container)
        self.image_preview_panel.SetMinSize((250, 250))
        self.image_preview_panel.SetBackgroundColour(wx.Colour(200, 200, 200))
        self.image_preview_panel.SetName("Image preview panel")

        # Store bitmap for painting and initialize to None
        self.image_preview_bitmap = None

        # Bind paint event for displaying image
        self.image_preview_panel.Bind(wx.EVT_PAINT, self.on_paint_preview)
        self.image_preview_panel.Bind(wx.EVT_SIZE, self.on_preview_panel_resized)
        panel.Bind(wx.EVT_SIZE, self.on_description_panel_resized)

        preview_sizer.Add(self.image_preview_panel, 1, wx.ALL | wx.EXPAND, 5)
        self.preview_container.SetSizer(preview_sizer)

        # Right column: descriptions list section (non-editable list)
        self.desc_list_container = wx.Panel(panel)
        self.desc_list_container.SetCanFocus(False)
        desc_list_sizer = wx.BoxSizer(wx.VERTICAL)

        desc_list_label = wx.StaticText(self.desc_list_container, label="Descriptions for this image:")
        desc_list_sizer.Add(desc_list_label, 0, wx.ALL, 5)

        # Descriptions list using accessible pattern
        # Shows truncated text visually, full text to screen readers
        self.desc_list = DescriptionListBox(
            self.desc_list_container,
            name="Description list for current image",
            style=wx.LB_SINGLE | wx.LB_NEEDED_SB
        )
        self.desc_list.Bind(wx.EVT_LISTBOX, self.on_description_selected)
        self.desc_list.Bind(wx.EVT_CHAR_HOOK, self.on_desc_list_key)
        desc_list_sizer.Add(self.desc_list, 1, wx.EXPAND | wx.ALL, 5)
        self.desc_list_container.SetSizer(desc_list_sizer)

        top_row_sizer.Add(self.preview_container, 1, wx.EXPAND | wx.RIGHT, 4)
        top_row_sizer.Add(self.desc_list_container, 1, wx.EXPAND | wx.LEFT, 4)
        # Use the combined space previously consumed by preview + description list.
        sizer.Add(top_row_sizer, 2, wx.EXPAND | wx.ALL, 5)

        # ===== BOTTOM SECTION: EDITOR =====

        # Label for editor
        editor_label = wx.StaticText(panel, label="Edit selected description:")
        sizer.Add(editor_label, 0, wx.ALL, 5)

        # Description text editor
        self.description_text = wx.TextCtrl(
            panel,
            name="Image description editor",
            style=wx.TE_MULTILINE | wx.TE_WORDWRAP | wx.TE_RICH2
        )
        self.description_text.Bind(wx.EVT_CHAR_HOOK, self.on_description_text_key)
        sizer.Add(self.description_text, 1, wx.EXPAND | wx.ALL, 5)

        # Buttons
        button_sizer = wx.BoxSizer(wx.HORIZONTAL)

        self.process_btn = wx.Button(panel, label="Generate Description")
        self.process_btn.Bind(wx.EVT_BUTTON, self.on_process_single)
        self.process_btn.Enable(False)
        button_sizer.Add(self.process_btn, 0, wx.ALL, 2)

        self.save_desc_btn = wx.Button(panel, label="Save Description")
        self.save_desc_btn.Bind(wx.EVT_BUTTON, self.on_save_description)
        self.save_desc_btn.Enable(False)
        button_sizer.Add(self.save_desc_btn, 0, wx.ALL, 2)

        sizer.Add(button_sizer, 0, wx.ALL, 5)

        panel.SetSizer(sizer)
        return panel

    def create_menu_bar(self):
        """Create the application menu bar"""
        menubar = wx.MenuBar()

        # File menu
        file_menu = wx.Menu()

        new_item = file_menu.Append(wx.ID_NEW, "&New Workspace\tCtrl+N")
        self.Bind(wx.EVT_MENU, self.on_new_workspace, new_item)

        open_item = file_menu.Append(wx.ID_OPEN, "&Open Workspace (.idtw)...\tCtrl+O")
        self.Bind(wx.EVT_MENU, self.on_open_workspace, open_item)

        save_item = file_menu.Append(wx.ID_SAVE, "&Save Workspace\tCtrl+S")
        self.Bind(wx.EVT_MENU, self.on_save_workspace, save_item)

        save_as_item = file_menu.Append(wx.ID_SAVEAS,
                                        "Save Workspace &As...\tCtrl+Shift+S")
        self.Bind(wx.EVT_MENU, self.on_save_workspace_as, save_as_item)

        file_menu.AppendSeparator()

        load_dir_item = file_menu.Append(wx.ID_ANY, "&Load Directory\tCtrl+L")
        self.Bind(wx.EVT_MENU, self.on_load_directory, load_dir_item)

        self.rescan_folder_item = file_menu.Append(wx.ID_ANY, "Refresh &Folder from Disk...\tCtrl+Shift+R")
        self.Bind(wx.EVT_MENU, self.on_rescan_folder, self.rescan_folder_item)
        self.rescan_folder_item.Enable(False)  # Enabled only when a folder node is selected

        load_url_item = file_menu.Append(wx.ID_ANY, "Load Images From &URL...\tCtrl+U")
        self.Bind(wx.EVT_MENU, self.on_load_from_url, load_url_item)

        import_workflow_item = file_menu.Append(wx.ID_ANY, "&Import Workflow (to Workspace)...")
        self.Bind(wx.EVT_MENU, self.on_import_workflow, import_workflow_item)

        export_descriptions_item = file_menu.Append(wx.ID_ANY, "&Export Descriptions...")
        self.Bind(wx.EVT_MENU, self.on_export_descriptions, export_descriptions_item)

        embed_item = file_menu.Append(wx.ID_ANY, "Em&bed Descriptions into Images...")
        self.Bind(wx.EVT_MENU, self.on_embed_descriptions, embed_item)

        # Ctrl+Shift+H, not Ctrl+Shift+G: Cmd+Shift+G is Find Previous on macOS,
        # and this app has a Find (Ctrl+F), so that pairing is one users expect.
        export_gallery_item = file_menu.Append(wx.ID_ANY, "Export &HTML Gallery...\tCtrl+Shift+H")
        self.Bind(wx.EVT_MENU, self.on_export_html_gallery, export_gallery_item)

        self.workspace_stats_item = file_menu.Append(wx.ID_ANY, "Workspace S&tatistics...\tCtrl+I")
        self.Bind(wx.EVT_MENU, self.on_workspace_stats, self.workspace_stats_item)

        open_workflow_result = file_menu.Append(wx.ID_ANY, "Open &Workflow Result (Viewer Mode)...")
        self.Bind(wx.EVT_MENU, self.on_open_workflow_result, open_workflow_result)

        file_menu.AppendSeparator()

        if sys.platform == 'darwin':
            # Cmd+W closes the window on macOS whether an app implements it or
            # not, so leaving it unbound is a missing behaviour, not a spare key.
            close_item = file_menu.Append(wx.ID_CLOSE, "&Close Window\tCtrl+W")
            self.Bind(wx.EVT_MENU, self.on_exit, close_item)

        # No accelerator on macOS: the application menu already supplies Cmd+Q
        # for this item (wx routes it here through wx.ID_EXIT), and spelling it
        # out again puts two menu items on one chord.
        exit_label = "E&xit" if sys.platform == 'darwin' else "E&xit\tCtrl+Q"
        exit_item = file_menu.Append(wx.ID_EXIT, exit_label)
        self.Bind(wx.EVT_MENU, self.on_exit, exit_item)

        menubar.Append(file_menu, "&File")

        # Edit menu
        #
        # The standard ids matter beyond tidiness: macOS dispatches
        # cut:/copy:/paste:/selectAll:/undo: to the focused control through
        # these menu items, so a missing item is a key that does nothing in
        # every text field in the app. Undo and Redo were missing, which is
        # exactly what Cmd+Z did here -- nothing.
        edit_menu = wx.Menu()

        undo_item = edit_menu.Append(wx.ID_UNDO, "&Undo\tCtrl+Z")
        self.Bind(wx.EVT_MENU, self.on_undo, undo_item)

        # Redo is Cmd+Shift+Z on macOS and Ctrl+Y on Windows; both are the
        # convention on their own platform.
        redo_key = "Ctrl+Shift+Z" if sys.platform == 'darwin' else "Ctrl+Y"
        redo_item = edit_menu.Append(wx.ID_REDO, f"&Redo\t{redo_key}")
        self.Bind(wx.EVT_MENU, self.on_redo, redo_item)

        edit_menu.AppendSeparator()

        cut_item = edit_menu.Append(wx.ID_CUT, "Cu&t\tCtrl+X")
        self.Bind(wx.EVT_MENU, self.on_cut, cut_item)

        copy_item = edit_menu.Append(wx.ID_COPY, "&Copy\tCtrl+C")
        self.Bind(wx.EVT_MENU, self.on_copy, copy_item)

        paste_item = edit_menu.Append(wx.ID_PASTE, "&Paste\tCtrl+V")
        self.Bind(wx.EVT_MENU, self.on_paste, paste_item)

        edit_menu.AppendSeparator()

        select_all_item = edit_menu.Append(wx.ID_SELECTALL, "Select &All\tCtrl+A")
        self.Bind(wx.EVT_MENU, self.on_select_all, select_all_item)

        menubar.Append(edit_menu, "&Edit")

        # Process menu
        process_menu = wx.Menu()

        process_single_item = process_menu.Append(wx.ID_ANY, "Process &Current Image")
        self.Bind(wx.EVT_MENU, self.on_process_single, process_single_item)

        process_menu.AppendSeparator()

        # Folder-scoped commands. These honour the selected folder in the tree,
        # matching what the P key already does. Listed first because scoped work
        # is the common case and the safer default on a large workspace.
        process_undesc_folder_item = process_menu.Append(
            wx.ID_ANY,
            "Process Undescribed in Selected &Folder",
            "Process images without descriptions in the selected folder only"
        )
        self.Bind(wx.EVT_MENU, self.on_process_undescribed_folder, process_undesc_folder_item)

        redescribe_folder_item = process_menu.Append(
            wx.ID_ANY,
            "Redescribe All in Selected Fo&lder",
            "Process every image in the selected folder again (adds new descriptions)"
        )
        self.Bind(wx.EVT_MENU, self.on_redescribe_folder, redescribe_folder_item)

        process_menu.AppendSeparator()

        # Workspace-wide commands. Named explicitly: these used to be called
        # "Process Undescribed Images" / "Redescribe All Images", which gave no
        # hint that they ignore the selected folder and process everything.
        process_undesc_item = process_menu.Append(
            wx.ID_ANY,
            "Process &Undescribed Images (Entire Workspace)",
            "Process every image without a description in the whole workspace"
        )
        self.Bind(wx.EVT_MENU, self.on_process_undescribed, process_undesc_item)

        redescribe_all_item = process_menu.Append(
            wx.ID_ANY,
            "&Redescribe All Images (Entire Workspace)",
            "Process ALL images in the whole workspace again (adds new descriptions)"
        )
        self.Bind(wx.EVT_MENU, self.on_redescribe_all, redescribe_all_item)

        process_menu.AppendSeparator()

        # Show Batch Progress menu item (enabled only during batch processing)
        self.show_batch_progress_item = process_menu.Append(
            wx.ID_ANY,
            "Show &Batch Progress",
            "Show batch processing progress dialog"
        )
        self.show_batch_progress_item.Enable(False)  # Disabled by default
        self.Bind(wx.EVT_MENU, self.on_show_batch_progress, self.show_batch_progress_item)

        # Stop All Processing. The Qt6 build had this in the Process menu; it was
        # lost in the wxPython migration (7054a61 added it as a QAction), leaving
        # the progress dialog's Stop button as the only way to halt a run. If that
        # dialog is closed or was never shown, there is no way out.
        self.stop_processing_item = process_menu.Append(
            wx.ID_ANY,
            "S&top All Processing\tCtrl+.",
            "Stop batch processing, scanning, and any other background work"
        )
        self.stop_processing_item.Enable(False)
        self.Bind(wx.EVT_MENU, self.on_stop_all_processing, self.stop_processing_item)
        # EVT_UPDATE_UI keeps the enabled state correct on its own. Hooking the
        # individual worker start/finish sites instead would mean finding every
        # transition for six different workers and never missing one later.
        self.Bind(wx.EVT_UPDATE_UI, self.on_update_stop_processing_ui,
                  self.stop_processing_item)

        process_menu.AppendSeparator()

        # F5 is the Windows refresh key. On a Mac it is a hardware key (often
        # dictation or keyboard brightness), where the convention is Cmd+R.
        refresh_key = "Ctrl+R" if sys.platform == 'darwin' else "F5"
        refresh_list_item = process_menu.Append(
            wx.ID_ANY, f"Update &Image List\t{refresh_key}")
        self.Bind(wx.EVT_MENU, self.on_refresh_image_list, refresh_list_item)

        process_menu.AppendSeparator()

        refresh_models_item = process_menu.Append(wx.ID_ANY, "Refresh AI &Models")
        self.Bind(wx.EVT_MENU, self.on_refresh_ai_models, refresh_models_item)

        process_menu.AppendSeparator()

        chat_item = process_menu.Append(wx.ID_ANY, "Chat &with AI Model\tCtrl+T")
        self.Bind(wx.EVT_MENU, self.on_chat, chat_item)

        process_menu.AppendSeparator()

        convert_heic_item = process_menu.Append(wx.ID_ANY, "Convert &HEIC Files...")
        self.Bind(wx.EVT_MENU, self.on_convert_heic, convert_heic_item)

        extract_video_item = process_menu.Append(wx.ID_ANY, "Extract &Video Frames...")
        self.Bind(wx.EVT_MENU, self.on_extract_video, extract_video_item)

        describe_video_item = process_menu.Append(wx.ID_ANY, "Describe Video with &AI...")
        self.Bind(wx.EVT_MENU, self.on_describe_video, describe_video_item)

        # No accelerator: Enter (or double-click) on a video in the image list
        # already plays it, through on_item_activated.
        play_video_item = process_menu.Append(
            wx.ID_ANY, "&Play Video",
            "Play the selected video in the system's default player")
        self.Bind(wx.EVT_MENU, self.on_play_video, play_video_item)

        process_menu.AppendSeparator()

        # F2 is the Windows rename key. The *accelerator* is left off on
        # macOS, where F2 is a hardware key -- but note that on_key_press
        # handles F2 through EVT_CHAR_HOOK with no platform guard, so the key
        # renames on a Mac too. See docs/KEYBOARD_SHORTCUTS.md.
        rename_label = "Re&name Item" if sys.platform == 'darwin' else "Re&name Item\tF2"
        rename_item = process_menu.Append(wx.ID_ANY, rename_label)
        self.Bind(wx.EVT_MENU, self.on_rename_item, rename_item)

        menubar.Append(process_menu, "&Process")

        # Descriptions menu
        desc_menu = wx.Menu()

        add_manual_item = desc_menu.Append(wx.ID_ANY, "Add &Manual Description")
        self.Bind(wx.EVT_MENU, self.on_add_manual_description, add_manual_item)

        followup_item = desc_menu.Append(wx.ID_ANY, "Ask &Followup Question")
        self.Bind(wx.EVT_MENU, self.on_followup_question, followup_item)

        desc_menu.AppendSeparator()

        edit_desc_item = desc_menu.Append(wx.ID_ANY, "&Edit Description...")
        self.Bind(wx.EVT_MENU, self.on_edit_description, edit_desc_item)

        delete_desc_item = desc_menu.Append(wx.ID_ANY, "&Delete Description")
        self.Bind(wx.EVT_MENU, self.on_delete_description, delete_desc_item)

        desc_menu.AppendSeparator()

        copy_desc_item = desc_menu.Append(wx.ID_ANY, "&Copy Description")
        self.Bind(wx.EVT_MENU, self.on_copy_description, copy_desc_item)

        copy_path_item = desc_menu.Append(wx.ID_ANY, "Copy Image &Path")
        self.Bind(wx.EVT_MENU, self.on_copy_image_path, copy_path_item)

        copy_image_item = desc_menu.Append(wx.ID_ANY, "Copy &Image")
        self.Bind(wx.EVT_MENU, self.on_copy_image, copy_image_item)

        copy_image_desc_item = desc_menu.Append(wx.ID_ANY, "Copy Image + Descrip&tion")
        self.Bind(wx.EVT_MENU, self.on_copy_image_and_description, copy_image_desc_item)

        desc_menu.AppendSeparator()

        show_all_item = desc_menu.Append(wx.ID_ANY, "&Show All Descriptions...")
        self.Bind(wx.EVT_MENU, self.on_show_all_descriptions, show_all_item)

        menubar.Append(desc_menu, "&Descriptions")

        # View menu
        view_menu = wx.Menu()

        # Mode switching
        mode_menu = wx.Menu()
        editor_mode_item = mode_menu.AppendRadioItem(wx.ID_ANY, "Editor Mode")
        viewer_mode_item = mode_menu.AppendRadioItem(wx.ID_ANY, "Viewer Mode")

        self.Bind(wx.EVT_MENU, lambda e: self.switch_mode('editor'), editor_mode_item)
        self.Bind(wx.EVT_MENU, lambda e: self.switch_mode('viewer', self.workspace if self.workspace else None), viewer_mode_item)

        view_menu.AppendSubMenu(mode_menu, "Application &Mode")
        view_menu.AppendSeparator()

        filter_all_item = view_menu.AppendRadioItem(wx.ID_ANY, "Filter: &All Items\tCtrl+Shift+A")
        self.Bind(wx.EVT_MENU, lambda e: self.on_set_filter("all"), filter_all_item)

        filter_desc_item = view_menu.AppendRadioItem(wx.ID_ANY, "Filter: &Described Only\tCtrl+Shift+D")
        self.Bind(wx.EVT_MENU, lambda e: self.on_set_filter("described"), filter_desc_item)

        filter_undesc_item = view_menu.AppendRadioItem(wx.ID_ANY, "Filter: &Undescribed Only\tCtrl+Shift+U")
        self.Bind(wx.EVT_MENU, lambda e: self.on_set_filter("undescribed"), filter_undesc_item)

        filter_videos_item = view_menu.AppendRadioItem(wx.ID_ANY, "Filter: &Videos Only")
        self.Bind(wx.EVT_MENU, lambda e: self.on_set_filter("videos"), filter_videos_item)

        filter_chats_item = view_menu.AppendRadioItem(wx.ID_ANY, "Filter: &Chats Only")
        self.Bind(wx.EVT_MENU, lambda e: self.on_set_filter("chats"), filter_chats_item)

        filter_all_item.Check(True)  # Default to all items

        view_menu.AppendSeparator()

        # Image preview toggle
        self.show_preview_item = view_menu.AppendCheckItem(wx.ID_ANY, "Show &Image Previews")
        self.show_preview_item.Check(True)  # Default: show previews
        self.Bind(wx.EVT_MENU, self.on_toggle_image_previews, self.show_preview_item)

        view_menu.AppendSeparator()
        self.find_images_item = view_menu.AppendCheckItem(wx.ID_ANY, "&Find Images...\tCtrl+F")
        self.Bind(wx.EVT_MENU, self.on_toggle_search_bar, self.find_images_item)

        menubar.Append(view_menu, "&View")

        # Tools menu
        tools_menu = wx.Menu()

        # Ctrl+Shift+P, not Ctrl+P: Ctrl+P / Cmd+P is Print on both platforms,
        # and it is the kind of key people press reflexively. Ctrl+Shift+P is
        # also what IDT Chat uses for its prompt command.
        edit_prompts_item = tools_menu.Append(wx.ID_ANY, "Edit &Prompts...\tCtrl+Shift+P")
        self.Bind(wx.EVT_MENU, self.on_edit_prompts, edit_prompts_item)

        # Configure Settings. On macOS wx.ID_PREFERENCES moves the item to the
        # application menu, but wxWidgets 3.3 does NOT give it Cmd+, -- without
        # the accelerator here Cmd+, did nothing (11/20/2026, checked by reading
        # the NSMenuItem's keyEquivalent). The copy left in Tools is hidden, so
        # there is still one item on the chord.
        if sys.platform == 'darwin':
            configure_item = tools_menu.Append(wx.ID_PREFERENCES, "P&references...\tCtrl+,")
        else:
            configure_item = tools_menu.Append(wx.ID_ANY, "&Configure Settings...\tCtrl+Shift+C")
        self.Bind(wx.EVT_MENU, self.on_configure_settings,configure_item)

        tools_menu.AppendSeparator()

        # Ollama installation helper
        install_ollama_item = tools_menu.Append(wx.ID_ANY, "Install &Ollama...")
        self.Bind(wx.EVT_MENU, self.on_install_ollama, install_ollama_item)

        install_ffmpeg_item = tools_menu.Append(wx.ID_ANY, "Install &FFmpeg (for video GPS)...")
        self.Bind(wx.EVT_MENU, self.on_install_ffmpeg, install_ffmpeg_item)

        tools_menu.AppendSeparator()

        export_config_item = tools_menu.Append(wx.ID_ANY, "E&xport Configuration...")
        self.Bind(wx.EVT_MENU, self.on_export_configuration, export_config_item)

        import_config_item = tools_menu.Append(wx.ID_ANY, "&Import Configuration...")
        self.Bind(wx.EVT_MENU, self.on_import_configuration, import_config_item)

        tools_menu.AppendSeparator()

        # AI Info submenu
        ai_info_menu = wx.Menu()

        ollama_models_item = ai_info_menu.Append(wx.ID_ANY, "&Ollama Models...")
        self.Bind(wx.EVT_MENU, self.on_ollama_models_info, ollama_models_item)

        openai_usage_item = ai_info_menu.Append(wx.ID_ANY, "Op&enAI Usage Dashboard...")
        self.Bind(wx.EVT_MENU, self.on_openai_usage_info, openai_usage_item)

        claude_usage_item = ai_info_menu.Append(wx.ID_ANY, "&Claude Usage Dashboard...")
        self.Bind(wx.EVT_MENU, self.on_claude_usage_info, claude_usage_item)

        mlx_models_item = ai_info_menu.Append(wx.ID_ANY, "&MLX Community Models (HuggingFace)...")
        self.Bind(wx.EVT_MENU, self.on_mlx_models_info, mlx_models_item)

        tools_menu.AppendSubMenu(ai_info_menu, "AI I&nfo")

        menubar.Append(tools_menu, "&Tools")

        # Help menu
        help_menu = wx.Menu()

        # The help key, which this menu never had: F1 on Windows, Cmd+? on
        # macOS, where F1 is a hardware key.
        help_key = "Ctrl+?" if sys.platform == 'darwin' else "F1"
        user_guide_item = help_menu.Append(wx.ID_ANY, f"&User Guide...\t{help_key}")
        self.Bind(wx.EVT_MENU, self.on_user_guide, user_guide_item)

        report_issue_item = help_menu.Append(wx.ID_ANY, "&Report an Issue...")
        self.Bind(wx.EVT_MENU, self.on_report_issue, report_issue_item)

        # Accelerators: U is taken by "&User Guide" and A by "&About", so these
        # use D and K. A duplicate letter cycles instead of activating.
        check_updates_item = help_menu.Append(wx.ID_ANY, "Check for Up&dates...")
        self.Bind(wx.EVT_MENU, self.on_check_for_updates, check_updates_item)

        # Checked item rather than a Configure Settings page: the Configure
        # dialog's category tabs render settings through a ListBox plus an edit
        # dialog, so a live checkbox does not fit there.
        self.auto_update_item = help_menu.AppendCheckItem(
            wx.ID_ANY, "Automatically Chec&k for Updates"
        )
        self.auto_update_item.Check(self._get_auto_check_updates())
        self.Bind(wx.EVT_MENU, self.on_toggle_auto_updates, self.auto_update_item)

        help_menu.AppendSeparator()

        about_item = help_menu.Append(wx.ID_ABOUT, "&About")
        self.Bind(wx.EVT_MENU, self.on_about, about_item)

        menubar.Append(help_menu, "&Help")

        self.SetMenuBar(menubar)

    def create_status_bar(self):
        """Create the status bar"""
        self.statusbar = self.CreateStatusBar(2)
        self.statusbar.SetStatusWidths([-3, -1])
        self.SetStatusText("Ready", 0)
        self.SetStatusText("No workspace", 1)

    # Event handlers (stubs for now)

    def on_image_selected(self, event):
        """Handle image selection"""
        # Skip expensive I/O during programmatic SelectItem() calls in refresh_image_list().
        # TreeCtrl fires EVT_TREE_SEL_CHANGED for programmatic selections (unlike ListBox
        # which does not fire EVT_LISTBOX for SetSelection).  Without this guard each list
        # rebuild would synchronously load a preview image, freezing the main thread.
        if self._refreshing_list:
            return
        item = self.image_list.GetSelection()
        if item.IsOk():
            file_path = self.image_list.GetItemData(item)
            # file_path is None for folder nodes: a folder is not a picture,
            # so no picture stays current (#497).
            if file_path is None:
                # Enable Refresh Folder menu item when a folder node is selected
                if hasattr(self, 'rescan_folder_item'):
                    self.rescan_folder_item.Enable(True)
                self._show_folder(item)
                return
            # Enable Refresh Folder only for folder nodes; disable for file nodes
            if hasattr(self, 'rescan_folder_item'):
                self.rescan_folder_item.Enable(False)
            if file_path and self.workspace and file_path in self.workspace.items:
                self.current_image_item = self.workspace.items[file_path]
                self.display_image_info(self.current_image_item)
                # Load preview image or video frame placeholder
                self.update_preview_for_item(self.current_image_item)
                # Chat items cannot be "processed" — disable the process button
                is_chat = (self.current_image_item.item_type == "chat")
                self.process_btn.Enable(not is_chat)
                self.save_desc_btn.Enable(True)
        else:
            # No selection - clear current item and disable buttons
            self.current_image_item = None
            self.preview_source_image = None
            self.image_preview_bitmap = None
            self.preview_placeholder_text = ""
            self.image_preview_panel.SetBackgroundColour(wx.Colour(200, 200, 200))
            self.image_preview_panel.Refresh()
            self.process_btn.Enable(False)
            self.save_desc_btn.Enable(False)

    def _show_folder(self, node):
        """A folder node is selected: it is not a picture, so nothing is current.

        The last picture used to stay current, still shown in the editor, so
        R, F2, M, F, Z and Enter acted on a picture the user had moved away
        from (#497). Process (P) on a folder still describes the pictures in
        it; it reads the selected node, not the current item.
        """
        self.current_image_item = None
        paths = self._get_file_paths_under_node(node)
        count = len(paths)
        name = self.image_list.GetItemText(node)
        self.image_info_label.SetLabel(
            f"Folder: {name}, {count} item{'s' if count != 1 else ''}")
        self.desc_list.Clear()
        self.description_text.SetValue("")
        self._note_editor_shows(None, None, "")
        self.show_preview_message("Folder")
        # Chats can't be described, so the Chats node offers no Process.
        self.process_btn.Enable(any(not p.startswith("chat:") for p in paths))
        self.save_desc_btn.Enable(False)

    def _folder_path_of(self, node):
        """A folder node's subfolder path ("Trip/Day2"), from its labels up to the root."""
        parts = []
        root = self.image_list.GetRootItem()
        while node.IsOk() and node != root:
            parts.append(self.image_list.GetItemText(node))
            node = self.image_list.GetItemParent(node)
        return str(Path(*reversed(parts))) if parts else None

    # Explicit tab order: image_list -> desc_list -> description_text
    def on_image_list_key(self, event):
        keycode = event.GetKeyCode()
        if keycode == wx.WXK_TAB and not event.ShiftDown():
            if self.desc_list:
                self.desc_list.SetFocus()
            return
        # Enter / numpad-Enter: activate the selected item (e.g. resume a chat session)
        if keycode in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self.on_item_activated(event)
            return
        if keycode in (wx.WXK_UP, wx.WXK_DOWN):
            if sys.platform == 'darwin':
                # On macOS, let the native NSOutlineView handle arrow-key navigation
                # so that VoiceOver receives the proper NSAccessibility selection-change
                # notification and announces the newly focused item.
                # Consuming the event (not calling Skip) prevents Cocoa from ever
                # processing the keypress, which is why VoiceOver was silent.
                # We schedule a preview update via CallAfter to run after Cocoa has
                # moved the selection, guaranteeing the right item is in GetSelection().
                wx.CallAfter(self.on_image_selected, None)
                event.Skip()  # Pass to native NSOutlineView — VoiceOver needs this
                return
            # On Windows, EVT_TREE_SEL_CHANGED does not always fire for keyboard
            # navigation, so we manually advance the selection here.
            current = self.image_list.GetSelection()
            if keycode == wx.WXK_UP:
                if current.IsOk():
                    new_item = self.image_list.GetPrevVisible(current)
                    if not new_item.IsOk():
                        new_item = current  # Already at the top
                else:
                    new_item = self.image_list.GetFirstVisibleItem()
            else:
                if current.IsOk():
                    new_item = self.image_list.GetNextVisible(current)
                    if not new_item.IsOk():
                        new_item = current  # Already at the bottom
                else:
                    new_item = self.image_list.GetFirstVisibleItem()
            if new_item.IsOk() and new_item != current:
                self.image_list.SelectItem(new_item)
                self.image_list.EnsureVisible(new_item)
                self.on_image_selected(None)
            return  # Consume the event — we handled it fully on Windows
        event.Skip()

    def on_desc_list_key(self, event):
        if event.GetKeyCode() == wx.WXK_TAB:
            if event.ShiftDown():
                if self.image_list:
                    self.image_list.SetFocus()
            else:
                if self.description_text:
                    self.description_text.SetFocus()
            return
        event.Skip()

    def on_description_text_key(self, event):
        if event.GetKeyCode() == wx.WXK_TAB and event.ShiftDown():
            if self.desc_list:
                self.desc_list.SetFocus()
            return
        event.Skip()

    def display_image_info(self, image_item: ImageItem):
        """
        Display information about selected image.

        Updates:
        1. Image info label with filename and description count
        2. Descriptions list with all descriptions for this image
        3. Editor with the first (or selected) description text
        """
        # Chat items use a URI ("chat:...") not a real filesystem path — guard all Path() calls
        if image_item.item_type == "chat":
            session_name = image_item.display_name or image_item.file_path
            turn_count = len([d for d in image_item.descriptions
                               if d.prompt_style in ("user_question", "ai_response")])
            providers = set(d.provider for d in image_item.descriptions if d.provider)
            models = set(_display_model(d.provider, d.model)
                         for d in image_item.descriptions if d.model)
            # "Chat: Chat - Ollama …" said Chat twice (#421).
            info = chat_window_title(session_name)
            if turn_count:
                exchanges = turn_count // 2
                info += f" ({exchanges} exchange{'s' if exchanges != 1 else ''})"
            if providers:
                info += f"\nProvider: {', '.join(sorted(_display_provider(p) for p in providers))}"
            if models:
                info += f"\nModel: {', '.join(sorted(models))}"
            self.image_info_label.SetLabel(info)
            # Show chat history in the descriptions list
            if image_item.descriptions:
                desc_texts = []
                for desc in image_item.descriptions:
                    role = "You" if desc.prompt_style == "user_question" else "AI"
                    desc_texts.append(f"{role}: {desc.text}")
                self.desc_list.Set(desc_texts)
                self.desc_list.SetSelection(len(desc_texts) - 1)
                self.description_text.SetValue(image_item.descriptions[-1].text)
                self._note_editor_shows(image_item, len(image_item.descriptions) - 1, "")
            else:
                self.desc_list.Set(["(no messages yet)"])
                self.description_text.SetValue("")
                self._note_editor_shows(image_item, None, "")
            return

        file_path = Path(image_item.file_path)

        # Update info label
        desc_count = len(image_item.descriptions)
        info = f"Selected: {file_path.name}"
        if desc_count > 0:
            info += f" ({desc_count} description{'s' if desc_count != 1 else ''})"

        # Add video metadata for videos
        if image_item.item_type == "video":
            metadata_parts = []
            if hasattr(image_item, 'video_metadata') and image_item.video_metadata:
                meta = image_item.video_metadata
                if meta.get('duration'):
                    duration_mins = int(meta['duration'] // 60)
                    duration_secs = int(meta['duration'] % 60)
                    metadata_parts.append(f"{duration_mins}m {duration_secs}s")
                if meta.get('fps'):
                    metadata_parts.append(f"{meta['fps']:.1f} fps")
                if meta.get('total_frames'):
                    metadata_parts.append(f"{meta['total_frames']} frames")
            if hasattr(image_item, 'extracted_frames') and image_item.extracted_frames:
                metadata_parts.append(f"{len(image_item.extracted_frames)} extracted")
            if metadata_parts:
                info += f"\n{' • '.join(metadata_parts)}"

        # Phase 6: Display error message if failed
        if hasattr(image_item, 'processing_state') and image_item.processing_state == "failed":
            if hasattr(image_item, 'processing_error') and image_item.processing_error:
                info += f"\n\n⚠️ Processing Failed: {image_item.processing_error}"

        self.image_info_label.SetLabel(info)

        # Populate descriptions list with accessible pattern
        if image_item.descriptions:
            # Build description list data with full text + metadata appended
            desc_data = []
            for desc in image_item.descriptions:
                # Format description with metadata appended for screen readers
                full_text = desc.text

                # Append metadata at the end (provider, model, prompt)
                metadata_lines = []
                metadata_lines.append("\n\n---")
                if desc.provider:
                    metadata_lines.append(f"Provider: {_display_provider(desc.provider)}")
                if desc.model:
                    metadata_lines.append(f"Model: {_display_model(desc.provider, desc.model)}")
                if desc.prompt_style:
                    # 'custom' only for a prompt the user wrote (see prompt_label)
                    metadata_lines.append(
                        f"Prompt: {_prompt_label(desc.prompt_style, desc.custom_prompt)}")
                if desc.created:
                    created_date = desc.created.split('T')[0] if 'T' in desc.created else desc.created
                    metadata_lines.append(f"Created: {created_date}")

                # Add download source info if available
                if hasattr(image_item, 'download_url') and image_item.download_url:
                    metadata_lines.append("\n--- Download Source ---")
                    metadata_lines.append(f"URL: {image_item.download_url}")
                    if hasattr(image_item, 'download_timestamp') and image_item.download_timestamp:
                        download_date = image_item.download_timestamp.split('T')[0] if 'T' in image_item.download_timestamp else image_item.download_timestamp
                        metadata_lines.append(f"Downloaded: {download_date}")

                # Add image metadata (GPS, EXIF, etc.) if available
                if desc.metadata:
                    image_metadata_lines = format_image_metadata(desc.metadata)
                    if image_metadata_lines:
                        metadata_lines.append("\n--- Image Info ---")
                        metadata_lines.extend(image_metadata_lines)

                full_text_with_metadata = full_text + "\n".join(metadata_lines)

                # Create dict with full description + metadata for accessibility
                entry = {
                    'description': full_text_with_metadata,  # Full text with metadata for screen readers
                    'model': desc.model,
                    'prompt_style': desc.prompt_style,
                    'created': desc.created,
                    'provider': desc.provider
                }
                desc_data.append(entry)

            # Load into accessible listbox (truncates visually, full text to screen readers)
            self.desc_list.LoadDescriptions(desc_data)

            # Show the first description in editor with metadata
            first_desc = image_item.descriptions[0]
            first_text = first_desc.text

            # Append metadata to first description for editor display
            metadata_lines = []
            metadata_lines.append("\n\n---")
            if first_desc.provider:
                metadata_lines.append(f"Provider: {_display_provider(first_desc.provider)}")
            if first_desc.model:
                metadata_lines.append(f"Model: {_display_model(first_desc.provider, first_desc.model)}")
            if first_desc.prompt_style:
                metadata_lines.append(
                    f"Prompt: {_prompt_label(first_desc.prompt_style, first_desc.custom_prompt)}")
            if first_desc.created:
                created_date = first_desc.created.split('T')[0] if 'T' in first_desc.created else first_desc.created
                metadata_lines.append(f"Created: {created_date}")

            # Add download source info if available
            if hasattr(image_item, 'download_url') and image_item.download_url:
                metadata_lines.append("\n--- Download Source ---")
                metadata_lines.append(f"URL: {image_item.download_url}")
                if hasattr(image_item, 'download_timestamp') and image_item.download_timestamp:
                    download_date = image_item.download_timestamp.split('T')[0] if 'T' in image_item.download_timestamp else image_item.download_timestamp
                    metadata_lines.append(f"Downloaded: {download_date}")

            # Add image metadata (GPS, EXIF, etc.) if available
            if first_desc.metadata:
                image_metadata_lines = format_image_metadata(first_desc.metadata)
                if image_metadata_lines:
                    metadata_lines.append("\n--- Image Info ---")
                    metadata_lines.extend(image_metadata_lines)

            first_text_with_metadata = first_text + "\n".join(metadata_lines)
            self.description_text.SetValue(first_text_with_metadata)
            self._note_editor_shows(image_item, 0, "\n".join(metadata_lines))

            # Enable save button
            self.save_desc_btn.Enable(True)
        else:
            # No descriptions yet. An empty list read as "unknown" twice in
            # NVDA (#423), so it holds one entry that says so, as a chat with
            # no messages does. A video's details replace it below.
            self.desc_list.LoadDescriptions([{
                'description': NO_DESCRIPTIONS_ENTRY,
                'model': '', 'prompt_style': '', 'created': '', 'provider': '',
            }])
            self.desc_list.SetSelection(0)

            # For videos, show metadata in description area for accessibility
            if image_item.item_type == "video":
                metadata_text = "Video Metadata\n\n"

                if hasattr(image_item, 'video_metadata') and image_item.video_metadata:
                    meta = image_item.video_metadata
                    if meta.get('duration'):
                        duration_mins = int(meta['duration'] // 60)
                        duration_secs = int(meta['duration'] % 60)
                        metadata_text += f"Duration: {duration_mins} minutes {duration_secs} seconds\n"
                    if meta.get('fps'):
                        metadata_text += f"Frame rate: {meta['fps']:.2f} fps\n"
                    if meta.get('total_frames'):
                        metadata_text += f"Total frames: {meta['total_frames']}\n"

                if hasattr(image_item, 'extracted_frames') and image_item.extracted_frames:
                    metadata_text += f"\nExtracted frames: {len(image_item.extracted_frames)}\n"

                    # List first few extracted frame paths
                    metadata_text += "\nExtracted frame files:\n"
                    for i, frame_path in enumerate(image_item.extracted_frames[:10]):
                        frame_name = Path(frame_path).name
                        metadata_text += f"  {i+1}. {frame_name}\n"
                    if len(image_item.extracted_frames) > 10:
                        metadata_text += f"  ... and {len(image_item.extracted_frames) - 10} more\n"

                if metadata_text == "Video Metadata\n\n":
                    metadata_text += "No metadata available.\nUse Process > Extract Video Frames to extract frames from this video."

                self.description_text.SetValue(metadata_text)
                self._note_editor_shows(image_item, None, metadata_text)

                # Also add to descriptions list for accessibility
                desc_data = [{
                    'description': metadata_text,
                    'model': 'Video Metadata',
                    'prompt_style': '',
                    'created': '',
                    'provider': 'System'
                }]
                self.desc_list.LoadDescriptions(desc_data)
            else:
                self.description_text.SetValue("")
                self._note_editor_shows(image_item, None, "")

            self.save_desc_btn.Enable(False)

    def _note_editor_shows(self, item, index, added):
        """Record what the description editor is showing (#482, #449).

        ``index`` is the description shown, or None when it shows none (a
        video's details, or nothing). ``added`` is the text the app put there
        that isn't the description: the details block after it, or the whole
        of a video's details. Save, Copy, Edit and Delete act on that
        description, and Save leaves ``added`` out.
        """
        self._editor_shown = (item, index, added)

    def _shown_description_index(self):
        """Index of the current image's description the editor shows.

        Falls back to the latest when the record doesn't match the current
        image, which keeps the old behaviour wherever this wasn't recorded.
        """
        item = self.current_image_item
        if not item or not item.descriptions:
            return None
        shown_item, index, _added = getattr(self, '_editor_shown', (None, None, ""))
        if shown_item is item and index is not None and 0 <= index < len(item.descriptions):
            return index
        return len(item.descriptions) - 1

    def _editor_text_to_save(self):
        """(text to save, problem): the editor's text without what the app
        added for display (#449), or why it can't be saved as it is.

        The added text -- the details block, or a video's details -- is
        removed wherever it still is word for word, keeping everything typed
        before and after it. If it was edited, nothing is guessed: dropping
        it could lose what was typed, and keeping it stores the details in
        the description, so the user is told instead. Deleted entirely, it's
        simply not there.
        """
        text = self.description_text.GetValue()
        shown_item, index, added = getattr(self, '_editor_shown', (None, None, ""))
        if shown_item is not self.current_image_item or not added.strip():
            return text.strip(), None
        pos = text.rfind(added)
        if pos != -1:
            text = text[:pos] + text[pos + len(added):]
        elif _added_text_head(added) in text:
            return None, ("The details shown with the description were changed, so "
                          "ImageDescriber can't tell them from the description. Undo "
                          "that change, or delete the details, then save.")
        text = text.strip()
        if not text and index is None:
            return None, ("The editor is showing this video's details, not a "
                          "description. Type a description, then save.")
        return text, None

    def on_description_selected(self, event):
        """Handle selection of a description from the descriptions list"""
        selection = self.desc_list.GetSelection()
        if selection != wx.NOT_FOUND and self.current_image_item:
            # Show the selected description in the editor
            if selection < len(self.current_image_item.descriptions):
                selected_desc = self.current_image_item.descriptions[selection]

                # Format description with metadata appended
                desc_text = selected_desc.text

                # Append metadata at the end (provider, model, prompt)
                metadata_lines = []
                metadata_lines.append("\n\n---")
                if selected_desc.provider:
                    metadata_lines.append(f"Provider: {_display_provider(selected_desc.provider)}")
                if selected_desc.model:
                    metadata_lines.append(f"Model: {_display_model(selected_desc.provider, selected_desc.model)}")
                if selected_desc.prompt_style:
                    # 'custom' only for a prompt the user wrote (see prompt_label)
                    metadata_lines.append(
                        f"Prompt: {_prompt_label(selected_desc.prompt_style, selected_desc.custom_prompt)}")
                if selected_desc.created:
                    created_date = selected_desc.created.split('T')[0] if 'T' in selected_desc.created else selected_desc.created
                    metadata_lines.append(f"Created: {created_date}")

                # Add download source info if available (for downloaded images)
                if hasattr(self.current_image_item, 'download_url') and self.current_image_item.download_url:
                    metadata_lines.append("\n--- Download Source ---")
                    metadata_lines.append(f"URL: {self.current_image_item.download_url}")
                    if hasattr(self.current_image_item, 'download_timestamp') and self.current_image_item.download_timestamp:
                        download_date = self.current_image_item.download_timestamp.split('T')[0] if 'T' in self.current_image_item.download_timestamp else self.current_image_item.download_timestamp
                        metadata_lines.append(f"Downloaded: {download_date}")

                # Add image metadata (GPS, EXIF, etc.) if available
                if selected_desc.metadata:
                    image_metadata_lines = format_image_metadata(selected_desc.metadata)
                    if image_metadata_lines:
                        metadata_lines.append("\n--- Image Info ---")
                        metadata_lines.extend(image_metadata_lines)

                full_text = desc_text + "\n".join(metadata_lines)
                self.description_text.SetValue(full_text)
                self._note_editor_shows(self.current_image_item, selection,
                                        "\n".join(metadata_lines))
                self.save_desc_btn.Enable(True)

    # Edit Menu Handlers

    def on_undo(self, event):
        """Handle undo from Edit menu.

        The item exists mainly for macOS: Cocoa routes undo: to the focused
        control through this menu item, so without it Cmd+Z did nothing in any
        text field in the application.
        """
        control = self.FindFocus()
        if control and hasattr(control, 'Undo'):
            try:
                control.Undo()
            except Exception:
                pass

    def on_redo(self, event):
        """Handle redo from Edit menu"""
        control = self.FindFocus()
        if control and hasattr(control, 'Redo'):
            try:
                control.Redo()
            except Exception:
                pass

    def on_cut(self, event):
        """Handle cut from Edit menu"""
        control = self.FindFocus()
        if control and hasattr(control, 'Cut'):
            try:
                control.Cut()
            except Exception:
                pass

    def on_copy(self, event):
        """Handle copy from Edit menu"""
        control = self.FindFocus()
        if control and hasattr(control, 'Copy'):
            try:
                control.Copy()
            except Exception:
                pass

    def on_paste(self, event):
        """Handle paste from Edit menu"""
        control = self.FindFocus()
        if control and hasattr(control, 'Paste'):
            try:
                control.Paste()
            except Exception:
                pass

    def on_select_all(self, event):
        """Handle select all from Edit menu"""
        control = self.FindFocus()
        if control and hasattr(control, 'SelectAll'):
            try:
                control.SelectAll()
            except Exception:
                pass

    # Image Preview Handlers

    def show_preview_message(self, message: str):
        """Show centered text in preview panel when no image is available."""
        self.preview_source_image = None
        self.image_preview_bitmap = None
        self.preview_placeholder_text = message
        self.image_preview_panel.SetMinSize((250, 250))
        self.image_preview_panel.SetInitialSize((250, 250))
        self.image_preview_panel.SetBackgroundColour(wx.Colour(235, 235, 235))
        self.image_preview_panel.Refresh()

    def _get_video_preview_frame(self, image_item: ImageItem) -> Optional[str]:
        """Return the first extracted frame path for a video item if available."""
        if image_item.item_type != "video":
            return None

        if not hasattr(image_item, 'extracted_frames') or not image_item.extracted_frames:
            return None

        # Use the first extracted frame as requested; mirror what users expect in the list.
        first_frame = image_item.extracted_frames[0]
        resolved = self.resolve_image_path(first_frame)
        return str(resolved)

    def update_preview_for_item(self, image_item: Optional[ImageItem]):
        """Update preview for selected item, with special handling for videos."""
        if not self.show_image_previews or image_item is None:
            return

        # Chat items have no associated image — show a placeholder
        if image_item.item_type == "chat":
            self.show_preview_message("Chat session")
            return

        if image_item.item_type == "video":
            frame_path = self._get_video_preview_frame(image_item)
            if frame_path:
                self.load_preview_image(frame_path)
            else:
                self.show_preview_message("Extract images from this video")
            return

        self.load_preview_image(image_item.file_path)

    def on_paint_preview(self, event):
        """Paint the image preview on the preview panel"""
        dc = wx.PaintDC(self.image_preview_panel)
        if self.image_preview_bitmap:
            panel_w, panel_h = self.image_preview_panel.GetClientSize()
            img_w, img_h = self.image_preview_bitmap.GetSize()
            x = max(0, (panel_w - img_w) // 2)
            y = max(0, (panel_h - img_h) // 2)
            dc.DrawBitmap(self.image_preview_bitmap, x, y)
        elif self.preview_placeholder_text:
            panel_w, panel_h = self.image_preview_panel.GetClientSize()
            font = dc.GetFont()
            font.SetPointSize(max(9, font.GetPointSize()))
            dc.SetFont(font)
            dc.SetTextForeground(wx.Colour(80, 80, 80))

            text = self.preview_placeholder_text
            text_w, text_h = dc.GetTextExtent(text)
            x = max(8, (panel_w - text_w) // 2)
            y = max(8, (panel_h - text_h) // 2)
            dc.DrawText(text, x, y)

    def on_preview_panel_resized(self, event):
        """Regenerate preview bitmap when panel size changes."""
        if self.preview_source_image is not None:
            self._refresh_preview_bitmap()
            self.image_preview_panel.Refresh()
        elif self.preview_placeholder_text:
            self.image_preview_panel.Refresh()
        event.Skip()

    def on_description_panel_resized(self, event):
        """Recompute preview bounds when the right-side panel changes size."""
        if self.preview_source_image is not None:
            self._refresh_preview_bitmap()
            self.image_preview_panel.Refresh()
        event.Skip()

    def _get_preview_target_bounds(self):
        """Get max preview bounds based on current layout space."""
        panel_parent = self.image_preview_panel.GetParent()
        parent_w, parent_h = panel_parent.GetClientSize()

        # Fill preview container while reserving a small margin for label/padding.
        max_w = max(250, parent_w - 16)
        max_h = max(250, parent_h - 42)
        return max_w, max_h

    def _refresh_and_paint_preview(self):
        """Deferred repaint: regenerate bitmap from source image then repaint the
        preview panel.  Called via wx.CallAfter so it runs after the current event
        processing chain completes, giving the panel its correct settled size."""
        if self.preview_source_image is not None:
            self._refresh_preview_bitmap()
        self.image_preview_panel.Refresh()

    def _refresh_preview_bitmap(self):
        """Scale source image to fit current preview panel without distortion."""
        if self.preview_source_image is None:
            self.image_preview_bitmap = None
            return

        max_w, max_h = self._get_preview_target_bounds()
        if max_w <= 1 or max_h <= 1:
            return

        src_w, src_h = self.preview_source_image.size
        if src_w <= 0 or src_h <= 0:
            self.image_preview_bitmap = None
            return

        try:
            from PIL import Image as PILImage
            resample = PILImage.Resampling.LANCZOS
        except Exception:
            resample = None

        # Small inset keeps image off the panel edge and avoids clipping artifacts.
        inner_padding = 8
        scale = min(max_w / src_w, max_h / src_h)
        new_w = max(1, int(src_w * scale))
        new_h = max(1, int(src_h * scale))

        if resample is not None:
            resized = self.preview_source_image.resize((new_w, new_h), resample)
        else:
            resized = self.preview_source_image.resize((new_w, new_h))

        # Fit panel tightly around bitmap to reduce visible whitespace for portrait images.
        panel_w = new_w + inner_padding
        panel_h = new_h + inner_padding
        self.image_preview_panel.SetMinSize((panel_w, panel_h))
        self.image_preview_panel.SetInitialSize((panel_w, panel_h))

        wx_image = wx.Image(new_w, new_h)
        wx_image.SetData(resized.tobytes())
        self.image_preview_bitmap = wx.Bitmap(wx_image)

    def resolve_image_path(self, file_path_str):
        """Resolve image path handling relative paths and moved workspaces"""
        path = Path(file_path_str)
        if path.exists():
            return path

        if self.workspace_file:
            ws_dir = Path(self.workspace_file).parent
            # Try relative to workspace
            try_rel = ws_dir / file_path_str
            if try_rel.exists(): return try_rel

            # Try filename in workspace dir
            try_flat = ws_dir / path.name
            if try_flat.exists(): return try_flat

            # Try common subfolders
            for sub in ['images', 'testimages', 'img']:
                try_sub = ws_dir / sub / path.name
                if try_sub.exists(): return try_sub

        return path

    def load_preview_image(self, file_path):
        """
        Load and display a preview thumbnail of the image.

        Args:
            file_path: Path to the image file to preview
        """
        # Skip loading if previews are disabled
        if not self.show_image_previews:
            return

        self.preview_placeholder_text = ""

        try:
            # Try to import PIL for image loading
            try:
                from PIL import Image
            except ImportError:
                # Fallback: PIL not available
                self.preview_source_image = None
                self.image_preview_bitmap = None
                self.preview_placeholder_text = ""
                self.image_preview_panel.SetBackgroundColour(wx.Colour(200, 200, 200))
                self.image_preview_panel.Refresh()
                return

            # Resolve path (handle moved workspaces)
            resolved_path = self.resolve_image_path(file_path)

            # Don't pre-check exists() for network paths - os.path.exists() can give
            # false negatives on network shares due to latency/caching.
            # Just try to load and fail silently if needed.
            with Image.open(resolved_path) as img:
                # Convert to RGB once and keep source for dynamic panel-fit scaling.
                self.preview_source_image = img.convert('RGB')

            self.image_preview_panel.SetBackgroundColour(wx.Colour(255, 255, 255))
            # Defer bitmap generation and repaint to after the current event processing
            # chain completes.  On macOS/Cocoa, Refresh() called during a listbox
            # selection event is suppressed by the OS's own redraws for the click.
            # wx.CallAfter runs after all pending events are drained, guaranteeing
            # the panel has its final settled dimensions and our paint wins.
            wx.CallAfter(self._refresh_and_paint_preview)

        except Exception as e:
            # If image can't be loaded, silently show grey placeholder
            # (No error dialogs for missing files, network errors, corrupt images, etc.)
            self.preview_source_image = None
            self.image_preview_bitmap = None
            self.preview_placeholder_text = ""
            self.image_preview_panel.SetBackgroundColour(wx.Colour(200, 200, 200))
            wx.CallAfter(self.image_preview_panel.Refresh)

    def on_import_workflow(self, event):
        """Import descriptions from a completed workflow directory."""
        progress_dlg = None
        try:
            workflow_dir = select_directory_dialog(
                self,
                "Select Workflow Directory (e.g., wf_...)"
            )

            if not workflow_dir:
                return

            workflow_path = Path(workflow_dir)
            desc_file = workflow_path / "descriptions" / "image_descriptions.txt"
            if not desc_file.exists():
                show_error(
                    self,
                    "Not a valid workflow directory.\n\n"
                    "Expected: descriptions/image_descriptions.txt\n\n"
                    f"Selected: {workflow_dir}"
                )
                return

            if not self.workspace:
                self.workspace = ImageWorkspace(new_workspace=True)

            progress_dlg = wx.ProgressDialog(
                "Importing Workflow",
                "Reading workflow descriptions...",
                maximum=100,
                parent=self,
                style=wx.PD_APP_MODAL | wx.PD_AUTO_HIDE
            )

            mapping_file = workflow_path / "descriptions" / "file_path_mapping.json"
            file_mapping = {}
            if mapping_file.exists():
                with open(mapping_file, 'r', encoding='utf-8') as f:
                    file_mapping = json.load(f)

            with open(desc_file, 'r', encoding='utf-8') as f:
                content = f.read()

            entry_pattern = re.compile(
                r"File:\s*(.+?)\r?\n"
                r"Provider:\s*(.*?)\r?\n"
                r"Model:\s*(.*?)\r?\n"
                r"Prompt Style:\s*(.*?)\r?\n"
                r"Description:\s*([\s\S]*?)(?:\r?\n-{4,}|$)",
                re.MULTILINE
            )
            entries = entry_pattern.findall(content)

            if not entries:
                blocks = re.split(r'\r?\n-{40,}\r?\n', content)
                for block in blocks:
                    if not block.strip():
                        continue
                    file_match = re.search(r'^File:\s*(.+?)$', block, re.MULTILINE)
                    provider_match = re.search(r'^Provider:\s*(.+?)$', block, re.MULTILINE)
                    model_match = re.search(r'^Model:\s*(.+?)$', block, re.MULTILINE)
                    prompt_match = re.search(r'^Prompt Style:\s*(.+?)$', block, re.MULTILINE)
                    desc_start = block.find('Description:')
                    if file_match and desc_start != -1:
                        entries.append((
                            file_match.group(1).strip(),
                            provider_match.group(1).strip() if provider_match else "",
                            model_match.group(1).strip() if model_match else "",
                            prompt_match.group(1).strip() if prompt_match else "",
                            block[desc_start + 12:].strip()
                        ))

            imported = 0
            duplicates = 0
            missing = 0
            total_entries = len(entries)

            if progress_dlg:
                progress_dlg.Update(10, "Parsing descriptions...")

            for idx, entry in enumerate(entries):
                file_path_str, provider_val, model_val, prompt_val, desc_text = entry
                file_path_str = file_path_str.strip()
                desc_text = desc_text.strip()

                resolved_path = None
                if file_mapping:
                    for temp_path, orig_path in file_mapping.items():
                        if temp_path in file_path_str or Path(temp_path).name == Path(file_path_str).name:
                            resolved_path = Path(orig_path)
                            break

                if not resolved_path:
                    candidate = Path(file_path_str)
                    if candidate.exists():
                        resolved_path = candidate
                    else:
                        for subdir in ['converted_images', 'extracted_frames']:
                            test_path = workflow_path / subdir / Path(file_path_str).name
                            if test_path.exists():
                                resolved_path = test_path
                                break

                if not resolved_path or not resolved_path.exists():
                    missing += 1
                    continue

                item = self.workspace.items.get(str(resolved_path))
                if item:
                    desc_exists = any(d.text == desc_text for d in item.descriptions)
                    if desc_exists:
                        duplicates += 1
                        continue
                else:
                    item = ImageItem(str(resolved_path))
                    self.workspace.add_item(item)

                desc = ImageDescription(
                    text=desc_text,
                    model=model_val.strip() if model_val else "unknown",
                    prompt_style=prompt_val.strip() if prompt_val else "",
                    provider=provider_val.strip() if provider_val else "",
                    custom_prompt=""
                )
                item.add_description(desc)
                imported += 1

                if progress_dlg and total_entries:
                    pct = 10 + int(((idx + 1) / total_entries) * 80)
                    progress_dlg.Update(min(pct, 95), f"Imported {imported} of {total_entries}...")

            if progress_dlg:
                progress_dlg.Update(97, "Updating workspace...")

            self.workspace.imported_workflow_dir = str(workflow_path)
            self.workspace.mark_modified()
            self.mark_modified()
            self.refresh_image_list()

            if progress_dlg:
                progress_dlg.Update(100, "Complete!")
                progress_dlg.Destroy()
                progress_dlg = None

            summary = (
                "Import Complete\n\n"
                f"Imported: {imported}\n"
                f"Duplicates: {duplicates}\n"
                f"Missing Files: {missing}\n\n"
                f"Workflow: {workflow_path.name}"
            )
            show_info(self, summary)

        except Exception as e:
            if progress_dlg:
                progress_dlg.Destroy()
            show_error(self, f"Error importing workflow:\n{str(e)}")

    def on_import_from_idt_project(self, event):
        """Import descriptions from an idt_core project (.idt/ mirror directory).

        Lets the user open images that were described via 'idt describe' into the
        GUI for viewing, browsing, and chat.
        """
        if self._refuse_workspace_change():
            return
        try:
            from idt_core.project import Project
            from idt_core.image_item import ImageItem as IdtImageItem
        except ImportError:
            show_error(self, "idt_core is not available in this build.\n"
                             "This feature requires idt_core to be installed.")
            return

        source_dir = select_directory_dialog(
            self,
            "Select the image folder (the idt project's source directory)"
        )
        if not source_dir:
            return

        source_path = Path(source_dir)
        idt_dir = source_path.parent / (source_path.name + ".idt")
        if not idt_dir.exists():
            # Try as the .idt/ dir itself
            if source_path.name.endswith(".idt") and source_path.exists():
                idt_dir = source_path
                source_path = source_path.parent / source_path.stem
            else:
                show_error(
                    self,
                    f"No idt project found for that folder.\n\n"
                    f"Expected: {idt_dir}\n\n"
                    "Run 'idt describe <folder>' first to create the project."
                )
                return

        try:
            project = Project.open(source_path)
        except Exception as exc:
            show_error(self, f"Could not open idt project:\n{exc}")
            return

        # Reads a sidecar per image off disk — the expensive part of an import,
        # and it was outside the busy cursor entirely. Length is unknown until
        # the generator is drained, so this stage reports a running count.
        def _load_described(progress_cb):
            out = []
            for idt_item in project.described():
                out.append(idt_item)
                progress_cb(len(out), 0, Path(str(idt_item.source_path)).name)
            return out

        described = self._run_with_progress("Reading idt project", 0, _load_described)
        if not described:
            show_warning(self, f"No described images found in:\n{idt_dir}\n\nRun 'idt describe <folder>' to generate descriptions.")
            return

        if not self.workspace:
            self.workspace = ImageWorkspace(new_workspace=True)

        imported = 0
        duplicates = 0

        with wx.BusyCursor():
            for idt_item in described:
                file_path = str(idt_item.source_path)

                # Create or retrieve GUI workspace item
                if file_path not in self.workspace.items:
                    gui_item = ImageItem(file_path=file_path)
                    self.workspace.items[file_path] = gui_item
                else:
                    gui_item = self.workspace.items[file_path]

                existing_ts = {d.created for d in gui_item.descriptions}

                for idt_desc in idt_item.descriptions:
                    if idt_desc.timestamp in existing_ts:
                        duplicates += 1
                        continue

                    token_usage = {}
                    if idt_desc.input_tokens:
                        token_usage["prompt_tokens"] = idt_desc.input_tokens
                    if idt_desc.output_tokens:
                        token_usage["completion_tokens"] = idt_desc.output_tokens

                    metadata = {}
                    if idt_item.metadata:
                        metadata = dict(idt_item.metadata)
                    if idt_desc.metadata_context:
                        metadata["prompt_context"] = idt_desc.metadata_context

                    gui_desc = ImageDescription(
                        text=idt_desc.text,
                        provider=idt_desc.provider or "",
                        model=idt_desc.model or "",
                        created=idt_desc.timestamp or "",
                        prompt_style=idt_desc.prompt_name or "",
                        metadata=metadata,
                        token_usage=token_usage if token_usage else {},
                    )
                    gui_item.descriptions.append(gui_desc)
                    imported += 1

        # Update directories list if not already tracked
        if str(source_path) not in (self.workspace.directory_paths or []):
            if not self.workspace.directory_paths:
                self.workspace.directory_paths = []
            self.workspace.directory_paths.append(str(source_path))
            self.workspace.directory_path = str(source_path)

        self.refresh_image_list()

        show_info(self,
            f"Import complete.\n\n"
            f"Imported: {imported} description(s)\n"
            f"Duplicates skipped: {duplicates}\n"
            f"Total images with descriptions: {len([i for i in self.workspace.items.values() if i.descriptions])}\n\n"
            f"Source: {source_path}"
        )

    def on_open_workflow_result(self, event):
        """Open a workflow directory in Viewer Mode"""
        dlg = wx.DirDialog(self, "Select Workflow Directory to View",
                          style=wx.DD_DEFAULT_STYLE | wx.DD_DIR_MUST_EXIST)

        if dlg.ShowModal() == wx.ID_OK:
            path = Path(dlg.GetPath())
            self.switch_mode('viewer', path)
        dlg.Destroy()

    def on_load_directory(self, event):
        """Load a directory of images"""
        try:
            if DirectorySelectionDialog:
                existing_dirs = self.workspace.get_all_directories() if self.workspace else []
                dlg = DirectorySelectionDialog(existing_dirs, self)

                if dlg.ShowModal() == wx.ID_OK:
                    selection = dlg.get_selection()
                    dlg.Destroy()

                    if (not selection['add_to_existing']
                            and self._refuse_workspace_change()):
                        return
                    if selection['add_to_existing'] and not self.workspace:
                        self.workspace = ImageWorkspace(new_workspace=True)
                    elif not selection['add_to_existing']:
                        # Clear existing workspace
                        self.workspace = ImageWorkspace(new_workspace=True)

                    self.load_directory(
                        selection['directory'],
                        recursive=selection['recursive'],
                        append=selection['add_to_existing']
                    )
                else:
                    dlg.Destroy()
            else:
                dir_path = select_directory_dialog(self, "Select Image Directory")
                if dir_path and not self._refuse_workspace_change():
                    self.workspace = ImageWorkspace(new_workspace=True)
                    self.load_directory(dir_path)
        except Exception as e:
            show_error(self, f"Error loading directory:\n{str(e)}")

    def on_load_from_url(self, event=None):
        """Load images from a URL"""
        from workers_wx import WebImageDownloader, DownloadProcessingWorker

        # Check if WebImageDownloader is available
        if WebImageDownloader is None:
            show_error(self, "URL download functionality not available.\n"
                              "Missing required libraries (BeautifulSoup4).")
            return

        # Check if dialog is available
        if DownloadSettingsDialog is None:
            show_error(self, "Download settings dialog not available.")
            return

        # One job at a time: a download and a batch share the progress window.
        if self._refuse_if_batch_busy():
            return

        # Show settings dialog
        dialog = DownloadSettingsDialog(self)
        if dialog.ShowModal() != wx.ID_OK:
            dialog.Destroy()
            return

        settings = dialog.get_settings()
        dialog.Destroy()

        # Ensure we have a saved bundle before downloading
        if not self.workspace_file:
            proposed_name = propose_workspace_name_from_url(settings['url'])
            if not self._prompt_and_create_bundle("Save Workspace for Downloads", proposed_name):
                return  # user cancelled

        download_dir = self._derived_dir("downloads")

        # If the user wants to process images after download, let them pick
        # the provider, model and prompt now — before the download begins —
        # so they don't have to wait until the images arrive.
        if settings.get('process_after') and ProcessingOptionsDialog:
            proc_dialog = ProcessingOptionsDialog(
                self.config,
                cached_ollama_models=self.cached_ollama_models,
                parent=self,
                on_apply=self._persist_processing_options
            )
            if proc_dialog.ShowModal() == wx.ID_OK:
                settings['processing_options'] = proc_dialog.get_config()
            else:
                # User cancelled: still download, just skip auto-processing
                settings['process_after'] = False
                settings['processing_options'] = None
            proc_dialog.Destroy()

        # Store settings for workflow completion handler
        self.current_download_settings = settings

        # Show progress dialog
        if BatchProgressDialog:
            self._batch_active = True
            self._start_batch_meters()
            self.batch_progress_dialog = BatchProgressDialog(
                self,
                total_images=settings.get('max_images', 100) if settings.get('max_images') else 100
            )
            self.batch_progress_dialog.stop_question = (
                "Stop downloading?\n\nPictures already downloaded are kept.")
            self.batch_progress_dialog.pause_button.Enable(False)   # a download can't pause
            self.batch_progress_dialog.Show()
            self.show_batch_progress_item.Enable(True)

        # Start worker thread (store as instance variable to prevent GC)
        self.download_worker = DownloadProcessingWorker(
            self,
            settings['url'],
            download_dir,
            settings
        )
        try:
            self.download_worker.start()
        except RuntimeError as exc:          # no thread to be had
            self._on_download_failed(str(exc))
            return

        # Show progress in status bar
        self.SetStatusText(f"Downloading images from {settings['url']}...", 0)

    def load_directory(self, dir_path, recursive=False, append=False):
        """Load images from directory using async scanning for network share performance

        Args:
            dir_path: Path to directory
            recursive: If True, search subdirectories
            append: If True, add to existing workspace. If False, create new workspace.
        """
        if not append and self._refuse_workspace_change():
            return
        try:
            dir_path = Path(dir_path)
            if not dir_path.exists():
                show_error(self, f"Directory not found: {dir_path}")
                return

            # Stop any existing scan
            if self.scan_worker:
                self.scan_worker.stop()
                self.scan_worker = None

            # Create new workspace if not appending
            if not append:
                self.workspace = ImageWorkspace(new_workspace=True)

            # Add directory to workspace
            self.workspace.add_directory(str(dir_path))

            # Persist recursive flag so Refresh Folder from Disk can reuse the same setting
            if hasattr(self.workspace, 'directory_scan_recursive'):
                self.workspace.directory_scan_recursive[str(dir_path.resolve())] = recursive

            # Update status bar to show scanning in progress
            self.SetStatusText(f"Scanning {dir_path.name}...", 0)
            self.SetStatusText("0 files found", 1)

            # The scan already runs on a worker thread, but its only feedback was
            # the status bar — which fires no accessibility notification, so with
            # a screen reader a multi-minute network scan is completely silent and
            # reads as a hang. Show the progress dialog instead. The file count is
            # unknown until the scan finishes, so this stage runs in unknown-total
            # mode (running count, pulsing gauge).
            if not self._progress_window_in_use():
                self._ensure_progress_dialog({}, 0)
                self._begin_stage(f"Scanning {dir_path.name}", 0)

            # Start async directory scan
            self.scan_worker = DirectoryScanWorker(
                parent_window=self,
                directory_path=dir_path,
                batch_size=50,  # Send files in batches of 50
                recursive=recursive
            )
            self.scan_worker.start()

            # Note: Actual file loading happens in on_files_discovered event handler
            # UI updates will be progressive as batches arrive

        except Exception as e:
            show_error(self, f"Error loading directory:\n{e}")

    def _start_batch_meters(self, options: Optional[dict] = None):
        """A new batch starts its token totals and cost meter from nothing.

        With ``options``, the batch window's Provider, Model and Prompt rows
        come from them too; a resumed batch otherwise showed the previous
        batch's provider beside its own costs (#507 review).

        Every place that opens a new batch window calls this. Resuming a batch,
        a download and auto-processing frames didn't, so the meter carried the
        previous batch's cost and picture count: the average opened at the old
        batch's figure and drifted for many pictures before it was right, and
        the projected cost included the old batch's spending.
        """
        self._token_records = []
        self._cost_meter = CostMeter()
        if options:
            self._batch_provider = options.get('provider', '') or ''
            self._batch_model = options.get('model', '') or ''
            self._batch_prompt = options.get('prompt_style', '') or ''
            try:
                from ai_providers import provider_uses_prompt
            except ImportError:
                from imagedescriber.ai_providers import provider_uses_prompt
            if self._batch_provider and not provider_uses_prompt(self._batch_provider):
                # No prompt to show: the progress window leaves the line out
                # rather than name a style the provider never sees.
                self._batch_prompt = ''

    def _meter_picture(self, event, metadata: dict) -> None:
        """Add one finished picture to the batch's token totals and cost meter.

        Counted when it's the batch's own and reported tokens; the run log
        uses the same test (input plus output over 0), so the two agree.
        """
        in_t = metadata.get('input_tokens', 0) or 0
        out_t = metadata.get('output_tokens', 0) or 0
        if in_t + out_t <= 0 or not self._counts_toward_batch(getattr(event, 'batch', None)):
            return
        # Priced once, here, and added to the running total.
        before, priced = self._cost_meter.cost, self._cost_meter.priced
        self._cost_meter.add(event.provider, event.model, in_t, out_t)
        self._token_records.append({
            'input': in_t,
            'output': out_t,
            'total': metadata.get('total_tokens', 0) or in_t + out_t,
            'name': Path(event.file_path).name,
            'description': event.description or '',
            # None when this picture has no per-token price.
            'cost': (self._cost_meter.cost - before
                     if self._cost_meter.priced > priced else None),
        })

    def _counts_toward_batch(self, batch) -> bool:
        """Is this finished picture part of the batch the window is showing?

        A picture processed with P, a follow-up question or an auto-rename can
        finish during a batch. Their cost went into the batch's meter, and as
        one more priced picture it raised the average multiplied into the
        projection (#507 review). A stopped batch's last picture counts only
        while no newer batch has started.
        """
        if batch is None:
            return False
        if batch is self.batch_worker:
            return True
        return self.batch_worker is None and batch is self._stopping_worker

    def _compute_token_stats(self):
        """Compute aggregate token usage stats from the current batch's records.

        Returns a dict suitable for passing to BatchProgressDialog.update_progress()
        as the ``token_stats`` keyword argument, or None when no token data has
        been collected yet (e.g. Ollama without token reporting, or batch not
        yet started).
        """
        if not self._token_records:
            return None
        n = len(self._token_records)
        avg_in = round(sum(r['input'] for r in self._token_records) / n)
        avg_out = round(sum(r['output'] for r in self._token_records) / n)
        avg_total = round(sum(r['total'] for r in self._token_records) / n)
        total = sum(r['total'] for r in self._token_records)
        peak = max(self._token_records, key=lambda r: r['total'])
        priced = [r for r in self._token_records if r.get('cost') is not None]
        priciest = max(priced, key=lambda r: r['cost']) if priced else None
        # The cost meter: list prices from idt_core.pricing, the same table
        # `idt stats` uses, totalled as each picture finished.
        meter = self._cost_meter.reading()
        return {
            'avg_input': avg_in,
            'avg_output': avg_out,
            'avg_total': avg_total,
            'total': total,
            'peak_total': peak['total'],
            'peak_name': peak['name'],
            'peak_description': peak.get('description', ''),
            'priciest_name': priciest['name'] if priciest else None,
            'priciest_cost': priciest['cost'] if priciest else None,
            'priciest_description': priciest.get('description', '') if priciest else '',
            'cost': meter['cost'],
            'avg_cost': meter['avg'],
            'cost_note': meter['note'],
        }

    def _tree_label(self, file_path, item):
        """Return the label shown in the tree for a single item."""
        # Chat items use their display_name directly — file_path is not a real filesystem path
        if item.item_type == "chat":
            return item.display_name or file_path
        base_name = Path(file_path).name
        prefix_parts = []

        # 0. Missing file indicator (highest priority — shows before desc count)
        if getattr(item, 'is_missing', False):
            prefix_parts.append("[!]")

        # 1. Description count
        desc_count = len(item.descriptions)
        if desc_count > 0:
            prefix_parts.append(f"d{desc_count}")

        # 2. Processing indicator (P)
        if file_path in self.processing_items:
            prefix_parts.append("P")
        # Phase 6: Batch processing state indicators
        elif hasattr(item, 'processing_state') and item.processing_state:
            if item.processing_state == "paused":
                prefix_parts.append("!")  # Paused
            elif item.processing_state == "failed":
                prefix_parts.append("X")  # Failed
            elif item.processing_state == "pending":
                prefix_parts.append(".")  # Pending

        # 3. Video extraction status
        if item.item_type == "video" and hasattr(item, 'extracted_frames') and item.extracted_frames:
            frame_count = len(item.extracted_frames)
            prefix_parts.append(f"E{frame_count}")

        if prefix_parts:
            return "".join(prefix_parts) + " " + base_name
        return base_name

    def refresh_image_label(self, file_path):
        """Update one item's label in the image list, without a rebuild.

        refresh_image_list rebuilds the whole tree: 10 seconds for a
        12,906-item workspace, on the UI thread, so every P on one picture
        froze the window ("Not Responding") as the Process dialog closed and
        again when the description came back (Kelly, 11/18/2026). A change to
        one item (its description count, the P while it's processing, failed)
        only needs that item's label. The rebuild is kept for a change in
        whether the item shows: under Undescribed Only, a picture that has
        just been described has to leave the list; a picture that should show
        and isn't in the tree has to arrive.
        """
        if not self.workspace or file_path not in self.workspace.items:
            self.refresh_image_list()
            return
        item = self.workspace.items[file_path]
        node = getattr(self, '_tree_nodes', {}).get(file_path)
        should_show = self._passes_list_filters(item)
        if not should_show and node is None:
            return          # hidden before and after: nothing to update
        if not (should_show and node is not None):
            self.refresh_image_list()   # it appears or disappears
            return
        try:
            label = self._tree_label(file_path, item)
            if self.image_list.GetItemText(node) != label:
                self.image_list.SetItemText(node, label)
        except Exception:
            # wx reports a bad item id with wx.wxAssertionError, an
            # AssertionError; whatever went wrong, a rebuild is correct.
            self.refresh_image_list()

    def _passes_list_filters(self, item) -> bool:
        """Whether the image list shows ``item`` under the View filter and
        search, by the same rules refresh_image_list applies."""
        if item.item_type == "chat":
            shown = self.current_filter in ("all", "chats")
        elif self.current_filter == "chats":
            shown = False
        elif self.current_filter == "described":
            shown = bool(item.descriptions)
        elif self.current_filter == "undescribed":
            shown = not item.descriptions
        elif self.current_filter == "videos":
            shown = item.item_type in ("video", "extracted_frame")
        else:
            shown = True
        if shown and self.search_filter_text:
            shown = self._matches_search(item, self.search_filter_text)
        return shown

    def _tree_lacks_any(self, paths) -> bool:
        """True if the tree may be missing one of ``paths`` (a rebuild is
        needed to show it). An active search always counts: what it shows
        depends on more than the paths."""
        if self.search_filter_text:
            return True
        shown = getattr(self, '_tree_nodes', {})
        return any(fp not in shown for fp in paths)

    def refresh_image_list(self):
        """Refresh the image list display with videos and extracted frames grouped"""
        # PERFORMANCE DIAGNOSTIC: Track how long this takes
        start_time = time.time()

        # Ensure the hidden root exists (it is removed by DeleteAllItems).
        # Returns the root TreeItemId (creating it if necessary).
        def _get_or_create_root():
            root = self.image_list.GetRootItem()
            if not root.IsOk():
                self._image_tree_root = self.image_list.AddRoot("Images")
                return self._image_tree_root
            return root

        # Guard against no workspace
        if not self.workspace or not self.workspace.items:
            self.image_list.DeleteAllItems()
            self._tree_nodes = {}   # node ids die with DeleteAllItems
            _get_or_create_root()
            return

        # PRESERVE STATE: Remember currently selected file path and which
        # video nodes the user has expanded/collapsed.
        current_item = self.image_list.GetSelection()
        current_file_path = None
        current_folder = None    # the selected folder's path, kept across the rebuild (#497)
        if current_item.IsOk():
            current_file_path = self.image_list.GetItemData(current_item)
            if current_file_path is None:
                current_folder = self._folder_path_of(current_item)

        # Track expanded state of video nodes and folder nodes so we can restore
        # it after rebuild.  Key = file_path for video nodes, subfolder path string
        # for folder nodes.  We never auto-expand anything — only the user can
        # open/close nodes (good for accessibility: no surprise tree mutations on focus).
        expanded_videos = set()    # file paths of video nodes the user has expanded
        expanded_folders = set()   # subfolder strings the user has expanded
        root = self.image_list.GetRootItem()
        if root.IsOk():
            child, cookie = self.image_list.GetFirstChild(root)
            while child.IsOk():
                data = self.image_list.GetItemData(child)
                if data is None:
                    # Folder node — data is a subfolder string stored as the label text
                    if self.image_list.IsExpanded(child):
                        expanded_folders.add(self.image_list.GetItemText(child))
                elif data and self.image_list.IsExpanded(child):
                    expanded_videos.add(data)
                child, cookie = self.image_list.GetNextChild(root, cookie)

        # Rebuild tree from scratch
        self.image_list.DeleteAllItems()
        root = _get_or_create_root()
        # file path -> its tree node, so refresh_image_label can relabel one
        # item without rebuilding the tree. Node ids die with DeleteAllItems,
        # so the map is rebuilt here every time.
        self._tree_nodes = {}

        new_selection_item = None

        # Separate items into categories
        videos = []
        frames = {}  # parent_video -> list of frames
        regular_images = []
        chat_items = []  # items with item_type == "chat"

        for file_path, item in self.workspace.items.items():
            if item.item_type == "video":
                videos.append((file_path, item))
            elif item.item_type == "extracted_frame":
                parent = item.parent_video
                if parent not in frames:
                    frames[parent] = []
                frames[parent].append((file_path, item))
            elif item.item_type == "chat":
                chat_items.append((file_path, item))
            else:
                regular_images.append((file_path, item))

        # Helper function to get datetime for sorting (EXIF date with fallback to mtime)
        # PERFORMANCE: Use cached dates from ImageItem to avoid repeated EXIF extraction over network shares
        def get_sort_date(file_path):
            """Get datetime for sorting: cached exif_datetime → cached mtime → extract if missing → epoch fallback

            CRITICAL FOR PERFORMANCE: During initial load from network share, SKIP EXIF extraction!
            Use mtime for initial sort (instant), then extract EXIF in background later.
            """
            # Chat URIs (e.g. "chat:chat_1234") are not filesystem paths — guard here
            if isinstance(file_path, str) and file_path.startswith('chat:'):
                if file_path in self.workspace.items:
                    chat_it = self.workspace.items[file_path]
                    if chat_it.descriptions:
                        try:
                            return datetime.fromisoformat(chat_it.descriptions[0].created)
                        except Exception:
                            pass
                return datetime.fromtimestamp(0)
            try:
                # Check if we have cached data in the workspace item
                if file_path in self.workspace.items:
                    item = self.workspace.items[file_path]

                    # Try cached EXIF datetime first (fastest - no I/O)
                    if item.exif_datetime:
                        try:
                            return datetime.fromisoformat(item.exif_datetime)
                        except Exception:
                            pass  # Invalid cached date, proceed to mtime

                    # Use cached mtime (fast - already extracted during scan)
                    if item.file_mtime:
                        return datetime.fromtimestamp(item.file_mtime)

                    # SKIP EXIF extraction during initial load of 1000+ files!
                    # It takes minutes over network shares. Just use epoch for now.
                    # We can add a background task later to extract EXIF and re-sort.

                # Last resort: epoch time (sorts to beginning)
                return datetime.fromtimestamp(0)
            except Exception:
                # Last resort: epoch time
                return datetime.fromtimestamp(0)

        # Sort all categories by EXIF date (oldest first)
        videos.sort(key=lambda x: get_sort_date(x[0]))
        regular_images.sort(key=lambda x: get_sort_date(x[0]))
        for parent in frames:
            # Sort frames by their timestamp in filename (video_5.00s.jpg)
            # This keeps them in extraction order
            frames[parent].sort(key=lambda x: x[0])

        # Combine and sort videos + regular images together by date
        mixed_items = videos + regular_images
        mixed_items.sort(key=lambda x: get_sort_date(x[0]))

        # When filter is "chats", skip the entire mixed_items/subfolder section
        _show_mixed = (self.current_filter != "chats")

        _build_display_name = self._tree_label

        def _extract_timestamp(frame_path):
            """Extract numeric timestamp from a frame filename like 'video_10.00s.jpg'."""
            try:
                match = re.search(r'_(\d+\.?\d*)s\.', Path(frame_path).name)
                if match:
                    return float(match.group(1))
            except Exception:
                pass
            try:
                return Path(frame_path).stat().st_mtime
            except Exception:
                return 0

        # Build the tree: folder nodes group items by subfolder, with videos
        # nested one level deeper inside those groups (or at root for root-level items).
        # Extracted frames are children of their parent video node.
        # Folder nodes are NEVER auto-expanded — only the user controls expand/collapse.
        type_filter_count = 0  # items passing the type filter (before text search)
        displayed_count = 0

        # Group mixed_items by subfolder.  Order of subfolders follows the first
        # item encountered (i.e. chronological within each group since mixed_items
        # is already sorted by date).
        from collections import OrderedDict
        subfolder_groups: OrderedDict = OrderedDict()  # subfolder_str -> [(file_path, item)]
        if _show_mixed:
            for file_path, item in mixed_items:
                key = item.subfolder or ""  # "" = root level
                if key not in subfolder_groups:
                    subfolder_groups[key] = []
                subfolder_groups[key].append((file_path, item))

        # Build subfolder_key → absolute_path mapping for the right-click Refresh feature.
        # For each known subfolder, we derive its absolute path from the first item in that
        # group and also populate intermediate parent folder paths.
        # Example: subfolder_key="Photos/2024/Beach", first_file="/Users/k/Photos/2024/Beach/img.jpg"
        #   i=0  → "Photos"       = parents[2] = "/Users/k/Photos"
        #   i=1  → "Photos/2024"  = parents[1] = "/Users/k/Photos/2024"
        #   i=2  → "Photos/2024/Beach" = parents[0] = "/Users/k/Photos/2024/Beach"
        self._folder_abs_paths: dict = {}
        for _sf_key, _sf_items in subfolder_groups.items():
            if not _sf_key or not _sf_items:
                continue
            _first_file = _sf_items[0][0]
            _sf_parts = Path(_sf_key).parts
            for _i in range(len(_sf_parts)):
                _acc = str(Path(*_sf_parts[:_i + 1]))
                if _acc not in self._folder_abs_paths:
                    _depth_diff = len(_sf_parts) - (_i + 1)
                    try:
                        _abs_dir = str(Path(_first_file).parents[_depth_diff])
                        self._folder_abs_paths[_acc] = _abs_dir
                    except IndexError:
                        pass

        # Map of subfolder string -> tree node (created lazily as items are added)
        folder_nodes: dict = {}

        def _get_or_create_folder_node(subfolder: str):
            """Return (or create) the folder node for the given subfolder path.
            Folder nodes use SetItemData(None) so on_image_selected ignores them.
            The subfolder string is used as the label (last component for nested paths).
            """
            if subfolder in folder_nodes:
                return folder_nodes[subfolder]
            # For nested paths like "Vacation/Beach", create parents first
            parts = Path(subfolder).parts
            parent_node = root
            accumulated = ""
            for part in parts:
                accumulated = str(Path(accumulated) / part) if accumulated else part
                if accumulated not in folder_nodes:
                    node = self.image_list.AppendItem(parent_node, part)
                    self.image_list.SetItemData(node, None)  # None = folder node
                    # Restore user's expand state; never auto-expand
                    if accumulated in expanded_folders:
                        self.image_list.Expand(node)
                    folder_nodes[accumulated] = node
                parent_node = folder_nodes[accumulated]
            return folder_nodes[subfolder]

        # Folder nodes first, loose root-level items after -- the convention
        # every file browser uses, and load-bearing here.
        #
        # subfolder_groups is ordered by first appearance in date-sorted
        # mixed_items, so a workspace whose videos happen to be older than its
        # photos rendered all of them at the root BEFORE creating the folder
        # node. In a real 539-item bundle that put the source folder at
        # position 30 of 30, below 29 videos and off the bottom of the tree.
        # The node existed and held all 195 images; you simply could not see it
        # without scrolling past everything else, which reads exactly like the
        # missing-folder-node bug this was supposed to have fixed.
        ordered_groups = (
            [(k, v) for k, v in subfolder_groups.items() if k]
            + [(k, v) for k, v in subfolder_groups.items() if not k]
        )

        for subfolder_key, items_in_group in ordered_groups:
            parent_node = _get_or_create_folder_node(subfolder_key) if subfolder_key else root

            for file_path, item in items_in_group:
                # Apply type filter
                if self.current_filter == "described":
                    if not item.descriptions:
                        continue
                elif self.current_filter == "undescribed":
                    if item.descriptions:
                        continue
                elif self.current_filter == "videos":
                    if item.item_type not in ["video", "extracted_frame"]:
                        continue

                type_filter_count += 1

                # Apply text search filter if active
                if self.search_filter_text and not self._matches_search(item, self.search_filter_text):
                    continue

                display_name = _build_display_name(file_path, item)
                # Video items are containers (may have extracted-frame children).
                # Regular images are always leaves — using AppendLeafItem prevents
                # NSOutlineView from showing spurious expand triangles on macOS.
                # On Windows (wx.TreeCtrl) both methods behave identically.
                _append_leaf = getattr(self.image_list, 'AppendLeafItem',
                                       self.image_list.AppendItem)
                if item.item_type == "video":
                    tree_item = self.image_list.AppendItem(parent_node, display_name)
                else:
                    tree_item = _append_leaf(parent_node, display_name)
                self.image_list.SetItemData(tree_item, file_path)
                self._tree_nodes[file_path] = tree_item
                displayed_count += 1

                if current_file_path and file_path == current_file_path:
                    new_selection_item = tree_item

                # Add extracted frames as children if this is a video
                if item.item_type == "video" and file_path in frames:
                    sorted_frame_paths = sorted(
                        (fp for fp, _ in frames[file_path]),
                        key=_extract_timestamp
                    )
                    frames_added = 0
                    for frame_path in sorted_frame_paths:
                        frame_item_obj = self.workspace.items.get(frame_path)
                        if frame_item_obj is None:
                            continue

                        # Apply type filter for frames
                        if self.current_filter == "described":
                            if not frame_item_obj.descriptions:
                                continue
                        elif self.current_filter == "undescribed":
                            if frame_item_obj.descriptions:
                                continue

                        type_filter_count += 1

                        if self.search_filter_text and not self._matches_search(frame_item_obj, self.search_filter_text):
                            continue

                        frame_display = _build_display_name(frame_path, frame_item_obj)
                        _append_frame = getattr(self.image_list, 'AppendLeafItem',
                                                self.image_list.AppendItem)
                        frame_node = _append_frame(tree_item, frame_display)
                        self.image_list.SetItemData(frame_node, frame_path)
                        self._tree_nodes[frame_path] = frame_node
                        displayed_count += 1
                        frames_added += 1

                        if current_file_path and frame_path == current_file_path:
                            new_selection_item = frame_node

                    # Restore video expand state (never auto-expand)
                    if frames_added > 0 and file_path in expanded_videos:
                        self.image_list.Expand(tree_item)

        # Prune folder nodes that ended up with zero visible children (all filtered out)
        pruned = set()
        for subfolder_str, folder_node in list(folder_nodes.items()):
            if folder_node.IsOk() and not self.image_list.ItemHasChildren(folder_node):
                self.image_list.Delete(folder_node)
                pruned.add(subfolder_str)

        # A folder that was selected stays selected, so P on a folder doesn't
        # land back at the top of the tree when the batch ends (#501 review).
        if (new_selection_item is None and current_folder in folder_nodes
                and current_folder not in pruned):
            new_selection_item = folder_nodes[current_folder]

        # Add "Chats" section when filter is "all" or "chats"
        if self.current_filter in ("all", "chats") and chat_items:
            # Sort chats oldest first
            chat_items.sort(key=lambda x: get_sort_date(x[0]))
            chats_node = self.image_list.AppendItem(root, "Chats")
            self.image_list.SetItemData(chats_node, None)  # None = folder-like node
            _append_leaf_fn = getattr(self.image_list, 'AppendLeafItem', self.image_list.AppendItem)
            for file_path, item in chat_items:
                if self.search_filter_text and not self._matches_search(item, self.search_filter_text):
                    continue
                display_name = _build_display_name(file_path, item)
                chat_node = _append_leaf_fn(chats_node, display_name)
                self.image_list.SetItemData(chat_node, file_path)
                self._tree_nodes[file_path] = chat_node
                displayed_count += 1
                type_filter_count += 1
                if current_file_path and file_path == current_file_path:
                    new_selection_item = chat_node
            # Always auto-expand the Chats node so sessions are visible
            if self.image_list.ItemHasChildren(chats_node):
                self.image_list.Expand(chats_node)
            else:
                # All chats filtered out — remove the empty node
                self.image_list.Delete(chats_node)

        # Update label with result count when text search is active
        if hasattr(self, 'image_list_label'):
            if self.search_filter_text:
                self.image_list_label.SetLabel(f"Images ({displayed_count} of {type_filter_count}):")
            else:
                self.image_list_label.SetLabel("Images:")

        # RESTORE FOCUS: Select the same item after refresh.
        # Use _refreshing_list flag to suppress EVT_TREE_SEL_CHANGED during programmatic
        # SelectItem() - TreeCtrl fires the event for programmatic selections unlike ListBox.
        # On macOS DataViewTreeCtrl (NSOutlineView), clicking an already-selected item does
        # NOT re-fire EVT_DATAVIEW_SELECTION_CHANGED, so we must enable process_btn here
        # whenever we programmatically select an item (to avoid the button being stuck disabled).
        self._refreshing_list = True
        try:
            if new_selection_item is not None:
                self.image_list.SelectItem(new_selection_item)
                # Ensure it's visible (may need to expand parent first)
                self.image_list.EnsureVisible(new_selection_item)
                # Re-enable action buttons if current_image_item is still valid.
                # This guards against the macOS DataViewTreeCtrl behaviour where
                # re-clicking an already-selected item fires no selection-change event.
                selected_path = self.image_list.GetItemData(new_selection_item)
                if selected_path is None:
                    self._show_folder(new_selection_item)
                    return_item = None
                else:
                    # Reopening a workspace keeps the same path selected, but
                    # its item is a new object; current must be that one, not
                    # the closed workspace's (#501 review).
                    return_item = self.workspace.items.get(selected_path)
                    if return_item is not None and return_item is not self.current_image_item:
                        self.current_image_item = return_item
                        self.display_image_info(return_item)
                        self.update_preview_for_item(return_item)
                if return_item is not None and self.current_image_item:
                    self.process_btn.Enable(True)
                    self.save_desc_btn.Enable(True)
            elif displayed_count > 0:
                # No previous selection - select first visible item (e.g., after loading directory)
                first = self.image_list.GetFirstVisibleItem()
                if first.IsOk():
                    self.image_list.SelectItem(first)
                    self.image_list.EnsureVisible(first)
                    first_file_path = self.image_list.GetItemData(first)
                    if first_file_path and first_file_path in self.workspace.items:
                        self.current_image_item = self.workspace.items[first_file_path]
                        self.display_image_info(self.current_image_item)
                        self.update_preview_for_item(self.current_image_item)
                        # Enable action buttons — on macOS DataViewTreeCtrl the first
                        # item is selected programmatically, and clicking it again does
                        # not fire EVT_DATAVIEW_SELECTION_CHANGED (no-change event).
                        # Without this explicit Enable the button stays disabled until
                        # the user selects a *different* item first.
                        self.process_btn.Enable(True)
                        self.save_desc_btn.Enable(True)
                    elif first_file_path is None:
                        # Usually a folder, as folders come first. The picture
                        # that was current (hidden by a search or filter, or
                        # from the workspace just closed) must not stay
                        # current behind it (#501 review).
                        self._show_folder(first)
                    else:
                        self.current_image_item = None
            else:
                # Nothing shown (everything filtered out): nothing is current.
                self.current_image_item = None
        finally:
            self._refreshing_list = False

        # PERFORMANCE DIAGNOSTIC: Log refresh time for large lists
        elapsed = time.time() - start_time
        if elapsed > 0.5 or (self.workspace and len(self.workspace.items) > 100):
            logger.info(f"refresh_image_list took {elapsed:.2f}s for {len(self.workspace.items) if self.workspace else 0} items")

    def _get_file_paths_under_node(self, node) -> list:
        """Return all file paths (leaf items) that are descendants of a tree node.

        Recursively walks children.  Folder nodes have GetItemData()==None and are
        skipped; only nodes with a non-None file path are included.
        """
        paths = []
        child, cookie = self.image_list.GetFirstChild(node)
        while child.IsOk():
            data = self.image_list.GetItemData(child)
            if data is None:
                # Nested folder node — recurse
                paths.extend(self._get_file_paths_under_node(child))
            elif data:
                paths.append(data)
                # Also collect children of this node (e.g. extracted video frames)
                if self.image_list.ItemHasChildren(child):
                    paths.extend(self._get_file_paths_under_node(child))
            child, cookie = self.image_list.GetNextChild(node, cookie)
        return paths

    def _selected_folder_scope(self):
        """Return (paths, label) for the selected folder node, or None.

        The P key already scopes to the selected folder via
        _get_file_paths_under_node(); the Process menu historically did not,
        so "Process Undescribed Images" with focus on iphone/2026/07 quietly
        processed all of iphone. Both paths now resolve scope through here so
        they cannot drift apart again.

        Returns None when the selection is not a folder node, which callers
        treat as "no folder scope" rather than "empty scope".
        """
        if not self.image_list:
            return None
        node = self.image_list.GetSelection()
        if not node or not node.IsOk():
            return None
        # Folder nodes carry no item data; leaf nodes carry a file path.
        if self.image_list.GetItemData(node) is not None:
            return None
        paths = self._get_file_paths_under_node(node)
        return paths, self.image_list.GetItemText(node)

    def on_process_single(self, event):
        """Process single selected image or extract video frames"""
        if self._refuse_in_viewer("Processing an image"):
            return
        logger.info("on_process_single CALLED")
        try:
            self._on_process_single_impl(event)
        except Exception as exc:
            import traceback
            logger.error(f"on_process_single CRASHED: {exc}\n{traceback.format_exc()}")
            show_error(self, f"Processing error: {exc}")

    def _on_process_single_impl(self, event):
        """Internal implementation of on_process_single"""
        # Check if the selected tree node is a folder node (data == None).
        # If so, process all images/frames under it as a batch instead of
        # showing "No image selected".
        selected_node = self.image_list.GetSelection()
        if selected_node.IsOk() and self.image_list.GetItemData(selected_node) is None:
            # Folder node selected — collect all file paths under it
            folder_paths = self._get_file_paths_under_node(selected_node)
            # Separate videos (need frame extraction) from images (ready to describe)
            to_process = []
            videos_to_extract = []
            for fp in folder_paths:
                if fp not in self.workspace.items:
                    continue
                item = self.workspace.items[fp]
                if item.item_type == "video":
                    if not hasattr(item, 'extracted_frames') or not item.extracted_frames:
                        videos_to_extract.append(fp)
                elif not item.descriptions:
                    to_process.append(fp)
            if not to_process and not videos_to_extract:
                show_info(self, "All images in this folder already have descriptions")
                return
            folder_label = self.image_list.GetItemText(selected_node)
            logger.info(
                f"Folder batch triggered via P key: folder='{folder_label}', "
                f"images={len(to_process)}, videos={len(videos_to_extract)}, "
                f"current_image_item={self.current_image_item!r}"
            )
            self._run_batch_for_paths(event, to_process, folder_label, videos_to_extract=videos_to_extract)
            return

        if not self.current_image_item:
            show_warning(self, "No image selected")
            return

        # Capture now — macOS EVT_TREE_SEL_CHANGED fired by ShowModal() below can
        # clear self.current_image_item before we finish using it.
        image_item = self.current_image_item

        # If video, show extraction dialog instead
        if image_item.item_type == "video":
            self.on_extract_video(event)
            return

        if not ProcessingWorker:
            show_error(self, "Processing worker not available")
            return

        logger.info(f"ProcessingOptionsDialog={ProcessingOptionsDialog}, config={list(self.config.keys()) if self.config else None}")
        # Show processing options dialog with cached models
        if ProcessingOptionsDialog:
            logger.info("Creating ProcessingOptionsDialog")
            dialog = ProcessingOptionsDialog(self.config, cached_ollama_models=self.cached_ollama_models, parent=self, on_apply=self._persist_processing_options)
            logger.info("Calling ShowModal")
            if dialog.ShowModal() != wx.ID_OK:
                dialog.Destroy()
                return

            logger.info("Dialog OK - getting config")
            options = dialog.get_config()
            dialog.Destroy()
            self._persist_processing_options(options)
        else:
            # Use defaults
            options = {
                'provider': self.config.get('default_provider', 'ollama'),
                'model': self.config.get('default_model', 'llama3.2-vision'),
                'prompt_style': self.config.get('default_prompt_style', 'narrative'),
                'custom_prompt': '',
                'skip_existing': False
            }

        # Start processing worker
        api_key = self.get_api_key_for_provider(options['provider'])
        worker = ProcessingWorker(
            self,
            image_item.file_path,
            options['provider'],
            options['model'],
            options['prompt_style'],
            options.get('custom_prompt', ''),
            None,  # prompt_config_path
            api_key,
            geocode=options.get('geocode_enabled', False),
        )

        # Mark as processing with provider/model info
        self.processing_items[image_item.file_path] = {
            'provider': options['provider'],
            'model': options['model'],
            'embed_after_process': options.get('embed_after_process', False),
        }
        self.refresh_image_label(image_item.file_path)

        # Update window title to show processing status
        self.update_window_title("ImageDescriber", Path(self.workspace_file).name if self.workspace_file else "Untitled")

        worker.start()

        self.SetStatusText(f"Processing: {Path(image_item.file_path).name}...", 0)

    def autostart_batch(self, provider=None, model=None, prompt=None,
                        geocode=None, copy_originals=None):
        """Kick off a batch with preset options (no dialogs) — the CLI --showgui hand-off.

        Builds an options dict equivalent to what ProcessingOptionsDialog returns,
        filling anything the CLI didn't specify from the GUI's own config defaults,
        then runs the normal batch path via on_process_all(preset_options=...).
        """
        if copy_originals is not None:
            self.config['copy_originals'] = bool(copy_originals)
        # None (neither --geocode nor --no-geocode reached here): ImageDescriber's own
        # setting. It used to be False, so a --showgui run left out the place names
        # ImageDescriber gives (4.9.2 testing), and turned the setting off as well.
        if geocode is None:
            # The same reading as Processing Options' Geocode box.
            geocode = geocode_setting(self.config)
        else:
            self.config['geocode_enabled'] = bool(geocode)
        options = {
            'skip_existing': True,
            'geocode_enabled': bool(geocode),
            'embed_after_process': False,
            'copy_originals': self.config.get('copy_originals', False),
            'provider': (provider or self.config.get('default_provider', 'ollama')).lower(),
            'model': model or self.config.get('default_model', DEFAULT_OLLAMA_MODEL),
            'prompt_style': prompt or self.config.get('default_prompt_style', 'detailed'),
            'custom_prompt': '',
        }
        logger.info(f"autostart_batch: options={options}")
        self.on_process_all(None, skip_existing=True, preset_options=options)

    def open_and_autostart(self, source: Path, resume=None, **autostart) -> None:
        """The `idt describe --showgui` start-up, as one sequence: open the folder (or the
        workspace that already describes it), then start the batch.

        One call, not three CallAfters: load_workspace waits on its read with SafeYield,
        which runs queued CallAfters, so a queued Load Directory and batch ran before the
        workspace was there ("'NoneType' object has no attribute 'add_directory'", 4.9.2
        review). Each step here returns only once it's done.

        ``resume`` is ``(bundle, copies_originals)`` from existing_bundle_for_source.

        It scans subfolders, as `idt describe` always does, whatever Load Directory
        recorded for the workspace: keeping to a workspace made with "Search
        subdirectories" off missed new photos in subfolders that `idt describe` picked
        up (4.9.2 acceptance testing).
        """
        if resume:
            bundle, copies_originals = resume
            self.load_workspace(bundle)
            if self.workspace_file is None:
                return                       # it didn't open; load_workspace said why
            # The batch below describes what's left, so an interrupted run's own question
            # would only interrupt an unattended start.
            if self.workspace.batch_state:
                self._skip_resume_prompt = True
            if copies_originals:
                # Its items are the copies inside the bundle, so adding the folder again
                # would list every picture twice. Pictures added to the folder since are
                # not picked up yet (see the 4.9.2 release notes).
                logger.info(f"Resuming {bundle}; it keeps copies, so new pictures in "
                            f"{source} aren't added")
            else:
                self.load_directory(source, recursive=True, append=True)
        else:
            self.load_directory(source, recursive=True)
        self.autostart_batch(**autostart)

    def on_process_all(self, event, skip_existing: bool = True, preset_options: Optional[dict] = None,
                       scope_paths: Optional[list] = None, scope_label: Optional[str] = None):
        """Process images in batch

        Args:
            event: Menu event
            skip_existing: If True, only process images without descriptions (default, safe)
                          If False, reprocess all images (show warning first)
            preset_options: When provided (CLI --showgui autostart), skip the modal
                          options/save prompts and use these options directly.
            scope_paths: When provided, restrict processing to these file paths
                          (the folder-scoped menu commands). None means the whole
                          workspace, which is what the "Entire Workspace" commands
                          and the CLI autostart path want.
            scope_label: Folder name for prompts/logging when scope_paths is set.
        """
        logger.info(f"on_process_all called: skip_existing={skip_existing}, items={len(self.workspace.items) if self.workspace else 0}")

        # One run at a time: a second run started while the first was still
        # extracting re-extracted the same videos and deleted their frames.
        if self._refuse_if_batch_busy():
            return

        # Guard: if the directory scan is still running, defer the request so that
        # on_scan_complete fires it automatically once all files are known.
        # MUST come before the empty-workspace check: on slow/large network shares
        # all files arrive in one batch at the very end of the scan, so workspace.items
        # is empty the entire time the scan is running — checking items first would
        # show a spurious "No images" warning and never set the deferred flag.
        if self.scan_worker is not None:
            self._pending_process_all = True
            self._pending_process_all_skip_existing = skip_existing
            self._pending_preset_options = preset_options
            self.SetStatusText(
                "Scan in progress — processing will start automatically when complete", 0
            )
            logger.info("on_process_all deferred: scan still running, will auto-resume on scan_complete")
            return

        logger.info("CHECKPOINT 1: Checking workspace existence")
        if not self.workspace or not self.workspace.items:
            logger.warning("No workspace or no items in workspace - showing warning")
            show_warning(self, "No images in workspace")
            return
        logger.info("CHECKPOINT 1 PASSED: Workspace exists with items")

        logger.info("CHECKPOINT 2: Checking BatchProcessingWorker availability")
        if not BatchProcessingWorker:
            logger.error("BatchProcessingWorker is None!")
            show_error(self, "Batch processing worker not available")
            return
        logger.info("CHECKPOINT 2 PASSED: BatchProcessingWorker available")

        # Check if we need to create a workspace first (None) or if it's Untitled - prompt to save/name
        logger.info(f"CHECKPOINT 3: Checking workspace file status - workspace_file={self.workspace_file}")
        if not self.workspace_file or is_untitled_workspace(self.workspace_file.stem):
            if preset_options is not None:
                # Autostart (CLI --showgui): don't prompt — create the bundle silently
                # in the default workspace root, honoring the copy-originals setting.
                logger.info("CHECKPOINT 3: autostart — auto-saving bundle without prompting")
                self._auto_save_bundle()
                if not self.workspace_file or is_untitled_workspace(self.workspace_file.stem):
                    show_error(self, "Could not create a workspace bundle for the autostart run.")
                    return
            else:
                # Saved after Processing Options, below: its "Copy original images into
                # the workspace" choice is applied when the bundle is first saved, so
                # saving first made that box do nothing for this workspace (#569).
                logger.info("CHECKPOINT 3: Workspace is None or Untitled - saving after options")
        logger.info("CHECKPOINT 3 PASSED")

        # Auto-save before batch processing — deferred to the "Saving workspace"
        # stage in _launch_batch so it runs off the main thread with visible
        # progress, and so cancelling the options dialog below costs nothing.
        logger.info(f"CHECKPOINT 4: Auto-save deferred to save stage - modified={self.modified}")

        # Phase 5: Warn about redescribing all
        logger.info(f"CHECKPOINT 5: Checking skip_existing={skip_existing}")
        if not skip_existing:
            logger.info("skip_existing=False - showing redescribe warning dialog")
            # State the scope in the prompt. Saying "ALL images" for a run
            # restricted to one folder is exactly the ambiguity these scoped
            # commands exist to remove.
            if scope_paths is None:
                target = "ALL images in the entire workspace"
            else:
                target = f"all {len(scope_paths)} image(s) in \"{scope_label}\""
            result = ask_yes_no(
                self,
                f"Redescribe {target}?\n\n"
                "This will ADD new descriptions (including to images that already have one).\n"
                "Existing descriptions will be kept - you'll have multiple descriptions per image.\n\n"
                "Continue?"
            )
            if not result:
                return
        logger.info("CHECKPOINT 5 PASSED: Skip existing check complete")

        # Show processing options dialog with cached models — unless the caller
        # supplied options (CLI --showgui autostart), in which case use those directly.
        logger.info(f"CHECKPOINT 6: About to show ProcessingOptionsDialog - ProcessingOptionsDialog={ProcessingOptionsDialog}")
        if preset_options is not None:
            logger.info("Using preset options (autostart) — skipping ProcessingOptionsDialog")
            options = preset_options
            self._persist_processing_options(options)
        elif ProcessingOptionsDialog:
            logger.info("Creating ProcessingOptionsDialog instance")
            dialog = ProcessingOptionsDialog(self.config, cached_ollama_models=self.cached_ollama_models, parent=self, on_apply=self._persist_processing_options)
            logger.info("Calling ProcessingOptionsDialog.ShowModal() - THIS MAY BLOCK")
            result = dialog.ShowModal()
            logger.info(f"ProcessingOptionsDialog returned result={result}")
            if result != wx.ID_OK:
                logger.info("User cancelled ProcessingOptionsDialog")
                dialog.Destroy()
                return

            logger.info("Getting config from dialog")
            options = dialog.get_config()
            dialog.Destroy()
            self._persist_processing_options(options)
            logger.info(f"CHECKPOINT 6 PASSED: Dialog completed successfully - options={options}")
        else:
            logger.warning("ProcessingOptionsDialog is None - using defaults")
            # Use defaults
            options = {
                'provider': self.config.get('default_provider', 'ollama'),
                'model': self.config.get('default_model', 'llama3.2-vision'),
                'prompt_style': self.config.get('default_prompt_style', 'narrative'),
                'custom_prompt': '',
            }

        if not self._save_new_workspace_before_processing():
            return

        logger.info("CHECKPOINT 7: Starting to scan workspace items for processing")
        # Pre-flight: warn if an MLX model isn't cached yet (a first-time download can
        # take several minutes and the UI would look completely frozen otherwise).
        if not self._check_mlx_model_ready(options['provider'], options['model']):
            return

        # Checked again: while the dialogs above were open, a deferred scan or a
        # download could have started a run of its own. Before touching any
        # per-run state, which belongs to that run if one is going.
        if self._refuse_if_batch_busy():
            return

        # Phase 5: Use skip_existing parameter instead of options
        # Get files to process - handle videos separately
        images_to_process = []
        videos_to_extract = []

        # Folder-scoped commands pass scope_paths; the workspace-wide ones pass
        # None. Resolve to the actual items once, here, so every downstream stage
        # (video extraction, save, describe) sees the same restricted queue.
        if scope_paths is None:
            items_to_scan = list(self.workspace.items.values())
            logger.info(f"Scanning {len(items_to_scan)} workspace items (entire workspace)...")
        else:
            wanted = set(scope_paths)
            items_to_scan = [i for p, i in self.workspace.items.items() if p in wanted]
            logger.info(
                f"Scanning {len(items_to_scan)} of {len(self.workspace.items)} workspace "
                f"items (scoped to folder {scope_label!r})..."
            )

        for item in items_to_scan:
            if item.item_type == "video":
                # Check if video needs extraction
                if not hasattr(item, 'extracted_frames') or not item.extracted_frames:
                    videos_to_extract.append(item.file_path)
            elif skip_existing:
                if not item.descriptions:
                    images_to_process.append(item.file_path)
            else:
                images_to_process.append(item.file_path)

        logger.info(f"Queue: {len(videos_to_extract)} videos to extract, {len(images_to_process)} images to process")

        if videos_to_extract:
            self._extract_then_launch(videos_to_extract, images_to_process,
                                      options, skip_existing)
            return  # resumes on the extraction thread → _launch_batch

        # No videos: two stages — save → describe.
        self._ensure_progress_dialog(options, self._run_stage_count())
        self._launch_batch(images_to_process, options, skip_existing)

    def _extract_then_launch(self, videos_to_extract: list, images: list,
                             options: dict, skip_existing: bool):
        """Describe the images while frames are extracted from the videos (#344).

        Shared by Process All, the folder batch and resuming a halted batch.
        The run saves the workspace, then starts describing the images straight
        away while a thread extracts the videos one at a time. Each video's
        frames join the describe queue as soon as it finishes, so a library
        with a thousand videos no longer describes nothing for half an hour.

        Stop at any point sets the run's cancel event: extraction stops at the
        next frame, videos already finished keep their frames (each one was
        checkpointed as it finished), the one in progress is extracted again
        next time. Until the extraction thread has ended the run counts as busy
        (see _batch_busy_message), so a new run cannot start a second
        extraction into the same folders, which deleted frames under the first.
        """
        # Frames left from an earlier, interrupted extraction of one of these
        # videos (frame items, but the video has no extracted_frames): its
        # extraction clears that folder, so describing them alongside would
        # hit "file not found". They come back with the new extraction.
        reextracting = set(videos_to_extract)
        images = [p for p in images
                  if getattr(self.workspace.items.get(p), 'parent_video', None)
                  not in reextracting]
        cancel = self._begin_run()
        try:
            extraction_config = self._load_video_extraction_config()
            # Planned here: it reads the workspace, which the thread must not.
            # The folders are claimed on the thread (source file reads; see
            # _plan_frames_dirs) and recorded in frame_dirs as each is claimed.
            derived, frame_plans = self._plan_frames_dirs(videos_to_extract)
            frame_dirs = {}
            failed_videos = []   # (name, reason); filled on the thread
            # What this run has put in the describe queue (main thread only).
            queued = set(images)
            # Two stages: save, then describe with extraction alongside.
            self._ensure_progress_dialog(options, self._run_stage_count())
        except Exception as exc:
            self._abort_run(cancel, exc)
            return
        logger.info(f"Starting pipelined batch: {len(images)} image(s) to describe, "
                    f"{len(videos_to_extract)} video(s) to extract")

        def _do_all_extractions():
            results = []
            try:
                total_vids = len(videos_to_extract)
                for idx, vp in enumerate(videos_to_extract, start=1):
                    if cancel.is_set():
                        break
                    try:
                        frame_dirs[vp] = _claim_frames_dir_for(
                            derived, vp, *frame_plans[vp])
                        frames, meta = self._extract_video_frames_sync(
                            vp, extraction_config, cancel=cancel,
                            frames_dir=frame_dirs[vp])
                        logger.info(f"Extracted {len(frames)} frame(s) from {Path(vp).name}")
                        results.append((vp, frames, meta or {}))
                        if frames:
                            # Recorded, checkpointed and queued for describing
                            # now, not when the whole extraction ends (#344,
                            # #345).
                            wx.CallAfter(_record_video, vp, frames, meta or {})
                        else:
                            # No error, but nothing to describe (a start past
                            # the end, an unreadable stream): reported like a
                            # failed video, not left out of the summary.
                            reason = "no frames could be extracted"
                            failed_videos.append((Path(vp).name, reason))
                            wx.CallAfter(_video_failed, Path(vp).name, reason)
                    except ExtractionCancelled:
                        logger.info(f"Extraction of {Path(vp).name} stopped partway; "
                                    "it will be extracted again on the next run")
                        break
                    except Exception as exc:
                        logger.warning(f"Frame extraction failed for {Path(vp).name}: {exc}")
                        results.append((vp, [], {}))
                        reason = str(exc) or type(exc).__name__
                        failed_videos.append((Path(vp).name, reason))
                        wx.CallAfter(_video_failed, Path(vp).name, reason)
                    # Report after each video: extracting a single long video
                    # can take minutes.
                    self._extraction_progress(idx, total_vids, Path(vp).name)
            finally:
                # Always hand back, or the run would stay "busy" for good.
                wx.CallAfter(_after_extraction, results)

        def _apply_video(vp, frames, meta):
            """Put one finished video's frames into the workspace. Idempotent."""
            if vp in self.workspace.items:
                vi = self.workspace.items[vp]
                vi.extracted_frames = frames
                if meta:
                    vi.video_metadata = meta
            frame_sub = self._frame_subfolder(frame_dirs[vp])
            for fp in frames:
                if fp not in self.workspace.items:
                    fi = ImageItem(fp, "extracted_frame")
                    fi.parent_video = vp
                    fi.subfolder = frame_sub
                    self.workspace.add_item(fi)

        def _queue_frames(frames):
            """Mark a video's frames pending in this run's batch. Returns them.

            Only while the batch_state is still this run's: Stop and a finished
            batch clear it, and their frames must not come back as a batch to
            resume. A halted batch keeps it, so a video finishing as it halted
            is described when the batch is resumed.
            """
            state = getattr(cancel, 'state', None)
            if state is None or self.workspace.batch_state is not state:
                return []
            new = []
            for fp in frames:
                fi = self.workspace.items.get(fp)
                if fp in queued or fi is None:
                    continue
                if skip_existing and fi.descriptions:
                    continue
                fi.processing_state = "pending"
                fi.batch_queue_position = state.get('total_queued', 0) + len(new)
                queued.add(fp)
                new.append(fp)
            state['total_queued'] = state.get('total_queued', 0) + len(new)
            return new

        def _record_video(vp, frames, meta):
            # Main thread, one video at a time while extraction carries on.
            # The checkpoint writer saves the frames, then the video (whose
            # extracted_frames marks it done), so a run that ends any way at
            # all, quitting included, keeps every video that finished.
            if self.workspace is None:
                return
            # After on_close's last flush the window is going away, but wx may
            # still run this (Destroy only schedules deletion; on msw neither
            # IsBeingDeleted() nor bool(self) changes in time). Record it and
            # wait for the write here, since nothing else will flush it.
            closing = self._window_closing
            if not closing and (not self or self.IsBeingDeleted()):
                return
            try:
                _apply_video(vp, frames, meta)
                new = [] if closing else _queue_frames(frames)
                for fp in frames:
                    self._checkpoint_item(fp)
                self._checkpoint_item(vp)
                if closing:
                    self._checkpointer.flush(10)
                    return
                self.mark_modified()
                worker = getattr(cancel, 'worker', None)
                if new and worker is not None and not cancel.is_set():
                    worker.add_files(new)
            except Exception as exc:
                logger.warning(f"Could not record frames of {Path(vp).name}: {exc}")

        def _video_failed(name, reason):
            # Counted in the progress window as it happens, like a failed
            # image, and reported with the image failures at the end.
            if self._run_cancel is not cancel:
                return
            self._batch_video_failures.append((name, reason))
            dlg = self.batch_progress_dialog
            if dlg:
                dlg.note_failure(name, reason, video=True)

        def _after_extraction(results):
            if self._window_closing or not self or self.IsBeingDeleted():
                return                       # window destroyed or closing
            try:
                _finish_extraction(results)
            except Exception as exc:
                worker = getattr(cancel, 'worker', None)
                if worker is None or not getattr(cancel, 'describing', False):
                    self._abort_run(cancel, exc)
                    return
                # Describing is running: it was not a failed start. Let it
                # finish what it has, in its own window, and say what failed.
                logger.error(f"Finishing frame extraction failed: {exc}", exc_info=exc)
                self._end_run(cancel)
                worker.close_queue()
                resume = getattr(cancel, 'resume_when_stopped', False)
                dlg = self.batch_progress_dialog
                if dlg:
                    dlg.stop_extraction()
                if cancel.is_set() or not worker.is_alive():
                    show_warning(self, f"Frame extraction could not finish.\n\n{exc}")
                else:
                    show_warning(self, "Frame extraction could not finish; describing "
                                       f"continues with the frames already extracted.\n\n{exc}")
                if resume:
                    # Its batch had halted and was waiting to resume: resume
                    # now (after the warning, so nothing opens under it)
                    # rather than leave the "Resuming…" window up.
                    self._resume_when_extraction_stopped()

        def _finish_extraction(results):
            worker = getattr(cancel, 'worker', None)
            vid_count = 0
            frame_count = 0
            for vp, frames, meta in results:
                frame_count += len(frames)
                if not frames:
                    # Includes a video whose folder could not be claimed, which
                    # has no entry in frame_dirs.
                    continue
                vid_count += 1          # videos that produced frames
                # Already done by _record_video (queued before this hand-back);
                # repeated so a frame is never left out of the describe queue.
                _apply_video(vp, frames, meta)
                new = _queue_frames(frames)
                if new and worker is not None and not cancel.is_set():
                    worker.add_files(new)

            if results:
                # The frames are checkpointed, but the tree and other state
                # still differ from the saved bundle until a full save.
                self.mark_modified()

            if cancel.is_set():
                # Stopped, halted, or the batch ended some other way. Whoever
                # stopped it has said so (cancel.announced) unless the run was
                # stopped from its progress window before describing started.
                logger.info(f"Extraction stopped; kept frames of {vid_count} video(s)")
                if self.batch_progress_dialog:
                    self.batch_progress_dialog.stop_extraction()
                announced = getattr(cancel, 'announced', False)
                try:
                    # Not while the app is closing: that save would run inside
                    # the "save changes?" question and write edits the user may
                    # be about to discard. The finished videos are kept anyway:
                    # _record_video checkpointed each one as it finished, and
                    # on_close waits for those writes. Saved even with no video
                    # finished: the save stage wrote this batch's batch_state,
                    # which the stop cleared, and left on disk it came back as
                    # a batch to resume (#352).
                    if not announced and not _closing(cancel):
                        self._save_bundle_with_progress()
                finally:
                    self._end_run(cancel)
                if not announced and not _closing(cancel):
                    self._announce_stopped_before_describing(
                        described=getattr(cancel, 'describing', False))
                if getattr(cancel, 'resume_when_stopped', False) and not _closing(cancel):
                    # Yes to "resume?" was answered while this let go.
                    wx.CallAfter(self._resume_when_extraction_stopped)
                return

            self._end_run(cancel)
            preamble = (
                f"Video extraction: {vid_count} video(s) → {frame_count} frame(s)"
                if frame_count else None
            )
            if failed_videos:
                note = f"{len(failed_videos)} video(s) could not be extracted (see the log)"
                preamble = f"{preamble}; {note}" if preamble else f"Video extraction: {note}"
            dlg = self.batch_progress_dialog
            if dlg:
                dlg.end_extraction("Describing")
            if worker is not None and self.batch_progress:
                # The title said "extracting videos"; it no longer is. Its
                # total is the last image event's, from before this video's
                # frames were queued: refreshed, or a paused batch read
                # "(Paused) 100%, 5 of 5" with 195 frames to go.
                self.batch_progress['total'] = (worker.queued_total()
                                                + getattr(worker, 'progress_offset', 0))
                self._set_batch_title(
                    paused=getattr(worker, 'is_paused', lambda: False)(),
                    more_coming=False)

            if worker is not None and worker.queued_total() == 0:
                # Nothing to describe: no images, and no video gave new frames.
                # The idle worker is let go quietly (its completion takes the
                # stopped-worker branch) and the run says why instead of
                # "Batch complete" for nothing.
                self._stopping_worker = worker
                self.batch_worker = None
                worker.close_queue()
                self._reset_stopped_run_state()
                self._close_progress_dialog()
                # The save stage and the frame checkpoints wrote this batch's
                # batch_state; without a save it stays on disk and reopening
                # offers to resume a batch that had nothing to describe.
                self._flush_checkpoints()
                self._save_bundle_with_progress()
                self.refresh_image_list()
                if frame_count == 0 and results:
                    # Every video gave no frames: some failed, or opened but
                    # yielded nothing (a start time past the end, an
                    # unreadable stream). Not "already have descriptions",
                    # which is untrue for those (#352).
                    detail = ""
                    if failed_videos:
                        name, reason = failed_videos[0]
                        detail = f"\n\nFirst failure: {name}: {reason}"
                    show_warning(
                        self,
                        f"No frames could be extracted from {len(results)} video(s), "
                        f"so there was nothing to describe.{detail}")
                elif failed_videos:
                    # Some videos gave only frames already described; others
                    # gave none. Both facts, not just the first (#352).
                    name, reason = failed_videos[0]
                    show_warning(
                        self,
                        "All images already have descriptions.\n\n"
                        f"Frames could not be extracted from {len(failed_videos)} "
                        "video(s); the next batch tries them again.\n\n"
                        f"First failure: {name}: {reason}")
                else:
                    show_info(self, "All images already have descriptions.")
                self._focus_current_mode()
                return

            if worker is not None:
                worker.close_queue(note=preamble)

        def _start_extraction():
            # Called once describing has started (after the save stage).
            dlg = self.batch_progress_dialog
            if dlg:
                dlg.begin_extraction(len(videos_to_extract))
            # Kept on the run so on_close can wait for it (_wait_for_extraction).
            cancel.thread = threading.Thread(target=_do_all_extractions, daemon=True)
            cancel.thread.start()

        self._launch_batch(images, options, skip_existing,
                           extraction=_start_extraction,
                           extraction_videos=list(videos_to_extract))

    def _extraction_progress(self, done: int, total: int, name: str = "") -> None:
        """Extraction progress, alongside describing. Safe from any thread;
        repaints at most ~8 times a second, always on the last video."""
        now = time.time()
        is_final = total > 0 and done >= total
        if not is_final and (now - getattr(self, '_extraction_last_paint', 0.0)) < 0.125:
            return
        self._extraction_last_paint = now
        dlg = self.batch_progress_dialog
        if dlg:
            wx.CallAfter(self._apply_extraction_progress, dlg, done, total, name)

    def _apply_extraction_progress(self, dlg, done: int, total: int, name: str) -> None:
        # Main thread. The window may have been closed or destroyed (a
        # cancelled close destroys it) since this was posted (#352).
        if dlg and dlg is self.batch_progress_dialog:
            dlg.set_extraction(done, total, name)

    def _check_mlx_model_ready(self, provider: str, model: str) -> bool:
        """Check if an MLX model is ready to use; warn the user if not yet downloaded.

        Returns True if processing should continue, False if the user cancelled.
        """
        if provider.lower() != 'mlx':
            return True

        # Check if already loaded into Metal memory (instant re-use)
        try:
            try:
                from ai_providers import MLXProvider, _mlx_provider  # type: ignore
            except ImportError:
                from imagedescriber.ai_providers import MLXProvider, _mlx_provider  # type: ignore
            if (_mlx_provider._loaded_model_id == model and
                    getattr(_mlx_provider, '_model', None) is not None):
                return True  # Already in memory — no warning needed
        except Exception:
            pass  # Can't inspect provider state; fall through to cache check

        # Check if the model weights exist in the local HuggingFace cache
        try:
            import huggingface_hub
            cached = huggingface_hub.try_to_load_from_cache(model, "config.json")
            # Returns a path string when cached, None or a sentinel when not
            if isinstance(cached, str):
                return True  # Weights are on disk — load ~30s, no download warning needed
        except Exception:
            pass  # huggingface_hub unavailable or unusual cache layout — fall through

        # Model is not downloaded yet: show a size warning so the user isn't surprised
        _SIZE_ESTIMATES = {
            "mlx-community/SmolVLM-Instruct-4bit": "~0.5 GB",
            "mlx-community/Qwen2-VL-2B-Instruct-4bit": "~1.5 GB",
            "mlx-community/Qwen2.5-VL-3B-Instruct-4bit": "~2.0 GB",
            "mlx-community/gemma-3-4b-it-qat-4bit": "~2.5 GB",
            "mlx-community/phi-3.5-vision-instruct-4bit": "~2.5 GB",
            "mlx-community/Qwen3-VL-4B-Instruct-4bit": "~3.1 GB",
            "mlx-community/Qwen2.5-VL-7B-Instruct-4bit": "~4.5 GB",
            "mlx-community/Qwen3-VL-8B-Instruct-4bit": "~5.8 GB",
            "mlx-community/Llama-3.2-11B-Vision-Instruct-4bit": "~6.5 GB",
            "mlx-community/gemma-3-12b-it-4bit": "~8.0 GB",
            "mlx-community/gemma-3-27b-it-4bit": "~16.8 GB",
        }
        size_str = _SIZE_ESTIMATES.get(model, "several GB")
        model_display = model.split("/")[-1] if "/" in model else model

        result = wx.MessageBox(
            f"The MLX model '{model_display}' ({size_str}) has not been downloaded yet.\n\n"
            f"Downloading may take several minutes depending on your connection speed. "
            f"The app will look unresponsive while the download proceeds — this is normal.\n\n"
            f"After the first download, the model is cached locally and loads in about "
            f"30 seconds.\n\n"
            f"Continue?",
            "MLX Model Download Required",
            wx.YES_NO | wx.ICON_INFORMATION,
            self
        )
        return result == wx.YES

    def _run_batch_for_paths(self, event, to_process: list, context_label: str = "folder",
                             videos_to_extract: list = None):
        """Start batch processing for an explicit list of file paths.

        Used when the user presses P with a folder node selected.  Shows
        the same ProcessingOptionsDialog and BatchProgressDialog as on_process_all,
        but operates only on the supplied paths rather than the whole workspace.
        If videos_to_extract is provided, frames are extracted first (same pipeline
        as on_process_all) before the image batch begins.
        """
        if not BatchProcessingWorker:
            show_error(self, "Batch processing worker not available")
            return

        if self._refuse_if_batch_busy():
            return

        videos_to_extract = videos_to_extract or []

        # Confirm folder batch before showing options — prevents accidental mass-processing
        n_images = len(to_process)
        n_videos = len(videos_to_extract)
        if n_videos:
            summary = f"{n_images} image(s) + {n_videos} video(s) to extract"
        else:
            noun = 'image' if n_images == 1 else 'images'
            summary = f"{n_images} unprocessed {noun}"
        confirm = wx.MessageDialog(
            self,
            f"Process {summary} in '{context_label}'?\n\n"
            "To process a single image, select it in the list first.",
            f"Process Folder: {context_label}",
            wx.OK | wx.CANCEL | wx.ICON_QUESTION
        )
        confirm.SetOKLabel("Process All")
        if confirm.ShowModal() != wx.ID_OK:
            confirm.Destroy()
            return
        confirm.Destroy()

        # Show processing options dialog
        if ProcessingOptionsDialog:
            dialog = ProcessingOptionsDialog(self.config, cached_ollama_models=self.cached_ollama_models, parent=self, on_apply=self._persist_processing_options)
            dialog.SetTitle(f"Processing Options — {context_label} ({summary})")
            if dialog.ShowModal() != wx.ID_OK:
                dialog.Destroy()
                return
            options = dialog.get_config()
            dialog.Destroy()
            self._persist_processing_options(options)
        else:
            options = {
                'provider': self.config.get('default_provider', 'ollama'),
                'model': self.config.get('default_model', 'llama3.2-vision'),
                'prompt_style': self.config.get('default_prompt_style', 'narrative'),
                'custom_prompt': '',
            }

        # Saved after the options, so their copy choice applies to it (#569). Results
        # land in the workspace folder rather than next to the source images.
        if not self._save_new_workspace_before_processing():
            return

        # Checked again: the confirm and options dialogs ran the event loop.
        if self._refuse_if_batch_busy():
            return

        if videos_to_extract:
            self._extract_then_launch(videos_to_extract, to_process, options, True)
            return  # resumes on the extraction thread → _launch_batch

        # No videos: two stages — save → describe.
        self._ensure_progress_dialog(options, self._run_stage_count())
        self._launch_batch(to_process, options, True)

    def _load_video_extraction_config(self) -> dict:
        """Return video extraction config from file, or safe defaults."""
        try:
            from idt_core.config_loader import load_json_config
            cfg, _, _ = load_json_config('video_frame_extractor_config.json')
            if cfg:
                return {
                    "extraction_mode": cfg.get("extraction_mode", "time_interval"),
                    "time_interval_seconds": cfg.get("time_interval_seconds", 5.0),
                    "scene_change_threshold": cfg.get("scene_change_threshold", 30.0),
                    "min_scene_duration_seconds": cfg.get("min_scene_duration_seconds", 1.0),
                    "start_time_seconds": cfg.get("start_time_seconds", 0),
                    "end_time_seconds": cfg.get("end_time_seconds"),
                    # Empty in Configure means no limit (#437).
                    "max_frames_per_video": cfg.get("max_frames_per_video"),
                }
        except Exception:
            pass
        return {
            "extraction_mode": "time_interval",
            "time_interval_seconds": 5.0,
            "scene_change_threshold": 30.0,
            "min_scene_duration_seconds": 1.0,
            "start_time_seconds": 0,
            "end_time_seconds": None,
            "max_frames_per_video": None,
        }

    def _ensure_progress_dialog(self, options: dict, stage_count: int):
        """Create (or reuse) the batch progress dialog before the first stage.

        The dialog used to appear only when describing started, so the frame
        extraction and workspace save stages ran with no visible progress at all.
        Opening it up front lets every stage report into the same window.
        """
        if not BatchProgressDialog:
            return None

        # Reuse an open dialog without disturbing the stage counter — _launch_batch
        # calls this again after extraction, and resetting here would relabel the
        # save stage as "step 1 of 3".
        if self.batch_progress_dialog:
            return self.batch_progress_dialog

        self._stage_count = stage_count
        self._stage_no = 0
        self._batch_active = True
        self._start_batch_meters(options)

        self.batch_progress_dialog = BatchProgressDialog(
            self, 0,
            batch_provider=self._batch_provider,
            batch_model=self._batch_model,
            batch_prompt=self._batch_prompt,
        )
        self.batch_progress_dialog.Show()
        self.batch_progress_dialog.Raise()
        if hasattr(self, 'show_batch_progress_item'):
            self.show_batch_progress_item.Enable(True)
        if hasattr(self, 'workspace_stats_item'):
            self.workspace_stats_item.Enable(False)
        return self.batch_progress_dialog

    def _batch_worker_running(self) -> bool:
        """True while a describe batch owns the progress dialog.

        A directory scan can be started while a batch is still running, and the
        scan must never close or relabel a dialog the batch is using.
        """
        worker = getattr(self, 'batch_worker', None)
        return bool(worker is not None and worker.is_alive())

    def _download_running(self) -> bool:
        """True from the start of Load From URL until its result has been handled, which
        clears download_worker. Not is_alive(): the thread ends before that."""
        return getattr(self, 'download_worker', None) is not None

    def _progress_window_in_use(self) -> bool:
        """True while a describe batch or a download owns the progress window. A scan or
        a save started meanwhile must not close or relabel it."""
        return self._batch_worker_running() or self._download_running()

    # ----- run lifecycle: one batch at a time ----- #
    # A run has a "preparing" phase (frame extraction, then the pre-describe
    # save) before its describe worker exists, and after Stop a worker keeps
    # going until the image in flight is done. Both used to be invisible to
    # Stop and to every Process command: Stop did nothing while extracting, and
    # a second Process started a second extraction into the same folders.

    def _begin_run(self) -> threading.Event:
        """Mark a run as preparing; returns its cancel event (reused if already set)."""
        if self._run_cancel is None:
            self._run_cancel = threading.Event()
        return self._run_cancel

    def _end_run(self, cancel: threading.Event) -> None:
        """The preparing phase of the run owning `cancel` is over."""
        if self._run_cancel is cancel:
            self._run_cancel = None

    def _batch_busy_message(self) -> Optional[str]:
        """Why a new run can't start now, or None if it can."""
        if self._run_cancel is not None:
            if self._run_cancel.is_set():
                return ("The batch you stopped is still finishing the video or save "
                        "in progress. Try again in a moment.")
            return ("A batch is already running. Wait for it to finish, or stop it from "
                    "the progress window or Process > Stop All Processing (Ctrl+.).")
        worker = self.batch_worker
        if worker is not None and worker.is_alive():
            if getattr(worker, 'is_paused', lambda: False)():
                return "A batch is paused. Resume or stop it from the progress window first."
            return ("A batch is already running. Wait for it to finish, or stop it from "
                    "the progress window or Process > Stop All Processing (Ctrl+.).")
        stopping = self._stopping_worker
        if stopping is not None and stopping.is_alive():
            return ("The batch you stopped is still finishing the image in progress. "
                    "Try again in a moment.")
        # As _download_running says; spelled out because tests call this on a stand-in.
        if getattr(self, 'download_worker', None) is not None:
            return ("Pictures are still being downloaded. Wait for that to finish, or stop "
                    "it from the progress window or Process > Stop All Processing (Ctrl+.).")
        # Extract Video Frames clears and refills a video's frame folder; a
        # batch extracting or describing the same video meanwhile loses frames.
        video = self.video_worker
        if video is not None and video.is_alive():
            return ("Frames are still being extracted from a video. Wait for that to "
                    "finish, or choose Process > Stop All Processing (Ctrl+.).")
        return None

    def _refuse_if_batch_busy(self) -> bool:
        """Show why a new run can't start; True if the caller must not start one."""
        message = self._batch_busy_message()
        if message:
            logger.info(f"New run refused: {message}")
            show_info(self, message)
            return True
        return False

    def _refuse_workspace_change(self) -> bool:
        """True (and says why) if a batch is active.

        Its results are matched to this workspace's images as they finish;
        replacing the workspace under it sent them nowhere.
        """
        message = self._batch_busy_message()
        if message:
            logger.info(f"Workspace change refused: {message}")
            user = "a download" if self._download_running() else "a batch"
            show_info(self, f"The open workspace can't be replaced while {user} "
                            "is using it.\n\n" + message)
            return True
        return False

    def _reset_batch_failures(self) -> None:
        """Forget the failures recorded for the previous batch."""
        self._batch_failures = 0
        self._batch_first_failure = None
        self._batch_video_failures = []

    def _reset_stopped_run_state(self) -> None:
        """What stopping a run before describing resets: no batch to resume,
        no pending items, no unstarted worker."""
        if self.workspace:
            self.workspace.batch_state = None
            for item in self.workspace.items.values():
                if item.processing_state in ["pending", "paused"]:
                    item.processing_state = None
                    item.batch_queue_position = None
        self.batch_worker = None   # created for the save stage but never started
        self.processing_items.clear()
        doc_name = Path(self.workspace_file).name if self.workspace_file else "Untitled"
        self.update_window_title("ImageDescriber", doc_name)

    def _stop_preparing_run(self) -> None:
        """Stop a run that is still extracting frames or saving, before describing.

        The extraction or save thread can't be killed mid-write; it stops at its
        next check, and its completion callback saves what finished. The UI is
        reset now so the user isn't left looking at a dialog that ignores Stop.
        """
        logger.info("Stop requested before describing started")
        self._run_cancel.set()
        self._reset_stopped_run_state()
        # The progress window stays open, saying it is stopping, until the
        # extraction or save thread has wound down and its save has finished:
        # one window with a spoken state, progress still landing in it. Closing
        # it here left minutes of silence on a large save, and the save's own
        # window then took focus from the "stopped" message.
        dlg = self.batch_progress_dialog
        if dlg:
            dlg.mark_stopping()
        else:
            self.SetStatusText("Stopping…", 0)
        # No list refresh here: it moved focus to the image list, behind the
        # Stopping window, so its title changes went unspoken. The run's end
        # refreshes (_announce_stopped_before_describing).

    def _announce_stopped_before_describing(self, described: bool = False) -> None:
        """Tell the user a batch stopped, once it really has."""
        self._close_progress_dialog()
        self.refresh_image_list()
        self.SetStatusText("Batch processing stopped", 0)
        first = ("Batch processing stopped.\n\nCompleted descriptions have been saved. "
                 if described else
                 "Batch processing stopped before describing started.\n\n")
        show_info(self, first + "Videos whose frames were fully extracted keep them; "
                        "any video still being extracted will be extracted again next time.")
        self._focus_current_mode()

    def _close_progress_dialog(self):
        """Close the batch progress dialog and restore the menus it disabled."""
        if self.batch_progress_dialog:
            self.batch_progress_dialog.Close()
            self.batch_progress_dialog = None
        self._batch_active = False
        if hasattr(self, 'show_batch_progress_item'):
            self.show_batch_progress_item.Enable(False)
        if hasattr(self, 'workspace_stats_item'):
            self.workspace_stats_item.Enable(True)

    def _begin_stage(self, name: str, total: int, can_interrupt: bool = False,
                     can_stop: Optional[bool] = None):
        """Advance the progress dialog to the next stage. Main thread only."""
        dlg = self.batch_progress_dialog
        if not dlg:
            self.SetStatusText(f"{name}…", 0)
            return
        self._stage_no = getattr(self, '_stage_no', 0) + 1
        self._stage_last_paint = 0.0
        dlg.begin_stage(
            name, total,
            stage_index=self._stage_no,
            stage_count=getattr(self, '_stage_count', 0),
            can_interrupt=can_interrupt,
            can_stop=can_stop,
        )

    def _stage_progress(self, done: int, total: int, name: str = ""):
        """Progress callback for the extract/save stages. Safe from any thread.

        update_progress() rebuilds the whole stats ListBox, so repainting on every
        item would swamp the event loop on a large workspace. Repaint at most ~8×/sec,
        always including the final item so the stage ends on an exact count.
        """
        now = time.time()
        # Always paint the final item so a stage ends on an exact count. With an
        # unknown total (0) there is no final item, so everything is throttled.
        is_final = total > 0 and done >= total
        if not is_final and (now - getattr(self, '_stage_last_paint', 0.0)) < 0.125:
            return
        self._stage_last_paint = now
        dlg = self.batch_progress_dialog
        if dlg:
            wx.CallAfter(dlg.update_progress, done, total, image_name=name)
        else:
            wx.CallAfter(self.SetStatusText, f"{done} of {total}  {name}", 0)

    def _run_with_progress(self, stage_name: str, total: int, work,
                           show_after: float = 0.0):
        """Run `work(progress_cb)` off the main thread while the dialog repaints.

        ``show_after``: seconds to wait before showing the progress window. A
        quick job (opening a small workspace) then finishes with no window
        flashing up and a screen reader announcing a dialog for nothing.

        Saving a large workspace writes one sidecar per item — 7,674 items over a
        network share measured at ~2 minutes — and doing that inline froze the UI
        completely: no repaint, so the status bar could not update and screen
        readers announced nothing.

        Several callers depend on a synchronous return value (Save/Save As return
        a bool the caller branches on), so rather than restructure them, the work
        moves to a thread and the main thread pumps the event loop until it
        finishes. SafeYield keeps every window except the progress dialog disabled,
        so the pumped loop cannot re-enter another handler.

        Returns whatever `work` returned; re-raises whatever it raised.
        """
        state = {}
        # The dialog, once there is one. progress_cb runs on the worker thread
        # and may fire before the dialog exists (show_after): it keeps only
        # the latest count, which is shown when the dialog appears.
        shown = {'dlg': None, 'last': None}
        last_paint = [0.0]

        def progress_cb(done, tot, name=""):
            shown['last'] = (done, tot, name)
            now = time.time()
            is_final = tot > 0 and done >= tot
            if not is_final and (now - last_paint[0]) < 0.125:
                return
            last_paint[0] = now
            dlg = shown['dlg']
            if dlg:
                wx.CallAfter(dlg.update_progress, done, tot, image_name=name)

        def runner():
            try:
                state['value'] = work(progress_cb)
            except BaseException as exc:      # re-raised on the main thread below
                state['error'] = exc
            finally:
                state['done'] = True

        standalone = owns_dialog = False
        dlg = None
        # Every progress save (Save, Save As, a batch's own saves) pumps
        # events here; a batch completion arriving meanwhile is queued and
        # delivered once the outermost pump ends (see on_workflow_complete).
        # A depth, not a flag: an inner pump must not end the guard early.
        if self._progress_pump_depth == 0:
            # Where focus was, for an error reported once the progress window is gone.
            self._focus_before_progress = wx.Window.FindFocus()
        self._progress_pump_depth += 1
        try:
            threading.Thread(target=runner, daemon=True).start()
            try:
                deadline = time.monotonic() + show_after
                while not state.get('done') and time.monotonic() < deadline:
                    wx.SafeYield(None, True)      # every window disabled, briefly
                    time.sleep(0.02)
                # Without show_after the dialog is always set up, even if the
                # work already finished: a batch's own save advances the
                # shared dialog's stage counter here ("step 2 of 3").
                if show_after <= 0 or not state.get('done'):
                    # A batch owns the shared dialog: its stage counter, its
                    # labels, its describe progress. A save started mid-batch
                    # must not touch any of that -- doing so relabelled the
                    # running batch and pushed the counter past its own total
                    # ("Saving workspace (step 4 of 3)"). Give this work its
                    # own throwaway dialog instead.
                    standalone = self._progress_window_in_use()
                    if standalone:
                        dlg = BatchProgressDialog(self, total) if BatchProgressDialog else None
                        if dlg:
                            dlg.begin_stage(stage_name, total, can_interrupt=False)
                            dlg.Show()
                            dlg.Raise()
                    else:
                        # stage_count 0 suppresses "step N of M" -- a
                        # standalone save is not part of a multi-stage run.
                        owns_dialog = self.batch_progress_dialog is None
                        dlg = self._ensure_progress_dialog({}, 0)
                        if dlg and not dlg.IsShown():
                            dlg.Show()
                        self._begin_stage(stage_name, total)
                    shown['dlg'] = dlg
                    if dlg and shown['last']:
                        done, tot, name = shown['last']
                        dlg.update_progress(done, tot, image_name=name)
                while not state.get('done'):
                    # Its Close button and Escape only hide it, and SafeYield
                    # keeps every other window disabled: hidden, the user is
                    # left with no window that answers until the work ends
                    # (#492 review). So it comes back.
                    if dlg and not dlg.IsShown():
                        dlg.Show()
                        dlg.Raise()
                    wx.SafeYield(dlg, True)
                    time.sleep(0.02)
                wx.SafeYield(dlg, True)           # drain queued progress CallAfters
            finally:
                if standalone:
                    if dlg:
                        dlg.Destroy()
                elif owns_dialog:
                    self._close_progress_dialog()
        finally:
            # Always, even if starting the thread or closing the dialog
            # raised: a depth left above 0 deferred every later batch
            # completion forever.
            self._progress_pump_depth -= 1
            if self._progress_pump_depth == 0:
                # A deferred error report carries its own copy; none outlives this window.
                self._focus_before_progress = None
                pending, self._deferred_completions = self._deferred_completions, []
                for snapshot in pending:
                    wx.CallAfter(self._deliver_completion, snapshot)

        if 'error' in state:
            raise state['error']
        return state.get('value')

    def _launch_batch(self, to_process: list, options: dict, skip_existing: bool,
                      video_preamble: str = None, video_failures: list = None,
                      extraction=None, extraction_videos: Optional[list] = None):
        """Start a batch image-processing run.

        Single entry point for all batch starts. With `extraction` (from
        _extract_then_launch), describing starts with `to_process` and its
        queue stays open: extraction() is called once describing has started,
        and adds each video's frames as it finishes.
        """
        # Continues the run extraction began, or starts one. The run stays
        # "preparing" (Stop cancels it, new runs are refused) until the describe
        # worker has actually started — so anything raised before then must
        # end the run, or every later Process is refused until restart.
        cancel = self._begin_run()
        try:
            self._launch_batch_impl(cancel, to_process, options, skip_existing,
                                    video_preamble, video_failures,
                                    extraction, extraction_videos)
        except Exception as exc:
            self._abort_run(cancel, exc)

    def _abort_run(self, cancel: threading.Event, exc: BaseException) -> None:
        """A run failed before describing started: end it and reset the UI."""
        logger.error(f"Batch could not start: {exc}", exc_info=exc)
        self._end_run(cancel)
        worker = self.batch_worker
        if worker is not None and not worker.is_alive():
            self.batch_worker = None
        # Undo only what this run set. A batch halted earlier keeps its
        # batch_state and pending flags until this run replaces them, and a
        # failed start must not wipe that resume information.
        if self.workspace:
            state = self._preparing_state
            if state is not None and self.workspace.batch_state is state:
                self.workspace.batch_state = None
            for fp in self._preparing_queue or ():
                item = self.workspace.items.get(fp)
                if item is not None and item.processing_state == "pending":
                    item.processing_state = None
                    item.batch_queue_position = None
            # ...and put back what this run replaced: an older halted
            # batch's batch_state, and its images' flags (#352).
            if (self.workspace.batch_state is None
                    and getattr(cancel, 'prev_batch_state', None) is not None):
                self.workspace.batch_state = cancel.prev_batch_state
            for fp, (state_, pos) in (getattr(cancel, 'prev_flags', None) or {}).items():
                item = self.workspace.items.get(fp)
                if item is not None and item.processing_state is None:
                    item.processing_state = state_
                    item.batch_queue_position = pos
        self._preparing_queue = self._preparing_state = None
        try:
            self._close_progress_dialog()
            self.processing_items.clear()
            self.refresh_image_list()
        except Exception:
            logger.exception("Cleanup after a failed batch start also failed")
        show_error(self, f"The batch could not start:\n{exc}")

    def _save_bundle_with_progress(self) -> None:
        """Full save off the main thread with a progress window.

        A full save writes one sidecar per item; inline on the main thread it
        froze the window for minutes on a large workspace.
        """
        if not self.workspace_file or not self.workspace:
            return
        snap_seq = self._checkpointer.snapshot_seq()
        ws_dict = self.workspace.to_dict()
        self._run_with_progress(
            # Changed items only, matching what _save_bundle writes.
            "Saving workspace", len(self._items_needing_save(ws_dict.get("items") or {})),
            lambda cb: self._save_bundle(progress=cb, ws_dict=ws_dict, snap_seq=snap_seq),
        )

    def _deliver_completion(self, snapshot) -> None:
        if self and not self.IsBeingDeleted():
            self.on_workflow_complete(snapshot)

    def _launch_batch_impl(self, cancel: threading.Event, to_process: list,
                           options: dict, skip_existing: bool, video_preamble,
                           video_failures=None, extraction=None,
                           extraction_videos=None):
        """Body of _launch_batch; see there."""
        if not to_process and extraction is None:
            self._end_run(cancel)
            # The progress dialog may already be open from an earlier stage
            # (e.g. video extraction produced no new frames) — close it before
            # the message box so it isn't left behind at 0%.
            self._close_progress_dialog()
            show_info(self, "All images already have descriptions.")
            return

        # Extracted frames reach the bundle in the "Saving workspace" stage
        # below, off the main thread with every other item. Writing them here
        # first, on the main thread, took seconds on a large library and froze
        # the window.
        #
        # The rebuild is only to show frames just extracted. When every image
        # in the batch is in the tree already it changed nothing and cost 10
        # seconds on Kelly's 12,906-item workspace as the dialog closed.
        if self._tree_lacks_any(to_process):
            self.refresh_image_list()
        self.mark_modified()

        # A new batch's failure count (not in _ensure_progress_dialog: that
        # also opens the window for a plain save, which reset the count before
        # the end-of-batch summary could read it).
        self._reset_batch_failures()
        # Videos whose frames could not be extracted: already counted in the
        # progress window, and reported with the image failures at the end.
        self._batch_video_failures = list(video_failures or ())

        # What this run replaces, for _abort_run to put back if it fails to
        # start: an older halted batch's batch_state, and the flags of the
        # images it re-marks (an image in both batches) (#352).
        cancel.prev_batch_state = self.workspace.batch_state
        cancel.prev_flags = {
            fp: (it.processing_state, it.batch_queue_position)
            for fp in to_process
            if (it := self.workspace.items.get(fp)) is not None
            and it.processing_state in ("pending", "paused")}
        # Mark items as pending (recorded first, so _abort_run can undo it)
        self._preparing_queue = list(to_process)
        for i, fp in enumerate(to_process):
            if fp in self.workspace.items:
                it = self.workspace.items[fp]
                it.processing_state = "pending"
                it.batch_queue_position = i

        # Store batch_state so resume works
        try:
            from ai_providers import provider_uses_prompt
        except ImportError:
            from imagedescriber.ai_providers import provider_uses_prompt
        takes_prompt = provider_uses_prompt(options['provider'])
        self._preparing_state = self.workspace.batch_state = {
            "provider": options['provider'],
            "model": options['model'],
            # "none" for a provider that takes no prompt, so the workspace and the
            # resume question don't name a style it never saw.
            "prompt_style": options.get('prompt_style', 'default') if takes_prompt else "none",
            "custom_prompt": options.get('custom_prompt') if takes_prompt else "",
            "geocode_enabled": options.get('geocode_enabled', False),
            # Resume reads it back, so a resumed batch embeds as this one did.
            "embed_after_process": options.get('embed_after_process', False),
            "total_queued": len(to_process),
            "started": datetime.now().isoformat(),
        }
        if extraction_videos:
            # Resume extracts whichever of these still have no frames.
            self.workspace.batch_state["videos"] = list(extraction_videos)
        # The run's own batch_state: frames are queued into it only while it
        # is still the workspace's (Stop and completion clear it).
        cancel.state = self.workspace.batch_state

        worker = BatchProcessingWorker(
            self,
            to_process,
            options['provider'],
            options['model'],
            options['prompt_style'],
            options.get('custom_prompt', ''),
            None,  # prompt_config_path
            skip_existing,
            progress_offset=0,
            geocode=options.get('geocode_enabled', False),
            logs_dir=self._workspace_logs_dir(),
            video_preamble=video_preamble,
            embed_after_process=options.get('embed_after_process', False),
            queue_open=extraction is not None,
        )
        self.batch_worker = worker
        cancel.worker = worker
        self.batch_start_time = time.time()
        self.batch_processing_times = []

        # Make sure the dialog exists even on paths that reach _launch_batch
        # without going through on_process_all's staged setup.
        self._ensure_progress_dialog(options, self._run_stage_count())

        def _start_describing():
            try:
                # Stop pressed during the save stage: the stop already reset
                # the UI and cleared batch_state, but this save was writing
                # "pending" flags from its snapshot — save again so they don't
                # come back as a batch to resume. Then never start the worker
                # (it used to call .start() on the None the stop left behind).
                if cancel.is_set() or self.batch_worker is not worker:
                    logger.info("Batch stopped before describing started")
                    # The run stays busy until this resave is done: it pumps
                    # events, and a run started meanwhile would share its
                    # progress window and race its manifest write.
                    try:
                        self._flush_checkpoints()
                        if not _closing(cancel):
                            self._save_bundle_with_progress()
                    finally:
                        self._end_run(cancel)
                    if not _closing(cancel):
                        self._announce_stopped_before_describing()
                    return
                self._preparing_queue = self._preparing_state = None
                if extraction is None:
                    self._end_run(cancel)
                    self._begin_stage("Describing", len(to_process), can_interrupt=True)
                else:
                    # The run stays busy until extraction ends; Stop stops both.
                    self._begin_stage("Describing and extracting frames",
                                      len(to_process), can_interrupt=True)
                worker.start()
                cancel.describing = True
                # Recorded, so a failure from here on can put them back.
                cancel.prev_flags.update(self._forget_older_batch(to_process))
                if extraction is not None:
                    extraction()
                    self.SetStatusText(
                        f"Describing {len(to_process)} images while extracting frames "
                        f"from {len(extraction_videos or ())} videos…", 0)
                else:
                    self.SetStatusText(f"Processing {len(to_process)} images…", 0)
            except Exception as exc:
                # Started but its extraction couldn't: an open queue would
                # wait for frames forever and keep every later run refused.
                if worker.is_alive():
                    worker.stop()
                    self._stopping_worker = worker
                # What _abort_run undoes; cleared above once the start looked
                # done, so a failed start left a batch_state to resume (#352).
                self._preparing_state = getattr(cancel, 'state', None)
                self._preparing_queue = list(to_process)
                self._abort_run(cancel, exc)
                if self.batch_worker is worker:
                    self.batch_worker = None

        # Save the workspace before describing starts. This writes a sidecar per
        # item, so it is done on a worker thread reporting into the progress
        # dialog — inline it froze the UI with no repaint for the whole save.
        if self.workspace_file:
            # Snapshot on the main thread — see _save_bundle's ws_dict docstring.
            pre_save_seq = self._checkpointer.snapshot_seq()
            pre_save_dict = self.workspace.to_dict()
            # Changed items only, matching what _save_bundle writes.
            self._begin_stage("Saving workspace",
                              len(self._items_needing_save(pre_save_dict.get("items") or {})),
                              can_stop=True)

            def _do_save():
                try:
                    self._save_bundle(progress=self._stage_progress,
                                      ws_dict=pre_save_dict,
                                      snap_seq=pre_save_seq)
                except Exception as exc:
                    logger.error(f"Pre-describe save failed: {exc}", exc_info=True)
                wx.CallAfter(_start_describing)

            threading.Thread(target=_do_save, daemon=True).start()
        else:
            _start_describing()

    def on_process_undescribed(self, event):
        """Menu handler: Process undescribed images across the ENTIRE workspace."""
        self.on_process_all(event, skip_existing=True)

    def on_redescribe_all(self, event):
        """Menu handler: Redescribe every image in the ENTIRE workspace."""
        self.on_process_all(event, skip_existing=False)

    def on_process_undescribed_folder(self, event):
        """Menu handler: Process undescribed images in the selected folder only."""
        self._process_selected_folder(event, skip_existing=True)

    def on_redescribe_folder(self, event):
        """Menu handler: Redescribe every image in the selected folder."""
        self._process_selected_folder(event, skip_existing=False)

    def _process_selected_folder(self, event, skip_existing: bool):
        """Shared entry point for the two folder-scoped menu commands."""
        scope = self._selected_folder_scope()
        if scope is None:
            show_warning(
                self,
                "Select a folder in the image tree first.\n\n"
                "To process the whole workspace, use the \"Entire Workspace\" "
                "commands in the Process menu."
            )
            return

        paths, label = scope
        if not paths:
            show_info(self, f"No images found in \"{label}\".")
            return

        logger.info(
            f"Folder-scoped batch: folder={label!r}, paths={len(paths)}, "
            f"skip_existing={skip_existing}"
        )
        self.on_process_all(
            event,
            skip_existing=skip_existing,
            scope_paths=paths,
            scope_label=label,
        )

    def on_save_description(self, event):
        """Save edited description"""
        if not self.current_image_item:
            return

        new_text, problem = self._editor_text_to_save()
        if problem:
            show_warning(self, problem)
            return
        if not new_text:
            show_warning(self, "Description is empty")
            return

        # Update the description being shown (#482: it was always the latest,
        # so editing an older one overwrote the newest), or create one.
        index = self._shown_description_index()
        if index is not None:
            self.current_image_item.descriptions[index].text = new_text
        else:
            # Create new description
            desc = ImageDescription(
                text=new_text,
                model="manual",
                prompt_style="edited"
            )
            self.current_image_item.add_description(desc)

        self.mark_modified()
        self.refresh_image_list()
        self.SetStatusText("Description saved", 0)

    def on_new_workspace(self, event):
        """Create new workspace"""
        if self._refuse_workspace_change():
            return
        if not self.confirm_unsaved_changes():
            return

        # Create new workspace
        self.workspace = ImageWorkspace(new_workspace=True)
        self.workspace_file = None
        self.current_image_item = None

        # Clear UI
        self.image_list.DeleteAllItems()
        self._tree_nodes = {}   # node ids die with DeleteAllItems
        self._image_tree_root = self.image_list.AddRoot("Images")
        self.description_text.SetValue("")
        self.image_info_label.SetLabel("No image selected")

        # Update status
        self.SetStatusText("New workspace created", 0)
        self.SetStatusText("No images", 1)
        self.update_window_title("ImageDescriber", "Untitled")
        self.process_btn.Enable(False)
        self.save_desc_btn.Enable(False)
        self.clear_modified()

    def on_open_workspace(self, event):
        """Open a .idtw workspace bundle."""
        # Before the unsaved-changes question and the folder picker, not
        # after them in load_workspace.
        if self._refuse_workspace_change():
            return
        if not self.confirm_unsaved_changes():
            return

        default_dir = str(Path(self.workspace_file).parent) if self.workspace_file else ""
        dlg = wx.DirDialog(
            self, "Open Workspace Bundle (.idtw folder)",
            defaultPath=default_dir,
            style=wx.DD_DEFAULT_STYLE | wx.DD_DIR_MUST_EXIST,
        )
        try:
            if dlg.ShowModal() != wx.ID_OK:
                return
            path = dlg.GetPath()
        finally:
            dlg.Destroy()

        try:
            from idt_core.workspace import Workspace
        except ImportError:
            show_error(self, "idt_core is not available in this build.")
            return

        if not Workspace.is_bundle(Path(path)):
            show_error(
                self,
                "That folder is not a workspace bundle (no manifest.json found).\n\n"
                "Choose a .idtw folder created by ImageDescriber or the idt CLI.",
            )
            return

        self.load_workspace(path)

    def load_workspace(self, file_path):
        """Load a .idtw workspace bundle."""
        if self._refuse_workspace_change():
            return
        try:
            logger.info(f"Loading workspace bundle: {file_path}")
            from idt_core.workspace import Workspace
            from idt_core.gui_bridge import bundle_to_gui_workspace_dict

            if not Workspace.is_bundle(Path(file_path)):
                show_error(self, f"Not a valid .idtw workspace bundle:\n{file_path}")
                return

            # Read off the UI thread, with a progress window. Every item is a
            # sidecar file; on a cold start 12,906 of them in a OneDrive
            # folder took 95 seconds, read here on the UI thread, and Windows
            # called ImageDescriber "Not Responding" the whole time (Kelly,
            # 11/19/2026). Warm, the same read takes about 3 seconds.
            def _read(progress):
                opened = Workspace.open(Path(file_path))
                return opened, bundle_to_gui_workspace_dict(opened, progress=progress)

            # A folder scan still running would share the progress window and
            # keep adding its files to the workspace this replaces; stop it,
            # as Load Directory does (#492 review).
            if self.scan_worker:
                self.scan_worker.stop()
                self.scan_worker = None
            bundle, data = self._run_with_progress("Opening workspace", 0, _read,
                                                   show_after=0.5)
            # The app may have started closing while the read ran (an update
            # download, a logoff): don't build into a window on its way out.
            if self._window_closing or not self or self.IsBeingDeleted():
                return

            self.workspace = ImageWorkspace.from_dict(data)
            # A picture from the workspace just closed must not stay current (#501 review).
            self.current_image_item = None
            self.workspace_file = Path(file_path)
            self.workspace.saved = True
            # What is on disk now, so a save writes only what changes from here.
            self._remember_saved(self.workspace.to_dict().get("items") or {}, replace=True)
            self.cached_ollama_models = self.workspace.cached_ollama_models

            # Seed geocode preference from the workspace so the ProcessingOptionsDialog
            # defaults match what this workspace was described with.
            if bundle.geocode_enabled:
                self.config['geocode_enabled'] = True

            self.refresh_image_list()
            self.update_window_title("ImageDescriber", Path(file_path).name)

            count = len(self.workspace.items)
            self.SetStatusText(f"Workspace loaded: {Path(file_path).name}", 0)
            self.SetStatusText(f"{count} images", 1)
            self.clear_modified()
            # Focus on the image tree (the Viewer's list in Viewer mode), as
            # every other way of filling the list does. After this handler, so
            # the progress window and any warning below have closed first:
            # otherwise focus was left wherever the Open dialog returned it,
            # and a screen reader said nothing about the workspace (#493).
            wx.CallAfter(self._focus_current_mode)

            if hasattr(self.workspace, 'load_failures') and self.workspace.load_failures:
                failed_count = len(self.workspace.load_failures)
                failure_details = "\n".join(
                    [f"  • {Path(p).name}: {err}"
                     for p, err in self.workspace.load_failures[:5]]
                )
                if failed_count > 5:
                    failure_details += f"\n  ... and {failed_count - 5} more"
                show_warning(self,
                    f"Loaded with {failed_count} unrestorable items "
                    f"(out of {count + failed_count} total).\n\n"
                    f"Failed items:\n{failure_details}",
                    "Partial Workspace Load")
            else:
                logger.info(f"Workspace loaded: {count} items")

            if self.workspace.batch_state:
                wx.CallAfter(self.prompt_resume_batch)

        except ImportError:
            show_error(self, "idt_core is not available in this build.")
        except Exception as e:
            logger.error(f"Error loading workspace: {e}", exc_info=True)
            show_error(self, f"Error loading workspace:\n{e}")

    def on_save_workspace_as(self, event):
        """Save workspace to a new bundle location."""
        self._prompt_and_create_bundle("Save Workspace As")

    def on_save_workspace(self, event) -> bool:
        """Save workspace to its current bundle, or prompt for location if unsaved.

        Returns False when no save happened (the save window was cancelled, or saving
        failed), so "Save before closing?" doesn't go on to close."""
        if self.workspace_file:
            # Writes one sidecar per item — slow enough on a large workspace to
            # look hung, so run it with the progress dialog like the other paths.
            # Snapshot on the main thread: this save can be started while a batch
            # is still adding items, and building the dict on the worker thread
            # could iterate the items mapping mid-mutation.
            snap_seq = self._checkpointer.snapshot_seq()
            ws_dict = self.workspace.to_dict() if self.workspace else {}
            # Only the items that changed are written (see _items_needing_save).
            total = len(self._items_needing_save(ws_dict.get("items") or {}))
            try:
                from idt_core.workspace import Workspace
                bundle_there = Workspace.is_bundle(Path(self.workspace_file))
            except Exception:                                       # noqa: BLE001
                bundle_there = False
            if total == 0 and bundle_there:
                # Nothing to write but the manifest: quick, so no progress dialog
                # (one with a total of 0 reads as "unknown" to a screen reader).
                return bool(self._save_bundle(ws_dict=ws_dict, snap_seq=snap_seq))
            try:
                return bool(self._run_with_progress(
                    "Saving workspace", total,
                    lambda cb: self._save_bundle(progress=cb, ws_dict=ws_dict,
                                                 snap_seq=snap_seq),
                ))
            except Exception as exc:                                # noqa: BLE001
                # _save_bundle reports its own failures; this is the progress window's.
                logger.error(f"Save failed: {exc}", exc_info=True)
                self._report_save_error(Path(self.workspace_file).name, exc)
                return False
        return bool(self._prompt_and_create_bundle("Save Workspace"))

    # ---- Saving only what changed -------------------------------------------
    #
    # A save used to rewrite one sidecar per item for the whole workspace: on a
    # 12,911-item photo library, adding two descriptions meant thousands of file
    # writes behind a progress dialog. Each item's dict is fingerprinted when the
    # workspace is opened or written, and a save writes only items whose
    # fingerprint changed (measured: 0.18 s to fingerprint 12,911 items).

    @staticmethod
    def _item_fingerprint(item: dict) -> str:
        import hashlib
        return hashlib.sha1(json.dumps(item, sort_keys=True, default=str).encode("utf-8")).hexdigest()

    def _remember_saved(self, items: dict, replace: bool = False) -> None:
        """Record ``items`` (file path -> item dict) as what is on disk now."""
        owner = (str(self.workspace_file), id(self.workspace))
        if replace or getattr(self, "_saved_owner", None) != owner:
            self._saved_fingerprints = {}
            self._saved_owner = owner
        for key, item in items.items():
            self._saved_fingerprints[key] = self._item_fingerprint(item)

    def _items_needing_save(self, items: dict) -> dict:
        """The items whose saved copy is out of date: all of them when nothing has
        been recorded for this workspace and bundle (a different workspace, or one
        never opened or written in this session)."""
        owner = (str(self.workspace_file), id(self.workspace))
        known = getattr(self, "_saved_fingerprints", {})
        if getattr(self, "_saved_owner", None) != owner:
            return dict(items)
        return {key: item for key, item in items.items()
                if known.get(key) != self._item_fingerprint(item)}

    def _save_bundle(self, progress=None, ws_dict=None, snap_seq=None) -> bool:
        """Persist the current workspace to its open .idtw bundle. True if it was saved.

        False when saving failed (it says so in an error box), so "Save before closing?"
        doesn't go on and close: a failed save into a bundle in OneDrive, or on a full
        disk, used to count as saved and the work was lost (4.9.2 review).

        Args:
            progress: Optional callback progress(done, total, name) invoked after
                each item is written.  Supplying it also marks the save as running
                on a worker thread, so every wx call is marshalled back to the main
                thread — writing a large workspace inline used to block the UI with
                no repaint, which left the status bar frozen and screen readers silent.
            ws_dict: Pre-built workspace.to_dict() snapshot. Callers that save from
                a worker thread MUST pass one taken on the main thread: a batch
                adds items and descriptions as it runs, so building the dict here
                could iterate the items mapping while another thread mutates it.
            snap_seq: ``self._checkpointer.snapshot_seq()`` taken together with
                ws_dict. It orders this save against the batch checkpoint
                writer, so neither overwrites a newer copy of an item.
        """
        if not self.workspace_file:
            return False

        off_thread = progress is not None

        def _ui(fn, *a):
            """Run a wx call on the main thread when saving off-thread."""
            if off_thread:
                wx.CallAfter(fn, *a)
            else:
                fn(*a)

        bundle_path = Path(self.workspace_file)
        try:
            from idt_core.workspace import Workspace
            from idt_core.gui_bridge import (gui_item_to_ws_item, sidecar_name_index,
                                             _gui_chat_item_to_bundle, _image_descriptions,
                                             record_described_with)
        except ImportError:
            return False
        # Before Workspace.open, which quietly creates an empty bundle when the
        # folder is gone (renamed or deleted in Explorer, a OneDrive conflict):
        # then nothing is on disk, and every item must be written.
        bundle_was_there = Workspace.is_bundle(bundle_path)
        try:
            # The snapshot first: the manifest below reads its descriptions. Off the main
            # thread the live items can change under a walk of them while a batch runs.
            if ws_dict is None:
                snap_seq = self._checkpointer.snapshot_seq()
                ws_dict = self.workspace.to_dict()
            elif snap_seq is None:
                # Unnumbered snapshot: treat it as older than any checkpoint
                # so it never overwrites a description the writer has saved.
                snap_seq = 0
            all_items = ws_dict.get("items") or {}

            # Hold the checkpoint lock across this read-modify-write of the
            # manifest: the batch writer refreshes the same file, and an
            # interleaving would put back its stale defaults over ours.
            with self._checkpointer.lock:
                ws = Workspace.open(bundle_path)
                self.workspace.cached_ollama_models = self.cached_ollama_models
                self.workspace.modified = datetime.now().isoformat()
                ws.batch_state = self.workspace.batch_state
                ws.cached_ollama_models = self.cached_ollama_models
                ws.modified = self.workspace.modified

                # Whether it has descriptions, and the provider, model and prompt of the
                # newest one, as `idt describe` records them. Before, only a batch still in
                # progress (batch_state) set the model, so a finished workspace kept the
                # default and `idt describe --showgui` asked for a model the PC didn't have.
                record_described_with(ws, _image_descriptions(all_items))

                ws.save_manifest()
                self._checkpointer.note_manifest(bundle_path)

            # One walk of descriptions/ instead of one per item without a sidecar.
            index = sidecar_name_index(ws)
            gui_items = (self._items_needing_save(all_items) if bundle_was_there
                         else dict(all_items))
            checkpointer = self._checkpointer
            for file_path, gui_item in all_items.items():
                if file_path in gui_items:
                    continue
                if str(file_path).startswith("chat:"):
                    # Unchanged chat: write it anyway when its file is missing
                    # (saves before #403 never wrote chats to an existing bundle).
                    chat_id = str(file_path).split("chat:", 1)[1]
                    # No id (a hand-made file): save_chat would invent one on
                    # every save and write a new copy each time.
                    if chat_id and not (ws.chats_dir / f"{chat_id}.json").exists():
                        gui_items[file_path] = gui_item
                    continue
                if f"{Path(file_path).name}.json" not in index:
                    # Unchanged here, but its sidecar is gone from disk (deleted
                    # outside the app): write it, as the old full save would have.
                    gui_items[file_path] = gui_item
                    continue
                # Unchanged and on disk: claim it without writing, so a batch
                # checkpoint queued before this snapshot cannot land after it with
                # an older copy -- what the full save's claim of every item did.
                with checkpointer.lock:
                    checkpointer.claim(bundle_path, file_path, snap_seq)
            total_items = len(gui_items)
            for done, (file_path, gui_item) in enumerate(gui_items.items(), start=1):
                if str(file_path).startswith("chat:"):
                    # Chats live in the bundle's chats/ store, written the same
                    # way Save As writes them (#403: they used to be skipped, so
                    # a chat started in a saved workspace was lost on reopen).
                    if str(file_path).split("chat:", 1)[1]:
                        _gui_chat_item_to_bundle(ws, file_path, gui_item)
                    if progress:
                        progress(done, total_items,
                                 gui_item.get("display_name") or "Chat")
                    continue
                # Per item, so a batch's checkpoints interleave with a long save.
                with checkpointer.lock:
                    if checkpointer.claim(bundle_path, file_path, snap_seq):
                        ws.save_item(gui_item_to_ws_item(ws, file_path, gui_item, index))

                if progress:
                    progress(done, total_items, Path(file_path).name)

            self.workspace.saved = True
            _ui(self._remember_saved, gui_items)
            _ui(self.clear_modified)
            _ui(self.SetStatusText, f"Saved: {bundle_path.name}", 0)
            logger.info(f"Saved bundle: {bundle_path} ({total_items} changed items written)")
            return True
        except Exception as exc:
            logger.error(f"Bundle save failed: {exc}", exc_info=True)
            _ui(self._report_save_error, bundle_path.name, exc)
            return False

    def _workspace_logs_dir(self):
        """Return the logs/ dir inside the .idtw bundle, or None."""
        if self.workspace_file and Path(self.workspace_file).is_dir():
            return Path(self.workspace_file) / "logs"
        return None

    def _propose_workspace_name_from_content(self) -> str:
        """Propose a workspace name based on content

        Returns:
            str: Proposed workspace name
        """
        # Try to find most representative content

        # Handle empty workspace (no workspace object yet)
        if not self.workspace or not self.workspace.items:
            return f"workspace_{datetime.now().strftime('%Y%m%d')}"

        # Option 1: If there are directory paths, use the first one
        if self.workspace.directory_paths:
            dir_path = Path(self.workspace.directory_paths[0])
            return f"{dir_path.name}_{datetime.now().strftime('%Y%m%d')}"

        # Option 2: If there are videos, use the first video name
        videos = [item for item in self.workspace.items.values() if item.item_type == "video"]
        if videos:
            video_name = Path(videos[0].file_path).stem
            return f"{video_name}_{datetime.now().strftime('%Y%m%d')}"

        # Option 3: If downloaded images, propose download_date
        downloads = [item for item in self.workspace.items.values()
                    if hasattr(item, 'download_url') and item.download_url]
        if downloads:
            return f"downloads_{datetime.now().strftime('%Y%m%d')}"

        # Fallback: workspace_date
        return f"workspace_{datetime.now().strftime('%Y%m%d')}"

    def on_export_descriptions(self, event):
        """Export all descriptions to text or HTML file (like CLI output)"""
        if not self.workspace or not self.workspace.items:
            show_warning(self, "No descriptions to export. Add images and process them first.")
            return

        # Ask user where to save with format options
        default_dir = str(Path.home() / "Desktop")
        default_file = "exported_descriptions.txt"

        file_path = save_file_dialog(
            self,
            "Export Descriptions",
            "Text files (*.txt)|*.txt|HTML files (*.html)|*.html|All files (*.*)|*.*",
            default_dir,
            default_file
        )

        if not file_path:
            return  # User cancelled

        try:
            # Determine format by file extension
            path = Path(file_path)
            if path.suffix.lower() == '.html':
                self.export_descriptions_to_html(file_path)
            else:
                self.export_descriptions_to_text(file_path)
            show_info(self, f"Successfully exported descriptions to:\n{file_path}")
        except Exception as e:
            show_error(self, f"Error exporting descriptions:\n{e}")

    def _resolve_copy_originals(self) -> bool:
        """Whether to copy originals into the bundle when saving.

        Uses the last processing-dialog choice for this session if present, else the
        shared idt config default (~/.idt/config.json copy_originals). Keeps the GUI
        and CLI reading the same default. See docs/design/image-handling-lifecycle.md.
        """
        try:
            from idt_core.config import UserConfig
            default = UserConfig.load().copy_originals
        except Exception:
            default = False
        return bool(self.config.get('copy_originals', default))

    def _ensure_workspace(self) -> None:
        """Make an empty workspace in memory when none is open.

        ImageDescriber starts with no workspace (``self.workspace`` is None) until
        pictures are loaded. A command that can be the first thing used, and that saves
        or adds items, calls this before touching ``self.workspace``."""
        if self.workspace is None:
            self.workspace = ImageWorkspace(new_workspace=True)

    def _ensure_saved_bundle(self, context: str = "this operation") -> bool:
        """Guarantee a real .idtw bundle exists before writing derived files.

        Video frame extraction and URL downloads write into ``<bundle>/derived/``.
        When no bundle has been saved yet, those files would otherwise land in a
        scratch folder disconnected from any workspace and get lost — the cause of
        "extracted frames not found" after Process All. This creates a bundle under
        the workspace root (~/Documents/idt) first: silently when the source folder
        is known (named after it), otherwise by prompting for a location.

        Returns True if a saved, named bundle is available afterward; False if the
        user cancelled or creation failed.
        """
        if self.workspace_file and not is_untitled_workspace(Path(self.workspace_file).stem):
            return True
        # Silent auto-save under ~/Documents/idt when we know the source folder.
        if self.workspace and self.workspace.directory_paths:
            self._auto_save_bundle()
            if self.workspace_file and not is_untitled_workspace(Path(self.workspace_file).stem):
                return True
        # No source folder to name the bundle after (e.g. a video picked via file
        # dialog into an empty workspace): ask the user where to create it.
        return self._prompt_and_create_bundle(f"Save Workspace Bundle before {context}")

    def _auto_save_bundle(self) -> None:
        """Auto-create a .idtw bundle after batch completes with no saved workspace.

        Always saves to ~/Documents/idt/<name> so the bundle is local, never on a
        read-only network share next to the source images. Whether images are copied
        in or referenced in place follows the copy-originals setting.
        """
        if not self.workspace or not self.workspace.directory_paths:
            return
        try:
            from idt_core.gui_bridge import gui_workspace_to_bundle
        except ImportError:
            return

        source = Path(self.workspace.directory_paths[0])
        workspace_root = get_default_workspaces_root()
        workspace_root.mkdir(parents=True, exist_ok=True)
        # Never into an existing bundle: that would replace its descriptions for the same
        # pictures without asking. The first free name instead ("Trip (2)").
        bundle_path = workspace_root / unused_bundle_name(workspace_root, source.name)
        try:
            snap_seq = self._checkpointer.snapshot_seq()
            ws_dict = self.workspace.to_dict()
            copy_images = self._resolve_copy_originals()
            bundle = self._run_with_progress(
                "Saving workspace", len(ws_dict.get("items") or {}),
                lambda cb: gui_workspace_to_bundle(
                    ws_dict, bundle_path, copy_images=copy_images, progress=cb,
                    existing="refuse",
                ),
            )
            self.workspace_file = bundle.path
            # Every item was just written: record them, so the next save writes only changes.
            self._remember_saved(ws_dict.get("items") or {}, replace=True)
            self._recheckpoint_since(snap_seq)
            self.update_window_title("ImageDescriber", bundle.path.name)
            self.clear_modified()
            self.SetStatusText(f"Saved to {bundle.path}", 0)
            logger.info(f"Auto-saved workspace bundle: {bundle.path}")
        except Exception as exc:
            logger.error(f"Auto-bundle save failed: {exc}", exc_info=True)

    @staticmethod
    def _save_error_text(bundle_name: str, exc: BaseException) -> str:
        """A failed save in plain words. It used to show Python's exception, with every
        backslash doubled and the name of a .tmp file: "[WinError 5] Access is denied:
        'C:\\\\Users\\\\...manifest.json.tmp' -> '...manifest.json'" (4.9.2 testing)."""
        import errno
        if getattr(exc, "winerror", None) in (32, 33):
            # A sharing violation is a PermissionError too, but read-only isn't the cause:
            # another program (OneDrive, antivirus) has the file open.
            return (f"Couldn't save {bundle_name}. A file in the workspace is in use by "
                    "another program, such as OneDrive; try again in a moment.")
        denied = (isinstance(exc, PermissionError)
                  or getattr(exc, "winerror", None) == 5
                  or getattr(exc, "errno", None) in (errno.EACCES, errno.EPERM))
        if denied:
            system = "Windows" if sys.platform == "win32" else (
                "macOS" if sys.platform == "darwin" else "The system")
            return (f"Couldn't save {bundle_name}. {system} denied access to the workspace "
                    "folder; check it isn't read-only.")
        reason = getattr(exc, "strerror", None) or (str(exc).splitlines() or [""])[0]
        reason = reason.strip().rstrip(".") or type(exc).__name__
        return f"Couldn't save {bundle_name}: {reason}."

    _NO_FOCUS = object()

    def _report_save_error(self, bundle_name: str, exc: BaseException,
                           focus=_NO_FOCUS) -> None:
        """Say a save failed, once a "Saving workspace" progress window has closed, then
        put focus back where it was. Shown from the save thread while that window was up,
        its box left focus on the bare frame afterwards: JAWS and NVDA said only the
        title, and Tab did nothing (4.9.2 testing, 9 of 9).

        While a batch's own window is open (its save stage), the message is shown over
        that window and focus goes back to it, rather than to the main window behind it.
        """
        if focus is self._NO_FOCUS:
            # Where focus was when this progress window opened; with none open (a quick
            # save of an unchanged workspace, typed text in the editor and Ctrl+S), where
            # it is now, before any box takes it. That case went to the image tree
            # (4.9.2 testing, 5 of 5).
            focus = (getattr(self, "_focus_before_progress", None)
                     if self._progress_pump_depth > 0 else wx.Window.FindFocus())
        if self._progress_pump_depth > 0:
            wx.CallLater(100, self._report_save_error, bundle_name, exc, focus)
            return
        if not self or self.IsBeingDeleted():
            return
        batch = getattr(self, "batch_progress_dialog", None)
        try:
            batch = batch if batch and batch.IsShown() else None
        except RuntimeError:
            batch = None
        show_error(batch or self, self._save_error_text(bundle_name, exc),
                   "Couldn't Save Workspace")
        # After the box has gone and Windows has given the frame back its activation,
        # as #493 found: set at once, focus was taken back by the closing box.
        wx.CallAfter(self._focus_after_save_error, batch or focus)

    def _focus_after_save_error(self, target) -> None:
        """Focus on ``target`` if it can take it, else the current mode's main list. Never
        the bare frame: that's the state a screen reader couldn't get out of."""
        try:
            if target is not None and target.IsTopLevel():
                if target is not self and target.IsShown():
                    target.Raise()
                    target.SetFocus()          # a dialog passes focus to its first control
                    return
            elif (target is not None and target.IsShownOnScreen() and target.IsEnabled()
                    and target.AcceptsFocus()):
                target.SetFocus()
                return
        except RuntimeError:                   # destroyed meanwhile
            pass
        self._focus_current_mode()

    def _save_new_workspace_before_processing(self) -> bool:
        """Save a workspace that has no bundle yet, asking where, before a batch runs: True
        when there's a saved bundle to process into, False if the user backed out.

        Called after Processing Options, never before: the bundle's copy mode is set when
        it is first saved, from that dialog's "Copy original images into the workspace"
        box. Saving first left the box doing nothing for the workspace (#569)."""
        if self.workspace_file and not is_untitled_workspace(self.workspace_file.stem):
            return True
        # Raise() first: without it the box can open behind the main window.
        self.Raise()
        if not self._ask_before_choosing_bundle():
            return False
        return bool(self._prompt_and_create_bundle("Save Workspace Bundle"))

    def _ask_before_choosing_bundle(self) -> bool:
        """The message before the save window when processing an unsaved workspace: True
        for Yes. One copy for every processing command. Process Current Image kept an
        older one, which said "~/Documents/idt" whatever the workspace folder was, after
        Process Undescribed Images was corrected (4.9.2 acceptance testing).

        Cancel as well as Yes and No, and both back out: a Yes/No box on Windows ignores
        Escape, so Escape here used to do nothing at all (4.9.2 review)."""
        result = wx.MessageBox(
            "Before processing, choose where to save the workspace bundle (.idtw). "
            "ImageDescriber and the idt command line both use it.\n\n"
            f"The next window starts in {get_default_workspaces_root()}.\n\n"
            "Continue?",
            "Save Workspace Bundle",
            wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION,
            self,
        )
        return result == wx.YES

    def _confirm_replace_bundle(self, name: str, parent_dir) -> str:
        """When the name is taken, ask to save under a different one.

        Returns "rename" (Yes, the default: offer a free name) or "cancel" (Cancel or
        Escape: don't save). One workspace is never saved into another: Enter at each
        prompt silently erased an earlier workspace's descriptions, and every way of
        saving into it erased them somewhere (copy-mode workspaces, video frames; 4.9.2
        acceptance testing and review). To combine pictures, open that workspace and use
        Load Directory with "Add to existing workspace". Saving the open workspace onto its
        own bundle isn't asked, and returns "replace"."""
        target = bundle_path_for(Path(parent_dir), name)
        current = getattr(self, "workspace_file", None)
        try:
            if current and Path(current).resolve() == target.resolve():
                return "replace"
        except OSError:
            # A path that can't be resolved isn't provably the open workspace: ask.
            current = None
        # OK and Cancel, with OK labelled Yes: Escape picks Cancel, as a Yes/No box on
        # Windows wouldn't let it, and Enter picks Yes.
        dlg = wx.MessageDialog(
            self,
            f"A workspace named {target.name} already exists in {parent_dir}.\n\n"
            "Save this one under a different name?",
            "Workspace Name Taken",
            wx.OK | wx.CANCEL | wx.ICON_WARNING,
        )
        # The "&" is a Windows mnemonic; a Mac button has none, and might show it.
        dlg.SetOKCancelLabels("Yes" if sys.platform == "darwin" else "&Yes", "Cancel")
        try:
            answer = dlg.ShowModal()
        finally:
            dlg.Destroy()
        return "rename" if answer == wx.ID_OK else "cancel"

    def _prompt_and_create_bundle(self, title: str = "Save Workspace Bundle",
                                  proposed_name: str = None) -> bool:
        """Prompt user for a .idtw bundle location and save the workspace there.

        The folder picker opens on the workspace root (get_default_workspaces_root(),
        ~/Documents/idt unless configured), never next to the source folder.
        Returns True if saved successfully, False if the user cancelled or it failed.

        Args:
            proposed_name: Pre-fills the name field. The web-download path derives
                a name from the URL and passes it here.
        """
        try:
            from idt_core.gui_bridge import gui_workspace_to_bundle
        except ImportError:
            show_error(self, "idt_core is not available in this build.")
            return False

        # An explicit name from the caller wins; otherwise prefer the source
        # folder's name, falling back to one derived from the content.
        if not proposed_name:
            proposed_name = self._propose_workspace_name_from_content()
            if self.workspace and self.workspace.directory_paths:
                source = Path(self.workspace.directory_paths[0])
                proposed_name = source.name
        # Always default to ~/Documents/idt, never the source folder's parent
        # (source may be a read-only network share).
        workspace_root = get_default_workspaces_root()
        # Must exist before DirDialog opens — on Windows, wx.DirDialog ignores
        # defaultPath if the directory doesn't exist yet, falling back to the
        # last-visited location (often the network share the source images are on).
        workspace_root.mkdir(parents=True, exist_ok=True)
        default_parent = str(workspace_root)

        dir_dlg = wx.DirDialog(
            # Plain words: "bundle" meant nothing to a newcomer (#426).
            self, f"{title}: choose the folder to save the workspace in",
            defaultPath=default_parent,
            style=wx.DD_DEFAULT_STYLE
        )
        try:
            if dir_dlg.ShowModal() != wx.ID_OK:
                return False
            parent_dir = dir_dlg.GetPath()
        finally:
            dir_dlg.Destroy()

        while True:
            name_dlg = wx.TextEntryDialog(
                self,
                # No "<name>" placeholder: NVDA read it as "less than name greater
                # than" (#426).
                WORKSPACE_NAME_PROMPT,
                title, proposed_name
            )
            try:
                if name_dlg.ShowModal() != wx.ID_OK:
                    return False
                name = (name_dlg.GetValue() or "").strip() or proposed_name
            finally:
                name_dlg.Destroy()
            if not bundle_exists(Path(parent_dir), name):
                existing = "refuse"
                break
            answer = self._confirm_replace_bundle(name, parent_dir)
            if answer == "replace":            # the open workspace's own bundle
                existing = "replace"
                break
            if answer == "cancel":
                return False
            # The name is taken: offer the first free one, and ask again.
            proposed_name = unused_bundle_name(Path(parent_dir), name)

        bundle_path = Path(parent_dir) / name
        try:
            # Load From URL and Save can come here with nothing open yet.
            self._ensure_workspace()
            # Snapshot the GUI model on the main thread before handing off.
            snap_seq = self._checkpointer.snapshot_seq()
            ws_dict = self.workspace.to_dict()
            copy_images = self._resolve_copy_originals()
            bundle = self._run_with_progress(
                "Saving workspace", len(ws_dict.get("items") or {}),
                lambda cb: gui_workspace_to_bundle(
                    ws_dict, bundle_path, copy_images=copy_images, progress=cb,
                    existing=existing,
                ),
            )
            self.workspace_file = bundle.path
            # Every item was just written: record them, so the next save writes only changes.
            self._remember_saved(ws_dict.get("items") or {}, replace=True)
            self._recheckpoint_since(snap_seq)
            self.update_window_title("ImageDescriber", bundle.path.name)
            self.clear_modified()
            self.SetStatusText(f"Saved to bundle: {bundle.path}", 0)
            logger.info(f"Saved workspace bundle: {bundle.path}")
            return True
        except Exception as exc:
            logger.error(f"Error creating bundle: {exc}", exc_info=True)
            self._report_save_error(bundle_path_for(Path(parent_dir), name).name, exc)
            return False


    def on_save_as_idt_project(self, event):
        """Export GUI workspace descriptions as idt_core sidecar JSON files.

        This writes <source_dir>.idt/<image.jpg>.json for every described image
        so that the CLI commands (idt status, idt stats, idt combine, idt embed,
        idt export) can work on images described through the GUI.
        """
        if not self.workspace or not self.workspace.items:
            show_warning(self, "No images in workspace. Load a directory and process images first.")
            return

        described = [
            item for item in self.workspace.items.values()
            if item.descriptions and not item.file_path.startswith("chat:")
        ]
        if not described:
            show_warning(self, "No described images found. Process your images first.")
            return

        try:
            from idt_core.project import Project
            from idt_core.image_item import ImageItem as IdtImageItem, Description as IdtDescription
            from idt_core.gui_bridge import gui_token_counts
        except ImportError:
            show_error(self, "idt_core is not available in this build.\n"
                             "This feature requires idt_core to be installed.")
            return

        # Group images by parent directory so each directory gets its own .idt/ mirror
        from collections import defaultdict
        by_dir = defaultdict(list)
        skipped_missing = []
        for item in described:
            p = Path(item.file_path)
            if not p.exists():
                skipped_missing.append(item.file_path)
                continue
            by_dir[p.parent].append(item)

        if not by_dir:
            show_warning(self,
                "None of the described images could be found on disk.\n"
                "The files may have been moved or deleted.")
            return

        total_written = 0
        project_dirs = []

        # One sidecar write per image — runs with the progress dialog rather
        # than a busy cursor, which conveys nothing to a screen reader and left
        # the UI frozen on a large workspace.
        total_to_write = sum(len(v) for v in by_dir.values())

        def _do_export(progress_cb):
            nonlocal total_written
            done = 0
            for source_dir, items in by_dir.items():
                try:
                    project = Project.open(source_dir)
                except Exception as exc:
                    logging.warning(f"Could not open idt project for {source_dir}: {exc}")
                    done += len(items)
                    progress_cb(done, total_to_write, Path(source_dir).name)
                    continue

                project_dirs.append(project.idt_dir)

                for gui_item in items:
                    src = Path(gui_item.file_path)
                    sidecar = project.sidecar_path(src)
                    sidecar.parent.mkdir(parents=True, exist_ok=True)

                    # Load existing sidecar or create fresh ImageItem
                    if sidecar.exists():
                        try:
                            idt_item = IdtImageItem.load(sidecar)
                        except Exception:
                            idt_item = IdtImageItem(source_path=src, sidecar_path=sidecar)
                    else:
                        idt_item = IdtImageItem(source_path=src, sidecar_path=sidecar)

                    # Map GUI descriptions → idt_core Description objects
                    import uuid as _uuid
                    for gui_desc in gui_item.descriptions:
                        # The same rule as the .idtw save (#446).
                        input_tokens, output_tokens = gui_token_counts(gui_desc.to_dict())
                        idt_desc = IdtDescription(
                            id=str(_uuid.uuid4()),
                            text=gui_desc.text,
                            provider=gui_desc.provider or "",
                            model=gui_desc.model or "",
                            timestamp=gui_desc.created or datetime.now().isoformat(),
                            prompt_name=gui_desc.prompt_style or "",
                            prompt_text=gui_desc.custom_prompt or "",
                            input_tokens=input_tokens,
                            output_tokens=output_tokens,
                            metadata_context=gui_desc.metadata.get("prompt_context") if gui_desc.metadata else None,
                        )
                        # Avoid duplicating descriptions already in the sidecar
                        existing_ts = {d.timestamp for d in idt_item.descriptions}
                        if idt_desc.timestamp not in existing_ts:
                            idt_item.descriptions.append(idt_desc)

                    idt_item.save()
                    total_written += 1
                    done += 1
                    progress_cb(done, total_to_write, src.name)

        self._run_with_progress("Exporting to idt project", total_to_write, _do_export)

        lines = [f"Exported {total_written} image(s) to idt project format."]
        if project_dirs:
            lines.append("\nProject mirror(s) created:")
            for d in sorted(project_dirs):
                lines.append(f"  {d}")
        if skipped_missing:
            lines.append(f"\nSkipped {len(skipped_missing)} image(s) not found on disk.")
        lines.append("\nYou can now use the idt CLI on these images:")
        lines.append("  idt status <folder>")
        lines.append("  idt stats <folder>")
        lines.append("  idt embed <folder>")

        show_info(self, "\n".join(lines))

    def on_embed_descriptions(self, event):
        """Embed AI descriptions into image metadata (EXIF/PNG tEXt chunk)."""
        if not self.workspace or not self.workspace.items:
            show_warning(self, "No images in workspace. Load a directory and process images first.")
            return

        described_items = [
            item for item in self.workspace.items.values()
            if item.descriptions and item.item_type != ImageItem.ITEM_TYPE_CHAT
        ]
        if not described_items:
            show_warning(self, "No described images found. Process your images first.")
            return

        # Default output to bundle/embedded/ when a bundle is open.
        default_embed_dir = (
            Path(self.workspace_file) / "embedded" if self.workspace_file else None
        )
        dlg = EmbedDescriptionsDialog(self, len(described_items),
                                      default_output_dir=default_embed_dir)
        if dlg.ShowModal() != wx.ID_OK:
            dlg.Destroy()
            return

        mode = dlg.get_mode()                        # 'copy' or 'inplace'
        output_dir = dlg.get_output_dir()            # Path or None
        desc_selection = dlg.get_description_selection()  # 'latest' or 'all'
        dlg.Destroy()

        try:
            from idt_core.embedder import embed_image_file
        except ImportError:
            show_error(self, "idt_core.embedder is not available.\nCannot embed descriptions.")
            return

        in_place = (mode == 'inplace')
        embedded = 0
        errors = []

        try:
            # embed_image_file() copies the image and rewrites its metadata, so
            # this is the heaviest per-item loop in the app — run it with the
            # progress dialog instead of a busy cursor.
            def _do_embed(progress_cb):
                nonlocal embedded
                total = len(described_items)
                for done, item in enumerate(described_items, start=1):
                    source = Path(item.file_path)
                    progress_cb(done, total, source.name)
                    if not source.exists():
                        errors.append(f"File not found: {source.name}")
                        continue

                    # Pick which description text to embed
                    # Each without its usage line, which stays in ImageDescriber
                    # (embed_image_file would only catch the last one's).
                    if desc_selection == 'all':
                        desc_text = '\n\n---\n\n'.join(
                            t for t in (strip_usage_line(d.text) for d in item.descriptions)
                            if t
                        )
                    else:  # 'latest'
                        desc_text = strip_usage_line(item.descriptions[-1].text)

                    if not desc_text:
                        continue

                    # Determine destination path
                    if in_place:
                        dest = source
                    else:
                        sub = item.subfolder
                        rel = Path(sub) / source.name if (sub and sub not in (".", "")) else Path(source.name)
                        dest = output_dir / rel

                    try:
                        embed_image_file(source, desc_text, dest)
                        embedded += 1
                    except Exception as exc:
                        errors.append(f"{source.name}: {exc}")

            self._run_with_progress(
                "Embedding descriptions", len(described_items), _do_embed
            )
        except Exception as e:
            show_error(self, f"Error embedding descriptions:\n{e}")
            return

        parts = [f"Embedded: {embedded} image(s)"]
        if errors:
            parts.append(f"Errors: {len(errors)}")
        summary_lines = [', '.join(parts)]
        if output_dir and not in_place:
            summary_lines.append(f"\nOutput folder:\n{output_dir}")
        if errors:
            summary_lines.append("\nErrors:")
            summary_lines.extend(f"  {err}" for err in errors[:5])
            if len(errors) > 5:
                summary_lines.append(f"  ...and {len(errors) - 5} more")

        msg = '\n'.join(summary_lines)

        if embedded > 0 and output_dir and not in_place:
            answer = wx.MessageBox(
                msg + "\n\nOpen output folder?",
                "Embed Complete",
                wx.YES_NO | wx.ICON_INFORMATION,
                self
            )
            if answer == wx.YES:
                try:
                    import subprocess as _sp
                    if sys.platform == 'win32':
                        _sp.Popen(['explorer', str(output_dir)])
                    elif sys.platform == 'darwin':
                        _sp.Popen(['open', str(output_dir)])
                    else:
                        _sp.Popen(['xdg-open', str(output_dir)])
                except Exception:
                    pass
        else:
            show_info(self, msg)

    def _embed_single_description(self, image_item, desc) -> None:
        """Copy image to workspace embedded/ folder and write description into metadata.

        Called automatically after a single image or batch image is processed when the
        user checked "Embed description after processing" in ProcessingOptionsDialog.
        Originals are never touched. Silently skips if no workspace bundle is open or
        if idt_core is unavailable.
        """
        if not self.workspace_file:
            return  # No bundle open — nowhere to put the embedded copy

        try:
            from idt_core.embedder import embed_image_file
        except ImportError:
            return  # idt_core not available (frozen build without embedder)

        source = Path(image_item.file_path)
        if not source.exists():
            return

        embed_dir = Path(self.workspace_file) / "embedded"

        sub = image_item.subfolder
        rel = Path(sub) / source.name if (sub and sub not in (".", "")) else Path(source.name)
        dest = embed_dir / rel

        try:
            embed_image_file(source, desc.text, dest)
            logger.debug(f"Embedded description into {dest.name}")
        except Exception as exc:
            logger.warning(f"Embed after process failed for {source.name}: {exc}")

    def on_export_html_gallery(self, event):
        """Export described images as a self-contained HTML gallery folder."""
        if not self.workspace or not self.workspace.items:
            show_warning(self, "No images in workspace. Load a directory first.")
            return

        if gallery_exporter is None:
            show_error(self, "Gallery exporter module is not available.")
            return

        has_descriptions = any(
            item.descriptions for item in self.workspace.items.values()
        )
        if not has_descriptions:
            show_warning(
                self,
                "No descriptions found.\n\nProcess your images first, then export the gallery."
            )
            return

        dlg = ExportHtmlGalleryDialog(self)
        if dlg.ShowModal() != wx.ID_OK:
            dlg.Destroy()
            return
        options = dlg.get_options()
        dlg.Destroy()

        try:
            # Copying each photo and making its thumbnail is nearly all the time.
            total_imgs = sum(1 for i in self.workspace.items.values()
                             if i.descriptions and i.item_type not in ("chat", "video"))
            result = self._run_with_progress(
                "Exporting gallery", total_imgs,
                lambda cb: gallery_exporter.export_gallery(
                    self.workspace.items, options, progress=cb
                ),
            )
        except Exception as e:
            show_error(self, f"Error exporting gallery:\n{e}")
            return

        msg = (
            f"Gallery exported successfully!\n\n"
            f"Images: {result['images_copied']}\n"
            f"Descriptions: {result['descriptions_included']}\n"
            f"Location: {result['output_file']}"
        )
        if result.get('warnings'):
            shown = result['warnings'][:5]
            msg += "\n\nWarnings:\n" + '\n'.join(shown)
            if len(result['warnings']) > 5:
                msg += f"\n\u2026 and {len(result['warnings']) - 5} more"
        show_info(self, msg)

        if options.get('open_in_browser'):
            wx.LaunchDefaultBrowser(Path(result['output_file']).as_uri())

    def on_workspace_stats(self, event):
        """Show the Workspace Statistics dialog (File → Workspace Statistics)."""
        if WorkspaceStatsDialog is None:
            show_warning(self, "Workspace Statistics are not available (module failed to load).")
            return

        if not self.workspace or not self.workspace.items:
            show_warning(self, "No items in workspace.\n\nLoad a directory or workspace file first.")
            return

        dlg = WorkspaceStatsDialog(self, self.workspace)
        dlg.ShowModal()
        dlg.Destroy()

    def export_descriptions_to_text(self, output_file: str):
        """Export workspace descriptions to text file in CLI format

        Handles multiple descriptions per image by creating separate sections
        for each description with its own model/prompt/timestamp information.

        Args:
            output_file: Path to output text file
        """
        separator = '-' * 80

        with open(output_file, 'w', encoding='utf-8') as f:
            # Write header
            f.write("Image Descriptions - Exported from ImageDescriber\n")
            f.write(f"Export Date: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            # The pictures listed below, and only those: counting every item
            # put videos, chats and undescribed pictures in the total, so it
            # was higher than the entries that followed (#479). Chats are not
            # image descriptions and are left out of this export.
            sorted_items = sorted(
                ((fp, item) for fp, item in self.workspace.items.items()
                 if item.descriptions and item.item_type != "chat"
                 and not str(fp).startswith("chat:")),
                key=lambda x: Path(x[0]).name)
            f.write(f"Total Images: {len(sorted_items)}\n")
            f.write("=" * 80 + "\n\n")

            for file_path, item in sorted_items:
                path = Path(file_path)

                # Skip images with no descriptions
                if not item.descriptions:
                    continue

                # Write entry for each description (handles multiple descriptions per image)
                for desc_index, desc in enumerate(item.descriptions, start=1):
                    # Note if multiple descriptions (FIRST - before file info)
                    if len(item.descriptions) > 1:
                        f.write(f"(Description {desc_index} of {len(item.descriptions)} for this image)\n\n")

                    # File info
                    f.write(f"File: {path.name}\n")
                    f.write(f"Path: {file_path}\n")

                    # Metadata if available
                    if desc.metadata:
                        metadata_str = self._format_metadata_for_export(desc.metadata)
                        if metadata_str:
                            f.write(metadata_str + "\n")

                    # Processing info
                    f.write(f"Provider: {_display_provider(desc.provider)}\n")
                    f.write(f"Model: {desc.model}\n")
                    f.write(f"Prompt Style: {desc.prompt_style}\n")

                    # Token usage if available
                    if desc.metadata and 'token_usage' in desc.metadata:
                        usage = desc.metadata['token_usage']
                        prompt_tokens = usage.get('prompt_tokens', 0)
                        completion_tokens = usage.get('completion_tokens', 0)
                        total_tokens = usage.get('total_tokens', 0)
                        if total_tokens > 0:
                            f.write(f"Tokens: {total_tokens:,} total ({prompt_tokens:,} prompt + {completion_tokens:,} completion)\n")

                    # Description text
                    f.write(f"Description: {strip_usage_line(desc.text)}\n")

                    # Timestamp
                    f.write(f"Timestamp: {desc.created}\n")

                    # OSM attribution if needed
                    if desc.metadata and desc.metadata.get('osm_attribution_required'):
                        f.write("\nLocation data © OpenStreetMap contributors (https://www.openstreetmap.org/copyright)\n")

                    f.write(separator + "\n\n")

    def export_descriptions_to_html(self, output_file: str):
        """Export workspace descriptions to HTML file.

        Images with multiple descriptions (e.g. a website alt-text description
        plus an AI description) are grouped under a single heading so each
        image appears exactly once in the output.

        Args:
            output_file: Path to output HTML file
        """
        import html as html_module

        # Sort items by filename for consistent output
        sorted_items = sorted(
            self.workspace.items.items(),
            key=lambda x: Path(x[0]).name.lower()
        )
        # Keep only items that have at least one description
        described_items = [(fp, item) for fp, item in sorted_items if item.descriptions]

        if not described_items:
            raise Exception("No description entries found to export")

        title = "Image Descriptions - Exported from ImageDescriber"
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        parts = []
        parts.append(f'''<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{html_module.escape(title)}</title>
    <style>
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
            line-height: 1.6;
            color: #212529;
            max-width: 1200px;
            margin: 0 auto;
            padding: 20px;
            background-color: #f8f9fa;
        }}
        .container {{
            background-color: white;
            padding: 30px;
            border-radius: 8px;
            box-shadow: 0 2px 10px rgba(0,0,0,0.1);
        }}
        h1 {{ color: #212529; border-bottom: 2px solid #dee2e6; padding-bottom: 10px; }}
        h2 {{ color: #343a40; margin-top: 30px; border-bottom: 1px solid #dee2e6; padding-bottom: 5px; }}
        h3 {{ color: #495057; margin-top: 15px; }}
        h4 {{ color: #6c757d; margin-top: 10px; }}
        .entry {{ margin-bottom: 30px; }}
        .entry-separator {{ border: none; border-top: 2px solid #dee2e6; margin: 30px 0; }}
        .description-block {{ border-left: 3px solid #dee2e6; padding-left: 15px; margin: 10px 0 20px 0; }}
        .description-block.website {{ border-left-color: #0d6efd; }}
        .description-block.ai {{ border-left-color: #198754; }}
        .desc-source {{ font-size: 0.85em; color: #6c757d; margin-bottom: 4px; font-weight: 600; }}
        ul {{ list-style-type: none; padding: 0; }}
        ul li {{ padding: 2px 0; }}
        .stats, .generation-info {{ color: #6c757d; }}
        p {{ margin: 0.5em 0; }}
    </style>
</head>
<body>
<div class="container">
<h1>{html_module.escape(title)}</h1>
<p class="generation-info">Generated on {now_str}</p>
<p class="stats">Total images: {len(described_items)}</p>''')

        # Table of contents
        if len(described_items) > 5:
            parts.append('<nav aria-label="Table of contents"><h2>Contents</h2><ul>')
            for i, (fp, _item) in enumerate(described_items):
                name = html_module.escape(Path(fp).name)
                parts.append(f'<li><a href="#entry-{i}">{name}</a></li>')
            parts.append('</ul></nav><hr class="entry-separator">')

        has_osm = False

        for i, (file_path, item) in enumerate(described_items):
            filename = Path(file_path).name
            parts.append(f'<div class="entry" id="entry-{i}">')
            parts.append(f'<h2>{html_module.escape(filename)}</h2>')

            # Details section — use the first AI description's metadata if available,
            # otherwise fall back to the first description overall.
            ai_descs = [d for d in item.descriptions if d.provider != 'website']
            meta_desc = ai_descs[0] if ai_descs else item.descriptions[0]
            m = meta_desc.metadata or {}

            details = []
            details.append(f'<li><strong>File Path:</strong> {html_module.escape(file_path)}</li>')
            if m.get('datetime_str'):
                details.append(f'<li><strong>Photo Date:</strong> {html_module.escape(m["datetime_str"])}</li>')
            if 'location' in m:
                loc = m['location']
                loc_parts = [v for k, v in loc.items() if k in ('city', 'town', 'state', 'country') and v]
                if loc_parts:
                    details.append(f'<li><strong>Location:</strong> {html_module.escape(", ".join(loc_parts))}</li>')
                if 'latitude' in loc and 'longitude' in loc:
                    details.append(f'<li><strong>GPS:</strong> {loc["latitude"]:.6f}, {loc["longitude"]:.6f}</li>')
            if 'camera' in m:
                cam = m['camera']
                cam_str = f'{cam.get("make","")} {cam.get("model","")}'.strip()
                if cam_str:
                    details.append(f'<li><strong>Camera:</strong> {html_module.escape(cam_str)}</li>')
            if m.get('osm_attribution_required'):
                has_osm = True

            if details:
                parts.append('<h3>Details</h3><ul>')
                parts.extend(details)
                parts.append('</ul>')

            # One description block per description
            parts.append('<h3>Description</h3>' if len(item.descriptions) == 1 else '<h3>Descriptions</h3>')
            for desc in item.descriptions:
                if desc.provider == 'website':
                    css_class = 'description-block website'
                    source_label = f'Website Alt Text'
                else:
                    css_class = 'description-block ai'
                    source_label = f'{desc.model} ({_display_provider(desc.provider)})'

                parts.append(f'<div class="{css_class}">')
                if len(item.descriptions) > 1:
                    parts.append(f'<p class="desc-source">{html_module.escape(source_label)}</p>')
                # Markdown as headings-as-bold, lists and paragraphs, escaped (#465).
                parts.append(markdown_to_safe_html(strip_usage_line(desc.text)))
                parts.append('</div>')

            parts.append('</div>')
            if i < len(described_items) - 1:
                parts.append('<hr class="entry-separator">')

        if has_osm:
            parts.append('<hr style="margin-top:40px;">')
            parts.append('<footer style="text-align:center;padding:20px;color:#6c757d;font-size:0.9em;">')
            parts.append('<p>Location data © <a href="https://www.openstreetmap.org/copyright" target="_blank">OpenStreetMap contributors</a></p>')
            parts.append('</footer>')

        parts.append('</div></body></html>')

        with open(output_file, 'w', encoding='utf-8') as f:
            f.write('\n'.join(parts))

    def _format_metadata_for_export(self, metadata: dict) -> str:
        """Format metadata for text export (matching CLI format)

        Args:
            metadata: Metadata dictionary

        Returns:
            Formatted metadata string
        """
        lines = []

        # Photo date
        if 'datetime_str' in metadata:
            lines.append(f"Photo Date: {metadata['datetime_str']}")
        elif 'datetime' in metadata:
            # Handle both string and datetime objects
            dt_val = metadata['datetime']
            if isinstance(dt_val, str):
                lines.append(f"Photo Date: {dt_val}")

        # Location
        if 'location' in metadata:
            location = metadata['location']
            location_parts = []

            # City, state, country
            city = location.get('city') or location.get('town')
            state = location.get('state')
            country = location.get('country')

            readable_parts = []
            if city:
                readable_parts.append(city)
            if state:
                readable_parts.append(state)
            if country:
                readable_parts.append(country)

            if readable_parts:
                location_parts.append(f"Location: {', '.join(readable_parts)}")

            # GPS coordinates
            if 'latitude' in location and 'longitude' in location:
                lat = location['latitude']
                lon = location['longitude']
                location_parts.append(f"GPS: {lat:.6f}, {lon:.6f}")

            if 'altitude' in location:
                alt = location['altitude']
                location_parts.append(f"Altitude: {alt:.1f}m")

            if location_parts:
                lines.append(", ".join(location_parts))

        # Camera
        if 'camera' in metadata:
            camera = metadata['camera']
            camera_parts = []

            if 'make' in camera and 'model' in camera:
                camera_parts.append(f"{camera['make']} {camera['model']}")

            if 'lens' in camera:
                camera_parts.append(f"Lens: {camera['lens']}")

            if camera_parts:
                lines.append(f"Camera: {', '.join(camera_parts)}")

        # Processing time
        if 'processing_time_seconds' in metadata:
            proc_time = metadata['processing_time_seconds']
            lines.append(f"Processing Time: {proc_time:.2f} seconds")

        return "\n".join(lines)

    def on_worker_progress(self, event):
        """Handle progress updates from worker threads"""
        self.SetStatusText(event.message, 0)

        if getattr(event, 'waiting_for_frames', False):
            # Describing caught up with extraction (#352): not an image, so no
            # timing or title change; the window says what it is waiting for.
            dlg = self.batch_progress_dialog
            if dlg and not dlg.IsBeingDeleted():
                dlg.show_waiting_for_frames()
            return

        # Track batch processing progress
        if hasattr(event, 'current') and hasattr(event, 'total') and event.current > 0:
            self.batch_progress = {
                'current': event.current,
                'total': event.total,
                'file_path': event.file_path
            }

            # Update title bar to show progress
            progress_percent = int(event.current * 100 / event.total) if event.total > 0 else 0
            doc_name = Path(self.workspace_file).name if self.workspace_file else "Untitled"
            if getattr(event, 'more_coming', False):
                # The total grows as videos finish extracting (#344); a
                # percentage of it would read 100% with hundreds to come.
                self.SetTitle(f"{event.current} of {event.total} so far, extracting videos"
                              f" - ImageDescriber - {doc_name}")
            else:
                self.SetTitle(f"{progress_percent}%, {event.current} of {event.total}"
                              f" - ImageDescriber - {doc_name}")

            # DIAGNOSTIC: Log every 10th image for performance monitoring
            if event.current % 10 == 0:
                logger.info(f"Progress: {event.current}/{event.total} ({progress_percent}%) - {Path(event.file_path).name}")

            # Mark current image being processed with "P"; preserve any existing
            # metadata (e.g., embed_after_process from _on_process_single_impl).
            existing = self.processing_items.get(event.file_path, {})
            self.processing_items[event.file_path] = {**existing, 'provider': '', 'model': ''}

            # Show the P on this image's entry. A relabel touches one entry, so
            # there's no throttle: the 5-second one was for full rebuilds. In a
            # batch the list isn't updated per image at all (_batch_active).
            if not self._batch_active:
                self.refresh_image_label(event.file_path)

            # Phase 3: Track processing time for this image
            if self.batch_start_time:
                elapsed = max(0.0, time.time() - self.batch_start_time
                              - getattr(event, 'waited', 0.0))
                # The time since a skipped video frame is no describing time
                # (a skip takes no time), and hundreds of them would drag the
                # average and the time remaining down to nothing.
                if not getattr(self, '_last_progress_was_skip', False):
                    self.batch_processing_times.append(elapsed)
                self.batch_start_time = time.time()  # Reset for next image
            self._last_progress_was_skip = getattr(event, 'skipped', False)

            # Phase 3: Calculate average time
            avg_time = (sum(self.batch_processing_times) / len(self.batch_processing_times)
                       if self.batch_processing_times else 0.0)

            # Phase 3: Update progress dialog (with defensive checks)
            if (self.batch_progress_dialog and
                self.batch_progress and
                not self.batch_progress_dialog.IsBeingDeleted()):
                # Pass last completed description if available
                self.batch_progress_dialog.update_progress(
                    current=self.batch_progress['current'],
                    total=self.batch_progress['total'],
                    file_path=self.batch_progress['file_path'],
                    avg_time=avg_time,
                    last_image=getattr(self, 'last_completed_image', None),
                    last_description=getattr(self, 'last_completed_description', None),
                    token_stats=self._compute_token_stats(),
                    batch_provider=self._batch_provider,
                    batch_model=self._batch_model,
                    batch_prompt=self._batch_prompt
                )
        else:
            self.batch_progress = None
            # current == 0 is a "status" event: a model loading or starting
            # before the first image (MLX, Apple Intelligence, Windows AI).
            # Show the worker's own message, so the progress dialog says what
            # it is waiting for rather than looking frozen. It was MLX only,
            # with MLX's wording, until there were three such providers. Only
            # the workers' startup statuses: a download posts count-zero events
            # too. Marked on the event, not read from _batch_provider, which a
            # resumed batch doesn't set.
            if (hasattr(event, 'total') and event.total > 0 and
                    getattr(event, 'startup_status', False) and
                    self.batch_progress_dialog and
                    not self.batch_progress_dialog.IsBeingDeleted()):
                self.batch_progress_dialog.update_progress(
                    current=0,
                    total=event.total,
                    batch_provider=self._batch_provider,
                    batch_model=self._batch_model,
                    batch_prompt=self._batch_prompt,
                    status_message=event.message.lstrip("⏳ ")
                )

    def on_worker_complete(self, event):
        """Handle successful processing completion"""
        # Remove from processing items; keep options for embed decision below
        proc_info = self.processing_items.pop(event.file_path, {})

        # Find the image item and add description
        if event.file_path in self.workspace.items:
            image_item = self.workspace.items[event.file_path]

            # Extract diagnostic fields from metadata (Issue #91: debugging empty responses)
            metadata = getattr(event, 'metadata', {})

            # Accumulate token usage for the progress dialog Token Usage section
            self._meter_picture(event, metadata)
            desc = ImageDescription(
                text=event.description,
                model=event.model,
                prompt_style=event.prompt_style,
                custom_prompt=event.custom_prompt,
                provider=event.provider,
                metadata=metadata,
                finish_reason=metadata.get('finish_reason', ''),
                completion_tokens=metadata.get('completion_tokens', 0),
                response_id=metadata.get('response_id', '')
            )
            image_item.add_description(desc)

            # Embed description into workspace embedded/ folder if requested.
            # Single-image path: embed_after_process stored in proc_info.
            # Batch path: the batch worker's own choice, carried on the event.
            batch = getattr(event, 'batch', None)
            if (proc_info.get('embed_after_process', False)
                    or getattr(batch, 'embed_after_process', False)):
                self._embed_single_description(image_item, desc)

            # Track last completed for progress dialog (with safe error handling)
            try:
                self.last_completed_image = Path(event.file_path).name
                self.last_completed_description = event.description
            except Exception:
                pass  # Don't let this break the main processing flow

            # The progress window shows this on the next image's update; the
            # batch's last image has none, so hand it over now (#475).
            dlg = self.batch_progress_dialog
            if (batch is not None and batch is self.batch_worker
                    and dlg and not dlg.IsBeingDeleted()):
                dlg.note_completed(Path(event.file_path).name, event.description,
                                   self._compute_token_stats())

            # Phase 3: Set processing state to completed
            image_item.processing_state = "completed"
            image_item.processing_error = None  # Clear any previous error

            self._checkpoint_item(event.file_path)
            self.mark_modified()
            if not self._batch_active:
                self.refresh_image_label(event.file_path)

            # Update window title to reflect processing status (removes "Processing" when done)
            self.update_window_title("ImageDescriber", Path(self.workspace_file).name if self.workspace_file else "Untitled")

            # Clear follow-up worker reference if this was a follow-up question
            if event.prompt_style == 'followup':
                self.followup_worker = None

            # Update display if this is the current image
            if self.current_image_item == image_item:
                self.display_image_info(image_item)

            self.SetStatusText(f"Completed: {Path(event.file_path).name}", 0)

    def _checkpoint_item(self, file_path: str) -> None:
        """Queue one item's sidecar to be written to the open bundle now.

        Without this a batch held every description in memory until the run
        ended. The write happens on the checkpoint writer's thread; only the
        snapshot is taken here, on the main thread, because the batch keeps
        mutating the workspace.
        """
        if not self.workspace:
            return
        item = self.workspace.items.get(file_path)
        if item is None:
            return
        seq = self._checkpointer.snapshot_seq()
        # Recorded even with no bundle open, so a Save As that is running
        # right now can write this item once it knows the new bundle.
        self._changed_seq[file_path] = seq
        if not self.workspace_file:
            return
        try:
            batch_state = (dict(self.workspace.batch_state)
                           if self.workspace.batch_state else None)
            self._checkpointer.enqueue_item(
                Path(self.workspace_file), file_path, item.to_dict(),
                batch_state, seq)
        except Exception as exc:
            logger.error(f"Could not queue checkpoint for {file_path}: {exc}",
                         exc_info=True)

    def _recheckpoint_since(self, snap_seq: int) -> None:
        """Checkpoint items that changed after a Save As took its snapshot.

        Save As pumps the event loop while it copies, so images keep finishing;
        those checkpoints went to the old bundle (or nowhere), and the new
        bundle was built from a snapshot without them.
        """
        for file_path, seq in list(self._changed_seq.items()):
            if seq > snap_seq:
                self._checkpoint_item(file_path)

    def _wait_for_extraction(self, run, timeout: float = 5.0) -> None:
        """Before the last flush at exit: let a cancelled extraction thread
        end, then run what it handed back, so a video that finished just as
        the app closed is recorded and written. Its CallAfter could otherwise
        arrive after MainLoop exits and never run (#347). A cancelled thread
        ends within a frame; the window keeps painting while it does."""
        thread = getattr(run, "thread", None)
        if thread is None:
            return
        deadline = time.monotonic() + timeout
        while thread.is_alive() and time.monotonic() < deadline:
            thread.join(0.05)
            wx.SafeYield(None, True)
        if thread.is_alive():
            logger.warning("Extraction thread still running at exit; "
                           "the video in progress will be extracted again")
        wx.SafeYield(None, True)       # its last _record_video, if queued

    def _flush_checkpoints(self, timeout: float = 30.0) -> None:
        """Wait for queued checkpoint writes, so nothing is lost on exit."""
        if self._checkpointer.flush(0.5):
            return
        # Behind (slow share): keep the window painting and say why we wait,
        # rather than freezing silently for up to `timeout`.
        self.SetStatusText("Saving descriptions…", 0)
        deadline = time.monotonic() + timeout
        while not self._checkpointer.flush(0.1):
            if time.monotonic() >= deadline:
                logger.warning("Checkpoint writes still pending after "
                               f"{timeout:.0f}s; continuing")
                return
            wx.SafeYield(None, True)   # repaint; all input stays disabled

    def on_worker_failed(self, event):
        """Handle processing failures"""
        # Remove from processing items
        self.processing_items.pop(event.file_path, None)
        # Batch images carry their batch worker (see ProcessingWorker.batch);
        # a single image, a follow-up question or a rename carry None.
        batch = getattr(event, 'batch', None)

        # Phase 3: Set processing state to failed and store error
        if event.file_path in self.workspace.items:
            image_item = self.workspace.items[event.file_path]
            image_item.processing_state = "failed"
            image_item.processing_error = event.error
            self.mark_modified()

        if not self._batch_active:
            self.refresh_image_label(event.file_path)

        # Update window title to reflect processing status (removes "Processing" when failed)
        self.update_window_title("ImageDescriber", Path(self.workspace_file).name if self.workspace_file else "Untitled")

        # Clear follow-up worker reference if it was running
        if self.followup_worker and not self.followup_worker.is_alive():
            self.followup_worker = None

        # In a batch, never one modal box per image: a failing batch of
        # thousands stacked them by the hundred. Count it in the progress
        # window; the batch's completion reports failures once. A failure every
        # remaining image would hit (signed out, key refused, provider not set
        # up) ends the batch, and its completion explains that instead.
        # Decided by the tag, not by whether the batch thread is still alive:
        # the last image's failure often arrives after the thread has exited.
        if batch is not None:
            if batch is self.batch_worker and not getattr(event, 'run_fatal', False):
                name = Path(event.file_path).name
                self._batch_failures += 1
                if self._batch_first_failure is None:
                    self._batch_first_failure = f"{name}: {event.error}"
                dlg = self.batch_progress_dialog
                if dlg:
                    dlg.note_failure(name, event.error)
            return

        # Enhanced error message for provider unavailability
        error_msg = event.error
        if "not available" in error_msg.lower():
            # Extract provider name if present
            provider_name = None
            # "claude-code" first: "claude" is a substring of it, and the
            # API-key advice below is wrong for a subscription login. Apple
            # Intelligence needs neither a key nor a login, so it is separate
            # again.
            # "codex" before "openai": Codex errors can name OpenAI, and its
            # fix is a ChatGPT sign-in, not an API key.
            for prov in ["claude code", "codex", "apple intelligence", "openai", "claude",
                         "ollama"]:
                if prov in error_msg.lower():
                    provider_name = prov
                    break

            if provider_name == "claude code":
                error_msg += "\n\nPossible reasons:\n" \
                           "• Claude Code is not installed, or not signed in\n" \
                           "• Your plan's usage limit has been reached\n\n" \
                           "To fix: run 'claude auth login' in a terminal and sign in " \
                           "with your Claude account"
            elif provider_name == "codex":
                error_msg += "\n\nPossible reasons:\n" \
                           "• Codex is not installed, not signed in, or signed in " \
                           "with an API key\n" \
                           "• Your plan's usage limit has been reached\n\n" \
                           "To fix: run 'codex login' in a terminal and sign in " \
                           "with your ChatGPT account"
            elif provider_name == "apple intelligence":
                error_msg += "\n\nPossible reasons:\n" \
                           "• This Mac is not running macOS 27 on Apple Silicon\n" \
                           "• Apple Intelligence is turned off, or its model is " \
                           "still downloading\n" \
                           "• The Foundation Models terms have not been accepted\n\n" \
                           "To fix: turn on Apple Intelligence in System Settings, " \
                           "then run 'sudo fm license' once in Terminal"
            elif provider_name in ["openai", "claude"]:
                error_msg += f"\n\nPossible reasons:\n" \
                           f"• API key not configured\n" \
                           f"• API key invalid or expired\n" \
                           f"• SDK not installed\n\n" \
                           f"To fix: Tools → Configure Settings → API Keys tab"

        # Show error dialog (don't raise main window to avoid hiding batch progress dialog)
        show_error(self, f"Processing failed for {Path(event.file_path).name}:\n{error_msg}")

        # Re-raise batch progress dialog if it exists and is shown
        if self.batch_progress_dialog and self.batch_progress_dialog.IsShown():
            self.batch_progress_dialog.Raise()
        else:
            # Return focus to image list for keyboard navigation
            wx.CallAfter(self._restore_focus_after_error)

        self.SetStatusText(f"Error: {Path(event.file_path).name}", 0)

    def _restore_focus_after_error(self):
        """Restore keyboard focus to image list after error dialog"""
        if self.image_list:
            self._focus_current_mode()

    def on_workflow_complete(self, event):
        """Handle workflow completion (including video extraction and downloads)"""
        logger.debug(f"on_workflow_complete called: input_dir={event.input_dir}, output_dir={event.output_dir}")

        # A describe batch names its worker. Route on it before anything else:
        # - the worker Stop left finishing its last image: Stop already reset
        #   the run and saved, and that image reached disk by checkpoint, so
        #   running the completion path again cost a second full save and
        #   announced "Batch complete" for a stopped batch;
        # - any other worker that is not the current one: stale, and running
        #   the completion path would clear the NEW batch's state and worker;
        # - the current one: the batch completion below, never the download or
        #   manual-extraction branches (a pending manual extraction used to
        #   take a batch's completion as its own).
        source = getattr(event, 'worker', None)
        is_batch = source is not None
        # A batch can finish while a save is pumping events (pause saves
        # while the last image is still in flight). Running the whole
        # completion nested inside that save meant a second save, modals, and
        # the pause handler then labelling a finished batch "paused".
        if is_batch and self._progress_pump_depth > 0:
            # Copy the event: wx deletes a posted event's C++ object once this
            # handler returns, so re-dispatching the event itself raised on its
            # first attribute access and the completion was lost (a finished
            # batch left "paused", unsaved, and offered for resume).
            snapshot = self._completion_snapshot(event, source)

            # Delivered when the save finishes (_save_bundle_with_progress).
            # Not a timer: timers don't fire while a save pumps events.
            self._deferred_completions.append(snapshot)
            return
        if is_batch:
            if source is self._stopping_worker:
                logger.info(f"Stopped batch finished its last image ({event.input_dir})")
                self._stopping_worker = None
                self._flush_checkpoints()
                self.refresh_image_list()
                return
            if source is not self.batch_worker:
                logger.warning(f"Ignoring completion from a batch that is no longer current ({event.input_dir})")
                return
            # Still extracting frames for it (#344): it halted, or was stopped
            # from outside (Stop All Processing, closing). Extraction can't
            # feed a finished batch, so stop it and wait for the thread, so a
            # video finishing just now is recorded (and, for a halted batch,
            # queued for the resume) before the resume question below.
            run = self._pipeline_run_of(source)
            if getattr(source, 'stopped_by_close', False):
                # The close stopped it (its last image just finished while
                # "save changes?" is open, or while the close waits for the
                # extraction thread). Not "Batch complete", no save inside the
                # question, and batch_state kept so the next open offers to
                # resume; a cancelled close turns this into a Stop that says
                # so. Marked on the worker, not read from the run: extraction
                # usually hands back first and ends the run (#352).
                logger.info(f"Batch stopped by closing finished its last image ({event.input_dir})")
                if run is not None:
                    run.set()
                if getattr(event, 'halted', None):
                    # It halted on that last image (signed out, or a streak).
                    # Requeue what the halt says was never really tried, so a
                    # quit's resume includes it; a cancelled close delivers
                    # this completion normally, with the halt's own message.
                    self._requeue_halted(getattr(event, 'halted_files', None),
                                         checkpoint=True)
                    source.close_halt = self._completion_snapshot(event, source)
                self._flush_checkpoints()
                return
            if run is not None:
                run.announced = True
                run.set()
                # Usually a frame; longer if a network share is slow to let
                # go of a video. Say so rather than wait in silence.
                self.SetStatusText("Stopping frame extraction…", 0)
                dlg = self.batch_progress_dialog
                if dlg:
                    dlg.stop_extraction()
                self._wait_for_extraction(run, timeout=30.0)

        # Check if this is a download completion
        if not is_batch and hasattr(event, 'step_name') and event.step_name == "download":
            if self._defer_download_event(event, self.on_workflow_complete):
                return
            logger.info("Detected download completion")
            # Asked of the worker too: Yes to "Stop downloading?" can come after the last
            # picture, while this result waited for that question to close.
            stopped = (getattr(event, 'stopped', False)
                       or (self.download_worker is not None
                           and self.download_worker.stop_requested()))
            # Its worker posts this as its last act and may still be alive; it is done.
            self.download_worker = None
            user_elsewhere = self._user_in_another_window()
            output_dir = Path(event.output_dir)

            # Close the progress dialog and clear _batch_active, which stayed set after a
            # download: the list then wasn't updated when one picture was described.
            self._close_progress_dialog()

            # Get all downloaded images
            valid_extensions = {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp', '.tiff'}
            downloaded_images = sorted([
                f for f in output_dir.glob("*.*")
                if f.suffix.lower() in valid_extensions
            ])

            logger.debug(f"Found {len(downloaded_images)} downloaded images in {output_dir}")

            # Load URL mapping if available (created by WebImageDownloader)
            url_mapping = {}
            mapping_file = output_dir / 'url_mapping.json'
            if mapping_file.exists():
                try:
                    with open(mapping_file, 'r', encoding='utf-8') as f:
                        url_mapping = json.load(f)
                    logger.debug(f"Loaded URL mapping with {len(url_mapping)} entries")
                except Exception as e:
                    logger.warning(f"Could not load URL mapping: {e}")

            # Load alt text mapping if available (created by WebImageDownloader)
            alt_text_mapping = {}
            alt_mapping_file = output_dir / 'alt_text_mapping.json'
            if alt_mapping_file.exists():
                try:
                    with open(alt_mapping_file, 'r', encoding='utf-8') as f:
                        alt_text_mapping = json.load(f)
                    logger.debug(f"Loaded alt text mapping with {len(alt_text_mapping)} entries")
                except Exception as e:
                    logger.warning(f"Could not load alt text mapping: {e}")

            # "Preserve alt text as a description" checkbox in the download dialog
            # (default from idt_core.config.UserConfig.preserve_alt_text).
            preserve_alt_text = True
            if hasattr(self, 'current_download_settings'):
                preserve_alt_text = self.current_download_settings.get('preserve_alt_text', True)

            # Add all downloaded images to workspace (always add)
            for img_path in downloaded_images:
                item = ImageItem(str(img_path), "downloaded_image")
                # Set download URL - use specific URL from mapping if available, else base URL
                filename = img_path.name
                item.download_url = url_mapping.get(filename, event.input_dir)
                item.download_timestamp = datetime.now().isoformat()

                # If the source page provided alt text, store it and — when the user
                # opted to preserve it — create a "Website Alt Text" description so
                # they have both the site-authored text and any AI-generated one.
                # Require >= 3 chars AND at least one space to reject bare filenames
                # (e.g. 'IMG_0160.DNG') while accepting short labels.
                alt_text = alt_text_mapping.get(filename, '').strip()
                item.alt_text = alt_text if alt_text else None
                if preserve_alt_text and len(alt_text) >= 3 and ' ' in alt_text:
                    alt_desc = ImageDescription(
                        text=alt_text,
                        model="Website Alt Text",
                        provider="website",
                        prompt_style="alt_text",
                        created=datetime.now().isoformat(),
                        metadata={"source": "website_alt_text", "url": item.download_url or ""}
                    )
                    item.descriptions.append(alt_desc)
                    logger.debug(f"Added alt text description for {filename}: {alt_text[:60]!r}")

                self.workspace.add_item(item)

            self.mark_modified()
            self.refresh_image_list()

            # CRITICAL: Save workspace immediately to persist download_url metadata
            if self.workspace_file:
                self._save_bundle()

            # Check if auto-processing is enabled
            process_after = False
            processing_options = None
            if hasattr(self, 'current_download_settings'):
                process_after = self.current_download_settings.get('process_after', False)
                processing_options = self.current_download_settings.get('processing_options')

            # Clear download settings
            if hasattr(self, 'current_download_settings'):
                del self.current_download_settings

            # If auto-process enabled, start batch processing
            if process_after and downloaded_images and not stopped:
                self.auto_process_downloaded_images(
                    [str(img) for img in downloaded_images],
                    options=processing_options
                )
            else:
                # Show completion message only if not auto-processing
                # CRITICAL: Clear processing items in case any are lingering from downloads
                self.processing_items.clear()
                # Reset window title to normal (download complete, no processing)
                doc_name = Path(self.workspace_file).name if self.workspace_file else "Untitled"
                self.update_window_title("ImageDescriber", doc_name)

                show_info(user_elsewhere or self,
                          ("Download stopped.\n\n" if stopped else "")
                          + f"Downloaded {len(downloaded_images)} images from URL.\n\n"
                          f"Images saved to: {output_dir}")
                if not user_elsewhere:
                    # Not at once: the closing box takes focus back (#493).
                    wx.CallAfter(self._focus_current_mode)

            self.SetStatusText(f"Download {'stopped' if stopped else 'complete'}: "
                               f"{len(downloaded_images)} images added", 0)
            return

        # Check if this was a manual video extraction
        if not is_batch and getattr(self, 'last_extraction_settings', None):
            settings = self.last_extraction_settings
            # Its worker posts this event as its last act and may still be
            # alive; it is done, and must not keep auto-processing (or any new
            # run) refused as busy.
            self.video_worker = None
            video_path = settings['video_path']

            # Get list of extracted frames from output directory
            output_dir = Path(event.output_dir)
            extracted_frames = sorted([str(f) for f in output_dir.glob("*.jpg")])

            if extracted_frames:
                # Update parent video item
                if video_path in self.workspace.items:
                    video_item = self.workspace.items[video_path]
                    video_item.extracted_frames = extracted_frames

                    # Store video metadata if available from event
                    if hasattr(event, 'video_metadata') and event.video_metadata:
                        video_item.video_metadata = event.video_metadata

                    # Add extracted frames as individual items
                    frame_sub = self._frame_subfolder(output_dir)
                    for frame_path in extracted_frames:
                        if frame_path not in self.workspace.items:
                            frame_item = ImageItem(frame_path, "extracted_frame")
                            frame_item.parent_video = video_path
                            frame_item.subfolder = frame_sub
                            self.workspace.add_item(frame_item)

                    self.mark_modified()
                    self.refresh_image_list()

                    # If auto-process is enabled, start batch processing
                    if settings['process_after']:
                        self.auto_process_extracted_frames(extracted_frames)
                    else:
                        show_info(self, f"Extracted {len(extracted_frames)} frames from video.\n\nFrames have been added to the workspace.")
                        # Restore focus to image list after dialog
                        self._focus_current_mode()

                self.SetStatusText(f"Extracted {len(extracted_frames)} frames", 0)

            # Clear extraction settings
            self.last_extraction_settings = None
            return

        # The batch stopped itself on a failure every remaining image would
        # hit (signed out, credentials refused, provider not set up). Keep
        # batch_state and the pending flags so the rest can be resumed, and
        # say why plainly instead of leaving thousands of failed images.
        halted = getattr(event, 'halted', None)
        if halted:
            # The images whose failures halted the batch were never really
            # tried: put them back in the queue so resuming describes them.
            self._requeue_halted(getattr(event, 'halted_files', None))

        # Phase 3: Clear batch state on successful completion
        if self.workspace.batch_state and not halted:
            self.workspace.batch_state = None

            # Reset item states (leave completed/failed as-is for history)
            for item in self.workspace.items.values():
                if item.processing_state in ["pending", "paused"]:
                    item.processing_state = None
                    item.batch_queue_position = None

        # Keep batch progress dialog open so user can review stats at their own pace
        if self.batch_progress_dialog:
            summary = (f"Stopped after {event.input_dir}: {halted}" if halted
                       else event.input_dir)
            # Requeued streak images were counted as failures but will be
            # retried; a run-fatal halt's image was never counted.
            n_failed = self._batch_failures + len(self._batch_video_failures) - (
                len(getattr(event, 'halted_files', None) or ())
                if halted and getattr(event, 'halted_streak', False) else 0)
            if n_failed > 0:
                summary += f" ({n_failed} failed)"
            if halted and getattr(event, 'halted_streak', False):
                # The stats count them as the summary does: requeued, they
                # will be tried again, so not failures (#352).
                dlg = self.batch_progress_dialog
                dlg.failed_count = max(
                    0, dlg.failed_count - len(getattr(event, 'halted_files', None) or ()))
            self.batch_progress_dialog.mark_complete(summary, stopped=bool(halted))
            finished_dialog = self.batch_progress_dialog
            self.batch_progress_dialog = None  # detach ref; dialog stays visible until user closes it
        else:
            finished_dialog = None

        # Phase 3: Clear worker reference
        self.batch_worker = None

        # Disable "Show Batch Progress" menu item; re-enable Workspace Statistics
        if hasattr(self, 'show_batch_progress_item'):
            self.show_batch_progress_item.Enable(False)
        if hasattr(self, 'workspace_stats_item'):
            self.workspace_stats_item.Enable(True)

        # CRITICAL: Clear processing items before updating title to prevent "Processing..." being stuck
        self.processing_items.clear()

        # Read the failure count now: the save below runs the event loop.
        failures, first_failure = self._batch_failures, self._batch_first_failure
        video_failures = list(self._batch_video_failures)
        if halted and getattr(event, 'halted_streak', False):
            # Requeued streak images were counted but will be retried.
            failures = max(0, failures - len(getattr(event, 'halted_files', None) or ()))
        self._reset_batch_failures()

        # Reset window title to normal (remove processing percentage)
        doc_name = Path(self.workspace_file).name if self.workspace_file else "Untitled"
        self.update_window_title("ImageDescriber", doc_name)

        # Save workspace (or auto-create a .idtw bundle next to the source folder).
        # Drain checkpoints first: a late one would put the cleared batch_state
        # back into the manifest and offer to resume a finished batch.
        self._flush_checkpoints()
        if self.workspace_file:
            # With a progress window: inline, the final save of a large batch
            # froze the app for minutes with nothing for a screen reader to say.
            self._save_bundle_with_progress()
        else:
            self._auto_save_bundle()

        refusals_halt = bool(halted) and getattr(event, 'halted_refusals', False)
        self.SetStatusText("Batch stopped: the provider declined many images" if refusals_halt
                           else "Batch stopped: provider refused the request" if halted
                           else "Batch complete", 0)
        self._batch_active = False
        # Rebuild the list before focus goes to it (#414): focusing first had
        # a screen reader say the focused item, then say it again (at another
        # tree level) when the rebuild replaced it.
        self.refresh_image_list()

        # Where focus goes (#409). A clean finish goes to the completion window,
        # so a screen reader says its "Batch Complete" title and the summary;
        # closing it brings focus back here. Moving focus straight to the image
        # list left that window behind, never heard. Failures and stops get a
        # message box below, which speaks for itself.
        clean_finish = not halted and not failures and not video_failures
        if finished_dialog and clean_finish and finished_dialog.IsShown():
            # After this handler, so nothing later in it can take focus back.
            wx.CallAfter(finished_dialog.focus_completion)
        else:
            if finished_dialog and clean_finish:
                # The user hid the progress window to keep working here. It
                # can't be shown again (Show Batch Progress is off now), so
                # close it; the status bar says "Batch complete".
                finished_dialog.Destroy()
            active = wx.GetActiveWindow()
            if active is None or active is self:
                # Not out of a window the user is in, such as the chat window.
                self._focus_current_mode()

        if (failures or video_failures) and not halted:
            parts = []
            if failures:
                parts.append(
                    f"{failures} image(s) in this batch could not be described. "
                    "They are marked X in the image list, and "
                    "Process > Process Undescribed Images (Entire Workspace) tries them again.\n\n"
                    f"First failure: {first_failure}")
            if video_failures:
                name, reason = video_failures[0]
                parts.append(
                    f"Frames could not be extracted from {len(video_failures)} "
                    "video(s); the next batch tries them again.\n\n"
                    f"First failure: {name}: {reason}")
            show_warning(self, "\n\n".join(parts))

        if halted and getattr(event, 'halted_refusals', False):
            # The provider declined image after image (Apple's guardrails
            # with this prompt, Windows' content filter or too much text).
            # Not "every remaining image would fail": the declined ones stay
            # failed, and the rest may well work, so offer to carry on, and
            # say what would help them. A different prompt can't help a
            # provider that takes none; a different provider can.
            try:
                from ai_providers import provider_uses_prompt
            except ImportError:
                from imagedescriber.ai_providers import provider_uses_prompt
            # The batch's own provider: _batch_provider isn't set on resume.
            batch_provider = getattr(getattr(event, 'worker', None), 'provider', '') or ''
            remedy = ("a different prompt style" if provider_uses_prompt(batch_provider)
                      else "a different provider")
            message = (
                "Batch stopped: the provider declined many images in a row.\n\n"
                f"{halted}\n\n"
                "The declined images are marked X in the image list. Describing "
                f"them again with {remedy} (Process > Process Undescribed "
                "Images (Entire Workspace)) may work.\n\n"
                # A halt skips the end-of-batch warning, so say it here.
                + (f"Frames could not be extracted from {len(video_failures)} "
                   "video(s); the next batch tries them again.\n\n"
                   if video_failures else ""))
            state = self.workspace.batch_state
            rest = (any(it.processing_state in ("pending", "paused")
                        for it in self.workspace.items.values())
                    or bool(self._unextracted_batch_videos(state)))
            if not rest:
                # The declined images were the last of the batch: nothing to
                # carry on with, so no question whose Yes does nothing.
                self.workspace.batch_state = None
                show_info(self, message.rstrip())
            elif ask_yes_no(
                    self,
                    message + "Choose Yes to carry on with the rest of this batch. "
                    "Choose No to carry on later: reopening this workspace offers "
                    "to resume it."):
                self._resume_after_halt()
        elif halted:
            # Offer to resume exactly this batch (same images, provider and
            # prompt), not Describe All Undescribed, which would widen a folder
            # batch to the whole workspace and skip a Redescribe batch. The
            # question can stay open while the user fixes the problem.
            if ask_yes_no(
                self,
                "Batch stopped: every remaining image would fail the same way.\n\n"
                f"{halted}\n\n"
                + (f"Frames could not be extracted from {len(video_failures)} "
                   "video(s); the next batch tries them again.\n\n"
                   if video_failures else "")
                + "Nothing else was sent. Fix the problem above, then choose Yes to "
                "resume this batch where it stopped. Choose No to resume later: "
                "reopening this workspace offers to resume it."):
                self._resume_after_halt()

    def on_workflow_failed(self, event):
        """Handle workflow failures"""
        if getattr(event, 'step_name', None) == "download":
            if not self._defer_download_event(event, self.on_workflow_failed):
                self._on_download_failed(event.error)
            return
        worker = getattr(event, 'worker', None)
        if worker is not None and worker is self.batch_worker:
            # The describe batch itself crashed. Stop the frame extraction
            # feeding it (it extracted the rest of the library for a batch
            # that was gone) and let go of the dead worker, so a new run isn't
            # refused as "already running". batch_state stays: reopening
            # offers to resume what was left (#352).
            run = self._pipeline_run_of(worker)
            if run is not None:
                run.announced = True       # this handler says what happened
                run.set()
            self.batch_worker = None
            self.processing_items.clear()
            self._batch_active = False
            self._close_progress_dialog()
            self._flush_checkpoints()
            doc_name = Path(self.workspace_file).name if self.workspace_file else "Untitled"
            self.update_window_title("ImageDescriber", doc_name)
        # Ensure main window has focus before showing error dialog
        self.Raise()
        self.SetFocus()
        show_error(self, f"Workflow failed:\n{event.error}")
        # Restore focus to image list after dialog
        self._focus_current_mode()
        self.SetStatusText("Workflow failed", 0)

    def _native_box_open(self) -> bool:
        """True while a Windows message box (or file dialog) of this app is open.

        wx doesn't count one as its own window, so wx.GetActiveWindow() is None then. A wx
        dialog, such as the chat window, isn't one: messages can go over it."""
        if sys.platform != "win32":
            return False
        import ctypes
        from ctypes import wintypes
        ours = {w.GetHandle() for w in wx.GetTopLevelWindows()}
        user32 = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def check(hwnd, _):
            name = ctypes.create_unicode_buffer(16)
            user32.GetClassNameW(wintypes.HWND(hwnd), name, 16)
            # #32770 is Windows' dialog class; wx's dialogs have it too.
            if (name.value == "#32770" and hwnd not in ours
                    and user32.IsWindowVisible(wintypes.HWND(hwnd))):
                found.append(hwnd)
            return True

        user32.EnumThreadWindows(ctypes.windll.kernel32.GetCurrentThreadId(), check, 0)
        return bool(found)

    def _defer_download_event(self, event, handler) -> bool:
        """True if a download's result must wait, because a box is open: it is handled once
        the box closes. Handled at once, it saved, opened its own message and moved focus
        behind a question the user was still answering."""
        if not (self._asking_to_close or self._native_box_open()):
            return False
        # Copied: wx deletes a posted event once its handler returns.
        copy = SimpleNamespace(**{name: getattr(event, name) for name in (
            "step_name", "input_dir", "output_dir", "stopped", "error")
            if hasattr(event, name)})

        def again():
            if self and not self.IsBeingDeleted():
                handler(copy)
        wx.CallLater(200, again)
        return True

    def _user_in_another_window(self):
        """The window the user is in, such as the chat window, or None when that's the
        main window or its progress window. A message about finished work goes over it and
        leaves focus there."""
        active = wx.GetActiveWindow()
        if active is None or active is self or active is self.batch_progress_dialog:
            return None
        return active

    def _on_download_failed(self, error: str) -> None:
        """Load From URL failed: close its progress window, then say why."""
        settings = getattr(self, 'current_download_settings', None) or {}
        if hasattr(self, 'current_download_settings'):
            del self.current_download_settings
        self.download_worker = None
        user_elsewhere = self._user_in_another_window()
        self._close_progress_dialog()
        # The list isn't updated during a download; a picture described meanwhile shows now.
        self.refresh_image_list()
        doc_name = Path(self.workspace_file).name if self.workspace_file else "Untitled"
        self.update_window_title("ImageDescriber", doc_name)
        show_error(user_elsewhere or self, f"Couldn't download images from {settings.get('url') or 'the URL'}."
                         f"\n\n{error}")
        if not user_elsewhere:
            # Not at once: the closing box takes focus back (#493).
            wx.CallAfter(self._focus_current_mode)
        self.SetStatusText("Download failed", 0)

    # Directory scan event handlers (for async file loading performance)
    def on_files_discovered(self, event):
        """Handle batch of files discovered during async directory scan

        PERFORMANCE CRITICAL: This is called for every batch of 50 files.
        We must NOT do expensive I/O here (EXIF extraction, video metadata).
        Just add files to workspace with minimal metadata (mtime only).
        Actual EXIF extraction happens lazily in refresh_image_list's get_sort_date().
        """
        scan_root = getattr(event, 'scan_root', None)  # Path of scanned root dir (for subfolder)

        # Add discovered files to workspace
        for file_path in event.files:
            file_path_str = str(file_path)
            if file_path_str not in self.workspace.items:
                # Determine item type
                if file_path.suffix.lower() in self.video_extensions:
                    item_type = "video"
                else:
                    item_type = "image"

                # Create item with MINIMAL metadata (no network I/O!)
                item = ImageItem(file_path_str, item_type)

                # Subfolder anchors the scan root itself as a top-level folder
                # node. Shared with the CLI — see source_relative_subfolder.
                if scan_root is not None and source_relative_subfolder is not None:
                    item.subfolder = source_relative_subfolder(file_path, scan_root)

                # ONLY cache file mtime (already available from directory scan, no extra I/O)
                try:
                    item.file_mtime = file_path.stat().st_mtime
                except Exception:
                    pass

                # DO NOT extract EXIF here - that's 1183 network reads!
                # DO NOT extract video metadata here - that's minutes of cv2.VideoCapture!
                # Let refresh_image_list's get_sort_date() extract lazily when needed

                self.workspace.add_item(item)

        # DO NOT call refresh_image_list() here - that would re-sort ALL files for EVERY batch!
        # With 1183 files in 24 batches, that's O(n2) = tens of thousands of operations
        # Just update status bar to show progress
        self.SetStatusText(f"Found {len(self.workspace.items)} files...", 0)

    def on_scan_progress(self, event):
        """Handle directory scan progress updates"""
        # Update status bar with scan progress
        self.SetStatusText(event.message, 0)
        self.SetStatusText(f"{event.files_found} files found", 1)
        # Mirror into the progress dialog — the status bar alone is silent to a
        # screen reader. Unknown total, so this shows a running count. Skipped
        # while a batch is describing, so a scan cannot overwrite its progress.
        if not self._progress_window_in_use() and self._run_cancel is None:
            self._stage_progress(event.files_found, 0, event.message)

    def on_scan_complete(self, event):
        """Handle directory scan completion"""
        total_files = event.total_files
        elapsed = event.elapsed_time

        # Land the scan stage on its final count before the dialog goes away, so
        # the last thing announced is the real total rather than a stale figure.
        if (self.batch_progress_dialog and not self._progress_window_in_use()
                and self._run_cancel is None):
            self._stage_last_paint = 0.0
            self.batch_progress_dialog.update_progress(
                total_files, total_files,
                image_name=f"{total_files} files in {elapsed:.1f}s",
            )

        # NOW refresh UI once with all files (this will trigger EXIF extraction as needed)
        self.refresh_image_list()

        # Update status bar
        self.SetStatusText(f"Loaded {total_files} files in {elapsed:.1f}s", 0)
        self.SetStatusText(f"{len(self.workspace.items)} total items", 1)

        # Mark workspace as modified
        self.mark_modified()

        # Clear scan worker reference
        self.scan_worker = None

        logger.info(f"Directory scan complete: {total_files} files in {elapsed:.2f}s")

        # If the user clicked Process All while the scan was still running,
        # fire it now that we have the complete file list.
        if getattr(self, '_pending_process_all', False):
            self._pending_process_all = False
            skip_existing = getattr(self, '_pending_process_all_skip_existing', True)
            preset = getattr(self, '_pending_preset_options', None)
            self._pending_preset_options = None
            logger.info("Scan complete — resuming deferred on_process_all")
            # Leave the dialog open: on_process_all reuses it for its own stages.
            wx.CallAfter(self.on_process_all, None, skip_existing, preset)
        elif not self._progress_window_in_use() and self._run_cancel is None:
            # Nothing follows the scan, so retire the dialog (unless a run is
            # extracting frames or saving: the dialog is that run's).
            self._close_progress_dialog()

    def on_scan_failed(self, event):
        """Handle directory scan failure"""
        # Retire the scan dialog before the modal error, so it isn't left
        # stranded behind the message box at a partial count.
        if not self._progress_window_in_use() and self._run_cancel is None:
            self._close_progress_dialog()
        show_error(self, f"Error scanning directory:\n{event.error}")
        self.SetStatusText("Directory scan failed", 0)

        # Clear scan worker reference and any deferred process request
        self.scan_worker = None
        self._pending_process_all = False


    # ------------------------------------------------------------------
    # Refresh Folder from Disk
    # ------------------------------------------------------------------

    def _get_selected_folder_abs_path(self):
        """Return the absolute path of the currently selected folder node, or None.

        Returns None if the selection is empty, a file node, or if the folder path
        cannot be resolved (e.g. workspace was not rebuilt yet).
        """
        if not self.workspace:
            return None
        selected = self.image_list.GetSelection()
        if not selected.IsOk():
            return None
        data = self.image_list.GetItemData(selected)
        if data is not None:
            # File node (data is a file path string) — not a folder
            return None
        # Folder node (data is None).  Reconstruct the full subfolder key by
        # walking up the tree, then look up the abs path we built during refresh.
        parts = []
        node = selected
        root = self.image_list.GetRootItem()
        while node.IsOk() and node != root:
            parts.insert(0, self.image_list.GetItemText(node))
            node = self.image_list.GetItemParent(node)
        subfolder_key = str(Path(*parts)) if parts else ""
        return self._folder_abs_paths.get(subfolder_key)

    def on_tree_context_menu(self, event):
        """Show context menu on folder tree nodes (right-click / Shift+F10)."""
        # Determine which node was right-clicked
        # On Windows TreeCtrl, GetItem() gives the clicked node.
        # On macOS DataViewCtrl, GetItem() also works.
        try:
            clicked_item = event.GetItem()
        except AttributeError:
            clicked_item = self.image_list.GetSelection()

        if not clicked_item.IsOk():
            return

        data = self.image_list.GetItemData(clicked_item)
        if data is not None:
            # File node — no context menu in v1
            return

        # Folder node: select it so _get_selected_folder_abs_path() works
        self.image_list.SelectItem(clicked_item)

        # Check we can resolve the path
        abs_path = self._get_selected_folder_abs_path()
        if not abs_path:
            return

        menu = wx.Menu()
        rescan_item = menu.Append(wx.ID_ANY, "Refresh Folder from Disk\u2026")
        self.Bind(wx.EVT_MENU, self.on_rescan_folder, rescan_item)
        self.PopupMenu(menu, self._context_menu_position(event, clicked_item))
        menu.Destroy()

    def _context_menu_position(self, event, item):
        """Where to open a tree node's context menu, in frame coordinates.

        A right-click opens at the pointer. The Applications key and Shift+F10
        have no pointer position, so the menu opens at the folder's row rather
        than wherever the mouse happens to rest (#498).
        """
        if not isinstance(event, wx.TreeEvent):
            return wx.DefaultPosition
        point = event.GetPoint()
        if point == wx.DefaultPosition:
            rect = self.image_list.GetBoundingRect(item, textOnly=True)
            if not rect:
                return wx.DefaultPosition
            point = rect.GetBottomLeft()
        return self.ScreenToClient(self.image_list.ClientToScreen(point))

    def on_rescan_folder(self, event):
        """Open the Refresh Folder from Disk dialog for the selected folder node."""
        if not self.workspace:
            show_info(self, "No workspace is open.")
            return

        abs_path = self._get_selected_folder_abs_path()
        if not abs_path:
            show_info(self, "Please select a folder in the image list first.")
            return

        try:
            dlg = RescanFolderDialog(self, abs_path, self.workspace.items)
            if dlg.ShowModal() == wx.ID_OK:
                self._apply_rescan_results(
                    abs_path,
                    dlg.new_files,
                    dlg.missing_paths,
                    dlg.handle_missing,
                )
            dlg.Destroy()
        except Exception as exc:
            logger.error(f"on_rescan_folder error: {exc}", exc_info=True)
            show_error(self, f"Error refreshing folder:\n{exc}")

    def _apply_rescan_results(self, folder_path: str, new_files: list,
                               missing_paths: list, handle_missing: str):
        """Apply the results from a RescanFolderDialog to the workspace.

        Args:
            folder_path:   Absolute path of the folder that was rescanned.
            new_files:     List[Path] — files found on disk but not in workspace.
            missing_paths: List[str]  — file paths in workspace but absent from disk.
            handle_missing: 'keep' or 'remove'.
        """
        video_exts = {'.mp4', '.mov', '.avi', '.mkv', '.wmv', '.flv', '.webm',
                      '.m4v', '.mpg', '.mpeg', '.3gp', '.3g2', '.mts', '.m2ts'}

        newly_added: list = []

        # --- Add new files ---
        for fpath in new_files:
            fpath_str = str(fpath)
            if fpath_str in self.workspace.items:
                continue  # Already present (race condition guard)
            item_type = "video" if fpath.suffix.lower() in video_exts else "image"
            item = ImageItem(fpath_str, item_type)

            # Same subfolder rule as the initial scan and the CLI, so a rescan
            # cannot split one source folder across two tree groups.
            if source_relative_subfolder is not None:
                item.subfolder = source_relative_subfolder(fpath, folder_path)

            # Cache mtime (fast, no network round-trip for sort)
            try:
                item.file_mtime = fpath.stat().st_mtime
            except Exception:
                pass

            self.workspace.items[fpath_str] = item
            newly_added.append(fpath_str)

        # --- Handle missing files ---
        for mp in missing_paths:
            if mp not in self.workspace.items:
                continue
            if handle_missing == "remove":
                del self.workspace.items[mp]
            else:  # "keep"
                self.workspace.items[mp].is_missing = True

        # Mark workspace dirty and rebuild tree
        self.workspace.mark_modified()
        self.mark_modified()
        self.refresh_image_list()

        n_new = len(newly_added)
        n_miss = len(missing_paths)
        parts = []
        if n_new:
            parts.append(f"{n_new} new image{'s' if n_new != 1 else ''} added")
        if n_miss:
            action = "removed" if handle_missing == "remove" else "flagged as missing"
            parts.append(f"{n_miss} file{'s' if n_miss != 1 else ''} {action}")
        summary = ", ".join(parts) if parts else "No changes"
        self.SetStatusText(summary, 0)

        # Offer to describe newly added images
        if newly_added:
            msg = (
                f"{n_new} new image{'s were' if n_new != 1 else ' was'} added to the workspace.\n\n"
                "Would you like to describe them now?"
            )
            dlg = wx.MessageDialog(
                self, msg, "New Images Added",
                wx.YES_NO | wx.ICON_QUESTION | wx.NO_DEFAULT
            )
            if dlg.ShowModal() == wx.ID_YES:
                # Mark only the new items for batch processing
                for fp in newly_added:
                    if fp in self.workspace.items:
                        self.workspace.items[fp].batch_marked = True
                self._run_batch_for_paths(None, newly_added, "new images")
            dlg.Destroy()

    def on_rescan_complete(self, event):
        """Handle RescanCompleteEvent posted directly to the main frame (not dialog)."""
        # This is a safety handler; the RescanFolderDialog handles the event itself.
        # If the event somehow reaches the frame (e.g. dialog was destroyed), ignore it.
        pass

    def on_rescan_failed(self, event):
        """Handle RescanFailedEvent posted directly to the main frame."""
        logger.error(f"Folder rescan failed: {event.error}")

    # Phase 3: Batch control handlers
    def _set_batch_title(self, paused: bool = False, more_coming: Optional[bool] = None) -> None:
        """The window title for a running batch: a percentage, or, while
        videos are still extracting, a count with no percentage of a total
        that is still growing (#344, #352)."""
        if not self.batch_progress:
            return
        if more_coming is None:
            more_coming = getattr(self.batch_worker, 'queue_open', False)
        current = self.batch_progress['current']
        total = self.batch_progress['total']
        doc_name = Path(self.workspace_file).name if self.workspace_file else "Untitled"
        prefix = "(Paused) " if paused else ""
        if more_coming:
            self.SetTitle(f"{prefix}{current} of {total} so far, extracting videos"
                          f" - ImageDescriber - {doc_name}")
        else:
            percentage = int((current / total) * 100) if total else 0
            self.SetTitle(f"{prefix}{percentage}%, {current} of {total}"
                          f" - ImageDescriber - {doc_name}")

    def on_pause_batch(self):
        """Pause batch processing"""
        if not self.batch_worker:
            return

        self.batch_worker.pause()

        # Update title bar
        self._set_batch_title(paused=True)

        # Mark current item as paused
        if self.batch_progress and self.batch_progress.get('file_path'):
            file_path = self.batch_progress['file_path']
            if file_path in self.workspace.items:
                item = self.workspace.items[file_path]
                if item.processing_state == "pending":
                    item.processing_state = "paused"

        # Save workspace (preserves paused state), with a progress window
        # rather than freezing the app on a large workspace.
        self._save_bundle_with_progress()

        # The save runs the event loop; if the last image finished meanwhile,
        # the batch has completed and is not paused.
        if self.batch_worker is not None:
            self.SetStatusText("Batch processing paused", 0)

    def on_resume_batch(self):
        """Resume paused batch processing"""
        if not self.batch_worker:
            return

        self.batch_worker.resume()

        # Update title bar (remove "Paused")
        self._set_batch_title()

        # Unpause items
        for item in self.workspace.items.values():
            if item.processing_state == "paused":
                item.processing_state = "pending"

        self.SetStatusText("Batch processing resumed", 0)

    def on_show_batch_progress(self, event):
        """Show or raise the batch progress dialog"""
        if self.batch_progress_dialog:
            # Dialog exists - show and raise it
            if not self.batch_progress_dialog.IsShown():
                self.batch_progress_dialog.Show()
            self.batch_progress_dialog.Raise()
        else:
            # No dialog - shouldn't happen if menu item is properly disabled
            show_info(self, "No batch processing is currently running.")

    # ------------------------------------------------------------------ #
    # Stopping background work                                            #
    # ------------------------------------------------------------------ #
    # Every worker this window can start, and how to stop it. Keeping the
    # inventory in one place is the point: on_close used to carry its own
    # partial copy that omitted the scan worker, so quitting mid-scan left the
    # thread running.
    #
    # (attribute name, label for logs/status)
    _WORKER_ATTRS = (
        ("batch_worker", "batch processing"),
        ("scan_worker", "directory scan"),
        ("video_worker", "video extraction"),
        ("video_desc_worker", "video description"),
        ("download_worker", "download"),
        ("followup_worker", "follow-up"),
    )

    def _running_workers(self) -> list:
        """Names of workers that are currently alive."""
        running = []
        for attr, label in self._WORKER_ATTRS:
            worker = getattr(self, attr, None)
            if worker is None:
                continue
            try:
                alive = worker.is_alive()
            except Exception:
                # A worker that cannot report liveness is assumed finished
                # rather than blocking the menu item forever.
                continue
            if alive:
                running.append(label)
        # A batch extracting frames or saving has no worker yet but is running.
        run_cancel = getattr(self, '_run_cancel', None)
        if (run_cancel is not None and not run_cancel.is_set()
                and "batch processing" not in running):
            running.append("batch processing")
        return running

    def _stop_worker(self, worker) -> bool:
        """Ask one worker to stop, whichever mechanism it provides."""
        for method in ("stop", "cancel"):
            fn = getattr(worker, method, None)
            if callable(fn):
                fn()
                return True
        # VideoProcessingWorker signals through an event rather than a method.
        event = getattr(worker, "_stop_event", None)
        if event is not None and hasattr(event, "set"):
            event.set()
            return True
        return False

    def _stop_all_workers(self, include_batch: bool = True,
                          include_download: bool = True) -> list:
        """Stop every running worker. Returns the labels of those stopped."""
        stopped = []
        for attr, label in self._WORKER_ATTRS:
            if attr == "batch_worker" and not include_batch:
                continue
            if attr == "download_worker" and not include_download:
                continue
            worker = getattr(self, attr, None)
            if worker is None:
                continue
            try:
                if not worker.is_alive():
                    continue
            except Exception:
                continue
            try:
                if self._stop_worker(worker):
                    logger.info(f"Stopped {label} worker")
                    stopped.append(label)
                else:
                    logger.warning(f"{label} worker exposes no stop mechanism")
            except Exception as exc:
                logger.warning(f"Failed to stop {label} worker: {exc}")
        return stopped

    def on_update_stop_processing_ui(self, event):
        """Enable "Stop All Processing" only while something is running."""
        try:
            event.Enable(bool(self._running_workers()))
        except Exception:
            event.Enable(False)

    def on_stop_all_processing(self, event):
        """Menu handler: stop batch processing and every other background job."""
        running = self._running_workers()
        if not running:
            show_info(self, "No processing is currently running.")
            return

        if not ask_yes_no(
            self,
            "Stop all processing?\n\n"
            f"Currently running: {', '.join(running)}.\n\n"
            "Descriptions already generated are kept. Images that have not been "
            "processed yet will be left undescribed.\n\n"
            "Continue?"
        ):
            return

        logger.info(f"Stop All Processing requested; running={running}")

        # A running batch needs more than a thread stop: batch state, per-item
        # processing flags, the progress dialog and the workspace save are all
        # handled by on_stop_batch, so delegate rather than duplicate it.
        if (self.batch_worker is not None or self._run_cancel is not None
                or self._download_running()):
            try:
                self.on_stop_batch()
            except Exception as exc:
                logger.error(f"on_stop_batch failed during Stop All: {exc}")

        stopped = self._stop_all_workers()
        # Not the download: its window says it is stopping, and it reports when it has.
        remaining = [label for label in self._running_workers() if label != "download"]

        self.SetStatusText(
            "Stopped: " + ", ".join(stopped) if stopped else "Processing stopped", 0
        )
        if remaining:
            # Threads stop at their next checkpoint; a long API call in flight
            # can outlive the request. Say so rather than implying it is done.
            logger.info(f"Workers still winding down: {remaining}")
            show_info(
                self,
                "Stop requested.\n\n"
                f"Still finishing current work: {', '.join(remaining)}.\n"
                "These stop once the in-progress item completes."
            )

    def on_stop_batch(self):
        """Stop batch processing permanently"""
        run = self._run_cancel
        if run is not None and getattr(run, 'resume_when_stopped', False):
            # Stop while a halted batch waits to resume (#352): don't resume,
            # and let the run's end save and say "stopped" (the halt had
            # already spoken for it, so it would otherwise end silently).
            run.resume_when_stopped = False
            run.announced = False
        # Still extracting frames or saving: there is no running worker to stop
        # (this used to return here and the run carried on into describing).
        if self._run_cancel is not None and not self._batch_worker_running():
            self._stop_preparing_run()
            return

        if not self.batch_worker:
            if self._download_running():
                # Its completion event closes the window and says what was downloaded.
                self.download_worker.stop()
                if self.batch_progress_dialog:
                    self.batch_progress_dialog.mark_stopping(STOPPING_DOWNLOAD_LINE)
            return

        # Describing alongside frame extraction (#344): stop that too. This
        # Stop says the batch stopped, so the run's end doesn't say it again.
        extracting = self._pipeline_run_of(self.batch_worker) is not None
        if extracting:
            run = self._run_cancel
            run.announced = True
            run.set()

        # Call worker stop. It finishes the image in flight and then posts a
        # completion event; until then new runs are refused (_batch_busy_message).
        self.batch_worker.stop()
        self._stopping_worker = self.batch_worker
        self._reset_batch_failures()

        # Clear batch state (won't resume automatically)
        self.workspace.batch_state = None

        # Reset item states (leave completed/failed as-is)
        for item in self.workspace.items.values():
            if item.processing_state in ["pending", "paused"]:
                item.processing_state = None
                item.batch_queue_position = None

        # Close progress dialog
        if self.batch_progress_dialog:
            self.batch_progress_dialog.Close()
            self.batch_progress_dialog = None

        # Save workspace. Drain checkpoints first so none rewrites the cleared
        # batch_state after this save. With a progress window: inline, a full
        # save froze the app for minutes on a large workspace.
        self._flush_checkpoints()
        self._save_bundle_with_progress()

        # Clear worker reference
        self.batch_worker = None

        # Disable "Show Batch Progress"; re-enable Workspace Statistics
        if hasattr(self, 'show_batch_progress_item'):
            self.show_batch_progress_item.Enable(False)
        if hasattr(self, 'workspace_stats_item'):
            self.workspace_stats_item.Enable(True)

        # CRITICAL: Clear processing items before updating title to prevent "Processing..." being stuck
        self.processing_items.clear()

        # Reset window title to normal
        doc_name = Path(self.workspace_file).name if self.workspace_file else "Untitled"
        self.update_window_title("ImageDescriber", doc_name)

        self.SetStatusText("Batch processing stopped", 0)
        show_info(self, "Batch processing stopped.\n\nCompleted descriptions have been saved."
                  + (" Videos whose frames were fully extracted keep them; any video "
                     "still being extracted will be extracted again next time."
                     if extracting else ""))
        # Restore focus to image list after dialog
        self._batch_active = False
        self.refresh_image_list()
        self._focus_current_mode()

    def _end_close_stopped_batch(self, worker) -> None:
        """A cancelled close stopped this batch's worker: end the batch as a
        Stop, or, if its last image halted it, deliver that halt (its reason,
        and the offer to resume), which the close had held back (#352)."""
        held = getattr(worker, 'close_halt', None)
        if held is not None:
            worker.close_halt = None
            self.on_workflow_complete(held)
        else:
            self.on_stop_batch()

    @staticmethod
    def _completion_snapshot(event, source):
        """A copy of a batch completion event that outlives it (wx deletes a
        posted event's C++ object once its handler returns)."""
        return SimpleNamespace(
            input_dir=event.input_dir,
            output_dir=event.output_dir,
            worker=source,
            halted=getattr(event, 'halted', None),
            halted_files=list(getattr(event, 'halted_files', None) or ()),
            halted_streak=getattr(event, 'halted_streak', False),
            halted_refusals=getattr(event, 'halted_refusals', False),
        )

    def _requeue_halted(self, files, checkpoint: bool = False) -> None:
        """Put the images a halt says were never really tried back in the
        resume queue (checkpointed when no full save follows)."""
        for halted_file in files or ():
            item = self.workspace.items.get(halted_file)
            if item is not None:
                item.processing_state = "pending"
                item.processing_error = None
                if checkpoint:
                    self._checkpoint_item(halted_file)

    def _run_stage_count(self) -> int:
        """Stages a batch run shows: save then describe, or no step numbers
        when there is no bundle to save, since describing is the only stage
        (an untitled workspace showed "step 1 of 2" with no step 2) (#352)."""
        return 2 if self.workspace_file else 0

    def _resume_after_halt(self) -> None:
        """Yes to "resume?" after a halt. A halt waits up to 30 s for the
        extraction thread, and opening a video on a network share can take
        longer; Yes was then refused as busy. Now the resume happens when the
        thread lets go (_finish_extraction), and meanwhile a progress window
        says so, without blocking the app (#352)."""
        run = self._run_cancel
        if run is None or getattr(run, 'thread', None) is None:
            self.resume_batch_processing()
            return
        run.resume_when_stopped = True
        dlg = self._ensure_progress_dialog({}, 0)
        if dlg:
            # Only Stop applies (there is no worker to pause); see on_stop_batch.
            dlg.begin_stage("Resuming once frame extraction stops", 0,
                            can_interrupt=False, can_stop=True)
            dlg.Show()
            dlg.Raise()
            dlg.stats_list.SetFocus()
        self.SetStatusText("Resuming once frame extraction stops…", 0)

    def _resume_when_extraction_stopped(self) -> None:
        """The halted batch's extraction has let go: resume it now."""
        self._close_progress_dialog()
        self.resume_batch_processing()

    def _forget_older_batch(self, keep) -> dict:
        """A new batch is starting: the pending or paused flags of an older
        batch (halted, its resume declined) aren't this one's, and their old
        queue positions overstated the new batch's resume total ("990 of
        1000" for a 10-image batch) (#352). Returns what was cleared, so a
        start that then fails can put it back."""
        keep = set(keep)
        cleared = {}
        for it in self.workspace.items.values():
            if it.processing_state in ("pending", "paused") and it.file_path not in keep:
                cleared[it.file_path] = (it.processing_state, it.batch_queue_position)
                it.processing_state = None
                it.batch_queue_position = None
        return cleared

    def _pipeline_run_of(self, worker):
        """The run still extracting frames for this describe worker, or None."""
        run = self._run_cancel
        if run is not None and worker is not None and getattr(run, 'worker', None) is worker:
            return run
        return None

    def _unextracted_batch_videos(self, batch_state) -> list:
        """The batch's videos that still have no frames (#344): a halted
        batch's resume extracts them."""
        videos = []
        for vp in (batch_state or {}).get('videos') or ():
            item = self.workspace.items.get(vp)
            if item is not None and item.item_type == "video" and not item.extracted_frames:
                videos.append(vp)
        return videos

    # Phase 4: Resume functionality
    def prompt_resume_batch(self):
        """Show dialog to resume interrupted batch"""
        if getattr(self, "_skip_resume_prompt", False):
            self._skip_resume_prompt = False     # open_and_autostart is describing the rest
            return
        batch_state = self.workspace.batch_state

        # Count remaining items
        pending_items = [
            item for item in self.workspace.items.values()
            if item.processing_state in ["pending", "paused"]
        ]

        videos = self._unextracted_batch_videos(batch_state)
        if not pending_items and not videos:
            # No items to resume - clear stale batch state
            self.workspace.batch_state = None
            return

        total = batch_state.get('total_queued', len(pending_items))
        # The manifest's total lags while videos add frames (the checkpoint
        # writer refreshes it every 25 items or 30 s), so after a crash it
        # could read "0 of 1 completed, 3 remaining" (#352). Each item's own
        # sidecar has its queue position, and the queue is described in
        # order, so the pending items are its tail: the last of them marks
        # how long the queue really got.
        positions = [item.batch_queue_position for item in pending_items
                     if isinstance(item.batch_queue_position, int)]
        if positions:
            total = max(total, max(positions) + 1)
        total = max(total, len(pending_items))
        completed = max(0, total - len(pending_items))

        def count(n, word):
            return f"{n} {word}" + ("" if n == 1 else "s")
        parts = []
        if pending_items:
            parts.append(count(len(pending_items), "image"))
        if videos:
            parts.append(f"{count(len(videos), 'video')} to extract frames from")
        # Not "0 images, and 3 videos…" when only videos are left (#352).
        remaining = ", and ".join(parts)
        progress = (f"Progress: {completed} of {count(total, 'image')} completed\n"
                    if total else "")

        message = (
            f"Resume batch processing?\n\n"
            f"{progress}"
            f"Remaining: {remaining}\n\n"
            f"Provider: {_display_provider(batch_state.get('provider')) or 'Unknown'}\n"
            f"Model: {_display_model(batch_state.get('provider'), batch_state.get('model')) or 'Unknown'}\n"
            f"Prompt: {batch_state.get('prompt_style', 'Unknown')}"
        )

        result = ask_yes_no(self, message)

        if result:
            self.resume_batch_processing()
        else:
            # User declined - clear batch state
            self.workspace.batch_state = None
            for item in self.workspace.items.values():
                if item.processing_state in ["pending", "paused"]:
                    item.processing_state = None
                    item.batch_queue_position = None
            if self.workspace_file:
                self._save_bundle()

    def resume_batch_processing(self):
        """Resume batch processing from saved state"""
        if not self.workspace.batch_state:
            return
        if self._refuse_if_batch_busy():
            return

        batch_state = self.workspace.batch_state

        # Collect items to process (pending or paused only)
        to_process_items = [
            item for item in self.workspace.items.values()
            if item.processing_state in ["pending", "paused"]
        ]

        # Sort by queue position to maintain original order
        to_process_items.sort(key=lambda item: item.batch_queue_position or 0)

        # Extract file paths
        file_paths = [item.file_path for item in to_process_items]
        videos = self._unextracted_batch_videos(batch_state)

        if not file_paths and not videos:
            show_info(self, "No images to resume processing.")
            self.workspace.batch_state = None
            return

        if videos:
            # A batch that halted while extracting (#344): resume it the same
            # way, describing while the rest of its videos are extracted.
            options = {
                'provider': batch_state['provider'],
                'model': batch_state['model'],
                'prompt_style': batch_state.get('prompt_style', 'default'),
                'custom_prompt': batch_state.get('custom_prompt') or '',
                'geocode_enabled': batch_state.get('geocode_enabled', False),
                'embed_after_process': batch_state.get('embed_after_process', False),
            }
            self._reset_batch_failures()
            self._extract_then_launch(videos, file_paths, options, skip_existing=True)
            return

        # Recreate processing options from batch state
        provider = batch_state['provider']
        model = batch_state['model']
        prompt_style = batch_state.get('prompt_style', 'default')
        custom_prompt = batch_state.get('custom_prompt')

        # Get prompt config path - use the already-resolved config_file path so we
        # read custom prompts from AppData (where Configure Settings writes them) not
        # from the read-only _MEIPASS bundled template.
        prompt_config_path = self.config_file

        # Reset items to pending (from paused)
        for item in to_process_items:
            item.processing_state = "pending"
        self._reset_batch_failures()

        # Start worker - STORE REFERENCE
        self.batch_worker = BatchProcessingWorker(
            parent_window=self,
            file_paths=file_paths,
            provider=provider,
            model=model,
            prompt_style=prompt_style,
            custom_prompt=custom_prompt,
            prompt_config_path=str(prompt_config_path) if prompt_config_path else None,
            skip_existing=True,  # Always skip completed
            geocode=batch_state.get('geocode_enabled', False),
            logs_dir=self._workspace_logs_dir(),
            embed_after_process=batch_state.get('embed_after_process', False),
        )
        self.batch_worker.start()

        # Show progress dialog (starting from resumed position)
        total = batch_state.get('total_queued', len(file_paths))
        if BatchProgressDialog:
            self._start_batch_meters({'provider': provider, 'model': model,
                                      'prompt_style': prompt_style})
            self.batch_progress_dialog = BatchProgressDialog(self, total, describing=True)
            self.batch_progress_dialog.Show()
            # Enable "Show Batch Progress" menu item
            if hasattr(self, 'show_batch_progress_item'):
                self.show_batch_progress_item.Enable(True)
            if hasattr(self, 'workspace_stats_item'):
                self.workspace_stats_item.Enable(False)

        # Initialize timing
        self.batch_start_time = time.time()
        self.batch_processing_times = []

        self.SetStatusText(f"Resuming batch: {len(file_paths)} images remaining...", 0)

    def on_extract_video(self, event):
        """Extract frames from video file"""
        if not VideoProcessingWorker:
            show_error(self, "Video processing not available (OpenCV not installed)")
            return

        # Extraction clears the video's frame folder first; doing that while a
        # batch is extracting or describing those frames deletes them under it.
        if self._refuse_if_batch_busy():
            return

        # Check if cv2 is available
        if not cv2:
            error_msg = ("OpenCV (cv2) is not installed.\n\n"
                        "Video frame extraction requires OpenCV.\n"
                        "Please install it with: pip install opencv-python")
            show_error(self, error_msg)
            return

        # Check if we have a selected video in the workspace
        selected_video = None
        if self.current_image_item and self.current_image_item.item_type == "video":
            selected_video = self.current_image_item.file_path

        # If no video selected, or want to process a different video
        if not selected_video:
            # Select video file
            file_path = open_file_dialog(
                self,
                "Select Video File",
                "Video files (*.mp4;*.mov;*.avi;*.mkv;*.wmv;*.flv;*.webm;*.m4v;*.mpg;*.mpeg;*.3gp;*.3g2;*.mts;*.m2ts)|*.mp4;*.mov;*.avi;*.mkv;*.wmv;*.flv;*.webm;*.m4v;*.mpg;*.mpeg;*.3gp;*.3g2;*.mts;*.m2ts|All files (*.*)|*.*",
                "",
                ""
            )

            if not file_path:
                return

            selected_video = file_path

            # Add video to workspace if not already present
            self._ensure_workspace()
            if selected_video not in self.workspace.items:
                item = ImageItem(selected_video, "video")
                self.workspace.add_item(item)
                self.refresh_image_list()
                self.mark_modified()

        # Show extraction dialog, opened at what Configure saved (#437)
        saved_config = self._load_video_extraction_config()
        dialog = VideoExtractionDialog(self, selected_video, defaults=saved_config)
        if dialog.ShowModal() != wx.ID_OK:
            dialog.Destroy()
            return

        settings = dialog.get_settings()
        process_after = settings.pop('process_after_extraction')
        dialog.Destroy()

        # The saved settings, with the dialog's choices over them
        extraction_config = {**saved_config, **settings}

        # Frames are written into the bundle's derived/frames/. Ensure a real bundle
        # exists first (under ~/Documents/idt) so extraction never drops frames into a
        # disconnected scratch folder that Process All then can't find.
        if not self._ensure_saved_bundle("extracting video frames"):
            return

        extraction_config["frames_dir"] = str(self._frames_dir_for_video(selected_video))

        # Store settings for potential auto-processing
        self.last_extraction_settings = {
            'video_path': selected_video,
            'process_after': process_after,
            'extraction_config': extraction_config
        }

        # Start extraction worker
        self.video_worker = VideoProcessingWorker(self, selected_video, extraction_config)
        self.video_worker.start()

        self.SetStatusText(f"Extracting frames from: {Path(selected_video).name}...", 0)

    def on_describe_video(self, event):
        """Generate AI description for video using key frames"""
        # Check worker is available (imported at module level)
        if VideoDescriptionWorker is None:
            show_error(self, "Video describer module not available.\n\n"
                       "Make sure video_describer.py is in the scripts directory.")
            return

        # Get selected video or prompt user
        selected_video = None
        if self.current_image_item and self.current_image_item.item_type == "video":
            selected_video = self.current_image_item.file_path

        if not selected_video:
            # Select video file
            file_path = open_file_dialog(
                self,
                "Select Video File",
                "Video files (*.mp4;*.mov;*.avi;*.mkv;*.wmv;*.flv;*.webm;*.m4v;*.mpg;*.mpeg;*.3gp;*.3g2;*.mts;*.m2ts)|*.mp4;*.mov;*.avi;*.mkv;*.wmv;*.flv;*.webm;*.m4v;*.mpg;*.mpeg;*.3gp;*.3g2;*.mts;*.m2ts|All files (*.*)|*.*",
                "",
                ""
            )

            if not file_path:
                return

            selected_video = file_path

            # Add video to workspace if not already present
            self._ensure_workspace()
            if selected_video not in self.workspace.items:
                item = ImageItem(selected_video, "video")
                self.workspace.add_item(item)
                self.refresh_image_list()
                self.mark_modified()

        # Show processing options dialog
        if ProcessingOptionsDialog:
            dialog = ProcessingOptionsDialog(self.config, cached_ollama_models=self.cached_ollama_models, parent=self, on_apply=self._persist_processing_options)
            if dialog.ShowModal() != wx.ID_OK:
                dialog.Destroy()
                return

            options = dialog.get_config()
            dialog.Destroy()
            self._persist_processing_options(options)
        else:
            # Use defaults
            options = {
                'provider': self.config.get('default_provider', 'ollama'),
                'model': self.config.get('default_model', DEFAULT_OLLAMA_MODEL),
                'prompt_style': self.config.get('default_prompt_style', 'narrative'),
                'custom_prompt': '',
            }

        # Get API key for the provider
        api_key = self.get_api_key_for_provider(options['provider'])
        if not api_key and options['provider'] in ['openai', 'claude']:
            show_error(self, f"API key required for {options['provider']}.\n\n"
                       "Set it in Tools > Configure Settings > API Keys.")
            return

        # Create video describer and run in background
        self.SetStatusText(f"Generating video description for {Path(selected_video).name}...", 0)

        # Create and start worker thread
        try:
            self.video_desc_worker = VideoDescriptionWorker(
                self, selected_video, options, api_key
            )
            self.video_desc_worker.start()
        except Exception as e:
            show_error(self, f"Could not start video description: {e}")

    def auto_process_downloaded_images(self, image_paths: List[str], options: dict = None):
        """Auto-process downloaded images after download.

        Args:
            image_paths: List of downloaded image file paths
            options: Provider/model/prompt dict from ProcessingOptionsDialog.get_config().
                     If None, the current default config values are used.
        """
        # Use caller-supplied options when available (user explicitly chose provider/model/prompt).
        # Fall back to defaults only when called without options (e.g. backward-compat callers).
        if options is None:
            options = {
                'provider': self.config.get('default_provider', 'ollama'),
                'model': self.config.get('default_model', 'llama3.2-vision'),
                'prompt_style': self.config.get('default_prompt_style', 'narrative'),
                'custom_prompt': '',
                'skip_existing': True
            }
        else:
            # When the user explicitly chose settings, don't skip images that only
            # have a website alt-text description — they came here for AI descriptions.
            options.setdefault('skip_existing', False)

        logger.info(f"Auto-processing {len(image_paths)} downloaded images with defaults: {options['provider']}/{options['model']}")
        if self._refuse_if_batch_busy():
            return
        self._reset_batch_failures()

        # Mark images as pending for batch processing
        self._forget_older_batch(image_paths)
        for i, img_path in enumerate(image_paths):
            if img_path in self.workspace.items:
                img_item = self.workspace.items[img_path]
                img_item.processing_state = "pending"
                img_item.batch_queue_position = i

        # Create batch state
        self.workspace.batch_state = {
            "provider": options['provider'],
            "model": options['model'],
            "prompt_style": options['prompt_style'],
            "custom_prompt": options.get('custom_prompt'),
            "geocode_enabled": options.get('geocode_enabled', False),
            "embed_after_process": options.get('embed_after_process', False),
            "total_queued": len(image_paths),
            "started": datetime.now().isoformat()
        }

        # Prepare images for processing
        to_process = []
        for img_path in image_paths:
            if img_path in self.workspace.items:
                img_item = self.workspace.items[img_path]
                # Skip if already has descriptions and skip_existing is True
                if options.get('skip_existing', True) and img_item.descriptions:
                    logger.debug(f"Skipping {Path(img_path).name} - already has description")
                    continue
                to_process.append(img_path)

        if not to_process:
            logger.info("No images to process (all already described)")
            show_info(self, "All downloaded images already have descriptions!")
            return

        # Show batch progress dialog
        self._batch_active = True
        if BatchProgressDialog:
            self._start_batch_meters(options)
            self.batch_progress_dialog = BatchProgressDialog(
                self, total_images=len(to_process), describing=True)
            self.batch_progress_dialog.Show()
            self.show_batch_progress_item.Enable(True)

        # Get API key for the provider
        api_key = self.get_api_key_for_provider(options['provider'])

        # Start batch processing worker
        self.batch_worker = BatchProcessingWorker(
            self,
            to_process,
            options['provider'],
            options['model'],
            options['prompt_style'],
            options.get('custom_prompt', ''),
            None,  # prompt_config_path
            options.get('skip_existing', True),
            progress_offset=0,
            geocode=options.get('geocode_enabled', False),
            logs_dir=self._workspace_logs_dir(),
            embed_after_process=options.get('embed_after_process', False),
        )
        self.batch_worker.start()

        # Initialize timing
        self.batch_start_time = time.time()
        self.batch_processing_times = []

        # Save workspace
        if self.workspace_file:
            self._save_bundle()

        self.SetStatusText(f"Processing {len(to_process)} downloaded images...", 0)

    def auto_process_extracted_frames(self, frame_paths: List[str]):
        """Auto-process extracted frames using default settings

        Args:
            frame_paths: List of extracted frame file paths
        """
        if not ProcessingOptionsDialog:
            show_error(self, "Processing dialog not available")
            return
        if self._refuse_if_batch_busy():
            return
        self._reset_batch_failures()

        # Show processing options dialog
        dialog = ProcessingOptionsDialog(self.config, cached_ollama_models=self.cached_ollama_models, parent=self, on_apply=self._persist_processing_options)
        if dialog.ShowModal() != wx.ID_OK:
            dialog.Destroy()
            # Ensure main window has focus before showing dialog
            self.Raise()
            self.SetFocus()
            show_info(self, f"Extraction complete! {len(frame_paths)} frames added to workspace.\n\nYou can process them later with Process > Process Undescribed Images (Entire Workspace).")
            # Restore focus after dialog
            self.SetFocus()
            return

        options = dialog.get_config()
        dialog.Destroy()
        self._persist_processing_options(options)

        # Start batch processing for frames
        # Use already-resolved self.config_file so we read custom prompts from AppData.
        prompt_config_path = self.config_file

        # Mark frames as pending for batch processing
        self._forget_older_batch(frame_paths)
        for i, frame_path in enumerate(frame_paths):
            if frame_path in self.workspace.items:
                frame_item = self.workspace.items[frame_path]
                frame_item.processing_state = "pending"
                frame_item.batch_queue_position = i

        # Create batch state
        self.workspace.batch_state = {
            "provider": options['provider'],
            "model": options['model'],
            "prompt_style": options.get('prompt_style', 'default'),
            "custom_prompt": options.get('custom_prompt'),
            "geocode_enabled": options.get('geocode_enabled', False),
            "embed_after_process": options.get('embed_after_process', False),
            "total_queued": len(frame_paths),
            "started": datetime.now().isoformat()
        }

        # Start batch worker
        self.batch_worker = BatchProcessingWorker(
            parent_window=self,
            file_paths=frame_paths,
            provider=options['provider'],
            model=options['model'],
            prompt_style=options.get('prompt_style', 'default'),
            custom_prompt=options.get('custom_prompt'),
            prompt_config_path=str(prompt_config_path) if prompt_config_path else None,
            skip_existing=True,
            geocode=options.get('geocode_enabled', False),
            logs_dir=self._workspace_logs_dir(),
            embed_after_process=options.get('embed_after_process', False),
        )
        self.batch_worker.start()

        # Show progress dialog
        if BatchProgressDialog:
            self._start_batch_meters(options)
            self.batch_progress_dialog = BatchProgressDialog(
                self, len(frame_paths), describing=True)
            self.batch_progress_dialog.Show()
            # Enable "Show Batch Progress" menu item
            if hasattr(self, 'show_batch_progress_item'):
                self.show_batch_progress_item.Enable(True)
            if hasattr(self, 'workspace_stats_item'):
                self.workspace_stats_item.Enable(False)

        # Initialize timing
        self.batch_start_time = time.time()
        self.batch_processing_times = []

        self.SetStatusText(f"Processing {len(frame_paths)} extracted frames...", 0)

    def on_description_complete(self, event):
        """Handle description completion from worker thread (legacy)"""
        pass

    def on_processing_progress(self, event):
        """Handle processing progress updates (legacy)"""
        pass

    def on_processing_error(self, event):
        """Handle processing errors (legacy)"""
        pass

    def _is_text_entry_focused(self) -> bool:
        """Return True when keyboard focus is inside any editable text-entry control."""
        focused = self.FindFocus()
        if not focused:
            return False

        # Walk up parent chain so child/native text controls are covered too.
        current = focused
        while current:
            if isinstance(current, wx.TextCtrl):
                return True

            # Some editable controls expose text-entry APIs without being TextCtrl.
            if hasattr(current, 'IsEditable'):
                try:
                    if current.IsEditable():
                        return True
                except Exception:
                    pass

            if hasattr(current, 'GetEditable'):
                try:
                    if current.GetEditable():
                        return True
                except Exception:
                    pass

            current = current.GetParent()

        return False

    def on_key_press(self, event):
        """Handle keyboard shortcuts (matching Qt6 behavior)"""
        # Do not intercept app shortcuts while user is typing in editable fields.
        if self._is_text_entry_focused():
            event.Skip()
            return

        keycode = event.GetKeyCode()
        modifiers = event.GetModifiers()

        # Single-key shortcuts (no modifiers)
        if modifiers == wx.MOD_NONE:
            if keycode == ord('P'):
                # Process selected image
                self.on_process_single(event)
                return
            elif keycode == ord('R'):
                # Rename item
                self.on_rename_item(event)
                return
            elif keycode == ord('M'):
                # Add manual description
                self.on_add_manual_description(event)
                return
            elif keycode == ord('C'):
                # Chat with AI
                self.on_chat(event)
                return
            elif keycode == ord('F'):
                # Followup question
                self.on_followup_question(event)
                return
            elif keycode == ord('Z'):
                # Auto-rename (hidden feature)
                self.on_auto_rename(event)
                return
            elif keycode == wx.WXK_F2:
                # Rename (alternative)
                self.on_rename_item(event)
                return

        elif modifiers == wx.MOD_CONTROL:
            if keycode == ord('V'):
                self.on_paste_from_clipboard(event)
                return
            elif keycode == ord('S'):
                self.on_save_workspace(None)
                return

        # Let event propagate if not handled
        event.Skip()

    def on_rename_item(self, event):
        """Rename selected item (R key or F2)"""
        if self._refuse_in_viewer("Renaming"):
            return
        if not self.current_image_item:
            show_warning(self, "No image selected")
            return

        # Get current name — chat items use display_name; others use Path stem
        if self.current_image_item.item_type == "chat":
            current_name = self.current_image_item.display_name or self.current_image_item.file_path
        else:
            current_name = self.current_image_item.display_name or Path(self.current_image_item.file_path).stem

        # Show input dialog
        dlg = wx.TextEntryDialog(
            self,
            "Enter new display name:",
            "Rename Item",
            current_name
        )

        if dlg.ShowModal() == wx.ID_OK:
            new_name = dlg.GetValue().strip()
            if new_name:
                self.current_image_item.display_name = new_name
                self.mark_modified()
                self.refresh_image_list()
                self.SetStatusText(f"Renamed to: {new_name}", 0)

        dlg.Destroy()

    def on_add_manual_description(self, event):
        """Add manual description (M key)"""
        if self._refuse_in_viewer("Adding a description"):
            return
        if not self.current_image_item:
            show_warning(self, "No image selected")
            return

        # Show multi-line text dialog
        dlg = wx.TextEntryDialog(
            self,
            "Enter description for this image:",
            "Add Manual Description",
            "",
            style=wx.OK | wx.CANCEL | wx.TE_MULTILINE
        )
        dlg.SetSize((500, 300))

        if dlg.ShowModal() == wx.ID_OK:
            text = dlg.GetValue().strip()
            if text:
                desc = ImageDescription(
                    text=text,
                    model="manual",
                    prompt_style="manual"
                )
                item = self.current_image_item
                item.add_description(desc)
                self.mark_modified()
                # The list's "d" count changes too (#429: it didn't). Under
                # Undescribed Only the picture leaves the list, and the rebuild
                # may select another; the details stay on the one just
                # described (#490 review).
                self.refresh_image_label(item.file_path)
                self.current_image_item = item
                self.display_image_info(item)
                self.SetStatusText("Manual description added", 0)

        dlg.Destroy()

    def on_chat(self, event):
        """Chat with AI (C key) - General purpose AI chat, no image required"""
        # Check if chat feature is available
        if ChatDialog is None or ChatWindow is None:
            show_error(self, "Chat feature is not available. The chat_window_wx module could not be loaded.")
            return

        try:
            # Show provider selection dialog (pass cached Ollama models for performance)
            chat_dialog = ChatDialog(self, self.config, cached_ollama_models=self.cached_ollama_models)
            if chat_dialog.ShowModal() == wx.ID_OK:
                selections = chat_dialog.get_selections()
                chat_dialog.Destroy()

                # Ensure a workspace exists before opening chat.
                # Create a transient in-memory workspace automatically — no
                # images are required to start a chat session.
                if self.workspace is None:
                    self.workspace = ImageWorkspace(new_workspace=True)

                # Prompt to save unsaved changes before opening chat
                if self.modified:
                    dlg = wx.MessageDialog(
                        self,
                        "Save workspace changes before starting chat?",
                        "Unsaved Changes",
                        wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION
                    )
                    result = dlg.ShowModal()
                    dlg.Destroy()
                    if result == wx.ID_CANCEL:
                        return
                    # A cancelled or failed save stops here, as Cancel does.
                    if result == wx.ID_YES and not self.on_save_workspace(None):
                        return

                # Create a new chat ImageItem in the workspace
                from datetime import datetime as _dt
                from data_models import ImageItem as _ImageItem
                now = _dt.now()
                session_id = f"chat_{int(now.timestamp() * 1000)}"
                chat_name = _format_chat_name(
                    selections['provider'], selections['model'], now
                )
                chat_item = _ImageItem(
                    file_path=f"chat:{session_id}",
                    item_type="chat"
                )
                chat_item.display_name = chat_name
                self.workspace.add_item(chat_item)
                self.mark_modified()

                # Open chat window with the new chat_item
                chat_window = ChatWindow(
                    parent=self,
                    workspace=self.workspace,
                    image_item=None,  # General chat; no specific image
                    provider=selections['provider'],
                    model=selections['model'],
                    chat_item=chat_item
                )
                chat_window.ShowModal()
                chat_window.Destroy()

                # Save workspace after chat closes and refresh tree
                if self.workspace_file:
                    self._save_bundle()
                self.refresh_image_list()
            else:
                chat_dialog.Destroy()
        except Exception as e:
            import traceback
            error_msg = f"Error opening chat:\n{str(e)}\n\n{traceback.format_exc()}"
            show_error(self, error_msg)

    def on_item_activated(self, event):
        """Handle double-click or Enter key on a tree item.

        For chat items: reopen the existing saved session (resume).
        For video items: play the video in the system's default player.
        For all other item types: pass the event through unchanged.
        """
        if (self.current_image_item is not None
                and self.current_image_item.item_type == ImageItem.ITEM_TYPE_CHAT):
            self.on_resume_chat(self.current_image_item)
        elif (self.current_image_item is not None
                and self.current_image_item.item_type == "video"
                and self._activated_item_path(event) == self.current_image_item.file_path):
            # Compare against the activated node as well: a folder clears
            # current_image_item (#497), but the activation can arrive before
            # the selection change does.
            self.on_play_video(event)
        else:
            event.Skip()

    def _activated_item_path(self, event):
        """File path stored on the activated tree node; None for a folder node."""
        try:
            node = event.GetItem()
        except AttributeError:
            node = self.image_list.GetSelection()
        if not node.IsOk():
            return None
        return self.image_list.GetItemData(node)

    def on_play_video(self, event):
        """Hand the selected video to the operating system's default player."""
        if self._refuse_in_viewer("Playing a video"):
            return
        item = self.current_image_item
        if item is None or item.item_type != "video":
            show_warning(self, "Select a video in the image list first.")
            return

        video_path = Path(item.file_path)
        if not video_path.is_file():
            show_error(self, f"The video file could not be found:\n{video_path}")
            return

        try:
            open_with_default_app(video_path)
        except Exception as e:
            logger.error(f"Could not play video {video_path}: {e}", exc_info=True)
            show_error(self, f"Could not play the video:\n{e}")
            return
        self.SetStatusText(f"Playing {video_path.name}", 0)

    def on_resume_chat(self, chat_item: ImageItem):
        """Reopen an existing saved chat session for continuation.

        Rebuilds the full conversation history from the ImageDescription objects
        stored on the chat item and opens ChatWindow so the user can continue
        the dialogue.  The provider/model are inferred from the most recent turn
        that has both fields set.
        """
        if ChatWindow is None or ChatDialog is None:
            show_error(self, "Chat feature is not available.")
            return

        # Determine provider and model from the most recent description that has both
        provider = 'ollama'
        model = self.config.get('default_model', DEFAULT_OLLAMA_MODEL)
        for desc in reversed(chat_item.descriptions):
            if desc.provider and desc.model:
                provider = desc.provider
                model = desc.model
                break

        try:
            chat_window = ChatWindow(
                parent=self,
                workspace=self.workspace,
                image_item=None,        # General chat item — no single image context
                provider=provider,
                model=model,
                chat_item=chat_item     # Existing session: history rebuilt from descriptions
            )
            chat_window.ShowModal()
            chat_window.Destroy()

            # Persist any new turns added in this session
            if self.workspace_file:
                self._save_bundle()
            self.refresh_image_list()
        except Exception as e:
            import traceback
            show_error(self, f"Error resuming chat:\n{e}\n\n{traceback.format_exc()}")

    def on_followup_question(self, event):
        """Ask followup question (F key)"""
        if self._refuse_in_viewer("Asking a follow-up question"):
            return
        if not self.current_image_item:
            show_warning(self, "No image selected")
            return

        if not self.current_image_item.descriptions:
            show_info(self, "No existing description. Use 'P' to process first, or 'C' for chat.")
            return

        if not ProcessingWorker:
            show_error(self, "Processing worker not available")
            return

        # The description the editor shows, as Save, Copy, Edit and Delete
        # use (#484 review): after opening an image the list has no
        # selection, so this used to fall back to the latest.
        focused_description = self.current_image_item.descriptions[
            self._shown_description_index()]
        existing_desc = focused_description.text

        # Get original provider and model from the description
        # Default to config values if not stored in description
        original_provider = focused_description.provider or self.config.get('default_provider', 'ollama')
        original_model = focused_description.model or self.config.get('default_model', 'llama3.2-vision')

        # Show dialog with model selection
        from dialogs_wx import FollowupQuestionDialog

        try:
            from ai_providers import get_available_providers, provider_uses_prompt
            # A follow-up question is a prompt; a provider that takes none
            # (Windows AI) would answer it with another description.
            available_providers = [p for p in get_available_providers()
                                   if provider_uses_prompt(p)]
        except Exception:
            available_providers = None

        dlg = FollowupQuestionDialog(
            self,
            original_provider,
            original_model,
            existing_desc[:300] + ("..." if len(existing_desc) > 300 else ""),
            self.config,
            cached_ollama_models=self.cached_ollama_models,
            available_providers=available_providers
        )

        if dlg.ShowModal() == wx.ID_OK:
            values = dlg.get_values()
            question = values['question']

            if question:
                # PERFORMANCE: Use ONLY the question as the custom prompt
                # DO NOT include the full previous description in the prompt text
                # The AI model can see the image, and adding 300+ words of text context
                # causes dramatic slowdown (especially in vision-language models like LLaVa)
                # Example: moondream + question = 16 sec, but llava + full_description + question = 216 sec!
                # The model answers better when it's asked the question directly about what it sees.
                custom_prompt = question

                self.SetStatusText(
                    f"Processing followup with {_display_provider(values['provider'])}, "
                    f"{_display_model(values['provider'], values['model'])}...", 0)

                # Process with AI using selected model
                api_key = self.get_api_key_for_provider(values['provider'])
                # CRITICAL: Store worker as instance variable to prevent GC and manage threading
                # This matches how batch_worker, download_worker, and video_worker are stored
                self.followup_worker = ProcessingWorker(
                    self,
                    self.current_image_item.file_path,
                    values['provider'],
                    values['model'],
                    'followup',
                    custom_prompt,  # Just the question, not full description
                    None,  # prompt_config_path
                    api_key  # API key for cloud providers
                )
                self.followup_worker.start()

        dlg.Destroy()

    def on_auto_rename(self, event):
        """Auto-rename using AI (Z key)"""
        if self._refuse_in_viewer("Renaming"):
            return
        if not self.current_image_item:
            show_warning(self, "No image selected")
            return

        if not ProcessingWorker:
            show_error(self, "Processing worker not available")
            return

        # Use a special prompt for generating names
        rename_prompt = "Generate a short, descriptive filename for this image (2-5 words, no file extension). Be specific and concise."

        # Process with default settings
        options = {
            'provider': self.config.get('default_provider', 'ollama'),
            'model': self.config.get('default_model', 'llama3.2-vision'),
        }

        try:
            from ai_providers import provider_uses_prompt, provider_key
        except ImportError:
            from imagedescriber.ai_providers import provider_uses_prompt, provider_key
        if not provider_uses_prompt(options['provider']):
            # The name comes from a prompt; Windows AI takes none and would
            # return a full description to use as a file name.
            show_warning(self, f"{_display_provider(provider_key(options['provider']))} can't suggest "
                               "a name, because it takes no prompt. Choose another default provider "
                               "in Tools, Configure Settings to use auto-rename.")
            return

        # Ask user to confirm
        if not ask_yes_no(self, "Generate a descriptive name for this image using AI?\n\nThis will use your default AI provider."):
            return

        self.SetStatusText("Generating name with AI...", 0)

        # Use processing worker but capture result for renaming
        try:
            # For now, show that the feature is available but needs completion
            show_info(self, "AI auto-rename is being processed.\n\nThe generated name will appear as a description.\nYou can then manually rename using that suggestion.")

            # Process to get description that could be used as name
            api_key = self.get_api_key_for_provider(options['provider'])
            worker = ProcessingWorker(
                self,
                self.current_image_item.file_path,
                options['provider'],
                options['model'],
                'brief',  # Use brief prompt style
                rename_prompt,
                None,  # prompt_config_path
                api_key  # API key for cloud providers
            )
            worker.start()
        except Exception as e:
            show_error(self, f"Auto-rename failed: {str(e)}")

    def on_paste_from_clipboard(self, event):
        """Paste image from clipboard (Ctrl+V)"""
        if not self.workspace:
            self.workspace = ImageWorkspace(new_workspace=True)

        if wx.TheClipboard.Open():
            try:
                bitmap = None

                # Try multiple clipboard formats (in order of preference)
                # 1. Try DIB format first (Device Independent Bitmap - common on Windows)
                if wx.TheClipboard.IsSupported(wx.DataFormat(wx.DF_DIB)):
                    data = wx.BitmapDataObject()
                    if wx.TheClipboard.GetData(data):
                        bitmap = data.GetBitmap()

                # 2. Try standard bitmap format
                if not bitmap and wx.TheClipboard.IsSupported(wx.DataFormat(wx.DF_BITMAP)):
                    data = wx.BitmapDataObject()
                    if wx.TheClipboard.GetData(data):
                        bitmap = data.GetBitmap()

                # 3. Try file list (if user copied a file)
                if not bitmap and wx.TheClipboard.IsSupported(wx.DataFormat(wx.DF_FILENAME)):
                    file_data = wx.FileDataObject()
                    if wx.TheClipboard.GetData(file_data):
                        filenames = file_data.GetFilenames()
                        if filenames:
                            # Use the first file if it's an image
                            first_file = Path(filenames[0])
                            if first_file.suffix.lower() in {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.tiff', '.webp', '.heic'}:
                                # Add the file directly instead of creating a copy
                                item = ImageItem(str(first_file))
                                self.workspace.add_item(item)
                                self.mark_modified()
                                self.refresh_image_list()
                                self.SetStatusText(f"Pasted image from clipboard: {first_file.name}", 0)
                                wx.TheClipboard.Close()
                                return

                if bitmap:
                    # Convert to image
                    image = bitmap.ConvertToImage()

                    # Save to temporary file
                    import tempfile
                    import datetime

                    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                    temp_path = Path(tempfile.gettempdir()) / f"clipboard_image_{timestamp}.png"

                    if image.SaveFile(str(temp_path), wx.BITMAP_TYPE_PNG):
                        # Add to workspace
                        item = ImageItem(str(temp_path))
                        item.display_name = f"Clipboard_{timestamp}"
                        self.workspace.add_item(item)

                        self.mark_modified()
                        self.refresh_image_list()
                        self.SetStatusText(f"Pasted image from clipboard: {item.display_name}", 0)
                    else:
                        show_error(self, "Failed to save clipboard image")
                else:
                    show_warning(self, "Clipboard does not contain an image")
            finally:
                wx.TheClipboard.Close()
        else:
            show_error(self, "Could not access clipboard")

    # Workspace menu handlers
    # Process menu handlers (additional)
    def refresh_ollama_models(self):
        """Refresh cached Ollama models from the system"""
        try:
            from ai_providers import get_available_providers
            providers = get_available_providers()
            if 'ollama' in providers:
                ollama_provider = providers['ollama']
                models = ollama_provider.get_available_models()
                self.cached_ollama_models = models
                # Also update workspace cache
                if self.workspace:
                    self.workspace.cached_ollama_models = models
                return models
            else:
                self.cached_ollama_models = []
                if self.workspace:
                    self.workspace.cached_ollama_models = []
                return []
        except Exception as e:
            self.SetStatusText(f"Error refreshing models: {e}", 0)
            self.cached_ollama_models = None
            if self.workspace:
                self.workspace.cached_ollama_models = None
            return None

    def refresh_ai_models_silent(self):
        """Refresh cached model lists at startup, on a worker thread.

        This runs during window construction (via wx.CallAfter from __init__),
        so everything it does happens before the user can use the app. It used
        to do the Ollama query inline on the UI thread, which was already a
        stall against a remote or stopped daemon; issue #267 added Claude and
        OpenAI listings on top, and three network calls on the UI thread would
        have meant a window that appears and then does not respond.

        Nothing here touches wx state -- results are applied in
        _apply_refreshed_models on the UI thread, which is also where the
        re-entry flag is cleared.
        """
        import threading

        if getattr(self, '_model_refresh_running', False):
            return
        if os.environ.get("IDT_SKIP_STARTUP_MODEL_REFRESH"):
            # Set by the test suite: every test that builds a window started
            # this thread, which then changed the shared model catalog while
            # later tests on the same worker ran (an intermittent
            # test_model_refresh failure), and called the real Claude and
            # OpenAI APIs on a machine with keys.
            return
        self._model_refresh_running = True

        def work():
            models, error = None, ""
            try:
                from ai_providers import get_available_providers
                providers = get_available_providers()
                if 'ollama' in providers:
                    models = providers['ollama'].get_available_models()
                else:
                    models = []
            except Exception as exc:                        # noqa: BLE001
                models, error = None, str(exc)

            try:
                # Claude/OpenAI, via the model catalog. Only refreshes when the
                # cache has expired, so this is usually a no-op.
                from ai_providers import refresh_models_from_apis
                refresh_models_from_apis()
            except Exception:                               # noqa: BLE001
                pass                    # a stale model list is not worth a dialog

            wx.CallAfter(self._apply_refreshed_models, models, error)

        threading.Thread(target=work, daemon=True).start()

    def _apply_refreshed_models(self, models, error):
        """UI thread: store what the startup refresh found."""
        self._model_refresh_running = False
        if not self:
            return
        self.cached_ollama_models = models
        if self.workspace:
            self.workspace.cached_ollama_models = models
        if error:
            self.SetStatusText(f"Error refreshing models: {error}", 0)

    def on_refresh_image_list(self, event):
        """Handle Update Image List menu item / F5 - force a full list refresh."""
        self.refresh_image_list()
        self.SetStatusText("Image list updated", 0)

    def on_refresh_ai_models(self, event):
        """Handle menu item to refresh AI model cache"""
        wx.BeginBusyCursor()
        try:
            models = self.refresh_ollama_models()

            # Claude and OpenAI too. Forced rather than "if stale": the user
            # asked, and silently declining because a 24-hour timer has not
            # elapsed would read as the menu item doing nothing.
            api_counts = {}
            try:
                from idt_core.providers import catalog
                for provider in ("claude", "openai", "codex"):
                    catalog.invalidate(provider)
                    entries = catalog.refresh_models(provider, force=True)
                    if entries is not None:
                        api_counts[provider] = len(entries)
            except Exception:                               # noqa: BLE001
                pass

            extra = ""
            if api_counts:
                extra = "\n\n" + "\n".join(
                    f"{name.title()}: {count} model(s)"
                    for name, count in sorted(api_counts.items())
                )

            if models is not None:
                count = len(models)
                model_list = "\n".join(models) if models else "No Ollama models found"
                show_info(self, f"Successfully refreshed {count} Ollama model(s):\n\n{model_list}{extra}")
                self.SetStatusText(f"Refreshed {count} Ollama model(s)", 0)
            elif api_counts:
                # Ollama is unreachable but the API providers refreshed, so this
                # is a partial success rather than the flat failure it used to
                # report.
                show_info(self, f"Could not reach Ollama, but refreshed:{extra}")
                self.SetStatusText("Refreshed cloud model lists", 0)
            else:
                show_warning(self, "Failed to refresh models", "Could not connect to Ollama. Make sure it's running.")
        finally:
            wx.EndBusyCursor()

    def on_convert_heic(self, event):
        """Convert HEIC files to JPEG format"""
        if not self.workspace or not self.workspace.items:
            show_warning(self, "No images in workspace")
            return

        # Find HEIC files
        heic_files = [item.file_path for item in self.workspace.items.values()
                      if Path(item.file_path).suffix.lower() in ['.heic', '.heif']]

        if not heic_files:
            show_info(self, "No HEIC files found in workspace")
            return

        msg = f"Found {len(heic_files)} HEIC file(s).\n\nConvert to JPEG format?\n\n"
        msg += "Note: Original HEIC files will be preserved. JPG copies will be created in the same directory."
        if not ask_yes_no(self, msg):
            return

        # Start HEIC conversion worker
        if HEICConversionWorker:
            worker = HEICConversionWorker(self, heic_files, quality=95)
            worker.start()
            self.SetStatusText(f"Converting {len(heic_files)} HEIC files...", 0)
        else:
            show_error(self, "HEIC conversion worker not available")

    def on_conversion_complete(self, event):
        """Handle HEIC conversion completion"""
        converted_count = event.converted_count
        failed_count = event.failed_count
        converted_files = event.converted_files

        # Reload workspace to include newly converted JPG files
        if converted_count > 0:
            # Add converted JPG files to workspace
            for jpg_path in converted_files:
                if jpg_path not in self.workspace.items:
                    from data_models import ImageItem
                    new_item = ImageItem(file_path=jpg_path)
                    self.workspace.items[jpg_path] = new_item

            # NOTE: HEIC files are preserved in workspace
            # Users can manually remove them if desired

            self.mark_modified()
            self.refresh_image_list()

        # Show completion message
        if failed_count == 0:
            msg = f"Successfully converted {converted_count} HEIC file(s) to JPEG"
            # Ensure main window has focus before showing dialog
            self.Raise()
            self.SetFocus()
            show_info(self, msg)
            # Restore focus after dialog
            self.SetFocus()
            self.SetStatusText(msg, 0)
        else:
            msg = f"Converted {converted_count} file(s), {failed_count} failed"
            # Ensure main window has focus before showing dialog
            self.Raise()
            self.SetFocus()
            show_warning(self, msg + f"\n\nFailed files:\n" + "\n".join(event.failed_files))
            # Restore focus after dialog
            self.SetFocus()
            self.SetStatusText(msg, 0)

    def on_conversion_failed(self, event):
        """Handle HEIC conversion failure"""
        error_msg = f"HEIC conversion failed: {event.error}"
        # Ensure main window has focus before showing error dialog
        self.Raise()
        self.SetFocus()
        show_error(self, error_msg)
        # Restore focus after dialog
        self.SetFocus()
        self.SetStatusText("Conversion failed", 0)

    def on_video_description_complete(self, event):
        """Handle video description completion"""
        result = event.result
        video_path = result.get('video_path', '')

        # Add description to video item
        if video_path in self.workspace.items:
            video_item = self.workspace.items[video_path]

            # Create description
            desc = ImageDescription(
                text=result.get('description', ''),
                model=result.get('model', 'unknown'),
                prompt_style=result.get('prompt', ''),
                provider=result.get('provider', 'unknown'),
                metadata={
                    'processing_time_seconds': result.get('processing_time', 0),
                    'num_frames_used': result.get('num_frames_used', 0),
                    'video_metadata': result.get('video_metadata', {}),
                    'timestamps': result.get('timestamps', [])
                }
            )
            video_item.add_description(desc)

            self.mark_modified()
            self.refresh_image_label(video_item.file_path)

            # Update display if this is current item
            if self.current_image_item == video_item:
                self.display_image_info(video_item)

        # Show completion message
        processing_time = result.get('processing_time', 0)
        num_frames = result.get('num_frames_used', 0)
        model = _display_model(result.get('provider', ''), result.get('model', '')) or 'unknown'

        show_info(self,
            f"Video description complete!\n\n"
            f"Video: {Path(video_path).name}\n"
            f"Model: {model}\n"
            f"Frames analyzed: {num_frames}\n"
            f"Processing time: {processing_time:.1f}s\n\n"
            f"The description has been added to the video's metadata."
        )

        self.SetStatusText(f"Video described: {Path(video_path).name}", 0)

        # Clear worker reference
        self.video_desc_worker = None

    def on_video_description_failed(self, event):
        """Handle video description failure"""
        error = event.error
        video_path = event.video_path

        show_error(self, f"Video description failed:\n\n{error}")
        self.SetStatusText(f"Video description failed: {Path(video_path).name}", 0)

        # Clear worker reference
        self.video_desc_worker = None

    # Descriptions menu handlers
    #
    # Viewer mode has its own list. current_image_item is the image selected in
    # Editor mode, hidden while the viewer shows, so in Viewer mode the Copy
    # items read the viewer's selection, and the items that change
    # descriptions say to switch, rather than act on an image the user can't
    # see (#480).

    def _viewer_showing(self):
        return self.current_mode == 'viewer' and self.viewer_panel is not None

    def _viewer_entry(self):
        """The viewer's selected entry in Viewer mode, else None."""
        return self.viewer_panel.selected_entry() if self._viewer_showing() else None

    def _refuse_in_viewer(self, action="Changing descriptions"):
        """In Viewer mode, say where ``action`` is done instead; True if so.

        A viewer showing a workflow folder isn't the workspace, so Editor
        mode wouldn't have the description being read: that case points to
        importing the folder. Otherwise it names the image to select, since
        Editor mode keeps its own selection (#481 review).
        """
        if not self._viewer_showing():
            return False
        if getattr(self.viewer_panel, 'current_dir', None):
            show_info(self, "Viewer mode is showing a workflow folder, which it "
                            "can only read. To change its descriptions, import it "
                            "with File, Import Workflow (to Workspace).")
            return True
        entry = self._viewer_entry() or {}
        raw = entry.get('file_path') or ''
        name = '' if raw.startswith('chat:') else Path(raw).name
        select = f", then select {name}" if name else ""
        show_info(self, f"{action} is done in Editor mode. To switch, choose View, "
                        f"Application Mode, Editor Mode{select}.")
        return True

    def on_edit_description(self, event):
        """Edit selected description"""
        if self._refuse_in_viewer("Editing a description"):
            return
        if not self.current_image_item or not self.current_image_item.descriptions:
            show_warning(self, "No description to edit")
            return

        # The description being shown (#482), not always the latest.
        index = self._shown_description_index()
        desc = self.current_image_item.descriptions[index]

        dlg = wx.TextEntryDialog(
            self,
            "Edit description:",
            "Edit Description",
            desc.text,
            style=wx.OK | wx.CANCEL | wx.TE_MULTILINE
        )
        dlg.SetSize((500, 300))

        if dlg.ShowModal() == wx.ID_OK:
            new_text = dlg.GetValue().strip()
            if new_text:
                desc.text = new_text
                self.mark_modified()
                self.display_image_info(self.current_image_item)
                self._show_description(index)
                self.SetStatusText("Description updated", 0)

        dlg.Destroy()

    def on_delete_description(self, event):
        """Delete selected description"""
        if self._refuse_in_viewer("Deleting a description"):
            return
        if not self.current_image_item or not self.current_image_item.descriptions:
            show_warning(self, "No description to delete")
            return

        # The description being shown (#482). The question says which one,
        # since it used to be the latest whatever was on screen.
        descriptions = self.current_image_item.descriptions
        index = self._shown_description_index()
        desc = descriptions[index]
        is_chat = self.current_image_item.item_type == "chat"
        words = " ".join(desc.text.split())
        start = words if len(words) <= 80 else words[:80].rsplit(" ", 1)[0] + "…"
        which = f"{'message' if is_chat else 'description'} {index + 1} of {len(descriptions)}"
        if desc.model and desc.prompt_style != "user_question":
            which += f", by {_display_model(desc.provider, desc.model)}"
        if ask_yes_no(self, f"Delete {which}?\n\nIt begins: {start}"):
            descriptions.pop(index)
            self.mark_modified()
            self.refresh_image_label(self.current_image_item.file_path)  # the "d" indicator
            self.display_image_info(self.current_image_item)
            self._show_description(min(index, len(descriptions) - 1))
            self.SetStatusText("Description deleted", 0)

    def _show_description(self, index):
        """Select description ``index`` in the editor's list and show it."""
        item = self.current_image_item
        if not item or index is None or not 0 <= index < len(item.descriptions):
            return
        self.desc_list.SetSelection(index)
        if item.item_type == "chat":
            # A chat shows each turn's text alone, no details block.
            self.description_text.SetValue(item.descriptions[index].text)
            self._note_editor_shows(item, index, "")
        else:
            self.on_description_selected(None)

    def on_copy_description(self, event):
        """Copy description to clipboard"""
        desc = self._description_to_copy()
        if desc is None:
            show_warning(self, "No description to copy")
            return
        if self._copy_text_to_clipboard(desc):
            self.SetStatusText("Description copied to clipboard", 0)

    def _description_to_copy(self):
        """The description text the Copy items use, or None.

        Viewer mode: the description selected there. Editor mode: the
        description the editor shows (#482). Either way without the
        "[Token Usage: ...]" line: that stays in ImageDescriber.
        """
        if self._viewer_showing():
            entry = self._viewer_entry()
            text = (entry or {}).get('description') or ''
        else:
            index = self._shown_description_index()
            if index is None:
                return None
            text = self.current_image_item.descriptions[index].text or ''
        text = strip_usage_line(text)
        return text if text.strip() else None

    def on_copy_image_path(self, event):
        """Copy image path to clipboard"""
        if self._viewer_showing():
            entry = self._viewer_entry()
            if not entry:
                show_warning(self, "No description selected")
                return
            raw = entry.get('file_path') or entry.get('relative_path') or ''
            if not raw or raw.startswith('chat:'):
                show_warning(self, "This description has no image path")
                return
            resolved = self.viewer_panel._get_current_image_path()
            path = str(resolved) if resolved else raw
            if self._copy_text_to_clipboard(path):
                self.SetStatusText("Image path copied to clipboard", 0)
            return

        if not self.current_image_item:
            show_warning(self, "No image selected")
            return

        if self._copy_text_to_clipboard(self.current_image_item.file_path):
            self.SetStatusText("Image path copied to clipboard", 0)

    @staticmethod
    def _copy_text_to_clipboard(text):
        """Copy text to the clipboard with correct encoding on every platform.

        wx.TextDataObject on macOS puts text as public.utf16-plain-text (raw
        UTF-16 bytes). Native macOS apps like Messages expect NSPasteboardTypeString
        and display the raw bytes as spaced-out characters. pbcopy writes
        proper UTF-8 which macOS converts to NSPasteboardTypeString automatically.
        On Windows, wx.TextDataObject works correctly and is used directly.

        Returns True on success, False on failure.
        """
        import sys
        if sys.platform == 'darwin':
            try:
                import subprocess
                subprocess.run(['pbcopy'], input=text.encode('utf-8'), check=True)
                return True
            except Exception:
                pass  # fall through to wx fallback
        try:
            if wx.TheClipboard.Open():
                wx.TheClipboard.SetData(wx.TextDataObject(text))
                wx.TheClipboard.Close()
                return True
        except Exception:
            pass
        return False

    def _get_copyable_image_path(self):
        """Return the resolved display path for the current image (handles videos and HEIC).

        For video items, returns the first extracted frame path.
        For regular images, returns the file_path resolved through the workspace.
        Returns None if no image is selected or path cannot be resolved.
        In Viewer mode, the image of the description selected there (#480).
        """
        item = self.current_image_item
        if self._viewer_showing():
            entry = self._viewer_entry()
            if not entry or (entry.get('file_path') or '').startswith('chat:'):
                return None
            # A workspace entry goes through its item, so a video gives its
            # frame, as in Editor mode. A workflow folder's entry has no item.
            item = None
            if not getattr(self.viewer_panel, 'current_dir', None) and self.workspace:
                item = self.workspace.items.get(entry.get('file_path'))
            if item is None:
                return self.viewer_panel._get_current_image_path()
        if not item:
            return None
        if item.item_type == "video":
            frame_path = self._get_video_preview_frame(item)
            if not frame_path:
                return None
            resolved = self.resolve_image_path(frame_path)
        else:
            resolved = self.resolve_image_path(item.file_path)
        from pathlib import Path as _Path
        resolved = _Path(str(resolved))
        return resolved if resolved.exists() else None

    def _load_bitmap_for_clipboard(self, path):
        """Load an image file as wx.Bitmap using PIL (avoids needing wx image handlers).

        Returns a valid wx.Bitmap or None on failure.
        """
        try:
            from PIL import Image as PILImage
            try:
                import pillow_heif
                pillow_heif.register_heif_opener()
            except ImportError:
                pass
            img = PILImage.open(str(path)).convert('RGB')
            w, h = img.size
            wx_image = wx.Image(w, h)
            wx_image.SetData(img.tobytes())
            return wx_image.ConvertToBitmap()
        except Exception:
            return None

    def on_copy_image(self, event):
        """Copy current image to clipboard as a bitmap"""
        path = self._get_copyable_image_path()
        if not path:
            show_warning(self, "No image available to copy")
            return
        bmp = self._load_bitmap_for_clipboard(path)
        if not bmp:
            show_warning(self, "Could not load image for clipboard")
            return
        if wx.TheClipboard.Open():
            wx.TheClipboard.SetData(wx.BitmapDataObject(bmp))
            wx.TheClipboard.Close()
            self.SetStatusText("Image copied to clipboard", 0)

    def on_copy_image_and_description(self, event):
        """Copy both the current image and its description to the clipboard.

        Uses wx.DataObjectComposite so apps that understand only one format
        (e.g. a plain text editor) receive whichever they request.
        """
        path = self._get_copyable_image_path()
        if not path:
            show_warning(self, "No image available to copy")
            return
        desc = self._description_to_copy()
        if desc is None:
            show_warning(self, "No description to copy")
            return
        bmp = self._load_bitmap_for_clipboard(path)
        if not bmp:
            show_warning(self, "Could not load image for clipboard")
            return
        import sys
        composite = wx.DataObjectComposite()
        composite.Add(wx.BitmapDataObject(bmp))
        if sys.platform == 'darwin':
            # wx.TextDataObject puts public.utf16-plain-text which macOS apps
            # can misread as raw bytes. Use public.utf8-plain-text explicitly.
            utf8_obj = wx.CustomDataObject(wx.DataFormat('public.utf8-plain-text'))
            utf8_obj.SetData(desc.encode('utf-8'))
            composite.Add(utf8_obj)
        else:
            composite.Add(wx.TextDataObject(desc))
        if wx.TheClipboard.Open():
            wx.TheClipboard.SetData(composite)
            wx.TheClipboard.Close()
            self.SetStatusText("Image and description copied to clipboard", 0)

    def on_show_all_descriptions(self, event):
        """Show all descriptions across all images"""
        if not self.workspace or not self.workspace.items:
            show_warning(self, "No images in workspace")
            return

        # Count images with descriptions
        described = [item for item in self.workspace.items.values() if item.descriptions]

        if not described:
            show_info(self, "No descriptions found in workspace")
            return

        # Build description summary
        summary_lines = []
        summary_lines.append(f"Descriptions Summary ({len(described)} of {len(self.workspace.items)} images)\n")
        summary_lines.append("=" * 60 + "\n\n")

        for item in described:
            summary_lines.append(f"File: {Path(item.file_path).name}\n")
            for i, desc in enumerate(item.descriptions, 1):
                summary_lines.append(f"  [{i}] {desc.model} ({desc.prompt_style}): {desc.text[:100]}...\n")
            summary_lines.append("\n")

        summary_text = "".join(summary_lines)

        # Show in a text dialog
        dlg = wx.Dialog(self, title="All Descriptions", style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        dlg.SetSize((700, 500))

        sizer = wx.BoxSizer(wx.VERTICAL)

        text_ctrl = wx.TextCtrl(dlg, value=summary_text, name="All descriptions",
                               style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_WORDWRAP)
        sizer.Add(text_ctrl, 1, wx.ALL | wx.EXPAND, 10)

        btn_sizer = wx.StdDialogButtonSizer()
        ok_btn = wx.Button(dlg, wx.ID_OK)
        btn_sizer.AddButton(ok_btn)
        btn_sizer.Realize()
        sizer.Add(btn_sizer, 0, wx.ALL | wx.ALIGN_RIGHT, 10)

        dlg.SetSizer(sizer)
        dlg.Centre()
        dlg.ShowModal()
        dlg.Destroy()

    # View menu handlers
    def on_set_filter(self, filter_type):
        """Set view filter (all, described, undescribed)"""
        self.current_filter = filter_type
        self.refresh_image_list()
        self.SetStatusText(f"Filter: {filter_type}", 1)

    def _matches_search(self, image_item, query_text: str) -> bool:
        """Return True if image_item matches the search query.

        Supports boolean AND/OR with case-insensitive substring matching:
          - Split by ' and ' to get AND-groups (all must match)
          - Split each group by ' or ' to get OR-alternatives (any must match)
        Example: 'purpose and house or garage'
          → must contain 'purpose' AND ('house' OR 'garage')
        """
        q = query_text.strip().lower()
        if not q:
            return True

        # Build searchable text: filename + all description texts
        from pathlib import Path as _Path
        # Chat items use display_name instead of Path(file_path).stem (URI is not a real path)
        if image_item.item_type == "chat":
            stem = (image_item.display_name or image_item.file_path).lower()
        else:
            stem = _Path(image_item.file_path).stem.lower()
        parts = [stem]
        for desc in image_item.descriptions:
            if desc.text:
                parts.append(desc.text.lower())
        haystack = " ".join(parts)

        # AND-groups, then OR within each group
        for and_group in q.split(" and "):
            or_terms = and_group.split(" or ")
            if not any(term.strip() in haystack for term in or_terms):
                return False
        return True

    def on_toggle_search_bar(self, event):
        """Show/hide the search bar above the image list (View > Find Images / Ctrl+F)"""
        if not hasattr(self, 'search_panel'):
            return
        showing = not self.search_panel.IsShown()
        self.search_panel.Show(showing)
        if hasattr(self, 'find_images_item'):
            self.find_images_item.Check(showing)
        if showing:
            self.search_ctrl.SetFocus()
        else:
            # Clear filter and refresh so all items are visible again
            self.search_filter_text = ""
            self.search_ctrl.ChangeValue("")  # ChangeValue doesn't fire EVT_TEXT
            self.refresh_image_list()
        # Reflow the left panel
        if hasattr(self, 'search_panel'):
            self.search_panel.GetParent().Layout()

    def on_search_text_changed(self, event):
        """Live-filter the image list as the user types in the search bar"""
        self.search_filter_text = event.GetString()
        self.refresh_image_list()

    def on_search_key(self, event):
        """Handle Escape in the search bar to dismiss it"""
        if event.GetKeyCode() == wx.WXK_ESCAPE:
            self.on_toggle_search_bar(None)
            return
        event.Skip()

    def on_clear_search(self, event):
        """Clear the search field (EVT_TEXT fires automatically, triggering a refresh)"""
        self.search_ctrl.SetValue("")
        self.search_ctrl.SetFocus()

    def on_toggle_image_previews(self, event):
        """Toggle image preview panel visibility"""
        self.show_image_previews = event.IsChecked()

        if self.show_image_previews:
            if hasattr(self, 'preview_container'):
                self.preview_container.Show()
            self.image_preview_label.Show()
            self.image_preview_panel.Show()
            if self.current_image_item:
                self.update_preview_for_item(self.current_image_item)
            elif self.preview_source_image is not None:
                self._refresh_preview_bitmap()
                self.image_preview_panel.Refresh()
        else:
            if hasattr(self, 'preview_container'):
                self.preview_container.Hide()
            self.image_preview_label.Hide()
            self.image_preview_panel.Hide()

        # Refresh layout
        self.Layout()

    # ========== Tools Menu Handlers ==========

    def on_edit_prompts(self, event):
        """Launch the Prompt Editor dialog"""
        if not PromptEditorDialog:
            show_error(self, "Prompt Editor module not available.\n\nThis may be a build configuration issue.")
            return

        try:
            dialog = PromptEditorDialog(self)
            dialog.ShowModal()
            dialog.Destroy()

            # Reload configuration to pick up any changes made in the dialog
            self.load_config()

            # Refresh cached data after editing
            self.cached_ollama_models = None  # Force reload on next use

        except Exception as e:
            show_error(self, f"Error launching Prompt Editor:\n{e}")

    def on_configure_settings(self, event):
        """Launch the Configure Settings dialog"""
        if not ConfigureDialog:
            show_error(self, "Configure Settings module not available.\n\nThis may be a build configuration issue.")
            return

        try:
            # Ensure we have fresh model list
            if self.cached_ollama_models is None:
                self.refresh_ai_models_silent()

            dialog = ConfigureDialog(self, cached_ollama_models=self.cached_ollama_models)
            dialog.ShowModal()
            dialog.Destroy()

            # Reload configuration to pick up any changes made in the dialog
            self.load_config()

            # Refresh cached settings after editing
            self.cached_ollama_models = None  # Force reload on next use

        except Exception as e:
            logger.error("Error launching Configure Settings", exc_info=True)
            show_error(self, f"Error launching Configure Settings:\n{e}")

    def on_install_ollama(self, event):
        """Help user install Ollama if not already present"""
        import webbrowser

        try:
            # Check if Ollama is available
            from ai_providers import get_available_providers
            providers = get_available_providers()

            if 'ollama' in providers:
                ollama_provider = providers['ollama']
                if ollama_provider.is_available():
                    # Ollama is running
                    msg = (
                        "✓ Ollama is already installed and running!\n\n"
                        "You can pull models using:\n"
                        "  ollama pull llama3.2-vision  (default, recommended)\n"
                        "  ollama pull moondream        (lightweight, CPU-friendly)\n"
                        "  ollama pull llava\n\n"
                        "Or use Process → Refresh AI Models to see what's available."
                    )
                    from shared.wx_common import show_info
                    show_info(self, "Ollama Status", msg)
                    return

            # Ollama not detected - offer installation help
            if sys.platform == 'darwin':
                # macOS
                msg = (
                    "Ollama is not currently installed or running.\n\n"
                    "Installation Options:\n\n"
                    "1. Download from Website (Recommended)\n"
                    "   • Opens browser to ollama.ai/download\n"
                    "   • Download and install manually\n\n"
                    "2. Quick Install via Terminal\n"
                    "   • Copies command to clipboard\n"
                    "   • Paste into Terminal and press Enter\n\n"
                    "Which method would you prefer?"
                )

                dlg = wx.MessageDialog(
                    self,
                    msg,
                    "Install Ollama",
                    wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION
                )
                dlg.SetYesNoCancelLabels("&Download from Website", "&Copy Terminal Command", "Cancel")

                result = dlg.ShowModal()
                dlg.Destroy()

                if result == wx.ID_YES:
                    # Open download page
                    webbrowser.open('https://ollama.ai/download')
                    from shared.wx_common import show_info
                    show_info(self, "Opening Browser",
                             "Opening ollama.ai download page.\n\n"
                             "After installing, run: ollama pull llama3.2-vision")
                elif result == wx.ID_NO:
                    # Copy command to clipboard
                    install_cmd = "curl -fsSL https://ollama.ai/install.sh | sh"
                    if self._copy_text_to_clipboard(install_cmd):
                        from shared.wx_common import show_info
                        show_info(self, "Command Copied",
                                 f"Installation command copied to clipboard:\n\n{install_cmd}\n\n"
                                 "1. Open Terminal\n"
                                 "2. Paste (Cmd+V) and press Enter\n"
                                 "3. After install: ollama pull llama3.2-vision")

            elif sys.platform == 'win32':
                # Windows
                msg = (
                    "Ollama is not currently installed or running.\n\n"
                    "Installation Options:\n\n"
                    "1. Download from Website (Recommended)\n"
                    "   • Opens browser to ollama.ai/download\n"
                    "   • Download and install manually\n\n"
                    "2. Quick Install via Command Prompt\n"
                    "   • Copies winget command to clipboard\n"
                    "   • Paste into Command Prompt\n\n"
                    "Which method would you prefer?"
                )

                dlg = wx.MessageDialog(
                    self,
                    msg,
                    "Install Ollama",
                    wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION
                )
                dlg.SetYesNoCancelLabels("&Download from Website", "&Copy winget Command", "Cancel")

                result = dlg.ShowModal()
                dlg.Destroy()

                if result == wx.ID_YES:
                    # Open download page
                    webbrowser.open('https://ollama.ai/download')
                    from shared.wx_common import show_info
                    show_info(self, "Opening Browser",
                             "Opening ollama.ai download page.\n\n"
                             "After installing, run: ollama pull llama3.2-vision")
                elif result == wx.ID_NO:
                    # Copy command to clipboard
                    install_cmd = "winget install ollama"
                    if self._copy_text_to_clipboard(install_cmd):
                        from shared.wx_common import show_info
                        show_info(self, "Command Copied",
                                 f"Installation command copied to clipboard:\n\n{install_cmd}\n\n"
                                 "1. Open Command Prompt or PowerShell\n"
                                 "2. Paste (Ctrl+V) and press Enter\n"
                                 "3. After install: ollama pull llama3.2-vision")

            else:
                # Linux or other
                from shared.wx_common import show_info
                show_info(self, "Install Ollama",
                         "Please visit https://ollama.ai/download for installation instructions.")
                webbrowser.open('https://ollama.ai/download')

        except Exception as e:
            from shared.wx_common import show_error
            show_error(self, f"Error checking Ollama status:\n{e}")

    def on_install_ffmpeg(self, event):
        """Help user install FFmpeg (ffprobe) for video GPS/metadata extraction"""
        try:
            # Check if ffprobe is already available
            ffprobe_path = shutil.which('ffprobe')
            if ffprobe_path:
                try:
                    result = subprocess.run(
                        ['ffprobe', '-version'],
                        capture_output=True, text=True, timeout=5,
                        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
                    )
                    version_line = result.stdout.split('\n')[0] if result.stdout else 'installed'
                except Exception:
                    version_line = 'installed'

                show_info(self, "FFmpeg Status",
                         f"FFmpeg (ffprobe) is already installed!\n\n"
                         f"Version: {version_line}\n"
                         f"Location: {ffprobe_path}\n\n"
                         "GPS coordinates and timestamps from video files will automatically\n"
                         "be embedded into extracted frames and included in descriptions.")
                return

            # ffprobe not found - offer installation help
            if sys.platform == 'darwin':
                msg = (
                    "FFmpeg is not installed. Without it, video frames will be extracted\n"
                    "but GPS location and date/time will not be embedded.\n\n"
                    "Installation Options:\n\n"
                    "1. Copy 'brew install ffmpeg' to clipboard\n"
                    "   Paste into Terminal and press Enter\n\n"
                    "2. Open ffmpeg.org download page in browser\n\n"
                    "After installing, open a NEW Terminal window for PATH to take effect,\n"
                    "then restart ImageDescriber."
                )
                dlg = wx.MessageDialog(
                    self, msg, "Install FFmpeg",
                    wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION
                )
                dlg.SetYesNoCancelLabels("&Copy brew Command", "&Open Website", "Cancel")
                result = dlg.ShowModal()
                dlg.Destroy()

                if result == wx.ID_YES:
                    install_cmd = "brew install ffmpeg"
                    self._copy_text_to_clipboard(install_cmd)
                    show_info(self, "Command Copied",
                             f"Copied to clipboard:\n\n{install_cmd}\n\n"
                             "1. Open Terminal\n"
                             "2. Paste (Cmd+V) and press Enter\n"
                             "3. Open a NEW Terminal window after install completes\n"
                             "4. Restart ImageDescriber to enable GPS extraction")
                elif result == wx.ID_NO:
                    webbrowser.open('https://ffmpeg.org/download.html')

            elif sys.platform == 'win32':
                msg = (
                    "FFmpeg is not installed. Without it, video frames will be extracted\n"
                    "but GPS location and date/time will not be embedded.\n\n"
                    "Installation Options:\n\n"
                    "1. Copy 'winget install Gyan.FFmpeg' to clipboard\n"
                    "   Paste into Command Prompt or PowerShell and press Enter\n\n"
                    "2. Open gyan.dev download page (pre-built Windows binaries)\n\n"
                    "After installing, open a NEW Command Prompt for PATH to take effect,\n"
                    "then restart ImageDescriber."
                )
                dlg = wx.MessageDialog(
                    self, msg, "Install FFmpeg",
                    wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION
                )
                dlg.SetYesNoCancelLabels("&Copy winget Command", "&Open Download Page", "Cancel")
                result = dlg.ShowModal()
                dlg.Destroy()

                if result == wx.ID_YES:
                    install_cmd = "winget install Gyan.FFmpeg"
                    self._copy_text_to_clipboard(install_cmd)
                    show_info(self, "Command Copied",
                             f"Copied to clipboard:\n\n{install_cmd}\n\n"
                             "1. Open Command Prompt or PowerShell\n"
                             "2. Paste (Ctrl+V) and press Enter\n"
                             "3. Open a NEW Command Prompt after install completes\n"
                             "4. Restart ImageDescriber to enable GPS extraction")
                elif result == wx.ID_NO:
                    webbrowser.open('https://www.gyan.dev/ffmpeg/builds/')

            else:
                show_info(self, "Install FFmpeg",
                         "Please install FFmpeg using your system package manager.\n\n"
                         "Example: sudo apt install ffmpeg\n\n"
                         "After installing, restart ImageDescriber.")

        except Exception as e:
            show_error(self, f"Error checking FFmpeg status:\n{e}")

    def on_export_configuration(self, event):
        """Export all configuration files as backup"""
        try:
            from datetime import datetime
            import shutil

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            default_name = f"idt_config_backup_{timestamp}.zip"

            file_path = save_file_dialog(
                self,
                "Export Configuration",
                wildcard="ZIP files (*.zip)|*.zip",
                default_file=default_name
            )

            if not file_path:
                return

            # Find scripts directory
            scripts_dir = find_scripts_directory()
            if not scripts_dir or not scripts_dir.exists():
                show_error(self, "Could not find scripts directory.")
                return

            # Create ZIP with all config files: the ones in use (the user's saved
            # copy where there is one), not the shipped defaults beside the exe.
            import zipfile
            from idt_core.config_loader import resolve_config
            with zipfile.ZipFile(file_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
                for config_file in ['image_describer_config.json', 'video_frame_extractor_config.json', 'workflow_config.json']:
                    config_path, _source = resolve_config(config_file)
                    if config_path.exists():
                        zipf.write(config_path, config_file)

                # Also include geocode cache if it exists
                geocode_cache = scripts_dir / 'geocode_cache.json'
                if geocode_cache.exists():
                    zipf.write(geocode_cache, 'geocode_cache.json')

            show_info(self, f"Configuration exported successfully to:\n{file_path}")

        except Exception as e:
            show_error(self, f"Error exporting configuration:\n{e}")

    def on_import_configuration(self, event):
        """Import configuration files from backup"""
        try:
            file_path = open_file_dialog(
                self,
                "Import Configuration",
                wildcard="ZIP files (*.zip)|*.zip"
            )

            if not file_path:
                return

            # Confirm before overwriting
            if not ask_yes_no(self, "This will replace your current configuration files.\n\nContinue?", "Import Configuration"):
                return

            # Where to write: never the bundled copy inside the app's -lib folder
            scripts_dir = writable_scripts_directory()
            if not scripts_dir or not scripts_dir.exists():
                show_error(self, "Could not find scripts directory.")
                return

            # Extract ZIP
            import zipfile
            imported_count = 0
            with zipfile.ZipFile(file_path, 'r') as zipf:
                for filename in zipf.namelist():
                    if filename.endswith('.json'):
                        zipf.extract(filename, scripts_dir)
                        imported_count += 1

            if imported_count > 0:
                show_info(self, f"Successfully imported {imported_count} configuration file(s).\n\nRestart ImageDescriber to use the new settings.")
            else:
                show_warning(self, "No configuration files found in the selected archive.")

        except Exception as e:
            show_error(self, f"Error importing configuration:\n{e}")

    # ========== Help Menu Handlers ==========

    def on_user_guide(self, event):
        """Open user guide in web browser"""
        user_guide_url = "https://theideaplace.github.io/Image-Description-Toolkit/user-guide.html"
        try:
            webbrowser.open(user_guide_url)
        except Exception as e:
            show_error(self, f"Could not open user guide:\n{e}")

    def on_ollama_models_info(self, event):
        """Open Ollama models page in web browser"""
        url = "https://ollama.ai/models"
        try:
            webbrowser.open(url)
        except Exception as e:
            show_error(self, f"Could not open Ollama models page:\n{e}")

    def on_openai_usage_info(self, event):
        """Open OpenAI usage dashboard in web browser"""
        url = "https://platform.openai.com/usage"
        try:
            webbrowser.open(url)
        except Exception as e:
            show_error(self, f"Could not open OpenAI usage dashboard:\n{e}")

    def on_claude_usage_info(self, event):
        """Open Claude/Anthropic usage dashboard in web browser"""
        url = "https://console.anthropic.com/settings/cost"
        try:
            webbrowser.open(url)
        except Exception as e:
            show_error(self, f"Could not open Claude usage dashboard:\n{e}")

    def on_mlx_models_info(self, event):
        """Open MLX Community HuggingFace page to browse available MLX vision models"""
        url = "https://huggingface.co/mlx-community?search=vlm"
        try:
            webbrowser.open(url)
        except Exception as e:
            show_error(self, f"Could not open MLX Community page:\n{e}")

    def on_report_issue(self, event):
        """Open GitHub new issue page in web browser"""
        new_issue_url = "https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/new"
        try:
            webbrowser.open(new_issue_url)
        except Exception as e:
            show_error(self, f"Could not open issue page:\n{e}")

    # ------------------------------------------------------------------ #
    #  Update checking (see idt_core/updater.py)                          #
    # ------------------------------------------------------------------ #

    def _get_auto_check_updates(self):
        """Whether the startup check is enabled. Defaults on if config is unreadable."""
        try:
            from idt_core.config import UserConfig
            return UserConfig.load().auto_check_updates
        except Exception:
            return True

    def on_toggle_auto_updates(self, event):
        """Persist the Help menu's 'Automatically Check for Updates' toggle."""
        enabled = self.auto_update_item.IsChecked()
        try:
            from idt_core.config import UserConfig
            cfg = UserConfig.load()
            cfg.auto_check_updates = enabled
            cfg.save()
            logger.info(f"Automatic update checks {'enabled' if enabled else 'disabled'}")
        except Exception as e:
            logger.error(f"Could not save update preference: {e}", exc_info=True)
            show_error(self, f"Could not save that preference:\n{e}")

    def _auto_check_updates(self):
        """Silent startup check. Says nothing at all unless there is an update."""
        # An open or save is running with its progress window (opening a large
        # workspace at startup can take a minute): "Update Available" over it,
        # and Download closing the app mid-open, would be wrong. Try again
        # once it's done (#492 review).
        if self._progress_pump_depth > 0:
            wx.CallLater(2000, self._auto_check_updates)
            return
        try:
            from idt_core import updater
            from idt_core.config import UserConfig

            # Nothing to replace when running from source.
            if not updater.is_frozen():
                return

            cfg = UserConfig.load()
            if not cfg.auto_check_updates:
                return

            # Once a day, not once a launch.
            if cfg.last_update_check:
                try:
                    last = datetime.fromisoformat(cfg.last_update_check)
                    if (datetime.now() - last).total_seconds() < 24 * 3600:
                        return
                except ValueError:
                    # Corrupt or hand-edited timestamp. Treat it as "never
                    # checked" and let the check run; it rewrites the value.
                    pass

            cfg.last_update_check = datetime.now().isoformat(timespec="seconds")
            cfg.save()
        except Exception as e:
            logger.warning(f"Skipping automatic update check: {e}")
            return

        self._start_update_check(silent=True)

    def on_check_for_updates(self, event=None):
        """Help > Check for Updates. Always runs; ignores the throttle and any skip."""
        self._start_update_check(silent=False)

    def _start_update_check(self, silent):
        if getattr(self, "_update_check_running", False):
            return
        self._update_check_running = True
        if not silent:
            self.statusbar.SetStatusText("Checking for updates...", 0)
        threading.Thread(
            target=self._update_check_worker, args=(silent,), daemon=True
        ).start()

    def _update_check_worker(self, silent):
        """Background thread: one HTTP GET, then hand the result back to the UI."""
        info, error = None, None
        try:
            from idt_core import updater
            info = updater.check_for_update()
        except Exception as e:
            error = e
        wx.CallAfter(self._on_update_check_done, silent, info, error)

    def _on_update_check_done(self, silent, info, error):
        """UI thread: report what the check found."""
        self._update_check_running = False
        # The check can return after the window is gone.
        if not self or not self.IsShown():
            return
        if not silent:
            self.statusbar.SetStatusText("", 0)

        if error is not None:
            logger.warning(f"Update check failed: {type(error).__name__}: {error}")
            if not silent:
                # Plain words, not the exception (#416); the detail is logged above.
                # The title says which action failed, not just "Error".
                from idt_core import updater
                show_error(self, updater.describe_check_error(error),
                           title="Check for Updates")
            return

        if info is None:
            logger.info("Update check: already up to date")
            if not silent:
                from idt_core import updater
                running = updater.current_version()
                wx.MessageBox(
                    f"ImageDescriber {running} is up to date." if running
                    else "No newer version was found.",
                    "No Updates", wx.OK | wx.ICON_INFORMATION, self
                )
            return

        # A version the user skipped is only suppressed for the silent check.
        if silent:
            try:
                from idt_core.config import UserConfig
                if UserConfig.load().skipped_update_version == info["version"]:
                    logger.info(f"Update {info['version']} available but skipped by user")
                    return
            except Exception:
                # Unreadable config. Failing open (showing the dialog) is the
                # safe direction: worst case the user skips the version again.
                pass

        logger.info(f"Update available: {info['version']}")
        self._show_update_dialog(info)

    def _show_update_dialog(self, info):
        from idt_core import updater

        can_install = bool(info.get("url")) and updater.is_frozen()

        notes = (info.get("notes") or "").strip()
        if len(notes) > 600:
            notes = notes[:600].rstrip() + "\n..."

        lines = [
            f"Version {info['version']} is available. You have {updater.current_version()}.",
            "",
            "Updating installs both ImageDescriber and the idt command-line tool.",
        ]
        # Built outside the list literal: a string wrapped across lines inside a
        # list reads like a missing comma (and CodeQL flags it as one).
        if can_install and sys.platform == "darwin":
            # Quitting first is not a courtesy: replacing a running copy breaks
            # whatever it opens next, with an unrelated error (11/20/2026). The
            # disk image holds an IDT folder with both apps, so IDT Chat too.
            how = (
                "The disk image will be downloaded to your Downloads folder and "
                "shown in Finder. Quit ImageDescriber and IDT Chat first, then "
                "drag the IDT folder to Applications, replacing the old one. An "
                "app left open while it's replaced can fail with odd errors "
                "until it's reopened."
            )
            lines += ["", how]
        elif can_install:
            how = (
                "ImageDescriber will close and the installer will run. Windows "
                "will ask for administrator permission, because IDT installs to "
                "the root of your system drive."
            )
            lines += ["", how]
        else:
            lines += ["", "The releases page will open in your browser."]
        if notes:
            lines += ["", "What's new:", notes]

        dlg = wx.MessageDialog(
            self, "\n".join(lines), "Update Available",
            wx.YES_NO | wx.CANCEL | wx.ICON_INFORMATION
        )
        dlg.SetYesNoCancelLabels(
            "&Download" if can_install else "&Open Releases Page",
            "&Skip This Version",
            "&Later",
        )
        result = dlg.ShowModal()
        dlg.Destroy()

        if result == wx.ID_NO:
            try:
                from idt_core.config import UserConfig
                cfg = UserConfig.load()
                cfg.skipped_update_version = info["version"]
                cfg.save()
                logger.info(f"User skipped update {info['version']}")
            except Exception as e:
                logger.error(f"Could not record skipped version: {e}", exc_info=True)
            return

        if result != wx.ID_YES:
            return

        if not can_install:
            try:
                webbrowser.open(info.get("page_url") or updater.RELEASES_PAGE)
            except Exception as e:
                show_error(self, f"Could not open the releases page:\n{e}")
            return

        self._download_update(info)

    def _download_update(self, info):
        """Download the installer with a cancellable progress dialog.

        The worker thread deliberately does NOT wx.CallAfter into the dialog.
        wx.ProgressDialog.Update() yields for UI events internally, so a
        CallAfter posted while the main thread sits inside Update() gets
        dispatched *from within it* — and a completion callback that destroys the
        dialog then frees it while its own Update() is still on the C++ stack,
        which segfaults. Instead the worker writes plain counters and a timer on
        the main thread reads them, so Update() and Destroy() can never nest.
        """
        from idt_core import updater

        self._update_dl_cancelled = False
        self._update_dl_done_bytes = 0
        self._update_dl_total_bytes = 0
        self._update_dl_complete = False
        self._update_dl_in_tick = False

        dlg = wx.ProgressDialog(
            "Downloading Update",
            f"Downloading version {info['version']}...",
            maximum=100, parent=self,
            style=wx.PD_APP_MODAL | wx.PD_CAN_ABORT | wx.PD_AUTO_HIDE
        )

        result = {"path": None, "error": None}
        timer = wx.Timer(self)

        def on_progress(done, total):
            # Worker thread: plain int stores, no wx calls.
            self._update_dl_done_bytes = done
            self._update_dl_total_bytes = total

        def worker():
            try:
                result["path"] = updater.download_asset(
                    info["url"],
                    progress=on_progress,
                    should_cancel=lambda: self._update_dl_cancelled,
                    checksums_url=info.get("checksums_url"),
                )
            except Exception as e:
                result["error"] = e
            self._update_dl_complete = True

        def on_tick(event):
            # A timer event can itself be dispatched from inside Update()'s
            # yield; this guard is what keeps Destroy() out of that stack.
            if self._update_dl_in_tick:
                return
            self._update_dl_in_tick = True
            try:
                if self._update_dl_complete:
                    timer.Stop()
                    self.Unbind(wx.EVT_TIMER, handler=on_tick)
                    dlg.Destroy()
                    finish()
                    return

                done = self._update_dl_done_bytes
                total = self._update_dl_total_bytes
                mb = 1024 * 1024
                if total:
                    keep_going, _ = dlg.Update(
                        min(99, int(done * 100 / total)),
                        f"Downloaded {done // mb} MB of {total // mb} MB"
                    )
                else:
                    # An indeterminate bar beats a percentage that lies.
                    keep_going, _ = dlg.Pulse(f"Downloaded {done // mb} MB")
                if not keep_going:
                    self._update_dl_cancelled = True
            finally:
                self._update_dl_in_tick = False

        def finish():
            if result["error"] is not None:
                logger.error(f"Update download failed: {result['error']}")
                show_error(self, f"Couldn't download the update:\n{result['error']}")
                return
            if result["path"] is None:
                logger.info("Update download cancelled")
                return
            path = result["path"]
            logger.info(f"Update downloaded to {path}")

            # Catch the common launch failures (antivirus quarantine, a vanished
            # temp file) while there is still a window to show the error on.
            if not os.path.exists(path):
                show_error(self, "The downloaded installer is no longer on disk. "
                                 "Antivirus software may have removed it.")
                return

            # On Windows the installer replaces the running executables, so the
            # app has to be gone before it starts. Close() runs the unsaved-changes
            # prompt and returns False if the user backs out — in which case the
            # installer must not run at all. Launching it first would leave Setup
            # racing a still-open app while the user decides whether to save.
            if sys.platform != "darwin":
                if not self.Close():
                    logger.info("Update postponed: window close was cancelled")
                    wx.MessageBox(
                        f"Update not installed.\n\nThe installer is saved at:\n{path}\n\n"
                        "Run it any time to finish updating.",
                        "Update Postponed", wx.OK | wx.ICON_INFORMATION, self
                    )
                    return

            try:
                updater.launch_installer(path)
            except Exception as e:
                logger.error(f"Could not launch installer: {e}", exc_info=True)
                # This frame is already closing, so it cannot parent a dialog.
                wx.MessageBox(
                    f"Couldn't start the installer:\n{e}\n\n"
                    f"It is saved at:\n{path}",
                    "Update Failed", wx.OK | wx.ICON_ERROR, None
                )

        self.Bind(wx.EVT_TIMER, on_tick, timer)
        timer.Start(150)
        threading.Thread(target=worker, daemon=True).start()

    def on_about(self, event=None):
        """Show about dialog with version and feature information"""
        try:
            version = get_app_version()
            logging.info(f"About dialog - version retrieved: {version}")

            show_about_dialog(
                self,
                "ImageDescriber",
                version,
                "AI-Powered Image Description GUI\n\n"
                "Features:\n"
                "• Document-based workspace for project management\n"
                "• Individual and batch image processing\n"
                "• AI providers: Ollama, OpenAI, Claude, Claude Code, Codex, Apple Intelligence "
                "(Mac), Windows AI (Windows), and MLX (Mac)\n"
                "• Video frame extraction with nested display\n"
                "• HEIC image conversion support\n"
                "• Integrated viewer mode for browsing workflow results\n"
                "• Integrated prompt editor and configuration manager",
                developers=["Kelly Ford"],
                website="https://github.com/TheIdeaPlace/Image-Description-Toolkit"
            )
        except Exception as e:
            logging.error(f"Error showing About dialog: {e}", exc_info=True)
            show_error(self, f"Could not show About dialog:\n{e}")

    def on_exit(self, event):
        """File > Exit, and Close Window on macOS.

        Routed through Close() rather than straight to on_close. A menu item
        delivers a wx.CommandEvent, and on_close finishes with
        ``event.CanVeto()``, which exists only on wx.CloseEvent -- so
        cancelling the unsaved-changes prompt from the menu raised
        AttributeError inside the handler, silently, the way wx always swallows
        them. Close() posts a real EVT_CLOSE and on_close does the rest.
        """
        self.Close()

    def on_close(self, event):
        """Handle application close"""
        logger.info("Application close requested")

        # CRITICAL FIX: Close batch progress dialog first (it has wx.STAY_ON_TOP)
        # This ensures the unsaved changes dialog won't be hidden behind it
        # Kept so a cancelled close can show this same window again: its
        # Close only hides it, and it still has the run's stage and counts.
        closed_dialog = self.batch_progress_dialog
        if self.batch_progress_dialog:
            logger.info("Closing batch progress dialog before exit")
            try:
                self.batch_progress_dialog.Close()
                self.batch_progress_dialog = None
            except Exception as e:
                logger.warning(f"Failed to close batch progress dialog: {e}")

        # Stop all background workers. Shares the inventory with the
        # "Stop All Processing" menu command; the previous inline version here
        # omitted the directory scan worker, so quitting mid-scan left it running.
        # Marked before it is stopped, so its completion (which can arrive
        # after the extraction run has ended) knows the close stopped it.
        closing_worker = self.batch_worker
        if closing_worker is not None and closing_worker.is_alive():
            # Not one that already finished on its own: its completion, still
            # queued, is a real completion (or halt), not a close's stop.
            closing_worker.stopped_by_close = True
        # Not the download: it carries on if the user stays.
        workers_stopped = self._stop_all_workers(include_download=False)
        if workers_stopped:
            logger.info(f"Stopped workers: {', '.join(workers_stopped)}")
        # A run still extracting frames has no worker to stop; tell its thread.
        # The video in progress is then not recorded and is re-extracted next
        # time; finished videos were checkpointed as each one finished.
        closing_run = self._run_cancel
        if closing_run is not None:
            # Marked on the run itself, so it can't outlive that run.
            closing_run.closing = True
            closing_run.set()
        # Descriptions already finished must reach disk whatever the user
        # answers to "save changes?" below.
        self._flush_checkpoints()

        # Bring window to front and focus before showing dialog
        self.Raise()
        self.SetFocus()

        # Show unsaved changes confirmation
        logger.info("Checking for unsaved changes")
        self._asking_to_close = True
        try:
            confirmed = self.confirm_unsaved_changes()
        finally:
            self._asking_to_close = False
        if self._download_running() and (confirmed or not event.CanVeto()):
            self.download_worker.stop()
        if confirmed:
            logger.info("User confirmed close - cleaning up and destroying window")

            # Clean up empty Untitled bundles before closing
            if self.workspace_file and is_untitled_workspace(Path(self.workspace_file).stem):
                if not self.workspace.items or len(self.workspace.items) == 0:
                    try:
                        bundle = Path(self.workspace_file)
                        if bundle.is_dir():
                            import shutil
                            shutil.rmtree(bundle)
                        logger.info(f"Cleaned up empty Untitled workspace: {bundle.name}")
                    except Exception as e:
                        logger.warning(f"Failed to clean up Untitled workspace: {e}")

            # Videos that finished while "save changes?" was open were
            # recorded then (the dialog runs the event loop); write them too,
            # and any the thread hands back as it ends.
            self._wait_for_extraction(closing_run)
            self._flush_checkpoints()

            # Force destroy the window
            logger.info("Calling Destroy()")
            self._window_closing = True
            self.Destroy()
            logger.info("Destroy() completed")
        else:
            logger.info("User cancelled close")
            if not event.CanVeto():
                # The system is shutting down regardless. Turning the run into
                # a Stop would open a progress window and a save, then destroy
                # the frame under them (#346).
                logger.warning("Event cannot be vetoed but user cancelled - forcing close anyway")
                self._wait_for_extraction(closing_run)
                self._flush_checkpoints()
                self._window_closing = True
                self.Destroy()
                return
            if self._download_running() and closed_dialog and self.batch_progress_dialog is None:
                # The download carried on; the close only hid its window.
                self.batch_progress_dialog = closed_dialog
                closed_dialog.Show()
                closed_dialog.Raise()
                closed_dialog.stats_list.SetFocus()
            # Staying after all: the run cancelled above becomes a normal
            # Stop. A flag left set here silenced every later Stop for the rest
            # of the session.
            if closing_worker is not None:
                closing_worker.stopped_by_close = False
            if closing_run is None and closing_worker is not None \
                    and self.batch_worker is closing_worker:
                # A describe batch with no extraction: the close stopped its
                # worker, so this is a Stop. Without it the worker's completion
                # announced "Batch complete" for a batch that was stopped.
                if closed_dialog and closed_dialog is not self.batch_progress_dialog:
                    closed_dialog.Destroy()
                self._end_close_stopped_batch(closing_worker)
            if closing_run is not None:
                closing_run.closing = False
                run_worker = getattr(closing_run, 'worker', None)
                if getattr(closing_run, 'resume_when_stopped', False):
                    # Yes to "resume?" was waiting for extraction to let go
                    # (#352). Staying after all: keep waiting in that window,
                    # or, if it let go while "save changes?" was open (which
                    # skips the resume while closing), resume now.
                    if self._run_cancel is closing_run:
                        if closed_dialog and self.batch_progress_dialog is None:
                            self.batch_progress_dialog = closed_dialog
                            closed_dialog.Show()
                            closed_dialog.Raise()
                            closed_dialog.stats_list.SetFocus()
                    else:
                        if closed_dialog and closed_dialog is not self.batch_progress_dialog:
                            closed_dialog.Destroy()
                        self._resume_when_extraction_stopped()
                    event.Veto()
                    return
                if getattr(closing_run, 'describing', False):
                    # Describing alongside extraction (#344): the close
                    # stopped its worker, which may still be on its last
                    # image. That is a Stop of a describing batch: the
                    # stopping worker stays tracked (no second run can start
                    # and describe the same image), and the message says
                    # descriptions were kept, not "before describing".
                    # While extraction still winds down, the batch's own
                    # window comes back to say "Stopping" (only the status
                    # bar said so, for as long as a video took to let go);
                    # otherwise it has nothing left to show (#352).
                    if (closed_dialog and self.batch_progress_dialog is None
                            and self._run_cancel is closing_run):
                        self.batch_progress_dialog = closed_dialog
                    if run_worker is not None and self.batch_worker is run_worker:
                        self._end_close_stopped_batch(run_worker)
                    elif not getattr(closing_run, 'announced', False):
                        # Its completion was never handled; nothing else
                        # will say the batch stopped.
                        closing_run.announced = True
                        self._reset_stopped_run_state()
                        self._flush_checkpoints()
                        self._save_bundle_with_progress()
                        self._announce_stopped_before_describing(described=True)
                    if closed_dialog and closed_dialog is not self.batch_progress_dialog:
                        closed_dialog.Destroy()
                    event.Veto()
                    return
                if self._run_cancel is closing_run:
                    # Still winding down: a full Stop, in the batch's own
                    # window (the close only hid it), so it keeps its stage
                    # row; it saves and announces when it ends.
                    if closed_dialog and self.batch_progress_dialog is None:
                        self.batch_progress_dialog = closed_dialog
                    self._ensure_progress_dialog({}, 0)
                    self._stop_preparing_run()
                else:
                    # Ended silently while "save changes?" was open, skipping
                    # its save as a closing run does. Reset what a Stop resets
                    # (else reopening offered to resume a batch the user was
                    # told had stopped), save that, then say so.
                    self._reset_stopped_run_state()
                    self._flush_checkpoints()
                    self._save_bundle_with_progress()
                    self._announce_stopped_before_describing()
                    # The batch's window, hidden by the close, has nothing
                    # left to show; it lived on hidden until the app quit.
                    if closed_dialog and closed_dialog is not self.batch_progress_dialog:
                        closed_dialog.Destroy()
            event.Veto()

    def on_save(self, event):
        """Wrapper for ModifiedStateMixin: True if the workspace was saved."""
        return self.on_save_workspace(event)


def main():
    """Main application entry point"""
    import argparse

    # Parse command-line arguments
    parser = argparse.ArgumentParser(description="Image Describer Tool")
    parser.add_argument('path', nargs='?', help="Directory or workspace to load")
    parser.add_argument('--viewer', action='store_true', help="Start in viewer mode")
    # --showgui hand-off from the CLI: open on the directory and begin the batch
    # immediately with these options, as if the user had clicked "Describe All".
    parser.add_argument('--autostart', action='store_true',
                        help="Immediately start describing the loaded directory (used by 'idt describe --showgui')")
    parser.add_argument('--provider', help="AI provider for --autostart")
    parser.add_argument('--model', help="Model name for --autostart")
    parser.add_argument('--prompt', help="Prompt name for --autostart")
    parser.add_argument('--geocode', action='store_true', default=None,
                        help="Enable GPS geocoding for --autostart")
    parser.add_argument('--no-geocode', dest='geocode', action='store_false',
                        help="Turn GPS geocoding off for --autostart (neither: the "
                             "Processing Options setting)")
    parser.add_argument('--copy-originals', dest='copy_originals', action='store_true', default=None,
                        help="Copy originals into the workspace for --autostart")
    parser.add_argument('--no-copy-originals', dest='copy_originals', action='store_false',
                        help="Reference originals in place for --autostart")
    parser.add_argument('--debug', action='store_true',
                       help='Enable verbose debug logging to file')
    parser.add_argument('--debug-file',
                       default=str(Path.home() / 'imagedescriber_verbose_debug.log'),
                       help='Debug output file location (default: %(default)s)')
    args = parser.parse_args()

    # Check for debug mode via command-line flag OR environment variable
    debug_mode = args.debug or os.environ.get('IDT_DEBUG', '').lower() in ('1', 'true', 'yes')

    # Determine log file location - platform-specific for frozen, CWD for dev
    if getattr(sys, 'frozen', False):
        # Frozen executable - platform-specific locations
        if sys.platform == 'darwin':
            # macOS: Use standard ~/Library/Logs/AppName/ location
            log_dir = Path.home() / 'Library' / 'Logs' / 'ImageDescriber'
            log_dir.mkdir(parents=True, exist_ok=True)
            log_file = log_dir / 'ImageDescriber.log'
            if debug_mode:
                log_file = log_dir / 'ImageDescriber_debug.log'
        else:
            # Windows: Put log next to the .exe (standard Windows practice)
            exe_dir = Path(sys.executable).parent
            log_file = exe_dir / 'ImageDescriber.log'
            if debug_mode:
                log_file = exe_dir / Path(args.debug_file).name
    else:
        # Development mode - use current working directory explicitly
        log_file = Path.cwd() / 'ImageDescriber.log'
        if debug_mode:
            log_file = Path.cwd() / Path(args.debug_file).name

    # Configure logging
    log_level = logging.DEBUG if debug_mode else logging.INFO

    if debug_mode:
        log_format = '%(levelname)s - %(message)s - (%(name)s:%(lineno)d) - (%(asctime)s)'
    else:
        log_format = '%(asctime)s - %(levelname)s - %(message)s'

    try:
        logging.basicConfig(
            level=log_level,
            format=log_format,
            handlers=[
                logging.FileHandler(str(log_file), mode='a', encoding='utf-8'),
                logging.StreamHandler(sys.stderr)
            ],
            force=True
        )
    except Exception as e:
        # If logging setup fails, at least print to stderr
        print(f"ERROR: Failed to configure logging to {log_file}: {e}", file=sys.stderr)

    logger = logging.getLogger(__name__)
    logger.info("="*60)
    logger.info(f"ImageDescriber Starting - {'DEBUG MODE' if debug_mode else 'NORMAL MODE'}")
    logger.info(f"Log file: {log_file}")
    logger.info(f"Version: {get_app_version() if get_app_version else 'unknown'}")
    logger.info(f"Python: {sys.version}")
    logger.info(f"wxPython: {wx.version()}")
    logger.info(f"Frozen mode: {getattr(sys, 'frozen', False)}")
    logger.info("="*60)

    # Log standardized build banner at startup
    if log_build_banner:
        try:
            log_build_banner()
        except Exception:
            pass

    # Installing a new version over this one while it is open breaks whatever
    # is opened next, with a misleading error (Settings said "Operation not
    # permitted" for a settings file that was fine, 11/20/2026). Record the
    # executable now so error boxes can say "quit and reopen" instead.
    try:
        from shared.wx_common import watch_for_replacement
        watch_for_replacement()
    except Exception as e:
        logger.warning(f"Couldn't watch for the app being replaced: {e!r}")

    app = wx.App()

    # Name every dialog's controls for VoiceOver as it is shown. Installed once
    # here rather than at the end of each dialog's __init__: there are nineteen
    # of them, the call has to land after the controls exist and before the
    # dialog appears, and the twentieth dialog somebody adds would not have it.
    install_dialog_naming(wx)

    frame = ImageDescriberFrame()

    if args.viewer:
        if args.path:
            # If path provided, switch to viewer mode with that path
            # We need to defer this slightly to ensure UI is ready
            wx.CallAfter(lambda: frame.switch_mode('viewer', Path(args.path)))
        else:
            # Just switch to viewer mode
            wx.CallAfter(lambda: frame.switch_mode('viewer'))
    elif args.path:
        # Load directory or workspace normally
        # Resolved, as the CLI and ImageWorkspace.add_directory store it: a relative or
        # mapped path otherwise matched no saved workspace and scanned under other keys.
        path = Path(args.path).resolve()
        # A .idtw workspace is a folder too: check for it first, or it was loaded
        # as a folder of pictures (only the old .idt file name was recognised;
        # real-service check of the installed build, 11/16/2026).
        from idt_core.workspace import Workspace
        is_workspace = path.suffix.lower() == '.idt' or Workspace.is_bundle(path)
        # `idt describe --showgui` on a folder that already has a workspace resumes it, as
        # plain `idt describe` does: open it, then (if it references its pictures in place)
        # add the folder again, which picks up only new pictures. The batch then describes
        # only what's undescribed. Without this the automatic save would make "Trip (2)"
        # and describe everything again.
        resume = None
        if args.autostart and path.is_dir() and not is_workspace:
            try:
                resume = existing_bundle_for_source(get_default_workspaces_root(), path)
            except Exception:                                       # noqa: BLE001
                resume = None
        if is_workspace:
            wx.CallAfter(lambda: frame.load_workspace(path))
        elif args.autostart and path.is_dir():
            # One CallAfter for the whole start-up, so its steps run in order.
            wx.CallAfter(lambda: frame.open_and_autostart(
                path, resume,
                provider=args.provider,
                model=args.model,
                prompt=args.prompt,
                geocode=args.geocode,
                copy_originals=args.copy_originals,
            ))
        elif path.is_dir():
            wx.CallAfter(lambda: frame.load_directory(path))

    frame.Show()
    app.MainLoop()



if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import traceback
        error_msg = f"CRITICAL ERROR: {e}\n\n{traceback.format_exc()}"
        print(error_msg, file=sys.stderr)

        crash_log_path = "crash_log.txt"
        try:
            with open(crash_log_path, "w", encoding="utf-8") as f:
                f.write(error_msg)
            print(f"Error logged to {crash_log_path}")
        except Exception:
            print("Could not write crash log")

        # Show error dialog for GUI mode (don't use input() - breaks windowed executables)
        try:
            import wx
            app = wx.App()
            wx.MessageBox(
                f"Application crashed. Error logged to {crash_log_path}\n\n{str(e)}",
                "Critical Error",
                wx.OK | wx.ICON_ERROR
            )
        except Exception:
            pass  # If wx fails too, just exit
