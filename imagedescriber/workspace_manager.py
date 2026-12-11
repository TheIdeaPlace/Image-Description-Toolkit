#!/usr/bin/env python3
"""
Workspace Manager for ImageDescriber

Naming and path utilities for .idtw workspace bundles.
"""

import sys
import re
from pathlib import Path
from typing import Optional
from datetime import datetime


def get_default_workspaces_root() -> Path:
    """Return the directory where bundles are saved by default.

    Delegates to UserConfig so the GUI honours the same workspace_root the CLI
    uses (`idt config --set workspace_root=...`). Without this the two silently
    disagree: the CLI would write to the configured root while the GUI kept
    using ~/Documents/idt.

    The default remains ~/Documents/idt. Bundles are always local, never on a
    read-only network share next to the source images.
    """
    # idt_core.config is listed in imagedescriber_wx.spec hiddenimports, so this
    # same import path works in both dev and frozen mode.
    try:
        from idt_core.config import UserConfig
        return UserConfig.load().workspace_root_path()
    except Exception:
        # A missing idt_core or a malformed ~/.idt/config.json must not stop the
        # GUI from saving; fall through to the built-in default.
        pass

    # Fallback only if idt_core is unavailable or unreadable.
    if sys.platform in ('win32', 'darwin'):
        return Path.home() / "Documents" / "idt"
    docs = Path.home() / "Documents"
    if docs.exists():
        return docs / "idt"
    return Path.home() / ".local" / "share" / "idt"


def get_next_untitled_name(workspace_root: Optional[Path] = None) -> str:
    """Return the next available 'Untitled' name, checking for .idtw bundles."""
    if workspace_root is None:
        workspace_root = get_default_workspaces_root()

    workspace_root.mkdir(parents=True, exist_ok=True)

    existing_numbers = set()
    for bundle in workspace_root.glob("Untitled*.idtw"):
        name = bundle.stem
        if name == "Untitled":
            existing_numbers.add(0)
        else:
            match = re.match(r'^Untitled\s+(\d+)$', name)
            if match:
                existing_numbers.add(int(match.group(1)))

    if 0 not in existing_numbers:
        return "Untitled"

    counter = 1
    while counter in existing_numbers:
        counter += 1
    return f"Untitled {counter}"


def bundle_path_for(parent: Path, name: str) -> Path:
    """The bundle folder a save under ``name`` in ``parent`` writes to. Asks Workspace itself,
    so it matches where Workspace.open writes: an existing bundle folder without .idtw is used
    as it is, and anything else gets .idtw added."""
    # idt_core.workspace is in the spec's hiddenimports, as idt_core.config is above.
    from idt_core.workspace import Workspace
    return Workspace.bundle_path(Path(parent) / name)


def bundle_exists(parent: Path, name: str) -> bool:
    """Whether saving under ``name`` would write into an existing bundle or folder. Saving
    there replaces the descriptions it holds for the same pictures, so callers must ask
    first (4.9.2 acceptance testing: Enter, Enter, Enter erased an earlier workspace)."""
    return bundle_path_for(parent, name).exists()


def unused_bundle_name(parent: Path, name: str) -> str:
    """``name`` if no bundle has it in ``parent``, otherwise ``name (2)``, ``name (3)`` and so
    on: the first free one."""
    base = name[:-5] if name.lower().endswith(".idtw") else name
    if not bundle_exists(parent, base):
        return base
    counter = 2
    while bundle_exists(parent, f"{base} ({counter})"):
        counter += 1
    return f"{base} ({counter})"


def existing_bundle_for_source(workspace_root: Path, source: Path):
    """The bundle in ``workspace_root`` named for ``source`` that already describes it, as
    ``(bundle_path, copies_originals)``, or None.

    ``idt describe --showgui`` resumes that bundle, as plain ``idt describe`` does, instead
    of making "Trip (2)" and describing everything again. A bundle of the same name made for
    a different folder isn't resumed.
    """
    from idt_core.workspace import Workspace
    import os

    if not source.name:
        return None
    candidate = bundle_path_for(workspace_root, source.name)
    if not Workspace.is_bundle(candidate):
        return None
    try:
        ws = Workspace.open(candidate)
    except Exception:                                               # noqa: BLE001
        return None

    def norm(p) -> str:
        # Resolved, as the CLI and the GUI store source paths, and case-folded where the
        # file system usually ignores case (Windows, and macOS, where normcase doesn't).
        try:
            text = str(Path(p).resolve())
        except OSError:
            text = os.path.abspath(str(p))
        text = os.path.normcase(text).rstrip("\\/")
        return text.casefold() if sys.platform in ("win32", "darwin") else text

    wanted = norm(source)
    if not any(norm(s.get("path", "")) == wanted for s in (ws.sources or []) if s.get("path")):
        return None
    return candidate, bool(ws.copy_originals)


def propose_workspace_name_from_url(url: str) -> str:
    """Generate a workspace name from a URL."""
    from urllib.parse import urlparse

    parsed = urlparse(url)
    domain = parsed.netloc or parsed.path
    domain = domain.replace('www.', '').split('/')[0].split('.')[0]
    safe_name = re.sub(r'[^\w\-]', '_', domain).strip('_')
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{safe_name}_{timestamp}"


def propose_workspace_name_from_directory(directory_path: Path) -> str:
    """Generate a workspace name from a directory path."""
    name = directory_path.name
    safe_name = re.sub(r'[^\w\-]', '_', name).strip('_')
    return safe_name[:50] if len(safe_name) > 50 else safe_name


def is_untitled_workspace(workspace_name: str) -> bool:
    """True if the name matches the Untitled / Untitled N pattern."""
    if workspace_name == "Untitled":
        return True
    return bool(re.match(r'^Untitled\s+\d+$', workspace_name))


def sanitize_workspace_name(name: str) -> str:
    """Return a filesystem-safe workspace name."""
    safe_name = re.sub(r'[<>:"/\\|?*]', '_', name).strip(' .')
    safe_name = safe_name[:100] if len(safe_name) > 100 else safe_name
    return safe_name or "workspace"
