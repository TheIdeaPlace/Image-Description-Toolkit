"""
Embedder — writes AI descriptions into image metadata.

Copies go to <project>.idt/embedded/, mirroring the source directory structure, and the
source files aren't touched. Only ImageDescriber's "Embed into original files" passes an
original, through embed_image_file(source, text, source).

Only metadata is changed, in every format: the image data is copied byte for byte, never
decoded and saved again. Re-saving through Pillow lost animations, page sizes, color
profiles and dates, and changed pixels (#608). The finished file is then swapped in whole.

For JPEG (the primary format):
  - EXIF UserComment   → Windows "Comments" column in Explorer
  - XMP dc:description → Apple Photos (caption), Lightroom Description,
                         macOS Spotlight (kMDItemDescription), modern tools

For PNG:
  - tEXt chunk "Description"  → basic description
  - iTXt chunk "XML:com.adobe.xmp" → XMP dc:description for modern apps

For WebP:
  - EXIF UserComment  → Windows "Comments" column

For TIFF:
  - ImageDescription tag (270) → Windows "Title" and "Subject" columns
  - XPComment tag (40092)      → Windows "Comments" column

HEIC originals in copy mode use the .idt/ JPEG conversion if available;
otherwise they are converted fresh and that copy is embedded into.
"""
from __future__ import annotations

import html as _html
import io
import logging
import os
import re
import shutil
import stat
import struct
import sys
import tempfile
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .description_text import strip_usage_line
from .image_item import ImageItem
from .project import Project
from .scanner import is_heic
from .converter import save_heic_copy, load_for_api

logger = logging.getLogger(__name__)

# ------------------------------------------------------------------ #
# Namespace constants                                                  #
# ------------------------------------------------------------------ #
_X   = "adobe:ns:meta/"
_RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
_DC  = "http://purl.org/dc/elements/1.1/"
_XML = "http://www.w3.org/XML/1998/namespace"

_XMP_JPEG_HEADER = b"http://ns.adobe.com/xap/1.0/\x00"
_EXIF_HEADER     = b"Exif\x00\x00"

# TIFF/EXIF tag numbers used by the TIFF branch
_TIFF_IMAGE_DESCRIPTION = 270
_TIFF_XP_COMMENT        = 40092

# ------------------------------------------------------------------ #
# Result type                                                          #
# ------------------------------------------------------------------ #

@dataclass
class EmbedResult:
    embedded: list[Path] = field(default_factory=list)
    skipped: list[tuple[Path, str]] = field(default_factory=list)   # (path, reason)
    errors: list[tuple[Path, str]] = field(default_factory=list)    # (path, message)
    dry_run: bool = False

    @property
    def total(self) -> int:
        return len(self.embedded) + len(self.skipped) + len(self.errors)


# ------------------------------------------------------------------ #
# Public API                                                           #
# ------------------------------------------------------------------ #

def embed_image_file(
    source: Path,
    description: str,
    dest: Path,
    *,
    overwrite: bool = True,
) -> None:
    """
    Copy *source* to *dest* and embed *description* into the metadata of the copy.

    Works without a Project object — suitable for the GUI workspace model or
    any context where the caller already knows the source and destination paths.

    Supported formats: JPEG/TIFF (.jpg .jpeg .tif .tiff),
                       PNG (.png), WebP (.webp).
    Other formats: copy is made but no metadata is written.

    Raises RuntimeError if the copy or embed fails.
    """
    if dest == source:
        # In-place mode: embed directly, no copy step
        _embed_by_format(source, description)
        return

    if not overwrite and dest.exists():
        raise FileExistsError(f"Destination already exists: {dest}")

    dest.parent.mkdir(parents=True, exist_ok=True)
    _copy_writable(source, dest)

    _embed_by_format(dest, description)


def _copy_writable(source: Path, dest: Path) -> None:
    """Copy a picture so the copy can be written to, even when the original is read-only."""
    if dest.exists():
        dest.chmod(dest.stat().st_mode | stat.S_IWUSR)
    shutil.copy2(source, dest)
    dest.chmod(dest.stat().st_mode | stat.S_IWUSR)


def _replace_contents(path: Path, data: bytes) -> None:
    """Make *data* the contents of *path*, or raise and leave the file as it was.

    The data goes to a new file in the same folder, which then takes the picture's place.
    Writing over the picture empties it first, so a full disk or a dropped drive lost it.
    """
    path = Path(os.path.realpath(path))          # replace what a link points to, not the link
    if not os.access(path, os.W_OK):
        raise PermissionError(f"{path.name} is read-only.")
    handle, name = tempfile.mkstemp(prefix=".idt-", suffix=".tmp", dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        _swap_in(temp, path)
    except BaseException as exc:
        # If the picture itself has gone, the new file is the only copy: keep it.
        if not path.exists() and temp.exists():
            raise RuntimeError(f"{path.name} couldn't be put back. The picture is in "
                               f"{temp}. Rename that file to {path.name}.") from exc
        temp.unlink(missing_ok=True)
        if isinstance(exc, PermissionError):
            raise PermissionError(f"{path.name} couldn't be replaced. It may be open in "
                                  "another program.") from exc
        raise


def _swap_in(temp: Path, path: Path) -> None:
    """Put *temp* in *path*'s place, with the permissions and attributes *path* had."""
    if sys.platform == "win32":
        import ctypes
        # Keeps the creation date, permissions, attributes and streams, as os.replace doesn't.
        swap = ctypes.windll.kernel32.ReplaceFileW
        swap.argtypes = [ctypes.c_wchar_p] * 3 + [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
        if swap(str(path), str(temp), None, 0, None, None):
            return
        # Some network drives don't support it.
        logger.warning("ReplaceFileW failed for %s; its creation date may change", path)
    elif sys.platform == "darwin":
        import ctypes
        # Permissions, and extended attributes: Finder's tags and comments.
        ctypes.CDLL(None).copyfile(os.fsencode(path), os.fsencode(temp), None, 0b111)
        os.utime(temp)
    else:
        shutil.copystat(path, temp)
        os.utime(temp)
    os.replace(temp, path)


def _format_of(path: Path, data: bytes) -> str:
    """The picture's real format from its first bytes: files from the web are often named
    for another one. Only for files whose extension is one of the formats embedded into."""
    if data.startswith(b"\xff\xd8"):
        return "jpeg"
    if data.startswith(_PNG_SIGNATURE):
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:4] in (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+"):
        return "tiff"
    raise RuntimeError(f"{path.name} isn't a JPEG, PNG, WebP or TIFF picture.")


_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_EMBED_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff"}


def _embed_by_format(path: Path, description: str) -> None:
    """Dispatch to the right embedder for the picture at *path*.

    Other extensions are left alone: the copy still exists, it just carries no
    description. Never guess a format -- running the JPEG segment writer over a
    TIFF corrupts the file, which is exactly what this dispatcher exists to stop.

    Every embed goes through here, so this is where ImageDescriber's trailing
    usage line ("[Token Usage: ... | Time: ...]") is taken off: it belongs in
    ImageDescriber's own views, never in the picture's metadata.
    """
    description = strip_usage_line(description)
    if path.suffix.lower() not in _EMBED_SUFFIXES:
        return
    embed = {"jpeg": _embed_jpeg, "png": _embed_png,
             "webp": _embed_webp, "tiff": _embed_tiff}
    data = path.read_bytes()
    kind = _format_of(path, data)
    try:
        _replace_contents(path, embed[kind](data, description))
    except Exception as exc:
        label = {"jpeg": "JPEG", "png": "PNG", "webp": "WebP", "tiff": "TIFF"}[kind]
        raise RuntimeError(f"{label} embed failed for {path.name}: {exc}") from exc


class Embedder:
    """Copies images to .idt/embedded/ and writes description metadata into the copies."""

    def __init__(self, project: Project):
        self.project = project
        self._embedded_dir = project.idt_dir / "embedded"

    def embed_all(self, force: bool = False, dry_run: bool = False) -> EmbedResult:
        """
        Embed descriptions for all described images in the project.
        force=True: re-embed even if embedded_at is already set.
        dry_run=True: report what would happen without writing anything.
        """
        result = EmbedResult(dry_run=dry_run)
        for item in self.project.described():
            if not force and item.embedded_at:
                result.skipped.append((item.source_path, "already embedded"))
                continue
            desc = item.active_description
            if not desc:
                result.skipped.append((item.source_path, "no active description"))
                continue
            try:
                dest = self._embed_one(item, desc.text, dry_run)
                result.embedded.append(dest)
                if not dry_run:
                    item.embedded_at = datetime.now(timezone.utc).isoformat()
                    item.embedded_path = dest
                    item.save()
            except Exception as exc:
                result.errors.append((item.source_path, str(exc)))
        return result

    def _embed_one(self, item: ImageItem, description: str, dry_run: bool) -> Path:
        """Copy the image and embed the description. Returns destination path."""
        source = item.source_path
        suffix = source.suffix.lower()

        # For HEIC originals, use the .idt/ JPEG copy; create it if missing
        if is_heic(source):
            if item.converted_path and item.converted_path.exists():
                work_src = item.converted_path
            else:
                if not dry_run:
                    item.converted_path = save_heic_copy(source, item.sidecar_path.parent)
                    item.save()
                    work_src = item.converted_path
                else:
                    work_src = source.with_suffix(".jpg")   # hypothetical path
            dest = self._dest_path(source).with_suffix(".jpg")
        else:
            work_src = source
            dest = self._dest_path(source)

        if dry_run:
            return dest

        dest.parent.mkdir(parents=True, exist_ok=True)
        _copy_writable(work_src, dest)

        # Other formats: copy is made but no metadata written (rare)
        _embed_by_format(dest, description)

        return dest

    def _dest_path(self, source: Path) -> Path:
        """Mirror source path under .idt/embedded/."""
        rel = source.relative_to(self.project.source_dir)
        return self._embedded_dir / rel


# ------------------------------------------------------------------ #
# JPEG embedding                                                       #
# ------------------------------------------------------------------ #

def _embed_jpeg(data: bytes, description: str) -> bytes:
    """A JPEG's bytes with EXIF UserComment + XMP dc:description written."""
    # piexif drops the JFIF header, which holds the resolution: set it aside.
    jfif = b""
    if data[2:4] == b"\xff\xe0":
        jfif = data[2:4 + int.from_bytes(data[4:6], "big")]
        data = data[:2] + data[2 + len(jfif):]

    # --- EXIF (lossless via piexif) ---
    try:
        import piexif
        import piexif.helper
        try:
            exif_dict = piexif.load(data)
        except Exception:
            exif_dict = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}}
        exif_dict["Exif"][piexif.ExifIFD.UserComment] = piexif.helper.UserComment.dump(
            description, encoding="unicode"
        )
        out = io.BytesIO()
        piexif.insert(piexif.dump(exif_dict), data, out)
        data = out.getvalue()
    except Exception:
        pass   # EXIF failure is non-fatal; XMP will still be written

    # --- XMP ---
    existing_xmp = _extract_xmp_from_jpeg(data)
    if existing_xmp is not None:
        xmp_str = _update_xmp_description(existing_xmp, description)
    else:
        xmp_str = _build_minimal_xmp(description)

    data = _inject_xmp_into_jpeg(data, xmp_str)
    return data[:2] + jfif + data[2:]


def _extract_xmp_from_jpeg(data: bytes) -> Optional[bytes]:
    """Return the XMP payload bytes (after the namespace header) or None."""
    i = 2  # skip SOI
    while i + 3 < len(data):
        if data[i] != 0xFF:
            break
        marker = data[i + 1]
        if marker == 0xDA:   # SOS
            break
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            i += 2
            continue
        if i + 3 >= len(data):
            break
        length = int.from_bytes(data[i + 2: i + 4], "big")
        seg_data = data[i + 4: i + 2 + length]
        if marker == 0xE1 and seg_data.startswith(_XMP_JPEG_HEADER):
            return seg_data[len(_XMP_JPEG_HEADER):]
        i += 2 + length
    return None


def _inject_xmp_into_jpeg(jpeg_data: bytes, xmp_string: str) -> bytes:
    """Replace or insert the XMP APP1 segment in a JPEG."""
    xmp_payload = _XMP_JPEG_HEADER + xmp_string.encode("utf-8")
    seg_length = len(xmp_payload) + 2   # +2 for the length field itself
    if seg_length > 65535:
        raise ValueError(f"XMP packet too large ({seg_length} bytes; JPEG APP1 max is 65535)")
    xmp_segment = b"\xFF\xE1" + seg_length.to_bytes(2, "big") + xmp_payload

    # Scan for existing XMP APP1
    i = 2
    while i + 3 < len(jpeg_data):
        if jpeg_data[i] != 0xFF:
            break
        marker = jpeg_data[i + 1]
        if marker == 0xDA:
            break
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            i += 2
            continue
        if i + 3 >= len(jpeg_data):
            break
        length = int.from_bytes(jpeg_data[i + 2: i + 4], "big")
        seg_end = i + 2 + length
        seg_data = jpeg_data[i + 4: seg_end]
        if marker == 0xE1 and seg_data.startswith(_XMP_JPEG_HEADER):
            # Replace existing XMP segment
            return jpeg_data[:i] + xmp_segment + jpeg_data[seg_end:]
        i = seg_end

    # No existing XMP — insert after SOI and after EXIF APP1 (if present)
    insert_at = 2
    if (len(jpeg_data) > 6
            and jpeg_data[2] == 0xFF and jpeg_data[3] == 0xE1):
        length = int.from_bytes(jpeg_data[4:6], "big")
        if jpeg_data[6:12] == _EXIF_HEADER:
            insert_at = 2 + 2 + length

    return jpeg_data[:insert_at] + xmp_segment + jpeg_data[insert_at:]


# ------------------------------------------------------------------ #
# XMP building / updating                                              #
# ------------------------------------------------------------------ #

def _build_minimal_xmp(description: str) -> str:
    """Build a minimal XMP packet with dc:description set."""
    escaped = _html.escape(description, quote=False)
    return (
        '<?xpacket begin="\xef\xbb\xbf" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
        '  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
        '    <rdf:Description rdf:about=""\n'
        '        xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        '      <dc:description>\n'
        '        <rdf:Alt>\n'
        f'          <rdf:li xml:lang="x-default">{escaped}</rdf:li>\n'
        '        </rdf:Alt>\n'
        '      </dc:description>\n'
        '    </rdf:Description>\n'
        '  </rdf:RDF>\n'
        '</x:xmpmeta>\n'
        '<?xpacket end="w"?>'
    )


def _wrap_xpacket(xml_content: str) -> str:
    return (
        '<?xpacket begin="\xef\xbb\xbf" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
        + xml_content
        + "\n<?xpacket end=\"w\"?>"
    )


def _update_xmp_description(xmp_payload: bytes, description: str) -> str:
    """
    Parse existing XMP bytes and set dc:description to the given text.
    Falls back to a minimal XMP packet if parsing fails.
    """
    # Register friendly prefixes before any parsing so ET uses them on output
    ET.register_namespace("x",      _X)
    ET.register_namespace("rdf",    _RDF)
    ET.register_namespace("dc",     _DC)
    ET.register_namespace("xmp",    "http://ns.adobe.com/xap/1.0/")
    ET.register_namespace("tiff",   "http://ns.adobe.com/tiff/1.0/")
    ET.register_namespace("exif",   "http://ns.adobe.com/exif/1.0/")
    ET.register_namespace("xmpMM",  "http://ns.adobe.com/xap/1.0/mm/")
    ET.register_namespace("photoshop", "http://ns.adobe.com/photoshop/1.0/")

    try:
        xmp_str = xmp_payload.decode("utf-8", errors="replace")
        # Strip xpacket processing instructions — ET can't parse them
        xmp_str = re.sub(r"<\?xpacket[^?]*\?>", "", xmp_str).strip()
        root = ET.fromstring(xmp_str)

        rdf_rdf = root.find(f"{{{_RDF}}}RDF")
        if rdf_rdf is None:
            return _build_minimal_xmp(description)

        # Try to find an existing dc:description element
        for rdf_desc in rdf_rdf.findall(f"{{{_RDF}}}Description"):
            dc_elem = rdf_desc.find(f"{{{_DC}}}description")
            if dc_elem is not None:
                _set_rdf_alt_text(dc_elem, description)
                return _wrap_xpacket(ET.tostring(root, encoding="unicode"))

        # No dc:description found — add it to the first rdf:Description
        first = rdf_rdf.find(f"{{{_RDF}}}Description")
        if first is None:
            return _build_minimal_xmp(description)

        dc_elem = ET.SubElement(first, f"{{{_DC}}}description")
        _set_rdf_alt_text(dc_elem, description)
        return _wrap_xpacket(ET.tostring(root, encoding="unicode"))

    except ET.ParseError:
        return _build_minimal_xmp(description)


def _set_rdf_alt_text(dc_elem: ET.Element, text: str) -> None:
    """Set the x-default rdf:li inside an existing or new rdf:Alt under dc_elem."""
    alt = dc_elem.find(f"{{{_RDF}}}Alt")
    if alt is None:
        dc_elem.clear()
        alt = ET.SubElement(dc_elem, f"{{{_RDF}}}Alt")

    for li in alt.findall(f"{{{_RDF}}}li"):
        if li.get(f"{{{_XML}}}lang") == "x-default":
            li.text = text
            return

    li = ET.SubElement(alt, f"{{{_RDF}}}li")
    li.set(f"{{{_XML}}}lang", "x-default")
    li.text = text


# ------------------------------------------------------------------ #
# PNG embedding                                                        #
# ------------------------------------------------------------------ #

def _png_chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def _merged_png_xmp(chunk: bytes, description: str) -> str:
    """The XMP of an iTXt chunk with the description set, keeping ratings and keywords."""
    try:
        rest = chunk.split(b"\0", 1)[1]
        text = rest[2:].split(b"\0", 2)[2]
        return _update_xmp_description(zlib.decompress(text) if rest[0] else text, description)
    except (IndexError, zlib.error):
        return _build_minimal_xmp(description)


def _embed_png(data: bytes, description: str) -> bytes:
    """A PNG's bytes with a Description text chunk and an XMP iTXt chunk."""
    def international(keyword: bytes, text: str) -> bytes:
        return _png_chunk(b"iTXt", keyword + b"\0\0\0\0\0" + text.encode("utf-8"))

    try:
        plain = _png_chunk(b"tEXt", b"Description\0" + description.encode("latin-1"))
    except UnicodeEncodeError:
        plain = international(b"Description", description)
    # XMP is what Apple Photos and modern apps read.
    xmp = _build_minimal_xmp(description)

    out, pos, added = [_PNG_SIGNATURE], len(_PNG_SIGNATURE), 0
    while pos < len(data):
        if pos + 12 > len(data):
            raise ValueError("the file is damaged")
        size, kind = struct.unpack(">I4s", data[pos:pos + 8])
        end = pos + 12 + size
        if end > len(data):
            raise ValueError("the file is damaged")
        replaced = (kind in (b"tEXt", b"zTXt", b"iTXt")
                    and data[pos + 8:end - 4].split(b"\0", 1)[0]
                    in (b"Description", b"XML:com.adobe.xmp"))
        if kind == b"iTXt" and replaced and data[pos + 8:].startswith(b"XML:"):
            xmp = _merged_png_xmp(data[pos + 8:end - 4], description)
        if kind == b"IDAT" and not added:
            added = len(out)
        if not replaced:
            out.append(data[pos:end])
        pos = end
        if kind == b"IEND":
            break
    if not added:
        raise ValueError("the file is damaged")
    out.insert(added, plain + international(b"XML:com.adobe.xmp", xmp))
    out.append(data[pos:])                      # anything after the end, as it was
    return b"".join(out)


# ------------------------------------------------------------------ #
# TIFF embedding                                                       #
# ------------------------------------------------------------------ #

def _embed_tiff(data: bytes, description: str) -> bytes:
    """A TIFF's bytes with ImageDescription + XPComment tags on its first page.

    The first page's tag list (IFD) is written again at the end of the file with the two
    tags in it, and the header is pointed there. Every offset in a TIFF is from the start
    of the file, so the pages and other tags stay valid where they are.
    """
    order = "<" if data[:2] == b"II" else ">"
    big = struct.unpack(order + "H", data[2:4])[0] == 43        # BigTIFF: 64-bit offsets
    offset, count, slot, start_at = ("Q", "Q", 8, 8) if big else ("I", "H", 4, 4)
    entry = struct.Struct(f"{order}HH{offset}{slot}s")

    try:
        start, = struct.unpack_from(order + offset, data, start_at)
        total, = struct.unpack_from(order + count, data, start)
        first = start + struct.calcsize(count)
        entries = {}
        for i in range(total):
            tag, kind, number, value = entry.unpack_from(data, first + i * entry.size)
            entries[tag] = (kind, number, value)
        following, = struct.unpack_from(order + offset, data, first + total * entry.size)
    except struct.error as exc:
        raise ValueError("the file is damaged") from exc

    out = bytearray(data)

    def add(tag: int, kind: int, value: bytes) -> None:
        if len(value) <= slot:
            stored = value.ljust(slot, b"\0")
        else:
            out.extend(b"\0" * (len(out) % 2))
            stored = struct.pack(order + offset, len(out))
            out.extend(value)
        entries[tag] = (kind, len(value), stored)

    try:
        add(_TIFF_IMAGE_DESCRIPTION, 2, description.encode("ascii", "replace") + b"\0")
        # XPComment is UCS-2 with a trailing NUL — what Windows Explorer reads
        # into its "Comments" column.
        add(_TIFF_XP_COMMENT, 1, description.encode("utf-16-le") + b"\0\0")
        out.extend(b"\0" * (-len(out) % 8))
        struct.pack_into(order + offset, out, start_at, len(out))
    except struct.error as exc:
        raise ValueError("the file is too large for its format") from exc
    out.extend(struct.pack(order + count, len(entries)))
    for tag in sorted(entries):
        out.extend(entry.pack(tag, *entries[tag]))
    out.extend(struct.pack(order + offset, following))
    return bytes(out)


# ------------------------------------------------------------------ #
# WebP embedding                                                       #
# ------------------------------------------------------------------ #

def _embed_webp(data: bytes, description: str) -> bytes:
    """A WebP's bytes with EXIF UserComment written."""
    import piexif
    import piexif.helper

    chunks, pos, end = [], 12, 8 + struct.unpack("<I", data[4:8])[0]
    if end > len(data):
        raise ValueError("the file is damaged")
    while pos + 8 <= end:
        kind, size = struct.unpack("<4sI", data[pos:pos + 8])
        if pos + 8 + size > end:
            raise ValueError("the file is damaged")
        chunks.append((kind, data[pos + 8:pos + 8 + size]))
        pos += 8 + size + size % 2

    exif_dict = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}}
    for kind, body in chunks:
        if kind == b"EXIF":
            # piexif takes the JPEG form, with this prefix.
            prefix = b"" if body.startswith(b"Exif\0\0") else b"Exif\0\0"
            try:
                exif_dict = piexif.load(prefix + body)
            except Exception:
                pass                            # unreadable: start again, as for JPEG
            break
    exif_dict["Exif"][piexif.ExifIFD.UserComment] = piexif.helper.UserComment.dump(
        description, encoding="unicode"
    )
    exif = piexif.dump(exif_dict)[6:]

    if not any(kind == b"VP8X" for kind, _ in chunks):
        # A plain file has no header for metadata: add one, with the picture's size.
        from PIL import Image
        with Image.open(io.BytesIO(data)) as img:
            width, height = img.size
        lossless = next((body for kind, body in chunks if kind == b"VP8L"), b"")
        alpha = 0x10 if len(lossless) > 4 and lossless[4] & 0x10 else 0
        chunks.insert(0, (b"VP8X", bytes([alpha, 0, 0, 0])
                          + (width - 1).to_bytes(3, "little")
                          + (height - 1).to_bytes(3, "little")))
    chunks = [(kind, bytes([body[0] | 0x08]) + body[1:] if kind == b"VP8X" else body)
              for kind, body in chunks if kind != b"EXIF"]
    # EXIF goes after the image data and before any XMP.
    at = next((i for i, (kind, _) in enumerate(chunks) if kind == b"XMP "), len(chunks))
    chunks.insert(at, (b"EXIF", exif))

    body = b"WEBP" + b"".join(
        kind + struct.pack("<I", len(part)) + part + b"\0" * (len(part) % 2)
        for kind, part in chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body
