"""The points of one STAR table (RELION's text format: `data_` blocks, `loop_`, `_rln... #n` column lines, one
whitespace-separated row per point) marked on the grid of a 3D MRC tomogram, as `zyx` instance ids; and that
tomogram itself, as a raw. The table's coordinates may be in voxels of another binning of the tomogram, and a
column may name the object a row belongs to (the filament a point lies on).

The files are bound in one of two ways:

- `urls` is the one page of an EMPIAR entry, `https://www.ebi.ac.uk/empiar/EMPIAR-<n>/`, the `download_url` of
  such a record, and `params.volume` and `params.table` are the files' paths in the entry. The page holds no
  file: it names the archive that does (`public-archive-ftp-url`, https://ftp.ebi.ac.uk/empiar/world_availability),
  and the files are read from `<archive>/<n>/<path>`. With `table` the array is the label; with `volume` alone
  it is the volume's voxels.
- `urls` are the files themselves: the STAR table and the MRC volume, in either order, told apart by their first
  bytes (the label), or the MRC volume alone (its voxels).

For a label only the 1024-byte header of the MRC is read, for the grid and the voxel size; never a voxel.
`open_array` reads that header and the whole table and checks every row. The columns `_rlnCoordinateX`,
`_rlnCoordinateY` and `_rlnCoordinateZ` are taken by name. With C a coordinate, less the row's `_rlnOriginX/Y/Z`
when `origins` is `subtract`:

    column  x = floor((C_x - first_voxel) * scale + 0.5)
    row     y = floor((C_y - first_voxel) * scale + 0.5)   from the first stored MRC row, or ny - 1 - that (last_row)
    section z = floor((C_z - first_voxel) * scale + 0.5)   from the first stored section, or nz - 1 - that

A point marks that voxel with its 1-based row number, or with the whole number its row holds in `id_column`, so
that the rows of one filament share an id; every other voxel is 0. A STAR table states neither the voxel its
coordinates count, nor whether its first voxel is 0 or 1, nor which way Y and Z run against the stored rows and
sections, so `scale`, `first_voxel`, `y_origin` and `z_origin` are required for a label: the binding states them,
on evidence. With `radius`, every voxel within that many voxels of a point's voxel is marked too (a ball). `read`
paints only the region it is asked for; nothing is kept between reads.

The volume itself is read as mrc-http-3 reads it without params: the rows of a plane that a read asks for, in one
range request.
"""
import math
import re
import struct
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, BudgetExceeded, HostNotAllowed, NeedsFetch, Source

SPEC_VERSION = 1

COORDS = ("_rlnCoordinateX", "_rlnCoordinateY", "_rlnCoordinateZ")
SHIFTS = ("_rlnOriginX", "_rlnOriginY", "_rlnOriginZ")  # RELION <= 3.0: a refined shift, in the coordinates' pixels
NAMES = ("_rlnTomoName", "_rlnMicrographName")  # the column that says which tomogram a row belongs to, if any
FIRST_VOXELS = (0, 1)
Y_ORIGINS = ("first_row", "last_row")
Z_ORIGINS = ("first_section", "last_section")
ORIGINS = ("ignore", "subtract")
LABEL_PARAMS = ("scale", "first_voxel", "y_origin", "z_origin", "origins", "id_column", "radius", "tomogram")
MRC_MODES = {0: "i1", 1: "i2", 2: "f4", 6: "u2", 12: "f2"}     # MRC2014 mode -> dtype, the modes mrc-http-3 reads
IMOD_STAMP = 1146047817                         # "IMOD" as an int32 at byte 152; imodFlags at 156
IMOD_SIGNED_BYTES = 1                           # imodFlags bit 0: mode 0 is stored as value - 128
ENTRY = re.compile(r"https://www\.ebi\.ac\.uk/empiar/EMPIAR-(\d+)/?")    # the page of an EMPIAR entry
ENTRY_FORM = "https://www.ebi.ac.uk/empiar/EMPIAR-<n>/"
ARCHIVE = re.compile(rb'public-archive-ftp-url="(https://[^"\s<>]+)"')    # the page's name for where the files are
ENTRY_ID = re.compile(rb'empiar-id="EMPIAR-(\d+)"')
PAGE_MAX = 4 << 20                              # an entry's page is about 32 kB
UNQUOTED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
TABLE_MAX = 256 << 20                           # a table is about 150 bytes a point; more than this is not one
ID_MAX = 0xFFFFFFFF                             # ids are uint16, or uint32 when one passes 65,535
SHOWN = 20                                      # entries listed in an error at most
TOKEN = re.compile(r"'[^']*'|\"[^\"]*\"|\S+")   # a STAR value: quoted, or a run without white space
WHOLE = re.compile(r"[+-]?\d+(\.0*)?")          # a whole number, as RELION writes an integer column ("12", "12.000")
Index = int | slice


def _opened(io: IO, url: str) -> tuple[BinaryIO, str]:
    """A file open for reading, and the unit its reads cost: 'chunk' by range, 'file' where it has to come whole."""
    try:
        return io.open(url), "chunk"
    except NeedsFetch:          # a server without Range, a deflated zip member: stage the whole file
        return open(io.fetch(url), "rb"), "file"


def _head(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file (fewer when it is shorter)."""
    with _opened(io, url)[0] as f:
        return f.read(n)


def _is_text(head: bytes) -> bool:
    """Whether a file's first bytes are text, as a STAR table's are. An MRC header is binary integers: it has NULs."""
    return b"\0" not in head


def _listed(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _quoted(path: str) -> str:
    """A path as a url spells it: every byte but letters, digits, - . _ ~ and / percent-encoded."""
    return "".join(chr(b) if b in UNQUOTED else f"%{b:02X}" for b in path.encode())


def _archive(io: IO, url: str, number: str) -> str:
    """Where the files of the EMPIAR entry whose page is `url` are, ending in /: the archive its page names, and
    the entry's number below it. The page is the web application's shell and lists no file."""
    page = io.fetch(url)        # the bound url: its validators are the array's source in the harness's provenance
    if page.stat().st_size > PAGE_MAX:
        raise ValueError(f"{url}: {page.stat().st_size} bytes, not the page of an EMPIAR entry ({ENTRY_FORM})")
    data = page.read_bytes()
    named, ident = ARCHIVE.search(data), ENTRY_ID.search(data)
    if named is None or ident is None or int(ident[1]) != int(number):
        raise ValueError(f"{url}: not the page of EMPIAR entry {number} as this snippet reads it: it must say "
                         f'empiar-id="EMPIAR-{number}" and public-archive-ftp-url="https://...", the archive its '
                         f"files are served from (found: empiar-id {ident[0][:60] if ident else None!r}, "
                         f"public-archive-ftp-url {named[0][:120] if named else None!r}; the page starts "
                         f"{data[:60]!r})")
    return f"{named[1].decode('ascii', 'replace').rstrip('/')}/{ident[1].decode()}/"


def _path(params: dict, key: str) -> str | None:
    """params.table or params.volume: a file's path in the entry, or None when it is not set."""
    path = params.get(key)
    if path is None:
        return None
    parts = path.split("/") if isinstance(path, str) else [""]
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"params.{key} must be the path of a file in the entry, as its file tree gives it, folders "
                         f"divided by / and none before the first (e.g. 'data/<folder>/<name>'), got {path!r}")
    return path


def _holds(io: IO, folder: str) -> str:
    try:
        return f"{folder} holds: {_listed(io.list(folder)) or 'nothing'}"
    except (HostNotAllowed, BudgetExceeded, MemoryError):
        raise
    except Exception as e:      # the listing is for the error's reader; without it the error still names the folder
        return f"{folder} could not be listed ({type(e).__name__}: {str(e)[:200]})"


def _absent(io: IO, root: str, path: str, key: str) -> None:
    """Raises when the entry's folders, listed from `root` down, do not hold the file `path`, naming the folder
    the path leaves and what that folder holds. Returns when they do hold it."""
    folder = root
    parts = _quoted(path).split("/")
    for depth, part in enumerate(parts):
        names = io.list(folder)
        if part + "/" in names:
            folder += part + "/"
        elif part in names and depth == len(parts) - 1:
            return
        else:
            what = "file" if depth == len(parts) - 1 else "folder"
            raise ValueError(f"params.{key} {path!r} is not a file of the entry: {folder} has no {what} {part!r}. "
                             f"It holds: {_listed(names) or 'nothing'}")
    raise ValueError(f"params.{key} {path!r} is a folder of the entry, not a file. "
                     f"It holds: {_listed(io.list(folder)) or 'nothing'}")


def _unless_absent(io: IO, root: str, path: str, key: str) -> None:
    """For a file of the entry that did not open, or is not what its param says: raises `_absent`'s error when
    the entry does not hold it as a file, and returns otherwise, for the caller to raise its own."""
    try:
        _absent(io, root, path, key)
    except (ValueError, HostNotAllowed, BudgetExceeded, MemoryError):
        raise
    except Exception:           # the folders cannot be listed: the caller's own error says more
        pass


def _entry_file(io: IO, root: str, path: str, key: str) -> tuple[str, BinaryIO, str]:
    """(url, open file, access) of the entry's file `path`. A path the entry does not hold is refused with what
    the folder it leaves does hold."""
    url = root + _quoted(path)
    try:
        return (url, *_opened(io, url))
    except (HostNotAllowed, BudgetExceeded, MemoryError):
        raise
    except Exception:
        _unless_absent(io, root, path, key)
        raise


class _Header:
    """What the 1024-byte header of an MRC volume says, read as mrc-http-3 reads it without params: the grid, the
    voxel size, the stored type and where the voxels start. No extended-header parsing, mapc/mapr/maps 1 2 3 only."""

    def __init__(self, h: bytes, url: str) -> None:
        if len(h) < 1024:
            raise ValueError(f"{url}: {len(h)} bytes, too short for an MRC header; this snippet reads a 3D MRC "
                             "volume, and for a label the STAR table of points marked in it")
        order = ">" if h[212] == 0x11 else "<"                      # MACHST: 0x44 little, 0x11 big
        nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
        mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
        maps = struct.unpack_from(order + "3i", h, 64)
        (nsymbt,) = struct.unpack_from(order + "i", h, 92)
        stamp, flags = struct.unpack_from(order + "2i", h, 152)
        if mode not in MRC_MODES or min(nx, ny, nz) < 1 or nsymbt < 0:
            raise ValueError(f"{url}: not an MRC header this snippet reads (n = {nx, ny, nz}, mode {mode}, nsymbt "
                             f"{nsymbt}; modes {sorted(MRC_MODES)}); this snippet reads a 3D MRC volume, and for a "
                             "label the STAR table of points marked in it")
        if maps != (1, 2, 3):
            raise ValueError(f"{url}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
        self.shape: tuple[int, int, int] = (nz, ny, nx)
        # cell is in Å over m samples (MRC2014); fall back to n when m is unset
        n = [m if m > 0 else k for m, k in zip((mx, my, mz), (nx, ny, nz))]
        self.voxel: dict[str, float] | None = (
            {a: c / k / 10 for a, c, k in zip("xyz", cell, n)} if all(c > 0 for c in cell) else None)
        # Mode 0 in a file IMOD wrote holds 8-bit data 0..255: as value - 128 when the signed-bytes flag is set, as
        # the value itself when it is clear. Either way the values are uint8, read as unsigned bytes and, for
        # signed storage, with the top bit flipped. Without the stamp mode 0 is the MRC2014 int8.
        imod_bytes = mode == 0 and stamp == IMOD_STAMP
        self.flip: int = 0x80 if imod_bytes and flags & IMOD_SIGNED_BYTES else 0
        self.stored: np.dtype = np.dtype("u1" if imod_bytes else order + MRC_MODES[mode])
        self.start: int = 1024 + nsymbt
        self.end: int = self.start + nx * ny * nz * self.stored.itemsize


class _Volume:
    """The voxels of an MRC volume, zyx as stored: the rows of a plane that a read asks for, in one range."""
    axes: str = "zyx"

    def __init__(self, fh: BinaryIO, access: str, header: _Header, url: str) -> None:
        self._fh, self._header = fh, header
        self.access: str = access
        self.shape: tuple[int, ...] = header.shape
        self.dtype: np.dtype = header.stored.newbyteorder("=")
        self.voxel_size_nm: dict[str, float] | None = header.voxel
        if fh.seek(0, 2) < header.end:
            raise ValueError(f"{url}: file too short: {fh.tell()} bytes, its header says the voxels end at "
                             f"{header.end}")

    def read(self, region: dict[str, Index]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        if not isinstance(z, int):
            planes = [self.read({"z": k, "y": y, "x": x}) for k in range(nz)[z]]
            return np.stack(planes) if planes else np.empty((0, ny, nx), self.dtype)[:, y, x]
        k, rows = range(nz)[z], range(ny)[y]
        if isinstance(rows, int):
            return self.read({"z": k, "y": slice(rows, rows + 1), "x": x})[0]
        if not rows:
            return np.empty((0, nx), self.dtype)[:, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        row = nx * self.dtype.itemsize
        self._fh.seek(self._header.start + (k * ny + lo) * row)     # rows lo..hi of plane k: one range
        block = np.frombuffer(self._fh.read((hi - lo) * row), self._header.stored).reshape(hi - lo, nx)
        out = block[np.asarray(rows) - lo][:, x].astype(self.dtype)
        return out ^ np.uint8(self._header.flip) if self._header.flip else out


class _Loop:
    """One `loop_` of a STAR file: its data block, its column names and its rows as (line number, text)."""

    def __init__(self, block: str | None, line: int) -> None:
        self.block, self.line = block, line
        self.columns: list[str] = []
        self.rows: list[tuple[int, str]] = []
        self.open = True            # still taking column lines

    def describe(self) -> str:
        block = "no data_ block" if self.block is None else f"data_{self.block}"
        return f"{block} loop_ on line {self.line} ({len(self.rows)} rows; columns {_listed(self.columns) or 'none'})"


def _loops(data: bytes, url: str) -> list[_Loop]:
    """Every loop_ of a STAR file. `#` lines are comments, blank lines nothing; a `_name value` pair outside a loop's
    column lines is a block's single value and ends the loop before it."""
    if len(data) > TABLE_MAX:
        raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a table this snippet reads")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not text: starts {data[:16]!r}; this snippet reads a STAR table (data_, loop_, "
                         "_rln... column lines, one row per point)") from None
    loops: list[_Loop] = []
    block: str | None = None
    loop: _Loop | None = None
    for number, raw in enumerate(text.split("\n"), 1):
        row = raw.strip()
        if not row or row.startswith("#"):
            continue
        if row.startswith("data_"):
            block, loop = row[5:], None
        elif row == "loop_":
            loop = _Loop(block, number)
            loops.append(loop)
        elif row.startswith("_"):
            if loop is not None and loop.open:
                loop.columns.append(row.split()[0])
            else:
                loop = None                 # a single value of the block
        elif loop is not None and loop.columns:
            loop.open = False
            loop.rows.append((number, row))
        else:
            raise ValueError(f"{url} line {number}: {row[:80]!r} is outside any loop_; this snippet reads a STAR "
                             "table (data_, loop_, _rln... column lines, one row per point)")
    return loops


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _span(values: list[float]) -> str:
    return f"{min(values):g} to {max(values):g}"


def _points(data: bytes, url: str, tomogram: str | None, origins: str | None,
            id_column: str | None) -> list[tuple[int, int, int, float, float, float]]:
    """(id, row, line number, X, Y, Z) of every point of the table's one coordinate loop, in file order. The row is
    the 1-based number in the loop, whether or not `tomogram` leaves rows out, and the id that number or the row's
    value in `id_column`. X, Y and Z are the coordinates, less the row's _rlnOriginX/Y/Z when origins is 'subtract'."""
    loops = _loops(data, url)
    having = [lp for lp in loops if all(c in lp.columns for c in COORDS)]
    if len(having) != 1:
        found = "; ".join(lp.describe() for lp in loops[:SHOWN]) or "no loop_ at all"
        raise ValueError(f"{url}: {len(having)} of its loops have the columns {', '.join(COORDS)}, and this snippet "
                         f"reads a table with exactly one. The file has: {found}")
    loop = having[0]
    twice = sorted({c for c in loop.columns if loop.columns.count(c) > 1})
    if twice:
        raise ValueError(f"{url}: {loop.describe()} names a column twice: {', '.join(twice[:SHOWN])}")
    at = [loop.columns.index(c) for c in COORDS]
    shifts = [c for c in SHIFTS if c in loop.columns]
    if origins == "subtract" and len(shifts) != 3:
        raise ValueError(f"params.origins is 'subtract' but {url} has {', '.join(shifts) or 'none'} of the columns "
                         f"{', '.join(SHIFTS)}, and all three are needed; remove the param. Its columns: "
                         f"{_listed(loop.columns)}")
    if id_column is not None and id_column not in loop.columns:
        raise ValueError(f"params.id_column {id_column!r} is not a column of {url}; its columns: "
                         f"{_listed(loop.columns)}")
    shift_at = [loop.columns.index(c) for c in SHIFTS] if len(shifts) == 3 else None
    id_at = loop.columns.index(id_column) if id_column is not None else None
    name_column = next((c for c in NAMES if c in loop.columns), None)
    named = loop.columns.index(name_column) if name_column else None
    rows: list[tuple[int, int, int, float, float, float, str | None]] = []
    counts: dict[str, int] = {}
    moved: list[list[float]] = [[], [], []]
    for k, (line, row) in enumerate(loop.rows, 1):
        values = TOKEN.findall(row)
        if len(values) != len(loop.columns):
            raise ValueError(f"{url} line {line}: {len(values)} values for the loop's {len(loop.columns)} columns: "
                             f"{row[:120]!r}")
        xyz = [_number(values[i]) for i in at]
        if None in xyz:
            raise ValueError(f"{url} line {line}: {', '.join(COORDS)} are not three finite numbers: "
                             f"{[values[i][:30] for i in at]}")
        if shift_at is not None:
            shift = [_number(values[i]) for i in shift_at]
            if None in shift:
                raise ValueError(f"{url} line {line}: {', '.join(SHIFTS)} are not three finite numbers: "
                                 f"{[values[i][:30] for i in shift_at]}")
            for axis, s in zip(moved, shift):
                axis.append(float(s))
            if origins == "subtract":
                xyz = [float(c) - float(s) for c, s in zip(xyz, shift)]
        ident = k
        if id_at is not None:
            text = values[id_at].strip("'\"")
            ident = int(float(text)) if WHOLE.fullmatch(text) else 0
            if not 1 <= ident <= ID_MAX:
                raise ValueError(f"{url} line {line}: {id_column} is {values[id_at][:30]!r}, not a whole number from "
                                 f"1 to {ID_MAX} that can be an id (0 is the background); params.id_column names a "
                                 f"column of object numbers, as _rlnHelicalTubeID is. Its columns: "
                                 f"{_listed(loop.columns)}")
        name = values[named].strip("'\"") if named is not None else None
        if name is not None:
            counts[name] = counts.get(name, 0) + 1
        rows.append((ident, k, line, float(xyz[0]), float(xyz[1]), float(xyz[2]), name))
    if shift_at is not None and origins is None:
        spans = ", ".join(f"{c} {_span(v)}" for c, v in zip(SHIFTS, moved)) if rows else "no rows"
        raise ValueError(f"{url} has the columns {', '.join(SHIFTS)} ({spans}), a shift RELION refined for each row, "
                         f"in the pixels of its coordinates: set params.origins to one of {list(ORIGINS)}. 'subtract' "
                         "marks the refined position, coordinate - origin; 'ignore' the coordinate as picked")
    offered = ", ".join(f"{n!r} ({c} rows)" for n, c in list(counts.items())[:SHOWN]) + (
        f", ... ({len(counts)} names)" if len(counts) > SHOWN else "")
    if tomogram is not None:
        if name_column is None:
            raise ValueError(f"params.tomogram is {tomogram!r} but {url} has no column that names a tomogram "
                             f"({' or '.join(NAMES)}); remove the param. Its columns: {_listed(loop.columns)}")
        if tomogram not in counts:
            raise ValueError(f"params.tomogram {tomogram!r} is not a value of {name_column} in {url}; the table has "
                             f"{offered or 'no rows'}")
        rows = [r for r in rows if r[6] == tomogram]
    elif len(counts) > 1:
        raise ValueError(f"{url}: its rows are of {len(counts)} tomograms ({name_column}); set params.tomogram to the "
                         f"one whose volume is bound: {offered}")
    return [r[:6] for r in rows]


class _Points:
    """zyx instance ids: each point's id at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, ids: np.ndarray, z: np.ndarray,
                 y: np.ndarray, x: np.ndarray, radius: int) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel     # the volume's: the points are marked in its voxels
        self.dtype: np.dtype = np.dtype("uint16" if int(ids.max(initial=0)) <= 65535 else "uint32")
        order = np.argsort(ids, kind="stable")                  # ids ascend, rows of one id in file order
        self._ids, self._z, self._y, self._x, self._radius = ids[order], z[order], y[order], x[order], radius
        self.n_points = len(ids)
        self.n_ids = len(np.unique(ids))

    def _paint(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded) of section k. A voxel in reach of several points takes
        the nearest, measured between voxels, and the lower id of two equally near: each voxel is decided alone, so
        a region reads as the same voxels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        r = self._radius
        near = np.flatnonzero((np.abs(self._z - k) <= r) & (self._y >= y0 - r) & (self._y < y1 + r)
                              & (self._x >= x0 - r) & (self._x < x1 + r))
        if not near.size or not out.size:
            return out
        best = np.full(out.shape, np.iinfo(np.int64).max, np.int64)     # squared distance to the voxel's point
        for i in near.tolist():                                          # ids ascend: the lower id first
            dz, yc, xc = int(self._z[i]) - k, int(self._y[i]), int(self._x[i])
            reach = math.isqrt(r * r - dz * dz)                          # the ball's radius on this section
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


def _choice(params: dict, key: str, choices: tuple, what: str) -> object:
    value = params.get(key)
    if isinstance(value, bool) or value not in choices:
        raise ValueError(f"params.{key} must be one of {list(choices)} ({what}), got {value!r}; the table does not "
                         "say, so the binding states it with its evidence")
    return value


def _label_params(params: dict) -> tuple[float, int, str, str, str | None, str | None, int, str | None]:
    """(scale, first_voxel, y_origin, z_origin, origins, id_column, radius, tomogram) of a label, checked."""
    scale = params.get("scale")
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(scale) or scale <= 0:
        raise ValueError(f"params.scale must be a number > 0, got {scale!r}: voxels of the bound volume per unit of "
                         "the table's coordinates. 1 for a table in voxels of this volume; 0.25 for a table in "
                         "voxels of the unbinned reconstruction when the volume is its bin 4. The table does not "
                         "say, so the binding states it with its evidence")
    first = _choice(params, "first_voxel", FIRST_VOXELS,
                    "the coordinate of the first voxel the table counts: 0 when it counts voxels from 0, 1 when from 1")
    y_origin = _choice(params, "y_origin", Y_ORIGINS,
                       "whether Y counts from the first row the MRC stores or from its last")
    z_origin = _choice(params, "z_origin", Z_ORIGINS,
                       "whether Z counts from the first section the MRC stores or from its last")
    origins = params.get("origins")
    if origins is not None and (not isinstance(origins, str) or origins not in ORIGINS):
        raise ValueError(f"params.origins must be one of {list(ORIGINS)} (whether each row's {', '.join(SHIFTS)} is "
                         f"taken off its coordinate), got {origins!r}")
    id_column = params.get("id_column")
    if id_column is not None and not isinstance(id_column, str):
        raise ValueError(f"params.id_column must be a column name as the table writes it (text, e.g. "
                         f"'_rlnHelicalTubeID'), got {id_column!r}")
    radius = params.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of voxels >= 0, got {radius!r}")
    tomogram = params.get("tomogram")
    if tomogram is not None and not isinstance(tomogram, str):
        raise ValueError(f"params.tomogram must be a name as the table writes it (text), got {tomogram!r}")
    return float(scale), int(first), str(y_origin), str(z_origin), origins, id_column, radius, tomogram


def open_array(src: Source, io: IO) -> Array:
    urls = list(src.urls)
    pages = [ENTRY.fullmatch(url) for url in urls]
    entry = pages[0] if len(urls) == 1 else None
    table_path, volume_path = _path(src.params, "table"), _path(src.params, "volume")
    if (any(pages) and entry is None) or len(urls) not in (1, 2):
        raise ValueError(f"this snippet reads one url, the page of an EMPIAR entry ({ENTRY_FORM}, with the files' "
                         "paths in params.volume and params.table) or an MRC volume, or two urls, a STAR table "
                         f"and the MRC volume its points are marked in; got {urls}")
    if entry is None and (table_path is not None or volume_path is not None):
        raise ValueError("params.table and params.volume are paths in an EMPIAR entry, for a binding whose one url "
                         f"is the entry's page ({ENTRY_FORM}); these urls are the files themselves, so remove the "
                         f"params: {urls}")
    label = table_path is not None if entry is not None else len(urls) == 2
    if label:
        scale, first, y_origin, z_origin, origins, id_column, radius, tomogram = _label_params(src.params)
    elif given := [key for key in LABEL_PARAMS if key in src.params]:
        raise ValueError(f"params {', '.join(given)} belong to a label, the points of a STAR table, and this binding "
                         "names no table, so the array is the MRC volume itself: remove them, or name the table ("
                         + ("params.table, its path in the entry" if entry is not None else
                            "a second url, or the entry's page as the one url with params.table and params.volume")
                         + ")")
    if entry is not None:
        root = _archive(io, urls[0], entry[1])
        if volume_path is None:
            raise ValueError(f"params.volume is required with the page of an EMPIAR entry: the path in the entry of "
                             f"the MRC volume (e.g. 'data/<folder>/<name>.mrc'; with params.table as well, the "
                             f"volume that table's points are marked in). {_holds(io, root)}")
        volume, fh, access = _entry_file(io, root, volume_path, "volume")
    else:
        heads = [(url, _head(io, url, 1024)) for url in urls]
        volumes = [url for url, h in heads if not _is_text(h)]
        if len(volumes) != 1:
            raise ValueError(f"{len(urls) - len(volumes)} of the {len(urls)} urls start as text; "
                             + ("exactly one must, the STAR table, and the other must be the MRC volume the points "
                                "are marked in: " if label else "the one url must be an MRC volume: ")
                             + ", ".join(f"{url} starts {h[:8]!r}" for url, h in heads))
        volume = volumes[0]
        fh, access = _opened(io, volume)
    try:
        header = _Header(fh.read(1024), volume)
    except ValueError:
        fh.close()
        if entry is not None:
            _unless_absent(io, root, str(volume_path), "volume")    # a folder's index answers for a folder's path
        raise
    if not label:
        return _Volume(fh, access, header, volume)
    fh.close()
    (nz, ny, nx), voxel = header.shape, header.voxel
    if entry is not None:
        table, th, _ = _entry_file(io, root, str(table_path), "table")
        with th:
            start, size = th.read(1024), th.seek(0, 2)
            if not _is_text(start) or size > TABLE_MAX:
                raise ValueError(f"params.table {table_path!r} is not a STAR table: {table} is {size} bytes and "
                                 f"starts {start[:16]!r}; a table is text (data_, loop_, _rln... column lines, one "
                                 "row per point). params.table is the table's path in the entry and params.volume "
                                 "the MRC volume's")
            th.seek(0)
            data = th.read()
    else:
        table = next(url for url in urls if url != volume)
        data = _head(io, table, TABLE_MAX + 1)
    try:
        points = _points(data, table, tomogram, origins, id_column)
    except ValueError:
        if entry is not None:
            _unless_absent(io, root, str(table_path), "table")
        raise
    # A whole number names a voxel of the table's own grid (every tool that writes these columns counts voxels,
    # from 0 or from 1); scaled to the volume's grid, a point goes to the voxel its position is nearest to.
    at = []
    for ident, k, line, px, py, pz in points:
        i, j, s = (math.floor((v - int(first)) * scale + 0.5) for v in (px, py, pz))
        at.append((ident, k, line, nz - 1 - s if z_origin == "last_section" else s,
                   ny - 1 - j if y_origin == "last_row" else j, i, (px, py, pz)))
    outside = [p for p in at if not (0 <= p[3] < nz and 0 <= p[4] < ny and 0 <= p[5] < nx)]
    if outside:
        _, k, line, _, _, _, (px, py, pz) = outside[0]
        spans = [_span([p[6][a] for p in at]) for a in range(3)]
        fits = min(n / max(max(p[6][a] for p in at) - int(first) + 0.5, 1e-9) for a, n in enumerate((nx, ny, nz)))
        raise ValueError(f"{table}: {len(outside)} of its {len(at)} points lie outside the {nx} x {ny} x {nz} voxels "
                         f"(x, y, z) of {volume} with scale {scale:g} and first_voxel {first}, the first row {k} on "
                         f"line {line}: X {px:g}, Y {py:g}, Z {pz:g}"
                         + (" (origins subtracted)" if origins == "subtract" else "")
                         + f". The table's X runs from {spans[0]}, Y from {spans[1]}, Z from {spans[2]}, so no scale "
                         f"above {fits:.4g} holds them all. Either the table is in voxels of another binning of "
                         "this volume (scale = the volume's voxels per table voxel: 0.25 for an unbinned table and "
                         "a bin 4 volume), or it is of another tomogram, or first_voxel is wrong")
    return _Points((nz, ny, nx), voxel, *(np.array([p[n] for p in at], np.int64) for n in (0, 3, 4, 5)), radius)
