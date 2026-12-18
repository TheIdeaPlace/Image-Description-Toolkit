"""The exports agree (#464): the workspace CSV has every description, as the
text and HTML reports do, and one provider has one name everywhere ("claude",
where the command line used to record "anthropic").

Found in the 4.9.0 bug bash: CSV had one row per picture with only the active
description, and `combine` across CLI and ImageDescriber workspaces gave two
names for Claude.
"""
import argparse
import csv
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from idt_core.providers.registry import stored_name  # noqa: E402

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("given,stored", [
    ("anthropic", "claude"), ("Anthropic", "claude"), ("claude", "claude"),
    ("claude code", "claude-code"), ("Windows-AI", "windows-ai"), ("ollama", "ollama"),
    ("openai", "openai"), ("codex", "codex"), ("  someday-ai ", "someday-ai"), ("", ""),
])
def test_stored_name(given, stored):
    assert stored_name(given) == stored


def test_a_new_description_records_the_registry_name():
    from idt_core.workspace import WorkspaceDescription
    assert WorkspaceDescription.create("x", provider="anthropic").provider == "claude"


def test_an_older_description_reads_as_it_was_saved(tmp_path):
    """Loading doesn't rewrite what's stored; exports normalise instead."""
    from idt_core.workspace import WorkspaceDescription
    d = WorkspaceDescription.from_dict({"id": "1", "text": "x", "provider": "anthropic"})
    assert d.provider == "anthropic"


@pytest.fixture
def ws(tmp_path):
    from PIL import Image
    from idt_core.workspace import Workspace, WorkspaceDescription

    src = tmp_path / "Photos"
    src.mkdir()
    w = Workspace.create(tmp_path / "lib" / "trip", name="trip", copy_originals=False)
    p = src / "door.jpg"
    Image.new("RGB", (8, 8)).save(p, "JPEG")
    item = w.add_image(p, copy=False)
    first = WorkspaceDescription.create("A red door.", provider="ollama", model="moondream")
    second = WorkspaceDescription.create("A red door, closed.", provider="claude",
                                         model="claude-haiku-5-5")
    # Saved by an older command line, before names were made one.
    second.provider = "anthropic"
    item.add_description(first)
    item.add_description(second)
    item.active_description_id = first.id
    w.save_item(item)
    w.save_manifest()
    return w


def _csv_rows(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def test_csv_has_every_description_and_marks_the_active_one(ws):
    from idt_core.exporter import export_workspace_csv
    rows = _csv_rows(export_workspace_csv(ws))
    assert [(r["description"], r["description_number"], r["active"]) for r in rows] == [
        ("A red door.", "1", "yes"), ("A red door, closed.", "2", "no")]
    assert {r["description_count"] for r in rows} == {"2"}


def test_csv_text_and_html_have_the_same_descriptions(ws):
    from idt_core.exporter import (export_workspace_csv, export_workspace_html,
                                   export_workspace_txt)
    texts = {r["description"] for r in _csv_rows(export_workspace_csv(ws))}
    txt = export_workspace_txt(ws).read_text(encoding="utf-8")
    html = export_workspace_html(ws).read_text(encoding="utf-8")
    for text in texts:
        assert text in txt and text in html


def test_csv_names_an_older_anthropic_description_claude(ws):
    from idt_core.exporter import export_workspace_csv
    assert [r["provider"] for r in _csv_rows(export_workspace_csv(ws))] == ["ollama", "claude"]


def test_combine_names_claude_once(ws, tmp_path):
    from cli import main as cli_main

    # Make the anthropic description the active one, so combine shows it.
    item = ws.items()[0]
    item.active_description_id = item.descriptions[1].id
    ws.save_item(item)
    out = tmp_path / "all.csv"
    cli_main.cmd_combine(argparse.Namespace(directory=str(tmp_path / "lib"), output=str(out),
                                            format="csv", sort="file"))
    assert [r["provider"] for r in _csv_rows(out)] == ["claude"]


def test_show_json_names_an_older_anthropic_description_claude(ws, capsys):
    import json
    from cli import main as cli_main

    item = ws.items()[0]
    item.active_description_id = item.descriptions[1].id
    cli_main._print_item(item, argparse.Namespace(json_out=True))
    assert json.loads(capsys.readouterr().out)["provider"] == "claude"
