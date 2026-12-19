"""The loose RGB pictures of a Figshare article, found through the article's own JSON document, one file per z
plane on a canvas the binding gives; and, with `params.classes`, the class that each file's name starts with as a
label on the same planes.

The url is the article document of the Figshare API, `https://api.figshare.com/v2/articles/<id>` (or
`.../<id>/versions/<v>`): a JSON object whose `files` are `{"name": <file name>, "download_url": <where its bytes
are>, ...}`, one per file of the article, all in one answer. An article has no directory index and its files have
urls without a name (`https://ndownloader.figshare.com/files/<file id>`), so no glob url can stand for them; and
the API host answers a request carrying Range with the whole document, so the document is read whole
(`io.fetch`).

The files of the array are those whose `name` `params.glob` matches (fnmatch), sorted by name, and file k is
plane k. Each is fetched from its `download_url`.

A file is one picture of three 8-bit samples a pixel, R, G, B, and what it is is read from its first bytes, not
from its name: a JPEG (8 bits, 3 components, as its decoder gives them), or a TIFF of one page (8 bits, RGB,
chunky). The article this was written for names all 790 files `.jpg` and 91 of them are uncompressed TIFFs that
ImageJ wrote. An array has one shape and the pictures differ in size, so every plane is `params.canvas` (height,
width): the file's pixels unchanged at the top left of its plane, 0 beyond them. Nothing is cropped or resampled:
a file larger than the canvas raises.

- without `classes`: the pictures, `zcyx` uint8, the samples R, G, B as c;
- with `classes` (name prefix -> class id): a label, `zyx` uint8 on the same planes and canvas. Plane k holds the
  id of file k's prefix over the height x width of file k as its header states them, and 0 beyond. The prefix of
  a name is the name without its ending and without the number that closes it, written `_<digits>` or
  ` (<digits>)`: `anadenanthera` for `anadenanthera_17.jpg`, `urochloa` for `urochloa (4).jpg`.

`open_array` reads the document and the header of the first file. `read` fetches the file of each plane it is
asked for, whole (these are files of under 1 MiB, one block of a range read): the raw decodes it, the label reads
its header only. Without `canvas` the header of every file is read, several files at once, and the error states
the canvas that holds them all.
"""
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
from io import BytesIO
from typing import NamedTuple

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

JPEG = b"\xff\xd8"
TIFF = (b"II*\x00", b"MM\x00*")
# the frame headers SOF0 to SOF15, which hold a JPEG's height and width; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC)
# are other segments in the same range
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})        # markers with no length field: TEM, RSTn, SOI
NUMBERED = re.compile(r"(.+?)(?:_\d+| \(\d+\))")    # a name, without its ending, that closes with a number
RGB = 2             # a TIFF's PhotometricInterpretation
CHUNKY = 1          # a TIFF's PlanarConfiguration: the samples of a pixel together
PARALLEL = 4        # files fetched at once when every header is read for the canvas: the connections io has
NAMED = 6           # names an error gives
LISTED = 60         # prefixes and name endings an error lists
TAKES = ("this snippet takes one url, the article document of a Figshare article, "
         "https://api.figshare.com/v2/articles/<id> (or .../<id>/versions/<v>; no '::'; the files are chosen by "
         "params.glob)")


class _File(NamedTuple):
    name: str       # as the article names it, e.g. urochloa (4).jpg
    url: str        # where its bytes are, the document's download_url
    class_id: int   # the id that params.classes gives the name's prefix; 0 for a raw


class _Header(NamedTuple):
    kind: str       # jpeg or tiff, by the file's first bytes
    height: int
    width: int


def _some(names: list[str]) -> str:
    return ", ".join(names[:NAMED]) + (", ..." if len(names) > NAMED else "")


def _prefix(name: str) -> str:
    """What a file's name says its class is: the name without its ending and without the number that closes it
    (`_<digits>` or ` (<digits>)`). A name that closes with no such number is its own prefix."""
    stem = name.rpartition(".")[0] if "." in name[1:] else name
    numbered = NUMBERED.fullmatch(stem)
    return numbered[1] if numbered else stem


def _counted(counts: Counter[str]) -> str:
    listed = sorted(counts.items())
    return (", ".join(f"{name} x{n}" for name, n in listed[:LISTED])
            + (f", ... ({len(listed) - LISTED} more)" if len(listed) > LISTED else ""))


def _listing(io: IO, url: str) -> list[tuple[str, str]]:
    """(name, download url) of every file the article document lists, sorted by name."""
    data = io.fetch(url).read_bytes()
    try:
        doc = json.loads(data)
    except ValueError:      # not JSON, or not text at all
        doc = None
    files = doc.get("files") if isinstance(doc, dict) else None
    if not isinstance(files, list) or not all(
            isinstance(f, dict) and isinstance(f.get("name"), str) and f["name"]
            and isinstance(f.get("download_url"), str) and f["download_url"].startswith(("https://", "http://"))
            and "::" not in f["download_url"] for f in files):
        raise ValueError(f"{url} is not a Figshare article document that lists its files (a JSON object whose "
                         "`files` are {\"name\": <file name>, \"download_url\": <http(s) url>, ...}, one per "
                         f"file); it starts {data[:80]!r}; {TAKES}")
    # two files of one name (an article may hold them) keep one order: that of their urls
    return sorted({(f["name"], f["download_url"]) for f in files})


def _offer(names: list[str]) -> str:
    """What the article offers a glob and a class mapping: its files' name endings and name prefixes."""
    endings = Counter(n.rpartition(".")[2].lower() if "." in n[1:] else "(none)" for n in names)
    return (f"the article lists {len(names)} files, e.g. {_some(names)}; their name endings: {_counted(endings)}; "
            f"their name prefixes (a name without its ending and its closing _<digits> or ' (<digits>)'), each "
            f"with its number of files: {_counted(Counter(map(_prefix, names)))}. A glob is matched against the "
            "whole name, case-sensitive: '*.jpg' takes every file so named, 'urochloa (*).jpg' those of one "
            "prefix")


def _class_ids(chosen: list[str], names: list[str], classes: dict) -> list[int]:
    """The class id of each chosen file: that of its name's prefix. Every chosen file needs one, and every name
    the mapping holds must be a prefix of the article's."""
    have, offered = Counter(map(_prefix, chosen)), Counter(map(_prefix, names))
    missing, unknown = sorted(set(have) - set(classes)), sorted(set(classes) - set(offered))
    if missing or unknown:
        raise ValueError(
            "params.classes maps the name prefixes of the array's files to class ids, and "
            + " and ".join(
                ([f"{len(missing)} of the {len(have)} prefixes among the array's {len(chosen)} files have no id "
                  f"({_some(missing)})"] if missing else [])
                + ([f"it names {len(unknown)} that no file of the article has ({_some(unknown)})"]
                   if unknown else []))
            + f". The prefixes of the array's files, each with its number of files: {_counted(have)}"
            + ("" if have == offered else f"; of all the article's {len(names)} files: {_counted(offered)}")
            + ". Give every prefix among the array's files an id from 1 to 255, or narrow params.glob to the "
              "files that have a class")
    return [classes[_prefix(n)] for n in chosen]


def _choose(listing: list[tuple[str, str]], glob: object, count: int | None, classes: dict | None) -> list[_File]:
    """The array's files in plane order: those whose name the glob matches, sorted by name."""
    names = [name for name, _ in listing]
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.glob is required: an fnmatch pattern over the names of the article's files, "
                         f"such as '*.jpg', got {glob!r}; {_offer(names)}")
    chosen = [(name, url) for name, url in listing if fnmatchcase(name, glob)]
    if not chosen:
        raise ValueError(f"no file matches params.glob {glob!r}; {_offer(names)}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} matches {len(chosen)} files "
                         f"({_some([name for name, _ in chosen])}); {_offer(names)}")
    ids = [0] * len(chosen) if classes is None else _class_ids([name for name, _ in chosen], names, classes)
    return [_File(name, url, i) for (name, url), i in zip(chosen, ids)]


def _jpeg_header(data: bytes, f: _File) -> _Header:
    """A JPEG's frame header (SOFn), found by walking the segments before it; nothing is decoded."""
    pos = 2
    while True:
        if len(data) < pos + 10:
            raise ValueError(f"{f.name} ({f.url}): the JPEG ends after {len(data)} bytes, before a frame header")
        if data[pos] != 0xFF:
            raise ValueError(f"{f.name} ({f.url}): no JPEG marker at byte {pos} (found {data[pos:pos + 2]!r})")
        marker = data[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2), components (1)
            h, w = int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{f.name} ({f.url}): the JPEG's frame header gives {h}x{w} (height x width); a "
                                 "height that is defined after the scan (DNL) is not read")
            if data[pos + 9] != 3 or data[pos + 4] != 8:
                raise ValueError(f"{f.name} ({f.url}) is a JPEG of {data[pos + 9]} component(s), {data[pos + 4]} "
                                 f"bits a sample, {h}x{w} (height x width); this snippet reads 8-bit JPEGs of 3 "
                                 "components (R, G, B) only. Leave the file out with a narrower params.glob")
            return _Header("jpeg", h, w)
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{f.name} ({f.url}): the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")


def _tiff(data: bytes, f: _File, decode: bool) -> tuple[_Header, np.ndarray | None]:
    """A TIFF's height and width from the tags of its one page and, when asked, its samples (height, width, 3)."""
    try:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            pages, page = len(tif.pages), tif.pages[0]
            h, w = int(page.imagelength), int(page.imagewidth)
            if (pages != 1 or page.dtype != np.uint8 or page.samplesperpixel != 3 or page.shape != (h, w, 3)
                    or int(page.photometric) != RGB or int(page.planarconfig) != CHUNKY):
                raise ValueError(f"{f.name} ({f.url}) is a TIFF of {pages} page(s), the first {page.dtype} "
                                 f"{page.shape} (axes {page.axes}), {page.samplesperpixel} sample(s) a pixel, "
                                 f"photometric {int(page.photometric)}, planar configuration "
                                 f"{int(page.planarconfig)}; this snippet reads a TIFF of one page of 8-bit RGB "
                                 "(photometric 2, 3 samples, planar configuration 1) only. Leave the file out "
                                 "with a narrower params.glob")
            return _Header("tiff", h, w), np.asarray(page.asarray()) if decode else None
    except tifffile.TiffFileError as e:
        raise ValueError(f"{f.name} ({f.url}) starts as a TIFF ({data[:4]!r}) and is not read as one: {e}") from e


def _picture(data: bytes, f: _File, decode: bool) -> tuple[_Header, np.ndarray | None]:
    """What the file is by its first bytes, its height and width from its header and, when asked, its samples
    (height, width, 3), R, G, B."""
    if data[:2] == JPEG:
        head = _jpeg_header(data, f)
        return head, np.asarray(imagecodecs.jpeg_decode(data)) if decode else None
    if data[:4] in TIFF:
        return _tiff(data, f, decode)
    raise ValueError(f"{f.name} ({f.url}) is neither a JPEG nor a TIFF: "
                     + (f"{len(data)} bytes that start {data[:8]!r}" if data else "it is empty (0 bytes)")
                     + "; leave it out with a narrower params.glob")


def _data(io: IO, f: _File) -> bytes:
    """The file's bytes. It is fetched whole: a picture is decoded from its start, these are files of under
    1 MiB (one block of a range read), and a later job finds the file in the dataset cache."""
    return io.fetch(f.url).read_bytes()


def _sizes(io: IO, files: list[_File]) -> str:
    """What the files offer a canvas: their heights and widths, from every file's header (each file is fetched
    for it, PARALLEL at once), and the smallest canvas that holds them all."""
    def measure(f: _File) -> _Header:
        return _picture(_data(io, f), f, False)[0]

    with ThreadPoolExecutor(PARALLEL) as pool:
        heads = list(pool.map(measure, files))
    hs, ws = [h.height for h in heads], [h.width for h in heads]
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    sizes = Counter((h.height, h.width) for h in heads).most_common()
    kinds = Counter(h.kind for h in heads)
    return (f"the {len(files)} files of the array ({', '.join(f'{n} {k}' for k, n in sorted(kinds.items()))}, by "
            f"their first bytes) are {min(hs)} to {hs[kh]} pixels high and {min(ws)} to {ws[kw]} wide, in "
            f"{len(sizes)} different sizes (height x width: "
            + ", ".join(f"{h}x{w} x{n}" for (h, w), n in sizes[:NAMED]) + (", ..." if len(sizes) > NAMED else "")
            + f"); the tallest is {files[kh].name} ({hs[kh]}x{ws[kh]}), the widest {files[kw].name} "
            f"({hs[kw]}x{ws[kw]}); the smallest canvas that holds them all is canvas: [{hs[kh]}, {ws[kw]}]")


class _Stack:
    """One file per z plane, each at the top left of a canvas of zeros: the picture's samples (R, G, B as c), or
    for a label the class id of the file's name over the picture's height x width. The file of a plane is fetched
    when the plane is read; the last plane is kept, so the three channels and the patches of one picture cost one
    decoding."""
    access = "plane"            # one file per z plane: any region of it costs the whole file
    voxel_size_nm = None        # the files state no pixel size: a JFIF density is a print density
    dtype = np.dtype(np.uint8)

    def __init__(self, io: IO, files: list[_File], canvas: tuple[int, int], label: bool) -> None:
        self._io, self._files, self._canvas, self._label = io, files, canvas, label
        self.axes = "zyx" if label else "zcyx"
        self._plane_shape = canvas if label else (3, *canvas)
        self.shape = (len(files), *self._plane_shape)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx].copy()  # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def picture(self, k: int, decode: bool) -> tuple[_Header, np.ndarray | None]:
        """The header of file k, which must be a picture this snippet reads and fit the canvas, and its samples
        when asked."""
        f, (H, W) = self._files[k], self._canvas
        head, tile = _picture(_data(self._io, f), f, decode)
        h, w = head.height, head.width
        if h > H or w > W:
            raise ValueError(f"{f.name} ({f.url}), plane {k}, is {h}x{w} (height x width), larger than "
                             f"params.canvas {H}x{W}; nothing is cropped. Bind without params.canvas once: the "
                             "error then states the heights and widths of all the array's files and the "
                             "smallest canvas that holds them")
        if tile is not None and (tile.shape != (h, w, 3) or tile.dtype != self.dtype):
            raise ValueError(f"{f.name} ({f.url}): a {head.kind} of {h}x{w} and 3 samples a pixel by its header, "
                             f"decoded as {tile.dtype} {tile.shape}, not uint8 ({h}, {w}, 3)")
        return head, tile

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            head, tile = self.picture(k, not self._label)   # the header is all a label needs of the file
            h, w = head.height, head.width
            plane = np.zeros(self._plane_shape, self.dtype)
            if tile is None:
                plane[:h, :w] = self._files[k].class_id
            else:
                plane[:, :h, :w] = np.moveaxis(tile, 2, 0)      # R, G, B as the file gives them
            self._last = (k, plane)
        return self._last[1]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, count, classes = p.get("glob"), p.get("canvas"), p.get("count"), p.get("classes")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(map(_whole, canvas))):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "leave it out to have the error state the largest height and width among the files")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if classes is not None and not (isinstance(classes, dict) and all(
            isinstance(k, str) and k and _whole(v) and v <= 255 for k, v in classes.items())):
        raise ValueError("params.classes must map name prefixes to class ids from 1 to 255, such as "
                         f"{{anadenanthera: 1, arecaceae: 2}}, got {classes!r}; give an empty mapping ({{}}) "
                         "to have the error list the prefixes of the array's files")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{TAKES}, got {list(src.urls)}")
    url = src.urls[0]
    listing = _listing(io, url)
    if not listing:
        raise ValueError(f"{url}: the article's listing (`files`) is empty: it holds no file")
    files = _choose(listing, glob, count, classes)
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(io, files)}")
    array = _Stack(io, files, (canvas[0], canvas[1]), classes is not None)
    array.picture(0, False)     # the first file is a picture this snippet reads, and fits
    return array
