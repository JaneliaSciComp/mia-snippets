"""Cryo-EM micrographs, one single-section MRC file each, and the outlines drawn on a binned copy of each in
AnyLabeling (LabelMe-layout JSON, one `<stem>.json` per micrograph); chosen by glob from an HTTP directory (or
listed one by one), one file per z plane.

What the first file is decides what the array is. An MRC makes it the raw: `zyx` (files, ny, nx), a read being
rows of one file by range. A JSON object makes it the label: each `shapes[]` outline is multiplied by `scale`
(the factor the micrograph was binned by to make the labelled image) and filled on `grid`, the micrograph's
ny x nx, over the pixels whose centres lie inside it, as the shape's 1-based number in its file (`ids:
instance`, the default) or the 1-based index of its label in `classes` (`ids: semantic`).

An outline of fewer than 3 points (AnyLabeling saves a "polygon" of two clicks) encloses no pixel centre and
paints nothing instead of raising; a `linestrip` of 3 or more points is an outline its annotator left open and
is filled as the polygon it becomes when its last point is joined to its first.

`open_array` reads the first file's header (MRC) or the first file (JSON) and no pixels; `read` reads or paints
only the region it is asked for.
"""
import json
import struct
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

MODES = {1: "i2", 2: "f4", 6: "u2", 12: "f2"}       # MRC2014 mode -> stored dtype
ID_MODES = ("instance", "semantic")
KINDS = ("polygon", "linestrip")                    # the shape_type values read as an outline to fill
LABEL_PARAMS = ("ids", "classes", "scale", "grid")

Shape = tuple[str, np.ndarray | None]   # label; outline as (N, 2) float64 x, y on the grid, None when under 3 points


def _window(key: int | slice, n: int) -> tuple[int, int, int | slice]:
    """An index or slice along an axis of length n as the pixels [lo, hi) it spans and the key within them."""
    if not isinstance(key, slice):
        i = range(n)[key]                   # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[key]
    if len(r) == 0:
        return 0, 0, slice(0, 0)
    return min(r[0], r[-1]), max(r[0], r[-1]) + 1, slice(None, None, r.step)


# ---------------------------------------------------------------------------------------------- micrographs

def _header(fh: BinaryIO, url: str) -> tuple[tuple[int, int], np.dtype, int, dict[str, float] | None]:
    """(ny, nx), the stored dtype, the offset of the pixels and the y/x pixel size of a single-section MRC."""
    fh.seek(0)
    h = fh.read(1024)
    if len(h) < 1024:
        raise ValueError(f"{url}: {len(h)} bytes, neither a JSON object (annotations) nor an MRC header (1024 "
                         f"bytes): starts {h[:8]!r}")
    order = ">" if h[212] == 0x11 else "<"                              # MACHST: 0x44 little, 0x11 big
    nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
    mx, my, _, cx, cy = struct.unpack_from(order + "3i2f", h, 28)
    maps = struct.unpack_from(order + "3i", h, 64)
    (nsymbt,) = struct.unpack_from(order + "i", h, 92)
    if min(nx, ny, nz) < 1 or nsymbt < 0 or maps != (1, 2, 3):
        raise ValueError(f"{url}: neither a JSON object (annotations) nor an MRC this snippet reads: starts "
                         f"{h[:8]!r}; as an MRC header it gives nx, ny, nz = {nx, ny, nz}, nsymbt {nsymbt}, "
                         f"mapc/mapr/maps {maps} (only 1 2 3 is read)")
    if mode not in MODES:
        raise ValueError(f"{url}: MRC mode {mode}; this snippet reads the modes {sorted(MODES)} (int16, float32, "
                         "uint16, float16), see mrc-http-3 for mode 0")
    if nz != 1:
        raise ValueError(f"{url}: an MRC of {nz} sections ({nz} x {ny} x {nx}); this snippet stacks files of one "
                         "section, one micrograph each, see mrc-http-3 for a volume or a stack in one file")
    stored = np.dtype(order + MODES[mode])
    offset = 1024 + nsymbt
    if fh.seek(0, 2) < offset + nx * ny * stored.itemsize:
        raise ValueError(f"{url}: {fh.tell()} bytes, too short for the {ny} x {nx} {stored.name} pixels its "
                         f"header declares after byte {offset}")
    # cell is in Å over m samples (MRC2014), n when m is unset; a cell of 0 states no pixel size
    voxel = ({"y": cy / (my if my > 0 else ny) / 10, "x": cx / (mx if mx > 0 else nx) / 10}
             if cx > 0 and cy > 0 else None)
    return (ny, nx), stored, offset, voxel


class _Micrographs:
    """One single-section MRC per z plane: (files, ny, nx), a read being rows of one file as one byte range."""

    axes, access = "zyx", "chunk"

    def __init__(self, io: IO, urls: list[str], first: BinaryIO) -> None:
        self._io, self._urls = io, urls
        self._grid, self._stored, offset, self.voxel_size_nm = _header(first, urls[0])
        self._open: tuple[int, BinaryIO, int] | None = (0, first, offset)   # the open file: plane, handle, offset
        self.dtype: np.dtype = self._stored.newbyteorder("=")
        self.shape: tuple[int, ...] = (len(urls),) + self._grid

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        n, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        if not isinstance(z, slice):
            return self._rows(range(n)[z], y, x)        # IndexError when out of range, like numpy
        planes = [self._rows(k, y, x) for k in range(n)[z]]
        return np.stack(planes) if planes else np.empty((0, ny, nx), self.dtype)[:, y, x]

    def _file(self, k: int) -> tuple[BinaryIO, int]:
        """File k, open, and where its pixels start; its header is checked against the first file's."""
        if self._open is None or self._open[0] != k:
            if self._open is not None:
                self._open[1].close()
                self._open = None
            url = self._urls[k]
            fh = self._io.open(url)
            grid, stored, offset, _ = _header(fh, url)
            if (grid, stored) != (self._grid, self._stored):
                fh.close()
                raise ValueError(f"{url}: {grid[0]} x {grid[1]} {stored.name}, the first file {self._urls[0]} is "
                                 f"{self._grid[0]} x {self._grid[1]} {self._stored.name}; all files of one array "
                                 "must agree, bind the others as another array")
            self._open = (k, fh, offset)
        return self._open[1], self._open[2]

    def _rows(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        ny, nx = self._grid
        y0, y1, yk = _window(y, ny)
        if y0 == y1:
            return np.empty((0, nx), self.dtype)[:, x]
        fh, offset = self._file(k)
        row = nx * self._stored.itemsize
        fh.seek(offset + y0 * row)                      # rows y0..y1 of the file: one range
        data = fh.read((y1 - y0) * row)
        if len(data) != (y1 - y0) * row:
            raise ValueError(f"{self._urls[k]}: {len(data)} bytes read for rows {y0}..{y1}, expected "
                             f"{(y1 - y0) * row}")
        return np.frombuffer(data, self._stored).reshape(y1 - y0, nx)[yk, x].astype(self.dtype)


# ---------------------------------------------------------------------------------------------- annotations

def _size(doc: dict, key: str, url: str) -> int:
    value = doc.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{url}: {key} is {value!r}, not an image size in pixels")
    return value


def _annotations(data: bytes, mode: str, scale: int, url: str) -> tuple[tuple[int, int], list[Shape]]:
    """(imageHeight, imageWidth) and the shapes of an AnyLabeling / LabelMe file in file order, their outlines
    multiplied by `scale`."""
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise ValueError(f"{url}: not a JSON file ({e}): starts {data[:8]!r}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("shapes"), list):
        raise ValueError(f"{url}: a JSON file without a shapes list, not an AnyLabeling / LabelMe annotation")
    image = _size(doc, "imageHeight", url), _size(doc, "imageWidth", url)
    shapes: list[Shape] = []
    for n, s in enumerate(doc["shapes"], 1):
        if not isinstance(s, dict) or not isinstance(s.get("label"), str):
            raise ValueError(f"{url}: shape {n} is not an object with a label")
        label, kind = s["label"], s.get("shape_type", "polygon")    # files older than shape_type hold polygons
        where = f"{url}: shape {n} ({label!r})"
        if kind not in KINDS:
            types = sorted({str(t.get("shape_type")) for t in doc["shapes"] if isinstance(t, dict)})
            raise ValueError(f"{where} is a {kind!r}; this snippet fills the shape types {KINDS} only, and the "
                             f"file holds {types}")
        if mode == "instance" and s.get("group_id") is not None:
            raise ValueError(f"{where} has group_id {s['group_id']!r}: shapes grouped into one instance are not "
                             "read with ids: instance")
        try:
            pts = np.asarray(s.get("points"), dtype=np.float64)
        except (TypeError, ValueError):
            pts = np.zeros(0)
        empty = isinstance(s.get("points"), list) and not s["points"]
        if not empty and not (pts.ndim == 2 and pts.shape[1] == 2 and bool(np.isfinite(pts).all())):
            raise ValueError(f"{where}: its points are not a list of finite x, y pairs")
        # fewer than 3 points enclose no area: the shape keeps its number and paints nothing
        shapes.append((label, pts * scale if len(pts) >= 3 else None))
    if len(shapes) > 65535:
        raise ValueError(f"{url}: {len(shapes)} shapes exceed uint16 ids")
    return image, shapes


def _area(pts: np.ndarray) -> float:
    x, y = pts[:, 0], pts[:, 1]
    return abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))) / 2


def _inside(pts: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """bool (y1 - y0, x1 - x0): the pixels of rows y0..y1 and columns x0..x1 whose centres (x + 0.5, y + 0.5) lie
    inside the closed outline, by the even-odd rule. A centre exactly on an edge is inside when the outline's
    inside is on its right (or below it)."""
    xa, ya = pts[:, 0], pts[:, 1]
    xb, yb = np.roll(xa, -1), np.roll(ya, -1)
    # an edge crosses the centre line of row r when min(ya, yb) <= r + 0.5 < max(ya, yb); a horizontal one never
    lo = np.clip(np.ceil(np.minimum(ya, yb) - 0.5), y0, y1).astype(np.int64)
    hi = np.clip(np.ceil(np.maximum(ya, yb) - 0.5), y0, y1).astype(np.int64)
    count = hi - lo
    e = np.repeat(np.arange(len(pts)), count)                           # the edge of each crossing
    r = np.arange(count.sum()) - np.repeat(np.cumsum(count) - count, count) + lo[e]     # and its row
    xc = xa[e] + (r + 0.5 - ya[e]) * (xb[e] - xa[e]) / (yb[e] - ya[e])
    first = np.clip(np.ceil(xc - 0.5), x0, x1).astype(np.int64) - x0    # first pixel centre at or right of it
    toggles = np.zeros((y1 - y0, x1 - x0 + 1), np.uint8)                # parity survives uint8 wrap-around
    np.add.at(toggles, (r - y0, first), 1)
    return (np.cumsum(toggles[:, :-1], axis=1, dtype=np.uint8) & 1).astype(bool)


def _fits(image: tuple[int, int], grid: tuple[int, int], scale: int) -> bool:
    """Whether an image of `image` pixels is a grid of `grid` pixels binned by `scale`: each size divided by the
    scale, an incomplete last bin kept (rounded up) or dropped (rounded down)."""
    return all(g // scale <= i <= -(-g // scale) for i, g in zip(image, grid))


class _Outlines:
    """One annotation file per z plane: (files, grid y, grid x) uint16."""

    axes, access = "zyx", "plane"       # a y/x region costs its file: the JSON is parsed whole

    def __init__(self, io: IO, urls: list[str], mode: str, classes: list[str] | None, scale: int,
                 grid: tuple[int, int] | None) -> None:
        self._io, self._urls, self._mode, self._classes, self._scale = io, urls, mode, classes, scale
        self._last: tuple[int, list[Shape]] | None = None       # the last parsed file
        self._image: tuple[int, int] | None = None              # imageHeight, imageWidth of the first file
        self._grid = grid
        self._shapes(0)
        self.shape: tuple[int, ...] = (len(urls),) + self._grid
        self.dtype: np.dtype = np.dtype("uint16")
        self.voxel_size_nm: dict[str, float] | None = None      # the file states no pixel size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        n, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        if not isinstance(z, slice):
            return self._paint(range(n)[z], y, x)       # IndexError when out of range, like numpy
        planes = [self._paint(k, y, x) for k in range(n)[z]]
        return np.stack(planes) if planes else np.empty((0, ny, nx), self.dtype)[:, y, x]

    def _shapes(self, k: int) -> list[Shape]:
        """The outlines of file k on the grid, its image size checked against the grid (first file) or the first
        file's, its labels against `classes`."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url = self._urls[k]
        with self._io.open(url) as fh:
            data = fh.read()
        image, shapes = _annotations(data, self._mode, self._scale, url)
        if self._image is None:
            if self._grid is None:
                self._grid = (image[0] * self._scale, image[1] * self._scale)
            elif not _fits(image, self._grid, self._scale):
                fit = [s for s in range(1, max(self._grid) + 1) if _fits(image, self._grid, s)]
                raise ValueError(
                    f"{url}: imageHeight x imageWidth is {image[0]} x {image[1]}, which is not params.grid "
                    f"{list(self._grid)} binned by params.scale {self._scale} (each size divided by the scale, "
                    f"rounded down or up); " + (f"the scales that fit this grid: {fit}" if fit else
                                                "no whole scale fits, so the grid is not this image's raw"))
            self._image = image
        elif image != self._image:
            raise ValueError(f"{url}: imageHeight x imageWidth {image} differs from the first file's "
                             f"{self._image}; all files of one array must agree, bind the others as another array")
        labels = sorted({label for label, _ in shapes})
        if self._classes is None and self._mode == "semantic":
            raise ValueError("params.ids semantic needs params.classes (the shape labels, in class id order); "
                             f"the labels of {url} are {labels}, other files may hold more")
        if self._classes is not None:
            for label in labels:
                if label not in self._classes:
                    raise ValueError(f"{url}: label {label!r} is not in params.classes {self._classes}; the "
                                     f"labels of this file are {labels}")
        self._last = (k, shapes)
        return shapes

    def _paint(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The asked part of plane k: outlines filled largest first, so the smaller of two that overlap is on top
        (file order breaks ties). instance: 1-based shape number in the file; semantic: 1-based index of the
        shape's label in `classes`. 0 is background."""
        (ny, nx), shapes = self._grid, self._shapes(k)
        y0, y1, yk = _window(y, ny)
        x0, x1, xk = _window(x, nx)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        drawn = [i for i, (_, pts) in enumerate(shapes) if pts is not None]
        for i in sorted(drawn, key=lambda i: -_area(shapes[i][1])):
            label, pts = shapes[i]
            (px0, py0), (px1, py1) = pts.min(axis=0), pts.max(axis=0)
            by0, by1 = int(np.clip(np.floor(py0), y0, y1)), int(np.clip(np.ceil(py1), y0, y1))
            bx0, bx1 = int(np.clip(np.floor(px0), x0, x1)), int(np.clip(np.ceil(px1), x0, x1))
            if by0 >= by1 or bx0 >= bx1:
                continue                # the shape does not reach the asked region
            value = i + 1 if self._mode == "instance" else self._classes.index(label) + 1
            out[by0 - y0:by1 - y0, bx0 - x0:bx1 - x0][_inside(pts, by0, by1, bx0, bx1)] = value
        return out[yk, xk]


# ---------------------------------------------------------------------------------------------------- open

def _stem_key(url: str) -> tuple[str, str]:
    """A file's url without its extension, then the extension: `a.json`, `a_1.json` sort like `a.mrc`,
    `a_1.mrc`, so an annotation glob and a micrograph glob over the same stems pair plane for plane."""
    head, sep, name = url.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    return (head + sep + stem, ext) if dot else (url, "")


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<dir>/::<glob>`) becomes its matching files, sorted by stem; other urls pass through, in
    binding order."""
    out = [u for url in urls for u in sorted(io.expand(url), key=_stem_key)]
    if not out:
        raise ValueError("the urls match no file")
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def _label_params(params: dict) -> tuple[str, list[str] | None, int, tuple[int, int] | None]:
    mode, classes = params.get("ids", "instance"), params.get("classes")
    scale, grid = params.get("scale", 1), params.get("grid")
    if mode not in ID_MODES:
        raise ValueError(f"params.ids must be one of {ID_MODES}, got {mode!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct labels, got {classes!r}")
    if isinstance(scale, bool) or not isinstance(scale, int) or scale < 1:
        raise ValueError(f"params.scale must be a whole number of 1 or more (the factor the micrograph was binned "
                         f"by to make the labelled image), got {scale!r}")
    if grid is not None and not (isinstance(grid, list) and len(grid) == 2 and all(
            isinstance(g, int) and not isinstance(g, bool) and g > 0 for g in grid)):
        raise ValueError(f"params.grid must be [height, width] of the micrographs in pixels, got {grid!r}")
    return mode, classes, scale, None if grid is None else (grid[0], grid[1])


def open_array(src: Source, io: IO) -> Array:
    urls = _expand(src.urls, io)
    first = io.open(urls[0])
    if first.read(64).lstrip()[:1] == b"{":         # a JSON object: annotations; anything else is read as MRC
        first.close()
        return _Outlines(io, urls, *_label_params(src.params))
    given = sorted(k for k in LABEL_PARAMS if k in src.params)
    if given:
        first.close()
        raise ValueError(f"params {given} are for annotation files (JSON), and {urls[0]} is not a JSON object; "
                         "micrographs (MRC) take no params")
    return _Micrographs(io, urls, first)
