"""The About box is plain text in a read-only text box that screen readers can read.

It was a wxHtmlWindow, which exposed only its name: JAWS read "ImageDescriber, version 4.9.2"
and nothing else, and NVDA a cut-off scrap (4.9.2 acceptance testing).
"""

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

wx = pytest.importorskip("wx", reason="wxPython not installed in this environment")

from shared.wx_common import about_text  # noqa: E402

pytestmark = pytest.mark.unit


def test_every_part_is_in_reading_order():
    text = about_text("ImageDescriber", "4.9.2",
                      "AI-Powered Image Description GUI\n\nFeatures:\n• AI providers: Ollama, OpenAI",
                      developers=["Kelly Ford"], website="https://example.com")
    order = ["ImageDescriber", "Version 4.9.2", "Features:", "• AI providers: Ollama, OpenAI",
             "Developed by: Kelly Ford", "Website: https://example.com", "License:"]
    positions = [text.index(part) for part in order]
    assert positions == sorted(positions)
    assert "<" not in text, "no HTML left in plain text"


def test_the_dialog_uses_a_read_only_text_box_not_an_html_view():
    source = (_ROOT / "shared" / "wx_common.py").read_text(encoding="utf-8")
    about = source[source.index("def show_about_dialog"):source.index("def about_text")]
    assert "wx.html.HtmlWindow(" not in about and "import wx.html" not in about
    assert "wx.TE_MULTILINE | wx.TE_READONLY" in about
    assert 'name=f"About {app_name}"' in about, "named by its label, not its content"
