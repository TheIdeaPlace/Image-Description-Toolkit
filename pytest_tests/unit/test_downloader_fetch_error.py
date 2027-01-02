"""WebImageDownloader says why a page couldn't be fetched."""
import pytest
import requests

from idt_core.downloader import WebImageDownloader, fetch_error_text


def _http_error(status, reason):
    response = requests.Response()
    response.status_code, response.reason = status, reason
    return requests.exceptions.HTTPError("failed", response=response)


@pytest.mark.parametrize("exc, expected", [
    (_http_error(403, "Forbidden"), "refused the request (403 Forbidden)"),
    (_http_error(429, "Too Many Requests"), "refused the request (429 Too Many Requests)"),
    (_http_error(404, "Not Found"), "returned an error (404 Not Found)"),
    (_http_error(500, None), "returned an error (500)"),
    (requests.exceptions.ConnectTimeout("x"), "took too long"),
    (requests.exceptions.SSLError("x"), "secure connection"),
    (requests.exceptions.ConnectionError("x"), "couldn't be reached"),
    (requests.exceptions.ConnectionError("Read timed out."), "took too long"),
    (requests.exceptions.ChunkedEncodingError("IncompleteRead"), "connection was lost"),
    (ValueError("odd"), "couldn't be downloaded (odd)"),
])
def test_fetch_error_text(exc, expected):
    assert expected in fetch_error_text(exc)


def test_a_failed_fetch_sets_fetch_error(tmp_path, monkeypatch):
    d = WebImageDownloader("https://example.com", tmp_path)
    assert d.fetch_error is None

    def refuse(*a, **k):
        raise _http_error(403, "Forbidden")
    monkeypatch.setattr(d._session, "get", refuse)
    assert d.download() == (0, 0)
    assert "403 Forbidden" in d.fetch_error


def test_idt_download_says_why_in_plain_words(tmp_path):
    """`idt download` against a local site that answers 403, as a real process."""
    import subprocess
    import sys
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from pathlib import Path

    class Refuse(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_error(403)

        def log_message(self, *a): pass

    server = HTTPServer(("127.0.0.1", 0), Refuse)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        root = Path(__file__).resolve().parents[2]
        done = subprocess.run(
            [sys.executable, str(root / "cli" / "main.py"), "download",
             f"http://127.0.0.1:{server.server_address[1]}/", str(tmp_path / "site")],
            capture_output=True, text=True, timeout=60)
    finally:
        server.shutdown()
        server.server_close()
    assert done.returncode == 1
    assert "refused the request (403 Forbidden)" in done.stderr
    assert "Traceback" not in done.stderr
