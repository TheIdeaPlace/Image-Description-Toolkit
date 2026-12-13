"""A failed save leaves no .tmp file in the workspace (4.9.2 build 5 testing: a save into a
read-only workspace left manifest.json.tmp behind)."""
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from idt_core import workspace as ws_mod  # noqa: E402

pytestmark = pytest.mark.unit


def test_a_failed_rename_removes_the_temp_file(tmp_path, monkeypatch):
    target = tmp_path / "manifest.json"

    def refuse(self, other):
        raise PermissionError(13, "Access is denied")
    monkeypatch.setattr(Path, "replace", refuse)

    with pytest.raises(PermissionError):
        ws_mod._atomic_write_text(target, "{}")
    assert list(tmp_path.iterdir()) == []


def test_a_good_write_leaves_only_the_file(tmp_path):
    target = tmp_path / "manifest.json"
    ws_mod._atomic_write_text(target, '{"a": 1}')
    assert [p.name for p in tmp_path.iterdir()] == ["manifest.json"]
    assert target.read_text(encoding="utf-8") == '{"a": 1}'
