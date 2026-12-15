"""Headerless point tables in text files, one file per image, as a points label on the grid of the images.

    59 174          one point per line: two whole numbers separated by spaces or tabs, the pixel the point is in.
    62 134          Nothing else: no header, no image size, no word on which number is x or what they count from.
    77 170

Each url is one file and one z plane. The grid (`shape`), which number is x (`columns`) and what the numbers
count from (`origin`) are not in the files and come from the binding. The label is uint16: 0 where no point is,
a point's 1-based line number at its pixel. See README.md."""
import re

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAX_TEXT = 4 << 20          # bytes of the longest table read (the example's are 0.3 to 1.5 kB)
MAX_POINTS = int(np.iinfo(np.uint16).max)
POINT = re.compile(r"([+-]?\d+)[ \t]+([+-]?\d+)")
COLUMNS = ("xy", "yx")
ORIGINS = (0, 1)


class _Points:
    """One table per z plane on a (ny, nx) grid: 0 where no point is, else the point's 1-based line number."""

    def __init__(self, io: IO, urls: list[str], shape: tuple[int, ...], columns: str, origin: int):
        self._io, self._urls, self._columns, self._origin = io, urls, columns, origin
        self.axes, self.shape = "zyx"[3 - len(shape):], shape
        self.dtype, self.access, self.voxel_size_nm = np.dtype(np.uint16), "plane", None
        self._tables: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}    # plane -> rows, columns, ids

    def table(self, k: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The points of plane k that the label holds: pixel rows, pixel columns and ids (1-based line numbers
        among the table's points). Read once. A point outside the grid raises; of several points in one pixel
        the first is kept."""
        if k not in self._tables:
            name = _name(self._urls[k])
            first, second, lines = _parse(_text(self._io, self._urls[k]), name)
            ny, nx = self.shape[-2:]
            rows, cols = _pixels(first, second, self._columns, self._origin)
            outside = np.flatnonzero((rows < 0) | (rows >= ny) | (cols < 0) | (cols >= nx))
            if outside.size:
                i = int(outside[0])
                raise ValueError(
                    f"{name}: {outside.size} of its {rows.size} points are outside the grid {nx} wide and {ny} "
                    f"high (params.shape) with columns {self._columns!r} and origin {self._origin}; the first is "
                    f"line {int(lines[i])}, '{int(first[i])} {int(second[i])}'. {_offers(first, second)}. "
                    f"{_fits(first, second, ny, nx)}")
            _, kept = np.unique(rows * nx + cols, return_index=True)       # the first point of each pixel
            kept.sort()
            self._tables[k] = rows[kept], cols[kept], (kept + 1).astype(np.uint16)
        return self._tables[k]

    def _plane(self, k: int, ys: int | slice, xs: int | slice) -> np.ndarray:
        """The region (ys, xs) of plane k: only the points inside it are placed."""
        ny, nx = self.shape[-2:]
        rows, cols, ids = self.table(k)
        at_y, shape_y = _positions(ny, ys)
        at_x, shape_x = _positions(nx, xs)
        out = np.zeros((int(at_y.max()) + 1, int(at_x.max()) + 1), np.uint16)
        py, px = at_y[rows], at_x[cols]
        inside = (py >= 0) & (px >= 0)
        out[py[inside], px[inside]] = ids[inside]
        return out.reshape(shape_y + shape_x)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ys, xs = region.get("y", slice(None)), region.get("x", slice(None))
        if self.axes == "yx":
            return self._plane(0, ys, xs)
        zs = np.arange(self.shape[0])[region.get("z", slice(None))]
        if zs.ndim == 0:
            return self._plane(int(zs), ys, xs)
        if not zs.size:
            return np.zeros((0,) + _positions(self.shape[1], ys)[1] + _positions(self.shape[2], xs)[1], np.uint16)
        return np.stack([self._plane(int(k), ys, xs) for k in zs])


def _positions(n: int, sel: int | slice) -> tuple[np.ndarray, tuple[int, ...]]:
    """For an axis of length n and what a region asks of it: per index of the axis its place in the result (-1:
    not asked for), and the result's shape along the axis (() for a single index)."""
    asked = np.arange(n)[sel]
    at = np.full(n, -1, np.int64)
    at[asked] = np.arange(asked.size).reshape(asked.shape)
    return at, asked.shape


def _pixels(first: np.ndarray, second: np.ndarray, columns: str, origin: int) -> tuple[np.ndarray, np.ndarray]:
    """Pixel rows and columns (from 0) of the points whose two numbers are `first` and `second`."""
    x, y = (first, second) if columns == "xy" else (second, first)
    return y - origin, x - origin


def _offers(first: np.ndarray, second: np.ndarray) -> str:
    """What a table says about itself: the range of each of its two numbers."""
    if not first.size:
        return "The file has no points"
    return (f"The file's first numbers run from {int(first.min())} to {int(first.max())} and its second numbers "
            f"from {int(second.min())} to {int(second.max())}")


def _fits(first: np.ndarray, second: np.ndarray, ny: int, nx: int) -> str:
    """Which choices of columns and origin put every point of a table on a (ny, nx) grid."""
    fit = []
    for columns in COLUMNS:
        for origin in ORIGINS:
            rows, cols = _pixels(first, second, columns, origin)
            if ((rows >= 0) & (rows < ny) & (cols >= 0) & (cols < nx)).all():
                fit.append(f"columns {columns!r} with origin {origin}")
    if not fit:
        return ("No choice of params.columns and params.origin puts every point on this grid: the points were "
                "not marked on it, or params.shape is not the image's height and width")
    return f"Every point of this file is on the grid with {', or '.join(fit)}; the other files may narrow that"


def _name(url: str) -> str:
    return url.rsplit("::", 1)[-1].rsplit("/", 1)[-1]


def _text(io: IO, url: str) -> str:
    """The whole text of one table."""
    name = _name(url)
    try:
        fh = io.open(url)
    except NeedsFetch:      # a deflated zip member, or a server without Range: the whole file is staged
        fh = io.fetch(url).open("rb")
    with fh:
        if (n := fh.seek(0, 2)) > MAX_TEXT:
            raise ValueError(f"{name}: {n} bytes; a point table is one short line per point and this snippet "
                             f"reads at most {MAX_TEXT} bytes of one")
        fh.seek(0)
        b = fh.read()
    try:
        return b.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{name}: not a text file (starts with {b[:16]!r}); each url is one point table, a text "
                         "of two whole numbers per line") from None


def _parse(text: str, name: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The first and the second number of every point, in file order, and the number of the line each is on.
    Blank lines are skipped; any other line that is not two whole numbers raises."""
    first, second, lines = [], [], []
    for i, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s:
            continue
        m = POINT.fullmatch(s)
        if m is None:
            raise ValueError(
                f"{name}: line {i} is {s[:60]!r}, not two whole numbers separated by spaces or tabs. This snippet "
                "reads headerless tables of pixel positions only: a header line, other separators, further "
                "columns and fractional coordinates are not read")
        first.append(int(m[1]))
        second.append(int(m[2]))
        lines.append(i)
    if len(first) > MAX_POINTS:
        raise ValueError(f"{name}: {len(first)} points do not fit the label's uint16 ids (at most {MAX_POINTS})")
    return np.array(first, np.int64), np.array(second, np.int64), np.array(lines, np.int64)


def _whole(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _look(io: IO, urls: list[str]) -> str:
    """What the first table offers, for the error of a param that is missing or wrong."""
    name = _name(urls[0])
    text = _text(io, urls[0])
    first, second, _ = _parse(text, name)
    start = ", ".join(repr(s.strip()) for s in [s for s in text.splitlines() if s.strip()][:3])
    return (f"The first of the {len(urls)} files, {name}, has {first.size} points"
            + (f" and starts with the lines {start}. {_offers(first, second)}" if first.size else ""))


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    if not urls:
        raise ValueError("urls must name the point tables, one text file per image")
    twice = sorted({u for u in urls if urls.count(u) > 1})
    if twice:
        raise ValueError(f"urls name {len(twice)} file(s) twice, e.g. {_name(twice[0])}: each url is one z plane")
    shape, columns, origin = (src.params.get(k) for k in ("shape", "columns", "origin"))
    wrong = []
    if not (isinstance(shape, (list, tuple)) and len(shape) in (2, 3) and all(_whole(n) and n > 0 for n in shape)):
        wrong.append(f"params.shape must be the shape of the raw the label pairs with, without its channels: "
                     f"[images, height, width] with one url per image ({len(urls)} here), or [height, width] for "
                     f"one url and a raw without z; got {shape!r}. The files do not state it; the height and "
                     "width are above the largest y and x of every file")
    if columns not in COLUMNS:
        wrong.append(f"params.columns must be 'xy' (a line is the point's x, then its y: column, then row of the "
                     f"image) or 'yx' (row, then column); got {columns!r}. The files do not say which")
    if not (_whole(origin) and origin in ORIGINS):
        wrong.append(f"params.origin must be 0 (the numbers are pixel indices from 0) or 1 (they count the first "
                     f"row and column as 1, as MATLAB does); got {origin!r}. The files do not say which: a 0 in "
                     "a file means 0, a number equal to the height or width means 1")
    if wrong:
        raise ValueError("; ".join(wrong) + ". " + _look(io, urls))
    shape = tuple(int(n) for n in shape)
    images = shape[0] if len(shape) == 3 else 1
    if images != len(urls):
        raise ValueError(f"params.shape {list(shape)} is {images} image(s){'' if len(shape) == 3 else ' (no z)'}, the "
                         f"urls name {len(urls)} file(s) ({_name(urls[0])} ... {_name(urls[-1])}): one file is one z "
                         "plane, so shape is [images, height, width] with as many images as urls")
    return _Points(io, urls, shape, columns, origin)
