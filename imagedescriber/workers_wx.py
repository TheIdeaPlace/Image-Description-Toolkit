#!/usr/bin/env python3
"""
workers_wx.py - Worker threads for ImageDescriber (wxPython)

Thread-safe worker classes for AI processing, batch operations, and workflow management.
Uses wx.lib.newevent for thread-to-GUI communication.
"""

import re
import sys
import threading
import time
import json
import tempfile
import logging
import traceback
from pathlib import Path
from typing import Optional, Dict, Any
from datetime import datetime

# Logger instance - configuration is done in imagedescriber_wx.py main()
# Use --debug flag to enable verbose file logging
logger = logging.getLogger(__name__)

import wx
import wx.lib.newevent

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

try:
    from idt_core.config_loader import load_json_config
except ImportError:
    load_json_config = None

try:
    from idt_core.config import DEFAULT_OLLAMA_MODEL
except ImportError:
    DEFAULT_OLLAMA_MODEL = "minicpm-v4.6"

try:
    from idt_core.downloader import WebImageDownloader
except ImportError:
    WebImageDownloader = None

# Import AI providers
try:
    from .ai_providers import get_available_providers, get_all_providers
except ImportError:
    try:
        from ai_providers import get_available_providers, get_all_providers
    except ImportError:
        get_available_providers = None
        get_all_providers = None

# is_provider_error must NOT silently fall back to None: if it did, a failed
# import would restore the old behaviour of storing API errors as descriptions,
# which is precisely the bug this guards (issue #230). Fail loudly instead.
try:
    from ai_providers import (                                         # frozen mode
        is_provider_error, ErrorKind, provider_uses_prompt, windows_ai_kind,
    )
except ImportError:
    from imagedescriber.ai_providers import (                          # dev mode
        is_provider_error, ErrorKind, provider_uses_prompt, windows_ai_kind,
    )


def _prompt_for(provider: str, prompt_style: str, custom_prompt: str):
    """The prompt a run records: "none" and no text for a provider that takes no prompt
    (Windows AI), so a description never claims a prompt style its model never saw."""
    if provider and not provider_uses_prompt(provider):
        return "none", ""
    return prompt_style, custom_prompt


def _model_for(provider: str, model: str) -> str:
    """The model a run records: for Windows AI, the kind that will actually run (a model name
    from another provider, from the settings, runs as the default kind)."""
    if (provider or "").lower() == "windows-ai":
        return windows_ai_kind(model)
    return model


def _windows_ai_needs_preparing() -> bool:
    """True when Windows AI's model isn't ready yet, so the first picture will wait for it."""
    try:
        from idt_core.providers.windows_ai import readiness

        return readiness().get("state") != "Ready"
    except Exception:                                       # noqa: BLE001
        return False   # the describe itself reports what's wrong

#: Failure kinds that every remaining image in a batch would hit too: the
#: provider is signed out, refused the credentials, or is not set up. A batch
#: stops on the first one instead of failing thousands of images one by one
#: (an expired Claude Code sign-in failed 533 images in 17 minutes).
RUN_FATAL_KINDS = frozenset({ErrorKind.AUTH, ErrorKind.UNAVAILABLE})

#: SAME_FAILURE_STREAK: consecutive images failing with the identical error that
#: also halt a batch, for failures that carry no run-fatal kind (a used-up Claude
#: Code plan, Ollama not running). REFUSAL_STREAK: consecutive images the provider
#: declined (#352). Shared with the command line's runs, so the two can't drift.
from idt_core.pipeline import (  # noqa: E402
    REFUSAL_STREAK, SAME_FAILURE_STREAK, FailureStreak, describe_with_refusal_fallback,
    frame_video,
    is_per_image_failure as _is_per_image_failure,
    metadata_preamble,
    normalise_failure_text as _normalise_failure_text,
)
from idt_core.providers.registry import display_name as _display_provider  # noqa: E402
from idt_core.providers.catalog import model_display_name as _display_model  # noqa: E402
# Writes video frames; cv2.imwrite fails silently on non-ASCII paths on Windows.
from idt_core.video import FrameWriteError, write_frame  # noqa: E402


_TIMESTAMP_TAIL = re.compile(r"\s*-\s*\(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(,\d+)?\)\s*$")


def _failure_signature(exc: BaseException):
    """What makes two failures "the same", for the identical-failure halt.

    The formatted message ends in a timestamp (format_provider_error), so two
    identical failures never matched and the rule never fired. Prefer the
    provider's raw text with kind and status; otherwise strip the timestamp
    and object addresses (some transport errors embed one).
    """
    seen = set()
    probe = exc
    while probe is not None and id(probe) not in seen:
        seen.add(id(probe))
        raw = getattr(probe, "raw_message", None)
        if isinstance(raw, str):
            return (getattr(probe, "kind", None), getattr(probe, "status_code", None),
                    _normalise_failure_text(raw))
        probe = probe.__cause__ or probe.__context__
    text = _TIMESTAMP_TAIL.sub("", str(exc))
    return (_provider_error_kind(exc), None, _normalise_failure_text(text))


def _provider_error_kind(exc: BaseException):
    """The ErrorKind carried by `exc` or anything it was raised from, else None."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        kind = getattr(exc, "kind", None)
        if isinstance(kind, str):
            return kind
        exc = exc.__cause__ or exc.__context__
    return None

try:
    from idt_core.metadata import MetadataExtractor, NominatimGeocoder
except ImportError:
    MetadataExtractor = None
    NominatimGeocoder = None

_IDTCoreMetadataExtractor = MetadataExtractor
_IDTCoreNominatimGeocoder = NominatimGeocoder

try:
    from idt_core.video import VideoMetadataExtractor, ExifEmbedder
except ImportError:
    VideoMetadataExtractor = None
    ExifEmbedder = None

# Create custom event types for thread communication
ProgressUpdateEvent, EVT_PROGRESS_UPDATE = wx.lib.newevent.NewEvent()
ProcessingCompleteEvent, EVT_PROCESSING_COMPLETE = wx.lib.newevent.NewEvent()
ProcessingFailedEvent, EVT_PROCESSING_FAILED = wx.lib.newevent.NewEvent()
WorkflowCompleteEvent, EVT_WORKFLOW_COMPLETE = wx.lib.newevent.NewEvent()
WorkflowFailedEvent, EVT_WORKFLOW_FAILED = wx.lib.newevent.NewEvent()
ConversionCompleteEvent, EVT_CONVERSION_COMPLETE = wx.lib.newevent.NewEvent()
ConversionFailedEvent, EVT_CONVERSION_FAILED = wx.lib.newevent.NewEvent()

# Chat event types were removed with ChatProcessingWorker. Chat now delivers
# idt_core.chat events straight to the window via shared/chat_worker_wx.py,
# which needs no wx event registration.

# Directory scanning event types (for async file loading)
FilesDiscoveredEvent, EVT_FILES_DISCOVERED = wx.lib.newevent.NewEvent()
ScanProgressEvent, EVT_SCAN_PROGRESS = wx.lib.newevent.NewEvent()
ScanCompleteEvent, EVT_SCAN_COMPLETE = wx.lib.newevent.NewEvent()
ScanFailedEvent, EVT_SCAN_FAILED = wx.lib.newevent.NewEvent()

# Workspace save event types
WorkspaceSaveCompleteEvent, EVT_WORKSPACE_SAVE_COMPLETE = wx.lib.newevent.NewEvent()
WorkspaceSaveFailedEvent, EVT_WORKSPACE_SAVE_FAILED = wx.lib.newevent.NewEvent()

# Folder rescan event types (for Refresh Folder from Disk feature)
RescanCompleteEvent, EVT_RESCAN_COMPLETE = wx.lib.newevent.NewEvent()
RescanFailedEvent, EVT_RESCAN_FAILED = wx.lib.newevent.NewEvent()


class ProviderCallFailed(Exception):
    """A provider reported a failure instead of describing the image."""


def raise_if_provider_error(description, provider: str, model: str) -> str:
    """Return the description, or raise when the provider actually failed.

    Providers signal failure by RETURNING a string. The batch worker used to
    test only `if description and description.strip()`, and an error string is
    perfectly non-empty -- so "Rate limit exceeded (status code: 429) - (...)"
    was accepted as the description, appended with a location byline and token
    counts, and posted as ProcessingCompleteEventData with result_ok = True.

    The user's workspace then contained an API error where a description should
    be, counted among the "X of Y images described" and exported to HTML, with
    no failure event and nothing in the log to notice (issue #230).

    Kept as a module-level function, not a method, so it is testable without
    constructing a worker or a wx.App -- wx swallows exceptions raised inside
    event handlers, which is exactly how this class of bug stays invisible.
    """
    if is_provider_error(description):
        raise ProviderCallFailed(
            f"{provider}/{model} did not return a description: {description}")
    return description


# Custom event classes that properly store attributes
class ProcessingCompleteEventData(ProcessingCompleteEvent):
    """Event data for processing completion

    batch: the BatchProcessingWorker this image belongs to, or None (a single
        image, a follow-up, a rename). Its embed_after_process decides whether
        the description is embedded, so the choice belongs to that batch.
    """
    def __init__(self, file_path, description, provider, model, prompt_style, custom_prompt,
                 metadata=None, batch=None):
        ProcessingCompleteEvent.__init__(self)
        self.batch = batch
        self.file_path = file_path
        self.description = description
        self.provider = provider
        self.model = model
        self.prompt_style = prompt_style
        self.custom_prompt = custom_prompt
        self.metadata = metadata or {}


class ProcessingFailedEventData(ProcessingFailedEvent):
    """Event data for processing failure

    kind: the provider ErrorKind when known. A run-fatal kind ends a batch,
        whose own message explains it, so the per-image error box is skipped.
    """
    def __init__(self, file_path, error, kind=None, batch=None):
        ProcessingFailedEvent.__init__(self)
        self.file_path = file_path
        self.error = error
        self.kind = kind
        self.run_fatal = kind in RUN_FATAL_KINDS
        self.batch = batch   # the BatchProcessingWorker, or None


class ProgressUpdateEventData(ProgressUpdateEvent):
    """Event data for progress updates"""
    def __init__(self, file_path, message, current=0, total=0):
        ProgressUpdateEvent.__init__(self)
        self.file_path = file_path
        self.message = message
        self.current = current
        self.total = total


class WorkflowCompleteEventData(WorkflowCompleteEvent):
    """Event data for workflow completion

    worker: the BatchProcessingWorker that finished, so the window can tell a
        stopped batch's late completion from the current batch's.
    halted: set when the batch stopped itself on a failure every remaining
        image would hit (see RUN_FATAL_KINDS); the provider's message.
    halted_files: the images that failed that way (one for a run-fatal kind,
        the whole streak for repeated identical failures). They were not
        really tried, so they go back in the resume queue.
    halted_refusals: halted because the provider declined REFUSAL_STREAK images
        in a row. Those were really tried and declined, and would be declined
        again with the same prompt, so they stay failed (halted_files is
        empty) and a resume carries on from the next image.
    """
    def __init__(self, input_dir, output_dir, worker=None, halted=None,
                 halted_files=None, halted_streak=False, halted_refusals=False):
        WorkflowCompleteEvent.__init__(self)
        self.input_dir = input_dir
        self.output_dir = output_dir
        self.worker = worker
        self.halted = halted
        self.halted_files = list(halted_files or [])
        self.halted_streak = halted_streak   # halted on identical failures
        self.halted_refusals = halted_refusals


class WorkflowFailedEventData(WorkflowFailedEvent):
    """Event data for workflow failure"""
    def __init__(self, error, worker=None):
        WorkflowFailedEvent.__init__(self)
        self.error = error
        self.worker = worker   # the BatchProcessingWorker that crashed, if one


class FilesDiscoveredEventData(FilesDiscoveredEvent):
    """Event data for file discovery during directory scan"""
    def __init__(self, files, batch_number, total_batches, scan_root=None):
        FilesDiscoveredEvent.__init__(self)
        self.files = files  # List of Path objects
        self.batch_number = batch_number  # Current batch number
        self.total_batches = total_batches  # Total batches (may be estimate)
        self.scan_root = scan_root  # Path: root directory of this scan (for subfolder computation)


class ScanProgressEventData(ScanProgressEvent):
    """Event data for scan progress updates"""
    def __init__(self, message, files_found):
        ScanProgressEvent.__init__(self)
        self.message = message
        self.files_found = files_found


class ScanCompleteEventData(ScanCompleteEvent):
    """Event data for scan completion"""
    def __init__(self, total_files, elapsed_time):
        ScanCompleteEvent.__init__(self)
        self.total_files = total_files
        self.elapsed_time = elapsed_time


class ScanFailedEventData(ScanFailedEvent):
    """Event data for scan failure"""
    def __init__(self, error):
        ScanFailedEvent.__init__(self)
        self.error = error


class ProcessingWorker(threading.Thread):
    """Worker thread for AI processing of a single image
    
    Processes one image with the specified AI provider and model,
    emitting progress updates and results via wxPython events.
    
    Events:
        ProgressUpdateEvent: Progress messages during processing
        ProcessingCompleteEvent: Success with description
        ProcessingFailedEvent: Error during processing
    """
    
    def __init__(self, parent_window, file_path: str, provider: str, model: str,
                 prompt_style: str, custom_prompt: str = "",
                 prompt_config_path: Optional[str] = None,
                 api_key: Optional[str] = None,
                 geocode: bool = False,
                 batch=None):
        """Initialize worker

        Args:
            parent_window: wxWindow to receive events
            file_path: Path to image file
            provider: AI provider name (ollama, openai, claude, etc.)
            model: Model name (gpt-4o, claude-sonnet-4, etc.)
            prompt_style: Prompt style name (narrative, detailed, etc.)
            custom_prompt: Custom prompt text (overrides prompt_style)
            prompt_config_path: Optional path to prompt config file
            api_key: Optional API key for cloud providers
            geocode: Whether to reverse-geocode GPS coordinates (requires internet)
        """
        super().__init__(daemon=True)
        self.parent_window = parent_window
        self.file_path = file_path
        self.provider = provider
        self.model = _model_for(provider, model)
        self.prompt_style, self.custom_prompt = _prompt_for(provider, prompt_style, custom_prompt)
        self.api_key = api_key
        self.geocode = geocode
        
        try:
            self._prompt_config_path = Path(prompt_config_path) if prompt_config_path else None
        except Exception:
            self._prompt_config_path = None

        # Result attributes read by BatchProcessingWorker after join()
        self.result_ok = False
        self.result_input_tokens = 0
        self.result_output_tokens = 0
        self.result_thinking_chars = 0
        self.result_truncated = False
        self.result_error = None
        self.result_kind = None   # ErrorKind of a provider failure, if known
        self.result_signature = None   # see _failure_signature
        self.result_per_image = False   # see _is_per_image_failure
        # The prompt style that wrote the description when the chosen one was
        # refused for this image, else None (see describe_with_refusal_fallback).
        self.result_fallback_style = None
        # The BatchProcessingWorker this image belongs to, or None. Carried on
        # the failure event so the window can tell batch images from a single
        # image, a follow-up question or a rename, and from a batch that has
        # already been stopped or replaced.
        self.batch = batch

    def run(self):
        """Execute processing in background thread"""
        try:
            # Load prompt configuration
            config = self._load_prompt_config()
            
            # Get the actual prompt text
            if self.custom_prompt:
                prompt_text = self.custom_prompt
            else:
                # Check for both prompt_variations and prompts
                prompt_data = config.get("prompt_variations", config.get("prompts", {}))
                if self.prompt_style in prompt_data:
                    if isinstance(prompt_data[self.prompt_style], dict):
                        prompt_text = prompt_data[self.prompt_style].get("text", "Describe this image.")
                    else:
                        prompt_text = prompt_data[self.prompt_style]
                else:
                    prompt_text = "Describe this image."
            
            # Emit progress
            if self.provider == 'windows-ai' and _windows_ai_needs_preparing():
                self._post_progress("Getting Windows AI's model ready. The first time, "
                                    "this can take a few minutes.")
            else:
                self._post_progress(f"Processing with {_display_provider(self.provider)}, "
                                    f"{_display_model(self.provider, self.model)}...")

            # Extract metadata from image
            metadata = self._extract_metadata(self.file_path)

            # Inject EXIF context into the prompt before the AI call so the model
            # knows when/where/with-what the photo was taken.  Uses idt_core's
            # MetadataExtractor which returns a clean ImageMetadata with
            # prompt_context() → "Munich, Germany" (the place only).
            # Falls back gracefully when idt_core is unavailable (frozen builds
            # that haven't been updated yet).
            base_prompt = prompt_text
            prompt_text, exif_context_str = self._inject_exif_context(prompt_text)

            # Track processing time
            import time
            start_time = time.time()

            # Process the image with selected provider (passing API key)
            # Returns tuple: (description, provider_instance). A refusal of
            # this one image (Apple's guardrails) is retried with another
            # prompt style, and the description records the style that wrote it.
            def _prompt_for(style):
                value = prompt_data.get(style) if not self.custom_prompt else None
                return value.get("text") if isinstance(value, dict) else value

            # The metadata lines _inject_exif_context put before the prompt,
            # so a fallback prompt gets exactly the same ones.
            preamble = prompt_text[:len(prompt_text) - len(base_prompt)]
            prompt_data = config.get("prompt_variations", config.get("prompts", {}))
            (description, provider_obj), used_style, _ = describe_with_refusal_fallback(
                lambda p: self._process_with_ai(self.file_path, p, api_key=self.api_key),
                "custom" if self.custom_prompt else self.prompt_style,
                base_prompt, preamble, _prompt_for,
            )
            if not self.custom_prompt and used_style != self.prompt_style:
                self.result_fallback_style = used_style
                metadata['prompt_fallback_from'] = self.prompt_style

            # Calculate processing duration
            processing_duration = time.time() - start_time
            metadata['processing_time_seconds'] = round(processing_duration, 2)
            # Whether this run geocoded, so a later `idt describe` or --showgui carries
            # the setting on with the model (4.9.2 testing: its photos lost the place name).
            metadata['geocode'] = bool(self.geocode)
            if exif_context_str:
                metadata['prompt_context'] = exif_context_str
            
            # Extract diagnostic info from provider (for debugging empty responses - Issue #91)
            if hasattr(provider_obj, 'last_usage') and provider_obj.last_usage:
                usage = provider_obj.last_usage
                if 'finish_reason' in usage:
                    metadata['finish_reason'] = usage['finish_reason']
                if 'completion_tokens' in usage:
                    metadata['completion_tokens'] = usage['completion_tokens']
                if 'response_id' in usage:
                    metadata['response_id'] = usage['response_id']
                # Store full token counts for batch token-usage stats in the progress dialog
                if 'total_tokens' in usage:
                    metadata['input_tokens'] = usage.get('prompt_tokens', 0)
                    metadata['output_tokens'] = usage.get('completion_tokens', 0)
                    metadata['total_tokens'] = usage.get('total_tokens', 0)
                # Hidden reasoning a thinking model spent on this image (#392)
                if usage.get('thinking_chars'):
                    metadata['thinking_chars'] = usage['thinking_chars']

            # Add location byline if geocoding data is available
            description = self._add_location_byline(description, metadata)
            
            # Add token usage info if available (for paid APIs), including processing time
            description = self._add_token_usage_info(description, provider_obj, processing_duration)
            
            # Emit success
            evt = ProcessingCompleteEventData(
                file_path=self.file_path,
                description=description,
                provider=self.provider,
                model=self.model,
                prompt_style=self.result_fallback_style or self.prompt_style,
                custom_prompt=self.custom_prompt,
                metadata=metadata,
                batch=self.batch,
            )
            wx.PostEvent(self.parent_window, evt)
            self.result_ok = True
            self.result_input_tokens = metadata.get('input_tokens', 0)
            self.result_output_tokens = metadata.get('output_tokens', 0)
            self.result_thinking_chars = metadata.get('thinking_chars', 0)
            self.result_truncated = metadata.get('finish_reason') == 'length'

        except Exception as e:
            # Emit failure
            self.result_error = str(e)
            self.result_kind = _provider_error_kind(e)
            self.result_signature = _failure_signature(e)
            self.result_per_image = _is_per_image_failure(e)
            evt = ProcessingFailedEventData(file_path=self.file_path, error=str(e),
                                            kind=self.result_kind, batch=self.batch)
            wx.PostEvent(self.parent_window, evt)
    
    def _post_progress(self, message: str):
        """Post progress update to parent window"""
        evt = ProgressUpdateEventData(file_path=self.file_path, message=message)
        wx.PostEvent(self.parent_window, evt)
    
    def _load_prompt_config(self) -> dict:
        """Load prompt configuration
        
        Resolution order:
        1) The path the main window resolved (prompt_config_path), read through
           config_loader so a user copy gets the shipped defaults filled in
        2) config_loader's own order: the user's settings, then the shipped defaults
        3) Only if config_loader can't be imported: the files beside the exe or repo
        """
        try:
            # Use explicit override if available
            if self._prompt_config_path and self._prompt_config_path.exists():
                if load_json_config:
                    cfg, _, _ = load_json_config('image_describer_config.json',
                                                 explicit=str(self._prompt_config_path))
                else:
                    with open(self._prompt_config_path, 'r', encoding='utf-8') as f:
                        cfg = json.load(f)
                return self._normalize_prompt_config(cfg)

            # Try to find the config file
            config = None
            
            if load_json_config:
                # Use shared config_loader for frozen mode compatibility
                try:
                    config, _, _ = load_json_config('image_describer_config.json')
                except Exception:
                    config = None
            else:
                # Fallback: try to load directly from disk
                try:
                    config_path = None
                    
                    if getattr(sys, 'frozen', False):
                        # Running as executable - check external first
                        exe_dir = Path(sys.executable).parent
                        external_path = exe_dir.parent / "scripts" / "image_describer_config.json"
                        if external_path.exists():
                            config_path = external_path
                        else:
                            # Fall back to bundled config
                            config_path = Path(sys._MEIPASS) / "scripts" / "image_describer_config.json"
                    else:
                        # Running from source
                        config_path = Path(__file__).parent.parent / "scripts" / "image_describer_config.json"
                    
                    if config_path and config_path.exists():
                        with open(config_path, 'r', encoding='utf-8') as f:
                            config = json.load(f)
                except Exception:
                    config = None
            
            if config:
                return self._normalize_prompt_config(config)
        except Exception:
            pass
        
        # Return default config
        return {
            "prompts": {
                "detailed": {"text": "Provide a detailed description of this image."},
                "brief": {"text": "Briefly describe this image."},
                "creative": {"text": "Describe this image in a creative, engaging way."}
            }
        }
    
    def _normalize_prompt_config(self, config: dict) -> dict:
        """Normalize config to expose 'prompts' mapping"""
        try:
            if "prompt_variations" in config:
                prompts = {}
                for key, value in config["prompt_variations"].items():
                    if isinstance(value, dict):
                        prompts[key] = {"text": value.get("text", "Describe this image.")}
                    else:
                        prompts[key] = {"text": value}
                config = {**config, "prompts": prompts}
        except Exception:
            pass
        return config
    
    # Class-level provider cache for single-image mode (reduces initialization overhead)
    _provider_cache = {}
    _cache_lock = None  # Will be initialized on first use
    
    def _process_with_ai(self, image_path: str, prompt: str, api_key: Optional[str] = None) -> tuple:
        """Process image with selected AI provider
        
        Args:
            image_path: Path to image file
            prompt: Prompt text
            api_key: Optional API key for cloud providers (overrides provider's default)
            
        Returns:
            Tuple of (description_text, provider_instance) for token usage tracking
        """
        if not get_available_providers:
            raise Exception("AI providers module not available")
        
        # Use cached provider if available (reduces connection overhead for single-image mode)
        cache_key = f"{self.provider}_{self.model}_{api_key or ''}"
        if cache_key in ProcessingWorker._provider_cache:
            provider = ProcessingWorker._provider_cache[cache_key]
        else:
            # Use get_all_providers() so we can find cloud providers (OpenAI, Claude)
            # even when the module-level singleton was initialised before a key was
            # configured (e.g. IDT_CONFIG_DIR points to a config with no API key).
            # We inject the caller-supplied key below and reload before any call.
            all_providers = get_all_providers() if get_all_providers else {}
            providers = get_available_providers() if get_available_providers else {}

            if self.provider in all_providers:
                provider = all_providers[self.provider]
            elif self.provider in providers:
                provider = providers[self.provider]
            else:
                raise Exception(f"Provider '{self.provider}' not available")
            
            # Cache for future use (improves single-image performance)
            ProcessingWorker._provider_cache[cache_key] = provider
        
        # Inject API key BEFORE availability check so providers initialised
        # without a key (module-level singleton created before a key was saved,
        # or IDT_CONFIG_DIR pointing to a keyless config) work correctly.
        #
        # Always call reload_api_key for cloud providers — even when api_key is
        # None.  When explicit_key=None, reload_api_key falls back to
        # _load_api_key_from_config() which uses config_loader and correctly
        # finds AppData (where Configure Settings writes).  Without this call
        # the module-level singleton stays unkeyless forever if the main window
        # config file was the bundled read-only template.
        if hasattr(provider, 'reload_api_key'):
            provider.reload_api_key(explicit_key=api_key or None)
        elif api_key and hasattr(provider, 'api_key'):
            provider.api_key = api_key
        
        try:
            # The on-device providers decode and size the original themselves, as the CLI
            # sends it. Shrinking it here first changed what Windows' model said about the
            # same photo, and made the GUI and the CLI send different pictures (#530).
            own_images = getattr(provider, 'prepares_own_images', False) is True

            # Check if it's a HEIC file and convert if needed
            path_obj = Path(image_path)
            if not own_images and path_obj.suffix.lower() in ['.heic', '.heif']:
                converted_path = self._convert_heic_to_jpeg(image_path)
                if converted_path:
                    image_path = converted_path
                else:
                    raise Exception("Failed to convert HEIC file")
            
            # Check file size and resize if too large
            # Claude has 5MB limit, target 3.75MB to account for base64 encoding overhead
            max_size = 3.75 * 1024 * 1024  # 3.75MB
            temp_image_path = None
            # Use original file path unless it has to be made smaller
            processing_path = image_path

            if not own_images:
                with open(image_path, 'rb') as f:
                    image_data = f.read()

                if len(image_data) > max_size:
                    # Resize and save to temporary file
                    image_data = self._resize_image_data(image_data, max_size)

                    # Create temp file with optimized image
                    temp_dir = Path(tempfile.gettempdir())
                    temp_image_path = temp_dir / f"temp_optimized_{int(time.time())}_{Path(image_path).stem}.jpg"
                    with open(temp_image_path, 'wb') as f:
                        f.write(image_data)

                    # Use temp file path for processing
                    processing_path = str(temp_image_path)
            
            try:
                # Process with the selected provider.
                # Retry on empty responses only when the cause is finish_reason='length'
                # (token budget exhausted — gpt-5-nano Issue #91, ~28% empty rate).
                # We do NOT retry on finish_reason='stop' with empty content: that is a
                # different failure mode where a retry costs money but rarely helps.
                # When finish_reason is unavailable (Ollama, local models) we allow one
                # retry since we can't distinguish the failure mode.
                MAX_EMPTY_RETRIES = 2
                description = ""
                for attempt in range(MAX_EMPTY_RETRIES + 1):
                    description = provider.describe_image(processing_path, prompt, self.model)

                    # A provider reports failure by RETURNING a string, and an
                    # error string is non-empty -- so without this, the emptiness
                    # check below accepts "Rate limit exceeded (status code: 429)"
                    # as the description and stores it in the workspace.
                    description = raise_if_provider_error(
                        description, self.provider, self.model)

                    # Accept non-empty results immediately
                    if description and description.strip():
                        break

                    # Empty — decide whether to retry based on finish_reason
                    finish_reason = None
                    if hasattr(provider, 'last_usage') and provider.last_usage:
                        finish_reason = provider.last_usage.get('finish_reason')

                    # Only retry on 'length' (token exhaustion) or unknown finish reason.
                    # 'stop' with empty content won't improve on retry.
                    should_retry = (finish_reason == 'length' or finish_reason is None)

                    if should_retry and attempt < MAX_EMPTY_RETRIES:
                        logging.warning(
                            f"Empty response from {self.provider}/{self.model} "
                            f"finish_reason={finish_reason!r} "
                            f"(attempt {attempt + 1}/{MAX_EMPTY_RETRIES + 1}) — retrying..."
                        )
                        time.sleep(1.0 * (attempt + 1))  # 1s, then 2s
                    else:
                        if not should_retry:
                            logging.warning(
                                f"Empty response from {self.provider}/{self.model} "
                                f"finish_reason={finish_reason!r} — not retrying (not a token-budget issue)."
                            )
                        else:
                            logging.warning(
                                f"Empty response from {self.provider}/{self.model} after "
                                f"{MAX_EMPTY_RETRIES + 1} attempts — giving up."
                            )
                        break

                # Still empty after the retries: a failure, not a description.
                # Returned, it was stored as a blank description and the image
                # counted as described, so Describe Undescribed skipped it.
                if not (description and description.strip()):
                    finish_reason = None
                    if hasattr(provider, 'last_usage') and provider.last_usage:
                        finish_reason = provider.last_usage.get('finish_reason')
                    raise RuntimeError(
                        f"{self.provider} returned an empty description"
                        + (f" (finish_reason: {finish_reason})" if finish_reason else ""))

                # Return both description and provider instance for token usage tracking
                return (description, provider)
            finally:
                # Clean up temp file if created
                if temp_image_path and temp_image_path.exists():
                    try:
                        temp_image_path.unlink()
                    except Exception as e:
                        logging.warning(f"Could not delete temp file {temp_image_path}: {e}")
                
        except Exception as e:
            # "from e" keeps the ProviderError (and its kind) reachable.
            raise Exception(f"AI processing failed: {str(e)}") from e
    
    def _convert_heic_to_jpeg(self, heic_path: str) -> Optional[str]:
        """Convert HEIC file to JPEG"""
        try:
            from PIL import Image
            import pillow_heif
            
            # Register HEIF opener
            pillow_heif.register_heif_opener()
            
            # Open and convert
            image = Image.open(heic_path)
            if image.mode in ('RGBA', 'LA', 'P'):
                image = image.convert('RGB')
            
            # Create temporary JPEG file
            temp_dir = Path(tempfile.gettempdir())
            temp_path = temp_dir / f"temp_{int(time.time())}_{Path(heic_path).stem}.jpg"
            
            # Resize if too large
            max_dimension = 2048
            if max(image.size) > max_dimension:
                image.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
            
            image.save(temp_path, 'JPEG', quality=85, optimize=True)
            return str(temp_path)
            
        except Exception as e:
            print(f"HEIC conversion error: {e}")
            return None
    
    def _resize_image_data(self, image_data: bytes, max_size: int) -> bytes:
        """Resize image data if it's too large"""
        try:
            from PIL import Image, ImageOps
            import io

            # Load image, turned upright: the copy is saved without EXIF, so
            # a phone photo's orientation tag was lost and every provider got
            # it on its side (#487 review).
            image = ImageOps.exif_transpose(Image.open(io.BytesIO(image_data)))

            # Calculate new size - iteratively reduce quality
            quality = 85
            while True:
                # Save with current quality
                output = io.BytesIO()
                if image.mode in ('RGBA', 'LA', 'P'):
                    image = image.convert('RGB')
                
                image.save(output, format='JPEG', quality=quality, optimize=True)
                output_data = output.getvalue()
                
                if len(output_data) <= max_size or quality <= 20:
                    return output_data
                
                quality -= 10
            
        except Exception as e:
            logging.error(f"Image resize error: {e}")
            return image_data  # Return original if resize fails
    
    def _extract_metadata(self, image_path: str) -> dict:
        """Extract EXIF metadata from image file.

        Returns a flat dict from ImageMetadata.to_dict() — keys like 'city', 'state',
        'camera_model', 'date_taken', etc.  Geocoding is performed only when
        self.geocode is True and GPS coordinates are present.
        """
        metadata = {}
        logging.info(f"Extracting metadata from: {image_path}")
        try:
            if not MetadataExtractor:
                return metadata
            meta = MetadataExtractor().extract(Path(image_path))
            if meta is None:
                return metadata
            if self.geocode and NominatimGeocoder and (meta.latitude is not None):
                try:
                    geocoder = self._get_geocoder()
                    if geocoder:
                        meta = geocoder.enrich(meta)
                except Exception as e:
                    logging.error(f"Geocoding failed for {image_path}: {e}")
            metadata = self._sanitize_for_json(meta.to_dict())
            if metadata.get('city') or metadata.get('state') or metadata.get('country'):
                metadata['osm_attribution_required'] = True
        except Exception as e:
            logging.error(f"Metadata extraction failed: {e}")
        return metadata
    
    def _add_location_byline(self, description: str, metadata: dict) -> str:
        """Add location byline to description like a newspaper article
        
        Format: "City, State - [description]"
        
        Args:
            description: Original AI-generated description
            metadata: Metadata dict with location information
            
        Returns:
            Description with location byline prepended (if location available)
        """
        if not description or not metadata:
            return description

        # Support both the flat ImageMetadata.to_dict() format (new) and the old
        # nested {'location': {'city': ...}} format that older descriptions may carry.
        location = metadata.get('location', {})
        city = metadata.get('city') or location.get('city') or location.get('town')
        state = metadata.get('state') or location.get('state')
        country = metadata.get('country') or location.get('country')
        if not (city or state or country):
            return description
        
        byline = None
        if city and state:
            byline = f"{city}, {state}"
        elif city and country:
            byline = f"{city}, {country}"
        elif state:
            byline = state
        elif country:
            byline = country
        
        if byline:
            logging.info(f"Adding location byline: {byline}")
            return f"{byline} - {description}"
        
        return description
    
    def _add_token_usage_info(self, description: str, provider, processing_duration: float = None) -> str:
        """Add token usage information and processing time to description
        
        Args:
            description: AI-generated description
            provider: AI provider instance
            processing_duration: Time taken in seconds (optional)
            
        Returns:
            Description with token usage and timing appended (if available)
        """
        if not description or not provider:
            return description
        
        info_parts = []
        
        # Check if provider has token usage info
        if hasattr(provider, 'last_usage') and provider.last_usage:
            usage = provider.last_usage
            prompt_tokens = usage.get('prompt_tokens', 0)
            completion_tokens = usage.get('completion_tokens', 0)
            total_tokens = usage.get('total_tokens', 0)
            
            if total_tokens > 0:
                token_info = f"Token Usage: {total_tokens:,} total ({prompt_tokens:,} prompt + {completion_tokens:,} completion)"
                info_parts.append(token_info)
                logging.info(f"Adding token usage info: {total_tokens} tokens")
        
        # Add processing time if available
        if processing_duration is not None:
            time_info = f"Time: {processing_duration:.2f}s"
            info_parts.append(time_info)
            logging.info(f"Adding processing time: {processing_duration:.2f}s")
        
        # Append combined info to description
        if info_parts:
            usage_text = "\n\n[" + " | ".join(info_parts) + "]"
            return description + usage_text
        
        return description
    
    def _sanitize_for_json(self, obj):
        """Recursively sanitize object to be JSON-serializable"""
        from datetime import datetime
        from pathlib import Path
        
        if isinstance(obj, dict):
            return {k: self._sanitize_for_json(v) for k, v in obj.items()}
        elif isinstance(obj, (list, tuple)):
            return [self._sanitize_for_json(item) for item in obj]
        elif isinstance(obj, datetime):
            return obj.isoformat()
        elif isinstance(obj, Path):
            return str(obj)
        elif isinstance(obj, (str, int, float, bool, type(None))):
            return obj
        else:
            # Convert unknown types to string
            return str(obj)
    
    def _get_geocoder(self):
        """Get or create a shared geocoder instance with caching"""
        # Use class-level cache for geocoder to share cache across images
        if not hasattr(ProcessingWorker, '_geocoder_instance'):
            if NominatimGeocoder:
                try:
                    # Check if requests module is available
                    try:
                        import requests
                        logging.info(f"requests module available: {requests.__version__}")
                    except ImportError as req_err:
                        logging.error(f"requests module NOT available: {req_err}")
                    
                    cache_path = Path.home() / ".idt" / "geocode_cache.json"
                    logging.info(f"Initializing geocoder with cache: {cache_path}")
                    ProcessingWorker._geocoder_instance = NominatimGeocoder(
                        delay_seconds=1.0,
                        cache_path=cache_path,
                    )
                    logging.info("Geocoder initialized successfully")
                except Exception as e:
                    logging.error(f"Failed to initialize geocoder: {e}")
                    import traceback
                    logging.error(traceback.format_exc())
                    ProcessingWorker._geocoder_instance = None
            else:
                logging.warning("NominatimGeocoder not available")
                ProcessingWorker._geocoder_instance = None
        
        return ProcessingWorker._geocoder_instance

    # Class-level idt_core metadata extractor and geocoder (shared across images for perf)
    _idt_extractor = None
    _idt_geocoder = None
    _idt_geocoder_init = False  # True once we've tried to init (avoids retrying on every image)

    def _inject_exif_context(self, prompt_text: str) -> tuple:
        """
        Prepend EXIF context to the prompt so the AI knows when/where/with-what
        the photo was taken.

        Returns (enriched_prompt, context_str) where context_str is the short
        context line that was injected ("Munich, Germany": the place only),
        or ("", "") if extraction failed or idt_core is unavailable.  Never raises.
        """
        if not _IDTCoreMetadataExtractor:
            return prompt_text, ""

        try:
            # Lazy-init extractor (cheap — no I/O)
            if ProcessingWorker._idt_extractor is None:
                ProcessingWorker._idt_extractor = _IDTCoreMetadataExtractor()

            meta = ProcessingWorker._idt_extractor.extract(Path(self.file_path))

            # Lazy-init geocoder only when this batch has geocoding enabled
            if self.geocode and _IDTCoreNominatimGeocoder and not ProcessingWorker._idt_geocoder_init:
                ProcessingWorker._idt_geocoder_init = True
                try:
                    cache = Path.home() / ".idt" / "geocode_cache.json"
                    ProcessingWorker._idt_geocoder = _IDTCoreNominatimGeocoder(cache_path=cache)
                except Exception:
                    ProcessingWorker._idt_geocoder = None

            if self.geocode and ProcessingWorker._idt_geocoder and (meta.latitude is not None):
                meta = ProcessingWorker._idt_geocoder.enrich(meta)

            ctx = meta.prompt_context()
            if ctx:
                logging.info(f"EXIF context injected into prompt: {ctx}")
                # name_place=False: _add_location_byline starts the
                # description with the place already.
                return metadata_preamble(ctx, name_place=False) + prompt_text, ctx

        except Exception as exc:
            logging.warning(f"EXIF context injection failed for {self.file_path}: {exc}")

        return prompt_text, ""


class WorkflowProcessWorker(threading.Thread):
    """Worker thread for running the proven workflow system
    
    Executes external workflow command and monitors progress via subprocess.
    
    Events:
        ProgressUpdateEvent: Progress messages during workflow execution
        WorkflowCompleteEvent: Success with input/output directories
        WorkflowFailedEvent: Error during workflow execution
    """
    
    def __init__(self, parent_window, cmd, input_dir, output_dir):
        """Initialize workflow worker
        
        Args:
            parent_window: wxWindow to receive events
            cmd: Command list to execute (for subprocess.Popen)
            input_dir: Input directory path
            output_dir: Output directory path
        """
        super().__init__(daemon=True)
        self.parent_window = parent_window
        self.cmd = cmd
        self.input_dir = str(input_dir)
        self.output_dir = str(output_dir)
    
    def run(self):
        """Execute workflow command and monitor progress"""
        try:
            import subprocess
            _no_window = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
            
            # Start the workflow process
            self._post_progress("Starting workflow process...")
            
            process = subprocess.Popen(
                self.cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                universal_newlines=True,
                creationflags=_no_window
            )
            
            # Monitor output for progress
            while True:
                output = process.stdout.readline()
                if output == '' and process.poll() is not None:
                    break
                if output:
                    line = output.strip()
                    if line:
                        # Emit progress updates
                        self._post_progress(f"Workflow: {line}")
            
            # Check if process completed successfully
            return_code = process.poll()
            if return_code == 0:
                evt = WorkflowCompleteEventData(
                    input_dir=self.input_dir,
                    output_dir=self.output_dir
                )
                wx.PostEvent(self.parent_window, evt)
            else:
                evt = WorkflowFailedEventData(
                    error=f"Workflow process failed with code {return_code}"
                )
                wx.PostEvent(self.parent_window, evt)
                
        except Exception as e:
            evt = WorkflowFailedEventData(error=f"Error running workflow: {str(e)}")
            wx.PostEvent(self.parent_window, evt)
    
    def _post_progress(self, message: str):
        """Post progress update to parent window"""
        evt = ProgressUpdateEventData(file_path="", message=message)
        wx.PostEvent(self.parent_window, evt)


# ChatProcessingWorker lived here until August 2026: ~690 lines that hand-rolled
# one streaming SDK call per provider (Ollama, OpenAI, Claude, MLX) plus token
# budgeting, image de-duplication and three wx event types.
#
# All of it now lives in idt_core.chat, shared with `idt chat` and the
# standalone IDT Chat app, and reaches wx through shared/chat_worker_wx.py.
# Deleting it rather than leaving it "just for MLX" was the point: this repo
# already grew three parallel provider layers by adding rather than removing.


class BatchProcessingWorker(threading.Thread):
    """Worker thread for batch processing multiple images
    
    Processes multiple images sequentially, emitting progress for each.
    Uses ProcessingWorker internally for each image but runs them sequentially.
    
    Phase 2: Enhanced with pause/resume/stop controls using threading.Event
    
    Events:
        ProgressUpdateEvent: Progress messages for each image
        ProcessingCompleteEvent: Success for each completed image
        ProcessingFailedEvent: Error for any failed image
        WorkflowCompleteEvent: All images completed
    """
    
    def __init__(self, parent_window, file_paths: list, provider: str, model: str,
                 prompt_style: str, custom_prompt: str = "",
                 prompt_config_path: Optional[str] = None,
                 skip_existing: bool = False,
                 progress_offset: int = 0,
                 geocode: bool = False,
                 logs_dir: Optional[Path] = None,
                 video_preamble: Optional[str] = None,
                 embed_after_process: bool = False,
                 queue_open: bool = False):
        """Initialize batch worker

        Args:
            parent_window: wxWindow to receive events
            file_paths: List of image file paths to process
            provider: AI provider name
            model: Model name
            prompt_style: Prompt style name
            custom_prompt: Custom prompt text (overrides prompt_style)
            prompt_config_path: Optional path to prompt config file
            skip_existing: Skip images that already have descriptions
            progress_offset: Offset to add to progress counter (for continuing after video extraction)
            geocode: Whether to reverse-geocode GPS coordinates (requires internet)
            queue_open: More images will be added with add_files() while it runs
                (video frames, as each video finishes extracting: #344). The
                worker waits for them and ends only after close_queue().
        """
        super().__init__(daemon=True)
        self.parent_window = parent_window
        self.file_paths = list(file_paths)
        self.provider = provider
        self.model = _model_for(provider, model)
        self.prompt_style, self.custom_prompt = _prompt_for(provider, prompt_style, custom_prompt)
        self.prompt_config_path = prompt_config_path
        self.skip_existing = skip_existing
        self.progress_offset = progress_offset
        self.geocode = geocode
        self.logs_dir = logs_dir
        self.video_preamble = video_preamble
        # Read by the window from each image's completion event (event.batch):
        # this batch's own choice, not a window-wide flag, so it can't leak to
        # a later single image or be lost for the image in flight at Stop.
        self.embed_after_process = embed_after_process

        # Phase 2: Pause/Resume/Stop controls using threading.Event
        self._stop_event = threading.Event()  # Set = stopped
        self._pause_event = threading.Event()  # Set = running, cleared = paused
        self._pause_event.set()  # Start in running state

        # The queue (file_paths) and whether more may come. Guarded by one
        # condition so add_files/close_queue/stop wake a worker that is waiting.
        self._queue_cond = threading.Condition()
        self._queue_open = queue_open
        self._closing_note = None

        # Set by the window, not here: on_close marks a worker it stops
        # (stopped_by_close), and a halt arriving during that close is kept
        # for the cancelled close to deliver (close_halt).
        self.stopped_by_close = False
        self.close_halt = None

    def add_files(self, paths) -> None:
        """Append images to an open queue (main thread)."""
        with self._queue_cond:
            self.file_paths.extend(paths)
            self._queue_cond.notify_all()

    def close_queue(self, note: Optional[str] = None) -> None:
        """No more images will be added; the worker ends once it has done the
        ones it has. `note` goes to the run log (the extraction summary)."""
        with self._queue_cond:
            self._queue_open = False
            self._closing_note = note
            self._queue_cond.notify_all()

    @property
    def queue_open(self) -> bool:
        with self._queue_cond:
            return self._queue_open

    def queued_total(self) -> int:
        """Images ever queued for this batch, done or not."""
        with self._queue_cond:
            return len(self.file_paths)

    def _next_file(self, index: int):
        """The image at `index`, waiting while the queue is open and empty.
        None once the queue is closed and done, or the batch was stopped."""
        with self._queue_cond:
            while (index >= len(self.file_paths) and self._queue_open
                   and not self._stop_event.is_set()):
                self._queue_cond.wait(0.5)
            if index < len(self.file_paths) and not self._stop_event.is_set():
                return self.file_paths[index], len(self.file_paths)
            return None, len(self.file_paths)

    def run(self):
        """Process all images sequentially"""
        run_log = None
        if self.logs_dir:
            try:
                from idt_core.logger import open_run_log
                run_log = open_run_log(self.logs_dir, label="run")
            except Exception as _le:
                logger.warning(f"Could not open workspace run log: {_le}")

        try:
            total = len(self.file_paths)
            completed = 0
            failed = 0
            start_time = time.time()

            # The run log keeps its own cost meter, so what the batch window
            # shows can be checked against the log afterwards.
            from idt_core.pricing import CostMeter, format_dollars
            log_meter = CostMeter()

            if run_log:
                run_log.info(
                    f"GUI batch run — provider={self.provider}  model={self.model}"
                    f"  prompt={self.prompt_style}  images={total}"
                )
                if getattr(self, 'video_preamble', None):
                    run_log.info(self.video_preamble)

            # For MLX: post a "loading" status event immediately so the progress
            # dialog doesn't look frozen during model load / first-time download.
            if self.provider.lower() == 'mlx':
                evt = ProgressUpdateEventData(
                    file_path="",
                    message="⏳ Loading MLX model into Metal memory — please wait…",
                    current=0,
                    total=total
                )
                evt.startup_status = True
                wx.PostEvent(self.parent_window, evt)

            # Apple Intelligence: the first image also pays for starting the
            # local `fm serve` and paging the model in, so say so rather than
            # letting the dialog sit silent for several seconds.
            if self.provider.lower() == 'apple':
                evt = ProgressUpdateEventData(
                    file_path="",
                    message="⏳ Starting Apple Intelligence on this Mac — please wait…",
                    current=0,
                    total=total
                )
                evt.startup_status = True
                wx.PostEvent(self.parent_window, evt)

            # Windows AI: only when the model isn't ready, which is the only time
            # there is a wait worth saying. It is got ready here, before the first
            # image, so the message stays up for exactly as long as the wait.
            if self.provider.lower() == 'windows-ai' and _windows_ai_needs_preparing():
                evt = ProgressUpdateEventData(
                    file_path="",
                    message="Getting Windows AI's model ready. The first time, this can "
                            "take a few minutes.",
                    current=0,
                    total=total
                )
                evt.startup_status = True
                wx.PostEvent(self.parent_window, evt)
                try:
                    from idt_core.providers.windows_ai import prepare
                    prepare()
                except Exception:                           # noqa: BLE001
                    pass   # the first image reports it, and stops the batch

            halted = None
            halted_files = []
            halted_streak = False
            halted_refusals = False
            streak, streak_key = [], None
            rules = FailureStreak()   # see idt_core.pipeline
            skipped_by_video = {}     # video -> its frames skipped, for a requeue
            i = 0
            while True:
                # Phase 2: Check if stopped
                if self._stop_event.is_set():
                    if run_log:
                        run_log.info(f"run stopped by user after {completed} images")
                    break

                # Phase 2: Wait if paused (blocks here until resume)
                self._pause_event.wait()

                # Phase 2: Double-check stop after unpause
                if self._stop_event.is_set():
                    if run_log:
                        run_log.info(f"run stopped by user after {completed} images")
                    break

                # The next image; with an open queue this waits for more.
                # Say so first, or the window kept showing the last image as
                # the one being described for as long as a video took (#352).
                with self._queue_cond:
                    will_wait = i >= len(self.file_paths) and self._queue_open
                if will_wait and not self._stop_event.is_set():
                    evt = ProgressUpdateEventData(
                        file_path="", message="Waiting for the next video's frames…",
                        current=0, total=len(self.file_paths) + self.progress_offset)
                    evt.waiting_for_frames = True
                    wx.PostEvent(self.parent_window, evt)
                wait_started = time.time()
                file_path, total = self._next_file(i)
                if file_path is None:
                    if self._stop_event.is_set():
                        if run_log:
                            run_log.info(f"run stopped by user after {completed} images")
                    elif run_log and self._closing_note:
                        run_log.info(self._closing_note)
                    break
                # Paused or stopped while waiting for frames: honour it before
                # this image, not after it.
                self._pause_event.wait()
                if self._stop_event.is_set():
                    if run_log:
                        run_log.info(f"run stopped by user after {completed} images")
                    break
                # Time spent waiting for a video to finish extracting is not
                # describing time; the window leaves it out of its averages.
                waited = time.time() - wait_started
                i += 1

                # Post progress with current/total counts (add offset for continuing from video extraction)
                current_progress = i + self.progress_offset
                total_progress = total + self.progress_offset
                evt = ProgressUpdateEventData(
                    file_path=file_path,
                    message=f"Processing {i}/{total}: {Path(file_path).name}",
                    current=current_progress,
                    total=total_progress
                )
                evt.waited = waited
                evt.more_coming = self.queue_open
                skipping = rules.skips(file_path)
                evt.skipped = skipping
                wx.PostEvent(self.parent_window, evt)

                # The frames before this one from the same video failed the
                # same way: skip it rather than spend a provider call (or a
                # timeout) on it. Reported as a failure, so it stays
                # undescribed and the counts add up; it neither counts toward
                # nor breaks the identical-failure stop.
                if skipping:
                    note = ("Not tried: the frames before it from the same video "
                            "failed, or were declined, the same way.")
                    skipped_by_video.setdefault(frame_video(file_path), []).append(file_path)
                    wx.PostEvent(self.parent_window, ProcessingFailedEventData(
                        file_path=file_path, error=note, batch=self))
                    failed += 1
                    completed += 1
                    if run_log:
                        run_log.warning(f"{i}/{total}  {Path(file_path).name}: skipped  {note}")
                    continue

                # Create worker for this image
                worker = ProcessingWorker(
                    self.parent_window,
                    file_path,
                    self.provider,
                    self.model,
                    self.prompt_style,
                    self.custom_prompt,
                    self.prompt_config_path,
                    geocode=self.geocode,
                    batch=self,
                )

                # Run synchronously and wait
                worker.start()
                worker.join()  # Wait for completion

                if not worker.result_ok:
                    failed += 1
                if run_log:
                    if worker.result_ok:
                        in_t = worker.result_input_tokens
                        out_t = worker.result_output_tokens
                        token_str = f"  ({in_t} in, {out_t} out)" if (in_t or out_t) else ""
                        if worker.result_thinking_chars:
                            token_str += (f"  {worker.result_thinking_chars:,} characters "
                                          f"of hidden reasoning, discarded")
                        if worker.result_truncated:
                            token_str += "  CUT OFF at the output limit"
                        # As the window counts (_meter_picture): input plus
                        # output over 0, priced with the picture worker's
                        # provider and model. The window also skips a picture
                        # removed from the workspace mid-batch.
                        if (in_t or 0) + (out_t or 0) > 0:
                            before = log_meter.cost
                            log_meter.add(getattr(worker, 'provider', self.provider),
                                          getattr(worker, 'model', self.model),
                                          in_t, out_t)
                            reading = log_meter.reading()
                            if reading["cost"] is not None and log_meter.cost != before:
                                token_str += (
                                    f"  cost {format_dollars(log_meter.cost - before)};"
                                    f" so far {format_dollars(reading['cost'])},"
                                    f" average {format_dollars(reading['avg'])}"
                                    f" over {log_meter.priced}")
                        fallback = getattr(worker, 'result_fallback_style', None)
                        fb_str = (f"  [{self.prompt_style} refused; used {fallback}]"
                                  if fallback else "")
                        run_log.info(f"{i}/{total}  {Path(file_path).name}: described{token_str}{fb_str}")
                    else:
                        err = worker.result_error or "unknown error"
                        run_log.warning(f"{i}/{total}  {Path(file_path).name}: failed  {err}")

                completed += 1

                # Track a run of identical failures (same kind, same message).
                # A refusal of one image (Apple's safety guardrails) neither
                # counts nor breaks the run: ten such photos in a row (a
                # trip's worth of the same scene) halted the whole batch as if
                # the provider were down (#352).
                if worker.result_ok:
                    streak = []
                    rules.success()
                elif getattr(worker, 'result_per_image', False):
                    rules.refusal(file_path)
                else:
                    key = worker.result_signature
                    if streak and streak_key != key:
                        streak = []
                    streak_key = key
                    streak.append(file_path)
                    # Frames of one video count once, and after a few the rest
                    # of it is skipped: one video Windows AI fails on stopped
                    # the batch, every time (FailureStreak).
                    rules.failure(file_path, key)

                # Signed out / credentials refused / provider not set up: every
                # remaining image would fail identically, so stop here. The
                # streak rule catches the same situation for failures with no
                # such kind (a used-up plan, Ollama not running). Ten problem
                # images in a row with an identical error halt it too; that
                # costs a resume, not the images.
                fatal = not worker.result_ok and worker.result_kind in RUN_FATAL_KINDS
                refused_out = not fatal and rules.declined_out
                if fatal or refused_out or rules.stuck:
                    halted = worker.result_error or "The provider refused the request."
                    if refused_out:
                        # Declined, not untried: the same prompt declines
                        # them again, so requeueing them made every resume
                        # halt on the same images. They stay failed; resume
                        # carries on from the next image.
                        halted_refusals = True
                        halted_files = []
                    else:
                        # A run-fatal halt requeues just that image (the
                        # window never counted it as a failure); a streak
                        # requeues the whole streak (each one was counted).
                        halted_streak = not fatal
                        halted_files = list(streak) if halted_streak else [file_path]
                        if halted_streak:
                            # Frames skipped from the videos in the streak were
                            # skipped because the provider had stopped, not
                            # because those videos are bad: they go back in the
                            # queue with the streak (each was counted as failed).
                            for video in {frame_video(f) for f in streak} - {None}:
                                halted_files.extend(skipped_by_video.get(video, []))
                    if run_log:
                        if refused_out:
                            run_log.warning(
                                f"run halted after {completed} images: the provider "
                                f"declined {rules.refusals} images in a row")
                        else:
                            why = (f"({worker.result_kind})" if fatal else
                                   f"({rules.same_failures} pictures or videos in a row "
                                   f"failed identically)")
                            run_log.warning(
                                f"run halted after {completed} images: every remaining "
                                f"image would fail the same way {why}")
                    break

            elapsed = time.time() - start_time
            if run_log:
                reading = log_meter.reading()
                cost_str = ""
                if reading["cost"] is not None:
                    cost_str = (f"  cost={format_dollars(reading['cost'])}"
                                f"  average={format_dollars(reading['avg'])}")
                run_log.info(
                    f"done  described={completed - failed}  errors={failed}"
                    f"  elapsed={elapsed:.1f}s{cost_str}"
                )

            # Post final completion
            evt = WorkflowCompleteEventData(
                input_dir=f"{completed}/{total} images",
                output_dir="",
                worker=self,
                halted=halted,
                halted_files=halted_files,
                halted_streak=halted_streak,
                halted_refusals=halted_refusals,
            )
            wx.PostEvent(self.parent_window, evt)

        except Exception as e:
            # Comprehensive error logging for debugging frozen executables
            error_msg = f"FATAL ERROR in BatchProcessingWorker: {type(e).__name__}: {e}"
            tb_str = traceback.format_exc()
            
            print(f"\n{'='*60}", flush=True)
            print(error_msg, flush=True)
            print(tb_str, flush=True)
            print('='*60, flush=True)
            
            logger.error(error_msg, exc_info=True)
            
            # Write to dedicated crash log
            try:
                crash_log = Path.home() / 'imagedescriber_crash.log'
                with open(crash_log, 'a', encoding='utf-8') as f:
                    f.write(f"\n{'='*60}\n")
                    f.write(f"{datetime.now().isoformat()} - BatchProcessingWorker crash\n")
                    f.write(f"Processing {len(self.file_paths)} files\n")
                    f.write(f"Provider: {self.provider}, Model: {self.model}\n")
                    f.write(f"Error: {error_msg}\n")
                    f.write(f"Traceback:\n{tb_str}\n")
                    f.write('='*60 + '\n')
                logger.info(f"Crash details written to {crash_log}")
            except Exception as log_error:
                logger.error(f"Failed to write crash log: {log_error}")
            
            if run_log:
                run_log.error(f"batch aborted: {error_msg}")

            # Post failure event
            evt = WorkflowFailedEventData(error=f"Batch processing failed: {str(e)}",
                                          worker=self)
            wx.PostEvent(self.parent_window, evt)
        finally:
            if run_log:
                try:
                    from idt_core.logger import close_run_log
                    close_run_log(run_log)
                except Exception:
                    pass

    def pause(self):
        """Pause batch processing after current image completes"""
        self._pause_event.clear()
    
    def resume(self):
        """Resume paused batch processing"""
        self._pause_event.set()
    
    def stop(self):
        """Stop batch processing (cannot resume)"""
        self._stop_event.set()
        self._pause_event.set()  # Unblock if paused
        with self._queue_cond:
            self._queue_cond.notify_all()   # and if waiting for more images
    
    def is_paused(self) -> bool:
        """Check if currently paused"""
        return not self._pause_event.is_set()
    
    def cancel(self):
        """Deprecated: Use stop() instead. Request cancellation of batch processing"""
        self.stop()


class VideoProcessingWorker(threading.Thread):
    """Worker thread for video frame extraction
    
    Extracts frames from video files using OpenCV, supporting both
    time-based intervals and scene change detection.
    
    Events:
        ProgressUpdateEvent: Progress messages during extraction
        WorkflowCompleteEvent: Success with extracted frame paths
        WorkflowFailedEvent: Error during extraction
    """
    
    def __init__(self, parent_window, video_path: str, extraction_config: dict):
        """Initialize video extraction worker
        
        Args:
            parent_window: wxWindow to receive events
            video_path: Path to video file
            extraction_config: Dictionary with extraction settings:
                - extraction_mode: "time_interval" or "scene_detection"
                - time_interval_seconds: Interval between frames (time mode)
                - start_time_seconds: Start time in video
                - end_time_seconds: Optional end time
                - max_frames_per_video: Optional maximum frames
                - scene_change_threshold: Sensitivity 0-100 (scene mode)
                - min_scene_duration_seconds: Minimum scene length (scene mode)
        """
        super().__init__(daemon=True)
        self.parent_window = parent_window
        self.video_path = video_path
        self.extraction_config = extraction_config
    
    def run(self):
        """Extract frames from video"""
        logger.info(f"VideoProcessingWorker started for {Path(self.video_path).name}")

        try:
            self._post_progress(f"Extracting frames from: {Path(self.video_path).name}")
            extracted_frames, video_metadata = self._extract_frames()
            logger.info(f"Extracted {len(extracted_frames)} frames from {Path(self.video_path).name}")

            if extracted_frames:
                self._post_progress(f"Extracted {len(extracted_frames)} frames")
                evt = WorkflowCompleteEventData(
                    input_dir=self.video_path,
                    output_dir=str(Path(extracted_frames[0]).parent)
                )
                evt.video_metadata = video_metadata
                wx.PostEvent(self.parent_window, evt)
            else:
                logger.warning(f"No frames extracted from {Path(self.video_path).name}")
                evt = WorkflowFailedEventData(error="No frames were extracted from video")
                wx.PostEvent(self.parent_window, evt)
                
        except Exception as e:
            # Comprehensive error logging for debugging frozen executables
            error_msg = f"FATAL ERROR in VideoProcessingWorker: {type(e).__name__}: {e}"
            tb_str = traceback.format_exc()
            
            print(f"\n{'='*60}", flush=True)
            print(error_msg, flush=True)
            print(tb_str, flush=True)
            print('='*60, flush=True)
            
            logger.error(error_msg, exc_info=True)
            
            # Write to dedicated crash log for frozen executable debugging
            try:
                crash_log = Path.home() / 'imagedescriber_crash.log'
                with open(crash_log, 'a', encoding='utf-8') as f:
                    f.write(f"\n{'='*60}\n")
                    f.write(f"{datetime.now().isoformat()} - VideoProcessingWorker crash\n")
                    f.write(f"Video: {self.video_path}\n")
                    f.write(f"Error: {error_msg}\n")
                    f.write(f"Traceback:\n{tb_str}\n")
                    f.write('='*60 + '\n')
                logger.info(f"Crash details written to {crash_log}")
            except Exception as log_error:
                logger.error(f"Failed to write crash log: {log_error}")
            
            evt = WorkflowFailedEventData(error=f"Video processing failed: {str(e)}")
            wx.PostEvent(self.parent_window, evt)
    
    def _post_progress(self, message: str):
        """Post progress update"""
        evt = ProgressUpdateEventData(file_path=self.video_path, message=message)
        wx.PostEvent(self.parent_window, evt)
    
    def _extract_frames(self) -> tuple:
        """Extract frames from video based on configuration
        
        Returns:
            tuple: (list of extracted frame paths, video metadata dict)
        """
        try:
            import cv2
        except ImportError:
            raise Exception("OpenCV (cv2) not available. Please install opencv-python.")
        
        cap = cv2.VideoCapture(self.video_path)
        if not cap.isOpened():
            raise Exception("Could not open video file")
        
        # Get video properties
        fps = cap.get(cv2.CAP_PROP_FPS)
        if fps <= 0:
            # Some video containers don't report FPS correctly (e.g. MKV without
            # container-level header).  Fall back to 1 fps so all downstream
            # frame/timestamp arithmetic stays non-blocking instead of crashing
            # with a ZeroDivisionError.
            self._post_progress(
                "Warning: Video FPS not detected (reported as 0 or negative). "
                "Using 1 fps fallback for frame extraction."
            )
            fps = 1.0
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        duration = frame_count / fps if fps > 0 else 0
        
        # Store metadata
        video_metadata = {
            'fps': fps,
            'total_frames': frame_count,
            'duration': duration
        }
        
        # Create output directory in workspace (NOT in source directory)
        video_path_obj = Path(self.video_path)
        
        # Get workspace directory from parent window — must write inside the
        # bundle, never in the source directory (which may be a read-only share).
        if self.extraction_config.get("frames_dir"):
            # Chosen on the main thread by ImageDescriberFrame._frames_dir_for_video:
            # unique per video, so two videos with the same name don't share
            # (and clear) one folder.
            video_dir = Path(self.extraction_config["frames_dir"])
        elif hasattr(self.parent_window, 'get_workspace_directory'):
            workspace_dir = self.parent_window.get_workspace_directory()
            video_dir = workspace_dir / "derived" / "frames" / video_path_obj.stem
        else:
            # Fallback: write next to the source video (legacy behaviour)
            toolkit_dir = video_path_obj.parent / "imagedescriptiontoolkit"
            video_dir = toolkit_dir / f"{video_path_obj.stem}_frames"
        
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
        # If ffprobe is absent or the video has no tags, this is a safe no-op and
        # frame extraction continues exactly as before.
        video_source_metadata = None
        if VideoMetadataExtractor is not None:
            try:
                _vme = VideoMetadataExtractor()
                if _vme.ffprobe_available:
                    video_source_metadata = _vme.extract_metadata(video_path_obj)
                    if video_source_metadata:
                        logger.info(
                            f"Video metadata extracted: "
                            f"GPS={('gps' in video_source_metadata)}, "
                            f"Date={('datetime' in video_source_metadata)}"
                        )
                    else:
                        logger.info("No metadata extracted from video (no GPS/date tags found)")
                else:
                    logger.info("ffprobe not available; video frames will have no GPS EXIF")
            except Exception as _e:
                logger.warning(f"Video metadata extraction failed (non-fatal): {_e}")

        # Extract based on mode
        extraction_mode = self.extraction_config.get("extraction_mode", "time_interval")
        try:
            if extraction_mode == "scene_change":
                extracted_paths = self._extract_by_scene_detection(cap, fps, video_dir, video_source_metadata)
            else:
                # Default to time_interval if mode not recognized
                extracted_paths = self._extract_by_time_interval(cap, fps, video_dir, video_source_metadata)
        finally:
            # Also when a frame can't be written (FrameWriteError): don't leak the capture.
            cap.release()
        return extracted_paths, video_metadata
    
    def _extract_by_time_interval(self, cap, fps: float, output_dir: Path, video_source_metadata: dict = None) -> list:
        """Extract frames at regular time intervals.

        Uses time-based seeking (CAP_PROP_POS_MSEC) rather than frame-number
        seeking (CAP_PROP_POS_FRAMES) because MPEG/MPG containers often do not
        support random frame-level access — cap.set(POS_FRAMES, n) is silently
        ignored, causing the video to be read sequentially regardless of the
        requested position.  Time-based seeking has much wider codec support.
        """
        import cv2

        interval_seconds = self.extraction_config.get("time_interval_seconds", 5)
        start_time = self.extraction_config.get("start_time_seconds", 0)
        end_time_cfg = self.extraction_config.get("end_time_seconds")

        # Derive total duration from fps + frame_count.  When the container
        # doesn't report a reliable frame count we fall back to a large value
        # and let the read loop terminate naturally on ret=False.
        total_frames_in_video = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if total_frames_in_video > 0 and fps > 0:
            video_duration = total_frames_in_video / fps
        else:
            video_duration = None  # Unknown — read until EOF

        end_time = end_time_cfg if end_time_cfg else video_duration

        self._post_progress(
            f"FPS: {fps:.2f}, Interval: {interval_seconds}s"
            + (f", Duration: {video_duration:.1f}s" if video_duration else ", Duration: unknown")
        )

        extracted_paths = []
        current_time = float(start_time)
        extract_count = 0

        video_stem = Path(self.video_path).stem

        while True:
            # Stop when we have passed the end of the requested range
            if end_time is not None and current_time >= end_time:
                break

            # Seek to the desired position using milliseconds (better MPEG support)
            target_ms = current_time * 1000.0
            cap.set(cv2.CAP_PROP_POS_MSEC, target_ms)
            ret, frame = cap.read()

            if not ret:
                break

            # Use the actual position that OpenCV landed on (seeking can snap
            # to the nearest keyframe in some codecs)
            actual_ms = cap.get(cv2.CAP_PROP_POS_MSEC)
            timestamp = actual_ms / 1000.0 if actual_ms > 0 else current_time

            # Save frame with timestamp in filename (matches CLI: video_0.00s.jpg)
            frame_filename = f"{video_stem}_{timestamp:.2f}s.jpg"
            frame_path = output_dir / frame_filename
            write_frame(frame_path, frame)

            # Embed video GPS/date into frame EXIF if metadata is available
            if video_source_metadata and ExifEmbedder is not None:
                try:
                    ExifEmbedder().embed_metadata(
                        frame_path, video_source_metadata,
                        frame_time=timestamp,
                        source_video_path=Path(self.video_path)
                    )
                except Exception as _ee:
                    logger.debug(f"EXIF embed failed for {frame_filename} (non-fatal): {_ee}")

            extracted_paths.append(str(frame_path))
            extract_count += 1
            current_time += interval_seconds

            if extract_count % 10 == 0:
                self._post_progress(f"Extracted {extract_count} frames ({timestamp:.1f}s)...")
        
        return extracted_paths
    
    def _extract_by_scene_detection(self, cap, fps: float, output_dir: Path, video_source_metadata: dict = None) -> list:
        """Extract frames based on scene changes using enhanced scene detector"""
        import cv2

        # Track whether we've released the caller's cap so the except-block
        # can reopen it before falling back to basic detection.
        cap_was_released = False

        # Try to use enhanced scene detector
        try:
            from enhanced_scene_detector import EnhancedSceneDetector
            
            self._post_progress("Using enhanced scene detection...")
            
            # Create detector with config
            detector = EnhancedSceneDetector(
                min_frames=self.extraction_config.get("min_frames_per_video", 5),
                max_frames=self.extraction_config.get("max_frames_per_video"),
                target_frames=self.extraction_config.get("target_frames_per_video", 15),
                min_scene_duration=self.extraction_config.get("min_scene_duration_seconds", 1.0),
                adaptive_threshold=True
            )
            
            # Release cap since the detector reopens the video itself.
            # Track the release so the except-block can reopen if needed.
            cap.release()
            cap_was_released = True
            
            # detect_scenes calls its progress callback as (current, total, message).
            # _post_progress only accepts a single message string, so wrap it.
            def _scene_progress(current, total, msg):
                self._post_progress(msg)
            
            # Detect scenes
            frames = detector.detect_scenes(self.video_path, _scene_progress)
            
            if not frames:
                self._post_progress("No scenes detected, falling back to time interval")
                cap = cv2.VideoCapture(self.video_path)
                return self._extract_by_time_interval(cap, fps, output_dir, video_source_metadata)
            
            self._post_progress(f"Detected {len(frames)} scenes, extracting frames...")
            
            # Reopen video for frame extraction
            cap = cv2.VideoCapture(self.video_path)
            extracted_paths = []
            video_stem = Path(self.video_path).stem
            
            for i, frame_info in enumerate(frames):
                # Use time-based seeking: MPEG and many other containers silently
                # ignore CAP_PROP_POS_FRAMES, but honour CAP_PROP_POS_MSEC.
                cap.set(cv2.CAP_PROP_POS_MSEC, frame_info.timestamp * 1000.0)
                ret, frame = cap.read()
                
                if not ret:
                    continue
                
                # Save frame with scene number and timestamp
                frame_filename = f"{video_stem}_scene_{i+1:04d}_{frame_info.timestamp:.2f}s.jpg"
                frame_path = output_dir / frame_filename
                write_frame(frame_path, frame)
                
                # Embed metadata
                if video_source_metadata and ExifEmbedder is not None:
                    try:
                        ExifEmbedder().embed_metadata(
                            frame_path, video_source_metadata,
                            frame_time=frame_info.timestamp,
                            source_video_path=Path(self.video_path)
                        )
                    except Exception as _ee:
                        logger.debug(f"EXIF embed failed for {frame_filename} (non-fatal): {_ee}")
                
                extracted_paths.append(str(frame_path))
            
            return extracted_paths

        except FrameWriteError:
            # Not a detector crash: the basic fallback would fail to write too.
            # Release the capture reopened above and report the real error.
            cap.release()
            raise
        except Exception as e:
            logger.warning(f"Enhanced scene detection failed: {e}, using basic detection")
            self._post_progress("Using basic scene detection...")
            # If we already released cap before detect_scenes() crashed, reopen it
            # so the basic fallback has a valid VideoCapture to read from.
            if cap_was_released:
                cap = cv2.VideoCapture(self.video_path)
            return self._extract_by_scene_detection_basic(cap, fps, output_dir, video_source_metadata)
    
    def _extract_by_scene_detection_basic(self, cap, fps: float, output_dir: Path, video_source_metadata: dict = None) -> list:
        """Basic scene change detection (fallback when enhanced detector is unavailable).

        Reads frames sequentially — no seeking — so it works on MPEG and other
        containers that don't support random access.  Applied caps:
        - min_frame_gap: enforces at least min_scene_duration seconds between saves
        - max_frames: hard stop at Configure's Max frames per video, when one
          is set; empty means no limit (#437)
        """
        import cv2
        import numpy as np
        
        # Threshold in 0-100 range: percentage of pixels that must change
        # significantly.  Matches the metric in enhanced_scene_detector.
        threshold = self.extraction_config.get("scene_change_threshold", 30)  # 0-100
        min_duration = self.extraction_config.get("min_scene_duration_seconds", 1)
        # Empty in Configure saves None, which means no limit. It used to be
        # read as `or 50`, so "no limit" stopped at 50 frames (#437).
        max_frames = self.extraction_config.get("max_frames_per_video")

        extracted_paths = []
        prev_frame = None
        last_extract_frame = -1
        # Guard: fps=1.0 is a container fallback; ensure at least a 1-frame gap.
        min_frame_gap = max(1, int(fps * min_duration)) if fps > 0 else 1
        frame_num = 0
        extract_count = 0
        
        video_stem = Path(self.video_path).stem
        
        while True:
            ret, frame = cap.read()
            if not ret:
                break
            
            if max_frames and extract_count >= max_frames:
                logger.info(f"Basic scene detection: reached max_frames cap ({max_frames})")
                break
            
            if prev_frame is not None:
                gray_current = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                gray_prev = cv2.cvtColor(prev_frame, cv2.COLOR_BGR2GRAY)
                diff = cv2.absdiff(gray_current, gray_prev)
                # Percentage of pixels that changed by more than 30/255 (~12%).
                change_score = (np.sum(diff > 30) / diff.size) * 100
                
                if (change_score > threshold and frame_num - last_extract_frame >= min_frame_gap):
                    timestamp = frame_num / fps if fps > 0 else 0.0
                    frame_filename = f"{video_stem}_scene_{extract_count:04d}_{timestamp:.2f}s.jpg"
                    frame_path = output_dir / frame_filename
                    write_frame(frame_path, frame)
                    
                    if video_source_metadata and ExifEmbedder is not None:
                        try:
                            ExifEmbedder().embed_metadata(
                                frame_path, video_source_metadata,
                                frame_time=timestamp,
                                source_video_path=Path(self.video_path)
                            )
                        except Exception:
                            pass
                    
                    extracted_paths.append(str(frame_path))
                    last_extract_frame = frame_num
                    extract_count += 1
            
            prev_frame = frame.copy()
            frame_num += 1
        
        return extracted_paths


class HEICConversionWorker(threading.Thread):
    """Worker thread for converting HEIC files to JPEG
    
    Converts HEIC/HEIF images to JPEG format in-place, preserving metadata.
    Emits progress updates and results via wxPython events.
    
    Events:
        ProgressUpdateEvent: Progress messages during conversion
        ConversionCompleteEvent: Successful conversion (count, converted_files)
        ConversionFailedEvent: Conversion error (error message)
    """
    
    def __init__(self, parent_window, heic_files: list, quality: int = 95):
        """Initialize HEIC conversion worker
        
        Args:
            parent_window: Parent wxPython window for event posting
            heic_files: List of HEIC file paths to convert
            quality: JPEG quality (1-100, default 95)
        """
        super().__init__(daemon=True)
        self.parent = parent_window
        self.heic_files = heic_files
        self.quality = quality
        self._stop_event = threading.Event()
    
    def run(self):
        """Convert HEIC files to JPEG"""
        try:
            from idt_core.converter import convert_heic_to_jpg
            
            converted = []
            failed = []
            total = len(self.heic_files)
            
            for i, heic_path in enumerate(self.heic_files, 1):
                if self._stop_event.is_set():
                    break
                
                heic_file = Path(heic_path)
                self._post_progress(f"Converting {i}/{total}: {heic_file.name}")
                
                # Convert in-place (HEIC -> JPG in same directory)
                output_path = heic_file.with_suffix('.jpg')
                
                try:
                    success = convert_heic_to_jpg(
                        heic_file,
                        output_path,
                        quality=self.quality,
                        keep_metadata=True
                    )
                    
                    if success:
                        converted.append(str(output_path))
                        # NOTE: Original HEIC file is preserved (not deleted)
                        # This follows IDT's rule: never modify originals in original location
                    else:
                        failed.append(heic_file.name)
                
                except Exception as e:
                    failed.append(f"{heic_file.name} ({str(e)})")
            
            # Post completion event
            evt = ConversionCompleteEvent(
                converted_count=len(converted),
                failed_count=len(failed),
                converted_files=converted,
                failed_files=failed
            )
            wx.PostEvent(self.parent, evt)
        
        except Exception as e:
            # Post failure event
            evt = ConversionFailedEvent(error=str(e))
            wx.PostEvent(self.parent, evt)
    
    def _post_progress(self, message: str):
        """Post progress update to parent window"""
        evt = ProgressUpdateEvent(file_path=None, message=message)
        wx.PostEvent(self.parent, evt)
    
    def stop(self):
        """Request worker to stop"""
        self._stop_event.set()


class DownloadProcessingWorker(threading.Thread):
    """
    Worker thread for downloading images from URLs.
    
    Uses WebImageDownloader to fetch images from web pages and stores them
    in the workspace's downloaded_images/ directory.
    """
    
    def __init__(self, parent_window, url: str, workspace_dir: Path, settings: dict):
        """
        Initialize download worker.
        
        Args:
            parent_window: Parent window for event posting
            url: URL to download images from
            workspace_dir: Workspace directory (base path)
            settings: Download settings dict with keys:
                - min_width: Minimum image width
                - min_height: Minimum image height
                - max_images: Maximum images to download (None for unlimited)
                - auto_add: Whether to auto-add to workspace
        """
        super().__init__(daemon=True)
        self.parent_window = parent_window
        self.url = url
        self.workspace_dir = workspace_dir
        self.settings = settings
        self.output_dir = workspace_dir / "downloaded_images"
        self._stop_event = threading.Event()

    def stop(self):
        """Stop after the picture being downloaded. Those already here are kept."""
        self._stop_event.set()

    def stop_requested(self) -> bool:
        return self._stop_event.is_set()
    
    def run(self):
        """Run the download process."""
        try:
            # Create output directory
            self.output_dir.mkdir(parents=True, exist_ok=True)
            logger.info(f"Starting image download from: {self.url}")
            logger.info(f"Output directory: {self.output_dir}")
            
            # Check if WebImageDownloader is available
            if WebImageDownloader is None:
                error_msg = "WebImageDownloader not available. Missing BeautifulSoup4 library."
                logger.error(error_msg)
                self._post_failure(error_msg)
                return
            
            # Create downloader instance
            downloader = WebImageDownloader(
                url=self.url,
                output_dir=self.output_dir,
                min_width=self.settings.get('min_width', 0),
                min_height=self.settings.get('min_height', 0),
                max_images=self.settings.get('max_images', None),
                progress_callback=self._post_progress,
                should_stop=self._stop_event.is_set,
                verbose=True
            )
            
            # Download images
            downloaded_count, failed_count = downloader.download()
            if not self.parent_window:
                return                       # the app closed meanwhile
            
            if downloader.fetch_error and not self._stop_event.is_set():
                # The page never arrived. It used to end as "Downloaded 0 images".
                self._post_failure(downloader.fetch_error)
                return

            logger.info(f"Download complete: {downloaded_count} images downloaded, {failed_count} failed")

            # Use the actual subfolder the downloader created (domain+title+timestamp).
            # Falls back to the base output_dir if something went wrong before it was set.
            actual_output_dir = getattr(downloader, 'actual_output_dir', self.output_dir)
            
            # Post completion event
            evt = WorkflowCompleteEventData(
                input_dir=str(self.url),
                output_dir=str(actual_output_dir)
            )
            # Add download-specific attributes
            evt.step_name = "download"
            evt.stopped = self._stop_event.is_set()
            evt.files_processed = downloaded_count
            wx.PostEvent(self.parent_window, evt)
            
        except Exception as e:
            logger.error(f"Download error: {e}", exc_info=True)
            
            # Write crash log
            try:
                crash_log_path = Path.home() / "imagedescriber_crash.log"
                with open(crash_log_path, 'a', encoding='utf-8') as f:
                    f.write(f"\n{'='*80}\n")
                    f.write(f"Download Worker Crash: {datetime.now().isoformat()}\n")
                    f.write(f"URL: {self.url}\n")
                    f.write(f"{'='*80}\n")
                    f.write(traceback.format_exc())
                    f.write(f"\n{'='*80}\n\n")
                logger.error(f"Crash log written to: {crash_log_path}")
            except Exception as log_err:
                logger.error(f"Could not write crash log: {log_err}")
            
            # Post failure event
            self._post_failure(str(e))

    def _post_failure(self, error: str):
        """Tell the main window the download failed. step_name marks it as the
        download's, so its progress window is closed."""
        evt = WorkflowFailedEventData(error=error)
        evt.step_name = "download"
        wx.PostEvent(self.parent_window, evt)
    
    def _post_progress(self, current: int, total: int, status: str):
        """
        Post progress update to main window.
        
        Args:
            current: Current image number
            total: Total images found
            status: Status message
        """
        try:
            evt = ProgressUpdateEventData(
                file_path="",  # No specific file path for download progress
                message=status,
                current=current,
                total=total
            )
            wx.PostEvent(self.parent_window, evt)
        except Exception as e:
            logger.warning(f"Could not post progress update: {e}")


class DirectoryScanWorker(threading.Thread):
    """Worker thread for async directory scanning with progressive updates
    
    Scans directory for images/videos in background, emitting batches of discovered files
    as they're found. Critical for network share performance where synchronous scanning
    can take minutes for directories with thousands of files.
    
    Events:
        FilesDiscoveredEvent: Batch of files discovered (sent periodically during scan)
        ScanProgressEvent: Progress updates with file count
        ScanCompleteEvent: Scan finished with total count and time
        ScanFailedEvent: Error during scanning
    """
    
    # Supported image and video extensions
    IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.heic', '.heif', '.tiff', '.tif'}
    VIDEO_EXTENSIONS = {'.mp4', '.mov', '.avi', '.mkv', '.wmv', '.flv', '.webm', '.m4v', '.mpg', '.mpeg', '.3gp', '.3g2', '.mts', '.m2ts'}
    
    def __init__(self, parent_window, directory_path: Path, batch_size: int = 50, recursive: bool = True):
        """Initialize directory scanner
        
        Args:
            parent_window: wxWindow to receive events
            directory_path: Path object for directory to scan
            batch_size: Number of files to collect before sending batch event (default 50)
            recursive: Whether to scan subdirectories (default True)
        """
        super().__init__(daemon=True)
        self.parent_window = parent_window
        self.directory_path = Path(directory_path)
        self.batch_size = batch_size
        self.recursive = recursive
        self._stop_flag = False
        
    def stop(self):
        """Request worker to stop scanning"""
        self._stop_flag = True
    
    def run(self):
        """Execute directory scan in background thread"""
        start_time = time.time()
        all_files = []
        batch = []
        batch_number = 0
        
        try:
            # Post initial progress
            self._post_progress("Starting directory scan...", 0)
            
            # Determine scan pattern
            if self.recursive:
                scan_pattern = '**/*'
            else:
                scan_pattern = '*'
            
            # Scan directory
            for file_path in self.directory_path.glob(scan_pattern):
                # Check stop flag
                if self._stop_flag:
                    logger.info("Directory scan stopped by user")
                    return
                
                # Skip directories
                if file_path.is_dir():
                    continue
                
                # Check if file is image or video
                if file_path.suffix.lower() in self.IMAGE_EXTENSIONS or file_path.suffix.lower() in self.VIDEO_EXTENSIONS:
                    batch.append(file_path)
                    all_files.append(file_path)
                    
                    # Send batch when full
                    if len(batch) >= self.batch_size:
                        batch_number += 1
                        self._post_batch(batch, batch_number, all_files)
                        
                        # Post progress update
                        self._post_progress(f"Found {len(all_files)} files...", len(all_files))
                        
                        # Clear batch for next iteration
                        batch = []
            
            # Send final batch (if any)
            if batch:
                batch_number += 1
                self._post_batch(batch, batch_number, all_files)
            
            # Calculate elapsed time
            elapsed = time.time() - start_time
            
            # Post completion event
            logger.info(f"Directory scan complete: {len(all_files)} files in {elapsed:.2f}s")
            evt = ScanCompleteEventData(
                total_files=len(all_files),
                elapsed_time=elapsed
            )
            wx.PostEvent(self.parent_window, evt)
            
        except Exception as e:
            logger.error(f"Directory scan error: {e}", exc_info=True)
            evt = ScanFailedEventData(error=str(e))
            wx.PostEvent(self.parent_window, evt)
    
    def _post_batch(self, batch, batch_number, all_files):
        """Post batch of discovered files to main window"""
        try:
            # Estimate total batches (may change as scan progresses)
            total_batches = (len(all_files) // self.batch_size) + 1
            
            evt = FilesDiscoveredEventData(
                files=batch.copy(),  # Copy to avoid reference issues
                batch_number=batch_number,
                total_batches=total_batches,
                scan_root=self.directory_path  # Pass root so handler can compute subfolders
            )
            wx.PostEvent(self.parent_window, evt)
        except Exception as e:
            logger.warning(f"Could not post files discovered event: {e}")
    
    def _post_progress(self, message, files_found):
        """Post progress update to main window"""
        try:
            evt = ScanProgressEventData(
                message=message,
                files_found=files_found
            )
            wx.PostEvent(self.parent_window, evt)
        except Exception as e:
            logger.warning(f"Could not post scan progress: {e}")


class SaveWorkspaceWorker(threading.Thread):
    """Worker thread for saving workspace to file in background"""
    
    def __init__(self, parent_window, workspace_data, file_path, 
                 old_ws_dir, new_ws_dir, workspace_items):
        """Initialize workspace save worker
        
        Args:
            parent_window: Parent window to post events to
            workspace_data: Workspace dictionary to save
            file_path: Path to save workspace file
            old_ws_dir: Old workspace directory (or None)
            new_ws_dir: New workspace directory
            workspace_items: Dictionary of workspace items
        """
        super().__init__(daemon=True)
        self.parent_window = parent_window
        self.workspace_data = workspace_data
        self.file_path = file_path
        self.old_ws_dir = old_ws_dir
        self.new_ws_dir = new_ws_dir
        self.workspace_items = workspace_items
        
    def run(self):
        """Save workspace in background thread"""
        try:
            import json
            import shutil
            from pathlib import Path
            
            # Move extracted frames if workspace location changed
            workspace_changed = self.old_ws_dir is not None
            if workspace_changed and self.old_ws_dir and self.old_ws_dir.exists():
                old_extracted_frames = self.old_ws_dir / "extracted_frames"
                new_extracted_frames = self.new_ws_dir / "extracted_frames"
                
                if old_extracted_frames.exists():
                    # Move the entire extracted_frames directory
                    if new_extracted_frames.exists():
                        shutil.rmtree(new_extracted_frames)
                    shutil.move(str(old_extracted_frames), str(new_extracted_frames))
                    
                    # Update all extracted_frame item paths
                    for item in self.workspace_items.values():
                        if item.item_type == "extracted_frame":
                            old_path = Path(item.file_path)
                            # Reconstruct path in new location
                            relative_to_old = old_path.relative_to(old_extracted_frames)
                            new_path = new_extracted_frames / relative_to_old
                            item.file_path = str(new_path)
                        
                        # Update extracted_frames list for video items
                        if hasattr(item, 'extracted_frames') and item.extracted_frames:
                            updated_frames = []
                            for frame_path in item.extracted_frames:
                                old_frame_path = Path(frame_path)
                                try:
                                    relative_to_old = old_frame_path.relative_to(old_extracted_frames)
                                    new_frame_path = new_extracted_frames / relative_to_old
                                    updated_frames.append(str(new_frame_path))
                                except ValueError:
                                    # Path not relative to old location, keep as-is
                                    updated_frames.append(frame_path)
                            item.extracted_frames = updated_frames
                    
                    # Clean up old workspace directory if empty
                    try:
                        if self.old_ws_dir.exists() and not any(self.old_ws_dir.iterdir()):
                            self.old_ws_dir.rmdir()
                    except Exception:
                        pass  # Ignore cleanup errors
            
            # Save to file with proper JSON encoding
            with open(self.file_path, 'w', encoding='utf-8') as f:
                json.dump(self.workspace_data, f, indent=2, ensure_ascii=False, default=str)
            
            # Post success event
            evt = WorkspaceSaveCompleteEvent(file_path=self.file_path)
            wx.PostEvent(self.parent_window, evt)
            
        except Exception as e:
            logger.error(f"Workspace save failed: {e}", exc_info=True)
            evt = WorkspaceSaveFailedEvent(error=str(e))
            wx.PostEvent(self.parent_window, evt)


# Video Description Worker
VideoDescriptionCompleteEvent, EVT_VIDEO_DESCRIPTION_COMPLETE = wx.lib.newevent.NewEvent()
VideoDescriptionFailedEvent, EVT_VIDEO_DESCRIPTION_FAILED = wx.lib.newevent.NewEvent()


class VideoDescriptionWorker(threading.Thread):
    """Worker thread for video description generation"""

    def __init__(self, parent_window, video_path: str, options: dict, api_key: str = None):
        super().__init__(daemon=True)
        self.parent_window = parent_window
        self.video_path = video_path
        self.options = options
        self.api_key = api_key
        self._stop_event = threading.Event()

    def stop(self):
        """Request thread to stop"""
        self._stop_event.set()

    def run(self):
        """Process video in background thread"""
        try:
            from video_describer import VideoDescriber

            # Create describer with options
            config = {
                "provider": self.options.get('provider', 'ollama'),
                "model": self.options.get('model', DEFAULT_OLLAMA_MODEL),
                "prompt_style": self.options.get('prompt_style', 'video_description'),
                "custom_prompt": self.options.get('custom_prompt', ''),
                "num_frames": 5,
                "frame_selection_mode": "key_frames",
            }

            describer = VideoDescriber(config=config)

            # Generate description
            result = describer.describe_video(
                self.video_path,
                provider=config['provider'],
                model=config['model'],
                custom_prompt=config['custom_prompt']
            )

            # Post completion event
            evt = VideoDescriptionCompleteEvent(
                video_path=self.video_path,
                result=result
            )
            wx.PostEvent(self.parent_window, evt)

        except Exception as e:
            logger.error(f"Video description failed: {e}", exc_info=True)
            evt = VideoDescriptionFailedEvent(
                video_path=self.video_path,
                error=str(e)
            )
            wx.PostEvent(self.parent_window, evt)


# ---------------------------------------------------------------------------
# Folder rescan event data classes and worker thread
# ---------------------------------------------------------------------------

class RescanCompleteEventData(RescanCompleteEvent):
    """Event data posted by FolderRescanWorker on completion."""
    def __init__(self, new_files, missing_paths, unchanged_count):
        RescanCompleteEvent.__init__(self)
        self.new_files: list = new_files           # List[Path] of newly discovered files
        self.missing_paths: list = missing_paths   # List[str] of paths no longer on disk
        self.unchanged_count: int = unchanged_count


class RescanFailedEventData(RescanFailedEvent):
    """Event data posted by FolderRescanWorker on error."""
    def __init__(self, error):
        RescanFailedEvent.__init__(self)
        self.error = error


class FolderRescanWorker(threading.Thread):
    """Background thread that compares a folder's current contents against the
    workspace's known items and reports additions / removals.

    Posts:
        RescanCompleteEvent  — scan succeeded; carries new_files, missing_paths, unchanged_count
        RescanFailedEvent    — scan raised an exception
    """

    IMAGE_EXTENSIONS = DirectoryScanWorker.IMAGE_EXTENSIONS
    VIDEO_EXTENSIONS = DirectoryScanWorker.VIDEO_EXTENSIONS

    def __init__(self, parent_window, folder_path: str, existing_items: dict, recursive: bool = True):
        """
        Args:
            parent_window: wx.Window that will receive the posted event.
            folder_path: Absolute path of the folder to rescan.
            existing_items: Dict[str, ImageItem] from the current workspace.
            recursive: Whether to scan sub-folders (always True in v1).
        """
        super().__init__(daemon=True)
        self.parent_window = parent_window
        self.folder_path = str(folder_path)
        self.existing_items = existing_items
        self.recursive = recursive

    def run(self):
        try:
            folder = Path(self.folder_path)
            pattern = '**/*' if self.recursive else '*'

            # Discover files currently on disk
            found_paths: set = set()
            for p in folder.glob(pattern):
                if p.is_dir():
                    continue
                if (p.suffix.lower() in self.IMAGE_EXTENSIONS
                        or p.suffix.lower() in self.VIDEO_EXTENSIONS):
                    found_paths.add(str(p))

            # Build set of workspace items that live under this folder
            # (excluding extracted frames — they are derived, not source files)
            workspace_paths: set = {
                path for path, item in self.existing_items.items()
                if (path.startswith(self.folder_path)
                    and item.item_type != "extracted_frame")
            }

            new_path_strs = found_paths - workspace_paths
            missing_path_strs = workspace_paths - found_paths
            unchanged = len(workspace_paths) - len(missing_path_strs)

            evt = RescanCompleteEventData(
                new_files=[Path(p) for p in sorted(new_path_strs)],
                missing_paths=sorted(missing_path_strs),
                unchanged_count=unchanged,
            )
            wx.PostEvent(self.parent_window, evt)

        except Exception as exc:
            logger.error(f"FolderRescanWorker error: {exc}", exc_info=True)
            evt = RescanFailedEventData(error=str(exc))
            wx.PostEvent(self.parent_window, evt)
