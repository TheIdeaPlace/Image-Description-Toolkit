"""`idt combine`: TSV keeps each record on one line (#462), and --sort date
sorts by when the photo was taken (#463).

Found in the 4.9.0 bug bash: 89 records came out of `--format tsv` as 1,054
lines, so the help's own `| sort -k3` example mangled them; and `--sort date`
sorted by the geocoded place name, else by when the description was made.
"""
import argparse
import csv
import io
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from cli import main as cli_main  # noqa: E402

pytestmark = pytest.mark.unit

TEXT = ('A sign reads "Open".\n\nBelow it, a\tbench and a path\\trail.\r\nThe end.')


def _photo(folder: Path, name: str, taken=None, mtime=None) -> Path:
    from PIL import Image

    path = folder / name
    img = Image.new("RGB", (8, 8), (10, 120, 200))
    if taken:
        exif = Image.Exif()
        exif[0x8769] = {0x9003: taken}          # ExifIFD: DateTimeOriginal
        img.save(path, "JPEG", exif=exif.tobytes())
    else:
        img.save(path, "JPEG")
    if mtime is not None:
        import os
        os.utime(path, (mtime, mtime))
    return path


@pytest.fixture
def library(tmp_path):
    """One CLI workspace (dates from metadata, as `idt describe` records them)
    and one item the way ImageDescriber records its date (exif_datetime)."""
    from idt_core.metadata import MetadataExtractor
    from idt_core.workspace import Workspace, WorkspaceDescription

    src = tmp_path / "Photos"
    src.mkdir()
    ws = Workspace.create(tmp_path / "lib" / "cli", name="cli", copy_originals=False)
    plan = [
        # name, EXIF date, described at (UTC)
        ("summer.jpg", "2024:07:04 18:00:00", "2026-12-01T09:00:00+00:00"),
        ("winter.jpg", "2023:01:15 08:30:00", "2026-12-03T09:00:00+00:00"),
        ("undated.png", None, "2026-11-01T09:00:00+00:00"),
    ]
    for name, taken, made in plan:
        path = _photo(src, name, taken)
        item = ws.add_image(path, copy=False)
        if taken:
            item.metadata = MetadataExtractor().extract(path).to_dict()
        desc = WorkspaceDescription.create(f"{name}: {TEXT}", provider="claude",
                                           model="claude-haiku-5-5")
        desc.created = made
        item.add_description(desc)
        ws.save_item(item)
    ws.save_manifest()

    # ImageDescriber: its MetadataExtractor result is saved with the
    # description, which a bundle keeps in the description's extra.
    from idt_core.gui_bridge import gui_workspace_to_bundle
    spring = _photo(src, "spring.jpg")
    gui_workspace_to_bundle(
        {"directory_paths": [str(src)], "items": {str(spring): {
            "file_path": str(spring), "item_type": "image", "descriptions": [{
                "id": "1", "text": "spring.jpg: blossoms.", "model": "claude-haiku-5-5",
                "prompt_style": "narrative", "created": "2026-12-02T09:00:00",
                "provider": "claude",
                "metadata": {"datetime_iso": "2025-04-10T12:00:00",
                             "date_from_exif": True}}]}}},
        tmp_path / "lib" / "gui", copy_images=False, existing="refuse")
    return tmp_path / "lib"


def _combine(root, tmp_path, fmt="csv", sort="timestamp"):
    out = tmp_path / f"all.{fmt}"
    cli_main.cmd_combine(argparse.Namespace(directory=str(root), output=str(out),
                                            format=fmt, sort=sort))
    return out


def test_metadata_extractor_reads_the_test_date(tmp_path):
    """The fixture's EXIF date is one the extractor reads, or the date test
    below would pass on file times alone."""
    from idt_core.metadata import MetadataExtractor
    meta = MetadataExtractor().extract(_photo(tmp_path, "x.jpg", "2024:07:04 18:00:00"))
    assert meta.date_from_exif and meta.datetime_iso.startswith("2024-07-04T18:00")


# --------------------------------------------------------------------------- #
# #462: one record per line                                                     #
# --------------------------------------------------------------------------- #

def test_tsv_has_one_line_per_record(library, tmp_path):
    out = _combine(library, tmp_path, "tsv")
    lines = out.read_bytes().decode("utf-8").split("\n")
    assert lines[-1] == "" and len(lines) - 1 == 1 + 4, "a header and four records"
    for line in lines[1:-1]:
        assert "\r" not in line, "TSV files end lines with LF only"
        assert line.count("\t") == lines[0].count("\t"), "no tab inside a field"


def test_tsv_puts_a_description_on_one_line_with_no_quotes(library, tmp_path):
    out = _combine(library, tmp_path, "tsv", sort="file")
    header, *records = out.read_text(encoding="utf-8").splitlines()
    column = header.split("\t").index("description")
    summer = next(r.split("\t")[column] for r in records if "summer.jpg:" in r)
    assert summer == ('summer.jpg: A sign reads "Open". Below it, a bench and a '
                      'path\\trail. The end.')


def test_tsv_leaves_windows_paths_alone(library, tmp_path):
    out = _combine(library, tmp_path, "tsv", sort="file")
    header, *records = out.read_text(encoding="utf-8").splitlines()
    column = header.split("\t").index("source_path")
    paths = [r.split("\t")[column] for r in records]
    assert any(p.startswith(str(tmp_path)) for p in paths)


def test_csv_keeps_the_text_as_it_is(library, tmp_path):
    out = _combine(library, tmp_path, "csv")
    with open(out, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    summer = next(r for r in rows if r["file"] == "summer.jpg")
    assert summer["description"] == "summer.jpg: " + TEXT


def test_stdout_lines_end_once(library, capsys):
    """CR LF on text-mode stdout came out as CR CR LF on Windows."""
    cli_main.cmd_combine(argparse.Namespace(directory=str(library), output=None,
                                            format="tsv", sort="file"))
    out = capsys.readouterr().out
    assert "\r" not in out
    assert len(out.splitlines()) == 5


@pytest.mark.parametrize("value,expected", [
    ("a\nb", "a b"), ("a\r\nb", "a b"), ("a\u2028b\x85c\vd\fe", "a b c d e"), ("a\rb", "a b"), ("t\tx", "t x"),
    ("one.\n\ntwo.", "one. two."), ("end. \n ", "end."), ("C:\\pics\\new", "C:\\pics\\new"),
    ("plain", "plain"), (12, 12), ("", ""),
])
def test_tsv_field(value, expected):
    assert cli_main._tsv_field(value) == expected


# --------------------------------------------------------------------------- #
# #463: --sort date is when the photo was taken                                 #
# --------------------------------------------------------------------------- #

def test_sort_date_is_when_the_photo_was_taken(library, tmp_path):
    """winter 2023, spring 2025 (ImageDescriber's date), summer 2024, then the
    PNG, whose date is its file time: described in that order it would be
    undated, summer, spring, winter."""
    out = _combine(library, tmp_path, "csv", sort="date")
    with open(out, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    dated = [r["file"] for r in rows if r["file"] != "undated.png"]
    assert dated == ["winter.jpg", "summer.jpg", "spring.jpg"]
    spring = next(r for r in rows if r["file"] == "spring.jpg")
    assert spring["photo_date"] == "2025-04-10T12:00:00", "ImageDescriber's date, not the file's"
    assert rows[0]["photo_date"].startswith("2023-01-15T08:30")


def test_photo_date_column_is_last(library, tmp_path):
    """Added at the end, so scripts that count columns (`sort -k3`) still work."""
    out = _combine(library, tmp_path, "tsv")
    header = out.read_text(encoding="utf-8").splitlines()[0].split("\t")
    assert header[-1] == "photo_date"
    assert header[:3] == ["file", "source_path", "workspace"]


def test_undated_pictures_go_last():
    rows = [{"photo_date": "", "timestamp": "1"},
            {"photo_date": "2020-01-01T00:00:00", "timestamp": "9"},
            {"photo_date": "2020-01-01T00:00:00", "timestamp": "2"}]
    rows.sort(key=lambda r: (not r["photo_date"], r["photo_date"], r["timestamp"]))
    assert [r["timestamp"] for r in rows] == ["2", "9", "1"]


@pytest.mark.parametrize("attrs,expected", [
    ({"metadata": {"datetime_iso": "2024-07-04T18:00:00"}, "exif_datetime": "1999-01-01"},
     "2024-07-04T18:00:00"),
    ({"metadata": {}, "exif_datetime": "2025-04-10T12:00:00"}, "2025-04-10T12:00:00"),
    ({"metadata": None, "exif_datetime": None, "file_mtime": None}, ""),
    ({}, ""),
    ({"source_path": "Z:/no/such/file.jpg"}, ""),
])
def test_photo_date_sources(attrs, expected):
    assert cli_main._photo_date(argparse.Namespace(**attrs)) == expected


def test_imagedescribers_date_with_the_description_is_used():
    item = argparse.Namespace(metadata={}, exif_datetime=None, file_mtime=None)
    desc = argparse.Namespace(extra={"metadata": {"datetime_iso": "2025-04-10T12:00:00"}})
    assert cli_main._photo_date(item, desc) == "2025-04-10T12:00:00"


def test_a_picture_with_no_recorded_date_uses_its_file_date(tmp_path):
    """--no-metadata runs, downloads and video frames record no date."""
    import os
    from datetime import datetime
    path = tmp_path / "frame.jpg"
    path.write_bytes(b"x")
    when = datetime(2022, 5, 6, 7, 8, 9).timestamp()
    os.utime(path, (when, when))
    item = argparse.Namespace(metadata={}, source_path=path)
    assert cli_main._photo_date(item) == "2022-05-06T07:08:09"


def test_photo_date_from_a_recorded_file_time():
    from datetime import datetime
    when = datetime(2022, 5, 6, 7, 8, 9).timestamp()
    item = argparse.Namespace(metadata={}, exif_datetime=None, file_mtime=when)
    assert cli_main._photo_date(item) == "2022-05-06T07:08:09"


# --------------------------------------------------------------------------- #
# Both EXIF date readers look in the Exif sub-IFD                               #
# --------------------------------------------------------------------------- #

def _edited_photo(folder: Path) -> Path:
    """Taken 7/4/2024; IFD0's DateTime says when an editor last saved it."""
    from PIL import Image

    path = folder / "edited.jpg"
    exif = Image.Exif()
    exif[0x0132] = "2026:12:01 10:00:00"                 # IFD0 DateTime (the save)
    exif[0x8769] = {0x9003: "2024:07:04 18:00:00",       # DateTimeOriginal
                    0x9004: "2024:07:05 09:00:00"}       # DateTimeDigitized
    Image.new("RGB", (8, 8)).save(path, "JPEG", exif=exif.tobytes())
    return path


def test_the_command_line_reads_when_it_was_taken(tmp_path):
    from idt_core.metadata import MetadataExtractor
    meta = MetadataExtractor().extract(_edited_photo(tmp_path))
    assert meta.date_from_exif
    assert meta.datetime_iso.startswith("2024-07-04T18:00")


def test_shared_exif_utils_reads_when_it_was_taken(tmp_path):
    """shared.exif_utils (tools/show_metadata) agrees with the extractor."""
    from datetime import datetime
    from shared.exif_utils import extract_exif_date_string, extract_exif_datetime
    path = _edited_photo(tmp_path)
    assert extract_exif_datetime(path) == datetime(2024, 7, 4, 18, 0, 0)
    assert extract_exif_date_string(path) == "7/4/2024 6:00P"


def test_digitized_is_used_when_there_is_no_original(tmp_path):
    from PIL import Image
    from idt_core.metadata import MetadataExtractor
    from shared.exif_utils import extract_exif_datetime

    path = tmp_path / "scan.jpg"
    exif = Image.Exif()
    exif[0x0132] = "2026:12:01 10:00:00"
    exif[0x8769] = {0x9004: "1998:03:02 08:15:00"}
    Image.new("RGB", (8, 8)).save(path, "JPEG", exif=exif.tobytes())
    assert MetadataExtractor().extract(path).datetime_iso.startswith("1998-03-02T08:15")
    assert extract_exif_datetime(path).year == 1998


def test_only_ifd0_datetime_is_still_read(tmp_path):
    from PIL import Image
    from idt_core.metadata import MetadataExtractor

    path = tmp_path / "plain.jpg"
    exif = Image.Exif()
    exif[0x0132] = "2021:06:07 11:12:13"
    Image.new("RGB", (8, 8)).save(path, "JPEG", exif=exif.tobytes())
    meta = MetadataExtractor().extract(path)
    assert meta.date_from_exif and meta.datetime_iso.startswith("2021-06-07T11:12:13")
