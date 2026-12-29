"""HTML gallery exporter for ImageDescriber.

Exports images and their descriptions as a self-contained, web-publishable
HTML gallery folder:

    <output_dir>/index.html
    <output_dir>/images/<subfolder>/<filename>.*   the full-size photos
    <output_dir>/thumbs/<subfolder>/<filename>.jpg  the grid layouts' thumbnails

All CSS and JavaScript are embedded inline so the result is a single folder
that can be zipped and published to a web server without modification.

The page has one section per folder of the user's own photos (#595), and a
video's frames sit together under that video's name (#596). Card Grid and
Lightbox Grid share one full-screen viewer (#592, #593); Photo Essay and
Simple List need no JavaScript.

WCAG 2.2 AA conformance requirements met in every gallery style:
  - lang="en", explicit <title>, skip link, <main> landmark, heading hierarchy
  - Alt text is the first sentence of the photo's description (#594); the file
    name only when there is no description text
  - Colour contrast >= 4.5:1 for normal text, >= 3:1 for UI components
  - :focus-visible outlines on all interactive elements
  - rem/em-based font sizes; no layout loss at 200 % zoom
  - The viewer is a native modal <dialog>: focus stays in it, Escape closes it,
    and one short live message says which photo a move reached
  - Truncation is visual-only — full text remains in the DOM for screen readers,
    and the viewer shows it all
"""

import html as _html
import io
import json
import logging
import re
import shutil
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import quote

from .converter import _MAX_DECODE_PIXELS, _flatten
from .description_text import strip_usage_line
from .markdown_html import markdown_to_safe_html
from .metadata import MetadataExtractor
from .updater import GITHUB_REPO

logger = logging.getLogger(__name__)

#: Where the footer's "Image Description Toolkit" link goes (#598).
PROJECT_URL = f"https://github.com/{GITHUB_REPO}"

#: The longest side of a thumbnail: sharp at about 240 CSS pixels on a
#: high-density screen, and 20 to 50 KB each.
THUMB_SIZE = 480

#: Longest alt text, in characters.
ALT_LENGTH = 150

#: Formats most browsers can't show. The gallery gets a full-size JPEG instead.
_NOT_FOR_BROWSERS = frozenset({'.heic', '.heif', '.tif', '.tiff'})

#: Layouts that show a grid of thumbnails and open photos in the viewer.
_GRID_STYLES = frozenset({'card_grid', 'lightbox_grid'})

#: Windows refuses paths of 260 characters or more unless a setting is on. A
#: photo whose folder would take it past this goes straight into images/.
_MAX_PATH = 240 if sys.platform == 'win32' else None

#: Seconds before each new try at reading a file. A OneDrive file that is
#: online only can fail with EINVAL while OneDrive downloads it.
_READ_RETRY_DELAYS = (0.5, 2.0)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def export_gallery(items: dict, options: dict,
                   progress: Optional[Callable[[int, int, str], None]] = None) -> dict:
    """Export workspace images + descriptions as an HTML gallery folder.

    Args:
        progress: Optional callback progress(done, total, name) fired per image
                 as it is copied and its thumbnail made — that loop dominates
                 export time.
        items:   workspace.items — Dict[str, ImageItem]
        options: {
            'output_dir':       str   — destination folder (created if needed)
            'title':            str   — gallery <h1> and <title>
            'style':            str   — 'card_grid' | 'photo_essay' |
                                        'lightbox_grid' | 'simple_list'
            'include_date':     bool  — show when each photo was taken (default on)
            'include_metadata': bool  — show camera / location (default off: a
                                        location shouldn't be published unasked)
            'description_selection': str — 'newest' | 'oldest' | 'all'
        }

    Returns:
        {
            'images_copied':          int,
            'images_skipped':         int,
            'descriptions_included':  int,
            'output_file':            str,   — absolute path to index.html
            'warnings':               List[str],
        }

    Raises:
        ValueError: if no described images are found or none could be copied.
    """
    output_dir = Path(options['output_dir'])
    title = (options.get('title') or 'Image Gallery').strip() or 'Image Gallery'
    style = options.get('style', 'card_grid')
    if style not in _GENERATORS:
        style = 'card_grid'
    include_date = bool(options.get('include_date', True))
    include_metadata = bool(options.get('include_metadata', False))
    description_selection = options.get('description_selection', 'newest')

    warnings: List[str] = []
    photos = _collect_photos(items, warnings)
    if not photos:
        raise ValueError(
            "No images with descriptions were found. "
            "Process your images first, then export the gallery."
        )
    groups = _group_photos(photos)

    output_dir.mkdir(parents=True, exist_ok=True)
    ordered = [photo for group in groups for photo in group.all_photos()]
    copied, skipped = _copy_images(
        ordered, output_dir, warnings, progress, thumbnails=style in _GRID_STYLES
    )

    # Keep only photos that were copied, and number them in page order.
    groups = _drop_missing(groups)
    shown = [photo for group in groups for photo in group.all_photos()]
    if not shown:
        raise ValueError(
            "No images could be copied. "
            "Check that the source files exist and are accessible."
        )
    for number, photo in enumerate(shown, start=1):
        photo.number = number
        photo.alt = _get_alt_text(photo.item, photo.file_path, description_selection)
        photo.descriptions = _get_descriptions(photo.item, description_selection)
        photo.details = _get_details(photo, output_dir, include_date, include_metadata)

    html_content = _GENERATORS[style](groups, title)
    index_path = output_dir / 'index.html'
    index_path.write_text(html_content, encoding='utf-8')

    return {
        'images_copied':         copied,
        'images_skipped':        skipped,
        'descriptions_included': len(shown),
        'output_file':           str(index_path),
        'warnings':              warnings,
    }


# ---------------------------------------------------------------------------
# Photos and groups
# ---------------------------------------------------------------------------

@dataclass
class _Photo:
    """One photo on the page."""
    file_path: str
    item: object
    folder: Tuple[str, ...] = ()        # its folder, as path parts
    video: str = ''                     # the source video's name, for a frame
    video_key: str = ''                 # what tells two videos of one name apart
    seconds: Optional[float] = None     # how far into the video the frame is
    number: int = 0                     # 1-based, in page order
    rel: str = ''                       # images/... as path text, not URL-encoded
    thumb: str = ''                     # thumbs/..., '' when there is none
    size: Optional[Tuple[int, int]] = None        # of the full-size file, upright
    thumb_size: Optional[Tuple[int, int]] = None
    alt: str = ''
    descriptions: List[dict] = field(default_factory=list)
    details: List[Tuple[str, str]] = field(default_factory=list)

    @property
    def name(self) -> str:
        return _file_name(self.file_path)

    @property
    def still(self) -> str:
        """'Still from video PICT0103.AVI, 235 seconds in', or ''."""
        if not self.video:
            return ''
        text = f'Still from video {self.video}'
        if self.seconds is None:
            return text
        if self.seconds == 0:
            return f'{text}, at the start'
        amount = f'{self.seconds:.2f}'.rstrip('0').rstrip('.')
        return f"{text}, {amount} {'second' if amount == '1' else 'seconds'} in"

    @property
    def date(self) -> str:
        return next((value for label, value in self.details if label == 'Photo Date'), '')


@dataclass
class _Group:
    """One folder's photos: its own pictures, then each video's stills."""
    label: str
    photos: List[_Photo] = field(default_factory=list)
    videos: List[Tuple[str, List[_Photo]]] = field(default_factory=list)

    def all_photos(self) -> List[_Photo]:
        return self.photos + [p for _name, frames in self.videos for p in frames]


def _file_name(path) -> str:
    """The last part of a path written on any system.

    A workspace made on Windows keeps its videos' Windows paths, which
    Path().name returns whole on a Mac.
    """
    return re.split(r'[\\/]', str(path).rstrip('\\/'))[-1]


def _path_parts(subfolder) -> Tuple[str, ...]:
    """A subfolder's parts, whichever slash it was written with."""
    return tuple(p for p in re.split(r'[\\/]', str(subfolder or '')) if p not in ('', '.', '..'))


def _natural_key(text: str) -> tuple:
    """Sort key that compares numbers as numbers: '2.jpg' before '10.jpg'."""
    pieces = re.split(r'(\d+)', str(text).casefold())
    return tuple(int(p) if i % 2 else p for i, p in enumerate(pieces))


#: PICT0103_235.00s.jpg, and PICT0103_scene_0004_235.00s.jpg for scene changes.
_FRAME_NAME = re.compile(r'(.*?)(?:_scene_\d+)?_(\d+(?:\.\d+)?)s(?:_\d+)?\.jpe?g$', re.IGNORECASE)


def _collect_photos(items: dict, warnings: List[str]) -> List[_Photo]:
    """The described pictures in a workspace. Chats are left out, and so are
    videos, which a page can't show as a picture: their frames are there."""
    photos = []
    for file_path, item in items.items():
        if not item.descriptions:
            continue
        item_type = getattr(item, 'item_type', 'image')
        if item_type == 'chat':
            continue
        if item_type == 'video':
            warnings.append(f"Video, not a picture, left out: {_file_name(file_path)}")
            continue
        photo = _Photo(file_path, item, _path_parts(getattr(item, 'subfolder', None)))
        if item_type == 'extracted_frame':
            _fill_frame(photo, items)
        photos.append(photo)
    return photos


def _fill_frame(photo: _Photo, items: dict) -> None:
    """Which video a frame came from, how far in, and that video's folder (#596)."""
    match = _FRAME_NAME.match(photo.name)
    parent = getattr(photo.item, 'parent_video', None)
    photo.video = _file_name(parent) if parent else (match.group(1) if match else '')
    photo.video_key = str(parent or '/'.join(photo.folder + (photo.video,)))

    for desc in reversed(photo.item.descriptions):
        stamp = re.match(r'\s*(\d+(?:\.\d+)?)', str((desc.metadata or {}).get('source_timestamp') or ''))
        if stamp:
            photo.seconds = float(stamp.group(1))
            break
    else:
        if match:
            photo.seconds = float(match.group(2))

    # A frame's own subfolder is frames/<the video's subfolder>/<the video's
    # name>. Bundles made by older versions have frames/<name> alone, so then
    # the video's own item says where it was.
    if photo.folder[:1] == ('frames',):
        photo.folder = photo.folder[1:-1]
    if not photo.folder and parent in items:
        photo.folder = _path_parts(getattr(items[parent], 'subfolder', None))


def _group_photos(photos: List[_Photo]) -> List[_Group]:
    """One group per folder, in folder order; files in natural order in each."""
    by_folder: Dict[Tuple[str, ...], List[_Photo]] = {}
    for photo in photos:
        by_folder.setdefault(photo.folder, []).append(photo)

    labels = _folder_labels(list(by_folder))
    groups = []
    root = _shared_root(by_folder)
    for folder in sorted(by_folder, key=lambda f: _folder_sort_key(f, root)):
        group = _Group(labels[folder])
        videos: Dict[str, List[_Photo]] = {}
        for photo in by_folder[folder]:
            if photo.video:
                videos.setdefault(photo.video_key, []).append(photo)
            else:
                group.photos.append(photo)
        group.photos.sort(key=lambda p: _natural_key(p.name))
        for frames in videos.values():
            frames.sort(key=lambda p: (p.seconds or 0, _natural_key(p.name)))
        group.videos = sorted(((frames[0].video, frames) for frames in videos.values()),
                              key=lambda pair: _natural_key(pair[0]))
        groups.append(group)
    return groups


def _drop_missing(groups: List[_Group]) -> List[_Group]:
    """The groups with only the photos that were copied; none left empty."""
    kept = []
    for group in groups:
        group.photos = [p for p in group.photos if p.rel]
        group.videos = [(name, [p for p in frames if p.rel]) for name, frames in group.videos]
        group.videos = [(name, frames) for name, frames in group.videos if frames]
        if group.all_photos():
            kept.append(group)
    return kept


_STARTS_WITH_YEAR = re.compile(r'(?:19|20)\d\d(?!\d)')


def _shared_root(folders) -> Tuple[str, ...]:
    """The scanned folder, when every photo is under one: the first part of each
    subfolder is its name. () when there are several, or none."""
    first = {f[0] for f in folders if f}
    return tuple(first) if len(first) == 1 else ()


def _folder_sort_key(folder: Tuple[str, ...], root: Tuple[str, ...] = ()) -> tuple:
    """Folder order, with dated folders oldest first wherever they sit.

    '2005-07 Fourth of July' and 'Camera/2006-05 May' are both events with a
    date, so a dated folder sorts from its own name, not its parent's. Photos
    directly in the scanned folder come first, and undated folders last.
    """
    if not folder or folder == root:
        return (0, (), ())
    path = tuple(_natural_key(part) for part in folder)
    dated = [i for i, part in enumerate(folder) if _STARTS_WITH_YEAR.match(part)]
    if dated:
        return (1, path[dated[-1]:], path)
    return (2, path, path)


def _short_parent(name: str) -> str:
    """'2005-2009 Camera (by month)' -> 'Camera'."""
    short = re.sub(r'^\d{4}\s*[-\u2013]\s*\d{4}\s+', '', name)
    short = re.sub(r'\s*\([^()]*\)$', '', short).strip()
    return short or name


def _folder_labels(folders: List[Tuple[str, ...]]) -> Dict[Tuple[str, ...], str]:
    """A heading for each folder: its name, plus a short form of its parent's
    when that adds something. Never the same heading twice."""
    named = any(folders)
    # With one scanned folder, its name on every heading would say nothing.
    shared_root = _shared_root(folders)

    labels = {}
    for folder in folders:
        if not folder:
            labels[folder] = 'Photos not in a folder' if named else 'Photos'
            continue
        shown = folder[1:] if shared_root and len(folder) > 1 else folder
        label = shown[-1]
        if len(shown) > 1:
            parent = _short_parent(shown[-2])
            words = set(re.findall(r'\w+', label.casefold()))
            if not set(re.findall(r'\w+', parent.casefold())) <= words:
                label = f'{label} ({parent})'
        labels[folder] = label

    # Two that still read the same get their whole path.
    counts = Counter(label.casefold() for label in labels.values())
    for folder, label in labels.items():
        if len(folder) > 1 and counts[label.casefold()] > 1:
            labels[folder] = f'{folder[-1]} ({" / ".join(folder[:-1])})'
    return labels


# ---------------------------------------------------------------------------
# Copying photos and making thumbnails
# ---------------------------------------------------------------------------

def _copy_images(
    photos: List[_Photo],
    output_dir: Path,
    warnings: List[str],
    progress: Optional[Callable[[int, int, str], None]] = None,
    thumbnails: bool = True,
) -> Tuple[int, int]:
    """Copy each photo into images/, keeping its folder, and make its thumbnail.

    Fills in each photo's ``rel``, ``thumb`` and sizes; ``rel`` stays '' for one
    that couldn't be copied. One picture at a time: several readers at once made
    OneDrive's online-only files fail.

    Returns (copied_count, skipped_count).
    """
    used: Set[str] = set()
    copied = skipped = 0
    total = len(photos)
    for done, photo in enumerate(photos, start=1):
        src = Path(photo.file_path)
        if progress:
            progress(done, total, photo.name)
        if not src.exists():
            warnings.append(f"Source file not found, skipped: {photo.file_path}")
            skipped += 1
            continue
        try:
            data = _read_file(src)
            image = None
            convert = src.suffix.lower() in _NOT_FOR_BROWSERS
            if convert:
                image = _open_upright(data, photo.name, warnings)
            name = f'{src.stem}.jpg' if image is not None else src.name
            rel = _free_name(photo.folder, name, output_dir, used)
            dest = output_dir / 'images' / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if image is not None:
                _save_jpeg(image, dest, quality=92)
            else:
                dest.write_bytes(data)
                try:
                    shutil.copystat(src, dest)
                except OSError:
                    pass
        except Exception as exc:
            warnings.append(f"Failed to copy {photo.name}: {exc}")
            skipped += 1
            continue
        photo.rel = f'images/{rel}'
        copied += 1

        photo.size = image.size if image is not None else _upright_size(data)
        if thumbnails:
            if not convert:
                image = _open_upright(data, photo.name, warnings, for_side=THUMB_SIZE * 2)
            if image is not None:
                _make_thumbnail(photo, rel, image, output_dir, warnings)
    return copied, skipped


def _read_file(path: Path) -> bytes:
    """The file's bytes, trying again when the read fails."""
    for delay in _READ_RETRY_DELAYS:
        try:
            return path.read_bytes()
        except FileNotFoundError:
            raise
        except OSError as exc:
            logger.info("Reading %s failed (%s); trying again", path.name, exc)
            time.sleep(delay)
    return path.read_bytes()


def _safe_part(part: str) -> str:
    """A folder or file name that every system and web server takes."""
    return re.sub(r'[<>:"|?*\x00-\x1f]', '_', part).rstrip(' .') or '_'


def _free_name(folder: Tuple[str, ...], name: str, output_dir: Path, used: Set[str]) -> str:
    """'<folder>/<name>', not used yet in this export.

    Only two files that would land on one name get a _1: IMG_1.HEIC beside
    IMG_1.jpg, or names that differ only by letter case.
    """
    parts = [_safe_part(p) for p in folder] + [_safe_part(name)]
    if _MAX_PATH and len(str(output_dir.absolute() / 'images' / Path(*parts))) > _MAX_PATH:
        parts = parts[-1:]
    stem, suffix = Path(parts[-1]).stem, Path(parts[-1]).suffix
    counter = 0
    while True:
        last = f'{stem}_{counter}{suffix}' if counter else parts[-1]
        rel = '/'.join(parts[:-1] + [last])
        # Both files a photo makes must be free: a.jpg and a.png share neither.
        keys = {rel.casefold(), _thumb_name(rel).casefold()}
        if not keys & used:
            used |= keys
            return rel
        counter += 1


def _thumb_name(rel: str) -> str:
    """'a/b.jpg' for 'a/b.JPG', 'a/b.png.jpg' for 'a/b.png'."""
    return (rel[:-4] if rel.lower().endswith('.jpg') else rel) + '.jpg'


def _open_image(data: bytes):
    from PIL import Image
    saved = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = _MAX_DECODE_PIXELS
    try:
        return Image.open(io.BytesIO(data))
    finally:
        Image.MAX_IMAGE_PIXELS = saved


def _open_upright(data: bytes, name: str, warnings: List[str], for_side: int = 0):
    """The picture, turned the way up it should be shown, as RGB; or None, with
    a warning, when it can't be read at all.

    A damaged file is read as far as it goes. ``for_side`` lets a JPEG decode
    at a fraction of its size, much faster, when only a small copy is wanted.
    """
    from PIL import ImageFile

    def decode():
        img = _open_image(data)
        if for_side and img.format in ('JPEG', 'MPO'):
            img.draft('RGB', (for_side, for_side))
        img.load()
        return img

    try:
        try:
            img = decode()
        except OSError:
            saved = ImageFile.LOAD_TRUNCATED_IMAGES
            ImageFile.LOAD_TRUNCATED_IMAGES = True
            try:
                img = decode()
            finally:
                ImageFile.LOAD_TRUNCATED_IMAGES = saved
            warnings.append(f"{name} is damaged, so part of it may be missing")
        return _to_rgb(_turn_upright(img))
    except Exception as exc:
        logger.info("%s couldn't be read as a picture: %s", name, exc)
        warnings.append(f"{name} couldn't be read as a picture, so it may not show")
        return None


def _turn_upright(img):
    from PIL import ImageOps
    try:
        return ImageOps.exif_transpose(img)
    except Exception:                       # unreadable EXIF: leave it as it is
        return img


def _to_rgb(img):
    """RGB, keeping the colour profile when it still describes the pixels."""
    profile = img.info.get('icc_profile') if img.mode in ('RGB', 'RGBA', 'P') else None
    if img.mode.startswith('I'):            # 16-bit greyscale scans
        img = img.convert('I').point(lambda value: value / 256).convert('L')
    rgb = _flatten(img)
    rgb.info = {'icc_profile': profile} if profile else {}
    return rgb


def _upright_size(data: bytes) -> Optional[Tuple[int, int]]:
    """Width and height as shown, from the file's header; None if unreadable."""
    try:
        with _open_image(data) as img:
            width, height = img.size
            turned = img.getexif().get(0x0112, 1) in (5, 6, 7, 8)
        return (height, width) if turned else (width, height)
    except Exception:
        return None


def _save_jpeg(image, dest: Path, quality: int) -> None:
    """Saved without EXIF: a thumbnail or converted copy shouldn't carry the
    place a photo was taken."""
    options = {}
    if image.info.get('icc_profile'):
        options['icc_profile'] = image.info['icc_profile']
    image.save(dest, 'JPEG', quality=quality, optimize=True, progressive=True, **options)


def _make_thumbnail(photo: _Photo, rel: str, image,
                    output_dir: Path, warnings: List[str]) -> None:
    """Write thumbs/<rel>. On any failure the tile shows the full photo."""
    from PIL import Image
    thumb = _thumb_name(rel)
    dest = output_dir / 'thumbs' / thumb
    try:
        small = image.copy()
        small.thumbnail((THUMB_SIZE, THUMB_SIZE), Image.Resampling.LANCZOS)
        small.info = image.info
        dest.parent.mkdir(parents=True, exist_ok=True)
        _save_jpeg(small, dest, quality=80)
    except Exception as exc:
        warnings.append(f"No thumbnail for {photo.name}: {exc}")
        return
    photo.thumb = f'thumbs/{thumb}'
    photo.thumb_size = small.size


# ---------------------------------------------------------------------------
# Text and metadata
# ---------------------------------------------------------------------------

def _esc(text: str) -> str:
    """HTML-escape a string."""
    return _html.escape(str(text), quote=True)


def _url(rel: str) -> str:
    """A relative path as a link: spaces, apostrophes and # encoded."""
    return '/'.join(quote(part, safe='') for part in rel.split('/'))


class _NodeParser(HTMLParser):
    """markdown_to_safe_html's few tags as nested lists, for the viewer's JSON:
    ["p", "A ", ["strong", "red"], " barn"]."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root: list = ['div']
        self._open = [self.root]

    def handle_starttag(self, tag, attrs):
        node = [tag]
        self._open[-1].append(node)
        if tag != 'br':
            self._open.append(node)

    def handle_endtag(self, tag):
        if len(self._open) > 1:
            self._open.pop()

    def handle_data(self, data):
        self._open[-1].append(data)


def _nodes(text: str) -> list:
    """A description's paragraphs and lists as nested lists (see _NodeParser)."""
    parser = _NodeParser()
    parser.feed(markdown_to_safe_html(text))
    parser.close()
    return parser.root[1:]


def _node_text(node) -> str:
    if isinstance(node, str):
        return node
    return ' ' if node[0] == 'br' else ''.join(_node_text(child) for child in node[1:])


def _is_heading(node) -> bool:
    """A paragraph that is all bold: Markdown's '## Setting' or '**Setting**'."""
    return (node[0] == 'p' and len(node) == 2
            and isinstance(node[1], list) and node[1][0] == 'strong')


#: A full stop that doesn't end a sentence: "a view of St. Louis".
_ABBREVIATION = re.compile(
    r"\b(?:[A-Z]|St|Mt|Ft|Dr|Mr|Mrs|Ms|Jr|Sr|No|vs|approx|e\.g|i\.e)\.$")


def _summary(text: str) -> str:
    """The first sentence of a description, at most ALT_LENGTH characters."""
    nodes = [n for n in _nodes(text) if isinstance(n, list)]
    # "## Description" says nothing about the photo; use it only if it's all there is.
    nodes = [n for n in nodes if not _is_heading(n)] or nodes
    plain = ' '.join(
        ' '.join(_node_text(item) for item in n[1:]) if n[0] in ('ul', 'ol') else _node_text(n)
        for n in nodes
    )
    sentences = re.split(r'(?<=[.!?])\s+', ' '.join(plain.split()))
    summary = sentences[0]
    for more in sentences[1:]:
        if not _ABBREVIATION.search(summary):
            break
        summary = f'{summary} {more}'
    if len(summary) > ALT_LENGTH:
        summary = summary[:ALT_LENGTH].rsplit(' ', 1)[0].rstrip(' ,;:-') + '\u2026'
    return summary


def _get_alt_text(item, file_path: str, selection: str = 'newest') -> str:
    """The photo's alt text: its description's first sentence (#594), or its file
    name when there is no description text."""
    return _summary(_get_primary_description(item, selection)) or _file_name(file_path)


def _get_primary_description(item, selection: str = 'newest') -> str:
    """The text of the description the gallery shows first, or ''."""
    if not item.descriptions:
        return ''
    desc = item.descriptions[0 if selection == 'oldest' else -1]
    return strip_usage_line(desc.text)


def _desc_label(desc) -> str:
    """Format a short attribution label: 'model · M/D/YYYY'."""
    parts = []
    model = getattr(desc, 'model', '')
    if model:
        parts.append(str(model))
    created = getattr(desc, 'created', '')
    if created:
        try:
            dt = datetime.fromisoformat(str(created))
            parts.append(f'{dt.month}/{dt.day}/{dt.year}')
        except (ValueError, TypeError):
            pass
    return ' \u00b7 '.join(parts)


def _get_descriptions(item, selection: str) -> List[dict]:
    """Return list of {'text': str, 'label': str} based on selection.

    selection: 'newest' | 'oldest' | 'all'
    """
    if not item.descriptions:
        return [{'text': '', 'label': ''}]
    if selection == 'oldest':
        d = item.descriptions[0]
        return [{'text': strip_usage_line(d.text), 'label': ''}]
    if selection == 'all':
        return [{'text': strip_usage_line(d.text), 'label': _desc_label(d)}
                for d in item.descriptions]
    # Default: newest
    d = item.descriptions[-1]
    return [{'text': strip_usage_line(d.text), 'label': ''}]


def _render_descriptions_html(descriptions: List[dict], text_class: str) -> str:
    """Render description block(s) to HTML.

    Single unlabeled description  → <div class=text_class>.
    Multiple or labelled           → <div class="desc-block"> wrappers with attribution.
    The text's Markdown becomes paragraphs, lists and bold, escaped (#465); a
    <div>, not a <p>, as it can hold several paragraphs or a list.
    """
    if len(descriptions) == 1 and not descriptions[0]['label']:
        return (f'<div class="{text_class}">'
                f'{markdown_to_safe_html(descriptions[0]["text"])}</div>')
    parts = []
    for d in descriptions:
        label_html = (
            f'<span class="desc-label">{_esc(d["label"])}</span>\n'
            if d['label'] else ''
        )
        parts.append(
            f'<div class="desc-block">'
            f'{label_html}'
            f'<div class="{text_class}">{markdown_to_safe_html(d["text"])}</div>'
            f'</div>'
        )
    return '\n'.join(parts)


def _get_details(photo: _Photo, output_dir: Path,
                 include_date: bool, include_metadata: bool) -> List[Tuple[str, str]]:
    """(label, value) rows: the date, then location and camera when asked for.

    The newest description that recorded something wins. The date and camera
    fall back to the photo's own EXIF data, because a description made by the
    command line, imported, or typed in has no metadata of its own (#597).
    """
    if not (include_date or include_metadata):
        return []
    recorded = [d.metadata for d in reversed(photo.item.descriptions) if d.metadata]
    exif = _read_exif(photo, output_dir)
    rows = []
    if include_date:
        date = _photo_date(photo.item, recorded, exif)
        if date:
            rows.append(('Photo Date', date))
    if include_metadata:
        location = next(filter(None, map(_location, recorded)), '')
        if location:
            rows.append(('Location', location))
        camera = next(filter(None, map(_camera, recorded + [exif])), '')
        if camera:
            rows.append(('Camera', camera))
    return rows


def _read_exif(photo: _Photo, output_dir: Path) -> dict:
    """The photo's own metadata. From the gallery's copy, which is local, unless
    that is a converted JPEG, saved without EXIF."""
    converted = Path(photo.file_path).suffix.lower() in _NOT_FOR_BROWSERS
    source = Path(photo.file_path) if converted else output_dir / photo.rel
    return MetadataExtractor().extract(source).to_dict()


def _photo_date(item, recorded: List[dict], exif: dict) -> str:
    """'July 4, 2005', or '' when the photo doesn't say when it was taken.

    The photo's EXIF data first: descriptions made before 4.9.3 recorded an
    edited photo's edit date. Never a file's modified time, which IDT records
    with date_from_exif off and which is often just when it was copied.
    """
    for meta in [exif] + recorded:
        if meta.get('datetime_iso') and meta.get('date_from_exif'):
            date = _long_date(meta['datetime_iso'])
            if date:
                return date
        # The names used by versions before 4.5
        for key in ('datetime', 'datetime_str'):
            if meta.get(key):
                return _long_date(meta[key]) or str(meta[key])
    return _long_date(getattr(item, 'exif_datetime', None))


#: Not strftime's %B, which follows the system's language; the page is English.
_MONTHS = ('January', 'February', 'March', 'April', 'May', 'June', 'July',
           'August', 'September', 'October', 'November', 'December')


def _long_date(value) -> str:
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError:
        return ''
    return f'{_MONTHS[when.month - 1]} {when.day}, {when.year}'


def _location(meta: dict) -> str:
    """'Madison, Wisconsin, United States', never coordinates."""
    place = meta.get('location') if isinstance(meta.get('location'), dict) else meta
    parts = (place.get('city') or place.get('town'), place.get('state'), place.get('country'))
    return ', '.join(str(p) for p in parts if p)


def _camera(meta: dict) -> str:
    """'Canon PowerShot A95', and the lens when it's known."""
    old = meta.get('camera') if isinstance(meta.get('camera'), dict) else {}
    make = str(meta.get('camera_make') or old.get('make') or '').strip()
    model = str(meta.get('camera_model') or old.get('model') or '').strip()
    lens = str(meta.get('camera_lens') or old.get('lens') or '').strip()
    if model and make and not model.lower().startswith(make.lower()):
        model = f'{make} {model}'
    return ', '.join(p for p in (model, lens) if p)


def _details_html(photo: _Photo) -> str:
    """The details as a <dl>, or '' when there are none."""
    if not photo.details:
        return ''
    rows = ''.join(f'<dt>{_esc(label)}</dt><dd>{_esc(value)}</dd>'
                   for label, value in photo.details)
    return f'<dl class="img-meta">{rows}</dl>\n'


def _needs_osm(groups: List[_Group]) -> bool:
    """Whether any place name on the page came from OpenStreetMap."""
    return any(
        (desc.metadata or {}).get('osm_attribution_required')
        for group in groups for photo in group.all_photos()
        for desc in photo.item.descriptions
    )


def _json_script(data) -> str:
    """JSON that is safe inside a <script> element: no tag can start in it."""
    text = json.dumps(data, ensure_ascii=False, separators=(',', ':'))
    return text.replace('&', '\\u0026').replace('<', '\\u003c').replace('>', '\\u003e')


def _count(number: int, noun: str = 'photo') -> str:
    return f"{number:,} {noun}{'' if number == 1 else 's'}"


# ---------------------------------------------------------------------------
# Shared CSS fragments
# ---------------------------------------------------------------------------

_SKIP_LINK_CSS = """\
.skip-link {
    position: absolute;
    left: -9999px;
    top: auto;
    width: 1px;
    height: 1px;
    overflow: hidden;
    z-index: 9999;
}
.skip-link:focus {
    position: fixed;
    top: 0;
    left: 0;
    width: auto;
    height: auto;
    padding: .5rem 1rem;
    background: #0d6efd;
    color: #fff;
    font-size: 1rem;
    font-weight: 600;
    text-decoration: none;
    border-radius: 0 0 .25rem 0;
    outline: 3px solid #fff;
    outline-offset: 2px;
}
"""

_BASE_CSS = """\
*, *::before, *::after { box-sizing: border-box; }
:root {
    --color-text:         #212529;
    --color-text-muted:   #5c636a;
    --color-bg:           #f8f9fa;
    --color-surface:      #ffffff;
    --color-border:       #dee2e6;
    --color-control-border: #868e96;
    --color-accent:       #0d6efd;
    --color-accent-hover: #0b5ed7;
    --focus-outline:      2px solid #0d6efd;
    --focus-offset:       2px;
    --radius:             .5rem;
}
body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto,
                 "Helvetica Neue", Arial, sans-serif;
    font-size: 1rem;
    line-height: 1.6;
    color: var(--color-text);
    background: var(--color-bg);
    margin: 0;
    padding: 0;
}
a { color: var(--color-accent); }
a:hover { color: var(--color-accent-hover); }
a:focus-visible, button:focus-visible, summary:focus-visible {
    outline: var(--focus-outline);
    outline-offset: var(--focus-offset);
    border-radius: 2px;
}
.page-header {
    background: var(--color-surface);
    border-bottom: 1px solid var(--color-border);
    padding: 1.5rem 2rem;
}
.page-header h1 {
    margin: 0 0 .25rem 0;
    font-size: 1.75rem;
    color: var(--color-text);
}
.page-header .subtitle {
    color: var(--color-text-muted);
    font-size: .875rem;
    margin: 0;
}
main { padding: 1.5rem 2rem 3rem; }
.page-footer {
    border-top: 1px solid var(--color-border);
    padding: 1rem 2rem;
    font-size: .8rem;
    color: var(--color-text-muted);
    background: var(--color-surface);
}
.page-footer p { margin: .2rem 0; }
.toc {
    background: var(--color-surface);
    border: 1px solid var(--color-border);
    border-radius: var(--radius);
    padding: 1rem 1.5rem;
    margin-bottom: 2rem;
    max-width: 40rem;
}
.toc summary { font-size: 1.1rem; font-weight: 600; cursor: pointer; }
.toc ol { margin: .75rem 0 0 0; padding-left: 1.75rem; }
.toc li { padding: .2rem 0; }
.img-meta {
    display: grid;
    grid-template-columns: auto 1fr;
    gap: .2rem .75rem;
    font-size: .8rem;
    color: var(--color-text-muted);
    margin: .5rem 0 0 0;
}
.img-meta dt { font-weight: 600; white-space: nowrap; }
.img-meta dd { margin: 0; }
.desc-block { margin-bottom: .75rem; }
.desc-block:last-child { margin-bottom: 0; }
.desc-label {
    display: block;
    font-size: .75rem;
    font-weight: 600;
    color: var(--color-text-muted);
    text-transform: uppercase;
    letter-spacing: .05em;
    margin-bottom: .2rem;
}
"""


_GROUP_CSS = """\
.photo-group { margin-bottom: 3rem; }
.photo-group > h2 {
    font-size: 1.4rem;
    margin: 0 0 1rem 0;
    overflow-wrap: anywhere;
}
.photo-group > h3 {
    font-size: 1.1rem;
    margin: 2rem 0 1rem 0;
    overflow-wrap: anywhere;
}
.count {
    font-size: .875rem;
    font-weight: 400;
    color: var(--color-text-muted);
    margin-left: .5rem;
}
.still {
    font-size: .875rem;
    font-weight: 600;
    margin: 0 0 .5rem 0;
    overflow-wrap: anywhere;
}
.file-name {
    font-size: .8rem;
    color: var(--color-text-muted);
    margin: .5rem 0 0 0;
    overflow-wrap: anywhere;
}
"""


# ---------------------------------------------------------------------------
# Shared page structure builders
# ---------------------------------------------------------------------------

def _build_toc(groups: List[_Group]) -> str:
    """The Contents list: one link per folder, not per photo (#595). None for a
    page with a single group."""
    if len(groups) < 2:
        return ''
    links = '\n'.join(
        f'<li><a href="#group-{i}">{_esc(group.label)}</a> ({_count(len(group.all_photos()))})</li>'
        for i, group in enumerate(groups, start=1)
    )
    return (
        '<nav class="toc" aria-label="Contents">\n'
        '  <details open>\n'
        f'  <summary>Contents: {_count(len(groups), "folder")}</summary>\n'
        f'  <ol>\n{links}\n  </ol>\n'
        '  </details>\n'
        '</nav>\n'
    )


def _build_groups(groups: List[_Group], list_tag: str, list_class: str,
                  render: Callable[[_Photo, int], str]) -> str:
    """Every folder's section: its photos, then each video's stills.

    ``render(photo, level)`` gives one <li>; ``level`` is the heading level a
    heading inside it takes, one below the heading it sits under.
    """
    def photo_list(photos, level):
        items = '\n'.join(render(photo, level) for photo in photos)
        # role="list": Safari drops the role from a list with no bullets.
        return f'<{list_tag} class="{list_class}" role="list">\n{items}\n</{list_tag}>\n'

    sections = []
    for i, group in enumerate(groups, start=1):
        parts = [
            f'<section class="photo-group" aria-labelledby="group-{i}">\n'
            f'<h2 id="group-{i}">{_esc(group.label)} '
            f'<span class="count">{_count(len(group.all_photos()))}</span></h2>\n'
        ]
        if group.photos:
            parts.append(photo_list(group.photos, 3))
        for video, frames in group.videos:
            parts.append(
                f'<h3>Stills from video {_esc(video)} '
                f'<span class="count">{_count(len(frames), "still")}</span></h3>\n'
            )
            parts.append(photo_list(frames, 4))
        parts.append('</section>\n')
        sections.append(''.join(parts))
    return ''.join(sections)


def _img(photo: _Photo, thumbnail: bool) -> str:
    """The <img>, with its size so the page doesn't move as photos load."""
    src, size = photo.rel, photo.size
    if thumbnail and photo.thumb:
        src, size = photo.thumb, photo.thumb_size
    dimensions = f' width="{size[0]}" height="{size[1]}"' if size else ''
    return (f'<img src="{_url(src)}" alt="{_esc(photo.alt)}"{dimensions} '
            'loading="lazy" decoding="async">')


def _photo_link(photo: _Photo, css_class: str, thumbnail: bool) -> str:
    """The photo as a link to its full-size file. Its alt text names the link.

    In the grids the viewer's script opens a plain click itself; Ctrl+click,
    middle-click and a browser without JavaScript follow the link.
    """
    return (f'<a class="{css_class}" href="{_url(photo.rel)}">'
            f'{_img(photo, thumbnail)}</a>')


def _still_html(photo: _Photo) -> str:
    return f'<p class="still">{_esc(photo.still)}</p>\n' if photo.still else ''


def _html_head(title: str, groups: List[_Group], extra_css: str = '') -> str:
    now = datetime.now().strftime('%Y-%m-%d %H:%M')
    total = _count(sum(len(group.all_photos()) for group in groups))
    return (
        '<!DOCTYPE html>\n'
        '<html lang="en">\n'
        '<head>\n'
        '  <meta charset="UTF-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        f'  <title>{_esc(title)}</title>\n'
        '  <style>\n'
        + _SKIP_LINK_CSS
        + _BASE_CSS
        + _GROUP_CSS
        + extra_css
        + '  </style>\n'
        '</head>\n'
        '<body>\n'
        '  <a href="#main-content" class="skip-link">Skip to main content</a>\n'
        '  <header class="page-header">\n'
        f'    <h1>{_esc(title)}</h1>\n'
        f'    <p class="subtitle">{total}. Generated {_esc(now)}</p>\n'
        '  </header>\n'
        '  <main id="main-content">\n'
    )


def _html_foot(osm_needed: bool = False, after: str = '') -> str:
    """The footer, then ``after`` (the viewer and its script) outside it."""
    osm = ''
    if osm_needed:
        osm = (
            '    <p>Location data &copy; '
            '<a href="https://www.openstreetmap.org/copyright" rel="noopener">'
            'OpenStreetMap contributors</a></p>\n'
        )
    return (
        '  </main>\n'
        '  <footer class="page-footer">\n'
        + osm
        + '    <p>Exported with '
        f'<a href="{PROJECT_URL}" rel="noopener">'
        'Image Description Toolkit</a></p>\n'
        '  </footer>\n'
        + after
        + '</body>\n'
        '</html>\n'
    )


# ---------------------------------------------------------------------------
# The full-screen viewer, shared by Card Grid and Lightbox Grid (#592, #593)
# ---------------------------------------------------------------------------

_VIEWER_CSS = """\
.visually-hidden {
    position: absolute;
    width: 1px;
    height: 1px;
    margin: -1px;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
}
.viewer-open { overflow: hidden; }
#viewer {
    width: 100vw;
    height: 100vh;
    height: 100dvh;
    max-width: none;
    max-height: none;
    margin: 0;
    padding: 0;
    border: 0;
    background: #111;
    color: #f8f9fa;
    overflow: auto;
}
#viewer[open] { display: flex; flex-direction: column; }
#viewer :focus-visible {
    outline: 3px solid #fff;
    outline-offset: -3px;
    box-shadow: 0 0 0 3px #000 inset;
    border-radius: 2px;
}
.viewer-bar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: .5rem;
    padding: .5rem 1rem;
    background: #212529;
}
#viewer-position {
    flex: 1 1 12rem;
    font-size: 1rem;
    font-weight: 600;
    margin: 0;
    overflow-wrap: anywhere;
}
.viewer-button {
    display: inline-flex;
    align-items: center;
    gap: .35rem;
    min-width: 44px;
    min-height: 44px;
    padding: .4rem .8rem;
    border: 1px solid #adb5bd;
    border-radius: .375rem;
    background: #343a40;
    color: #fff;
    font: inherit;
    font-size: .9rem;
    text-decoration: none;
    cursor: pointer;
}
.viewer-button:hover { background: #495057; color: #fff; }
.viewer-button:disabled { color: #adb5bd; background: #212529; cursor: default; }
#viewer-stage {
    flex: 1 1 0;
    min-height: 10rem;
    position: relative;
    overflow: hidden;
    touch-action: pan-y pinch-zoom;
}
#viewer-stage img {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    object-fit: contain;
    cursor: pointer;
}
#viewer-stage img[hidden] { display: none; }
#viewer-status {
    position: absolute;
    inset: 0;
    margin: auto;
    height: 2rem;
    text-align: center;
    pointer-events: none;       /* it sits over the photo, which takes clicks */
}
.viewer-edge {
    position: absolute;
    top: 50%;
    transform: translateY(-50%);
    width: 3.5rem;
    height: 6rem;
    border: 0;
    border-radius: .375rem;
    background: rgba(0, 0, 0, .55);
    color: #fff;
    font-size: 2.5rem;
    line-height: 1;
    cursor: pointer;
}
.viewer-edge:hover { background: rgba(0, 0, 0, .85); }
.viewer-edge:disabled { visibility: hidden; }
#viewer-edge-previous { left: .5rem; }
#viewer-edge-next { right: .5rem; }
.viewer-info { background: #212529; padding: .5rem 1rem; }
.viewer-info summary { cursor: pointer; font-weight: 600; padding: .25rem 0; }
#viewer-text {
    max-height: 22vh;
    overflow-y: auto;
    padding-right: .5rem;
    overflow-wrap: anywhere;
}
#viewer-text p, #viewer-text ul, #viewer-text ol { margin: 0 0 .5rem 0; }
#viewer-text .desc-label, #viewer-text .file-name { color: #ced4da; }
"""

_VIEWER_HTML = """\
<dialog id="viewer" aria-labelledby="viewer-position">
  <div class="viewer-bar">
    <h2 id="viewer-position"></h2>
    <button type="button" class="viewer-button" id="viewer-previous"><span aria-hidden="true">&larr;</span> Previous</button>
    <button type="button" class="viewer-button" id="viewer-next">Next <span aria-hidden="true">&rarr;</span></button>
    <a class="viewer-button" id="viewer-full" target="_blank" rel="noopener">Full size<span class="visually-hidden"> (opens in a new tab)</span></a>
    <button type="button" class="viewer-button" id="viewer-close">Close</button>
  </div>
  <div id="viewer-stage">
    <p id="viewer-status"></p>
    <button type="button" class="viewer-edge" id="viewer-edge-previous" tabindex="-1" aria-hidden="true">&lsaquo;</button>
    <button type="button" class="viewer-edge" id="viewer-edge-next" tabindex="-1" aria-hidden="true">&rsaquo;</button>
  </div>
  <details class="viewer-info" open>
    <summary>Description</summary>
    <div id="viewer-text"></div>
  </details>
  <p class="visually-hidden" id="viewer-live" aria-live="polite"></p>
</dialog>
"""

_VIEWER_JS = """\
(function () {
    'use strict';

    var viewer = document.getElementById('viewer');
    // No <dialog> in this browser: the thumbnails stay plain links to the photos.
    if (!viewer || !viewer.showModal) { return; }

    function byId(id) { return document.getElementById(id); }

    var photos = JSON.parse(byId('gallery-data').textContent);
    var links = document.querySelectorAll('a.thumb');
    var stage = byId('viewer-stage');
    var previous = byId('viewer-previous');
    var next = byId('viewer-next');
    var text = byId('viewer-text');
    var picture = document.createElement('img');
    var preloaded = [];
    var current = 0;
    stage.insertBefore(picture, stage.firstChild);
    document.documentElement.className += ' js';

    // Descriptions arrive as ["p", "text", ["strong", "bold"]]. Only these tags
    // are ever made, and text goes in as text, so nothing in it can be markup.
    var TAGS = { p: 1, br: 1, strong: 1, em: 1, code: 1, ul: 1, ol: 1, li: 1 };
    function append(parent, nodes) {
        nodes.forEach(function (node) {
            if (typeof node === 'string') {
                parent.appendChild(document.createTextNode(node));
            } else if (TAGS[node[0]] === 1) {
                append(parent.appendChild(document.createElement(node[0])), node.slice(1));
            }
        });
    }

    function addLine(className, content) {
        if (!content) { return; }
        var line = document.createElement('p');
        line.className = className;
        line.textContent = content;
        text.appendChild(line);
    }

    function fillText(photo) {
        text.textContent = '';
        addLine('still', photo.still);
        if (photo.text) {
            photo.text.forEach(function (description) {
                addLine('desc-label', description.label);
                append(text, description.nodes);
            });
        } else {
            // Card Grid has the whole description on the card already.
            var card = links[current].closest('li').querySelector('.card-text');
            text.appendChild(card.cloneNode(true));
        }
        (photo.details || []).forEach(function (detail) {
            addLine('file-name', detail[0] + ': ' + detail[1]);
        });
        addLine('file-name', 'File: ' + photo.name);
        text.scrollTop = 0;
        updateScrolling();
    }

    // A description too long for its box is a Tab stop, so keys can scroll it.
    function updateScrolling() {
        if (text.scrollHeight > text.clientHeight + 1) {
            text.setAttribute('tabindex', '0');
            text.setAttribute('role', 'region');
            text.setAttribute('aria-label', 'Description text');
        } else {
            text.removeAttribute('tabindex');
            text.removeAttribute('role');
            text.removeAttribute('aria-label');
        }
    }

    function setHash(hash) {
        try {
            history.replaceState(null, '', location.pathname + location.search + hash);
        } catch (e) { /* some browsers refuse this for a page opened from disk */ }
    }

    function show(index) {
        var photo = photos[index];
        current = index;
        picture.hidden = true;
        byId('viewer-status').textContent = 'Loading\\u2026';
        picture.alt = photo.alt;
        picture.src = photo.src;
        byId('viewer-full').href = photo.src;
        byId('viewer-position').textContent = [
            'Photo ' + (index + 1) + ' of ' + photos.length, photo.group, photo.date
        ].filter(Boolean).join(', ');
        fillText(photo);
        setHash('#photo-' + (index + 1));

        var focused = document.activeElement;
        previous.disabled = byId('viewer-edge-previous').disabled = index === 0;
        next.disabled = byId('viewer-edge-next').disabled = index === photos.length - 1;
        // A button that turns off under the focus would drop it out of the viewer.
        if ((focused === previous || focused === next) && focused.disabled) { focusMove(focused); }

        preloaded = [index + 1, index - 1].filter(function (i) { return photos[i]; })
            .map(function (i) { var img = new Image(); img.src = photos[i].src; return img; });
    }

    function focusMove(not) {
        var first = not === next ? previous : next;
        var second = first === next ? previous : next;
        (!first.disabled ? first : !second.disabled ? second : byId('viewer-close')).focus();
    }

    // The one thing said on a move. The description isn't live: it can be
    // hundreds of words, and is there to read when it's wanted.
    function announce() {
        var photo = photos[current];
        byId('viewer-live').textContent = [
            'Photo ' + (current + 1) + ' of ' + photos.length, photo.group, photo.alt
        ].filter(Boolean).map(function (part) {
            return /[.!?\\u2026]$/.test(part) ? part : part + '.';
        }).join(' ');
    }

    function move(index) {
        if (index === current || !photos[index]) { return; }
        show(index);
        announce();
    }

    function open(index) {
        if (viewer.open) { move(index); return; }
        byId('viewer-live').textContent = '';
        document.documentElement.classList.add('viewer-open');
        // Filled first, so the dialog has its name, "Photo 3 of 120" and the
        // folder, when it opens and a screen reader reads it.
        show(index);
        viewer.showModal();
        updateScrolling();
        focusMove();
    }

    // From a link to one photo, nothing has said what the photo is.
    function openFromHash() {
        var index = indexFromHash();
        if (index < 0) { return; }
        var wasOpen = viewer.open;
        open(index);
        if (!wasOpen) {
            setTimeout(function () {
                if (viewer.open && current === index) {
                    byId('viewer-live').textContent = photos[index].alt;
                }
            }, 500);
        }
    }

    function indexFromHash() {
        var match = /^#photo-(\\d+)$/.exec(location.hash);
        var index = match ? Number(match[1]) - 1 : -1;
        return photos[index] ? index : -1;
    }

    Array.prototype.forEach.call(links, function (link, index) {
        link.addEventListener('click', function (e) {
            if (e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) { return; }
            e.preventDefault();
            open(index);
        });
    });

    previous.addEventListener('click', function () { move(current - 1); });
    next.addEventListener('click', function () { move(current + 1); });
    byId('viewer-close').addEventListener('click', function () { viewer.close(); });
    // The photo and its edge buttons are for mouse and touch: pressing them
    // leaves the focus on the toolbar.
    stage.addEventListener('mousedown', function (e) { e.preventDefault(); });
    [['viewer-edge-previous', -1], ['viewer-edge-next', 1]].forEach(function (edge) {
        byId(edge[0]).addEventListener('click', function () { move(current + edge[1]); });
    });

    picture.addEventListener('load', function () {
        picture.hidden = false;
        byId('viewer-status').textContent = '';
    });
    picture.addEventListener('error', function () {
        byId('viewer-status').textContent = 'This photo could not be loaded.';
    });

    var touch = null;
    var swiped = 0;
    picture.addEventListener('click', function () {
        if (Date.now() - swiped > 500) { move(current + 1); }
    });
    stage.addEventListener('touchstart', function (e) {
        var zoomed = window.visualViewport && window.visualViewport.scale > 1.01;
        touch = e.touches.length === 1 && !zoomed
            ? { x: e.touches[0].clientX, y: e.touches[0].clientY } : null;
    }, { passive: true });
    stage.addEventListener('touchend', function (e) {
        if (!touch || !e.changedTouches.length) { return; }
        var dx = e.changedTouches[0].clientX - touch.x;
        var dy = e.changedTouches[0].clientY - touch.y;
        touch = null;
        if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy)) {
            swiped = Date.now();
            move(current + (dx < 0 ? 1 : -1));
        }
    }, { passive: true });

    viewer.addEventListener('keydown', function (e) {
        if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) { return; }
        var target = {
            ArrowLeft: current - 1, ArrowRight: current + 1, Home: 0, End: photos.length - 1
        }[e.key];
        if (target === undefined) { return; }
        // Home and End scroll a long description while the focus is in it.
        if (e.target === text && (e.key === 'Home' || e.key === 'End')) { return; }
        e.preventDefault();
        move(target);
    });

    viewer.addEventListener('close', function () {
        document.documentElement.classList.remove('viewer-open');
        picture.removeAttribute('src');
        preloaded = [];
        setHash('');
        // To the photo that was showing, not the one first opened.
        links[current].focus({ preventScroll: true });
        links[current].scrollIntoView({ block: 'center' });
    });

    window.addEventListener('resize', updateScrolling);
    window.addEventListener('hashchange', openFromHash);
    openFromHash();
}());
"""


def _viewer(groups: List[_Group], with_text: bool) -> str:
    """The viewer's dialog, the photos' data and the script.

    ``with_text`` puts the descriptions in the data. Card Grid leaves them out:
    each card has its own on the page, and the viewer shows a copy of that.
    """
    data = []
    for group in groups:
        for photo in group.all_photos():
            entry = {'src': _url(photo.rel), 'alt': photo.alt, 'name': photo.name}
            if len(groups) > 1:
                entry['group'] = group.label
            if photo.date:
                entry['date'] = photo.date
            if with_text:
                entry['text'] = [
                    {'label': d['label'], 'nodes': _nodes(d['text'])} for d in photo.descriptions
                ]
            if photo.still:
                entry['still'] = photo.still
            details = [row for row in photo.details if row[0] != 'Photo Date']
            if details:
                entry['details'] = details
            data.append(entry)
    return (
        _VIEWER_HTML
        + f'<script type="application/json" id="gallery-data">{_json_script(data)}</script>\n'
        + f'<script>\n{_VIEWER_JS}</script>\n'
    )


# ---------------------------------------------------------------------------
# Style: Card Grid
# ---------------------------------------------------------------------------

_CARD_GRID_CSS = """\
.gallery-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(min(280px, 100%), 1fr));
    gap: 1.5rem;
    list-style: none;
    padding: 0;
    margin: 0;
}
.card {
    background: var(--color-surface);
    border: 1px solid var(--color-border);
    border-radius: var(--radius);
    overflow: hidden;
}
.card .thumb {
    display: block;
    aspect-ratio: 4 / 3;
    background: #e9ecef;
}
.card .thumb:focus-visible { outline-offset: -3px; outline-width: 3px; }
.card .thumb img {
    width: 100%;
    height: 100%;
    object-fit: cover;
    display: block;
}
.card-body { padding: 1rem; }
.card-desc {
    font-size: .875rem;
    color: #343a40;
    line-height: 1.5;
}
.card-desc > :first-child { margin-top: 0; }
.card-desc > :last-child { margin-bottom: 0; }
/* Shortened by sight only, and only when the viewer is there to show it all.
   The full text stays in the page for screen readers. */
.js .card .card-desc {
    display: -webkit-box;
    -webkit-line-clamp: 4;
    -webkit-box-orient: vertical;
    overflow: hidden;
}
#viewer .card-desc { color: inherit; font-size: 1rem; }
"""


def _generate_card_grid(groups: List[_Group], title: str) -> str:
    def card(photo: _Photo, _level: int) -> str:
        descriptions = _render_descriptions_html(photo.descriptions, 'card-desc')
        return (
            f'<li class="card" id="photo-{photo.number}">\n'
            f'  {_photo_link(photo, "thumb", thumbnail=True)}\n'
            f'  <div class="card-body">\n'
            f'{_still_html(photo)}'
            f'<div class="card-text">{descriptions}</div>\n'
            f'{_details_html(photo)}'
            f'<p class="file-name">{_esc(photo.name)}</p>\n'
            f'  </div>\n'
            f'</li>'
        )
    return (
        _html_head(title, groups, _VIEWER_CSS + _CARD_GRID_CSS)
        + _build_toc(groups)
        + _build_groups(groups, 'ul', 'gallery-grid', card)
        + _html_foot(_needs_osm(groups), after=_viewer(groups, with_text=False))
    )


# ---------------------------------------------------------------------------
# Style: Photo Essay
# ---------------------------------------------------------------------------

_PHOTO_ESSAY_CSS = """\
.essay-list {
    list-style: none;
    padding: 0;
    margin: 0;
    display: flex;
    flex-direction: column;
    gap: 3rem;
}
.essay-entry {
    background: var(--color-surface);
    border: 1px solid var(--color-border);
    border-radius: var(--radius);
    overflow: hidden;
    display: grid;
    grid-template-columns: 1fr 1fr;
    min-height: 320px;
}
/* Alternate image side for even entries using CSS order — DOM order unchanged */
.essay-entry:nth-child(even) .essay-photo { order: 2; }
.essay-photo {
    display: flex;
    align-items: center;
    background: #e9ecef;
}
.essay-photo:focus-visible { outline-offset: -3px; outline-width: 3px; }
/* The whole photo: cropping it to fill its half cut off edges, often heads. */
.essay-photo img {
    width: 100%;
    height: auto;
    max-height: 90vh;
    object-fit: contain;
    display: block;
}
.essay-text {
    padding: 2rem;
    display: flex;
    flex-direction: column;
    justify-content: center;
    min-width: 0;
}
.essay-title {
    font-size: 1.1rem;
    font-weight: 600;
    margin: 0 0 1rem 0;
    overflow-wrap: anywhere;
    color: var(--color-text);
}
.essay-desc {
    font-size: 1rem;
    color: #343a40;
    line-height: 1.7;
}
@media (max-width: 640px) {
    .essay-entry { grid-template-columns: 1fr; }
    .essay-entry:nth-child(even) .essay-photo { order: unset; }
}
"""


def _generate_photo_essay(groups: List[_Group], title: str) -> str:
    def entry(photo: _Photo, level: int) -> str:
        return (
            f'<li class="essay-entry" id="photo-{photo.number}">\n'
            f'  {_photo_link(photo, "essay-photo", thumbnail=False)}\n'
            f'  <div class="essay-text">\n'
            f'<h{level} class="essay-title">{_esc(photo.name)}</h{level}>\n'
            f'{_still_html(photo)}'
            f'{_render_descriptions_html(photo.descriptions, "essay-desc")}\n'
            f'{_details_html(photo)}'
            f'  </div>\n'
            f'</li>'
        )
    return (
        _html_head(title, groups, _PHOTO_ESSAY_CSS)
        + _build_toc(groups)
        + _build_groups(groups, 'ol', 'essay-list', entry)
        + _html_foot(_needs_osm(groups))
    )


# ---------------------------------------------------------------------------
# Style: Lightbox Grid
# ---------------------------------------------------------------------------

_LIGHTBOX_GRID_CSS = """\
.thumb-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(min(180px, 100%), 1fr));
    gap: 1rem;
    list-style: none;
    padding: 0;
    margin: 0;
}
.thumb-grid .thumb {
    display: block;
    border: 2px solid var(--color-control-border);
    border-radius: var(--radius);
    background: #e9ecef;
    overflow: hidden;
}
.thumb-grid .thumb:hover { border-color: var(--color-accent); }
.thumb-grid .thumb img {
    width: 100%;
    height: auto;
    aspect-ratio: 1;
    object-fit: cover;
    display: block;
}
"""


def _generate_lightbox_grid(groups: List[_Group], title: str) -> str:
    def tile(photo: _Photo, _level: int) -> str:
        return (f'<li id="photo-{photo.number}">'
                f'{_photo_link(photo, "thumb", thumbnail=True)}</li>')
    return (
        _html_head(title, groups, _VIEWER_CSS + _LIGHTBOX_GRID_CSS)
        + _build_toc(groups)
        + _build_groups(groups, 'ul', 'thumb-grid', tile)
        + _html_foot(_needs_osm(groups), after=_viewer(groups, with_text=True))
    )


# ---------------------------------------------------------------------------
# Style: Simple List
# ---------------------------------------------------------------------------

_SIMPLE_LIST_CSS = """\
.image-list {
    list-style: none;
    padding: 0;
    margin: 0;
    display: flex;
    flex-direction: column;
    gap: 3rem;
}
.image-entry {
    background: var(--color-surface);
    border: 1px solid var(--color-border);
    border-radius: var(--radius);
    overflow: hidden;
}
.entry-photo { display: block; background: #e9ecef; }
.entry-photo:focus-visible { outline-offset: -3px; outline-width: 3px; }
.entry-photo img {
    width: 100%;
    height: auto;
    max-height: 520px;
    object-fit: contain;
    display: block;
}
.entry-body { padding: 1.5rem; }
.entry-title {
    font-size: 1.15rem;
    font-weight: 600;
    margin: 0 0 1rem 0;
    overflow-wrap: anywhere;
    color: var(--color-text);
}
.entry-desc {
    font-size: 1rem;
    color: #343a40;
    line-height: 1.7;
}
"""


def _generate_simple_list(groups: List[_Group], title: str) -> str:
    def entry(photo: _Photo, level: int) -> str:
        return (
            f'<li class="image-entry" id="photo-{photo.number}">\n'
            f'  {_photo_link(photo, "entry-photo", thumbnail=False)}\n'
            f'  <div class="entry-body">\n'
            f'<h{level} class="entry-title">{_esc(photo.name)}</h{level}>\n'
            f'{_still_html(photo)}'
            f'{_render_descriptions_html(photo.descriptions, "entry-desc")}\n'
            f'{_details_html(photo)}'
            f'  </div>\n'
            f'</li>'
        )
    return (
        _html_head(title, groups, _SIMPLE_LIST_CSS)
        + _build_toc(groups)
        + _build_groups(groups, 'ol', 'image-list', entry)
        + _html_foot(_needs_osm(groups))
    )


_GENERATORS = {
    'card_grid':     _generate_card_grid,
    'photo_essay':   _generate_photo_essay,
    'lightbox_grid': _generate_lightbox_grid,
    'simple_list':   _generate_simple_list,
}
