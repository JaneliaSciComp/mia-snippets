"""A tiled TIFF of label ids that lies on its own pixel grid, presented on the y/x grid of an image TIFF through
the 3x3 affine matrix of a small csv file.

`urls: [<label tiff>, <matrix csv>, <image tiff>]`. The matrix M maps an image pixel to a label pixel, x being the
column and y the row in both:

    (x', y', 1) = M * (x, y, 1)

The array is `yx` with the image's y/x size and the label's dtype. Image pixel (row y, column x) holds the one
stored id of the label pixel whose centre is nearest to (x', y'), a pixel's index being the coordinate of its
centre, and 0 where that point lies outside the label. No id is interpolated, averaged or voted on.

Of the image TIFF only the header is read (its y/x size and pixel size), never a pixel. A read maps the pixels it
is asked for, fetches by range only the label tiles they land on, and decodes those.
"""
from collections import OrderedDict

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-tiled-label-affine-csv-tiff-grid-i1386"
NM = {"pm": 1e-3, "Å": 0.1, "nm": 1.0, "µm": 1e3, "μm": 1e3, "um": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9}   # OME units
BLOCK = 1024                # a read is mapped in pieces of at most BLOCK x BLOCK image pixels
CACHE_BYTES = 128 << 20     # decoded label tiles kept between pieces and reads
CSV_BYTES = 1 << 16         # a matrix file is a few lines; a longer second url is not one


def _text(data: bytes, n: int = 200) -> str:
    """The start of a file's bytes as it goes into an error message: cut, with `?` for what is not plain text."""
    return "".join(chr(b) if 32 <= b < 127 else " | " if b == 10 else "" if b == 13 else "?" for b in data[:n])


def _tiff(url: str, io: IO, which: str) -> tuple[tifffile.TiffFile, str]:
    """The TIFF opened by range (`chunk`), or staged whole where it cannot be read by range (`file`)."""
    try:
        try:
            return tifffile.TiffFile(io.open(url)), "chunk"
        except NeedsFetch:      # a server without Range, a deflated zip member
            return tifffile.TiffFile(io.fetch(url)), "file"
    except tifffile.TiffFileError as e:
        raise ValueError(f"the {which}, and {url} does not open as a TIFF ({e}); {NAME} takes urls [label tiff, "
                         "matrix csv, image tiff]") from e


def _matrix(url: str, io: IO) -> np.ndarray:
    """The csv's 3x3 affine matrix (rows of three numbers; the third row, 0 0 1, may be left out)."""
    try:
        with io.open(url) as fh:
            data = fh.read(CSV_BYTES + 1)
    except NeedsFetch:          # a server without Range, a deflated zip member
        data = io.fetch(url).read_bytes()[:CSV_BYTES + 1]
    what = f"the second url is the matrix csv, {url}"
    if len(data) > CSV_BYTES:
        raise ValueError(f"{what}: it is longer than {CSV_BYTES} bytes and starts {_text(data)!r}; {NAME} takes "
                         "urls [label tiff, matrix csv, image tiff], the csv holding 3 rows of 3 numbers")
    lines = [ln for ln in data.decode("utf-8-sig", "replace").splitlines() if ln.strip()]
    try:
        rows = [[float(v) for v in ln.replace(";", ",").replace("\t", ",").split(",") if v.strip()] for ln in lines]
    except ValueError:
        rows = []
    if len(rows) not in (2, 3) or any(len(r) != 3 for r in rows):
        raise ValueError(f"{what}: it does not hold 3 rows of 3 comma-separated numbers (or the 2 rows above "
                         f"0,0,1); it holds {len(lines)} line(s): {_text(data)!r}")
    m = np.array(rows + [[0.0, 0.0, 1.0]] * (3 - len(rows)), np.float64)
    if not np.all(np.isfinite(m)) or not np.array_equal(m[2], [0.0, 0.0, 1.0]):
        raise ValueError(f"{what}: its third row is {rows[-1]}, not 0,0,1, or a number is not finite; {NAME} "
                         f"takes an affine matrix: {_text(data)!r}")
    if abs(np.linalg.det(m[:2, :2])) < 1e-12:
        raise ValueError(f"{what}: the matrix maps the plane onto a line or a point (determinant 0): {_text(data)!r}")
    return m


def _pixel_nm(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """An OME-TIFF's PhysicalSizeX/Y of its first image in nm; None for any other file or one that does not say."""
    out: dict[str, float] = {}
    if tif.is_ome and tif.ome_metadata:
        try:
            img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
            px = (img[0] if isinstance(img, list) else img)["Pixels"]
            for a in "yx":
                v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
                if v and unit in NM and float(v) > 0:
                    out[a] = float(v) * NM[unit]
        except (KeyError, TypeError, ValueError):
            return None
    return out if len(out) == 2 else None


def _said(url: str, tif: tifffile.TiffFile) -> str:
    s = tif.series[0]
    return f"{url}: tifffile series 0 axes {s.axes!r} {tuple(s.shape)} {s.dtype}, {len(tif.series)} series"


def _grid(url: str, io: IO) -> tuple[int, int, dict[str, float] | None, str]:
    """(rows, columns, pixel size, what the file says) of the image TIFF: level 0 of series 0. Header only."""
    tif, _ = _tiff(url, io, "third url is the image TIFF whose y/x grid the label is presented on")
    with tif:
        key = tif.series[0].levels[0].keyframe
        return int(key.imagelength), int(key.imagewidth), _pixel_nm(tif), _said(url, tif)


class _Placed:
    """The label TIFF's one page of ids, looked up through the matrix on the image's grid."""

    def __init__(self, url: str, io: IO, matrix: np.ndarray, grid: tuple[int, int, dict[str, float] | None, str]):
        self._tif, self.access = _tiff(url, io, "first url is the label TIFF")
        try:
            self._init(url, io, matrix, grid)
        except Exception:
            self._tif.close()
            raise

    def _init(self, url: str, io: IO, matrix: np.ndarray, grid: tuple[int, int, dict[str, float] | None, str]) -> None:
        tif = self._tif
        s = tif.series[0].levels[0]
        key = s.keyframe
        said = _said(url, tif)
        first = f"the first url is the label and {NAME} takes there one tiled page of integer ids (YX)"
        if key.axes != "YX" or int(np.prod(s.shape)) != key.imagelength * key.imagewidth:
            raise ValueError(f"{first}, but its pages are {key.axes!r} {tuple(key.shape)} in a series of several "
                             f"planes or samples: {said}. The urls are [label tiff, matrix csv, image tiff]")
        if np.dtype(s.dtype).kind not in "biu":
            raise ValueError(f"{first}, but its dtype is {s.dtype}: {said}")
        if not key.is_tiled or key.imagedepth != 1 or key.tiledepth != 1:
            raise ValueError(f"{first}, but the page is stored in strips or in tiles with depth, which {NAME} does "
                             f"not read by region: {said}")
        self._url, self._key = url, key
        self._rows, self._cols = int(key.imagelength), int(key.imagewidth)
        self._th, self._tw = int(key.tilelength), int(key.tilewidth)
        self._across = -(-self._cols // self._tw)
        want = self._across * -(-self._rows // self._th)
        page = s.pages[0]
        self._offsets, self._counts = tuple(page.dataoffsets), tuple(page.databytecounts)
        if len(self._offsets) != want or len(self._counts) != want:
            raise ValueError(f"{url}: the page lists {len(self._offsets)} tiles, its size needs {want}")
        self._decode, self._jpegtables = key.decode, key.jpegtables
        # several tiles in one call where the harness has it and the file is read by range (never a zip member)
        self._many = getattr(io, "read_many", None) if self.access == "chunk" and "::" not in url else None
        self._cache: OrderedDict[int, np.ndarray | None] = OrderedDict()
        self._held = 0

        self._m = matrix
        ny, nx, nm, grid_said = grid
        self.axes, self.shape = "yx", (ny, nx)
        self.dtype = np.dtype(s.dtype).newbyteorder("=")
        self.voxel_size_nm = nm
        # the image's corner pixels in the label: a matrix that puts the whole image beside the label is the wrong
        # file, the wrong direction or the wrong order of x and y
        corners = np.array([[0, 0, 1], [nx - 1, 0, 1], [0, ny - 1, 1], [nx - 1, ny - 1, 1]], np.float64) @ matrix.T
        self.corners = [(float(x), float(y)) for x, y, _ in corners]
        lo, hi = corners[:, :2].min(axis=0), corners[:, :2].max(axis=0)
        if hi[0] < -0.5 or hi[1] < -0.5 or lo[0] >= self._cols - 0.5 or lo[1] >= self._rows - 0.5:
            scale = float(np.sqrt(abs(np.linalg.det(matrix[:2, :2]))))
            raise ValueError(
                f"the matrix puts no pixel of the image on the label. {NAME} takes M as image pixel -> label "
                "pixel, (x', y', 1) = M * (x, y, 1) with x the column and y the row."
                f"\n  matrix {matrix[:2].tolist()}, {scale:.6g} label pixels per image pixel"
                f"\n  image (third url) {ny} rows x {nx} columns: {grid_said}"
                f"\n  label (first url) {self._rows} rows x {self._cols} columns: {said}"
                f"\n  the image's corners (0,0), (x max,0), (0,y max), (x max,y max) map to label (x', y') "
                + ", ".join(f"({x:.1f}, {y:.1f})" for x, y in self.corners))

    def __del__(self) -> None:      # the harness never closes arrays; the file's handle goes with the array
        tif = getattr(self, "_tif", None)
        if tif is not None:
            tif.close()

    def _bodies(self, tiles: list[int]) -> list[bytes]:
        """The stored bytes of the tiles, asked for together where the harness reads several ranges in one call."""
        spans = [(self._offsets[i], self._offsets[i] + self._counts[i]) for i in tiles]
        if self._many is not None:
            bodies = self._many([(self._url, a, b) for a, b in spans])
        else:
            fh, bodies = self._tif.filehandle, []
            for a, b in spans:
                fh.seek(a)
                bodies.append(fh.read(b - a))
        for i, (a, b), body in zip(tiles, spans, bodies):
            if body is None or len(body) != b - a:
                raise OSError(f"{self._url}: tile {i} is {b - a} bytes at {a}, of which "
                              f"{0 if body is None else len(body)} were read; the file ends early or is not there")
        return bodies

    def _load(self, tiles: list[int]) -> None:
        """Decode into the cache those of `tiles` it does not hold. A tile the file leaves out is None (zeros)."""
        stored = [i for i in tiles if i not in self._cache and self._counts[i] and self._offsets[i]]
        for i in tiles:
            if i not in self._cache and i not in stored:
                self._cache[i] = None
        for i, body in zip(stored, self._bodies(stored)):
            tile, _, (_, h, w, _) = self._decode(body, i, jpegtables=self._jpegtables)
            # as stored: tifffile cuts a tile at the page's edge to the rows and columns the page has
            self._cache[i] = None if tile is None else np.asarray(tile).reshape(h, w).astype(self.dtype, copy=False)
            self._held += 0 if tile is None else h * w * self.dtype.itemsize

    def _trim(self) -> None:
        while self._held > CACHE_BYTES and self._cache:
            _, tile = self._cache.popitem(last=False)
            self._held -= 0 if tile is None else tile.nbytes

    def _piece(self, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
        """The ids of image rows `ys` and columns `xs`, shape (len(ys), len(xs))."""
        m = self._m
        x, y = xs.astype(np.float64)[None, :], ys.astype(np.float64)[:, None]
        # the label pixel whose centre is nearest: a pixel's index is the coordinate of its centre
        cx = np.floor(m[0, 0] * x + m[0, 1] * y + m[0, 2] + 0.5).astype(np.int64)
        cy = np.floor(m[1, 0] * x + m[1, 1] * y + m[1, 2] + 0.5).astype(np.int64)
        out = np.zeros(cx.shape, self.dtype)
        inside = np.flatnonzero((cx >= 0) & (cx < self._cols) & (cy >= 0) & (cy < self._rows))
        if inside.size == 0:
            return out
        cx, cy = cx.ravel()[inside], cy.ravel()[inside]
        tile = (cy // self._th) * self._across + cx // self._tw
        order = np.argsort(tile, kind="stable")
        inside, cx, cy, tile = inside[order], cx[order], cy[order], tile[order]
        starts = np.concatenate(([0], np.flatnonzero(np.diff(tile)) + 1, [tile.size]))
        self._load([int(tile[a]) for a in starts[:-1]])
        flat = out.reshape(-1)
        for a, b in zip(starts[:-1], starts[1:]):
            i = int(tile[a])
            self._cache.move_to_end(i)
            data = self._cache[i]
            if data is not None:
                ty0, tx0 = (i // self._across) * self._th, (i % self._across) * self._tw
                flat[inside[a:b]] = data[cy[a:b] - ty0, cx[a:b] - tx0]
        self._trim()
        return out

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sel = [region.get(a, slice(None)) for a in self.axes]
        ys, xs = (np.atleast_1d(np.arange(n)[s]) for s, n in zip(sel, self.shape))   # IndexError as numpy's
        out = np.zeros((len(ys), len(xs)), self.dtype)
        for i in range(0, len(ys), BLOCK):
            for j in range(0, len(xs), BLOCK):
                out[i:i + BLOCK, j:j + BLOCK] = self._piece(ys[i:i + BLOCK], xs[j:j + BLOCK])
        return out[tuple(slice(None) if isinstance(s, slice) else 0 for s in sel)]


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 3:
        raise ValueError(f"{NAME} takes three urls, [label tiff, matrix csv, image tiff]: the tiled TIFF of label "
                         "ids, the csv with the 3x3 affine that maps an image pixel (x, y) to a label pixel, and "
                         f"the image TIFF whose y/x grid the label is presented on; got {len(src.urls)}: "
                         f"{list(src.urls)}")
    label_url, csv_url, image_url = src.urls
    matrix = _matrix(csv_url, io)
    return _Placed(label_url, io, matrix, _grid(image_url, io))
