"""
gallery_exporter — HTML gallery export.

First the progress callback the GUI uses to drive its "Exporting gallery"
stage: a miscount would leave the progress bar stuck short of the end. Then the
page itself, issue by issue (#591 to #598). The viewer's script needs a browser,
so here only its markup and data are checked.
"""
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

import pytest

from idt_core import gallery_exporter

# The GUI data model lives in imagedescriber/
_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT / "imagedescriber"))


def _make_jpeg(path: Path, color=(90, 140, 210)):
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (16, 16), color).save(path, "JPEG")


@pytest.fixture
def described_items(tmp_path):
    """Three images, each carrying one description."""
    from data_models import ImageItem, ImageDescription

    src = tmp_path / "Photos"
    items = {}
    for n in range(3):
        p = src / f"img{n}.jpg"
        _make_jpeg(p)
        item = ImageItem(str(p))
        item.add_description(ImageDescription(
            text=f"Description {n}.", model="gpt-4o",
            prompt_style="detailed", provider="openai",
        ))
        items[str(p)] = item
    return items


def test_progress_callback_fires_per_image(described_items, tmp_path):
    calls = []
    result = gallery_exporter.export_gallery(
        described_items,
        {"output_dir": str(tmp_path / "out"), "title": "T"},
        progress=lambda done, total, name: calls.append((done, total, name)),
    )

    assert result["images_copied"] == 3
    assert [c[0] for c in calls] == [1, 2, 3]
    assert {c[1] for c in calls} == {3}
    assert calls[-1][0] == calls[-1][1]      # ends on an exact count
    assert all(c[2].endswith(".jpg") for c in calls)


def test_progress_callback_is_optional(described_items, tmp_path):
    """Omitting progress leaves behaviour unchanged."""
    result = gallery_exporter.export_gallery(
        described_items, {"output_dir": str(tmp_path / "out2"), "title": "T"}
    )
    assert result["images_copied"] == 3
    assert Path(result["output_file"]).exists()


def test_progress_counts_missing_sources_too(described_items, tmp_path):
    """A skipped (missing) file still advances the counter.

    Otherwise the bar would stall short of the total whenever a source file
    had been moved or deleted.
    """
    missing = next(iter(described_items))
    Path(missing).unlink()

    calls = []
    result = gallery_exporter.export_gallery(
        described_items,
        {"output_dir": str(tmp_path / "out3"), "title": "T"},
        progress=lambda done, total, name: calls.append(done),
    )

    assert result["images_skipped"] == 1
    assert result["images_copied"] == 2
    assert calls == [1, 2, 3]                # counter reached the total anyway


# --------------------------------------------------------------------------- #
# The page                                                                     #
# --------------------------------------------------------------------------- #

STYLES = ["card_grid", "photo_essay", "lightbox_grid", "simple_list"]
GRIDS = ["card_grid", "lightbox_grid"]


class _Page(HTMLParser):
    """The exported page's tags, headings and images, in order."""

    VOID = {"meta", "img", "br", "link", "input", "hr"}

    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.html = html
        self.tags = []              # (tag, attrs)
        self.headings = []          # (level, text)
        self.texts = {}             # class -> [text]
        self._stack = []
        self.feed(html)
        self.close()
        assert not self._stack, f"unclosed: {[t for t, _ in self._stack]}"

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append((tag, attrs))
        if tag not in self.VOID:
            self._stack.append((tag, attrs))
            if re.fullmatch("h[1-6]", tag):
                self.headings.append([int(tag[1]), ""])
            for name in (attrs.get("class") or "").split():
                self.texts.setdefault(name, []).append("")

    def handle_endtag(self, tag):
        opened, _ = self._stack.pop()
        assert opened == tag, f"</{tag}> closes <{opened}>"

    def handle_data(self, data):
        for tag, attrs in self._stack:
            if re.fullmatch("h[1-6]", tag):
                self.headings[-1][1] += data
            for name in (attrs.get("class") or "").split():
                self.texts[name][-1] += data

    def all(self, tag, **attrs):
        return [a for t, a in self.tags if t == tag
                and all(a.get(k.rstrip("_")) == v for k, v in attrs.items())]

    @property
    def data(self):
        return json.loads(re.search(
            r'<script type="application/json" id="gallery-data">(.*?)</script>', self.html, re.S)[1])


class _Workspace:
    """Builds workspace items the way ImageDescriber keeps them."""

    def __init__(self, tmp_path):
        self.root = tmp_path / "source"
        self.out = tmp_path / "gallery"
        self.items = {}

    def add(self, name, text="A red barn. Snow covers the roof.", folder=None, *, kind="image",
            make=True, metadata=None, **fields):
        from data_models import ImageItem, ImageDescription
        path = self.root.joinpath(*re.split(r"[\\/]", folder or ""), name)
        if make:
            path.parent.mkdir(parents=True, exist_ok=True)
            if make is True:
                _make_jpeg(path)
            else:
                make(path)
        item = ImageItem(str(path), kind)
        item.subfolder = folder
        for key, value in fields.items():
            setattr(item, key, value)
        for t in ([text] if isinstance(text, str) else text or []):
            item.add_description(ImageDescription(t, "m", "s", provider="claude", metadata=metadata))
        self.items[str(path)] = item
        return item

    def export(self, style="card_grid", **options):
        self.result = gallery_exporter.export_gallery(
            self.items, {"output_dir": str(self.out), "title": "T", "style": style, **options})
        return _Page((self.out / "index.html").read_text(encoding="utf-8"))

    def file(self, url):
        """The exported file a src or href on the page points to."""
        return self.out / unquote(url)


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setattr(gallery_exporter, "_READ_RETRY_DELAYS", (0, 0))
    return _Workspace(tmp_path)


def _size(path):
    from PIL import Image
    with Image.open(path) as img:
        return img.size


# ---- Thumbnails (#591) ----

def _photo(size, **save):
    from PIL import Image

    def make(path):
        Image.new(save.pop("mode", "RGB"), size, save.pop("color", "blue")).save(path, **save)
    return make


@pytest.mark.parametrize("style", GRIDS)
def test_the_grid_shows_thumbnails(ws, style):
    ws.add("big.jpg", make=_photo((1600, 1200)))
    ws.add("small.jpg", make=_photo((100, 50)))
    page = ws.export(style)
    images = page.all("img")
    assert [i["src"] for i in images] == ["thumbs/big.jpg", "thumbs/small.jpg"]
    assert [(i["width"], i["height"]) for i in images] == [("480", "360"), ("100", "50")]
    assert all(i["loading"] == "lazy" and i["decoding"] == "async" for i in images)
    assert _size(ws.out / "thumbs/big.jpg") == (480, 360)
    # What opens large is still the original, byte for byte.
    assert [p["src"] for p in page.data] == ["images/big.jpg", "images/small.jpg"]
    assert (ws.out / "images/big.jpg").read_bytes() == (ws.root / "big.jpg").read_bytes()


@pytest.mark.parametrize("style", ["photo_essay", "simple_list"])
def test_the_large_layouts_make_no_thumbnails(ws, style):
    ws.add("big.jpg", make=_photo((1600, 1200)))
    page = ws.export(style)
    (image,) = page.all("img")
    assert (image["src"], image["width"], image["height"]) == ("images/big.jpg", "1600", "1200")
    assert not (ws.out / "thumbs").exists()


def test_a_turned_photo_gets_an_upright_thumbnail(ws):
    """Orientation 6: stored on its side, its first row being the right edge."""
    from PIL import Image

    def make(path):
        img = Image.new("RGB", (800, 600), "blue")
        img.paste("red", (0, 0, 200, 600))          # left as stored: the top as shown
        exif = Image.Exif()
        exif[0x0112] = 6
        img.save(path, exif=exif, quality=95)
    ws.add("turned.jpg", make=make)
    page = ws.export()
    (image,) = page.all("img")
    assert (image["width"], image["height"]) == ("360", "480")
    with Image.open(ws.out / "thumbs/turned.jpg") as thumb:
        assert thumb.size == (360, 480)
        assert thumb.getpixel((180, 20))[0] > 200 and thumb.getpixel((180, 460))[2] > 200
        assert 0x0112 not in thumb.getexif()


@pytest.mark.parametrize("name, mode, color", [
    ("a.png", "RGBA", (255, 0, 0, 0)), ("a.png", "P", 1), ("a.png", "L", 90), ("a.png", "I;16", 40000),
    ("a.png", "LA", (90, 0)), ("a.bmp", "RGB", "red"), ("a.gif", "P", 1), ("a.jpg", "CMYK", (0, 0, 0, 0)),
])
def test_every_kind_of_picture_gets_a_jpeg_thumbnail(ws, name, mode, color):
    from PIL import Image
    ws.add(name, make=_photo((600, 300), mode=mode, color=color))
    page = ws.export()
    assert not ws.result["warnings"]
    (image,) = page.all("img")
    with Image.open(ws.file(image["src"])) as thumb:
        assert (thumb.format, thumb.mode, thumb.size) == ("JPEG", "RGB", (480, 240))
        if mode in ("RGBA", "LA", "CMYK"):          # see-through and no ink are both white
            assert min(thumb.getpixel((5, 5))) > 250
        if mode == "I;16":                          # 40000 of 65535, not clipped to white
            assert abs(thumb.getpixel((5, 5))[0] - 156) < 4


@pytest.mark.parametrize("style", STYLES)
def test_a_tiff_becomes_a_jpeg_that_browsers_show(ws, style):
    from PIL import Image
    ws.add("scan.tif", make=_photo((600, 300)))
    page = ws.export(style)
    link = page.all("a", class_="thumb") or [a for a in page.all("a") if "photo" in (a.get("class") or "")]
    assert link[0]["href"] == "images/scan.jpg"
    with Image.open(ws.out / "images/scan.jpg") as full:
        assert (full.format, full.size) == ("JPEG", (600, 300))
    assert "scan.tif" in page.html                  # still named for the user's own file


def test_a_heic_becomes_an_upright_jpeg(ws):
    pillow_heif = pytest.importorskip("pillow_heif")
    from PIL import Image
    pillow_heif.register_heif_opener()
    ws.add("IMG_1.HEIC", make=lambda p: Image.new("RGB", (640, 320), "green").save(p, format="HEIF"))
    page = ws.export()
    assert not ws.result["warnings"]
    assert page.data[0]["src"] == "images/IMG_1.jpg"
    assert _size(ws.out / "images/IMG_1.jpg") == (640, 320)
    assert _size(ws.out / "thumbs/IMG_1.jpg") == (480, 240)


def test_a_damaged_jpeg_is_warned_about_and_still_shown(ws):
    import random

    def make(path):
        from PIL import Image
        noise = Image.frombytes("RGB", (400, 300), random.Random(1).randbytes(400 * 300 * 3))
        noise.save(path, "JPEG")
        path.write_bytes(path.read_bytes()[:20000])
    ws.add("bad.jpg", make=make)
    page = ws.export()
    assert ws.result["images_copied"] == 1
    assert len(ws.result["warnings"]) == 1 and "bad.jpg is damaged" in ws.result["warnings"][0]
    assert page.all("img")[0]["src"] == "thumbs/bad.jpg"
    assert (ws.out / "thumbs/bad.jpg").exists()
    from PIL import ImageFile
    assert ImageFile.LOAD_TRUNCATED_IMAGES is False


def test_a_file_that_isnt_a_picture_falls_back_to_the_full_file(ws):
    ws.add("junk.jpg", make=lambda p: p.write_bytes(b"not a picture"))
    page = ws.export()
    assert len(ws.result["warnings"]) == 1 and "junk.jpg" in ws.result["warnings"][0]
    (image,) = page.all("img")
    assert image["src"] == "images/junk.jpg" and "width" not in image


def test_a_failed_read_is_tried_again(ws, monkeypatch):
    """OneDrive's online-only files fail with EINVAL while it downloads them."""
    ws.add("cloud.jpg")
    real, calls = Path.read_bytes, []

    def flaky(self):
        calls.append(self.name)
        if len(calls) < 3:
            raise OSError(22, "Invalid argument")
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", flaky)
    ws.export()
    assert ws.result["images_copied"] == 1 and not ws.result["warnings"]


def test_a_read_that_keeps_failing_skips_that_photo_only(ws, monkeypatch):
    ws.add("a.jpg")
    ws.add("b.jpg")
    real = Path.read_bytes

    def broken(self):
        if self.name == "a.jpg":
            raise OSError(22, "Invalid argument")
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", broken)
    page = ws.export()
    assert (ws.result["images_copied"], ws.result["images_skipped"]) == (1, 1)
    assert [p["name"] for p in page.data] == ["b.jpg"]


def test_thumbnails_and_converted_photos_carry_no_location(ws):
    from PIL import Image

    def make(path):
        exif = Image.Exif()
        exif.get_ifd(0x8825)[1] = "N"
        Image.new("RGB", (600, 300)).save(path, exif=exif)
    ws.add("a.jpg", make=make)
    ws.add("b.tif", make=make)
    ws.export()
    for made in ("thumbs/a.jpg", "thumbs/b.jpg", "images/b.jpg"):
        with Image.open(ws.out / made) as img:
            assert not dict(img.getexif())


# ---- The viewer and its links (#592, #593) ----

@pytest.mark.parametrize("style, css_class", [
    ("card_grid", "thumb"), ("lightbox_grid", "thumb"),
    ("photo_essay", "essay-photo"), ("simple_list", "entry-photo")])
def test_every_photo_links_to_its_full_size_file(ws, style, css_class):
    ws.add("a.jpg")
    ws.add("b.jpg")
    page = ws.export(style)
    links = page.all("a", class_=css_class)
    assert [a["href"] for a in links] == ["images/a.jpg", "images/b.jpg"]
    assert not any("aria-label" in a for a in links)        # the alt text names the link


def test_the_two_grids_share_one_viewer(ws):
    ws.add("a.jpg")
    for style in GRIDS:
        page = ws.export(style)
        assert gallery_exporter._VIEWER_HTML in page.html
        assert gallery_exporter._VIEWER_JS in page.html


def test_the_viewer_speaks_one_short_line(ws):
    ws.add("a.jpg")
    page = ws.export("lightbox_grid")
    assert [a.get("id") for t, a in page.tags if "aria-live" in a] == ["viewer-live"]
    assert not any("onclick" in a for _t, a in page.tags)
    assert "innerHTML" not in page.html
    for button in page.all("button"):
        if button.get("tabindex") == "-1":
            assert button["aria-hidden"] == "true"          # mouse duplicates of the toolbar


@pytest.mark.parametrize("style", ["photo_essay", "simple_list"])
def test_the_other_layouts_need_no_script(ws, style):
    ws.add("a.jpg")
    assert not ws.export(style).all("script")


def test_lightbox_descriptions_are_data_not_markup(ws):
    ws.add("a.jpg", "Two **red** barns.\n\n- <img src=x onerror=alert(1)>\n- </script><script>alert(1)")
    page = ws.export("lightbox_grid")
    assert page.data[0]["text"][0]["nodes"] == [
        ["p", "Two ", ["strong", "red"], " barns."],
        ["ul", ["li", "<img src=x onerror=alert(1)>"], ["li", "</script><script>alert(1)"]]]
    assert len(page.all("script")) == 2 and "onerror=alert(1)>" not in page.html


def test_card_grid_keeps_the_description_once(ws):
    """A 3,000-photo page is megabytes: the viewer copies the card's text."""
    ws.add("a.jpg", "A red barn. Snow covers every bit of the old roof.")
    page = ws.export()
    assert page.html.count("Snow covers every bit") == 1
    assert "text" not in page.data[0]


# ---- Alt text (#594) ----

@pytest.mark.parametrize("style", STYLES)
def test_alt_text_is_the_first_sentence(ws, style):
    ws.add("a.jpg", 'A sign says "Dad\'s <Grill>" & more. The grass is green.')
    ws.add("b.jpg", "   ")
    page = ws.export(style)
    assert [i["alt"] for i in page.all("img")] == ['A sign says "Dad\'s <Grill>" & more.', "b.jpg"]


@pytest.mark.parametrize("text, alt", [
    ("A barn.\n\n[Time: 8.12s]", "A barn."),
    ("## Description\n\nA **red** barn. More.", "A red barn."),
    ("**Overview**\n\nA barn.", "A barn."),
    ("## Only a heading", "Only a heading"),
    ("- a cooler\n- a blanket", "a cooler a blanket"),
    ("A view of St. Louis from the river. The arch is lit.", "A view of St. Louis from the river."),
    ("Madison, Wisconsin - A barn! Snow.", "Madison, Wisconsin - A barn!"),
])
def test_what_the_summary_takes(text, alt):
    from idt_core.description_text import strip_usage_line
    assert gallery_exporter._summary(strip_usage_line(text)) == alt


def test_long_alt_text_stops_at_a_word():
    alt = gallery_exporter._summary("A " + "wonderful " * 40 + "barn.")
    assert len(alt) <= gallery_exporter.ALT_LENGTH + 1
    assert alt.endswith("wonderful\u2026")


def test_alt_text_follows_the_chosen_description(ws):
    ws.add("a.jpg", ["Oldest words.", "Newest words."])
    for selection, alt in (("oldest", "Oldest words."), ("newest", "Newest words."), ("all", "Newest words.")):
        assert ws.export(description_selection=selection).all("img")[0]["alt"] == alt


# ---- Folders, order and names (#595) ----

def _headings(page, level):
    return [re.sub(r"\s+", " ", text) for n, text in page.headings if n == level]


@pytest.mark.parametrize("style", STYLES)
def test_one_section_per_folder_in_order(ws, style):
    ws.add("x.jpg", folder="Photos\\2005-2009 Camera (by month)\\2006-05 May")
    ws.add("x.jpg", folder="Photos\\Zoo")
    ws.add("x.jpg", folder="Photos\\2005-10 Halloween")
    for name in ("10.jpg", "2.jpg", "1.jpg"):
        ws.add(name, folder="Photos/2005-07 Fourth of July")
    ws.add("root.jpg", folder="Photos")
    page = ws.export(style)
    assert _headings(page, 2)[:5] == [
        "Photos 1 photo", "2005-07 Fourth of July 3 photos", "2005-10 Halloween 1 photo",
        "2006-05 May (Camera) 1 photo", "Zoo 1 photo"]
    assert [a["href"] for a in page.all("a") if a.get("href", "").startswith("#group")] == [
        f"#group-{n}" for n in range(1, 6)]
    assert [s["aria-labelledby"] for s in page.all("section")] == [f"group-{n}" for n in range(1, 6)]
    names = [unquote(i["src"]).split("/")[-1] for i in page.all("img")]
    assert names[1:4] == ["1.jpg", "2.jpg", "10.jpg"]
    # No level is skipped, and the grids have no heading per photo.
    levels = [n for n, _ in page.headings]
    assert all(b <= a + 1 for a, b in zip(levels, levels[1:]))
    assert (3 in levels) == (style not in GRIDS)


def test_the_same_name_in_two_folders_keeps_its_name(ws):
    ws.add("PICT0016.JPG", "One.", folder="A", make=_photo((40, 30), format="JPEG"))
    ws.add("PICT0016.JPG", "Two.", folder="B", make=_photo((60, 30), format="JPEG"))
    page = ws.export()
    assert [p["src"] for p in page.data] == ["images/A/PICT0016.JPG", "images/B/PICT0016.JPG"]
    assert [p["group"] for p in page.data] == ["A", "B"]
    assert [_size(ws.file(i["src"])) for i in page.all("img")] == [(40, 30), (60, 30)]


def test_names_with_spaces_apostrophes_and_hashes_load(ws):
    ws.add("it's #1 50%.jpg", folder="Bob & Ann's #2")
    page = ws.export()
    (image,), (link,) = page.all("img"), page.all("a", class_="thumb")
    assert link["href"] == "images/Bob%20%26%20Ann%27s%20%232/it%27s%20%231%2050%25.jpg"
    assert ws.file(link["href"]).exists() and ws.file(image["src"]).exists()


def test_two_files_that_would_share_a_name_both_survive(ws):
    ws.add("IMG_1.tif", "The scan.", make=_photo((40, 30)))
    ws.add("IMG_1.jpg", "The photo.", make=_photo((60, 30)))
    page = ws.export()
    sources = {p["alt"]: p["src"] for p in page.data}
    assert sorted(sources.values()) == ["images/IMG_1.jpg", "images/IMG_1_1.jpg"]
    assert _size(ws.file(sources["The scan."])) == (40, 30)
    assert _size(ws.file(sources["The photo."])) == (60, 30)


def test_a_path_too_long_for_windows_goes_without_its_folder(ws, monkeypatch):
    monkeypatch.setattr(gallery_exporter, "_MAX_PATH", len(str(ws.out)) + 40)
    ws.add("a.jpg", "One.", folder="A long folder name that goes on and on")
    ws.add("a.jpg", "Two.", folder="B long folder name that goes on and on")
    page = ws.export()
    assert [p["src"] for p in page.data] == ["images/a.jpg", "images/a_1.jpg"]
    assert len({p["group"] for p in page.data}) == 2        # still grouped by folder


def test_a_folder_cant_lead_out_of_the_gallery(ws):
    ws.add("a.jpg").subfolder = "..\\..\\up"
    assert ws.export().data[0]["src"] == "images/up/a.jpg"


def test_one_folder_needs_no_contents(ws):
    for n in range(8):
        ws.add(f"{n}.jpg")
    page = ws.export()
    assert not page.all("nav") and _headings(page, 2)[0] == "Photos 8 photos"
    assert "group" not in page.data[0]


@pytest.mark.parametrize("folders, labels", [
    (["P/2007 Videos", "P/Videos/2007 beach videos"], ["2007 Videos", "2007 beach videos"]),
    (["P/A/Day 1", "P/B/Day 1"], ["Day 1 (A)", "Day 1 (B)"]),
    (["P/X/Trip (a)/Day 1", "P/Y/Trip (a)/Day 1"], ["Day 1 (P / X / Trip (a))", "Day 1 (P / Y / Trip (a))"]),
    (["", "Trip"], ["Photos not in a folder", "Trip"]),
])
def test_folder_labels(folders, labels):
    parts = [gallery_exporter._path_parts(f) for f in folders]
    assert list(gallery_exporter._folder_labels(parts).values()) == labels


# ---- Video frames (#596) ----

@pytest.mark.parametrize("style", STYLES)
def test_frames_sit_together_under_their_video(ws, style):
    folder = "Photos\\2005-07 Fourth"
    video = "C:\\Photos\\2005-07 Fourth\\PICT0103.AVI"
    ws.add("a.jpg", folder=folder)
    ws.add("Z.jpg", folder=folder)
    for name in ("PICT0103_235.00s.jpg", "PICT0103_5.00s.jpg", "PICT0103_scene_0002_75.50s.jpg",
                 "PICT0103_0.00s.jpg"):
        ws.add(name, folder="frames/Photos/2005-07 Fourth/PICT0103", kind="extracted_frame",
               parent_video=video)
    page = ws.export(style)
    assert _headings(page, 2)[0] == "2005-07 Fourth 6 photos"
    assert "Stills from video PICT0103.AVI 4 stills" in _headings(page, 3)
    stills = [f"Still from video PICT0103.AVI, {when}" for when in
              ("at the start", "5 seconds in", "75.5 seconds in", "235 seconds in")]
    if style in GRIDS:
        assert [p.get("still") for p in page.data] == [None, None] + stills
    if style != "lightbox_grid":                    # it shows them in the viewer only
        assert page.texts["still"] == stills


def test_a_frame_without_its_video_uses_its_own_name(ws):
    """An older bundle: no parent_video, and frames/<name> with no folder."""
    ws.add("clip_12.00s.jpg", folder="frames/clip", kind="extracted_frame")
    ws.add("a.jpg")
    page = ws.export()
    assert page.texts["still"] == ["Still from video clip, 12 seconds in"]
    assert _headings(page, 2)[0] == "Photos 2 photos"


def test_an_older_frame_takes_its_videos_folder(ws):
    video = ws.add("clip.mov", None, folder="Trip", kind="video", make=False)
    ws.add("clip_1.00s.jpg", folder="frames/clip", kind="extracted_frame", parent_video=video.file_path)
    page = ws.export()
    assert _headings(page, 2)[0] == "Trip 1 photo"
    assert page.texts["still"] == ["Still from video clip.mov, 1 second in"]


def test_chats_and_videos_are_not_photos(ws):
    ws.add("a.jpg")
    ws.add("chat", "Hello", kind="chat", make=False)
    ws.add("clip.mov", "A described video.", kind="video", make=lambda p: p.write_bytes(b"x"))
    page = ws.export()
    assert len(page.data) == 1
    assert ws.result["warnings"] == ["Video, not a picture, left out: clip.mov"]


# ---- Dates and other metadata (#597) ----

def _dated(when="2005:07:04 12:00:00", camera=True):
    from PIL import Image

    def make(path):
        exif = Image.Exif()
        if when:
            exif.get_ifd(0x8769)[36867] = when
        if camera:
            exif[0x010F], exif[0x0110] = "Canon", "Canon PowerShot A95"
        Image.new("RGB", (40, 30)).save(path, exif=exif)
    return make


#: What ImageDescriber saves with a description (ImageMetadata.to_dict()).
RECORDED = {"datetime_iso": "2006-01-02T03:04:05", "date_from_exif": True, "city": "Madison",
            "state": "Wisconsin", "country": "United States", "latitude": 43.07, "longitude": -89.4,
            "camera_make": "Apple", "camera_model": "iPhone 14 Pro"}


@pytest.mark.parametrize("style", STYLES)
def test_nothing_empty_when_there_is_no_metadata(ws, style):
    ws.add("a.jpg")
    page = ws.export(style, include_metadata=True)
    assert "img-meta" not in page.texts
    assert not re.search(r"<(div|dl|p|span)[^>]*>\s*</\1>",
                         page.html.replace('<p id="viewer-status"></p>', "")
                         .replace('<div id="viewer-text"></div>', "")
                         .replace('<p class="visually-hidden" id="viewer-live" aria-live="polite"></p>', ""))


def test_the_date_shows_by_default_and_the_rest_does_not(ws):
    ws.add("a.jpg", make=_dated(None, camera=False), metadata=RECORDED)
    page = ws.export()
    assert page.texts["img-meta"] == ["Photo DateJanuary 2, 2006"]
    assert page.data[0]["date"] == "January 2, 2006"
    assert "Madison" not in page.html and "iPhone" not in page.html


def test_location_and_camera_when_asked_for(ws):
    """ImageDescriber's own names for them: the gallery used to look for others,
    so nothing was ever shown."""
    ws.add("a.jpg", make=_dated(None, camera=False), metadata=RECORDED)
    page = ws.export(include_metadata=True)
    assert page.data[0]["details"] == [["Location", "Madison, Wisconsin, United States"],
                                       ["Camera", "Apple iPhone 14 Pro"]]
    assert "43.07" not in page.html
    assert "img-meta" not in ws.export(include_date=False).texts


def test_a_description_without_metadata_takes_the_photos_own(ws):
    ws.add("a.jpg", make=_dated())
    page = ws.export(include_metadata=True)
    assert page.texts["img-meta"] == ["Photo DateJuly 4, 2005CameraCanon PowerShot A95"]


def test_the_cached_date_is_the_last_resort(ws):
    ws.add("a.png", exif_datetime="2005-07-04T10:00:00")
    assert ws.export().data[0]["date"] == "July 4, 2005"


def test_an_older_description_can_hold_the_metadata(ws):
    item = ws.add("a.jpg", ["First.", "Second."])
    item.descriptions[0].metadata = RECORDED
    item.descriptions[1].metadata = {}
    assert ws.export().data[0]["date"] == "January 2, 2006"


def test_a_files_own_time_is_not_a_photo_date(ws):
    ws.add("a.jpg", metadata={"datetime_iso": "2026-01-02T03:04:05", "date_from_exif": False})
    assert "date" not in ws.export().data[0]


def test_metadata_from_older_versions_still_shows(ws):
    ws.add("a.jpg", metadata={"datetime_str": "7/4/2005 1:00P", "location": {"town": "Monona"},
                              "camera": {"make": "Canon", "model": "A95", "lens": "wide"}})
    page = ws.export(include_metadata=True)
    assert page.texts["img-meta"] == ["Photo Date7/4/2005 1:00PLocationMononaCameraCanon A95, wide"]


# ---- The footer (#598) ----

@pytest.mark.parametrize("style", STYLES)
def test_the_footer_links_to_this_project(ws, style):
    from idt_core.updater import GITHUB_REPO
    ws.add("a.jpg")
    page = ws.export(style)
    assert f'<a href="https://github.com/{GITHUB_REPO}" rel="noopener">Image Description Toolkit</a>' in page.html
    assert "Dastari" not in page.html
