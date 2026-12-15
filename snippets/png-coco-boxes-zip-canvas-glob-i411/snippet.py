"""PNG images of differing height and width, chosen by glob from the members of one zip, one image per z plane,
and the `bbox` annotations of an MS COCO JSON painted on the same planes.

An array has one shape, so every plane is `params.canvas` (height, width): an image's pixels sit unchanged in the
centre of its plane and the rest of the plane is 0. Nothing is cropped or resampled. The first url is the zip and
`params.glob` picks the PNGs in it, sorted by member name: an RGB folder is `zcyx`, a folder of grey masks `zyx`
with its values as stored. With `params.boxes` the array is instead the boxes of the COCO JSON that the second url
names, `zyx`: each `[x, y, width, height]` of an image is filled on that image's plane, moved by the offset that
centres the image.

The height and width of each file come from where they cost least: from the COCO file's `images[]` (by file
name without folders) when a second url gives it, from the PNG headers of the files `params.sizes` matches (a
folder of small masks that have the names and sizes of large images), or from the files' own headers. With the
first two, `open_array` knows every size and reads no header but the first file's (for its bit depth and
samples); `read` then raises on a PNG that is not of the size stated for it. `larger_than` and `oversize` divide
one glob's files by size into arrays with tight canvases, and `count` pins the number of planes.

`open_array` reads the zip's directory, the COCO file if one is given, and PNG headers as said above. `read`
fetches the PNG of each plane it is asked for, one zip member at a time; a plane of boxes costs nothing more.
"""
import json
import math
import struct
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import Path
from typing import BinaryIO, NamedTuple
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
SHOWN = 30                  # folders, names or boxes listed in an error before it is cut
ID_MAX = 65535              # the boxes are uint16
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 26               # signature, IHDR length and tag, width, height, bit depth, colour type
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
SAMPLES = {0: 1, 2: 3}      # the colour types read (grey, RGB) -> samples per pixel
RUN = 32 << 20              # headers are read in runs of at most this many bytes of the zip
GAP = 1 << 20               # ... and a run ends where the next file starts further away than this
SLACK = 1024                # bytes allowed for a local header's extra field beyond the directory's
INFLATE = 4096              # bytes of a deflated member that are inflated for its first PNG_HEAD bytes

Size = tuple[int, int]      # height, width


class _Zip(NamedTuple):
    url: str
    file: BinaryIO                  # the zip's bytes, read by range (or the staged zip)
    infos: dict[str, ZipInfo]       # its files by member name


class _Head(NamedTuple):
    """What the start of a PNG says."""
    size: Size
    bits: int
    colour: int

    @property
    def kind(self) -> str:
        return f"{self.bits}-bit {COLOURS.get(self.colour, f'colour type {self.colour}')}"


def _split(url: str) -> tuple[str, str | None]:
    """(file url, zip member or None), as the harness splits a url: at the first `::` of its path."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _base(name: str) -> str:
    return name.replace("\\", "/").rpartition("/")[2]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _pair(value: object) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(_whole(v) and v > 0 for v in value)


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _offers(names: list[str]) -> str:
    """What the zip holds, as patterns a binding can use: one per folder and extension, with its file count."""
    count: Counter[str] = Counter()
    for name in names:
        folder, slash, base = name.rpartition("/")
        ext = base.rpartition(".")[2] if "." in base[1:] else ""
        count[f"{folder}{slash}*" + (f".{ext}" if ext else "")] += 1
    return _cut([f"'{pattern}' ({n})" for pattern, n in sorted(count.items())])


def _open_zip(url: str, io: IO) -> _Zip:
    """The zip's directory, read by range; where the server gives no range the zip is staged whole."""
    try:
        try:
            f = io.open(url)
            infos = ZipFile(f).infolist()
        except NeedsFetch:
            f = open(io.fetch(url), "rb")
            infos = ZipFile(f).infolist()
    except BadZipFile as e:
        raise ValueError(f"{url} is not read as a zip ({e}); the first url is the zip that holds the PNGs") from e
    return _Zip(url, f, {i.filename: i for i in infos if not i.is_dir()})


def _file(url: str, io: IO) -> Path:
    """The whole file or zip member at `url`, staged: a member is one request for its own bytes, which the harness
    inflates and checks against the zip's CRC. Where the server gives no range, the zip is staged whole once and
    the member taken from there."""
    try:
        return io.fetch(url)
    except NeedsFetch:
        container, member = _split(url)
        if member is None:
            raise
        io.fetch(container)
        return io.fetch(url)


# -- PNG headers

def _ihdr(png: bytes, name: str) -> _Head:
    """Height, width, bit depth and colour type from the first PNG_HEAD bytes of a file; nothing is decoded."""
    if len(png) < PNG_HEAD or png[:8] != PNG_MAGIC or png[12:16] != b"IHDR":
        raise ValueError(f"{name} is not a PNG (starts {png[:8]!r}); the glob matches PNGs only")
    w, h, bits, colour = struct.unpack(">IIBB", png[16:PNG_HEAD])
    if not h or not w:
        raise ValueError(f"{name}: its PNG header gives the size {h}x{w} (height x width)")
    return _Head((h, w), bits, colour)


def _reach(info: ZipInfo) -> int:
    """An offset in the zip by which the member's first PNG_HEAD bytes have been read, in all likelihood."""
    data = PNG_HEAD if info.compress_type == ZIP_STORED else min(info.compress_size, INFLATE)
    return info.header_offset + 30 + len(info.filename.encode()) + len(info.extra) + SLACK + data


def _png_start(buf: bytes, at: int, info: ZipInfo) -> bytes | None:
    """The first PNG_HEAD bytes of a member whose local header is at `buf[at:]`, or None when `buf` does not
    hold them (a longer local header, a deflate stream that needs more input) or the member is not plain."""
    local = buf[at:at + 30]
    if (info.flag_bits & 1 or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED) or len(local) < 30
            or local[:4] != b"PK\x03\x04"):
        return None
    name, extra = struct.unpack("<2H", local[26:30])
    data, want = at + 30 + name + extra, min(PNG_HEAD, info.file_size)
    if info.compress_type == ZIP_STORED:
        png = buf[data:data + want]
    else:
        try:
            png = zlib.decompressobj(-15).decompress(buf[data:data + min(info.compress_size, INFLATE)], want)
        except zlib.error:
            return None
    return png if len(png) == want else None


def _scan(z: _Zip, names: list[str], io: IO) -> list[_Head]:
    """The PNG header of each member, in the order given. Members that lie close together in the zip are read in
    one run of at most RUN bytes, so a folder of small files costs the bytes it occupies in a few long reads, not
    a request per file; a member whose header a run does not hold is fetched whole."""
    infos = [z.infos[name] for name in names]
    heads: dict[int, _Head] = {}
    order = sorted(range(len(infos)), key=lambda k: infos[k].header_offset)
    i = 0
    while i < len(order):
        start = infos[order[i]].header_offset
        end, j = _reach(infos[order[i]]), i + 1
        while (j < len(order) and infos[order[j]].header_offset - end <= GAP
               and _reach(infos[order[j]]) - start <= RUN):
            end, j = max(end, _reach(infos[order[j]])), j + 1
        z.file.seek(start)
        buf = z.file.read(end - start)
        for k in order[i:j]:
            url = f"{z.url}::{names[k]}"
            png = _png_start(buf, infos[k].header_offset - start, infos[k])
            if png is None:
                with _file(url, io).open("rb") as fh:
                    png = fh.read(PNG_HEAD)
            heads[k] = _ihdr(png, url)
        i = j
    return [heads[k] for k in range(len(infos))]


# -- the COCO file

def _document(url: str, z: _Zip, io: IO) -> dict:
    """The COCO JSON at `url` (a plain url or a zip member), parsed."""
    container, member = _split(url)
    if container == z.url and member not in z.infos:
        jsons = sorted(n for n in z.infos if n.lower().endswith(".json"))
        raise ValueError(f"the second url names the COCO JSON, but {z.url} has no member {member!r}; its .json "
                         f"members: {_cut([repr(n) for n in jsons]) or 'none'}")
    try:
        doc = json.loads(_file(url, io).read_bytes().decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a UTF-8 JSON document ({e}); the second url is the COCO JSON") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("images"), list):
        raise ValueError(f"{url}: not a COCO JSON (an object with an `images` list)")
    return doc


def _listed(doc: dict, names: list[str], glob: str, where: str) -> tuple[list[Size], list[int]]:
    """The (height, width) and the id that images[] states for each member, found by its file name without
    folders. A member that images[] does not list raises; an entry that no member has is not in the array."""
    entries: dict[str, list[dict]] = {}
    for entry in doc["images"]:
        if not (isinstance(entry, dict) and isinstance(entry.get("file_name"), str) and entry["file_name"]):
            raise ValueError(f"{where}: an images[] entry without a file_name: {str(entry)[:200]}")
        entries.setdefault(_base(entry["file_name"]), []).append(entry)
    bases = Counter(_base(name) for name in names)
    twice = sorted(base for base, n in bases.items() if n > 1)
    if twice:
        raise ValueError(f"params.glob {glob!r} matches several files named {_cut([repr(b) for b in twice])}; the "
                         "COCO file names an image by its file name without folders, so the glob matches one folder")
    lone = [name for name in names if _base(name) not in entries]
    if lone:
        shown = [repr(e[0]["file_name"]) for e in list(entries.values())[:3]]
        raise ValueError(f"params.glob {glob!r} matches {len(names)} files and {len(lone)} of them are not a "
                         f"file_name (without folders) of the {len(entries)} images[] entries of {where} (such as "
                         f"{', '.join(shown)}): {_cut([repr(n) for n in lone])}. Every plane's size comes from "
                         "its images[] entry")
    sizes, ids, seen = [], [], {}
    for name in names:
        found = entries[_base(name)]
        entry = found[0]
        if len(found) != 1:
            raise ValueError(f"{where}: {len(found)} images[] entries have the file name {_base(name)!r} (without "
                             "folders); the image's size and boxes are then not one")
        if not (_whole(entry.get("id")) and all(_whole(entry.get(k)) and entry[k] > 0 for k in ("height", "width"))):
            raise ValueError(f"{where}: the images[] entry of {_base(name)!r} has no whole-number id, height and "
                             f"width: {str(entry)[:200]}")
        if entry["id"] in seen:
            raise ValueError(f"{where}: images[] gives the id {entry['id']} to {seen[entry['id']]!r} and to "
                             f"{_base(name)!r}; an annotation names its image by id")
        seen[entry["id"]] = _base(name)
        sizes.append((entry["height"], entry["width"]))
        ids.append(entry["id"])
    return sizes, ids


def _categories(doc: dict, where: str) -> dict[int, str]:
    """categories[] as id -> name, for the ids a box can be filled with."""
    if not isinstance(doc.get("categories"), list):
        raise ValueError(f"{where}: no `categories` list; params.boxes 'semantic' fills a box with its category_id, "
                         "which must be an id of categories[]")
    out: dict[int, str] = {}
    for c in doc["categories"]:
        if not (isinstance(c, dict) and _whole(c.get("id"))):
            raise ValueError(f"{where}: a categories[] entry without a whole-number id: {str(c)[:200]}")
        out[c["id"]] = str(c.get("name"))
    return out


def _boxes(doc: dict, names: list[str], sizes: list[Size], ids: list[int], mode: str, where: str) -> list[np.ndarray]:
    """Per plane, the boxes of its image as rows (y0, x0, y1, x1, value) in image pixels and in painting order:
    largest first, by the area width * height of the `bbox`, annotations[] order among equals.

    A `bbox` is COCO's [x, y, width, height] in image pixels, x right and y down from the image's top left corner.
    It covers the pixels whose centre lies in it: [ceil(y - 0.5), ceil(y + height - 0.5)) x [ceil(x - 0.5),
    ceil(x + width - 0.5)), which for whole numbers is rows y .. y + height - 1 and columns x .. x + width - 1.
    The part beyond the image is cut. A box that keeps no pixel raises."""
    if not isinstance(doc.get("annotations"), list):
        raise ValueError(f"{where}: no `annotations` list, so there are no boxes to paint")
    known = _categories(doc, where) if mode == "semantic" else {}
    offer = f"{where} has the categories (id: name) " + _cut([f"{i}: {n!r}" for i, n in sorted(known.items())])
    plane_of = {image_id: k for k, image_id in enumerate(ids)}
    rows: list[list[tuple[float, int, int, int, int, int]]] = [[] for _ in names]
    number = [0] * len(names)       # annotations met so far, per image
    lost: list[str] = []
    for a in doc["annotations"]:
        # an annotation of an image that is not in this array, or of none, is not painted, whatever it holds
        if not isinstance(a, dict) or not _whole(a.get("image_id")) or a["image_id"] not in plane_of:
            continue
        k = plane_of[a["image_id"]]
        number[k] += 1              # counted before any test, so a box's number is its place in annotations[]
        ny, nx = sizes[k]
        at = f"annotation {a.get('id')} of {_base(names[k])!r} (number {number[k]} of its image, {ny}x{nx})"
        bbox = a.get("bbox")
        if not isinstance(bbox, list) or len(bbox) != 4 or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in bbox):
            raise ValueError(f"{where}: {at}: bbox is not a list of four numbers: {str(bbox)[:80]}")
        x, y, w, h = bbox
        if w < 0 or h < 0:
            raise ValueError(f"{where}: {at}: bbox {bbox}, read as [x, y, width, height], has a negative width or "
                             "height; this snippet reads COCO's [x, y, width, height] and no corner pairs")
        if mode == "instance":
            value = number[k]
            if value > ID_MAX:
                raise ValueError(f"{where}: {at}: the image has more than {ID_MAX} annotations, which do not fit "
                                 "uint16")
        else:
            value = a.get("category_id")
            if not _whole(value) or value not in known or not 1 <= value <= ID_MAX:
                raise ValueError(f"{where}: {at} has category_id {value!r}, which is not an id of categories[] in "
                                 f"1..{ID_MAX} (0 is the background of the planes); params.boxes 'instance' needs "
                                 f"no category. {offer}")
        y0, x0 = max(math.ceil(y - 0.5), 0), max(math.ceil(x - 0.5), 0)
        y1, x1 = min(math.ceil(y + h - 0.5), ny), min(math.ceil(x + w - 0.5), nx)
        if not (y0 < y1 and x0 < x1):
            lost.append(f"{at}: bbox {bbox}")
            continue
        rows[k].append((float(w) * float(h), y0, x0, y1, x1, value))
    if lost:
        raise ValueError(f"{where}: {len(lost)} of the boxes of the array's {len(names)} images, read as "
                         "[x, y, width, height], cover no pixel of their image (no width or height, or outside "
                         f"the height x width given): {_cut(lost)}. This snippet leaves out no box")
    out = []
    for boxes in rows:
        ordered = sorted(boxes, key=lambda b: -b[0])    # stable: of two equal boxes the later one is painted last
        out.append(np.array([b[1:] for b in ordered], np.int64).reshape(-1, 5))
    return out


# -- sizes and the canvas

def _spread(sizes: list[Size], chosen: str) -> str:
    """What a canvas is chosen from: the canvas that holds all the files, how many there are, and the spread of
    their heights and widths."""
    def spread(values: list[int]) -> str:
        v = sorted(values)
        at = [v[max(0, -(-len(v) * q // 100) - 1)] for q in (50, 90, 99)]
        return f"{v[0]} to {v[-1]}: half up to {at[0]}, 90% up to {at[1]}, 99% up to {at[2]}"
    hs, ws = [s[0] for s in sizes], [s[1] for s in sizes]
    return (f"canvas [{max(hs)}, {max(ws)}] is the smallest that holds the {len(sizes)} file"
            f"{'s' if len(sizes) > 1 else ''} {chosen} (heights {spread(hs)}; widths {spread(ws)})")


def _too_large(name: str, size: Size, canvas: Size, spread: str) -> str:
    """The error for a file that does not fit the canvas (the answer first: an error may be cut short)."""
    return (f"params.canvas {canvas[0]}x{canvas[1]} is too small: {spread}; {name} is {size[0]}x{size[1]} "
            "(height x width) and nothing is cropped. params.larger_than and params.oversize divide the files by "
            "size into arrays with tighter canvases")


def _from_folder(z: _Zip, names: list[str], pattern: str, io: IO) -> list[Size]:
    """The size of each member as the PNG header of the member that `pattern` matches under the same file name
    (without folders) states it."""
    others = sorted(n for n in z.infos if fnmatchcase(n, pattern))
    if not others:
        raise ValueError(f"params.sizes {pattern!r} matches no member of {z.url}, which holds: "
                         f"{_offers(list(z.infos))}")
    by_base = dict(zip((_base(n) for n in others), _scan(z, others, io)))
    if len(by_base) != len(others):
        raise ValueError(f"params.sizes {pattern!r} matches several files of one name (without folders) in "
                         f"{z.url}; it names one folder, whose files have the names of the array's files")
    lone = [name for name in names if _base(name) not in by_base]
    if lone:
        raise ValueError(f"params.sizes {pattern!r} matches {len(others)} files of {z.url}, and none of them has "
                         f"the file name (without folders) of {len(lone)} of the array's {len(names)} files: "
                         f"{_cut([repr(n) for n in lone])}. Leave params.sizes out to read these files' own headers")
    return [by_base[_base(name)].size for name in names]


# -- the arrays

class _Stack:
    """One image per z plane, each in the centre of a canvas."""
    access = "plane"            # any y/x region of a plane costs its whole file; see the README for the boxes
    voxel_size_nm = None        # COCO states no pixel size, and a PNG's pHYs chunk (a print density) is not read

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


class _Pixels(_Stack):
    """The PNGs: (Y, X) per plane for grey files, (3, Y, X) for RGB ones (c = R, G, B)."""

    def __init__(self, io: IO, z: _Zip, names: list[str], sizes: list[Size] | None, stated: str, canvas: Size,
                 chosen: str) -> None:
        super().__init__()
        self._io, self._zip, self._names, self._canvas = io, z, names, canvas
        self._sizes, self._stated, self._chosen = sizes, stated, chosen     # sizes: None when no source states them
        self._first = self._check(0, _scan(z, names[:1], io)[0])            # the array's bit depth and samples
        samples = SAMPLES[self._first.colour]
        self.dtype = np.dtype("uint8" if self._first.bits == 8 else "uint16")
        self.axes = "zyx" if samples == 1 else "zcyx"
        self.shape = (len(names), *(() if samples == 1 else (samples,)), *canvas)

    def _url(self, k: int) -> str:
        return f"{self._zip.url}::{self._names[k]}"

    def _check(self, k: int, head: _Head) -> _Head:
        """The header of file k: of a kind this snippet reads, of the size stated for it, and within the canvas."""
        name, canvas = self._url(k), self._canvas
        if head.colour not in SAMPLES or head.bits not in (8, 16):
            raise ValueError(f"{name}: a {head.kind} PNG; this snippet reads 8- and 16-bit grey and RGB PNGs only, "
                             "since the decoder would rescale 1-, 2- and 4-bit samples, replace palette indices by "
                             "colours and add an alpha sample")
        if self._sizes is not None and head.size != self._sizes[k]:
            raise ValueError(f"{name}: the PNG is {head.size[0]}x{head.size[1]} (height x width) but "
                             f"{self._stated} states {self._sizes[k][0]}x{self._sizes[k][1]} for it; the planes "
                             "are chosen and placed by the stated size, so the two must agree")
        if head.size[0] > canvas[0] or head.size[1] > canvas[1]:   # only where no source stated the sizes at open
            try:
                spread = _spread([h.size for h in _scan(self._zip, self._names, self._io)], self._chosen)
            except ValueError as e:     # a file among them that is no PNG: say so, the canvas error stands
                spread = f"the sizes of the files {self._chosen} could not be read ({e})"
            raise ValueError(_too_large(name, head.size, canvas, spread))
        return head

    def _build(self, k: int) -> np.ndarray:
        """Plane k: image k in the centre of a canvas of zeros."""
        name = self._url(k)
        data = _file(name, self._io).read_bytes()
        head = self._check(k, _ihdr(data[:PNG_HEAD], name))
        if head[1:] != self._first[1:]:
            raise ValueError(f"{name}: a {head.kind} PNG, but the array's first file ({self._names[0]}) is "
                             f"{self._first.kind}; all files of one array must agree")
        img = np.asarray(imagecodecs.png_decode(data))
        samples = SAMPLES[head.colour]
        if img.dtype != self.dtype or img.shape != head.size + (() if samples == 1 else (samples,)):
            # e.g. a tRNS chunk, which the decoder turns into an alpha sample the IHDR does not announce
            raise ValueError(f"{name}: decoded as {img.dtype} {img.shape}, not the {head.kind} "
                             f"{head.size[0]}x{head.size[1]} of its header (a transparency chunk?); not read")
        (h, w), (H, W) = head.size, self._canvas
        y, x = (H - h) // 2, (W - w) // 2
        plane = np.zeros(self.shape[1:], self.dtype)
        plane[..., y:y + h, x:x + w] = img if samples == 1 else np.moveaxis(img, 2, 0)
        return plane


class _Painted(_Stack):
    """The boxes of each image painted on its plane: uint16, 0 where no box is."""

    def __init__(self, boxes: list[np.ndarray], sizes: list[Size], canvas: Size) -> None:
        super().__init__()
        self._boxes, self._sizes = boxes, sizes
        self.axes = "zyx"
        self.shape = (len(boxes), *canvas)
        self.dtype = np.dtype("uint16")

    def _build(self, k: int) -> np.ndarray:
        """Each box filled over its pixels, largest first, so the smaller of two overlapping boxes is on top; all
        moved by the offset of the image in its plane."""
        plane = np.zeros(self.shape[1:], self.dtype)
        y, x = (self.shape[1] - self._sizes[k][0]) // 2, (self.shape[2] - self._sizes[k][1]) // 2
        for y0, x0, y1, x1, value in self._boxes[k].tolist():
            plane[y + y0:y + y1, x + x0:x + x1] = value
        return plane


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, larger, oversize, count, mode, pattern = (
        p.get(k) for k in ("glob", "canvas", "larger_than", "oversize", "count", "boxes", "sizes"))
    urls = list(src.urls)
    if len(urls) not in (1, 2) or _split(urls[0])[1] is not None:
        raise ValueError("the binding gives one or two urls: first the zip that holds the PNGs (a plain url; its "
                         "members are chosen by params.glob, not by a `::<glob>`), then, for boxes or for the "
                         "sizes that it states, the COCO JSON (a plain url, or `<zip url>::<member>` for a file "
                         f"inside a zip); got {urls}")
    if canvas is not None and not _pair(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if larger is not None and not _pair(larger):
        raise ValueError(f"params.larger_than must be [height, width], two positive whole numbers, got {larger!r}")
    if oversize not in (None, "skip"):
        raise ValueError(f"params.oversize must be 'skip' or left out, got {oversize!r}")
    if count is not None and (not _whole(count) or count < 1):
        raise ValueError(f"params.count must be a positive whole number of planes, got {count!r}")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out for "
                         f"the PNGs), got {mode!r}")
    if pattern is not None and (not isinstance(pattern, str) or not pattern or len(urls) == 2):
        raise ValueError("params.sizes is a member name pattern such as 'masks/*.png', for an array without a COCO "
                         f"JSON: with a second url the sizes are those its images[] state; got {pattern!r}")
    z = _open_zip(urls[0], io)
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.glob is required: an fnmatch pattern over the zip's member names for the PNGs, "
                         f"e.g. 'folder/*.png'. {z.url} holds: {_offers(list(z.infos))}")
    names = sorted(n for n in z.infos if fnmatchcase(n, glob))
    if not names:
        raise ValueError(f"params.glob {glob!r} matches no member of {z.url}, which holds: {_offers(list(z.infos))}")
    if mode is not None and len(urls) == 1:
        jsons = sorted(n for n in z.infos if n.lower().endswith(".json"))
        raise ValueError(f"params.boxes {mode!r} paints the boxes of a COCO JSON, which the second url names "
                         f"(`<zip url>::<member>` for a file inside the zip); the .json members of {z.url}: "
                         f"{_cut([repr(n) for n in jsons]) or 'none'}")
    # where the sizes come from: the COCO file, the headers of another folder, or the files' own headers, which
    # are read only when something is chosen by them (a missing canvas, larger_than, oversize)
    doc, ids, stated = None, [], "its PNG header"
    sizes: list[Size] | None = None
    if len(urls) == 2:
        doc, stated = _document(urls[1], z, io), f"its images[] entry in {urls[1]}"
        sizes, ids = _listed(doc, names, glob, urls[1])
    elif pattern is not None:
        sizes, stated = _from_folder(z, names, pattern, io), f"the PNG that params.sizes {pattern!r} matches"
    elif canvas is None or larger is not None or oversize is not None:
        sizes = [head.size for head in _scan(z, names, io)]
    chosen = f"that params.glob {glob!r} matches"
    if canvas is None:
        raise ValueError(f"params.canvas is missing ([height, width] of every plane): {_spread(sizes or [], chosen)}")
    keep = list(range(len(names)))
    if larger is not None and sizes is not None:
        keep = [k for k in keep if sizes[k][0] > larger[0] or sizes[k][1] > larger[1]]
        if not keep:
            raise ValueError(f"every file fits params.larger_than {larger[0]}x{larger[1]}, so the array is empty: "
                             f"{_spread(sizes, chosen)}")
        chosen += f" and that do not fit params.larger_than {larger[0]}x{larger[1]}"
    if sizes is not None:
        left = [sizes[k] for k in keep]
        over = [k for k in keep if sizes[k][0] > canvas[0] or sizes[k][1] > canvas[1]]
        if over and oversize is None:
            raise ValueError(_too_large(f"{z.url}::{names[over[0]]}", sizes[over[0]], (canvas[0], canvas[1]),
                                        _spread(left, chosen)))
        if len(over) == len(keep):
            raise ValueError(f"no file fits params.canvas {canvas[0]}x{canvas[1]}, so params.oversize skips them "
                             f"all: {_spread(left, chosen)}")
        if over:
            keep = sorted(set(keep) - set(over))
            chosen += f" and that fit params.canvas {canvas[0]}x{canvas[1]}"
    if count is not None and count != len(keep):
        raise ValueError(f"params.count is {count}, but {len(keep)} files are the ones {chosen}")
    names = [names[k] for k in keep]
    if sizes is not None:
        sizes = [sizes[k] for k in keep]
    if mode is None or doc is None or sizes is None:    # boxes have a COCO file, which states the sizes
        return _Pixels(io, z, names, sizes, stated, (canvas[0], canvas[1]), chosen)
    boxes = _boxes(doc, names, sizes, [ids[k] for k in keep], mode, urls[1])
    return _Painted(boxes, sizes, (canvas[0], canvas[1]))
