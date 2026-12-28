"""Single-page grey TIFF files, one per field, z plane and channel, chosen by glob over an HTTP directory index
(`<dir url>/::<glob>`), over a zip's members, or named one by one, as one montage array: the fields tiled side by
side in y and x, each with its own planes along z and its own channels along c.

A plate folder of a screen holds `002002-10-001003002.tif`: well 002002, field 10, plane 003, channel 002. `key`
is a regular expression that reads from each file name the tile (`(?P<tile>...)`, here well and field), the plane
(`(?P<z>...)`) and the channel (`(?P<c>...)`). The array has the axes of the groups the key has, in the order z,
c, y, x: `zcyx` (planes, channels, rows * h, columns * w). Tiles are in the order of their keys, runs of digits
compared as numbers (`002002-2` before `002002-10`), planes and channels likewise; tile k sits at row
k // columns, column k % columns. z is the depth of one field, never the fields end to end. Every tile must have
exactly one file of every plane and channel.

y and x are real inside a tile only: neighbouring tiles are different fields, and where they lie against each
other in the specimen is not known.

`open_array` lists the files and reads the first one's header. `read` opens only the files of the tiles, planes
and channels the region touches, a few at once, checks each against the first, and reads only the rows asked for
(by range where the page is stored uncompressed in strips, strip by strip where it is compressed). A request
that fails in transit is asked again.
"""
import re
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from math import isqrt
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, BudgetExceeded, HostNotAllowed, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-plane-files-field-montage-i1764"
GLOB_CHARS = "*?["
GROUPS = "zc"           # the groups a key may have beside tile, in the order of their axes
PARALLEL = 4            # files a read opens at once
SHOWN = 8               # names, keys or forms quoted in an error
OFFERED = 40            # folders or suffixes an error lists before it cuts the list
WAITS = (2, 10, 30, 60, 120)    # seconds before a request that failed in transit is asked again
TRANSPORT = ("httpx", "httpcore", "h11", "h2", "anyio", "ssl")     # modules whose errors are a failed request
HOW = ("a regular expression searched in each file's name (no folders), with a group (?P<tile>...) for what names "
       "one field of view and groups (?P<z>...) for its plane and (?P<c>...) for its channel where the names have "
       r"them, e.g. '(?P<tile>\d{6}-\d+)-001(?P<z>\d{3})(?P<c>\d{3})\.tif$' for 002002-10-001003002.tif")
S = TypeVar("S")
T = TypeVar("T")

_Layout = tuple[tuple[int, int], np.dtype]      # (height, width), dtype in native byte order
_Cell = tuple[str, str]                         # (plane key, channel key); '' where the key has no such group


def _natural(key: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (field 2 before field 10), ties by the text itself."""
    return [(0, int(p), "") if p[0] in "0123456789" else (1, 0, p) for p in re.split(r"([0-9]+)", key) if p], key


def _some(items: list[str]) -> str:
    return ", ".join(map(repr, items[:SHOWN])) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _name(url: str) -> str:
    """The file name of a url or of a zip member, without folders."""
    return url.rpartition("::")[2].rpartition("/")[2]


def _named(urls: list[str]) -> str:
    """What the chosen files are called, for an error: each run of digits written N, with how many files have
    that form and the first and last of them."""
    forms: dict[str, list[str]] = {}
    for u in urls:
        forms.setdefault(re.sub(r"[0-9]+", "N", _name(u)), []).append(_name(u))
    said = [f"{form!r} ({len(found)} files, {found[0]!r}" + (f" ... {found[-1]!r})" if len(found) > 1 else ")")
            for form, found in sorted(forms.items(), key=lambda kv: -len(kv[1]))]
    return (f"The {len(urls)} files are named " + "; ".join(said[:SHOWN])
            + (f"; ... ({len(said)} forms in all)" if len(said) > SHOWN else ""))


def _transit(e: BaseException) -> bool:
    """Whether `e` is a request that failed on the way (a dropped connection, a 5xx, a body cut short) and not an
    answer: a limit of the job, a file that is not there, a file that is not what the snippet reads."""
    if isinstance(e, (BudgetExceeded, HostNotAllowed, NeedsFetch, FileNotFoundError, PermissionError)):
        return False
    status = getattr(getattr(e, "response", None), "status_code", None)
    if isinstance(status, int):
        return status >= 500 or status in (408, 429)
    return isinstance(e, (OSError, EOFError)) or type(e).__module__.split(".")[0] in TRANSPORT


def _patient(work: Callable[[], T]) -> T:
    """`work`, asked again after each of WAITS when it fails in transit: what io already holds is kept, so a new
    try asks only for what is missing. The last failure is raised as it is."""
    for wait in WAITS:
        try:
            return work()
        except Exception as e:
            if not _transit(e):
                raise
            time.sleep(wait)
    return work()


def _together(work: Callable[[S], T], items: list[S]) -> list[T]:
    """`work` on each item, several at once when there are several; the results in the items' order."""
    if len(items) < 2:
        return [work(item) for item in items]
    with ThreadPoolExecutor(PARALLEL) as pool:
        return list(pool.map(work, items))


def _tiff(io: IO, url: str) -> tuple[tifffile.TiffFile, BinaryIO | None]:
    """The TIFF at `url` and the handle to close with it: read by range, staged whole where ranges won't do (a
    deflated zip member, a server without Range)."""
    fh: BinaryIO | None = None
    try:
        try:
            fh = io.open(url)
            return tifffile.TiffFile(fh), fh
        except NeedsFetch:
            if fh is not None:
                fh.close()
            fh = None
            return tifffile.TiffFile(BytesIO(io.fetch(url).read_bytes())), None
    except tifffile.TiffFileError as e:
        if fh is not None:
            fh.close()
        raise ValueError(f"{url}: not a TIFF ({e}); {NAME} reads TIFF files only, so the urls must match nothing "
                         "else (end the glob with the files' suffix)") from e
    except BaseException:
        if fh is not None:
            fh.close()
        raise


def _layout(tif: tifffile.TiffFile, url: str) -> _Layout:
    """((height, width), dtype in native byte order) of a file that is one grey page; any other TIFF raises,
    saying what it is."""
    pages = len(tif.pages)
    page = tif.pages[0]
    if pages != 1 or page.samplesperpixel != 1 or len(page.shape) != 2 or page.dtype is None:
        raise ValueError(f"{url}: {pages} page(s), the first {page.axes} {tuple(page.shape)} with "
                         f"{page.samplesperpixel} sample(s) per pixel; {NAME} reads files of one grey page (one "
                         "plane of one channel of one field). A file that holds a whole stack is tiled by "
                         "tiff-stack-glob-montage-i908")
    return (int(page.imagelength), int(page.imagewidth)), np.dtype(page.dtype).newbyteorder("=")


def _rows(fh: BinaryIO, page: tifffile.TiffPage, y0: int, y1: int) -> np.ndarray:
    """Rows y0 to y1 of a grey page, every column: from the strips that hold them. An uncompressed strip is read by
    range, the rows asked for alone; a compressed one is read and decoded whole; a tiled page is decoded whole."""
    h, w = int(page.imagelength), int(page.imagewidth)
    dtype = np.dtype(page.dtype)
    if page.is_tiled or len(page.dataoffsets) != -(-h // int(page.rowsperstrip)):
        return np.asarray(page.asarray()).reshape(h, w)[y0:y1]
    rps = int(page.rowsperstrip)
    plain = (page.compression == 1 and page.predictor == 1 and page.fillorder == 1
             and page.bitspersample == dtype.itemsize * 8)
    stored = dtype.newbyteorder(page.parent.byteorder)
    out = np.empty((y1 - y0, w), dtype.newbyteorder("="))
    for s in range(y0 // rps, (y1 - 1) // rps + 1):
        a, b = max(y0, s * rps), min(y1, (s + 1) * rps, h)
        if plain:
            fh.seek(page.dataoffsets[s] + (a - s * rps) * w * dtype.itemsize)
            data = fh.read((b - a) * w * dtype.itemsize)
            if len(data) != (b - a) * w * dtype.itemsize:
                raise EOFError(f"rows {a} to {b} of a page end before their {(b - a) * w * dtype.itemsize} bytes")
            out[a - y0:b - y0] = np.frombuffer(data, stored).reshape(b - a, w)
        else:
            fh.seek(page.dataoffsets[s])
            strip = page.decode(fh.read(page.databytecounts[s]), s)[0]
            out[a - y0:b - y0] = np.asarray(strip).reshape(-1, w)[a - s * rps:b - s * rps]
    return out


class _Montage:
    def __init__(self, io: IO, tiles: list[tuple[str, dict[_Cell, str]]], planes: list[str], channels: list[str],
                 axes: str, columns: int | None):
        self._io, self._tiles, self._planes, self._channels = io, tiles, planes, channels
        self._first = tiles[0][1][(planes[0], channels[0])]
        self._tile, self.dtype = _patient(lambda: self._file(self._first, None))[0]   # every file must match it
        n = len(tiles)
        self._cols = min(columns, n) if columns else _columns(n)
        self._nrows = -(-n // self._cols)
        h, w = self._tile
        self.axes = axes
        self._size = {"z": len(planes), "c": len(channels), "y": self._nrows * h, "x": self._cols * w}
        self.shape = tuple(self._size[a] for a in axes)
        self.voxel_size_nm = None       # not read from the files: see the README
        self.access = "chunk"           # a region costs the rows it spans of the files under it

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region names {sorted(set(region) - set(self.axes))}, but the axes are {self.axes!r}")
        h, w = self._tile
        sel = {a: region.get(a, slice(None)) if a in self.axes else 0 for a in "zcyx"}
        # each axis as the indices it picks, in the order asked for (an int out of range raises, as numpy does)
        picked = {a: np.arange(self._size[a])[s] if isinstance(s, slice) else np.array([range(self._size[a])[s]])
                  for a, s in sel.items()}
        drop = tuple(0 if not isinstance(sel[a], slice) else slice(None) for a in "zcyx")
        if any(len(p) == 0 for p in picked.values()):
            return np.empty(tuple(len(picked[a]) for a in "zcyx"), self.dtype)[drop]
        zs, cs = sorted({int(z) for z in picked["z"]}), sorted({int(c) for c in picked["c"]})
        y0, y1 = int(picked["y"].min()), int(picked["y"].max()) + 1     # the bounding box of the region: the rows
        x0, x1 = int(picked["x"].min()), int(picked["x"].max()) + 1     # read, and the tiles they are read from
        block = np.zeros((len(zs), len(cs), y1 - y0, x1 - x0), self.dtype)     # tiles after the last stay 0
        jobs = []       # (url, the tile's rows a to b, where they go in the block)
        for r in range(y0 // h, (y1 - 1) // h + 1):
            for col in range(x0 // w, (x1 - 1) // w + 1):
                if r * self._cols + col >= len(self._tiles):
                    continue
                files = self._tiles[r * self._cols + col][1]
                a, b = max(y0, r * h) - r * h, min(y1, (r + 1) * h) - r * h
                p, q = max(x0, col * w) - col * w, min(x1, (col + 1) * w) - col * w
                for i, z in enumerate(zs):
                    for j, c in enumerate(cs):
                        jobs.append((files[(self._planes[z], self._channels[c])], a, b,
                                     (i, j, slice(r * h + a - y0, r * h + b - y0),
                                      slice(col * w + p - x0, col * w + q - x0)), slice(p, q)))
        done = _together(lambda job: _patient(lambda: self._file(job[0], (job[1], job[2]))[1]), jobs)
        for job, rows in zip(jobs, done):
            block[job[3]] = rows[:, job[4]]
        out = block[np.ix_([zs.index(int(z)) for z in picked["z"]], [cs.index(int(c)) for c in picked["c"]],
                           picked["y"] - y0, picked["x"] - x0)]
        return out[drop]

    def _file(self, url: str, rows: tuple[int, int] | None) -> tuple[_Layout, np.ndarray | None]:
        """The layout of the file at `url` and its rows a to b as (b - a, w); no rows for None. Every file but
        the first is checked against the first before any of it is read."""
        tif, fh = _tiff(self._io, url)
        try:
            got = _layout(tif, url)
            if url != self._first and got != (self._tile, self.dtype):
                raise ValueError(f"{url}: one page of {got[0]} {got[1]} differs from the first file's {self._tile} "
                                 f"{self.dtype} ({self._first}). All files of one array agree in height, width and "
                                 "dtype: bind the files of another kind as their own array, with a glob that "
                                 "matches them alone")
            if rows is None:
                return got, None
            page = tif.pages[0]
            data = _rows(tif.filehandle, page, *rows)
            return got, data.astype(got[1], copy=False)
        finally:
            tif.close()
            if fh is not None:
                fh.close()


def _columns(n: int) -> int:
    """Tiles per row for n tiles when the binding names none: the smallest number from ceil(sqrt(n)) to twice
    that which divides n, so that no tile is fill (24 for 576 fields, 25 for 575); ceil(sqrt(n)), the smallest
    square that holds them, when none does."""
    side = isqrt(n - 1) + 1
    return next((c for c in range(side, 2 * side + 1) if n % c == 0), side)


def _split(url: str) -> tuple[str, str | None]:
    """(container or file url, the member or glob after `::`; None for a plain url)."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _offered(io: IO, container: str) -> str:
    """What a directory index or a zip holds, for an error that asks for another url: its subfolders, and its
    files counted by suffix with the first and last name of each kind."""
    names = io.list(container)
    folders = sorted(n for n in names if n.endswith("/"))
    kinds: dict[str, list[str]] = {}
    for n in sorted(n for n in names if not n.endswith("/")):
        folder, _, base = n.rpartition("/")         # a zip's members carry their folders; an index has none
        suffix = "." + base.rpartition(".")[2].lower() if "." in base.lstrip(".") else "no suffix"
        kinds.setdefault(f"{folder}/ {suffix}" if folder else suffix, []).append(n)
    files = [f"{len(found)} {kind} ({found[0]}" + (f" ... {found[-1]})" if len(found) > 1 else ")")
             for kind, found in sorted(kinds.items())]
    parts = ([f"folders {', '.join(folders[:OFFERED])}" + (f", ... ({len(folders)} in all)"
                                                           if len(folders) > OFFERED else "")] if folders else [])
    parts += files[:OFFERED] + ([f"... ({len(files)} kinds of file in all)"] if len(files) > OFFERED else [])
    return "; ".join(parts) or "nothing"


def _files(src: Source, io: IO) -> list[str]:
    """The urls of the files: each glob url as its matches, the urls in binding order."""
    if not src.urls:
        raise ValueError(f"{NAME} needs at least one url: a file, or '<dir url>/::<glob>' for the files of a folder")
    files: list[str] = []
    for url in src.urls:
        container, member = _split(url)
        if member is None and url.endswith("/"):
            raise ValueError(f"{url} is a folder: name its files with a glob over their names, '{url}::<glob>' (e.g. "
                             f"'{url}::*.tif'). It holds: {_patient(lambda: _offered(io, url))}")
        if member is not None and any(ch in member for ch in GLOB_CHARS):
            try:
                files += _patient(lambda: io.expand(url))
            except ValueError as e:     # io.expand's "no member ... matches": say what there is to match
                raise ValueError(f"{e}. {container} holds: {_patient(lambda: _offered(io, container))}") from e
        else:
            files.append(url)
    if len(set(files)) != len(files):
        twice = sorted(u for u in set(files) if files.count(u) > 1)
        raise ValueError(f"the urls (after glob expansion) name {len(twice)} file(s) twice, e.g. {twice[0]}; "
                         "every file is one plane of one channel of one tile")
    return files


def _key(src: Source, urls: list[str]) -> re.Pattern:
    value = src.params.get("key")
    if not isinstance(value, str) or not value:
        raise ValueError(f"params.key is required: {HOW}. {_named(urls)}")
    try:
        key = re.compile(value)
    except re.error as e:
        raise ValueError(f"params.key {value!r} is not a regular expression: {e}. It is {HOW}") from None
    if "tile" not in key.groupindex or set(key.groupindex) - {"tile", *GROUPS}:
        raise ValueError(f"params.key {value!r} has the named groups {sorted(key.groupindex)}; it needs a group "
                         f"named tile and may have z and c, no others. It is {HOW}. {_named(urls)}")
    return key


def _grid(urls: list[str], key: re.Pattern) -> tuple[list[tuple[str, dict[_Cell, str]]], list[str], list[str]]:
    """(the tiles in order, each with {(plane key, channel key): url}; the plane keys in order; the channel
    keys in order). A file without a key, two files of one tile, plane and channel, and a tile that lacks a
    plane or channel raise, naming the files."""
    tiles: dict[str, dict[_Cell, str]] = {}
    for url in urls:
        m = key.search(_name(url))
        got = {g: m.group(g) for g in ("tile", *GROUPS) if g in key.groupindex} if m else {}
        if m is None or not all(got.values()):
            raise ValueError(f"params.key {key.pattern!r} reads no key from {_name(url)!r}, which the urls name. "
                             f"Narrow the urls' glob to the files of this array, or widen the expression. "
                             f"{_named(urls)}")
        cell = (got.get("z", ""), got.get("c", ""))
        other = tiles.setdefault(got["tile"], {}).setdefault(cell, url)
        if other != url:
            raise ValueError(f"params.key {key.pattern!r} reads tile {got['tile']!r}, plane {cell[0]!r}, channel "
                             f"{cell[1]!r} from both {other!r} and {url!r}; a tile, plane and channel is one file. "
                             f"Give the part of the name that tells them apart a group. {_named(urls)}")
    planes = sorted({z for cells in tiles.values() for z, _ in cells}, key=_natural)
    channels = sorted({c for cells in tiles.values() for _, c in cells}, key=_natural)
    order = sorted(tiles, key=_natural)
    short = [(t, [(z, c) for z in planes for c in channels if (z, c) not in tiles[t]]) for t in order]
    short = [(t, missing) for t, missing in short if missing]
    if short:
        said = [f"tile {t!r} has no file of " + ", ".join(f"plane {z!r} channel {c!r}" for z, c in missing[:4])
                + (f" and {len(missing) - 4} more" if len(missing) > 4 else "")
                + f" (it has {len(tiles[t])} files, e.g. {_name(next(iter(tiles[t].values())))!r})"
                for t, missing in short[:SHOWN]]
        raise ValueError(f"{len(short)} of the {len(order)} tiles lack a plane or channel of the {len(planes)} "
                         f"planes ({_some(planes)}) x {len(channels)} channels ({_some(channels)}) the files name: "
                         + "; ".join(said) + (f"; ... ({len(short)} tiles)" if len(short) > SHOWN else "")
                         + ". Every tile has one file of every plane and channel: narrow the urls' glob to the "
                         "tiles, planes or channels that are complete")
    return [(t, tiles[t]) for t in order], planes, channels


def open_array(src: Source, io: IO) -> Array:
    columns = src.params.get("columns")
    if columns is not None and (isinstance(columns, bool) or not isinstance(columns, int) or columns < 1):
        raise ValueError(f"params.columns must be a whole number of tiles per row, 1 or more, got {columns!r}")
    urls = _files(src, io)
    key = _key(src, urls)
    tiles, planes, channels = _grid(urls, key)
    axes = "".join(g for g in GROUPS if g in key.groupindex) + "yx"
    return _Montage(io, tiles, planes, channels, axes, columns)
