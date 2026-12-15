"""Single-page TIFF files named by a BioStudies JSON file list, the files of ONE byte size chosen from it, one
file per z plane. A colour file's samples are a `c` axis (`zcyx`), a file without samples gives `zyx`; values
are returned as stored.

The one url is the deposit's file list: a JSON array of `{"path": ..., "size": ..., "type": "file", ...}`.
`params.glob` keeps the entries whose `path` matches, `params.size` the entries of that byte size, and the
planes are the kept files in `path` order. It is written for a deposit whose images of different shapes lie
mixed in the same folders, where only the size (or each file's header) tells them apart: one binding entry per
size reads each kind as its own array, from one fetch of the list and no walk of the tree.

Every file is checked when it is opened: its size is the list's, it is one page of the first file's shape and
dtype, and its strips lie inside it. Rows are read from the strips that hold them (their own bytes of an
uncompressed strip). Every step that makes requests is tried again when it fails in transit (a timeout, a
dropped or cut connection, a proxy or gateway error, a 5xx or 429 answer), 8 times over more than three
minutes; a step that still fails raises an error that names its url.
"""
import json
import time
from collections import Counter
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-biostudies-filelist-size-i591"
FILES = "/Files/"                        # a BioStudies deposit's file folder: the list's paths are relative to it
WAITS = (2, 4, 8, 16, 32, 64, 64)        # seconds before each further try of a step that failed in transit
JPEG = (6, 7, 33007, 34892)              # compressions whose strips need the page's tables: decoded by tifffile
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
OFFERED = 12                             # sizes an error lists, the most frequent first
T = TypeVar("T")


class TransitFailure(RuntimeError):
    """A step that still failed in transit after its last try; the message names the url and the last error."""


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (timeouts, a connection dropped or
    cut inside a body, a proxy that answers 502 for the host), 5xx/429/408 answers, and the plain OSError `io`
    (and `_exact`) raise for a body of the wrong length. Told by class name: a snippet may not import the client."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    if "TransportError" in names or "ProxyError" in names:
        return True
    if "HTTPStatusError" in names:
        return isinstance(status, int) and (status >= 500 or status in (408, 429))
    return type(e) is OSError and e.errno is None       # not FileNotFoundError and the like: those are final


def _retry(step: Callable[[], T], url: str) -> T:
    """`step()`, tried again after each of WAITS while it fails in transit; any other error is raised at once.
    What still fails names `url`."""
    started = time.monotonic()
    for attempt in range(len(WAITS) + 1):
        try:
            return step()
        except Exception as e:      # BudgetExceeded, HostNotAllowed, a 404, ValueError: not transient
            if not _transient(e):
                raise
            if attempt == len(WAITS):
                raise TransitFailure(f"{url}: {type(e).__name__}: {e} (still failing on try {attempt + 1}, "
                                     f"{time.monotonic() - started:.0f} s after the first)") from e
        time.sleep(WAITS[attempt])
    raise AssertionError("unreachable")


def _exact(fh: BinaryIO, offset: int, n: int, url: str) -> bytes:
    """Bytes [offset, offset + n) of the handle, which lie inside its size; fewer is a failure in transit."""
    fh.seek(offset)
    parts, got = [], 0
    while got < n:
        more = fh.read(n - got)
        if not more:
            raise OSError(f"{url}: read gave {got} of the {n} bytes at offset {offset}")
        parts.append(more)
        got += len(more)
    return b"".join(parts)


def _quote(path: str) -> str:
    """`path` as the path of a url: every byte outside the unreserved set and `/` percent-encoded."""
    return "".join(chr(b) if b in UNRESERVED else f"%{b:02X}" for b in path.encode("utf-8"))


def _whole(io: IO, url: str) -> bytes:
    try:
        with io.open(url) as fh:
            return fh.read()
    except NeedsFetch:          # a host that gives no size or ignores Range: stage the whole file
        return io.fetch(url).read_bytes()


def _entries(io: IO, url: str) -> list[tuple[str, int]]:
    """(path, size) of every file the list names, in list order."""
    data = _retry(lambda: _whole(io, url), url)
    try:
        doc = json.loads(data)
    except ValueError as e:     # JSONDecodeError and UnicodeDecodeError
        raise ValueError(f"{url}: not a JSON file list: {len(data)} bytes that start with {data[:40]!r} "
                         f"({e})") from None
    if not isinstance(doc, list):
        keys = f" with keys {sorted(map(str, doc))[:20]}" if isinstance(doc, dict) else ""
        raise ValueError(f"{url}: the JSON is a {type(doc).__name__}{keys}; this snippet reads a BioStudies file "
                         'list, one JSON array of {"path": ..., "size": ..., "type": "file"} objects')
    out: list[tuple[str, int]] = []
    for i, e in enumerate(doc):
        if isinstance(e, dict) and e.get("type", "file") != "file":
            continue            # a directory entry: its files are not listed one by one, so none can be chosen
        path, size = (e.get("path"), e.get("size")) if isinstance(e, dict) else (None, None)
        if not isinstance(path, str) or not path or isinstance(size, bool) or not isinstance(size, int):
            raise ValueError(f"{url}: entry {i} of the list is {str(e)[:200]!r}; a file entry needs a string "
                             "`path` and an integer `size`")
        if path.startswith("/") or "\\" in path or any(part in ("", ".", "..") for part in path.split("/")):
            raise ValueError(f"{url}: entry {i} has the path {path[:200]!r}, which is not a plain relative path")
        out.append((path, size))
    if not out:
        raise ValueError(f"{url}: the list names no file ({len(doc)} entries)")
    if len({p for p, _ in out}) != len(out):
        twice = [p for p, n in Counter(p for p, _ in out).items() if n > 1]
        raise ValueError(f"{url}: the list names {len(twice)} path(s) twice, e.g. {twice[0]!r}")
    return out


def _offer(entries: list[tuple[str, int]]) -> str:
    """The byte sizes of `entries`, the most frequent first, each with its number of files and its first path."""
    sizes = Counter(s for _, s in entries)
    first: dict[int, str] = {}
    for p, s in sorted(entries):
        first.setdefault(s, p)
    shown = sorted(sizes.items(), key=lambda kv: (-kv[1], kv[0]))[:OFFERED]
    text = "; ".join(f"{s} ({n} file{'s' if n > 1 else ''}, first {first[s]})" for s, n in shown)
    more = f"; and {len(sizes) - len(shown)} more sizes" if len(sizes) > len(shown) else ""
    return f"{len(sizes)} size{'s' if len(sizes) > 1 else ''} in bytes: {text}{more}"


def _select(entries: list[tuple[str, int]], url: str, glob: str | None, size: int | None,
            count: int | None) -> list[tuple[str, int]]:
    """The entries the params keep, in path order."""
    kept = entries
    under = "the list's"
    if glob is not None:
        kept = [e for e in entries if fnmatchcase(e[0], glob)]
        under = f"under params.glob {glob!r} the list's"
        if not kept:
            some = ", ".join(p for p, _ in sorted(entries)[:3])
            raise ValueError(f"{url}: params.glob {glob!r} matches none of the list's {len(entries)} paths "
                             f"(the first: {some}); the glob is matched against the whole `path`, and `*` "
                             "crosses `/`")
    if size is None:
        if len({s for _, s in kept}) > 1:
            raise ValueError(f"params.size is needed: {under} {len(kept)} files are of {_offer(kept)}. One array "
                             "holds the files of one size; bind one entry per size")
    else:
        of_size = [e for e in kept if e[1] == size]
        if not of_size:
            raise ValueError(f"params.size {size} is the size of no file: {under} {len(kept)} files are of "
                             f"{_offer(kept)}")
        kept = of_size
    kept = sorted(kept)
    if count is not None and len(kept) != count:
        which = "" if size is None else f" of {size} bytes"
        raise ValueError(f"{url}: {under} files{which} are {len(kept)} ({kept[0][0]} ... {kept[-1][0]}), "
                         f"params.count says {count}")
    return kept


class _Planes:
    def __init__(self, io: IO, files: list[tuple[str, int]]):
        self._io, self._files = io, files             # (url, size the list gives)
        self._last: tuple[int, int, int, np.ndarray] | None = None   # (file, first row, end row, rows) last read
        self._page_shape: tuple[int, ...] = ()
        self._file_dtype = np.dtype("uint8")
        self._page_axes, self._page_shape, self._file_dtype, by_rows = _retry(self._probe, files[0][0])
        if self._page_axes == "YX":
            (self._ny, self._nx), self._ns = self._page_shape, 0
        elif self._page_axes == "YXS":
            self._ny, self._nx, self._ns = self._page_shape
        else:                                           # SYX: one plane per sample
            self._ns, self._ny, self._nx = self._page_shape
        plane = ((self._ns,) if self._ns else ()) + (self._ny, self._nx)
        self._plane_axes = ("c" if self._ns else "") + "yx"
        self._plane_shape: tuple[int, ...] = plane
        self.axes = ("z" if len(files) > 1 else "") + self._plane_axes
        self.shape: tuple[int, ...] = ((len(files),) if len(files) > 1 else ()) + plane
        self.dtype = self._file_dtype.newbyteorder("=")
        self.voxel_size_nm = None       # plain TIFF resolution tags describe print size, not pixels
        self.access = "chunk" if by_rows else "plane"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self._plane_axes)
        if "z" not in self.axes:
            return self._plane(0, idx)
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._files))[sel], idx)   # IndexError when out of range, like numpy
        planes = [self._plane(k, idx) for k in range(len(self._files))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, idx: tuple[int | slice, ...]) -> np.ndarray:
        """File k as (y, x) or (c, y, x), cut to `idx`; only the rows `idx` asks for are read."""
        y = idx[-2]
        ny = self._ny
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(rows) == 0:
            return np.empty(self._plane_shape, self.dtype)[idx]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        block = self._block(k, lo, hi)                  # (c,) rows lo..hi-1, x
        take = slice(rows.start - lo, rows.stop - lo) if rows.step == 1 else np.arange(
            rows.start, rows.stop, rows.step) - lo
        picked = block[..., take, :]
        rest = idx[:-2] + (slice(None) if isinstance(y, slice) else 0, idx[-1])
        return np.array(picked[rest], dtype=self.dtype)     # a copy, so no caller holds the block kept in _last

    def _block(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of file k as (rows, x) or (c, rows, x). The last block is kept: the planes of a c
        axis are asked for one by one."""
        last = self._last
        if last is not None and last[0] == k and last[1] <= lo and hi <= last[2]:
            return last[3][..., lo - last[1]:hi - last[1], :]
        first, end, block = _retry(lambda: self._file_rows(k, lo, hi), self._files[k][0])
        self._last = (k, first, end, block)
        return block[..., lo - first:hi - first, :]

    def _probe(self) -> tuple[str, tuple[int, ...], np.dtype, bool]:
        """(page axes, page shape, dtype, rows readable a few at a time) from the first file's header."""
        fh, tif, page = self._opened(0)
        try:
            strips = self._strips(page)
            by_rows = strips is not None and (strips[1] or strips[0] < page.imagelength)
            return page.axes, tuple(page.shape), np.dtype(page.dtype), by_rows
        finally:
            tif.close()
            fh.close()

    def _opened(self, k: int) -> tuple[BinaryIO, tifffile.TiffFile, tifffile.TiffPage]:
        """File k, open by range (staged whole where the host gives no size or ignores Range) and checked."""
        try:
            return self._open(k, True)
        except NeedsFetch:
            return self._open(k, False)

    def _open(self, k: int, ranged: bool) -> tuple[BinaryIO, tifffile.TiffFile, tifffile.TiffPage]:
        url, listed = self._files[k]
        fh: BinaryIO | None = None
        if ranged:
            try:
                fh = self._io.open(url)
            except NeedsFetch:
                pass
        if fh is None:
            fh = open(self._io.fetch(url), "rb")
        tif = None
        try:
            size = fh.seek(0, 2)
            fh.seek(0)
            if size != listed:
                raise ValueError(f"{url}: the file is {size} bytes, the file list says {listed}; the list chose "
                                 "it by that size, so it is not read as one of this array's files")
            head = _exact(fh, 0, min(size, 4), url)
            if head not in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
                raise ValueError(f"{url}: not a TIFF: {size} bytes that start with {head!r}")
            fh.seek(0)
            tif = tifffile.TiffFile(fh)
            return fh, tif, self._page(tif, k, size)
        except BaseException:
            try:
                if tif is not None:
                    tif.close()
            finally:
                fh.close()
            raise

    def _page(self, tif: tifffile.TiffFile, k: int, size: int) -> tifffile.TiffPage:
        """The file's one page, checked: its axes, its dtype, its strips inside the file, and (after the first
        file) the first file's shape and dtype."""
        url = self._files[k][0]
        if len(tif.pages) != 1:
            raise ValueError(f"{url}: a TIFF of {len(tif.pages)} pages; this snippet reads files that are each "
                             "one single-page image (tiff-zip-member reads a multi-page stack)")
        page = tif.pages[0]
        if page.axes not in ("YX", "YXS", "SYX"):
            raise ValueError(f"{url}: tifffile reads the page as axes {page.axes!r} {tuple(page.shape)}; this "
                             "snippet reads a grey page (YX) or one with samples (YXS, or SYX stored as planes)")
        if page.dtype is None:
            raise ValueError(f"{url}: tifffile has no dtype for {page.bitspersample}-bit samples of format "
                             f"{page.sampleformat}")
        ends = [(o + c, o, i) for i, (o, c) in enumerate(zip(page.dataoffsets, page.databytecounts))]
        end, offset, i = max(ends, default=(0, 0, 0))
        if end > size:
            raise ValueError(f"{url}: {'tile' if page.is_tiled else 'strip'} {i} of {len(ends)} is at offset "
                             f"{offset} and ends at byte {end}, beyond the file's {size} bytes")
        if k > 0 and (page.axes != self._page_axes or tuple(page.shape) != self._page_shape
                      or np.dtype(page.dtype) != self._file_dtype):
            first, n = self._files[0], len(self._files)
            raise ValueError(f"{url}: {page.dtype} {page.axes} {tuple(page.shape)} differs from the first file's "
                             f"{self._file_dtype} {self._page_axes} {self._page_shape} ({first[0]}), though both "
                             f"are {first[1]} bytes: the {n} files of this size are not of one kind, and one "
                             "array holds one kind. params.glob can keep the paths of one kind")
        return page

    @staticmethod
    def _strips(page: tifffile.TiffPage) -> tuple[int, bool] | None:
        """(rows per strip, stored raw) when the page is plain strips in row order, samples together, that can
        be read one by one; None for tiles, JPEG, samples stored as planes and anything unusual, which
        tifffile decodes as a whole page."""
        ny, nx = page.imagelength, page.imagewidth
        if page.is_tiled or page.compression in JPEG or page.axes == "SYX" or ny == 0 or nx == 0:
            return None
        rps = max(1, min(int(page.rowsperstrip), ny))
        offsets, counts = page.dataoffsets, page.databytecounts
        if len(offsets) != -(-ny // rps) or len(counts) != len(offsets) or not all(c > 0 for c in counts):
            return None
        row_bytes = nx * max(1, page.samplesperpixel) * np.dtype(page.dtype).itemsize
        raw = (page.compression == 1 and page.predictor == 1 and page.fillorder == 1
               and page.bitspersample == np.dtype(page.dtype).itemsize * 8
               and all(c == (min(ny, (i + 1) * rps) - i * rps) * row_bytes for i, c in enumerate(counts)))
        return rps, raw

    def _file_rows(self, k: int, lo: int, hi: int) -> tuple[int, int, np.ndarray]:
        """(first row, end row, those rows of file k as (rows, x) or (c, rows, x)), in the file's values and the
        native byte order: rows [lo, hi) where strips can be read one by one, else the whole page."""
        fh, tif, page = self._opened(k)
        try:
            strips = self._strips(page)
            if strips is None:
                lo, hi = 0, self._ny                    # nothing smaller than the page can be decoded
                block = np.asarray(page.asarray())
            else:
                block = self._rows(fh, tif, page, k, lo, hi, *strips)
        finally:
            tif.close()
            fh.close()
        if page.axes == "YXS":
            block = np.moveaxis(block, 2, 0)
        return lo, hi, np.ascontiguousarray(block, dtype=self.dtype)

    def _rows(self, fh: BinaryIO, tif: tifffile.TiffFile, page: tifffile.TiffPage, k: int, lo: int, hi: int,
              rps: int, raw: bool) -> np.ndarray:
        """Rows [lo, hi) of the page, as (rows, x) or (rows, x, s), from the strips that hold them: the rows'
        own bytes of a raw strip, the whole of a compressed one."""
        url = self._files[k][0]
        ny, nx = self._ny, self._nx
        row = (nx, self._ns) if self._ns else (nx,)
        values = nx * max(1, self._ns)                  # values in a row
        stored = np.dtype(page.dtype).newbyteorder(tif.byteorder)
        out = np.empty((hi - lo, *row), stored if raw else np.dtype(page.dtype))
        for i in range(lo // rps, (hi - 1) // rps + 1):
            top, bottom = i * rps, min(ny, (i + 1) * rps)
            a, b = max(lo, top), min(hi, bottom)
            offset, count = page.dataoffsets[i], page.databytecounts[i]
            if raw:
                offset, count = offset + (a - top) * values * stored.itemsize, (b - a) * values * stored.itemsize
            data = _exact(fh, offset, count, url)
            if raw:
                out[a - lo:b - lo] = np.frombuffer(data, stored).reshape(b - a, *row)
                continue
            segment = page.decode(data, i)[0]
            if segment is None or segment.size != (bottom - top) * values:
                raise ValueError(f"{url}: strip {i} decodes to {None if segment is None else segment.shape}, not "
                                 f"rows {top}-{bottom - 1} of {values} values each")
            out[a - lo:b - lo] = segment.reshape(bottom - top, *row)[a - top:b - top]
        return out


def _int(params: dict, key: str, least: int) -> int | None:
    value = params.get(key)
    if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < least):
        raise ValueError(f"params.{key} must be an integer of at least {least}, got {value!r}")
    return value


def _str(params: dict, key: str) -> str | None:
    value = params.get(key)
    if value is not None and (not isinstance(value, str) or not value):
        raise ValueError(f"params.{key} must be a non-empty string, got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    size, count = _int(src.params, "size", 0), _int(src.params, "count", 1)
    glob, base = _str(src.params, "glob"), _str(src.params, "base")
    if len(src.urls) != 1 or "::" in src.urls[0] or src.urls[0].endswith("/"):
        raise ValueError(f"{NAME} takes one url, the JSON file list of a deposit (no glob, no folder), got "
                         f"{list(src.urls)}")
    url = src.urls[0]
    if base is None:
        at = url.rfind(FILES)
        if at < 0:
            raise ValueError(f"params.base is needed: {url} has no {FILES!r} in it, so the folder the list's "
                             "paths are relative to cannot be told from the url; give that folder's url")
        base = url[:at + len(FILES)]
    kept = _select(_entries(io, url), url, glob, size, count)
    return _Planes(io, [(base.rstrip("/") + "/" + _quote(path), n) for path, n in kept])
