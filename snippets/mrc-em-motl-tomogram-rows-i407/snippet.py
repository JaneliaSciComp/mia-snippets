"""One MRC or EM (TOM toolbox) volume from a plain URL or a zip member, and the rows that an EM motive list holds
for that volume as a label on it.

One url: the volume, `zyx`. The file says which of the two formats it is (its header, not its name), and both
headers are parsed here. A plain file or a stored zip member is read by range, rows of one plane per read; a
deflated member cannot be, so it is staged whole with `io.fetch` once and the same rows are read from the staged
file.

Two urls, in either order: an EM motive list (a 20 x N float32 table, one row of 20 values per point, as TOM, AV3,
PyTom and ArtiaX write it) and ONE volume its positions are in. A list may hold the points of many tomograms: the
rows of this volume are those whose columns 2 (dataset number) and 3 (tomogram number) equal `dataset` and
`tomogram`, which come from the params or from the volume's file name (`D<dataset>_TS_<tomogram>`). `feature`
(column 6, the index of the feature in its tomogram) and `class_number` (column 20) narrow the rows further. The
label has the volume's shape: 0 background and, at the voxel of each kept row's position (columns 8-10: x, y, z,
counted from 1 as MATLAB counts them, so position p is voxel p - 1; plus the shifts of columns 11-13 with
`shifts`) or in a ball of `radius` voxels around it, the row's number in the whole list, from 1. Of the volume
only the header is read.
"""
import math
import re
import struct
from typing import BinaryIO, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "mrc-em-motl-tomogram-rows-i407"
MRC_MODES = {0: "i1", 1: "i2", 2: "f4", 6: "u2", 12: "f2"}   # MRC2014 mode -> dtype (mode 0 is signed)
IMOD_STAMP = 1146047817                 # "IMOD" as an int32 at byte 152 of an MRC header; imodFlags at 156
IMOD_SIGNED_BYTES = 1                   # imodFlags bit 0: mode 0 is stored as value - 128
EM_HEADER = 512
EM_ORDER = {6: "<", 0: ">", 3: ">", 5: ">"}     # EM machine code (byte 0) -> byte order: PC; OS-9, SGI, Mac
EM_TYPES = {2: "i2", 4: "i4", 5: "f4", 9: "f8"}  # EM data type code (byte 3) -> dtype
EM_NAMES = {1: "byte", 2: "int16", 4: "int32", 5: "float32", 8: "complex", 9: "float64"}
MOTL_COLUMNS = 20                       # values per particle in a motive list
MOTL_XYZ = (7, 8, 9)                    # columns 8, 9 and 10, counted from 1: the point's position in the tomogram
MOTL_SHIFT = (10, 11, 12)               # columns 11, 12 and 13: the x, y, z shift a subvolume alignment found
MOTL_MAX = 256 << 20                    # bytes; a motive list is 80 bytes a row
# The columns that say which rows belong together, counted from 1 as the format's documents count them.
SELECT = {"dataset": (2, "dataset number"), "tomogram": (3, "tomogram number"),
          "feature": (6, "index of the feature in its tomogram"), "class_number": (20, "class number")}
FILE_NUMBERS = re.compile(r"(?<![A-Za-z0-9])D(\d+)_TS_(\d+)")     # D<dataset>_TS_<tomogram> in a volume's file name
LISTED = 60                             # values an error lists before it says how many more there are
Index = int | slice


class _Layout(NamedTuple):
    """What a header says about its file."""
    format: str                         # "mrc" or "em"
    stored: np.dtype                    # the values as the file holds them, with its byte order
    shape: tuple[int, int, int]         # (nz, ny, nx): x runs fastest in both formats
    offset: int                         # where the values start
    voxel: dict[str, float] | None      # nm per axis, when the header gives one
    flip: int                           # 0x80 for IMOD's signed bytes (mode 0 stored as value - 128), else 0

    @property
    def motl(self) -> bool:
        """A motive list: an EM file of 20 float32 columns and one plane, a row per particle."""
        return self.format == "em" and self.shape[0] == 1 and self.shape[2] == MOTL_COLUMNS and self.stored.kind == "f"

    def text(self) -> str:
        nz, ny, nx = self.shape
        if self.motl:
            return f"an EM motive list of {ny} rows ({MOTL_COLUMNS} x {ny} {self.stored.name})"
        return f"{'an EM' if self.format == 'em' else 'an MRC'} volume, {nx} x {ny} x {nz} (x, y, z) {self.stored.name}"


def _mrc(h: bytes, size: int) -> _Layout:
    """An MRC header as mrc-http-3 reads it (MRC2014, x fastest, the extended header skipped), and one that sets
    nothing but its sizes and mode."""
    if len(h) < 1024:
        raise ValueError(f"{len(h)} bytes, too short for the 1024-byte header")
    order = ">" if h[212] == 0x11 else "<"                      # MACHST: 0x44 little, 0x11 big
    nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
    mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
    maps = struct.unpack_from(order + "3i", h, 64)
    (nsymbt,) = struct.unpack_from(order + "i", h, 92)
    stamp, flags = struct.unpack_from(order + "2i", h, 152)
    if min(nx, ny, nz) < 1 or nsymbt < 0:
        raise ValueError(f"nx, ny, nz = {nx}, {ny}, {nz} and nsymbt = {nsymbt}")
    if mode not in MRC_MODES:
        raise ValueError(f"mode {mode} (read: {sorted(MRC_MODES)})")
    # Mode 0 in a file IMOD wrote holds 8-bit data 0..255, as value - 128 when its signed-bytes flag is set and as
    # the value itself when it is clear: uint8 either way. Without the stamp mode 0 is the MRC2014 int8.
    imod_bytes = mode == 0 and stamp == IMOD_STAMP
    stored = np.dtype("u1" if imod_bytes else order + MRC_MODES[mode])
    end = 1024 + nsymbt + nx * ny * nz * stored.itemsize
    if size < end:
        raise ValueError(f"nx, ny, nz = {nx}, {ny}, {nz} of mode {mode} after {nsymbt} bytes of extended header "
                         f"end at byte {end}, and the file has {size}")
    # mapc/mapr/maps 0 0 0 is a header that sets no axis order (one with nothing but nx, ny, nz and the mode, as
    # the M. genitalium tomogram of zenodo 7116187 has): the format's default order, x fastest, as 1 2 3.
    if maps not in ((1, 2, 3), (0, 0, 0)):
        raise ValueError(f"axis order mapc/mapr/maps = {maps} (read: 1 2 3, or 0 0 0 for an unset one)")
    n = [m if m > 0 else k for m, k in zip((mx, my, mz), (nx, ny, nz))]     # cell is in Å over m samples
    voxel = {a: c / k / 10 for a, c, k in zip("xyz", cell, n)} if all(c > 0 for c in cell) else None
    return _Layout("mrc", stored, (nz, ny, nx), 1024 + nsymbt, voxel,
                   0x80 if imod_bytes and flags & IMOD_SIGNED_BYTES else 0)


def _em(h: bytes, size: int) -> _Layout:
    """An EM header (TOM toolbox): byte 0 the machine, byte 3 the data type, three int32 sizes at byte 4 and the
    values after 512 bytes, x fastest. Its pixel size field is not read (see the README)."""
    if len(h) < EM_HEADER:
        raise ValueError(f"{len(h)} bytes, too short for the {EM_HEADER}-byte header")
    machine, code = h[0], h[3]
    if machine not in EM_ORDER:
        raise ValueError(f"machine code {machine} in byte 0 (read: {sorted(EM_ORDER)}; 6 is PC, little-endian)")
    if code not in EM_TYPES:
        raise ValueError(f"data type code {code}{f' ({EM_NAMES[code]})' if code in EM_NAMES else ''} in byte 3 "
                         f"(read: {', '.join(f'{k} {EM_NAMES[k]}' for k in EM_TYPES)})")
    order = EM_ORDER[machine]
    nx, ny, nz = struct.unpack_from(order + "3i", h, 4)
    if min(nx, ny, nz) < 1:
        raise ValueError(f"nx, ny, nz = {nx}, {ny}, {nz}")
    stored = np.dtype(order + EM_TYPES[code])
    end = EM_HEADER + nx * ny * nz * stored.itemsize
    if size < end:
        raise ValueError(f"nx, ny, nz = {nx}, {ny}, {nz} of {EM_NAMES[code]} end at byte {end}, and the file has "
                         f"{size}")
    return _Layout("em", stored, (nz, ny, nx), EM_HEADER, None, 0)


def _layout(h: bytes, size: int, url: str) -> _Layout:
    """The file's layout by its own header. The two formats cannot be taken for each other: an EM header's first
    four bytes read as an MRC nx are 2**24 or more, and such a volume does not fit in the file."""
    errors: list[str] = []
    for name, parse in (("MRC", _mrc), ("EM", _em)):
        try:
            return parse(h, size)
        except ValueError as e:
            errors.append(f"as {name}: {e}")
    raise ValueError(f"{url}: neither an MRC nor an EM file this snippet reads; {'; '.join(errors)}. The file has "
                     f"{size} bytes and starts {h[:16]!r}")


def _open(io: IO, url: str) -> tuple[BinaryIO, str]:
    """The file, and how its bytes come: by range (`chunk`), or from a copy staged whole (`file`) when it is a
    deflated zip member or its server does not serve ranges."""
    try:
        return io.open(url), "chunk"
    except NeedsFetch:
        return open(io.fetch(url), "rb"), "file"


def _header(fh: BinaryIO, url: str) -> _Layout:
    size = fh.seek(0, 2)
    fh.seek(0)
    return _layout(fh.read(1024), size, url)


class _Volume:
    """The volume as the file stores it: plane z, row y from the first stored row, column x."""
    axes: str = "zyx"

    def __init__(self, fh: BinaryIO, lay: _Layout, access: str) -> None:
        self._fh, self._lay = fh, lay
        self.shape: tuple[int, ...] = lay.shape
        self.dtype: np.dtype = lay.stored.newbyteorder("=")
        self.voxel_size_nm: dict[str, float] | None = lay.voxel
        self.access: str = access

    def __del__(self) -> None:          # the harness never closes arrays; the file handle goes with the array
        try:
            self._fh.close()
        except Exception:
            pass

    def _rows(self, k: int, y: Index, x: Index) -> np.ndarray:
        """Rows y and columns x of plane k. The rows from the first to the last asked for are one read (they are
        contiguous in the file); columns are cut from them in memory."""
        _, ny, nx = self.shape
        rows = range(ny)[y] if isinstance(y, slice) else [range(ny)[y]]
        if len(rows) == 0:
            block = np.empty((0, nx), self._lay.stored)
        else:
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            row = nx * self._lay.stored.itemsize
            self._fh.seek(self._lay.offset + (k * ny + lo) * row)
            data = self._fh.read((hi - lo) * row)
            if len(data) != (hi - lo) * row:
                raise OSError(f"plane {k} rows {lo}..{hi - 1}: {len(data)} of {(hi - lo) * row} bytes read")
            block = np.frombuffer(data, self._lay.stored).reshape(hi - lo, nx)[np.asarray(rows) - lo]
        out = block[:, x].astype(self.dtype)
        if self._lay.flip:
            out ^= np.uint8(self._lay.flip)
        return out if isinstance(y, slice) else out[0]

    def read(self, region: dict[str, Index]) -> np.ndarray:
        nz = self.shape[0]
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        if not isinstance(z, slice):
            return self._rows(range(nz)[z], y, x)
        planes = [self._rows(k, y, x) for k in range(nz)[z]]
        return np.stack(planes) if planes else np.empty((0,) + self._rows(0, y, x).shape, self.dtype)


class _Particles:
    """zyx instance ids: a kept row of the motive list, as its number in the list (from 1), at its voxel or in a
    ball around it; else 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the list is read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, z: np.ndarray, y: np.ndarray,
                 x: np.ndarray, ids: np.ndarray, listed: int, radius: int) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel     # the volume's: the positions are in its voxels
        # an id is a row's number in the whole list: one dtype for every volume of a list, whichever rows it has
        self.dtype: np.dtype = np.dtype("uint16" if listed <= 65535 else "uint32")
        self._z, self._y, self._x, self._ids, self._radius = z, y, x, ids, radius

    def _paint(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded) of plane k. A voxel in reach of several points takes
        the nearest, measured between voxels, and the lower id of two equally near: each voxel is decided alone,
        so a region reads as the same voxels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        r = self._radius
        near = np.flatnonzero((np.abs(self._z - k) <= r) & (self._y >= y0 - r) & (self._y < y1 + r)
                              & (self._x >= x0 - r) & (self._x < x1 + r))
        if not near.size or not out.size:
            return out
        best = np.full(out.shape, np.iinfo(np.int64).max, np.int64)     # squared distance to the voxel's particle
        for i in near.tolist():                                          # in list order: the lower id first
            dz, yc, xc = int(self._z[i]) - k, int(self._y[i]), int(self._x[i])
            reach = math.isqrt(r * r - dz * dz)                          # the ball's radius on this plane
            ya, yb = max(yc - reach, y0), min(yc + reach + 1, y1)
            xa, xb = max(xc - reach, x0), min(xc + reach + 1, x1)
            if ya >= yb or xa >= xb:
                continue
            yy, xx = np.ogrid[ya - yc:yb - yc, xa - xc:xb - xc]
            d = yy * yy + xx * xx + dz * dz
            ys, xs = slice(ya - y0, yb - y0), slice(xa - x0, xb - x0)
            take = (d <= r * r) & (d < best[ys, xs])
            best[ys, xs][take] = d[take]
            out[ys, xs][take] = self._ids[i]
        return out

    def read(self, region: dict[str, Index]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        planes, rows, cols = np.arange(nz)[z], np.arange(ny)[y], np.arange(nx)[x]    # an int out of range raises
        ys, xs = np.atleast_1d(rows), np.atleast_1d(cols)
        if not ys.size or not xs.size:
            return np.zeros(planes.shape + rows.shape + cols.shape, self.dtype)
        y0, x0 = int(ys.min()), int(xs.min())

        def plane(k: int) -> np.ndarray:
            box = self._paint(k, y0, int(ys.max()) + 1, x0, int(xs.max()) + 1)
            return box[np.ix_(ys - y0, xs - x0)].reshape(rows.shape + cols.shape)

        if planes.ndim == 0:
            return plane(int(planes))
        out = np.zeros(planes.shape + rows.shape + cols.shape, self.dtype)
        for n, k in enumerate(planes.tolist()):
            out[n] = plane(k)
        return out




def _counts(values: np.ndarray) -> str:
    """The distinct values of a column and how many rows have each: `1 (1206 rows), 2 (2154 rows)`."""
    u, n = np.unique(values, return_counts=True)
    shown = ", ".join(f"{a:g} ({b} rows)" for a, b in zip(u[:LISTED].tolist(), n[:LISTED].tolist()))
    return shown + (f", and {len(u) - LISTED} more values" if len(u) > LISTED else "")


def _tomograms(table: np.ndarray) -> str:
    """The dataset and tomogram numbers a list holds: `3 tomograms, dataset 1: tomograms 2, 9; dataset 2:
    tomograms 4`."""
    pairs = np.unique(table[:, [SELECT["dataset"][0] - 1, SELECT["tomogram"][0] - 1]], axis=0)
    by: dict[float, list[float]] = {}
    for d, t in pairs[:LISTED].tolist():
        by.setdefault(d, []).append(t)
    text = "; ".join(f"dataset {d:g}: tomograms {', '.join(f'{t:g}' for t in ts)}" for d, ts in by.items())
    return (f"{len(pairs)} tomogram{'s' if len(pairs) != 1 else ''}, {text}"
            + (f", and {len(pairs) - LISTED} more" if len(pairs) > LISTED else ""))


def _select(table: np.ndarray, url: str, volume: str, params: dict) -> tuple[np.ndarray, str]:
    """The rows of the list that belong to the volume, as indices from 0, and what they are in words. Columns 2
    and 3 must equal `dataset` and `tomogram`, each from the params or else from the volume's file name; a list
    whose rows all have one value there needs neither. `feature` (column 6) and `class_number` (column 20) narrow
    the rows when set. An error lists what the list holds."""
    want: dict[str, int | None] = {k: params.get(k) for k in SELECT}
    for k, v in want.items():
        if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
            raise ValueError(f"params.{k} must be a whole number, the {SELECT[k][1]} in column {SELECT[k][0]} of the "
                             f"motive list, got {v!r}")
    named = FILE_NUMBERS.search(volume.rsplit("::", 1)[-1].rsplit("/", 1)[-1])
    source = {k: "params" for k in ("dataset", "tomogram")}
    for group, k in enumerate(("dataset", "tomogram"), 1):
        if want[k] is None and named:
            want[k], source[k] = int(named.group(group)), "the volume's file name"
    keep = np.ones(len(table), bool)
    for k in ("dataset", "tomogram"):
        col = table[:, SELECT[k][0] - 1]
        if want[k] is not None:
            keep &= col == want[k]
        elif (col != col[0]).any():
            raise ValueError(f"{url} holds the rows of {_tomograms(table)} (columns 2 and 3), and the file name of "
                             f"{volume} does not say which of them it is (no D<dataset>_TS_<tomogram> in it): set "
                             "params.dataset and params.tomogram to the numbers of this volume")
    what = " ".join(f"{k} {want[k]}" for k in ("dataset", "tomogram") if want[k] is not None) or "the list"
    if not keep.any():
        said = ", ".join(f"{k} from {source[k]}" for k in ("dataset", "tomogram") if want[k] is not None)
        raise ValueError(f"{url} holds no row of {what} (columns 2 and 3 of the list; {said}), "
                         f"so it gives no label for {volume}. It holds the rows of {_tomograms(table)}: bind a label "
                         "for those volumes only, or set params.dataset and params.tomogram when the file is named "
                         "otherwise")
    for k in ("feature", "class_number"):
        if want[k] is None:
            continue
        col = table[:, SELECT[k][0] - 1]
        hit = keep & (col == want[k])
        if not hit.any():
            raise ValueError(f"{url}: no row of {what} has params.{k} = {want[k]} in column {SELECT[k][0]} (the "
                             f"{SELECT[k][1]}); the {int(keep.sum())} rows of {what} have there: {_counts(col[keep])}")
        keep, what = hit, f"{what} {k} {want[k]}"
    return np.flatnonzero(keep), what


def _particles(fh: BinaryIO, lay: _Layout, url: str, grid: _Layout, volume: str, params: dict,
               radius: int) -> _Particles:
    """The label of the volume's rows of a motive list on the volume's grid. A position counts the volume's voxels
    from 1 (a motive list is a TOM, that is MATLAB, table), so position p is voxel p - 1 of the stored array. The
    shifts of columns 11-13 are added only with `shifts`: which reading lies on the density differs between lists
    (README)."""
    n = lay.shape[1]
    if n * MOTL_COLUMNS * lay.stored.itemsize > MOTL_MAX:
        raise ValueError(f"{url}: {n} rows, more than a motive list of {MOTL_MAX} bytes")
    fh.seek(lay.offset)
    data = fh.read(n * MOTL_COLUMNS * lay.stored.itemsize)
    if len(data) != n * MOTL_COLUMNS * lay.stored.itemsize:
        raise OSError(f"{url}: {len(data)} of {n * MOTL_COLUMNS * lay.stored.itemsize} bytes of the table read")
    table = np.frombuffer(data, lay.stored).reshape(n, MOTL_COLUMNS).astype(np.float64)
    shifts = params.get("shifts", False)
    if not isinstance(shifts, bool):
        raise ValueError(f"params.shifts must be true or false, got {shifts!r}")
    rows, what = _select(table, url, volume, params)
    xyz = table[rows][:, MOTL_XYZ]
    cols = "columns 8-10"
    if shifts:
        xyz, cols = xyz + table[rows][:, MOTL_SHIFT], "columns 8-10 plus the shifts of columns 11-13"
    nz, ny, nx = grid.shape
    if not np.isfinite(xyz).all():
        row = int(np.flatnonzero(~np.isfinite(xyz).all(axis=1))[0])
        raise ValueError(f"{url}: row {int(rows[row]) + 1} has no finite position in {cols}: {xyz[row].tolist()}")
    at = np.floor(xyz + 0.5).astype(np.int64) - 1               # the nearest voxel, counted from 0
    outside = np.flatnonzero(((at < 0) | (at >= (nx, ny, nz))).any(axis=1))
    if outside.size:
        lo, hi = xyz.min(axis=0), xyz.max(axis=0)
        px, py, pz = xyz[outside[0]]
        raise ValueError(f"{url}: {outside.size} of the {len(rows)} rows of {what} lie outside the {nx} x {ny} x {nz} "
                         f"voxels (x, y, z) of {volume}, the first row {int(rows[outside[0]]) + 1} at x {px:g}, "
                         f"y {py:g}, z {pz:g} ({cols}; positions count from 1); the positions of these rows span "
                         f"x {lo[0]:g}..{hi[0]:g}, y {lo[1]:g}..{hi[1]:g}, z {lo[2]:g}..{hi[2]:g}. "
                         + ("Without params.shifts the positions are read unshifted. " if shifts else "")
                         + "Positions that are not in voxels of this volume belong to another volume or binning: bind "
                         "the volume the points were picked in")
    return _Particles(grid.shape, grid.voxel, at[:, 2].copy(), at[:, 1].copy(), at[:, 0].copy(), rows + 1, n, radius)


def open_array(src: Source, io: IO) -> Array:
    radius = src.params.get("radius")
    if len(src.urls) == 1:
        fh, access = _open(io, src.urls[0])
        lay = _header(fh, src.urls[0])
        if lay.motl:
            raise ValueError(f"{src.urls[0]} is {lay.text()}, a table and not an image: bind it as a label with two "
                             "urls, this file and one MRC or EM volume its positions (columns 8-10) are in")
        if src.params:
            raise ValueError(f"params {sorted(src.params)} choose and mark the rows of a motive list (two urls: the "
                             f"list and its volume); {src.urls[0]} is {lay.text()}, read as it is: remove them")
        return _Volume(fh, lay, access)
    if len(src.urls) != 2:
        raise ValueError(f"{NAME} reads one url (an MRC or EM volume) or two (an EM motive list and one volume its "
                         f"positions are in), got {len(src.urls)}")
    if radius is None:
        radius = 0
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of voxels >= 0, got {radius!r}")
    files = [(url, *_open(io, url)) for url in src.urls]
    found = [(url, fh, _header(fh, url)) for url, fh, _ in files]
    lists = [f for f in found if f[2].motl]
    if len(lists) != 1:
        raise ValueError(f"{len(lists)} of the two urls are an EM motive list (20 float columns, one plane); "
                         "exactly one must be, and the other the MRC or EM volume its positions are in: "
                         + "; ".join(f"{url} is {lay.text()}" for url, _, lay in found))
    (table, fh, lay), (volume, vfh, grid) = lists[0], next(f for f in found if not f[2].motl)
    try:
        return _particles(fh, lay, table, grid, volume, src.params, radius)
    finally:
        fh.close()
        vfh.close()
