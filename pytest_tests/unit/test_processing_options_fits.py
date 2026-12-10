"""Processing Options shows every control it can move focus to.

The dialog was a fixed 600 by 400. On the AI Model tab, the Prompt style list and the custom
prompt box were drawn below the window's edge: Tab still reached them, but a keyboard user saw
focus disappear (found in 4.9.2 acceptance testing). The dialog now sizes itself to its
tallest tab. This opens the real dialog, so it runs where windows can open (CI, the test VM).
"""

import os
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT), str(_ROOT / "imagedescriber")):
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


@pytest.fixture(scope="module")
def wx_app():
    app = wx.App()
    yield app
    app.Destroy()


@pytest.fixture(params=[1.0, 1.75], ids=["normal text", "text at 175%"])
def dialog(wx_app, request):
    """The dialog, built at normal text size and at 175%. A runner's display is usually at
    100% scaling, where the old fixed 600 by 400 happened to fit; on a PC at 150% or more it
    cut controls off. A larger font makes every control bigger the same way scaling does."""
    import dialogs_wx

    scale = request.param

    class Scaled(dialogs_wx.ProcessingOptionsDialog):
        def init_ui(self):
            if scale != 1.0:
                font = self.GetFont()
                font.SetFractionalPointSize(font.GetFractionalPointSize() * scale)
                self.SetFont(font)
            super().init_ui()

    frame = wx.Frame(None)
    dlg = Scaled({"default_provider": "ollama"}, cached_ollama_models=["moondream:latest"],
                 parent=frame)
    yield dlg
    dlg.Destroy()
    frame.Destroy()


def _focusable(window):
    for child in window.GetChildren():
        if child.IsShown() and child.AcceptsFocus():
            yield child
        yield from _focusable(child)


@pytest.mark.parametrize("page", [0, 1])
def test_every_focusable_control_on_each_tab_is_inside_the_dialog(dialog, page):
    dialog.notebook.SetSelection(page)
    dialog.Layout()
    wx.Yield()
    client = dialog.GetClientRect()
    panel = dialog.notebook.GetPage(page)
    outside = []
    for control in _focusable(panel):
        rect = control.GetScreenRect()
        top_left = dialog.ScreenToClient(rect.GetTopLeft())
        bottom_right = dialog.ScreenToClient(rect.GetBottomRight())
        if not (client.Contains(top_left) and client.Contains(bottom_right)):
            outside.append(f"{control.GetName()} {control.__class__.__name__} at {top_left}..{bottom_right}")
    assert not outside, f"drawn outside the {client.width}x{client.height} dialog: {outside}"


def test_the_window_is_at_least_as_big_as_its_content_needs(dialog):
    """Unless the screen itself is too small."""
    needed = dialog.GetSizer().CalcMin()
    client = dialog.GetClientSize()
    area = wx.Display(max(wx.Display.GetFromWindow(dialog), 0)).GetClientArea()
    if needed.height < area.height - 80 and needed.width < area.width - 40:
        assert client.width >= needed.width and client.height >= needed.height, (
            f"content needs {needed.width}x{needed.height}, window client is "
            f"{client.width}x{client.height}")


def test_never_smaller_than_600_by_400_or_bigger_than_the_screen(dialog):
    width, height = dialog.GetSize()
    area = wx.Display(max(wx.Display.GetFromWindow(dialog), 0)).GetClientArea()
    assert width >= min(600, area.width) and height >= min(400, area.height)
    assert width <= area.width and height <= area.height
