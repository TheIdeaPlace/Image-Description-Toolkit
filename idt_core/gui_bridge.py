"""
gui_bridge — convert between the ImageDescriber GUI workspace document and a
unified `.idtw` bundle.

The GUI's in-memory model (imagedescriber/data_models.py) serializes to a single
dict via ImageWorkspace.to_dict(); historically that dict was written to a `.idw`
file. These functions map that dict to and from a Workspace bundle so the GUI can
open and save the same bundles the CLI produces.

Goals:
  - Lossless round-trip: GUI fields with no place in the core schema are stashed
    in per-item / per-description `extra` dicts and restored exactly.
  - Originals untouched: images are COPIED into the bundle.
  - Chat items (file_path "chat:<id>") map to the bundle's chats/ store.

These are pure functions — no wx — so they are unit-testable headlessly.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from .workspace import Workspace, WorkspaceItem, WorkspaceDescription, first_token_count

logger = logging.getLogger(__name__)

# GUI item_type marker for chat sessions
_CHAT_TYPE = "chat"

# Core description fields owned by WorkspaceDescription; everything else in a GUI
# description dict is preserved in description.extra.
_DESC_CORE_GUI_KEYS = {
    "id", "text", "model", "prompt_style", "created", "custom_prompt",
    "provider", "detection_data", "finish_reason", "response_id",
}
# Core item fields owned by WorkspaceItem; everything else goes to item.extra.
_ITEM_CORE_GUI_KEYS = {
    "file_path", "item_type", "descriptions", "subfolder", "parent_video",
    "video_metadata", "download_url", "download_timestamp", "alt_text",
    "exif_datetime", "file_mtime", "is_missing",
}


# --------------------------------------------------------------------------- #
# GUI description <-> WorkspaceDescription                                      #
# --------------------------------------------------------------------------- #

def gui_token_counts(d: dict) -> tuple:
    """(input_tokens, output_tokens) of a GUI description dict.

    A described picture's counts are in ``metadata``; ``token_usage`` is set
    only by chat turns and by a reload (#446: input_tokens was never saved for
    ImageDescriber's descriptions, so `idt stats` left out the input cost).
    The one rule for every path that saves a GUI description.
    """
    token_usage = d.get("token_usage") or {}
    metadata = d.get("metadata") or {}
    input_tokens = first_token_count(token_usage.get("prompt_tokens"),
                                     token_usage.get("input_tokens"),
                                     metadata.get("input_tokens"))
    output_tokens = first_token_count(token_usage.get("completion_tokens"),
                                      token_usage.get("output_tokens"),
                                      metadata.get("output_tokens"),
                                      d.get("completion_tokens"))
    return input_tokens, output_tokens


def _named_prompt_text(name: str) -> Optional[str]:
    """The text of the prompt style called ``name`` (the shipped and saved
    styles, then the command line's own custom prompts), or None if there's
    no such style. Matched case-insensitively when there's no exact match,
    as Configure once offered "Simple" for "simple"."""
    from idt_core.config import BUILT_IN_PROMPTS, UserConfig

    def _lookup(prompts: dict) -> Optional[str]:
        if name in prompts:
            return prompts[name]
        lowered = name.lower()
        for key, text in prompts.items():
            if key.lower() == lowered:
                return text
        return None

    text = _lookup(BUILT_IN_PROMPTS)
    if text is None:
        try:
            text = _lookup(UserConfig.load().custom_prompts or {})
        except Exception:   # an unreadable ~/.idt/config.json only means "unknown"
            text = None
    return text


def is_custom_prompt(prompt_name: str, prompt_text: str) -> bool:
    """Whether a description was made with a prompt the user wrote, rather than a
    named prompt style.

    The command line stores the text it sent on every description, named style
    or not, and the bridge hands that to ImageDescriber as ``custom_prompt``, so
    "custom whenever there's text" called every CLI description custom. It's
    custom when there's text and the name is "custom" or empty, or the text isn't
    the named style's (including a name IDT doesn't know, whose text it can't
    check)."""
    text = (prompt_text or "").strip()
    if not text:
        return False
    name = (prompt_name or "").strip()
    if not name or name.lower() == "custom":
        return True
    named = _named_prompt_text(name)
    return named is None or named.strip() != text


def prompt_label(prompt_name: str, prompt_text: str) -> str:
    """What ImageDescriber shows after "Prompt:": "custom" for a prompt the user
    wrote (is_custom_prompt), else the style's name."""
    return "custom" if is_custom_prompt(prompt_name, prompt_text) else (prompt_name or "")


def _gui_desc_to_ws(d: dict) -> WorkspaceDescription:
    metadata = d.get("metadata") or {}
    input_tokens, output_tokens = gui_token_counts(d)

    metadata_context = metadata.get("prompt_context")

    # Everything GUI-specific not represented above is preserved verbatim.
    extra = {k: v for k, v in d.items() if k not in _DESC_CORE_GUI_KEYS}
    # token_usage/completion_tokens/metadata are restored explicitly below, so
    # keep them in extra to guarantee an exact round-trip.

    return WorkspaceDescription(
        id=d.get("id") or "",
        text=d.get("text", ""),
        provider=d.get("provider", ""),
        model=d.get("model", ""),
        prompt_name=d.get("prompt_style", ""),
        prompt_text=d.get("custom_prompt", ""),
        created=d.get("created", ""),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        metadata_context=metadata_context,
        detection_data=d.get("detection_data", []),
        finish_reason=d.get("finish_reason", ""),
        response_id=d.get("response_id", ""),
        extra=extra,
    )


def _ws_desc_to_gui(w: WorkspaceDescription) -> dict:
    out = {
        "id": w.id,
        "text": w.text,
        "model": w.model,
        "prompt_style": w.prompt_name,
        "created": w.created,
        "custom_prompt": w.prompt_text,
        "provider": w.provider,
        "detection_data": w.detection_data,
        "metadata": {},
        "finish_reason": w.finish_reason,
        "response_id": w.response_id,
    }
    # Restore GUI-only fields stashed in extra (metadata, token_usage,
    # completion_tokens, etc.).
    out.update(w.extra)
    # Make sure prompt_context lands back in metadata if that's where it came from
    if w.metadata_context and "prompt_context" not in out.get("metadata", {}):
        out.setdefault("metadata", {})
        out["metadata"]["prompt_context"] = w.metadata_context
    # A token_usage saved before #446 can carry prompt_tokens 0 (synthesized
    # by a reload when the real count was only in metadata). Repair it from
    # the count we now have, so nothing reading it later sees the 0.
    tu = out.get("token_usage")
    if (isinstance(tu, dict) and "prompt_tokens" in tu
            and not first_token_count(tu.get("prompt_tokens")) and w.input_tokens):
        output = first_token_count(tu.get("completion_tokens"), w.output_tokens, default=0)
        out["token_usage"] = {**tu, "prompt_tokens": w.input_tokens,
                              "completion_tokens": output,
                              "total_tokens": w.input_tokens + output}
    # If extra didn't carry token_usage but we have token counts, synthesize it
    if "token_usage" not in out and (w.input_tokens or w.output_tokens):
        out["token_usage"] = {
            "prompt_tokens": w.input_tokens or 0,
            "completion_tokens": w.output_tokens or 0,
            "total_tokens": (w.input_tokens or 0) + (w.output_tokens or 0),
        }
    return out


# --------------------------------------------------------------------------- #
# GUI workspace dict  ->  bundle                                                #
# --------------------------------------------------------------------------- #

class BundleExistsError(FileExistsError):
    """A new workspace was about to be written into a bundle that already exists. Writing it
    would replace that bundle's descriptions for the same pictures, so it's refused unless
    the caller passes existing="replace" after the person confirmed."""


def record_described_with(ws: Workspace, descriptions) -> None:
    """Record on ``ws`` the provider, model and prompt of the newest description a later
    `idt describe` could carry on with, as `idt describe` records after a run.

    ``descriptions`` are the image items' descriptions, as GUI dicts or ImageDescription
    objects (chats left out). A save from ImageDescriber recorded neither, so `idt
    describe` and `idt describe --showgui` on a workspace described only in ImageDescriber
    fell back to the configured default model, which may not be installed: "model
    'minicpm-v4.6' not found" in 4.9.2 acceptance testing. Descriptions from no known
    provider (written by hand) don't count as the model.

    The writing itself is Workspace.record_prompt and record_described_with, the same
    rules the command line records by. This only finds the newest description.
    """
    from .providers.registry import runs_on_command_line

    newest = None
    for d in descriptions:
        def get(key, _d=d):
            return _d.get(key) if isinstance(_d, dict) else getattr(_d, key, None)
        if not (get("text") or "").strip():
            continue
        provider = get("provider") or ""
        # Only a provider a later run can carry on with: not one typed by hand, and not
        # one only ImageDescriber runs (MLX), which would hide an earlier one that can.
        if not provider or not runs_on_command_line(provider):
            continue
        when = _when(get("created"))
        if newest is None or when >= newest[0]:
            # A picture Apple refused and then described with a fallback style records the
            # style it asked for in prompt_fallback_from: that's the prompt chosen.
            metadata = get("metadata") or {}
            prompt = metadata.get("prompt_fallback_from") or get("prompt_style") or ""
            newest = (when, provider, get("model") or "", prompt, get("custom_prompt") or "",
                      metadata.get("geocode"))       # None for descriptions before 4.9.2
    if newest:
        _, provider, model, prompt_name, prompt_text, geocode = newest
        ws.record_prompt(provider, prompt_name, prompt_text)
        ws.record_described_with(provider, model, geocode=geocode)


def _newest_with_text(descriptions: list) -> Optional[dict]:
    """The newest of one item's descriptions that has text, or None."""
    with_text = [d for d in descriptions if (d.get("text") or "").strip()]
    return max(with_text, key=lambda d: _when(d.get("created")), default=None)


def _when(created) -> float:
    """A description's time as a timestamp, for finding the newest. The command line
    stamps UTC with an offset and ImageDescriber local time without one, so comparing the
    text picked the wrong one for hours a day. A time that won't parse counts as oldest."""
    from datetime import datetime
    try:
        stamp = datetime.fromisoformat(str(created))
    except (TypeError, ValueError):
        return float("-inf")
    try:
        return stamp.timestamp()          # no offset: taken as local time, as ImageDescriber means
    except (OverflowError, OSError, ValueError):
        return float("-inf")


def _image_descriptions(items: dict):
    """Every description of the image items in a GUI workspace dict."""
    for key, item in items.items():
        if item.get("item_type", "image") == _CHAT_TYPE or str(key).startswith("chat:"):
            continue
        yield from item.get("descriptions") or []


def _norm_path(p) -> str:
    return os.path.normcase(os.path.abspath(str(p))) if p else ""


def merged_descriptions(workspace_dict: dict, target: Path) -> dict:
    """For each picture this GUI workspace shares with the saved workspace at ``target``,
    the descriptions saving into it should leave: the saved ones, each replaced by this
    workspace's copy where it has the same one (an edit), then this workspace's new ones.
    None is removed. Keyed like ``workspace_dict["items"]``; pictures it doesn't share,
    and chats, aren't in it.

    ImageDescriber applies this to the open workspace before saving with "merge" too, so a
    later Ctrl+S, which writes the window's descriptions, keeps the saved ones as well.
    """
    ws = Workspace.open(target)
    saved = {}
    for wi in ws.items():
        descs = [_ws_desc_to_gui(d) for d in wi.descriptions]
        for path in (ws.image_path(wi), wi.source_path):
            if path:
                saved[_norm_path(path)] = descs
    out = {}
    for key, item in (workspace_dict.get("items") or {}).items():
        if item.get("item_type", "image") == _CHAT_TYPE or str(key).startswith("chat:"):
            continue
        before = saved.get(_norm_path(item.get("file_path") or key))
        if not before:
            continue
        mine = list(item.get("descriptions") or [])
        mine_by_id = {d.get("id"): d for d in mine if d.get("id")}
        kept = [mine_by_id.pop(d.get("id"), d) if d.get("id") else d for d in before]
        kept_ids = {d.get("id") for d in kept if d.get("id")}
        out[key] = kept + [d for d in mine if not d.get("id") or d.get("id") not in kept_ids]
    return out


def gui_workspace_to_bundle(workspace_dict: dict, dest: Path,
                            copy_images: bool = True,
                            progress: Optional[Callable[[int, int, str], None]] = None,
                            *, existing: str) -> Workspace:
    """
    Write a GUI ImageWorkspace.to_dict() document to a .idtw bundle.
    Images referenced by each item are copied into the bundle; originals untouched.
    Chat items are written to the bundle's chats/ store.

    Args:
        progress: Optional callback invoked as progress(done, total, name) after
            each item is written.  Lets the GUI drive a progress dialog through
            what is otherwise a long silent loop.  Never called with total == 0.
        existing: What to do if a bundle is already at ``dest``. Every caller must say:
            "refuse" raises BundleExistsError (a new workspace never lands in another
            one), and "replace" writes into it (only after the person confirmed, or when
            it's the open workspace's own bundle), and "merge" saves into another
            workspace the person said Yes to: it adds this workspace's descriptions and
            folders to that one's and removes none. This is the one guard against a save
            silently erasing another workspace's descriptions (4.9.2 acceptance testing):
            it sits here so every save path has it, including ones added later.
    """
    if existing not in ("refuse", "replace", "merge"):
        raise ValueError(f'existing must be "refuse", "replace" or "merge", not {existing!r}')
    target = Workspace.bundle_path(dest)
    if existing == "refuse" and target.exists():
        raise BundleExistsError(f"A workspace already exists at {target}")
    merging = existing == "merge" and Workspace.is_bundle(target)
    items = workspace_dict.get("items") or {}
    if merging:
        # Yes to "Save into it?" from a workspace without descriptions used to blank the
        # other's descriptions of the same pictures, an edited one included (4.9.2
        # acceptance testing). Now nothing it has is removed.
        merged = merged_descriptions(workspace_dict, target)
        items = {key: ({**item, "descriptions": merged[key]} if key in merged else item)
                 for key, item in items.items()}
    ws = Workspace.open(dest)

    # Record this bundle's copy character so it round-trips and matches the CLI. A
    # merge keeps the other workspace's: its pictures are already stored its way.
    if not merging:
        ws.copy_originals = bool(copy_images)

    # Top-level manifest mapping
    dir_paths = workspace_dict.get("directory_paths") or []
    scan_recursive = workspace_dict.get("directory_scan_recursive") or {}
    sources = [
        {"path": p, "recursive": bool(scan_recursive.get(p, True))}
        for p in dir_paths
    ]
    if merging:
        mine = {_norm_path(s["path"]) for s in sources}
        sources = [s for s in (ws.sources or []) if _norm_path(s.get("path", "")) not in mine] + sources
    ws.sources = sources
    ws.batch_state = workspace_dict.get("batch_state")
    ws.cached_ollama_models = workspace_dict.get("cached_ollama_models")
    record_described_with(ws, _image_descriptions(items))
    ws.save_manifest()

    total = len(items)
    for done, (key, item) in enumerate(items.items(), start=1):
        item_type = item.get("item_type", "image")
        if item_type == _CHAT_TYPE or str(key).startswith("chat:"):
            _gui_chat_item_to_bundle(ws, key, item)
        else:
            _gui_image_item_to_bundle(ws, key, item, copy_images)
        if progress:
            progress(done, total, Path(str(key)).name)

    return ws


#: Item marks the command line keeps in a sidecar's ``extra`` that ImageDescriber
#: doesn't load: how a video's frames were extracted (reused only when it matches),
#: and the provider that declined or failed on a picture (left out, or tried last,
#: on the next run). A GUI save must keep them, or the next run re-extracts every
#: video and asks again about every declined picture.
_CLI_ITEM_MARKS = ("extraction", "extraction_short", "declined", "failed")
#: Marks that stop being true once the picture has a description.
_OUTCOME_MARKS = ("declined", "failed")


def _keep_cli_marks(extra: dict, old_extra: Optional[dict], described: bool) -> dict:
    """`extra` with the command line's marks carried over from the sidecar it replaces,
    less the outcome marks once the picture is described."""
    for key in _CLI_ITEM_MARKS:
        if key not in extra and key in (old_extra or {}):
            extra[key] = old_extra[key]
    if described:
        for key in _OUTCOME_MARKS:
            extra.pop(key, None)
    return extra


def _gui_image_item_to_bundle(ws: Workspace, file_path: str, item: dict,
                              copy_images: bool) -> None:
    src = Path(file_path)

    # If the image is already inside this bundle's images/ directory, update the
    # existing sidecar in-place so we preserve the original source_path and storage
    # type that the CLI recorded (avoids overwriting provenance on re-save).
    try:
        src.relative_to(ws.images_dir)
        existing = ws.get_item(src.name)
        if existing is not None:
            existing.is_missing = item.get("is_missing", False)
            existing.descriptions = [_gui_desc_to_ws(d) for d in item.get("descriptions", [])]
            if existing.descriptions:
                existing.active_description_id = existing.descriptions[-1].id
            existing.extra.update({k: v for k, v in item.items() if k not in _ITEM_CORE_GUI_KEYS})
            _keep_cli_marks(existing.extra, None, bool(existing.descriptions))
            ws.save_item(existing)
            return
    except ValueError:
        pass  # src is not inside this bundle's images/ dir — proceed normally

    is_missing = item.get("is_missing", False) or not src.exists()

    if copy_images and src.exists():
        wi = ws.add_image(src, subfolder=item.get("subfolder"), copy=True)
    elif src.exists():
        # Reference mode: record source path in a sidecar, don't copy the file.
        wi = WorkspaceItem(
            image=src.name,
            source_path=str(src),
            storage="reference",
            subfolder=item.get("subfolder"),
        )
    else:
        # File not on disk: register a missing sidecar.
        wi = WorkspaceItem(
            image=src.name,
            source_path=str(src),
            subfolder=item.get("subfolder"),
        )

    wi.item_type = item.get("item_type", "image")
    wi.parent_video = item.get("parent_video")
    wi.video_metadata = item.get("video_metadata")
    wi.download_url = item.get("download_url")
    wi.download_timestamp = item.get("download_timestamp")
    wi.alt_text = item.get("alt_text")
    wi.exif_datetime = item.get("exif_datetime")
    wi.file_mtime = item.get("file_mtime")
    wi.is_missing = is_missing
    wi.descriptions = [_gui_desc_to_ws(d) for d in item.get("descriptions", [])]
    if wi.descriptions:
        wi.active_description_id = wi.descriptions[-1].id
    # Preserve GUI-only item fields (batch state, extracted_frames, display_name…)
    # This picture's own sidecar only: get_item would search every subfolder for the
    # name, slow on a first save of a large library and liable to find another
    # picture of the same name.
    sidecar = ws._sidecar_path(src.name, item.get("subfolder"))
    previous = (WorkspaceItem.from_dict(json.loads(sidecar.read_text(encoding="utf-8")))
                if sidecar.exists() else None)
    wi.extra = _keep_cli_marks({k: v for k, v in item.items() if k not in _ITEM_CORE_GUI_KEYS},
                               previous.extra if previous else None, bool(wi.descriptions))
    ws.save_item(wi)


def _gui_chat_item_to_bundle(ws: Workspace, key: str, item: dict) -> None:
    chat_id = key.split("chat:", 1)[-1] if str(key).startswith("chat:") else key
    messages = [_ws_desc_to_gui(_gui_desc_to_ws(d)) for d in item.get("descriptions", [])]
    provider = model = ""
    if item.get("descriptions"):
        provider = item["descriptions"][0].get("provider", "")
        model = item["descriptions"][0].get("model", "")
    ws.save_chat({
        "id": chat_id,
        "name": item.get("display_name", "Chat"),
        "image": None,
        "provider": provider,
        "model": model,
        "messages": messages,
        "extra": {k: v for k, v in item.items() if k not in _ITEM_CORE_GUI_KEYS},
    })


# --------------------------------------------------------------------------- #
# bundle  ->  GUI workspace dict                                                #
# --------------------------------------------------------------------------- #

def bundle_to_gui_workspace_dict(ws: Workspace, progress=None) -> dict:
    """
    Build a GUI ImageWorkspace.to_dict()-shaped document from a bundle so the GUI
    can load it. Item file paths point at the bundle's image copies so the GUI
    displays the workspace's own images.

    ``progress(done, total, name)`` is passed to Workspace.items().
    """
    items: dict = {}

    for wi in ws.items(progress=progress):
        # For reference-mode items, point the GUI at the original file so it
        # can display the image without requiring a copy inside the bundle.
        gui_path = str(ws.image_path(wi))
        gui_item = {
            "file_path": gui_path,
            "item_type": wi.item_type,
            "descriptions": [_ws_desc_to_gui(d) for d in wi.descriptions],
            "subfolder": wi.subfolder,
            "parent_video": wi.parent_video,
            "video_metadata": wi.video_metadata,
            "download_url": wi.download_url,
            "download_timestamp": wi.download_timestamp,
            "alt_text": wi.alt_text,
            "exif_datetime": wi.exif_datetime,
            "file_mtime": wi.file_mtime,
            "is_missing": wi.is_missing,
        }
        gui_item.update(wi.extra)  # restore batch state, extracted_frames, etc.
        items[gui_path] = gui_item

    # Chats become chat items keyed "chat:<id>"
    for chat in ws.chats():
        cid = chat.get("id", "")
        key = f"chat:{cid}"
        descs = []
        for m in chat.get("messages", []):
            # messages are already GUI-shaped description dicts
            descs.append(m)
        chat_item = {
            "file_path": key,
            "item_type": _CHAT_TYPE,
            "display_name": chat.get("name", "Chat"),
            "descriptions": descs,
        }
        chat_item.update(chat.get("extra", {}))
        items[key] = chat_item

    # Reconstruct video→frame links for bundles created before the CLI recorded
    # parent_video / item_type="extracted_frame" in each sidecar.
    _reconstruct_video_frame_links(ws, items)

    return {
        "version": "3.0",
        "directory_path": ws.sources[0]["path"] if ws.sources else "",
        "directory_paths": [s["path"] for s in ws.sources],
        "directory_scan_recursive": {s["path"]: s.get("recursive", True) for s in ws.sources},
        "items": items,
        "chat_sessions": {},
        "imported_workflow_dir": None,
        "cached_ollama_models": ws.cached_ollama_models,
        "batch_state": ws.batch_state,
        "created": ws.created,
        "modified": ws.modified,
    }


def _reconstruct_video_frame_links(ws: Workspace, items: dict) -> None:
    """
    Detect extracted frames stored as item_type="image" with subfolder="frames/<Stem>"
    and no parent_video — produced by older CLI runs — and synthesize the proper
    video→frame relationship so the GUI tree can nest them correctly.

    For each unique video stem found, if no video item already exists, a placeholder
    video entry is inserted (is_missing=True, no image copy in the bundle).
    The frame items are updated to item_type="extracted_frame" with parent_video set.
    """
    import re
    _frame_sub = re.compile(r'^frames/(.+)$')

    # Collect unlinked frames grouped by video stem.
    unlinked: dict = {}  # stem -> [gui_path, ...]
    for gui_path, item in items.items():
        if (item.get("item_type", "image") == "image"
                and item.get("parent_video") is None
                and item.get("subfolder")):
            m = _frame_sub.match(item["subfolder"])
            if m:
                stem = m.group(1)
                unlinked.setdefault(stem, []).append(gui_path)

    if not unlinked:
        return

    for stem, frame_paths in unlinked.items():
        # Look for a video item already present (added by CLI after the fix).
        video_key = next(
            (k for k, v in items.items()
             if v.get("item_type") == "video" and Path(k).stem == stem),
            None,
        )
        if video_key is None:
            # Synthesize a placeholder video node.  Use the would-be bundle path as
            # a stable, unique key; is_missing=True since no file was copied.
            video_key = str(ws.images_dir / stem)
            items[video_key] = {
                "file_path": video_key,
                "item_type": "video",
                "descriptions": [],
                "subfolder": None,
                "parent_video": None,
                "video_metadata": None,
                "download_url": None,
                "download_timestamp": None,
                "alt_text": None,
                "exif_datetime": None,
                "file_mtime": None,
                "is_missing": True,
                "extracted_frames": sorted(frame_paths),
            }
        elif not items[video_key].get("extracted_frames"):
            items[video_key]["extracted_frames"] = sorted(frame_paths)

        for fp in frame_paths:
            items[fp]["item_type"] = "extracted_frame"
            items[fp]["parent_video"] = video_key


# --------------------------------------------------------------------------- #
# Writing one GUI item into an open bundle                                     #
# --------------------------------------------------------------------------- #

def _under(path: Path, folder: Path) -> bool:
    try:
        path.resolve().relative_to(folder.resolve())
        return True
    except ValueError:
        return False


def _same_file(a, b) -> bool:
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def sidecar_name_index(ws: Workspace) -> dict:
    """Sidecar file name -> [sidecar paths], from one walk of descriptions/.

    Pass it to gui_item_to_ws_item when converting many items: without it each
    item with no sidecar yet walks the whole tree, which is quadratic — 200 new
    frames against 5,000 sidecars took 5.7 s on the main thread.
    """
    index: dict = {}
    if ws.descriptions_dir.is_dir():
        for sidecar in ws.descriptions_dir.rglob("*.json"):
            index.setdefault(sidecar.name, []).append(sidecar)
    return index


def _find_ws_item(ws: Workspace, p: Path, subfolder: Optional[str],
                  index: Optional[dict] = None) -> Optional[WorkspaceItem]:
    """The bundle's sidecar for the GUI item at ``p``, or None if it has none yet.

    The sidecar at the item's own (subfolder, name) is taken as is. Failing
    that, the descriptions/ tree is searched by name, but a match is accepted
    only if it is the same image: two folders can each hold an ``IMG_0001.jpg``,
    and taking the first name match wrote one image's description into the
    other's sidecar, replacing its description.
    """
    direct = ws._sidecar_path(p.name, subfolder)
    if direct.exists():
        return ws.get_item(p.name, subfolder)
    if index is not None:
        candidates = index.get(f"{p.name}.json", [])
    elif ws.descriptions_dir.is_dir():
        candidates = ws.descriptions_dir.glob(f"**/{p.name}.json")
    else:
        return None
    for sidecar in candidates:
        try:
            wi = WorkspaceItem.from_dict(json.loads(sidecar.read_text(encoding="utf-8")))
        except Exception:
            continue
        if _same_file(ws.image_path(wi), p) or (
                wi.source_path and _same_file(wi.source_path, p)):
            return wi
    return None


def gui_item_to_ws_item(ws: Workspace, file_path: str, gui_item: dict,
                        index: Optional[dict] = None) -> WorkspaceItem:
    """Merge one GUI item dict into the bundle's sidecar for it (not yet saved).

    Updates the existing sidecar's descriptions and GUI extras when the bundle
    already holds the image, otherwise builds a reference item. The caller
    writes the result with ``ws.save_item``.
    """
    p = Path(file_path)
    subfolder = gui_item.get("subfolder")
    existing = _find_ws_item(ws, p, subfolder, index)
    extra = {k: v for k, v in gui_item.items() if k not in _ITEM_CORE_GUI_KEYS}
    descs = [_gui_desc_to_ws(d) for d in gui_item.get("descriptions", [])]

    if existing is not None:
        existing.item_type = gui_item.get("item_type", existing.item_type)
        existing.parent_video = gui_item.get("parent_video", existing.parent_video)
        if gui_item.get("video_metadata") is not None:
            existing.video_metadata = gui_item["video_metadata"]
        existing.descriptions = descs
        if existing.descriptions:
            existing.active_description_id = existing.descriptions[-1].id
        existing.is_missing = gui_item.get("is_missing", False)
        existing.extra.update(extra)
        _keep_cli_marks(existing.extra, None, bool(existing.descriptions))
        # ImageDescriber 4.6.0 and earlier recorded extracted frames as copied into
        # images/ without copying them. Correct the record when it is rewritten.
        # ImageDescriber saves only items that changed (#402), so for an untouched
        # frame that is the next change or full save (Save As); both readers fall
        # back to the frame in derived/ meanwhile, so nothing shows wrong.
        # Same scope as Workspace.image_path's fallback: only frames under this
        # bundle's derived/, never an image whose real copy has gone missing.
        if (existing.storage == "copy" and existing.item_type == "extracted_frame"
                and existing.source_path
                and not ws._image_copy_path(existing.image, existing.subfolder).exists()
                and _under(Path(existing.source_path), ws.derived_dir())
                and Path(existing.source_path).exists()):
            existing.storage = "reference"
        return existing

    wi = WorkspaceItem(
        image=p.name,
        source_path=str(p),
        storage="reference",
        subfolder=subfolder,
    )
    wi.item_type = gui_item.get("item_type", "image")
    wi.parent_video = gui_item.get("parent_video")
    wi.video_metadata = gui_item.get("video_metadata")
    wi.download_url = gui_item.get("download_url")
    wi.download_timestamp = gui_item.get("download_timestamp")
    wi.alt_text = gui_item.get("alt_text")
    wi.exif_datetime = gui_item.get("exif_datetime")
    wi.file_mtime = gui_item.get("file_mtime")
    wi.is_missing = gui_item.get("is_missing", False) or not p.exists()
    wi.descriptions = descs
    if wi.descriptions:
        wi.active_description_id = wi.descriptions[-1].id
    wi.extra = extra
    return wi


# --------------------------------------------------------------------------- #
# Saving descriptions as a batch produces them                                 #
# --------------------------------------------------------------------------- #

class BundleCheckpointWriter:
    """Writes each finished item to its bundle while a batch runs.

    A batch used to keep every description in memory until the whole run ended,
    so a crash hours into a 10,000-image run lost all of it. A full save
    rewrites one sidecar per item and takes minutes on a large workspace, far
    too slow to run per image. This writes only the item that just finished,
    on one background thread, and refreshes the manifest (batch_state, which
    resume reads) every ``manifest_every`` items or ``manifest_secs`` seconds.

    Ordering against a full save: every snapshot of GUI state — a checkpoint or
    a full save's ``to_dict()`` — takes a number from ``snapshot_seq()`` on the
    main thread when it is taken. A sidecar is written only when its snapshot
    is newer than the last one written for that item, checked under ``lock``,
    so a slow full save cannot put back an older copy of an item the writer
    has already saved, and the writer cannot overwrite a newer full save.
    """

    def __init__(self, manifest_every: int = 25, manifest_secs: float = 30.0):
        self.lock = threading.Lock()
        self.manifest_every = manifest_every
        self.manifest_secs = manifest_secs
        self._queue: queue.Queue = queue.Queue()
        self._seq = 0
        self._seq_lock = threading.Lock()
        self._written: dict = {}
        # Per bundle: sidecar_name_index, kept current as the writer saves.
        # Without it each new item (every extracted frame) walked all of
        # descriptions/: ~50 ms an item at 30,000 sidecars.
        self._indexes: dict = {}
        self._thread: Optional[threading.Thread] = None
        self._since_manifest = 0
        self._last_manifest = time.monotonic()
        self.items_written = 0
        self.last_error: Optional[str] = None

    # ----- snapshot ordering ----- #
    def snapshot_seq(self) -> int:
        """Number a snapshot of GUI state. Strictly increasing."""
        with self._seq_lock:
            self._seq += 1
            return self._seq

    def claim(self, bundle_path, file_path: str, seq: int) -> bool:
        """Call holding ``lock``: may a snapshot numbered ``seq`` write this item?

        A True answer is recorded, so call it only right before writing.
        """
        key = (str(Path(bundle_path)), str(file_path))
        if seq <= self._written.get(key, 0):
            return False
        self._written[key] = seq
        return True

    # Claimed like an item, so a queued job's batch_state, captured before a
    # full save wrote a newer one, can't put the old one back.
    MANIFEST_KEY = "\0manifest"

    def note_manifest(self, bundle_path) -> None:
        """Call holding ``lock`` after a full save writes the manifest from live
        state: jobs queued before now may no longer refresh it."""
        self.claim(bundle_path, self.MANIFEST_KEY, self.snapshot_seq())
        # The save may have added sidecars the writer's name index lacks.
        self._indexes.pop(str(Path(bundle_path)), None)

    # ----- queueing ----- #
    def enqueue_item(self, bundle_path, file_path: str, gui_item: dict,
                     batch_state: Optional[dict], seq: int) -> None:
        """Queue one item. ``gui_item`` and ``batch_state`` must be main-thread copies."""
        self._queue.put((Path(bundle_path), str(file_path), gui_item,
                         batch_state, seq))
        self._ensure_thread()

    def flush(self, timeout: Optional[float] = None) -> bool:
        """Wait until every queued write has finished. False on timeout."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while self._queue.unfinished_tasks:
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(0.02)
        return True

    def _ensure_thread(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(
                target=self._run, name="BundleCheckpointWriter", daemon=True)
            self._thread.start()

    # ----- writer thread ----- #
    def _run(self) -> None:
        while True:
            job = self._queue.get()
            try:
                self._handle(*job)
            except Exception as exc:  # one bad item must not stop the writer
                self.last_error = str(exc)
                logger.error(f"Checkpoint write failed: {exc}", exc_info=True)
            finally:
                self._queue.task_done()

    def _handle(self, bundle_path: Path, file_path, gui_item,
                batch_state, seq) -> None:
        # Never recreate a bundle that was moved or deleted mid-run:
        # Workspace.open() would silently make a fresh empty one.
        if not Workspace.is_bundle(bundle_path):
            return
        with self.lock:
            ws = Workspace(bundle_path)
            if self.claim(bundle_path, file_path, seq):
                key = str(bundle_path)
                index = self._indexes.get(key)
                if index is None:
                    index = self._indexes[key] = sidecar_name_index(ws)
                wi = gui_item_to_ws_item(ws, file_path, gui_item, index)
                ws.save_item(wi)
                written = ws._sidecar_path(wi.image, wi.subfolder)
                paths = index.setdefault(written.name, [])
                if written not in paths:
                    paths.append(written)
                self.items_written += 1
            self._since_manifest += 1
            due = (self._since_manifest >= self.manifest_every
                   or time.monotonic() - self._last_manifest >= self.manifest_secs)
            if not due:
                return
            if not self.claim(bundle_path, self.MANIFEST_KEY, seq):
                return        # older than the manifest on disk; next job retries
            # Re-read so settings a full save just wrote (defaults, models)
            # survive; _save_bundle holds this lock for its manifest write too.
            ws = Workspace.open(bundle_path)
            ws.batch_state = batch_state
            # Through the one writer, from this item's newest description: setting only the
            # flag left the factory defaults to be inherited if the app quit before its own
            # save (4.9.2 review). Only when that newest one is itself from a provider the
            # command line runs: otherwise an older description of this one picture could
            # put back a provider newer pictures have moved on from.
            newest = _newest_with_text(gui_item.get("descriptions") or [])
            if newest is not None:
                record_described_with(ws, [newest])
            ws.save_manifest()
            self._since_manifest = 0
            self._last_manifest = time.monotonic()
