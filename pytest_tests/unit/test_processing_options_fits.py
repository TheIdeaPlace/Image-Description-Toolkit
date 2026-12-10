"""Processing Options shows every control it can move focus to.

The dialog was a fixed 600 by 400. On the AI Model tab, the Prompt style list and the custom
prompt box were drawn below the window's edge: Tab still reached them, but a keyboard user saw
focus disappear (found in 4.9.2 acceptance testing). The dialog now sizes itself to its
tallest tab. This builds the real dialog, so it runs where windows can open (CI, the test VM).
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


@pytest.fixture(params=[1.0, 1.25], ids=["normal text", "text at 125%"])
def dialog(wx_app, request):
    """The dialog, built at normal text size and at 125%, and shown. A larger font makes text
    bigger the way display scaling does (fixed pixel minimums don't grow, so it understates
    scaling a little). On the Windows CI runner the old fixed 600 by 400 failed at normal
    text: the content needed 675 by 635."""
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
    dlg.Show()
    wx.Yield()
    yield dlg
    dlg.Destroy()
    frame.Destroy()


def _area(dialog):
    return wx.Display(max(wx.Display.GetFromWindow(dialog), 0)).GetClientArea()


def _pages(dialog):
    return [dialog.notebook.GetPage(i) for i in range(dialog.notebook.GetPageCount())]


def test_each_tab_shows_all_its_controls_when_the_screen_has_room(dialog):
    """Each tab's visible area holds everything its sizer lays out. When the screen is too
    small for that, the dialog is clamped and the tabs scroll instead; the next test covers
    that, and this one says it skipped rather than passing without checking."""
    width, height = dialog.GetSize()
    area = _area(dialog)
    if width >= area.width or height >= area.height:
        pytest.skip(f"dialog clamped to the {area.width}x{area.height} screen; see the scroll test")
    for page in _pages(dialog):
        needed = page.GetSizer().CalcMin()
        visible = page.GetClientSize()
        assert visible.width >= needed.width and visible.height >= needed.height, (
            f"{page.__class__.__name__} needs {needed.width}x{needed.height}, shows "
            f"{visible.width}x{visible.height}")


def test_a_window_too_short_for_its_content_scrolls_instead_of_cutting_off(dialog):
    """On a short screen (a laptop at large scaling) the window is clamped; every tab must
    then scroll to its whole content rather than hide its last controls."""
    dialog.SetMinSize(wx.DefaultSize)
    dialog.SetSize((600, 300))
    dialog.Layout()
    wx.Yield()
    for page in _pages(dialog):
        page.FitInside()
        needed = page.GetSizer().CalcMin()
        virtual = page.GetVirtualSize()
        assert virtual.height >= needed.height, (
            f"{page.__class__.__name__} can scroll to {virtual.height}, content needs {needed.height}")
        assert page.GetScrollPixelsPerUnit()[1] > 0, "the tab doesn't scroll vertically"


def test_never_smaller_than_600_by_400_or_bigger_than_the_screen(dialog):
    width, height = dialog.GetSize()
    area = wx.Display(max(wx.Display.GetFromWindow(dialog), 0)).GetClientArea()
    assert width >= min(600, area.width) and height >= min(400, area.height)
    assert width <= area.width and height <= area.height
