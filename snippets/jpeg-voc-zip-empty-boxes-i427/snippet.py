"""JPEG images in one folder of a zip and a Pascal VOC XML per image in another, paired by file name, where some
`<object>` boxes have no area and the images may be of more than one size: one image per z plane, or (with
`params.boxes`) the boxes of its XML painted on the same plane.

The one url names the zip. `params.images` and `params.annotations` are patterns over its member names; a plane
is a file name (without folder and extension) that both match, in sorted order. Open reads the zip's directory
and every matched XML (they lie together in the zip: one long read), so everything the XMLs say is settled there:

- the `<size>` of every image. Where the XMLs state more than one, `params.size` [height, width] picks the files
  of one size: one array per size, each plane exactly its file;
- every `<name>` the XMLs use, held against `params.classes`;
- every box. One whose xmin equals its xmax or whose ymin equals its ymax covers no pixel: it is left out, the
  other objects keeping their object numbers, and `params.empty_boxes` is how many such boxes the array's XMLs
  hold. Open raises on another number and lists every one.

A plane of boxes costs no further bytes; a plane of images is its JPEG, read in one long read and decoded whole.
"""
from collections import Counter
from fnmatch import fnmatchcase
from typing import BinaryIO
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
LABEL_ONLY = ("classes", "empty_boxes")
SHOWN = 40              # folders, names, sizes or classes listed in an error before it is cut
EMPTY_SHOWN = 100       # ... and boxes without area: all of them, short of a set that is mostly such boxes
ID_MAX = 65535          # the boxes are uint16
BLOCK = 1 << 20         # io.open caches a remote file in blocks of this size; a short read costs each a request
LONG = 32 * BLOCK       # the longest single read of the read-ahead: it is held in memory once
SLACK = 1024            # bytes allowed for a member's local header beyond its name
HEAD = 1 << 16          # bytes of a JPEG read for its header before the whole file is
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

Size = tuple[int, int]                              # height, width
Box = tuple[int, str, int, int, int, int]           # object number in its file (from 1), name, xmin, ymin, xmax, ymax
Voc = tuple[Size, list[Box], list[Box]]             # <size>, the boxes with area, the boxes without
Header = tuple[int, int, int, int | None]           # height, width, samples, Exif orientation


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _on_disk(f: BinaryIO) -> bool:
    """Whether `f` is a file of this machine (a zip `io` holds whole), not one read by range requests."""
    try:
        f.fileno()
        return True
    except OSError:
        return False


def _open_zip(url: str, io: IO) -> tuple[ZipFile, BinaryIO | None]:
    """(the zip at `url`, the range-backed file it is read through or None when it is on disk). Read by range when
    it can be, else staged whole (a server without Range)."""
    try:
        try:
            f = io.open(url)
            return ZipFile(f), None if _on_disk(f) else f
        except NeedsFetch:      # raised by the first read of a server that ignores Range
            return ZipFile(io.fetch(url)), None
    except BadZipFile:
        raise ValueError(f"{url} is not a zip file; the url names the zip that holds the images and their XMLs, "
                         "and params.images and params.annotations the files inside it") from None


def _read_ahead(f: BinaryIO, zf: ZipFile, members: list[str]) -> None:
    """Read, in long reads, the parts of the remote zip that reading `members` will ask for: each from its local
    header to the end of its data. `io` caches a file in 1 MiB blocks and asks for each missing block of a short
    read in a request of its own, while one read over several blocks is one request (to 8 MiB); a host that
    limits requests (Zenodo) is slow at the former. Members are joined where less than a block lies between
    them, so no block is read that the member reads would not read: the XMLs of one folder, which lie together
    in the zip, are one read."""
    size = f.seek(0, 2)
    spans: list[list[int]] = []
    for info in sorted((zf.getinfo(m) for m in members), key=lambda i: i.header_offset):
        start = info.header_offset
        end = min(size, start + 30 + len(info.filename.encode()) + SLACK + info.compress_size)
        if spans and start - spans[-1][1] <= BLOCK:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end])
    for start, end in spans:
        for at in range(start, end, LONG):
            f.seek(at)
            f.read(min(LONG, end - at))


def _stem(name: str) -> str:
    """A member's file name without its folder and extension: `a/images/2_36.JPG` and `a/labels/2_36.xml` give
    2_36."""
    base = name.rpartition("/")[2]
    stem, dot, _ = base.rpartition(".")
    return stem if dot and stem else base


def _offers(names: list[str]) -> str:
    """What the zip holds, as patterns a binding can use: one per folder and extension, with its file count."""
    count: Counter[str] = Counter()
    for name in names:
        folder, slash, base = name.rpartition("/")
        ext = base.rpartition(".")[2] if "." in base[1:] else ""
        count[f"{folder}{slash}*" + (f".{ext}" if ext else "")] += 1
    return _cut([f"'{pattern}' ({n})" for pattern, n in sorted(count.items())])


def _pick(names: list[str], pattern: object, param: str, what: str, url: str) -> dict[str, str]:
    """The members `pattern` matches, by stem. A missing pattern, one that matches nothing and one that matches
    two files of one stem raise, naming what the zip holds."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{param} is required: an fnmatch pattern over the zip's member names for {what}, "
                         f"got {pattern!r}. {url} holds: {_offers(names)}")
    by_stem: dict[str, str] = {}
    for name in sorted(n for n in names if fnmatchcase(n, pattern)):
        if _stem(name) in by_stem:
            raise ValueError(f"params.{param} {pattern!r} matches two files named {_stem(name)!r} "
                             f"({by_stem[_stem(name)]}, {name}); the planes are told apart by file name, so one "
                             f"array holds one folder. {url} holds: {_offers(names)}")
        by_stem[_stem(name)] = name
    if not by_stem:
        raise ValueError(f"params.{param} {pattern!r} matches no member of {url}, which holds: {_offers(names)}")
    return by_stem


def _whole(node: ElementTree.Element | None, tag: str, where: str) -> int:
    """The whole number in `node`'s child <tag>."""
    text = node.findtext(tag) if node is not None else None
    try:
        value = float(text)
    except (TypeError, ValueError):
        raise ValueError(f"{where}: <{tag}> is missing or not a number: {text!r}") from None
    if not value.is_integer():      # NaN and inf are not, either
        raise ValueError(f"{where}: <{tag}> {text!r} is not a whole number of pixels; this snippet reads whole "
                         "pixel coordinates only")
    return int(value)


def _voc(data: bytes, where: str) -> Voc:
    """((height, width) from <size>, the <object> boxes with area, the ones without) of a Pascal VOC annotation,
    each list in file order and each box with its object number in the file, from 1. A box covers the pixels
    [ymin, ymax) x [xmin, xmax); one whose xmin equals its xmax or whose ymin equals its ymax has none. Corners in
    the wrong order and a box that reaches past its image raise."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{where}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{where}: not an XML file ({e})") from None
    if root.tag != "annotation":
        raise ValueError(f"{where}: root element <{root.tag}>, not a Pascal VOC <annotation>")
    size = root.find("size")
    ny, nx = _whole(size, "height", f"{where} <size>"), _whole(size, "width", f"{where} <size>")
    if ny <= 0 or nx <= 0:
        raise ValueError(f"{where}: <size> {nx}x{ny} (width x height) is not an image size")
    boxes: list[Box] = []
    empty: list[Box] = []
    for i, obj in enumerate(root.findall("object"), 1):
        label = (obj.findtext("name") or "").strip()
        if not label:
            raise ValueError(f"{where}: object {i} has no <name>")
        bb = obj.find("bndbox")
        x0, y0, x1, y1 = (_whole(bb, t, f"{where} object {i} ({label!r}) <bndbox>")
                          for t in ("xmin", "ymin", "xmax", "ymax"))
        said = f"object {i} ({label!r}, x {x0}..{x1}, y {y0}..{y1})"
        if x0 > x1 or y0 > y1:
            raise ValueError(f"{where}: {said} has xmin above xmax or ymin above ymax; this snippet takes a box "
                             "whose two edges meet for one without area, not one whose corners are swapped")
        if x0 < 0 or y0 < 0 or x1 > nx or y1 > ny:
            raise ValueError(f"{where}: {said} reaches past its image, {nx} wide and {ny} high by its <size>; "
                             "this snippet does not cut boxes to the image")
        (empty if x0 == x1 or y0 == y1 else boxes).append((i, label, x0, y0, x1, y1))
    if len(boxes) + len(empty) > ID_MAX:
        raise ValueError(f"{where}: {len(boxes) + len(empty)} objects do not fit uint16 ids")
    return (ny, nx), boxes, empty


def _orientation(exif: bytes) -> int | None:
    """The Orientation tag (0x0112) of a TIFF-structured Exif block's first IFD, or None."""
    order = {b"II": "little", b"MM": "big"}.get(exif[:2])
    if order is None or len(exif) < 8:
        return None
    ifd = int.from_bytes(exif[4:8], order)
    for k in range(int.from_bytes(exif[ifd:ifd + 2], order)):
        entry = exif[ifd + 2 + 12 * k:ifd + 14 + 12 * k]
        if len(entry) == 12 and int.from_bytes(entry[:2], order) == 0x0112:
            return int.from_bytes(entry[8:10], order)
    return None


def _jpeg_header(data: bytes, where: str) -> Header | None:
    """(height, width, samples, Exif orientation or None) from the segments before the scan of an 8-bit JPEG, or
    None when `data` ends before its start-of-frame segment; nothing is decoded."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{where} is not a JPEG (it starts {data[:4]!r}); this snippet reads JPEG images only")
    pos, orientation = 2, None
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            break
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
            pos += 2
            continue
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if marker == 0xE1 and data[pos + 4:pos + 10] == b"Exif\x00\x00" and orientation is None:
            orientation = _orientation(data[pos + 10:pos + 2 + length])
        if marker in SOF:
            if pos + 10 > len(data):
                break
            if data[pos + 4] != 8:
                raise ValueError(f"{where}: {data[pos + 4]}-bit JPEG; this snippet reads 8-bit JPEGs only")
            return (int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big"),
                    data[pos + 9], orientation)
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + length
    return None


class _Stack:
    """One file per z plane."""
    access = "plane"            # any y/x region of a plane costs its whole file
    voxel_size_nm = None        # a JPEG's density is a print size, and VOC XML has none

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self) -> None:
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _plane(self, k: int) -> np.ndarray:
        last = self._last
        if last is None or last[0] != k:
            last = self._last = (k, self._build(k))
        return last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z])[idx].copy()     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


class _Images(_Stack):
    """The JPEGs: (Y, X) per plane for grey files, (3, Y, X) for colour ones (c = R, G, B)."""

    def __init__(self, zf: ZipFile, remote: BinaryIO | None, url: str, members: list[str], size: Size) -> None:
        super().__init__()
        self._zip, self._remote, self._url, self._members, self._size = zf, remote, url, members, size
        self._samples = self._check(0, self._first_header())
        self.axes = "zcyx" if self._samples == 3 else "zyx"
        self.shape = (len(members), *((3,) if self._samples == 3 else ()), *size)
        self.dtype = np.dtype("uint8")

    def _where(self, k: int) -> str:
        return f"{self._url}::{self._members[k]}"

    def _first_header(self) -> Header:
        """The header of the first image, from the start of its member (the whole member where the header is
        longer than that)."""
        with self._zip.open(self._members[0]) as fh:
            data = fh.read(HEAD)
            header = _jpeg_header(data, self._where(0))
            if header is None:
                header = _jpeg_header(data + fh.read(), self._where(0))
        if header is None:
            raise ValueError(f"{self._where(0)}: no JPEG start-of-frame segment found")
        return header

    def _check(self, k: int, found: Header) -> int:
        """The sample count of file k, whose height and width must be what its XML's <size> says and whose stored
        pixels must be the picture as it is shown (no Exif turn)."""
        ny, nx, samples, orientation = found
        if samples not in (1, 3):
            raise ValueError(f"{self._where(k)}: a JPEG of {samples} samples; this snippet reads grey and "
                             "three-sample (RGB) JPEGs only")
        if (ny, nx) != self._size:
            raise ValueError(f"{self._where(k)}: the JPEG is {ny}x{nx} (height x width) but the <size> of its XML "
                             f"says {self._size[0]}x{self._size[1]}; the planes and the boxes are placed by "
                             "<size>, so the two must agree")
        if orientation not in (None, 1):
            raise ValueError(f"{self._where(k)}: Exif orientation {orientation}, so the stored pixels are turned "
                             "against the picture as a viewer shows it; this snippet cannot tell which of the two "
                             "its XML's <size> and box coordinates mean")
        return samples

    def _build(self, k: int) -> np.ndarray:
        """Image k as (Y, X) or (3, Y, X). A remote zip is first read in one long read from the member's local
        header to its end, which `io` asks for in a request or two; zipfile then inflates the member and checks
        its CRC."""
        if self._remote is not None:
            _read_ahead(self._remote, self._zip, [self._members[k]])
        data = self._zip.read(self._members[k])
        header = _jpeg_header(data, self._where(k))
        if header is None:
            raise ValueError(f"{self._where(k)}: no JPEG start-of-frame segment found")
        self._check(k, header)
        try:
            img = np.asarray(imagecodecs.jpeg_decode(data))
        except (ValueError, RuntimeError) as e:
            raise ValueError(f"{self._where(k)}: the JPEG does not decode ({e})") from None
        if img.dtype != self.dtype or img.ndim not in (2, 3):
            raise ValueError(f"{self._where(k)}: decoded as {img.dtype} {img.shape}; this snippet reads 8-bit grey "
                             "(Y, X) and colour (Y, X, 3) JPEGs only")
        samples = self._check(k, (img.shape[0], img.shape[1], 1 if img.ndim == 2 else img.shape[2], header[3]))
        if samples != self._samples:
            kinds = {1: "grey", 3: "colour"}
            raise ValueError(f"{self._where(k)}: a {kinds[samples]} JPEG, but the array's first file "
                             f"({self._members[0]}) is {kinds[self._samples]}; all files of one array must agree")
        return img if samples == 1 else np.moveaxis(img, 2, 0)


class _Boxes(_Stack):
    """The boxes of each XML painted on its plane: uint16, 0 where no box is."""

    def __init__(self, boxes: list[list[Box]], size: Size, mode: str, classes: list[str]) -> None:
        super().__init__()
        self._boxes, self._mode = boxes, mode
        self._ids = {label: i + 1 for i, label in enumerate(classes)}
        self.axes = "zyx"
        self.shape = (len(boxes), *size)
        self.dtype = np.dtype("uint16")

    def _build(self, k: int) -> np.ndarray:
        """The boxes with area of file k, filled over the pixels [ymin, ymax) x [xmin, xmax), largest first, so
        the smaller of two overlapping boxes is on top; file order breaks ties, the later box on top. instance:
        the object's 1-based number in the file (a box without area keeps its number, which no pixel then has);
        semantic: 1-based position of the object's name in `classes`."""
        plane = np.zeros(self.shape[1:], self.dtype)
        for i, label, x0, y0, x1, y1 in sorted(self._boxes[k], key=lambda b: (-(b[4] - b[2]) * (b[5] - b[3]), b[0])):
            plane[y0:y1, x0:x1] = i if self._mode == "instance" else self._ids[label]
        return plane


def _member(url: str) -> str:
    """The zip member a url names after `::` in its path, '' when it names none."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return "" if at < 0 else url[at + 2:]


def _is_whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _sizes(parsed: dict[str, Voc], stems: list[str]) -> str:
    """Every <size> the XMLs state, as params.size takes it, with its file count and first file."""
    first: dict[Size, str] = {}
    count: Counter[Size] = Counter()
    for stem in stems:
        first.setdefault(parsed[stem][0], stem)
        count[parsed[stem][0]] += 1
    return _cut([f"[{ny}, {nx}] ({count[ny, nx]} files, the first {first[ny, nx]})" for ny, nx in sorted(count)])


def _names(parsed: dict[str, Voc], stems: list[str]) -> Counter[str]:
    """How many objects of each <name> the XMLs of `stems` hold, boxes without area among them."""
    return Counter(box[1] for stem in stems for boxes in parsed[stem][1:] for box in boxes)


def _offer(used: Counter[str]) -> str:
    return _cut([f"{label!r} ({n})" for label, n in sorted(used.items())]) or "no object at all"


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    size, mode, classes, declared = (p.get(k) for k in ("size", "boxes", "classes", "empty_boxes"))
    if len(src.urls) != 1 or _member(src.urls[0]):
        raise ValueError(f"the urls must be one url that names the zip, got {list(src.urls)}; the patterns for "
                         "the files inside it go in params.images (e.g. 'set/images/*.JPG') and "
                         "params.annotations (e.g. 'set/labels/*.xml'), not after `::`")
    url = src.urls[0]
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the images), got {mode!r}")
    if mode is None and (given := [k for k in LABEL_ONLY if p.get(k) is not None]):
        raise ValueError(f"params.{' and params.'.join(given)} belong to the array of boxes: set params.boxes to "
                         f"one of {BOX_MODES}, or leave them out for the array of images")
    if size is not None and not (isinstance(size, (list, tuple)) and len(size) == 2
                                 and all(_is_whole(n) and n > 0 for n in size)):
        raise ValueError(f"params.size must be [height, width], two whole numbers above 0 as an XML's <size> "
                         f"states them (e.g. [1216, 1824]), got {size!r}")
    if declared is not None and not (_is_whole(declared) and declared >= 0):
        raise ValueError(f"params.empty_boxes must be a whole number from 0, got {declared!r}")
    zf, remote = _open_zip(url, io)
    names = [n for n in zf.namelist() if not n.endswith("/")]
    images = _pick(names, p.get("images"), "images", "the JPEGs, e.g. 'set/images/*.JPG'", url)
    xmls = _pick(names, p.get("annotations"), "annotations",
                 "the Pascal VOC XMLs, one per image and named like it, e.g. 'set/labels/*.xml'", url)
    lone_images, lone_xmls = sorted(set(images) - set(xmls)), sorted(set(xmls) - set(images))
    if lone_images or lone_xmls:
        raise ValueError(f"{url}: params.images and params.annotations do not match the same file names: "
                         f"{len(lone_images)} of {len(images)} images have no XML ({_cut(lone_images) or 'none'}) "
                         f"and {len(lone_xmls)} of {len(xmls)} XMLs have no image ({_cut(lone_xmls) or 'none'}). "
                         "A plane is an image and the XML of its name, and this snippet leaves no file out. The "
                         f"zip holds: {_offers(names)}")
    stems = sorted(images)
    if remote is not None:
        _read_ahead(remote, zf, [xmls[stem] for stem in stems])
    # zipfile inflates a member and checks its CRC
    parsed = {stem: _voc(zf.read(xmls[stem]), f"{url}::{xmls[stem]}") for stem in stems}
    stated = {parsed[stem][0] for stem in stems}
    if size is None and len(stated) > 1:
        raise ValueError(f"the {len(stems)} XMLs matched by {p.get('annotations')!r} state {len(stated)} image "
                         "sizes, and an array holds the files of one: set params.size to [height, width], one "
                         f"array per size (the images and their boxes alike). The sizes: {_sizes(parsed, stems)}")
    want = tuple(size) if size is not None else next(iter(stated))
    chosen = [stem for stem in stems if parsed[stem][0] == want]
    if not chosen:
        raise ValueError(f"params.size {list(want)} is the <size> of none of the {len(stems)} XMLs matched by "
                         f"{p.get('annotations')!r}. The sizes ([height, width]): {_sizes(parsed, stems)}")
    if mode is None:
        return _Images(zf, remote, url, [images[stem] for stem in chosen], want)
    of_size = f" whose <size> is {list(want)}" if len(stated) > 1 else ""
    told = f"the {len(chosen)} XMLs matched by {p.get('annotations')!r}{of_size}"
    wrong: list[str] = []
    used = _names(parsed, chosen)
    offer = f"{told} use, with their object counts: {_offer(used)}"
    if len(stated) > 1:
        offer += (f"; all {len(stems)} matched XMLs, whatever their <size>, use: {_offer(_names(parsed, stems))} "
                  "(one list for the arrays of every size gives them the same class ids)")
    if not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
            and all(isinstance(c, str) and c for c in classes)):
        wrong.append("params.classes is required with params.boxes: every object <name> the array's XMLs use, as "
                     f"a list of distinct names in class id order, got {classes!r}; {offer}")
    elif unknown := sorted(label for label in used if label not in classes):
        wrong.append(f"params.classes {classes} lacks {unknown}; {offer}")
    empty = [f"{xmls[stem]} object {i} of {len(parsed[stem][1]) + len(parsed[stem][2])} ({label!r}, x {x0}..{x1}, "
             f"y {y0}..{y1})" for stem in chosen for i, label, x0, y0, x1, y1 in parsed[stem][2]]
    if len(empty) != (declared or 0):
        wrong.append(f"params.empty_boxes is {declared!r}, but {told} hold {len(empty)} box(es) whose xmin equals "
                     f"xmax or whose ymin equals ymax, among {sum(used.values())} objects"
                     + (f": {_cut(empty, EMPTY_SHOWN)}" if empty else "")
                     + ". Such a box has no area: it covers no pixel and is left out, the other objects keeping "
                     f"their object numbers. Set params.empty_boxes to {len(empty)} to say that these are left out"
                     + ("" if empty else " (or drop it)"))
    if wrong:
        raise ValueError(f"{url}: " + " ALSO: ".join(wrong))
    return _Boxes([parsed[stem][1] for stem in chosen], want, mode, classes)
