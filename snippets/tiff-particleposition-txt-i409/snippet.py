"""One single-page grey TIFF as yx; or, given that TIFF and its 'particleposition' text (the annotation format of
the Mendeley TEM virus dataset x4dwwfwtw3), each particle's centre point or centreline marked on the TIFF's pixel
grid as a yx uint16 label carrying the particle's 1-based block number.

    image size
    1376;1032            width;height of the image the positions were marked on
    particleposition     one block per particle
    801;602              x;y in image pixels: one line is a centre point, several are the vertices of a centreline

The two urls are told apart by their first bytes, not by their names (the dataset's object URLs have none).
See README.md."""
import re
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")      # classic and BigTIFF, either byte order
MAX_TEXT = 1 << 20          # bytes of the longest positions text read (the dataset's are 45 to 2130 bytes)
MAX_RADIUS = 64
NUMBER = r"[+-]?\d+(?:[.,]\d+)?"        # a whole number, or a decimal with a point or a comma


class _Image:
    """The one grey page of a TIFF as yx."""

    def __init__(self, tif: tifffile.TiffFile, access: str, name: str):
        self._tif, self.access = tif, access
        s = tif.series[0]
        kept = [(a, n) for a, n in zip(s.axes, s.shape) if n > 1 or a in "YX"]
        if "".join(a for a, _ in kept) != "YX" or len(s.pages) != 1:
            raise ValueError(f"{name}: tifffile axes {s.axes!r} {tuple(s.shape)} in {len(s.pages)} page(s) are not "
                             "one grey image plane (y, x); this snippet reads single-page grey TIFFs only")
        self._page = s.pages[0]
        self.axes, self.shape, self.dtype = "yx", (kept[0][1], kept[1][1]), np.dtype(s.dtype)
        self.voxel_size_nm = _voxel_size(tif)
        self._plane: np.ndarray | None = None

    def __del__(self) -> None:      # the harness never closes arrays; the file's handle goes with the array
        self._tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        (ny, nx), page = self.shape, self._page
        ys, xs = region.get("y", slice(None)), region.get("x", slice(None))
        if self._plane is None and not page.is_final:       # compressed or otherwise coded: decoded once
            self._plane = page.asarray().reshape(self.shape)
        if self._plane is not None:
            return self._plane[ys, xs]
        # the rows are stored one after the other as they are: only the rows asked for are read
        rows = np.arange(ny)[ys]
        y0, y1 = (int(rows.min()), int(rows.max()) + 1) if rows.size else (0, 0)
        stored = self.dtype.newbyteorder(self._tif.byteorder)
        fh, count = self._tif.filehandle, (y1 - y0) * nx * stored.itemsize
        fh.seek(page.dataoffsets[0] + y0 * nx * stored.itemsize)
        b = fh.read(count)
        if len(b) != count:
            raise ValueError(f"rows {y0} to {y1} of the page are {count} bytes, the file gave {len(b)}")
        block = np.frombuffer(b, stored).reshape(y1 - y0, nx).astype(self.dtype, copy=False)
        return block[rows - y0][..., xs]


class _Particles:
    """Particle centres and centrelines on a TIFF image's yx grid: 0 where none is, else the particle's number."""

    def __init__(self, image: _Image, blocks: list[list[tuple[float, float]]], origin: int, radius: int, name: str):
        self.axes, self.dtype, self.access = "yx", np.dtype(np.uint16), "plane"
        self.shape, self.voxel_size_nm = image.shape, image.voxel_size_nm
        ny, nx = self.shape
        if len(blocks) > np.iinfo(np.uint16).max:
            raise ValueError(f"{name}: {len(blocks)} particles do not fit uint16 ids")
        self.particles: list[dict] = []     # every particle, in id order, for whoever asks
        self._pixels: list[tuple[np.ndarray, np.ndarray]] = []      # rows and columns each particle's line passes
        for k, points in enumerate(blocks, 1):
            pix = [(_pixel(y, origin), _pixel(x, origin)) for x, y in points]
            for (x, y), (row, col) in zip(points, pix):
                if not (0 <= row < ny and 0 <= col < nx):
                    raise ValueError(_outside(name, k, x, y, nx, ny, origin, blocks))
            self.particles.append({"id": k, "kind": ("empty", "point", "centreline")[min(len(pix), 2)],
                                   "points": points, "pixels": pix})
            self._pixels.append(_line(pix))
        self._radius = radius
        self._plane: np.ndarray | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if self._plane is None:     # painted once, in id order: where two marks overlap the later particle is kept
            plane = np.zeros(self.shape, np.uint16)
            for k, (rows, cols) in enumerate(self._pixels, 1):
                if len(rows):
                    _paint(plane, rows, cols, self._radius, k)
            self._plane = plane
        return self._plane[region.get("y", slice(None)), region.get("x", slice(None))]


def _pixel(v: float, origin: int) -> int:
    """The index of the pixel a coordinate names: the nearest whole number, counted from `origin`."""
    return int(np.floor(v - origin + 0.5))


def _line(pix: list[tuple[int, int]]) -> tuple[np.ndarray, np.ndarray]:
    """The pixels of the polyline through `pix` (row, col): each vertex, and between two vertices one pixel per
    step along the longer of the two directions, so the line is 8-connected."""
    rows, cols = [np.array([r], np.int64) for r, _ in pix[:1]], [np.array([c], np.int64) for _, c in pix[:1]]
    for (r0, c0), (r1, c1) in zip(pix, pix[1:]):
        n = max(abs(r1 - r0), abs(c1 - c0))
        if n:
            k = np.arange(1, n + 1, dtype=np.int64)
            rows.append(r0 + (2 * k * (r1 - r0) + n) // (2 * n))      # whole-number rounding, exact
            cols.append(c0 + (2 * k * (c1 - c0) + n) // (2 * n))
    return (np.concatenate(rows), np.concatenate(cols)) if rows else (np.zeros(0, np.int64), np.zeros(0, np.int64))


def _paint(plane: np.ndarray, rows: np.ndarray, cols: np.ndarray, radius: int, value: int) -> None:
    """Set to `value` every pixel of `plane` whose centre is within `radius` pixels of the centre of one of the
    pixels (rows, cols), clipped at the edge. Row by row of the disc: the runs of columns it covers are counted
    up at their first column and down after their last, and a running sum says where at least one run lies."""
    ny, nx = plane.shape
    top, left = max(int(rows.min()) - radius, 0), max(int(cols.min()) - radius, 0)
    bottom, right = min(int(rows.max()) + radius + 1, ny), min(int(cols.max()) + radius + 1, nx)
    runs = np.zeros((bottom - top, right - left + 1), np.int32)
    for dy in range(-radius, radius + 1):
        half = int(np.floor(np.sqrt(radius * radius - dy * dy)))
        inside = (rows + dy >= top) & (rows + dy < bottom)
        r = rows[inside] + dy - top
        np.add.at(runs, (r, np.clip(cols[inside] - half, left, right) - left), 1)
        np.add.at(runs, (r, np.clip(cols[inside] + half + 1, left, right) - left), -1)
    plane[top:bottom, left:right][np.cumsum(runs, axis=1)[:, :-1] > 0] = value


def _outside(name: str, k: int, x: float, y: float, nx: int, ny: int, origin: int,
             blocks: list[list[tuple[float, float]]]) -> str:
    """The error of a point that is not on the image, with the other origin when every point fits under it."""
    other = 1 - origin
    fits = all(0 <= _pixel(py, other) < ny and 0 <= _pixel(px, other) < nx for b in blocks for px, py in b)
    xs, ys = [px for b in blocks for px, _ in b], [py for b in blocks for _, py in b]
    return (f"{name}: particle {k} has the point x={x:g} y={y:g}, which is outside the {nx}x{ny} (width x height) "
            f"image when coordinates count from {origin} (params.origin); the file's x run from {min(xs):g} to "
            f"{max(xs):g} and its y from {min(ys):g} to {max(ys):g}. "
            + (f"Every point fits with origin {other}" if fits else
               f"Not every point fits with origin {other} either: the positions were not marked on this grid"))


def _positions(text: str, name: str) -> tuple[tuple[int, int], list[list[tuple[float, float]]]]:
    """(width, height) and, per 'particleposition' block in file order, its (x, y) points."""
    lines = [(i, s.strip()) for i, s in enumerate(text.splitlines(), 1) if s.strip()]
    if not lines or lines[0][1].lower() != "image size":
        raise ValueError(f"{name}: not a particle positions text: it starts with "
                         f"{(lines[0][1][:60] if lines else '')!r}, not with the line 'image size'")
    pair = rf"({NUMBER})\s*;\s*({NUMBER})"
    size = re.fullmatch(r"(\d+)\s*;\s*(\d+)", lines[1][1]) if len(lines) > 1 else None
    if size is None:
        raise ValueError(f"{name}: line 2 must be the image's 'width;height' in pixels, got "
                         f"{(lines[1][1][:60] if len(lines) > 1 else '')!r}")
    blocks: list[list[tuple[float, float]]] = []
    for i, s in lines[2:]:
        m = re.fullmatch(pair, s)
        if s.lower() == "particleposition":
            blocks.append([])
        elif m is None:
            raise ValueError(f"{name}: line {i} is {s[:60]!r}; after the image size every line is "
                             "'particleposition' (a new particle) or a point 'x;y'")
        elif not blocks:
            raise ValueError(f"{name}: line {i} is the point {s[:60]!r} before any 'particleposition' line")
        else:
            blocks[-1].append((float(m[1].replace(",", ".")), float(m[2].replace(",", "."))))
    return (int(size[1]), int(size[2])), blocks


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """From the Olympus SIS header (analySIS / iTEM: pixel size in metres); None when the file has none."""
    sis = tif.sis_metadata or {}
    out = {a: float(sis[key]) * 1e9 for a, key in (("y", "pixelsizey"), ("x", "pixelsizex"))
           if isinstance(sis.get(key), (int, float)) and sis[key] > 0}
    return out if len(out) == 2 else None


def _name(url: str) -> str:
    return url.rsplit("/", 1)[-1]


def _open(io: IO, url: str) -> tuple[BinaryIO, str]:
    try:
        return io.open(url), "plane"
    except NeedsFetch:      # a deflated zip member, or a server without Range: the whole file is staged
        return io.fetch(url).open("rb"), "file"


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(urls) not in (1, 2):
        raise ValueError("urls must be one TIFF (the image), or that TIFF and its particle positions text (the "
                         f"label), got {len(urls)} urls")
    tiffs, texts, starts = [], [], []
    for u in urls:
        fh, access = _open(io, u)
        head = fh.read(4)
        fh.seek(0)
        starts.append(f"{_name(u)} ({'a TIFF' if head in TIFF_MAGIC else f'starts with {head!r}'})")
        (tiffs if head in TIFF_MAGIC else texts).append((u, fh, access))
    if len(tiffs) != 1:
        for _, fh, _ in tiffs + texts:
            fh.close()
        raise ValueError("urls must hold exactly one TIFF, told by its first bytes, besides the particle positions "
                         f"text; got {', '.join(starts)}")
    u, fh, access = tiffs[0]
    image = _Image(tifffile.TiffFile(fh), access, _name(u))
    origin, radius = src.params.get("origin"), src.params.get("radius")
    if not texts:
        if origin is not None or radius is not None:
            raise ValueError("params.origin and params.radius are for the label form (urls with the particle "
                             "positions text beside the TIFF); got one TIFF only")
        return image
    if origin is not None and (isinstance(origin, bool) or origin not in (0, 1)):
        raise ValueError(f"params.origin must be 0 or 1, got {origin!r}")
    if radius is not None and (isinstance(radius, bool) or not isinstance(radius, int)
                               or not 0 <= radius <= MAX_RADIUS):
        raise ValueError(f"params.radius must be an integer from 0 to {MAX_RADIUS}, got {radius!r}")
    u, fh, _ = texts[0]
    with fh:
        if (n := fh.seek(0, 2)) > MAX_TEXT:
            raise ValueError(f"{_name(u)}: {n} bytes that are not a TIFF; a particle positions text is a few kB "
                             f"and this snippet reads at most {MAX_TEXT} bytes of one")
        fh.seek(0)
        b = fh.read()
    try:
        text = b.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{_name(u)}: not a TIFF and not text (starts with {b[:16]!r})") from None
    (width, height), blocks = _positions(text, _name(u))
    ny, nx = image.shape
    if (height, width) != (ny, nx):
        raise ValueError(f"{_name(u)}: its positions were marked on an image {width} wide and {height} high "
                         f"('image size'), the TIFF {_name(tiffs[0][0])} is {nx} wide and {ny} high: "
                         "the two files are not a pair")
    return _Particles(image, blocks, origin or 0, radius or 0, _name(u))
