"""The JSON dot annotations of a set of 2D single-page TIFF images, one file per image and kept in another
folder (or another zip) than the images, from zip members or directory files chosen by glob (or listed one by
one), stacked along z, one file per plane.

A dot file is one JSON object `{"count": <int>, "center": [[x, y], ...]}`: the centres of the annotated objects
in pixels of its image, x the column and y the row, and their number. It has no size of its own and names no
image, so the array is told where the images are (`images`, normally the urls of its raw): the planes are those
images in the order an image array of them has, and plane k is the dot file with the file name of image k
without folders and its last extension (`labels/dots/a.1-1.RB.json` with `images/a.1-1.RB.TIF`). Images and dot
files must pair one to one. A plane is on the grid its own image's TIFF header states, and holds 0 but in the
pixel of each centre: there the centre's 1-based position in its file's list (`points: instance`, the default)
or 1 (`points: semantic`). `count` is checked against the length of `center` and is nothing else. It is a points
table, not masks.

`open_array` reads the listings, the first image's header and the first dot file; `read` gets the rest, plane
by plane. No pixel of an image is decoded.
"""
import json
import math
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

KEYS = ("count", "center")
MODES = ("instance", "semantic")
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
SHOWN = 5                       # names an error lists of each kind

Region = dict[str, int | slice]


def _order_key(url: str) -> tuple[str, str]:
    """A file's url without its last extension, then the extension: the order of the planes. It is the order
    `tiff-yolo-boxes-zip-pair-i536` (and `tiff-yolo-boxes-stems`) give an image array, so a raw bound with one
    of them over the urls of `images` has the same image in plane k."""
    head, sep, name = url.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    return (head + sep + stem, ext) if dot else (url, "")


def _stem(url: str) -> str:
    """What pairs a dot file with its image: the file name without folders (or the zip) and without its last
    extension. A name may hold dots: '011060.11-11.RB.json' and '011060.11-11.RB.TIF' are both '011060.11-11.RB'."""
    name = url.rpartition("::")[2].rpartition("/")[2]
    stem, dot, _ = name.rpartition(".")
    return stem if dot else name


def _expand(urls: list[str], io: IO, what: str) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) as its matching files, other urls as themselves; all of
    them together sorted by `_order_key`, whatever the order of the urls."""
    out = sorted((u for url in urls for u in io.expand(url)), key=_order_key)
    if not out:
        raise ValueError(f"{what} name no file")
    if len(set(out)) != len(out):
        raise ValueError(f"{what} (after glob expansion) name the same file twice")
    return out


def _names(urls: list[str]) -> str:
    """The first few file names of a list, for an error."""
    shown = [u.rpartition("::")[2] if "::" in u else u for u in urls[:SHOWN]]
    return f"{shown}{f' and {len(urls) - SHOWN} more' if len(urls) > SHOWN else ''}"


def _pair(dots: list[str], images: list[str]) -> list[str]:
    """The dot files in the order of their images. Every image has exactly one dot file and every dot file an
    image, by `_stem`; anything else raises and names the files, so a missing file cannot shift z."""
    def by_stem(urls: list[str]) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for u in urls:
            found.setdefault(_stem(u), []).append(u)
        return found

    of_dots, of_image = by_stem(dots), by_stem(images)
    problems = []
    for what, found in (("dot files", of_dots), ("images", of_image)):
        if twice := [u for us in found.values() if len(us) > 1 for u in us]:
            problems.append(f"{len(twice)} {what} share a file name with another: {_names(twice)}")
    if alone := [u for key, us in of_image.items() if key not in of_dots for u in us]:
        problems.append(f"{len(alone)} images have no dot file: {_names(alone)}")
    if alone := [u for key, us in of_dots.items() if key not in of_image for u in us]:
        problems.append(f"{len(alone)} dot files have no image: {_names(alone)}")
    if problems:
        raise ValueError(f"the {len(dots)} dot files of the urls and the {len(images)} images of params.images do "
                         "not pair one to one by file name without folders and last extension: "
                         + "; ".join(problems) + ". Narrow the globs so that both name the same files")
    return [of_dots[_stem(u)][0] for u in images]


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _header(io: IO, url: str) -> tuple[int, int]:
    """(Y, X) of an image from its TIFF tags; no pixel is decoded."""
    with _file(io, url) as fh:
        head = fh.read(4)
        if head not in TIFF_MAGIC:
            raise ValueError(f"{url}: not a TIFF file (header {head!r}); params.images must name the TIFF images "
                             "the dot files were written for")
        fh.seek(0)
        with tifffile.TiffFile(fh) as tif:
            series = tif.series
            if len(series) != 1 or len(tif.pages) != 1 or series[0].axes not in ("YX", "YXS"):
                first = f"the first with axes {series[0].axes!r} {tuple(series[0].shape)}" if series else "none"
                raise ValueError(f"{url}: the TIFF has {len(tif.pages)} page(s) in {len(series)} series, {first}; "
                                 "this snippet places dots on single-page grey (YX) or RGB (YXS) images only")
            page = tif.pages[0]
            return int(page.imagelength), int(page.imagewidth)


def _number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _points(io: IO, url: str) -> np.ndarray:
    """One dot file: its `center` pairs as written, (N, 2) float64 of [x, y], in file order."""
    with _file(io, url) as fh:
        data = fh.read()
    if data[:4] in TIFF_MAGIC:
        raise ValueError(f"{url} is a TIFF image, not a dot file: the urls of this snippet are the JSON dot "
                         "files, the images go into params.images (this snippet reads no image as an array)")
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a JSON document ({e}); the urls of this snippet are JSON dot files "
                         '{"count": <int>, "center": [[x, y], ...]}') from None
    if not isinstance(doc, dict) or set(doc) != set(KEYS):
        has = f"an object with the keys {sorted(doc)[:20]}" if isinstance(doc, dict) else f"a {type(doc).__name__}"
        raise ValueError(f"{url}: the JSON is {has}; this snippet reads an object with exactly the keys "
                         f"{list(KEYS)}, so nothing a file holds is dropped unseen")
    count, pairs = doc["count"], doc["center"]
    if not isinstance(pairs, list):
        raise ValueError(f"{url}: center holds {str(pairs)[:80]!r}, not a list of [x, y] pairs")
    for n, p in enumerate(pairs):
        if not isinstance(p, list) or len(p) != 2 or not all(_number(v) for v in p):
            raise ValueError(f"{url}: center[{n}] is {str(p)[:80]}, not a pair of numbers [x, y]")
    if isinstance(count, bool) or not isinstance(count, int) or count != len(pairs):
        raise ValueError(f"{url}: count is {repr(count)[:80]} and center holds {len(pairs)} pair(s); count is "
                         "the number of centres (a whole number), so the file is not what it says it is")
    return np.array(pairs, dtype=np.float64).reshape(-1, 2)


def _paint(shape: tuple[int, int], pairs: np.ndarray, mode: str, url: str) -> np.ndarray:
    """A (Y, X) uint16 plane: 0, and in the pixel of each centre its 1-based position in the list (instance) or
    1 (semantic). A centre [x, y] lies in pixel (row floor(y), column floor(x)): pixel (i, j) covers rows
    [i, i + 1) and columns [j, j + 1). Of two centres in one pixel the later one keeps it."""
    ny, nx = shape
    if len(pairs) > 65535:
        raise ValueError(f"{url}: {len(pairs)} centres exceed uint16 ids")
    whole = np.floor(pairs).astype(np.int64)
    cols, rows = whole[:, 0], whole[:, 1]
    outside = (rows < 0) | (rows >= ny) | (cols < 0) | (cols >= nx)
    if outside.any():
        n = int(np.flatnonzero(outside)[0])
        raise ValueError(f"{url}: center[{n}] = {pairs[n].tolist()} is [x, y] = (column {cols[n]}, row {rows[n]}), "
                         f"outside its image of {ny} rows by {nx} columns (rows 0..{ny - 1}, columns 0.."
                         f"{nx - 1}); {int(outside.sum())} of the file's {len(pairs)} centres are. Its x values "
                         f"span {pairs[:, 0].min():g}..{pairs[:, 0].max():g} and its y values "
                         f"{pairs[:, 1].min():g}..{pairs[:, 1].max():g}: the dots are not in pixels of this "
                         "image (another image, an uncropped one, or fractions of its size)")
    out = np.zeros(shape, np.uint16)
    for n, (r, c) in enumerate(zip(rows.tolist(), cols.tolist()), 1):
        out[r, c] = n if mode == "instance" else 1
    return out


class _Dots:
    """One dot file per z plane, marked on its image's grid: zyx, uint16."""

    def __init__(self, io: IO, dots: list[str], images: list[str], mode: str):
        self._io, self._dots, self._images, self._mode = io, dots, images, mode
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made
        self._grid = _header(io, images[0])
        self._last = (0, _paint(self._grid, _points(io, dots[0]), mode, dots[0]))   # a bad first file fails at open
        self.axes = "zyx"
        self.shape = (len(dots),) + self._grid
        self.dtype = np.dtype("uint16")
        self.access = "plane"           # a y/x region costs its dot file and its image's header
        self.voxel_size_nm = None       # a dot file has none

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            if (grid := _header(self._io, self._images[k])) != self._grid:
                raise ValueError(f"{self._dots[k]}: its image {self._images[k]} is {grid}, not the first "
                                 f"image's {self._grid}; all planes of one array must agree, bind the files of "
                                 "another shape as an array of their own")
            self._last = (k, _paint(self._grid, _points(self._io, self._dots[k]), self._mode, self._dots[k]))
        return self._last[1]

    def read(self, region: Region) -> np.ndarray:
        inner = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._dots))[z]]
            if planes:
                return np.stack(planes)
            return np.zeros((0,) + np.zeros(self._grid, bool)[inner].shape, self.dtype)
        return self._plane(range(len(self._dots))[z])[inner].copy()     # IndexError when out of range, like numpy


def _urls_param(value: object) -> list[str]:
    urls = [value] if isinstance(value, str) else value
    if not (isinstance(urls, list) and urls and all(isinstance(u, str) and u for u in urls)):
        raise ValueError("this snippet needs params.images: the url or list of urls (zip members, globs such as "
                         "'<zip url>::images/*.TIF') of the TIFF images the dot files were written for, normally "
                         "the urls of the raw array the label pairs with. They give the order of the planes and "
                         f"each plane's grid; got {value!r}")
    return urls


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode = params.get("points")
    mode = "instance" if mode is None else mode
    if mode not in MODES:
        raise ValueError(f"params.points must be one of {list(MODES)}, got {mode!r}: 'instance' marks each centre "
                         "with its 1-based position in its file's list (ids restart in every plane), 'semantic' "
                         "marks every centre with 1")
    images = _urls_param(params.get("images"))
    dots = _expand(list(src.urls), io, "the urls")
    image_urls = _expand(images, io, "params.images")
    return _Dots(io, _pair(dots, image_urls), image_urls, mode)
