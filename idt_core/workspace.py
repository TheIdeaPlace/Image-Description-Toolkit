"""
Workspace — the unified `.idtw` bundle shared by the CLI and the GUI.

A workspace is a single self-contained directory the user names. It holds copies
of the images, their descriptions, chat sessions, and derived artifacts. Both
tools open and write the SAME bundle. The user's originals are never moved or
modified — they are copied in, and the source path is kept only as provenance.

See docs/design/unified-workspace.md for the full format reference.

Layout:
    MyTrip.idtw/
        manifest.json
        images/           copies of source images (collision-safe names)
        descriptions/     one <imagename>.json sidecar per image
        chats/            chat sessions not tied to a single image
        derived/          frames/, converted/, ... generated artifacts
        logs/
"""
from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .scanner import scan_images, is_image, is_video
try:
    from .config import DEFAULT_OLLAMA_MODEL
except ImportError:
    DEFAULT_OLLAMA_MODEL = "llama3.2-vision"

BUNDLE_EXT = ".idtw"
FORMAT_VERSION = "1.0"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


_LEADING_BLANK_LINES = re.compile(r"^(?:[ \t]*\r?\n)+")
#: One space before the first word, as moondream opens every answer: " The image shows".
#: Only one, so an indented code block or text picture (two or more) is kept as it is.
_ONE_LEADING_SPACE = re.compile(r"^ (?=\S)")


def tidy_description_text(text):
    """``text`` without the blank lines some models open with, a single space before
    the first word, or trailing whitespace (#424; the space was read out before every
    description without a place name in 4.9.2 testing). Deeper indentation on the first
    real line is kept, so an indented code block or text picture is not changed.
    Non-strings pass through unchanged."""
    if not isinstance(text, str):
        return text
    return _ONE_LEADING_SPACE.sub("", _LEADING_BLANK_LINES.sub("", text)).rstrip()


def _atomic_write_text(path: Path, text: str) -> None:
    """Write text to path crash-safely (temp file + rename)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except OSError:
        # The write or the rename failed (a full disk, a read-only or locked file):
        # don't leave a temp file behind in the workspace, as a failed save did (4.9.2
        # testing).
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


class WorkspaceManifestError(OSError):
    """A bundle's manifest.json is missing or unreadable, and the bundle has
    content, so it must not be silently recreated."""


#: How long to wait out a manifest that is missing or half-written: a
#: cloud-synced folder (OneDrive, iCloud) can hide a file briefly while it
#: syncs, and another IDT process may be mid-rename.
MANIFEST_WAIT_SECONDS = 5.0


def _has_bundle_content(path: Path) -> bool:
    """True if `path` holds anything a bundle writes besides its manifest."""
    for sub in ("descriptions", "images", "derived", "logs", "chats"):
        d = path / sub
        try:
            if d.is_dir() and any(d.iterdir()):
                return True
        except OSError:
            return True       # can't tell: assume content, never overwrite
    return False


def _read_manifest_patiently(manifest: Path) -> dict:
    """Read and parse manifest.json, retrying while it is missing or partial."""
    import time
    deadline = time.monotonic() + MANIFEST_WAIT_SECONDS
    while True:
        try:
            return json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            if time.monotonic() >= deadline:
                raise WorkspaceManifestError(
                    f"The workspace manifest {manifest} is missing or unreadable "
                    f"({exc}). The workspace was left unchanged; if it lives in a "
                    f"cloud-synced folder, let syncing finish and try again."
                ) from exc
            time.sleep(0.25)


#: Written into each video's frames folder: the source path of the video that
#: owns it. Lets a second video that maps to the same folder notice and use
#: its own, instead of clearing or overwriting the first one's frames.
FRAMES_OWNER_FILE = ".video"


def frames_relpath(video, subfolder: Optional[str] = None,
                   disambiguate: bool = False, salt: int = 0) -> str:
    """Where one video's frames go, relative to the bundle's derived/ folder.

    ``frames/<subfolder>/<stem>`` as a POSIX string, and also the subfolder of
    those frames' sidecars. Shared by the CLI and ImageDescriber so both lay a
    bundle out the same way. It used to be ``frames/<stem>`` alone, so two
    videos with the same name in different folders (IMG_0001.MOV from two
    months) shared one folder and one set of sidecars: one video's frames were
    deleted, or overwritten with the other's pictures and described as its own.

    ``disambiguate`` adds a short hash of the video's path, for the rare case
    of two videos that still collide (same folder and name, different
    extension or letter case). ``salt`` varies the hash when even that folder
    is taken (several cards mounted in turn at one drive letter); use
    choose_frames_relpath rather than calling this directly.
    """
    import hashlib
    video = Path(video)
    stem = video.stem
    if disambiguate:
        # Hash the resolved path, so the name doesn't depend on how the source
        # path happened to be typed.
        key = _same_path_key(video) + (f"#{salt}" if salt else "")
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]
        stem = f"{stem}_{digest}"
    parts = ["frames"]
    if subfolder and subfolder != ".":
        parts.append(Path(subfolder).as_posix())
    parts.append(stem)
    return "/".join(parts)


def _same_path_key(path) -> str:
    """Comparable form of a path: resolved, and case-folded where file systems
    are case-insensitive (Windows; macOS by default, where normcase does not)."""
    import sys
    key = os.path.normcase(os.path.realpath(str(path)))
    return key.lower() if sys.platform == "darwin" else key


def _file_size(path) -> Optional[int]:
    try:
        return Path(path).stat().st_size
    except OSError:
        return None


def _file_fingerprint(path) -> Optional[str]:
    """sha1 of the first and last 64 KB: tells two same-sized files apart
    (fixed-length dashcam or security-camera clips) cheaply, and survives a
    move or copy, which a modification time may not."""
    import hashlib
    try:
        with open(path, "rb") as fh:
            head = fh.read(65536)
            fh.seek(0, os.SEEK_END)
            end = fh.tell()
            fh.seek(max(0, end - 65536))
            tail = fh.read(65536)
    except OSError:
        return None
    return hashlib.sha1(head + b"|" + tail).hexdigest()


def _path_gone(path) -> bool:
    """True only if ``path`` definitely doesn't exist. Access denied or a
    device that isn't ready is not "gone". (Windows reports an unreachable
    share or unmapped drive as not found, so those count as gone; "moved"
    also needs the name, size and content fingerprint to match, so that is
    safe.)"""
    try:
        os.stat(path)
        return False
    except FileNotFoundError:
        return True
    except OSError:
        return False


def frames_dir_taken(frames_dir: Path, video) -> bool:
    """True if ``frames_dir`` belongs to a different video than ``video``.

    Different means a different path, or the same path holding a different
    file (another memory card mounted at the same drive letter: a different
    size). An owner that can't be found still holds its folder: an unplugged
    card or offline share looks exactly like a moved library from here, and
    freeing the folder let a same-named video overwrite its frames. A moved
    library extracts into new folders instead; nothing is overwritten.
    """
    try:
        text = (Path(frames_dir) / FRAMES_OWNER_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return False
    if not text:
        return False
    try:
        record = json.loads(text)
    except ValueError:
        record = {"path": text}          # first form: the path alone
    if not isinstance(record, dict) or not record.get("path"):
        return False
    size, recorded = _file_size(video), record.get("size")
    if _same_path_key(record["path"]) != _same_path_key(video):
        # The same video moved (a drive letter changed, a library was
        # relocated): its old path is gone and the name and size match.
        # Without this every moved video was re-extracted and re-described.
        # An offline card's video with another card's same-named video still
        # differs in size, so its frames stay protected.
        # The content fingerprint is required too: two different fixed-length
        # clips (dashcams, security cameras reusing FILE0001 across cards)
        # can match in name and size. A record without one is never "moved".
        fingerprint = record.get("fingerprint")
        moved = (_path_gone(record["path"])
                 and Path(record["path"]).name.lower() == Path(video).name.lower()
                 and size is not None and recorded is not None and size == recorded
                 and fingerprint is not None
                 and fingerprint == _file_fingerprint(video))
        return not moved
    return size is not None and recorded is not None and size != recorded


def choose_frames_relpath(derived_dir: Path, video, subfolder: Optional[str] = None,
                          force_hash: bool = False) -> str:
    """The frames folder (relative to derived/) for ``video``: the plain one if
    free or already its own, else the first free hashed variant. Every
    candidate is checked: a hashed folder can itself be taken by an earlier
    file at the same path (three cards in turn on one drive letter)."""
    if not force_hash:
        rel = frames_relpath(video, subfolder)
        if not frames_dir_taken(Path(derived_dir) / rel, video):
            return rel
    for salt in range(1000):
        rel = frames_relpath(video, subfolder, disambiguate=True, salt=salt)
        if not frames_dir_taken(Path(derived_dir) / rel, video):
            return rel
    raise RuntimeError(f"No free frames folder for {video}")


def claim_frames_dir(frames_dir: Path, video) -> None:
    """Create ``frames_dir`` and record ``video`` (path and size) as its owner."""
    frames_dir = Path(frames_dir)
    frames_dir.mkdir(parents=True, exist_ok=True)
    (frames_dir / FRAMES_OWNER_FILE).write_text(
        json.dumps({"path": os.path.abspath(str(video)), "size": _file_size(video),
                    "fingerprint": _file_fingerprint(video)}),
        encoding="utf-8")


def source_relative_subfolder(file_path, source_root) -> Optional[str]:
    """The `subfolder` key for a file discovered under `source_root`.

    THE single definition of that rule. The CLI (add_source_folder), the GUI's
    directory scan, and the GUI's folder rescan all call this — they used to
    each compute it inline and disagreed, which left CLI-made bundles with no
    top-level folder node in the GUI tree and so no working folder-scoped
    commands.

    The result is `file_path`'s parent relative to source_root's PARENT, so the
    source folder itself becomes the first path component:

        source_root  \\\\server\\photos\\2026\\05
        file         \\\\server\\photos\\2026\\05\\IMG_1.HEIC    -> "05"
        file         \\\\server\\photos\\2026\\05\\Day2\\IMG.jpg -> "05\\Day2"

    That leading component is what the GUI renders as the top-level folder node,
    and it is what `descriptions/` and `images/` mirror inside the bundle.

    Returns None — meaning "no folder node, sit at the tree root" — when
    file_path is not under source_root, or when file_path sits directly in a
    source_root that is itself a filesystem root (a drive or UNC share) and so
    has no name of its own.
    """
    file_path = Path(file_path)
    source_root = Path(source_root)
    try:
        relative = file_path.relative_to(source_root.parent)
    except ValueError:
        return None
    parent = str(relative.parent)
    return None if parent in ("", ".") else parent


# --------------------------------------------------------------------------- #
# Description — unified shape (superset of idt_core.Description and GUI's       #
# ImageDescription). See design doc §4.1.                                       #
# --------------------------------------------------------------------------- #

def _stored_provider_name(name: str) -> str:
    from .providers.registry import stored_name

    return stored_name(name)


@dataclass
class WorkspaceDescription:
    id: str
    text: str
    provider: str = ""
    model: str = ""
    prompt_name: str = ""
    prompt_text: str = ""
    created: str = field(default_factory=_now)
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    metadata_context: Optional[str] = None
    detection_data: list = field(default_factory=list)
    finish_reason: str = ""
    response_id: str = ""
    # Tool-specific fields preserved verbatim for lossless round-trips
    # (e.g. the GUI's per-description EXIF metadata dict and token_usage).
    extra: dict = field(default_factory=dict)

    @classmethod
    def create(cls, text: str, *, provider: str = "", model: str = "",
               prompt_name: str = "", prompt_text: str = "",
               input_tokens: Optional[int] = None, output_tokens: Optional[int] = None,
               metadata_context: Optional[str] = None) -> "WorkspaceDescription":
        return cls(
            id=str(uuid.uuid4()),
            # Some models open their answer with a line break; stored as is, the
            # editor and reports started with a blank line (#424).
            text=tidy_description_text(text),
            # The registry's name: the command line said "anthropic" where
            # ImageDescriber said "claude" for the same provider (#464).
            provider=_stored_provider_name(provider),
            model=model,
            prompt_name=prompt_name,
            prompt_text=prompt_text,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            metadata_context=metadata_context,
        )

    def to_dict(self) -> dict:
        d: dict = {
            "id": self.id,
            "text": self.text,
            "provider": self.provider,
            "model": self.model,
            "prompt_name": self.prompt_name,
            "prompt_text": self.prompt_text,
            "created": self.created,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
        }
        if self.metadata_context:
            d["metadata_context"] = self.metadata_context
        if self.detection_data:
            d["detection_data"] = self.detection_data
        if self.finish_reason:
            d["finish_reason"] = self.finish_reason
        if self.response_id:
            d["response_id"] = self.response_id
        if self.extra:
            d["extra"] = self.extra
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "WorkspaceDescription":
        # ImageDescriber before #446 saved token counts only in extra.metadata,
        # leaving input_tokens null or 0, so `idt stats` left out the input
        # cost. Read them from there when the field itself has nothing.
        gui_metadata = (d.get("extra") or {}).get("metadata") or {}
        return cls(
            id=d.get("id") or str(uuid.uuid4()),
            # Tidied on load too, so descriptions saved before #424 read
            # cleanly in the CLI and the HTML report.
            text=tidy_description_text(d.get("text", "")),
            provider=d.get("provider", ""),
            model=d.get("model", ""),
            prompt_name=d.get("prompt_name", d.get("prompt_style", "")),
            prompt_text=d.get("prompt_text", d.get("custom_prompt", "")),
            created=d.get("created", d.get("timestamp", _now())),
            input_tokens=first_token_count(d.get("input_tokens"),
                                           gui_metadata.get("input_tokens"),
                                           default=d.get("input_tokens")),
            output_tokens=first_token_count(d.get("output_tokens"),
                                            gui_metadata.get("output_tokens"),
                                            default=d.get("output_tokens")),
            metadata_context=d.get("metadata_context"),
            detection_data=d.get("detection_data", []),
            finish_reason=d.get("finish_reason", ""),
            response_id=d.get("response_id", ""),
            extra=d.get("extra", {}),
        )


def first_token_count(*candidates, default=None):
    """The first candidate that is a positive token count, else ``default``.

    A count of 0 is treated as missing: no request that describes an image
    or answers a chat turn uses no tokens, and the GUI wrote 0 where it had
    no figure.
    """
    for value in candidates:
        try:
            count = int(value)
        except (TypeError, ValueError):
            continue
        if count > 0:
            return count
    return default


# --------------------------------------------------------------------------- #
# WorkspaceItem — one image in the bundle and all its descriptions.            #
# --------------------------------------------------------------------------- #

@dataclass
class WorkspaceItem:
    image: str                 # bundle-internal filename in images/ (the KEY)
    source_path: str = ""      # original absolute path, provenance only
    storage: str = "copy"      # "copy" = bundle holds a copy | "reference" = original in place
    item_type: str = "image"   # image | video | extracted_frame | downloaded_image
    subfolder: Optional[str] = None

    converted: Optional[str] = None      # derived/ path used for AI (HEIC->JPEG)
    parent_video: Optional[str] = None
    video_metadata: Optional[dict] = None

    download_url: Optional[str] = None
    download_timestamp: Optional[str] = None
    alt_text: Optional[str] = None

    metadata: dict = field(default_factory=dict)
    exif_datetime: Optional[str] = None
    file_mtime: Optional[float] = None

    active_description_id: Optional[str] = None
    embedded_at: Optional[str] = None
    tags: list = field(default_factory=list)
    notes: str = ""
    is_missing: bool = False

    # Tool-specific fields not part of the core schema (e.g. GUI batch state),
    # preserved verbatim so a GUI<->bundle round-trip is lossless.
    extra: dict = field(default_factory=dict)

    descriptions: list = field(default_factory=list)  # list[WorkspaceDescription]

    # ----- properties ----- #
    @property
    def display_name(self) -> str:
        if self.source_path:
            return Path(self.source_path).name
        return self.image

    @property
    def described(self) -> bool:
        return len(self.descriptions) > 0

    @property
    def active_description(self) -> Optional[WorkspaceDescription]:
        if not self.descriptions:
            return None
        if self.active_description_id:
            for d in self.descriptions:
                if d.id == self.active_description_id:
                    return d
        return self.descriptions[-1]

    def add_description(self, desc: WorkspaceDescription) -> None:
        self.descriptions.append(desc)
        self.active_description_id = desc.id
        self.embedded_at = None  # a new description makes any prior embed stale

    # ----- serialization ----- #
    def to_dict(self) -> dict:
        d: dict = {
            "image": self.image,
            "source_path": self.source_path,
            "storage": self.storage,
            "item_type": self.item_type,
            "subfolder": self.subfolder,
            "converted": self.converted,
            "parent_video": self.parent_video,
            "video_metadata": self.video_metadata,
            "download_url": self.download_url,
            "download_timestamp": self.download_timestamp,
            "alt_text": self.alt_text,
            "metadata": self.metadata,
            "exif_datetime": self.exif_datetime,
            "file_mtime": self.file_mtime,
            "active_description_id": self.active_description_id,
            "embedded_at": self.embedded_at,
            "tags": self.tags,
            "notes": self.notes,
            "is_missing": self.is_missing,
            "descriptions": [d.to_dict() for d in self.descriptions],
        }
        if self.extra:
            d["extra"] = self.extra
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "WorkspaceItem":
        return cls(
            image=d["image"],
            source_path=d.get("source_path", ""),
            storage=d.get("storage", "copy"),
            item_type=d.get("item_type", "image"),
            subfolder=d.get("subfolder"),
            converted=d.get("converted"),
            parent_video=d.get("parent_video"),
            video_metadata=d.get("video_metadata"),
            download_url=d.get("download_url"),
            download_timestamp=d.get("download_timestamp"),
            alt_text=d.get("alt_text"),
            metadata=d.get("metadata", {}),
            exif_datetime=d.get("exif_datetime"),
            file_mtime=d.get("file_mtime"),
            active_description_id=d.get("active_description_id"),
            embedded_at=d.get("embedded_at"),
            tags=d.get("tags", []),
            notes=d.get("notes", ""),
            is_missing=d.get("is_missing", False),
            extra=d.get("extra", {}),
            descriptions=[WorkspaceDescription.from_dict(x) for x in d.get("descriptions", [])],
        )


# --------------------------------------------------------------------------- #
# Workspace — the bundle itself.                                              #
# --------------------------------------------------------------------------- #

@dataclass
class WorkspaceDefaults:
    provider: str = "ollama"
    model: str = DEFAULT_OLLAMA_MODEL
    prompt_name: str = "detailed"
    prompt_text: str = ""


class Workspace:
    """A `.idtw` bundle on disk. Open or create one, then add images and descriptions."""

    def __init__(self, path: Path):
        self.path = Path(os.path.abspath(path))
        self.name: str = self.path.stem
        self.created: str = _now()
        self.modified: str = self.created
        self.sources: list[dict] = []
        self.defaults = WorkspaceDefaults()
        self.batch_state: Optional[dict] = None
        self.cached_ollama_models: Optional[list] = None
        self.geocode_enabled: bool = False
        # Whether a run has recorded geocode_enabled. Before 4.9.2 ImageDescriber never
        # did, so False there can mean "geocoded, unrecorded"; only a known setting is
        # carried on to the next run.
        self.geocode_known: bool = False
        # Whether this workspace copies originals into images/ (self-contained) or
        # references them in place. Seeded from UserConfig at creation; a per-run
        # flag can override for a given run. See docs/design/image-handling-lifecycle.md.
        self.copy_originals: bool = False
        # True once at least one image has been successfully described.
        # Guards provider/model resolution so a failed run can't poison the defaults
        # for the next run (workspace provider is only honored when there ARE descriptions).
        self.has_any_descriptions: bool = False
        # Each entry: {"command": "idt describe ...", "timestamp": "..."}
        self.cli_commands: list = []
        # lazy index of source_path -> bundle image name, for idempotent adds
        self._source_index: Optional[dict] = None

    # ----- directory accessors ----- #
    @property
    def manifest_path(self) -> Path:
        return self.path / "manifest.json"

    @property
    def images_dir(self) -> Path:
        return self.path / "images"

    @property
    def descriptions_dir(self) -> Path:
        return self.path / "descriptions"

    @property
    def chats_dir(self) -> Path:
        return self.path / "chats"

    @property
    def logs_dir(self) -> Path:
        return self.path / "logs"

    def derived_dir(self, kind: str = "") -> Path:
        d = self.path / "derived"
        if kind:
            d = d / kind
        return d

    # ----- create / open ----- #
    @staticmethod
    def is_bundle(path: Path) -> bool:
        path = Path(path)
        return path.is_dir() and (path / "manifest.json").is_file()

    @classmethod
    def create(cls, path: Path, name: Optional[str] = None,
               copy_originals: bool = False) -> "Workspace":
        """Create a new bundle at path. Appends .idtw if missing."""
        path = Path(path)
        if path.suffix.lower() != BUNDLE_EXT:
            path = path.with_name(path.name + BUNDLE_EXT)
        path = Path(os.path.abspath(path))
        ws = cls(path)
        if name:
            ws.name = name
        ws.copy_originals = copy_originals
        path.mkdir(parents=True, exist_ok=True)
        for d in (ws.images_dir, ws.descriptions_dir, ws.chats_dir):
            d.mkdir(parents=True, exist_ok=True)
        ws._source_index = {}
        ws.save_manifest()
        return ws

    @classmethod
    def bundle_path(cls, path: Path) -> Path:
        """The folder ``open(path)`` reads or writes: ``path`` itself when it already is a
        bundle or ends in .idtw, otherwise ``path`` with .idtw added. Callers that must know
        whether a save would land in an existing bundle ask this, so their answer can't
        drift from where open() actually writes."""
        path = Path(path)
        if path.suffix.lower() != BUNDLE_EXT and not cls.is_bundle(path):
            path = path.with_name(path.name + BUNDLE_EXT)
        return Path(os.path.abspath(path))

    @classmethod
    def for_source(cls, workspace_root: Path, source: Path) -> Optional["Workspace"]:
        """The saved workspace in ``workspace_root`` that already describes ``source``, or
        None. It's the one named for the folder (where `idt describe` keeps it) whose
        sources include the folder; one of the same name made for another folder isn't it.

        `idt describe --showgui` uses this both to choose the provider and model, as
        `idt describe` does, and to open the workspace in ImageDescriber, so the two can't
        disagree about which workspace is meant."""
        import sys as _sys

        source = Path(source)
        if not source.name:
            return None
        candidate = cls.bundle_path(Path(workspace_root) / source.name)
        if not cls.is_bundle(candidate):
            return None
        try:
            ws = cls.open(candidate)
        except Exception:                                           # noqa: BLE001
            return None

        def norm(p) -> str:
            # Resolved, as the CLI and the GUI store source paths, and case-folded where
            # the file system usually ignores case (Windows, and macOS, where normcase
            # doesn't fold it).
            try:
                text = str(Path(p).resolve())
            except OSError:
                text = os.path.abspath(str(p))
            text = os.path.normcase(text).rstrip("\\/")
            return text.casefold() if _sys.platform in ("win32", "darwin") else text

        wanted = norm(source)
        if not any(norm(s.get("path", "")) == wanted for s in (ws.sources or []) if s.get("path")):
            return None
        return ws

    @classmethod
    def open(cls, path: Path) -> "Workspace":
        """Open an existing bundle, or create one if it does not exist yet."""
        path = cls.bundle_path(path)
        if not cls.is_bundle(path) and not _has_bundle_content(path):
            return cls.create(path)
        # A manifest missing from a bundle that has content is never replaced:
        # a fresh one -- default provider, no history -- over a workspace full
        # of descriptions is what an 11,559-image run in OneDrive got, because
        # a cloud-synced folder can hide a file for a moment while it syncs.
        data = _read_manifest_patiently(path / "manifest.json")
        ws = cls(path)
        ws.name = data.get("name", path.stem)
        ws.created = data.get("created", _now())
        ws.modified = data.get("modified", ws.created)
        ws.sources = data.get("sources", [])
        defs = data.get("defaults", {})
        ws.defaults = WorkspaceDefaults(
            provider=defs.get("provider", "ollama"),
            model=defs.get("model", DEFAULT_OLLAMA_MODEL),
            prompt_name=defs.get("prompt_name", "detailed"),
            prompt_text=defs.get("prompt_text", ""),
        )
        ws.has_any_descriptions = data.get("has_any_descriptions", False)
        ws.copy_originals = bool(data.get("copy_originals", False))
        ws.batch_state = data.get("batch_state")
        ws.cached_ollama_models = data.get("cached_ollama_models")
        ws.geocode_enabled = data.get("geocode_enabled", False)
        ws.geocode_known = bool(data.get("geocode_known", False))
        ws.cli_commands = data.get("cli_commands", [])
        return ws

    # ----- what the workspace was described with ----- #
    #
    # The one writer of self.defaults' provider, model and prompt, for the command line and
    # ImageDescriber alike. A later run carries on with them, so the two must record them by
    # the same rules. Each writing them its own way caused one bug after another: "claude"
    # vs "anthropic" (#454), a model sent to another provider (#454), whose default model it
    # was (#455), and in 4.9.2 an MLX workspace that stopped the command line, Windows AI's
    # "none" inherited as a prompt, and Apple's fallback style taken for the chosen prompt.

    def record_prompt(self, provider: str, prompt_name: str, prompt_text: str = "") -> None:
        """Record the prompt a run used, if the provider takes one. Windows AI takes none
        (its kinds of description are models), so a later provider would inherit "none"."""
        from .providers.registry import uses_prompt

        if not prompt_name or not uses_prompt(provider) or prompt_name.lower() == "none":
            return
        self.defaults.prompt_name = prompt_name
        self.defaults.prompt_text = prompt_text or ""

    def record_described_with(self, provider: str, model: Optional[str],
                              geocode: Optional[bool] = None) -> None:
        """Record the provider and model of a run that wrote descriptions, and whether it
        geocoded when that's known (ImageDescriber's descriptions say; the command line
        records its own setting before the run).

        has_any_descriptions means exactly that a run's provider and model are recorded
        here: it's how the command line knows to carry on with them rather than its
        configured default. So a provider only ImageDescriber runs (MLX) changes nothing.
        Recording it would make the command line refuse the workspace, and setting the flag
        without it handed every later run the factory defaults ("model 'minicpm-v4.6' not
        found", 4.9.2 review)."""
        from .providers.registry import capabilities_for, runs_on_command_line

        if not runs_on_command_line(provider):
            return
        self.has_any_descriptions = True
        self.defaults.provider = capabilities_for(provider).provider
        if model:
            self.defaults.model = model
        if geocode is not None:
            self.record_geocode(geocode)

    def record_geocode(self, enabled: bool) -> None:
        """Record whether a run geocoded, so the next run can carry it on."""
        self.geocode_enabled = bool(enabled)
        self.geocode_known = True

    # ----- manifest ----- #
    def save_manifest(self) -> None:
        self.modified = _now()
        data = {
            "format": "idtw",
            "version": FORMAT_VERSION,
            "name": self.name,
            "created": self.created,
            "modified": self.modified,
            "sources": self.sources,
            "defaults": {
                "provider": self.defaults.provider,
                "model": self.defaults.model,
                "prompt_name": self.defaults.prompt_name,
                "prompt_text": self.defaults.prompt_text,
            },
            "has_any_descriptions": self.has_any_descriptions,
            "copy_originals": self.copy_originals,
            "batch_state": self.batch_state,
            "cached_ollama_models": self.cached_ollama_models,
            "geocode_enabled": self.geocode_enabled,
            "geocode_known": self.geocode_known,
            "cli_commands": self.cli_commands or [],
        }
        _atomic_write_text(self.manifest_path, json.dumps(data, indent=2, ensure_ascii=False))

    # ----- image add ----- #
    def _build_source_index(self) -> dict:
        idx: dict = {}
        for item in self.items():
            if item.source_path:
                idx[item.source_path] = (item.image, item.subfolder)
        return idx

    def _image_copy_path(self, image_name: str, subfolder: Optional[str] = None) -> Path:
        """Path of an image's bundle copy in images/, mirroring source structure."""
        if subfolder and subfolder != ".":
            return self.images_dir / subfolder / image_name
        return self.images_dir / image_name

    def _unique_image_name(self, source_path: Path, subfolder: Optional[str]) -> str:
        """
        Pick the bundle key (filename) for a new source file.

        Because images/ and descriptions/ mirror the source subfolder structure,
        the (subfolder, name) pair is normally unique on its own — no flattening
        needed. The only way to collide is two *different* source roots contributing
        the same relative path; in that rare case we disambiguate with a counter so
        neither sidecar nor copy is silently overwritten.
        """
        base = source_path.name
        if not self._sidecar_path(base, subfolder).exists():
            return base
        stem, suffix = source_path.stem, source_path.suffix
        n = 1
        while self._sidecar_path(f"{stem}_{n}{suffix}", subfolder).exists():
            n += 1
        return f"{stem}_{n}{suffix}"

    def add_image(self, source_path: Path, subfolder: Optional[str] = None,
                  copy: Optional[bool] = None) -> WorkspaceItem:
        """
        Add a source image to the bundle and return its item. Idempotent: adding the
        same source path twice returns the existing item. The original is never modified.

        copy: True  -> copy the file into images/<subfolder>/ (storage="copy").
              False -> reference the original in place (storage="reference"), no copy.
              None  -> use this workspace's copy_originals setting.
        """
        source_path = Path(os.path.abspath(source_path))
        if self._source_index is None:
            self._source_index = self._build_source_index()

        existing = self._source_index.get(str(source_path))
        if existing:
            image_name, sub = existing
            return self.get_item(image_name, sub)

        if copy is None:
            copy = self.copy_originals

        bundle_name = self._unique_image_name(source_path, subfolder)

        if copy:
            dest = self._image_copy_path(bundle_name, subfolder)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_path, dest)  # copy2 preserves mtime; original untouched
            storage = "copy"
        else:
            storage = "reference"

        item = WorkspaceItem(
            image=bundle_name,
            source_path=str(source_path),
            storage=storage,
            item_type="video" if is_video(source_path) else "image",
            subfolder=subfolder,
        )
        self.save_item(item)
        self._source_index[str(source_path)] = (bundle_name, subfolder)
        return item

    def add_source_folder(self, folder: Path, recursive: bool = True,
                          include_videos: bool = False,
                          copy: Optional[bool] = None) -> list[WorkspaceItem]:
        """Scan a folder and add every image. Records the folder in manifest.sources.

        copy is passed through to add_image (None -> workspace copy_originals setting).
        """
        folder = Path(os.path.abspath(folder))
        added: list[WorkspaceItem] = []
        if recursive:
            paths = list(scan_images(folder, include_videos=include_videos))
        else:
            paths = sorted(
                p for p in folder.iterdir()
                if p.is_file() and (is_image(p) or (include_videos and is_video(p)))
            )
        for p in paths:
            added.append(
                self.add_image(p, subfolder=source_relative_subfolder(p, folder), copy=copy)
            )

        entry = {"path": str(folder), "recursive": recursive, "added": _now()}
        if not any(s.get("path") == str(folder) for s in self.sources):
            self.sources.append(entry)
        self.save_manifest()
        return added

    # ----- item persistence ----- #
    def _sidecar_path(self, image_name: str, subfolder: Optional[str] = None) -> Path:
        if subfolder and subfolder != ".":
            return self.descriptions_dir / subfolder / (image_name + ".json")
        return self.descriptions_dir / (image_name + ".json")

    def save_item(self, item: WorkspaceItem) -> None:
        _atomic_write_text(
            self._sidecar_path(item.image, item.subfolder),
            json.dumps(item.to_dict(), indent=2, ensure_ascii=False),
        )

    def get_item(self, image_name: str, subfolder: Optional[str] = None) -> Optional[WorkspaceItem]:
        p = self._sidecar_path(image_name, subfolder)
        if p.exists():
            return WorkspaceItem.from_dict(json.loads(p.read_text(encoding="utf-8")))
        if subfolder is None:
            # Caller doesn't know the subfolder — scan recursively (e.g. GUI bridge lookup)
            for p in self.descriptions_dir.glob(f"**/{image_name}.json"):
                try:
                    return WorkspaceItem.from_dict(json.loads(p.read_text(encoding="utf-8")))
                except Exception:
                    continue
        return None

    def items(self, progress=None) -> list[WorkspaceItem]:
        """Every item, read from its sidecar.

        ``progress(done, total, name)``, if given, is called as each sidecar is
        read. On a cold start a large bundle can take minutes here (12,906
        sidecars in a OneDrive folder took 95 seconds), so ImageDescriber reads
        it off the UI thread and shows the count.
        """
        if not self.descriptions_dir.is_dir():
            return []
        out: list[WorkspaceItem] = []
        paths = sorted(self.descriptions_dir.glob("**/*.json"))
        total = len(paths)
        for done, p in enumerate(paths, start=1):
            try:
                out.append(WorkspaceItem.from_dict(json.loads(p.read_text(encoding="utf-8"))))
            except Exception as exc:
                # One damaged description file mustn't stop the workspace
                # opening, but it mustn't vanish without a word either.
                import logging
                logging.getLogger(__name__).warning(
                    "Skipped a description file that couldn't be read: %s (%s)", p, exc)
            if progress is not None:
                progress(done, total, p.stem)
        return out

    def image_path(self, item: WorkspaceItem) -> Path:
        """Absolute path to the item's image (bundle copy or original reference)."""
        if item.storage == "reference" and item.source_path:
            return Path(item.source_path)
        copy_path = self._image_copy_path(item.image, item.subfolder)
        # ImageDescriber 4.6.0 and earlier recorded extracted video frames as
        # storage="copy" without copying them; they live at source_path under
        # this bundle's derived/frames/. Only that case: any other missing copy
        # is still reported missing rather than quietly using an original.
        if (item.item_type == "extracted_frame" and not copy_path.exists()
                and item.source_path):
            source = Path(item.source_path)
            try:
                source.resolve().relative_to(self.derived_dir().resolve())
            except ValueError:
                return copy_path
            if source.exists():
                return source
        return copy_path

    # ----- chats ----- #
    def save_chat(self, chat: dict) -> None:
        chat_id = chat.get("id") or f"chat_{uuid.uuid4().hex}"
        chat["id"] = chat_id
        self.chats_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(
            self.chats_dir / (chat_id + ".json"),
            json.dumps(chat, indent=2, ensure_ascii=False),
        )

    def chats(self) -> list[dict]:
        if not self.chats_dir.is_dir():
            return []
        out = []
        for p in sorted(self.chats_dir.glob("*.json")):
            try:
                out.append(json.loads(p.read_text(encoding="utf-8")))
            except Exception:
                continue
        return out

    def delete_chat(self, chat_id: str) -> None:
        p = self.chats_dir / (chat_id + ".json")
        if p.exists():
            p.unlink()

    def media_items(self) -> list["WorkspaceItem"]:
        """Items that can be AI-described: all items except video container entries."""
        return [i for i in self.items() if i.item_type != "video"]

    # ----- status ----- #
    def status(self) -> dict:
        all_items = self.media_items()
        n_described = sum(1 for i in all_items if i.described)
        return {
            "name": self.name,
            "path": str(self.path),
            "total": len(all_items),
            "described": n_described,
            "undescribed": len(all_items) - n_described,
            "sources": [s.get("path") for s in self.sources],
        }
