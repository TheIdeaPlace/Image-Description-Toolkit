"""Commands used first, in a real ImageDescriberFrame with nothing open.

ImageDescriber starts with no workspace (``frame.workspace`` is None). Load From URL,
Save, Save As, Extract Video Frames and Describe Video all assumed there was one. Load
From URL said "Couldn't save nytimes_....idtw: 'NoneType' object has no attribute
'to_dict'" after the name was accepted. The earlier tests gave the frame a workspace
first, or started after the download, so none of them ran this path.

They open a wx frame: run them in the vmtest VM or on CI, not on a desktop.
"""
from __future__ import annotations

import io
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT), str(_ROOT / "imagedescriber")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

wx = pytest.importorskip("wx", reason="wxPython not installed in this environment")


@pytest.fixture(scope="module")
def _frame():
    import imagedescriber_wx
    app = wx.App.Get() or wx.App(False)
    f = imagedescriber_wx.ImageDescriberFrame()
    yield f
    f.Destroy()
    wx.SafeYield()
    assert app is not None       # kept alive for the module's tests


@pytest.fixture
def frame(_frame, monkeypatch, tmp_path):
    """The frame as it is at startup, saving into tmp_path/idt, every prompt accepted."""
    import imagedescriber_wx
    f = _frame
    root = tmp_path / "idt"
    root.mkdir()
    f.test_errors, f.test_infos, f.test_root = [], [], root
    monkeypatch.setattr(imagedescriber_wx, "show_error",
                        lambda *a, **k: f.test_errors.append(a[1:]))
    monkeypatch.setattr(imagedescriber_wx, "show_info",
                        lambda *a, **k: f.test_infos.append(a[1:]))
    monkeypatch.setattr(imagedescriber_wx, "show_warning", lambda *a, **k: None)
    monkeypatch.setattr(imagedescriber_wx, "get_default_workspaces_root", lambda: root)
    monkeypatch.setattr(f, "workspace", None)
    monkeypatch.setattr(f, "workspace_file", None)
    monkeypatch.setattr(f, "current_image_item", None)

    class DirDialog:
        def __init__(self, *a, **k): pass
        def ShowModal(self): return wx.ID_OK
        def GetPath(self): return str(root)
        def Destroy(self): pass

    class TextEntryDialog:
        def __init__(self, parent, message, caption="", value=""): self.value = value
        def ShowModal(self): return wx.ID_OK
        def GetValue(self): return self.value
        def Destroy(self): pass

    monkeypatch.setattr(wx, "DirDialog", DirDialog)
    monkeypatch.setattr(wx, "TextEntryDialog", TextEntryDialog)
    yield f
    f.clear_modified()


class Site:
    hold: threading.Event
    asked: threading.Event


@pytest.fixture
def site():
    """A web page on this PC with two pictures, one with alt text."""
    from PIL import Image

    def jpeg(color):
        out = io.BytesIO()
        Image.new("RGB", (64, 64), color).save(out, "JPEG")
        return out.getvalue()

    pages = {
        "/": ("text/html", b"<html><head><title>News</title></head><body>"
                           b"<img src='/one.jpg' alt='A red door'><img src='/two.jpg'>"
                           b"</body></html>"),
        "/one.jpg": ("image/jpeg", jpeg((200, 20, 20))),
        "/two.jpg": ("image/jpeg", jpeg((20, 20, 200))),
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            kind, body = pages.get(self.path, (None, b""))
            if self.path == "/one.jpg":
                asked.set()
                hold.wait(20)
            self.send_response(200 if kind else 403 if self.path == "/refused" else 404)
            self.send_header("Content-Type", kind or "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a): pass

    hold = threading.Event()         # cleared, the first picture doesn't arrive
    hold.set()
    asked = threading.Event()        # set once the first picture is requested
    Site.hold, Site.asked = hold, asked
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    hold.set()
    server.shutdown()
    server.server_close()


def _wait(done, what, timeout=30.0):
    end = time.monotonic() + timeout
    while not done():
        if time.monotonic() > end:
            pytest.fail(f"{what} didn't finish")
        wx.SafeYield()
        time.sleep(0.02)


def _accept_download_of(url, monkeypatch, process_after=False):
    import imagedescriber_wx

    class DownloadSettings:
        def __init__(self, *a, **k): pass
        def ShowModal(self): return wx.ID_OK
        def Destroy(self): pass
        def get_settings(self):
            return {"url": url, "min_width": 0, "min_height": 0, "max_images": 5,
                    "process_after": process_after, "preserve_alt_text": True}

    monkeypatch.setattr(imagedescriber_wx, "DownloadSettingsDialog", DownloadSettings)


def test_load_from_url_first_saves_a_workspace_and_downloads_into_it(
        frame, site, monkeypatch):
    """The reported failure, with the real save, the real downloader and a real page."""
    from idt_core.workspace import Workspace
    _accept_download_of(site, monkeypatch)
    assert frame.workspace is None

    frame.on_load_from_url(None)
    assert frame.test_errors == []
    assert frame.workspace_file is not None
    _wait(lambda: frame.test_infos or frame.test_errors, "the download")

    assert frame.test_errors == []
    assert "Downloaded 2 images" in str(frame.test_infos[0])
    bundle = Path(frame.workspace_file)
    assert bundle.parent == frame.test_root and Workspace.is_bundle(bundle)
    paths = [Path(p) for p in frame.workspace.items]
    assert len(paths) == 2
    assert all(bundle in p.parents and p.is_file() for p in paths)
    saved = "".join(s.read_text(encoding="utf-8")
                    for s in (bundle / "descriptions").rglob("*.json"))
    assert "A red door" in saved, "the download is saved in the workspace"
    assert frame.batch_progress_dialog is None
    assert frame._batch_active is False, "describing one picture updates the list again"


def test_a_site_that_refuses_the_download_is_an_error_not_zero_images(
        frame, site, monkeypatch):
    """nytimes.com answers 403. That ended as "Downloaded 0 images from URL"."""
    _accept_download_of(site + "refused", monkeypatch)
    frame.on_load_from_url(None)
    _wait(lambda: frame.test_infos or frame.test_errors, "the download")

    assert frame.test_infos == []
    assert len(frame.test_errors) == 1
    message = str(frame.test_errors[0])
    assert "refused the request (403 Forbidden)" in message and site in message
    assert frame.batch_progress_dialog is None and frame._batch_active is False
    assert frame.download_worker is None


def test_downloaded_pictures_go_on_to_processing(frame, site, monkeypatch):
    """The dialog's default: process after the download, from a window with nothing open."""
    import imagedescriber_wx
    started = []

    class Options:
        def __init__(self, *a, **k): pass
        def ShowModal(self): return wx.ID_OK
        def Destroy(self): pass
        def get_config(self):
            return {"provider": "ollama", "model": "m", "prompt_style": "narrative"}

    class Worker:
        def __init__(self, parent, paths, *a, **k): started.append(paths)
        def start(self): pass
        def is_alive(self): return False

    monkeypatch.setattr(imagedescriber_wx, "ProcessingOptionsDialog", Options)
    monkeypatch.setattr(imagedescriber_wx, "BatchProcessingWorker", Worker)
    monkeypatch.setattr(frame, "batch_worker", None)
    _accept_download_of(site, monkeypatch, process_after=True)
    frame.on_load_from_url(None)
    _wait(lambda: started or frame.test_infos or frame.test_errors, "the download")

    assert frame.test_errors == [] and frame.test_infos == []
    assert len(started) == 1 and len(started[0]) == 2
    assert frame._batch_active is True, "the list waits for the batch"
    frame._close_progress_dialog()


def test_a_running_download_refuses_other_jobs_and_stops(frame, site, monkeypatch):
    Site.hold.clear()
    _accept_download_of(site, monkeypatch, process_after=False)
    frame.on_load_from_url(None)
    window, worker = frame.batch_progress_dialog, frame.download_worker
    try:
        assert not window.pause_button.IsEnabled()
        assert "Stop downloading?" in window.stop_question
        frame.on_load_from_url(None)                   # a second download
        assert frame._refuse_workspace_change() is True
        assert len(frame.test_infos) == 2
        assert all("still being downloaded" in str(i) for i in frame.test_infos)
        assert frame.download_worker is worker and frame.batch_progress_dialog is window
        frame.test_infos.clear()
        # Stop while a picture is on its way, not while the page is still being read.
        _wait(Site.asked.is_set, "asking for the first picture")
        frame.on_stop_batch()                          # what the Stop button calls
        rows = [window.stats_list.GetString(i) for i in range(window.stats_list.GetCount())]
        assert any("finishing the current picture" in row for row in rows)
    finally:
        Site.hold.set()
    _wait(lambda: frame.test_infos or frame.test_errors, "stopping")

    assert frame.test_errors == []
    assert "Download stopped." in str(frame.test_infos[0])
    assert "Downloaded 1 images" in str(frame.test_infos[0]), "the one that arrived is kept"
    assert frame.batch_progress_dialog is None and frame._batch_busy_message() is None


def test_a_download_that_crashes_is_reported(frame, site, monkeypatch):
    import workers_wx

    def crash(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(workers_wx.WebImageDownloader, "download", crash)
    monkeypatch.setattr(Path, "home", lambda: frame.test_root)     # its crash log
    _accept_download_of(site, monkeypatch)
    frame.on_load_from_url(None)
    _wait(lambda: frame.test_errors, "the failure")
    assert "boom" in str(frame.test_errors[0])
    assert frame.batch_progress_dialog is None


@pytest.mark.parametrize("command", ["on_save_workspace", "on_save_workspace_as"])
def test_save_with_nothing_open_saves_an_empty_workspace(frame, command):
    from idt_core.workspace import Workspace
    getattr(frame, command)(None)
    assert frame.test_errors == []
    assert Workspace.is_bundle(Path(frame.workspace_file))
    assert frame.workspace is not None and not frame.workspace.items


@pytest.mark.parametrize("command, dialog", [
    ("on_extract_video", "VideoExtractionDialog"),
    ("on_describe_video", "ProcessingOptionsDialog"),
])
def test_a_video_command_with_nothing_open_adds_the_chosen_video(
        frame, tmp_path, monkeypatch, command, dialog):
    import imagedescriber_wx
    video = str(tmp_path / "clip.mp4")
    Path(video).write_bytes(b"")
    opened = []

    class Cancelled:
        def __init__(self, *a, **k): opened.append(dialog)
        def ShowModal(self): return wx.ID_CANCEL
        def Destroy(self): pass

    monkeypatch.setattr(imagedescriber_wx, "open_file_dialog", lambda *a, **k: video)
    monkeypatch.setattr(imagedescriber_wx, dialog, Cancelled)
    for needed in ("VideoProcessingWorker", "VideoDescriptionWorker", "cv2"):
        if not getattr(imagedescriber_wx, needed, None):
            monkeypatch.setattr(imagedescriber_wx, needed, object(), raising=False)

    getattr(frame, command)(None)

    assert frame.test_errors == []
    assert list(frame.workspace.items) == [video]
    assert opened == [dialog], "it goes on to the options"
