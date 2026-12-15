"""Grey single-page TIFF files, one per z plane, chosen by glob (or listed one by one) from a zip or an HTTP
directory, as zyx; a file that has lost a run of its pixel bytes is read when the binding names it and the run.

Such a file is one of a series of uncompressed TIFFs written with the pixels first and the directory (IFD) after
them. Somewhere in its pixel data `lost` bytes are missing, and `foreign` bytes that are not the file's stand in
their place. Every byte after them lies `lost - foreign` bytes before its place, the directory with it, so the
header points past the directory ('suspicious number of tags' in tifffile), and the file, which kept its length,
ends with `lost - foreign` stray bytes. `params.damaged` names each such file with `at` (the offset of the first
foreign byte), `foreign` and `lost`. The file is then read as its bytes put back in place: what precedes `at` as
it lies, what follows the foreign bytes `lost - foreign` bytes later, and the pixels of the lost run as 0. No
pixel is made up, and no plane is dropped, so z stays the position in the list of files.

A file that is not named is read as an ordinary TIFF, and one whose directory is not where its header points
raises an error that names the file and says how far before that offset a directory lies.

`open_array` lists the files and reads the first file's header. `read` opens the files of the planes it is asked
for, by range where the host and the zip allow it, else staged whole (a deflated member).
"""
import struct
from io import RawIOBase
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-plane-glob-lost-run-i594"
LISTED = 12                 # file names an error lists
SEARCH = 1 << 16            # bytes before the offset a header names that are searched for a displaced directory
KEYS = ("at", "foreign", "lost")
UNPARSED = (tifffile.TiffFileError, struct.error, ValueError, IndexError, KeyError, OverflowError)


class _Damage(NamedTuple):
    """`lost` pixel bytes are missing at file offset `at`, where `foreign` bytes stand that are not the file's."""
    at: int
    foreign: int
    lost: int

    @property
    def shift(self) -> int:     # how far before its place every byte after the foreign ones lies
        return self.lost - self.foreign


class _Layout(NamedTuple):
    """What the one page of a file holds."""
    height: int
    width: int
    dtype: np.dtype                 # native byte order
    offset: int | None              # where the pixels start when they are stored raw in one run, rows in order

    def offer(self) -> str:
        return f"{self.dtype.name} {self.height}x{self.width} (height x width)"


class _InPlace(RawIOBase):
    """A damaged file with its bytes put back in place: [0, at) as they lie, `lost` zeros, then the bytes that
    follow the foreign ones. It has the file's length; the foreign bytes and the stray tail are not in it."""

    def __init__(self, fh: BinaryIO, size: int, damage: _Damage):
        super().__init__()
        self._fh, self._size, self._damage, self._pos = fh, size, damage, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        self._pos = max(0, pos + (0, self._pos, self._size)[whence])
        return self._pos

    def readinto(self, b: bytearray) -> int:
        at, _, lost = self._damage
        start, stop = self._pos, min(self._size, self._pos + len(b))
        if stop <= start:
            return 0
        out = bytearray(stop - start)                       # the lost run stays 0
        for lo, hi, shift in ((0, at, 0), (at + lost, self._size, self._damage.shift)):
            a, e = max(start, lo), min(stop, hi)
            if a < e:
                out[a - start:e - start] = _exact(self._fh, a - shift, e - a)
        memoryview(b).cast("B")[:len(out)] = out
        self._pos = stop
        return len(out)

    def close(self) -> None:
        if not self.closed:
            self._fh.close()
        super().close()


def _exact(fh: BinaryIO, offset: int, n: int) -> bytes:
    """Bytes [offset, offset + n) of the handle, fewer where it ends."""
    fh.seek(offset)
    data = b""
    while len(data) < n:
        more = fh.read(n - len(data))
        if not more:
            break
        data += more
    return data


def _name(url: str) -> str:
    """The file name of a plain or member url: what follows its last `/` (or the `::` of a top-level member)."""
    return url.rsplit("/", 1)[-1].rsplit("::", 1)[-1]


def _listed(urls: list[str]) -> str:
    names = [_name(u) for u in urls[:LISTED]]
    return ", ".join(names) + (f", ... ({len(urls)} in all)" if len(urls) > LISTED else "")


def _raw_offset(page: tifffile.TiffPage) -> int | None:
    """File offset of the pixel block when it is stored raw in one run, so that rows can be read by range."""
    if page.compression != 1 or page.predictor != 1 or page.fillorder != 1 or page.is_tiled:
        return None
    offsets, counts = page.dataoffsets, page.databytecounts         # strips, in row order
    size = page.imagelength * page.imagewidth * np.dtype(page.dtype).itemsize
    if not offsets or len(offsets) != len(counts) or sum(counts) != size:
        return None
    if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
        return None
    return int(offsets[0])


def _layout(tif: tifffile.TiffFile, url: str) -> _Layout:
    """The layout of a file that holds one grey plane; any other file raises with what tifffile reads in it."""
    page = tif.pages[0]
    several = tif.pages.is_multipage        # the first two IFDs at most: a long stack is not walked
    series = tif.series[0]
    h, w = page.imagelength, page.imagewidth
    if several or len(tif.series) != 1 or page.samplesperpixel != 1 or tuple(series.shape) != (h, w):
        raise ValueError(
            f"{url}: a TIFF of {'several pages' if several else '1 page'} and {len(tif.series)} series; tifffile "
            f"reads series 0 as axes {series.axes!r} {tuple(series.shape)} and page 0 as {page.axes!r} "
            f"{tuple(page.shape)}. {NAME} reads files that hold ONE grey plane each: one page of one sample per "
            "pixel. A stack or a colour image is read by another snippet")
    dtype = np.dtype(page.dtype).newbyteorder("=")
    if int(page.photometric) != 1 or dtype.kind not in "uif":
        raise ValueError(f"{url}: one page of {page.dtype}, photometric {page.photometric!r}; {NAME} reads grey "
                         "planes of whole or real numbers whose 0 is black (MINISBLACK), as stored")
    return _Layout(h, w, dtype, _raw_offset(page))


def _directory(fh: BinaryIO, size: int) -> tuple[int, int | None, int]:
    """(the offset the header of a classic TIFF gives its first directory, how many bytes before it the nearest
    directory lies, that directory's number of tags). A directory is told by its form: 1-100 tags in rising
    order, of known types, ImageWidth, ImageLength and StripOffsets among them. The distance is None when the
    SEARCH bytes before the offset hold none, and the offset is 0 for a file that is not a classic TIFF."""
    head = _exact(fh, 0, 8)
    order = {b"II": "<", b"MM": ">"}.get(head[:2])
    if order is None or len(head) < 8 or struct.unpack(f"{order}H", head[2:4])[0] != 42:
        return 0, None, 0
    named = struct.unpack(f"{order}I", head[4:8])[0]
    top = min(named, size)
    low = max(8, top - SEARCH)
    window = _exact(fh, low, min(size, top + 1206) - low)       # a directory of 100 tags at the offset itself
    for c in range(top - low, -1, -1):
        if c + 2 > len(window):
            continue
        n = struct.unpack_from(f"{order}H", window, c)[0]
        if not 1 <= n <= 100 or c + 2 + 12 * n + 4 > len(window):
            continue
        entries = [struct.unpack_from(f"{order}HH", window, c + 2 + 12 * i) for i in range(n)]
        tags = [t for t, _ in entries]
        if (all(a < b for a, b in zip(tags, tags[1:])) and all(1 <= kind <= 13 for _, kind in entries)
                and {256, 257, 273} <= set(tags)):
            return named, named - (low + c), n
    return named, None, 0


def _damaged(value: object, files: list[str]) -> dict[int, _Damage]:
    """params.damaged as {index of the file: its damage}; every key is the name of exactly one file."""
    if value is None:
        return {}
    form = ("params.damaged is {file name: {at: <offset of the first byte that is not the file's pixel data>, "
            "foreign: <number of such bytes>, lost: <number of pixel bytes missing there>}}")
    if not isinstance(value, dict) or not value:
        raise ValueError(f"{form}, got {value!r}")
    out: dict[int, _Damage] = {}
    for name, entry in value.items():
        hits = [k for k, url in enumerate(files) if _name(url) == name]
        if len(hits) != 1:
            raise ValueError(f"params.damaged names {name!r}, which is the name of {len(hits)} files of this "
                             f"array; the urls stand for {len(files)} files: {_listed(files)}")
        if not (isinstance(entry, dict) and set(entry) == set(KEYS)
                and all(isinstance(entry[key], int) and not isinstance(entry[key], bool) for key in KEYS)):
            raise ValueError(f"{form}; for {name!r} it has {entry!r}")
        damage = _Damage(*(entry[key] for key in KEYS))
        if not (damage.at >= 8 and damage.lost >= 1 and 0 <= damage.foreign <= damage.lost):
            raise ValueError(f"params.damaged[{name!r}] is {entry!r}: `at` lies after the 8-byte header, `lost` "
                             "is at least 1, and `foreign` is from 0 to `lost` (the file kept its length, so no "
                             "more bytes were put in than were lost)")
        out[hits[0]] = damage
    return out


class _Planes:
    axes = "zyx"                # also for one file
    # one file per z plane; the harness reads a plane of this access whole when it is small enough to hold, and a
    # larger one by region, which `read` serves from the rows of the region
    access = "plane"
    voxel_size_nm = None        # the resolution tags of such files are a print size (72 dpi), not a pixel size

    def __init__(self, io: IO, urls: list[str], damaged: dict[int, _Damage]):
        self._io, self._urls, self._damaged = io, urls, damaged
        # the last file read, kept open: (index, TIFF, layout, the handle under it)
        self._last: tuple[int, tifffile.TiffFile, _Layout, BinaryIO] | None = None
        self._first: _Layout | None = None
        first = self._file(0)[1]
        self._first = first
        self.shape = (len(urls), first.height, first.width)
        self.dtype = first.dtype

    def __del__(self) -> None:          # the harness never closes arrays; the last file's handle goes with it
        self._close()

    def _close(self) -> None:
        last, self._last = getattr(self, "_last", None), None
        if last is not None:
            try:
                last[1].close()
            finally:
                last[3].close()

    def _parse(self, k: int, fh: BinaryIO) -> tifffile.TiffFile:
        """The TIFF of file k: the handle as it is, or with the bytes of a damaged file put back in place. A
        directory that is not where it should be raises with the file and where one is."""
        url, damage = self._urls[k], self._damaged.get(k)
        size = fh.seek(0, 2)
        if damage is not None:
            head = _exact(fh, 0, 8)
            named = struct.unpack(">I" if head[:2] == b"MM" else "<I", head[4:8])[0] if len(head) == 8 else 0
            if damage.at + damage.lost > size or damage.at <= named < damage.at + damage.lost:
                raise ValueError(
                    f"{_name(url)}: params.damaged puts {damage.lost} lost bytes at offset {damage.at}, "
                    + (f"past the end of the file's {size} bytes" if damage.at + damage.lost > size else
                       f"over the directory that the file's header names at offset {named}")
                    + f"; the lost run lies inside the pixel data [{url}]")
        try:
            fh.seek(0)
            tif = tifffile.TiffFile(fh if damage is None else _InPlace(fh, size, damage))
            tif.pages[0]
            return tif
        except UNPARSED as e:
            named, before, tags = _directory(fh, size)
            why = f"{type(e).__name__}: {e}"
        # the harness cuts an error to 300 characters: the file's name and what to do come first, the url last
        name, detail = _name(url), f"[{url}: {why}; header offset {named}, {size} bytes]"
        if named == 0:
            raise ValueError(f"{name}: not a classic TIFF file ({why}); give urls that match the series' TIFF "
                             f"files only [{url}]")
        if damage is not None:
            found = ("no directory is found before the offset its header gives" if before is None else
                     f"its directory lies {before} bytes before the offset its header gives: lost - foreign must "
                     f"be {before}")
            raise ValueError(f"{name}: params.damaged has lost - foreign = {damage.shift}, but {found} {detail}")
        if before:
            raise ValueError(
                f"{name}: its TIFF directory lies {before} bytes before the offset its header gives, so {before} "
                f"pixel bytes are missing in front of it. Name the file in params.damaged with lost - foreign = "
                f"{before} (README, 'Finding the run') {detail}")
        raise ValueError(f"{name}: no readable TIFF directory at the offset its header gives"
                         + ("" if before == 0 else f" or in the {SEARCH} bytes before it")
                         + f"; not a file {NAME} reads {detail}")

    def _file(self, k: int) -> tuple[tifffile.TiffFile, _Layout]:
        """File k opened and checked against the first file; it stays open until another file is read."""
        if self._last is not None and self._last[0] == k:
            return self._last[1], self._last[2]
        self._close()
        url, damage = self._urls[k], self._damaged.get(k)
        try:
            fh = self._io.open(url)
        except NeedsFetch:          # a deflated zip member, or a server without Range: stage the whole file
            fh = open(self._io.fetch(url), "rb")
        try:
            tif = self._parse(k, fh)
        except BaseException:
            fh.close()
            raise
        try:
            try:
                layout = _layout(tif, url)
            except ValueError as e:
                if damage is None:
                    raise
                raise ValueError(f"{_name(url)}: with its bytes put back as params.damaged says "
                                 f"({damage._asdict()}), it is not a plane of this series: {e}") from None
            first = self._first
            if first is not None and (layout.height, layout.width, layout.dtype) != first[:3]:
                raise ValueError(f"{_name(url)} is {layout.offer()} and the first file is {first.offer()}: the "
                                 "files of one array must agree, since an array has one shape and dtype "
                                 f"[{url}; first file {self._urls[0]}]")
            if damage is not None:
                item = layout.dtype.itemsize
                end = None if layout.offset is None else layout.offset + layout.height * layout.width * item
                if end is None or not layout.offset <= damage.at <= damage.at + damage.lost <= end:
                    raise ValueError(
                        f"{_name(url)}: params.damaged puts {damage.lost} lost bytes at offset {damage.at}, and "
                        "the file's pixels are " + ("not stored raw in one run: a lost run of bytes can only be "
                                                "told apart from the pixels around it in uncompressed data"
                                                if end is None else
                                                f"the bytes {layout.offset} to {end - 1}: the lost run must lie "
                                                "inside them") + f" [{url}]")
        except BaseException:
            tif.close()
            fh.close()
            raise
        self._last = (k, tif, layout, fh)
        return tif, layout

    def _rows(self, k: int, y0: int, y1: int) -> np.ndarray:
        """Rows y0:y1 of file k, the pixels of a lost run as 0."""
        tif, layout = self._file(k)
        if layout.offset is None:           # compressed, tiled or scattered strips: tifffile decodes the page
            return np.asarray(tif.pages[0].asarray())[y0:y1].astype(layout.dtype, copy=False)
        stored = layout.dtype.newbyteorder(tif.byteorder)
        item, width = stored.itemsize, layout.width
        fh = tif.filehandle
        fh.seek(layout.offset + y0 * width * item)
        buf = fh.read((y1 - y0) * width * item)     # whole rows: the transport reads in blocks, columns save nothing
        if len(buf) != (y1 - y0) * width * item:
            raise ValueError(f"{self._urls[k]}: the file ends inside its pixel data")
        rows = np.frombuffer(buf, stored).reshape(y1 - y0, width).astype(layout.dtype)      # a copy, writable
        damage = self._damaged.get(k)
        if damage is not None:              # every pixel the lost run touches, also one it holds a single byte of
            p0 = (damage.at - layout.offset) // item
            p1 = -(-(damage.at + damage.lost - layout.offset) // item)
            flat = rows.reshape(-1)
            flat[max(p0 - y0 * width, 0):max(p1 - y0 * width, 0)] = 0
        return rows

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        zs, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.empty((len(zs), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1 = int(rows.min()), int(rows.max()) + 1
            for i, k in enumerate(zs.tolist()):
                out[i] = self._rows(k, y0, y1)[np.ix_(rows - y0, cols)]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


def open_array(src: Source, io: IO) -> Array:
    if not src.urls:
        raise ValueError("no urls: each url is a file or a glob, e.g. '<zip url>::*.tif'")
    files: list[str] = []
    for url in src.urls:
        files += io.expand(url)         # a glob's files sorted by name; one that matches nothing raises
    if len(set(files)) != len(files):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return _Planes(io, files, _damaged(src.params.get("damaged"), files))
