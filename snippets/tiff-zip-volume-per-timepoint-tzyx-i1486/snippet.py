"""A time-lapse of volumes kept as one multi-page TIFF per time point, the members of a zip (or plain files),
presented whole as one `tzyx` array in the files' own type: frame t is the file whose name carries the number of
time point t, plane z its z-th page.

Written for the Cell Tracking Challenge layout of `Fluo-C3DL-MDA231` (`01/t000.tif` .. `01/t011.tif`) and its
ISBI 2025 full annotations (`S01_FA_MV/mv_fa000.tif` .., `S02_FA_A1/man_seg_full000.tif` ..): 12 time points a
series, each file 30 pages of 512 x 512 uint16.

Which file is which frame comes from the names alone:

- the frame number is the last run of digits of the file name before its extension, compared as a number
  (`t007.tif` 7, `man_seg_full011.tif` 11);
- the rest of the name, folders included, is the series (`.../01/t#.tif`), and the files of an array are of one
  series;
- the numbers must be `first`, `first + 1`, .. without a gap and once each (`first` is 0 unless `params.first`
  says otherwise), and frame i is the file numbered `first + i`. Neither the order of the members in the zip nor
  the order of the urls is used.

Each file is one volume of grey pages: tifffile's first series, with the axes of length 1 dropped, is (pages,
height, width) and the pages are z (a file per time point holds no time of its own). Two kinds were read: a
plain multi-page TIFF of LZW strips (tifffile axes IYX) and tifffile's "shaped" TIFF of one uncompressed strip a
page (description `{"shape": [30, 512, 512]}`, axes QYX).

Opening reads the listing and the first frame's file. A read takes one frame's file (a deflated zip member is
fetched whole, any other file is read by range) and decodes, of the pages under its box, the strips that hold
the box's rows; of an uncompressed strip it reads the rows alone.
"""
import operator
import re
import threading
from io import RawIOBase
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-volume-per-timepoint-tzyx-i1486"
TIFF_ENDS = (".tif", ".tiff")
LAST_NUMBER = re.compile(r"\d+(?=\D*$)")
DIGITS = re.compile(r"(\d+)")
SHOWN = 8                       # names or runs of numbers an error writes out before it counts the rest
LISTED = 40                     # series an error lists
JPEG = (6, 7, 33007, 34892)     # compressions whose strips are not decoded from their own bytes alone
UNIT_NM = {2: 25.4e6, 3: 1e7, 4: 1e6, 5: 1e3}       # TIFF ResolutionUnit: inch, centimetre, millimetre, micrometre
PAGES = "ZQI"                   # tifffile's letters for an axis that counts pages and names no time or channel
NAMES = ("a frame's number is the last run of digits of its file name before the extension, compared as a "
         "number, and the rest of the name with its folders is the series")


class _Layout(NamedTuple):
    """What one file holds: `z` grey pages of `h` x `w`."""
    z: int
    h: int
    w: int
    dtype: str              # the name of a native numpy type: uint16

    def __str__(self) -> str:
        return f"{self.z} pages of {self.h}x{self.w} (height x width) {self.dtype}"


# -- the files of the array, and which frame each is


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """What a file is called: the member's name in its zip, a plain file's url without its query."""
    return _split(url)[1] or url.partition("?")[0].partition("#")[0]


def _place(name: str) -> tuple[str, int] | None:
    """(series, frame number) of a file name with its folders: the last run of digits before the extension is the
    number, and the name with `#` in its place is the series. None for a name without such a number."""
    folder, slash, base = name.rpartition("/")
    stem, dot, ext = base.rpartition(".")
    if not stem:                                    # no extension, or a name that starts with its only dot
        stem, dot, ext = base, "", ""
    m = LAST_NUMBER.search(stem)
    if m is None:
        return None
    return f"{folder}{slash}{stem[:m.start()]}#{stem[m.end():]}{dot}{ext}", int(m.group())


def _natural(text: str) -> list[str | int]:
    """A sort key that compares the numbers in a name as numbers (`02` before `10`), the text between as text."""
    return [int(part) if i % 2 else part for i, part in enumerate(DIGITS.split(text))]      # odd: the digits


def _some(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _runs(numbers: list[int]) -> str:
    """Sorted numbers as runs: 0..8, 10, 12..14."""
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return _some([str(a) if a == b else f"{a}..{b}" for a, b in runs])


def _offers(names: list[str]) -> str:
    """What a set of file names offers: the series its TIFF names form, each with its number of files and their
    frame numbers, and how many files are of no series. Series of one folder whose names differ only in other
    numbers (`man_seg_000_#.tif`, `man_seg_001_#.tif`: files named by two numbers) are counted on one line."""
    series: dict[str, list[int]] = {}
    other = 0
    for name in names:
        place = _place(name) if name.lower().endswith(TIFF_ENDS) else None
        if place is None:
            other += not name.endswith("/")
            continue
        series.setdefault(place[0], []).append(place[1])
    alike: dict[str, list[str]] = {}        # folder + the file name with every number written #
    for s in sorted(series, key=_natural):
        folder, slash, base = s.rpartition("/")
        alike.setdefault(f"{folder}{slash}{DIGITS.sub('#', base)}", []).append(s)
    listed = []
    for pattern, group in alike.items():
        s, counts = group[0], sorted(len(series[g]) for g in group)
        files = f"{len(series[s])} file{'s' if len(series[s]) > 1 else ''}, numbers {_runs(sorted(series[s]))}"
        if len(group) == 1:
            listed.append(f"'{s}': {files}")
        else:
            listed.append(f"'{pattern}': {len(group)} series of {counts[0]} to {counts[-1]} files, the first "
                          f"'{s}' ({files})")
    return ((_some(listed, LISTED) if listed else "no .tif or .tiff file with a number in its name")
            + (f"; {other} other files" if other else ""))


def _expand(url: str, io: IO) -> list[str]:
    """The files a url stands for (`io.expand`); a zip glob that matches nothing says what the zip holds."""
    try:
        return io.expand(url)
    except ValueError as e:
        container, member = _split(url)
        if member is None or container.endswith("/"):
            raise
        raise ValueError(f"{e}. The zip holds these series (# is the frame number; one array is one series, "
                         f"e.g. '<zip url>::<folder>/t*.tif'): {_offers(io.list(container))}") from e


def _frames(urls: list[str], first: int) -> list[str]:
    """The urls in the order of their frames: the file numbered `first`, then `first + 1`, and so on. Raises
    unless the names give one series whose numbers are that run, once each."""
    names = {url: _name(url) for url in urls}
    others = [names[u] for u in urls if not names[u].lower().endswith(TIFF_ENDS)]
    if others:
        raise ValueError(f"{len(others)} of the {len(urls)} files are not .tif or .tiff: {_some(others)}. {NAME} "
                         "reads one TIFF volume per time point; a glob that ends in .tif leaves the others out")
    places = {url: _place(names[url]) for url in urls}
    unnumbered = [names[u] for u in urls if places[u] is None]
    if unnumbered:
        raise ValueError(f"{len(unnumbered)} of the {len(urls)} files have no number in their name: "
                         f"{_some(unnumbered)}. {NAMES[0].upper()}{NAMES[1:]}; without a number a file has no "
                         "place in the series, and this snippet takes the order from nothing else")
    series = sorted({places[u][0] for u in urls}, key=_natural)
    if len(series) > 1:
        raise ValueError(f"the {len(urls)} files are of {len(series)} series, and an array is one series ({NAMES}; "
                         f"a glob's * crosses '/'): {_offers(list(names.values()))}. Bind one array per series, "
                         f"with a glob that names its folder and the text before the number, e.g. "
                         f"'{series[0].replace('#', '*')}'")
    by_number: dict[int, str] = {}
    for url in urls:
        number = places[url][1]
        if number in by_number:
            raise ValueError(f"{names[url]!r} and {names[by_number[number]]!r} are both frame {number} of the "
                             f"series {series[0]!r} (the same number, written differently): the names do not "
                             "give one file per time point")
        by_number[number] = url
    numbers = sorted(by_number)
    if numbers != list(range(first, first + len(numbers))):
        lacking = sorted(set(range(min(first, numbers[0]), numbers[-1] + 1)) - set(numbers))
        why = (f"it lacks {_runs(lacking)}" if lacking else f"it does not start at {first}")
        hint = ("" if lacking and numbers[0] == first else
                f" If the series counts its time points from {numbers[0]} (the record's documents say which "
                f"number the first time point has), set params.first: {numbers[0]} here and in every array "
                "paired with this one, so that frame i is the same time point in each.")
        raise ValueError(f"the series {series[0]!r} has {len(numbers)} files with the frame numbers "
                         f"{_runs(numbers)}, which is not the run {first}..{first + len(numbers) - 1} that "
                         f"params.first {first} asks for: {why}. Frame i of the array is the file numbered "
                         f"first + i, and no frame is moved up to fill a gap.{hint}")
    return [by_number[n] for n in numbers]


# -- one file


class _Ranged(RawIOBase):
    """The handle `io.open` gave, as tifffile reads it. tifffile logs some errors that a read raises while it
    parses a page and goes on without the page's tags, so the first error is kept in `failed` for the caller."""

    def __init__(self, fh: BinaryIO) -> None:
        self._fh = fh
        self.failed: Exception | None = None

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._fh.tell()

    def seek(self, pos: int, whence: int = 0) -> int:
        return self._fh.seek(pos, whence)

    def read(self, n: int | None = -1) -> bytes:
        try:
            return self._fh.read(-1 if n is None else n)
        except Exception as e:
            if self.failed is None:
                self.failed = e
            raise

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b: bytearray | memoryview) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)

    def close(self) -> None:
        try:
            self._fh.close()
        finally:
            super().close()


class _Opened:
    """One frame's file, open: by range where it can be read so, else staged whole (a deflated zip member, a
    host that does not serve ranges)."""

    def __init__(self, io: IO, k: int, url: str) -> None:
        self.k, self.url, self.name = k, url, _name(url)
        self.fh: _Ranged | None = None
        try:
            self.tif = self._by_range(io)
        except NeedsFetch:      # the file cannot be read in part
            self.fh = None
            try:
                self.tif = tifffile.TiffFile(io.fetch(url))
            except tifffile.TiffFileError as e:
                raise self._not_tiff(e) from None

    def _by_range(self, io: IO) -> tifffile.TiffFile:
        self.fh = fh = _Ranged(io.open(self.url))       # NeedsFetch for a deflated member
        try:
            tif = tifffile.TiffFile(fh)
        except BaseException as e:
            fh.close()
            if fh.failed is not None and fh.failed is not e:
                raise fh.failed from None               # what the read raised, not what tifffile made of it
            if isinstance(e, tifffile.TiffFileError):
                raise self._not_tiff(e) from None
            raise
        if fh.failed is not None:
            tif.close()
            fh.close()
            raise fh.failed
        return tif

    def _not_tiff(self, e: Exception) -> ValueError:
        return ValueError(f"{self.where()} is not a TIFF file ({e}); {NAME} reads a series whose frames are "
                          "TIFF volumes")

    def where(self) -> str:
        return f"{self.name} (frame {self.k})"

    def check(self) -> None:
        """Raise what a read by range raised inside tifffile, which may have gone on without it."""
        if self.fh is not None and self.fh.failed is not None:
            failed, self.fh.failed = self.fh.failed, None
            raise failed

    def bytes(self, offset: int, count: int, what: str) -> bytes:
        fh = self.tif.filehandle
        fh.seek(offset)
        data = fh.read(count)
        if len(data) != count:
            raise OSError(f"{self.where()}: {what} ends after {len(data)} of its {count} bytes")
        return data

    def close(self) -> None:
        try:
            self.tif.close()
        finally:
            if self.fh is not None:
                self.fh.close()


def _layout(o: _Opened) -> _Layout:
    """What the file of a frame holds, from tifffile's first series; a file that is not one volume of grey pages
    raises, saying what it is."""
    page = o.tif.pages[0] if len(o.tif.pages) else None
    series = list(o.tif.series) if page is not None else []
    o.check()
    if page is None or not series:
        raise ValueError(f"{o.where()}: the TIFF holds no page")
    s = series[0]
    dtype = np.dtype(page.dtype) if page.dtype is not None else None
    has = (f"it holds {len(o.tif.pages)} page(s), the first {page.dtype} {page.axes} {tuple(page.shape)}, "
           f"photometric {page.photometric.name}, compression {page.compression.name}; tifffile reads it as "
           + "; ".join(f"axes {x.axes} {tuple(x.shape)} ({x.kind})" for x in series[:SHOWN])
           + (f"; ... ({len(series)} series in all)" if len(series) > SHOWN else ""))
    if (page.axes != "YX" or page.samplesperpixel != 1 or dtype is None or dtype.kind not in "uif"
            or page.photometric != tifffile.PHOTOMETRIC.MINISBLACK):
        raise ValueError(f"{o.where()}: {has}. {NAME} reads volumes of grey pages (one sample per pixel, an "
                         "integer or float type, min-is-black) only")
    if len(series) != 1:
        raise ValueError(f"{o.where()}: {has}. {NAME} reads a file that is one volume: pages of one size and "
                         "type, which tifffile reads as one series")
    lead = [(a, int(n)) for a, n in zip(s.axes[:-2], s.shape[:-2]) if n != 1]
    if s.axes[-2:] != "YX" or tuple(s.shape[-2:]) != (page.imagelength, page.imagewidth) or len(lead) != 1 \
            or lead[0][0] not in PAGES:
        if len(lead) == 0:
            why = "this file is a single plane, a 2D frame and not a volume"
        elif any(a == "T" for a, _ in lead):
            why = ("this file names a time axis of its own, so it is not one time point (a reader of one file "
                   "that holds the whole series reads it)")
        elif any(a in "CS" for a, _ in lead):
            why = "this file holds channels"
        else:
            why = "this file has several axes before height and width"
        raise ValueError(f"{o.where()}: {has}. {NAME} reads a file that is one volume of one time point: one "
                         f"axis of pages before height and width (tifffile's Z, Q or I), which is z; {why}")
    if s.is_truncated or len(s.pages) != lead[0][1]:
        raise ValueError(f"{o.where()}: {has}, but the file has {len(s.pages)} IFDs for those "
                         f"{lead[0][1]} planes (a stack behind one IFD); {NAME} reads a page per plane")
    return _Layout(lead[0][1], int(page.imagelength), int(page.imagewidth), dtype.newbyteorder("=").name)


def _voxel_size(page: tifffile.TiffPage) -> dict[str, float] | None:
    """The length of a pixel along y and x in nm, from the first page's X/YResolution, where the page has a
    ResolutionUnit tag that names a length. A page without the tag, or with the unit `none`, states no size (a
    missing tag is not read as the TIFF default of inches: writers that give the unit elsewhere leave it out).
    z has no entry: nothing in these files that a TIFF reader knows says how far the pages are apart."""
    unit = page.tags.get("ResolutionUnit")
    try:
        per = UNIT_NM.get(int(unit.value)) if unit is not None else None
    except (TypeError, ValueError):
        per = None
    if per is None:
        return None
    found = {}
    for axis, name in (("y", "YResolution"), ("x", "XResolution")):
        tag = page.tags.get(name)
        value = tag.value if tag is not None else None
        if isinstance(value, tuple) and len(value) == 2 and all(isinstance(v, int) and v > 0 for v in value):
            found[axis] = round(per * value[1] / value[0], 6)       # pixels per unit, as numerator / denominator
    return found or None


def _strips(page: tifffile.TiffPage | tifffile.TiffFrame) -> int | None:
    """Rows per strip of a grey page whose strips can be decoded one by one, each a run of whole rows: not
    tiled, every strip present, no JPEG (its strips need the page's tables). None for any other page, which is
    decoded whole."""
    key = page.keyframe
    if key.is_tiled or key.imagedepth != 1 or key.compression in JPEG:
        return None
    rps = min(int(key.rowsperstrip), int(key.imagelength))
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != len(counts) or len(offsets) != -(-int(key.imagelength) // rps):
        return None
    if not all(offsets) or not all(counts):
        return None
    return rps


def _index(key: object, n: int, axis: str) -> int:
    i = operator.index(key)
    i += n if i < 0 else 0
    if not 0 <= i < n:
        raise IndexError(f"{axis} index {key} is out of range for an axis of {n}")
    return i


class _Series:
    """The files of one series as the frames of a tzyx array, each file the volume of one time point."""
    axes = "tzyx"
    access = "frame"        # a read costs its frame's file: a deflated member is inflated whole, and in a file
                            # read by range the IFD of a page lies behind the pages before it

    def __init__(self, io: IO, urls: list[str], first: int) -> None:
        self._io, self._urls = io, urls
        self.numbers = list(range(first, first + len(urls)))    # the number in the name of each frame's file
        self._lock = threading.Lock()       # one read at a time: a read moves the open file's position
        self._open: _Opened | None = None   # the file of the last frame read
        opened = _Opened(io, 0, urls[0])
        try:
            self._layout = _layout(opened)  # the first frame says what a frame is; every other is checked on read
            self.voxel_size_nm = _voxel_size(opened.tif.pages[0])
        except BaseException:
            opened.close()
            raise
        self._open = opened
        self.shape = (len(urls), self._layout.z, self._layout.h, self._layout.w)
        self.dtype = np.dtype(self._layout.dtype)

    def __del__(self) -> None:      # the harness never closes arrays; the open file goes with the array
        o = getattr(self, "_open", None)
        if o is not None:
            o.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        t, zsel, ysel, xsel = (region.get(axis, slice(None)) for axis in self.axes)
        with self._lock:
            if not isinstance(t, slice):
                return self._frame(_index(t, len(self._urls), "t"), zsel, ysel, xsel)
            # the harness asks for one frame a read; a range of t is as many files, one after the other
            parts = [self._frame(k, zsel, ysel, xsel) for k in range(len(self._urls))[t]]
            return np.stack(parts) if parts else np.empty((0, *self._cut(zsel, ysel, xsel)), self.dtype)

    def _cut(self, zsel: int | slice, ysel: int | slice, xsel: int | slice) -> tuple[int, ...]:
        """The shape of a frame at (zsel, ysel, xsel), as numpy cuts it; IndexError when an index is out of range."""
        return np.broadcast_to(np.empty((), bool), self.shape[1:])[zsel, ysel, xsel].shape

    def _frame(self, k: int, zsel: int | slice, ysel: int | slice, xsel: int | slice) -> np.ndarray:
        """Frame k at (zsel, ysel, xsel): of each page under the box, the rows the box covers."""
        cut = self._cut(zsel, ysel, xsel)
        _, Z, H, _ = self.shape
        zs, ys = np.arange(Z)[zsel], np.arange(H)[ysel]
        if not zs.size or not ys.size or 0 in cut:
            return np.empty(cut, self.dtype)
        o = self._file(k)
        lo, hi = int(ys.min()), int(ys.max()) + 1
        planes = {z: self._rows(o, z, lo, hi) for z in sorted({int(z) for z in np.atleast_1d(zs)})}
        band = np.stack([planes[int(z)] for z in np.atleast_1d(zs)])        # (planes, rows lo..hi-1, width)
        out = band if isinstance(zsel, slice) else band[0]
        out = out[..., ys - lo if ys.ndim else int(ys) - lo, :][..., xsel]
        return np.array(out, self.dtype)        # a copy of its own, 0-d where every axis is an index

    def _file(self, k: int) -> _Opened:
        """The file of frame k, open, and found to hold what the first frame's does."""
        o = self._open
        if o is not None and o.k == k:
            return o
        self._open = None
        if o is not None:
            o.close()
        o = _Opened(self._io, k, self._urls[k])
        try:
            layout = _layout(o)
            if layout != self._layout:
                raise ValueError(f"{o.where()} holds {layout} and the first frame ({_name(self._urls[0])}) "
                                 f"{self._layout}: an array has one shape and one type, and no frame is cut, "
                                 "padded or converted")
        except BaseException:
            o.close()
            raise
        self._open = o
        return o

    def _rows(self, o: _Opened, z: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of page z of an open file as (hi - lo, width), in the native byte order: from the strips
        that hold them (of an uncompressed strip those rows alone), or cut from the whole page where its strips
        cannot be decoded one by one."""
        _, h, w, _ = self._layout
        where = f"{o.where()}, page {z}"
        page = o.tif.series[0].pages[z]
        o.check()
        if page is None:
            raise ValueError(f"{where}: the file has no such page")
        if tuple(page.shape) != (h, w) or page.dtype is None or np.dtype(page.dtype).name != self._layout.dtype:
            raise ValueError(f"{where} is {page.dtype} {tuple(page.shape)}, not the {self._layout.dtype} "
                             f"({h}, {w}) of the file's first page")
        key = page.keyframe
        rps = _strips(page)
        if rps is None:
            whole = np.asarray(page.asarray())
            o.check()
            if whole.shape != (h, w):
                raise ValueError(f"{where} decodes to {whole.shape}, not ({h}, {w})")
            return whole[lo:hi].astype(self.dtype, copy=False)
        stored = np.dtype(key.dtype).newbyteorder(o.tif.byteorder)      # a sample as the file holds it
        plain = (key.compression == 1 and key.predictor == 1 and key.fillorder == 1
                 and key.bitspersample == 8 * stored.itemsize)          # rows lie in a strip as they are
        parts = []
        for s in range(lo // rps, (hi - 1) // rps + 1):
            top, rows = s * rps, min(rps, h - s * rps)
            offset, count = int(page.dataoffsets[s]), int(page.databytecounts[s])
            if plain and count == rows * w * stored.itemsize:
                a, b = max(lo, top) - top, min(hi, top + rows) - top    # the rows of this strip under the box
                data = o.bytes(offset + a * w * stored.itemsize, (b - a) * w * stored.itemsize,
                               f"strip {s} of page {z}")
                parts.append(np.frombuffer(data, stored).reshape(b - a, w).astype(self.dtype, copy=False))
                continue
            segment = key.decode(o.bytes(offset, count, f"strip {s} of page {z}"), s)[0]
            if segment is None or segment.size != rows * w:
                raise ValueError(f"{where}: strip {s} decodes to "
                                 f"{'nothing' if segment is None else f'{segment.size} samples'}, not its {rows} "
                                 f"rows of {w} pixels")
            segment = np.asarray(segment).reshape(rows, w).astype(self.dtype, copy=False)
            parts.append(segment[max(lo, top) - top:min(hi, top + rows) - top])
        return np.concatenate(parts)


def open_array(src: Source, io: IO) -> Array:
    first = src.params.get("first", 0)
    if not isinstance(first, int) or isinstance(first, bool) or first < 0:
        raise ValueError(f"params.first must be a whole number of 0 or more, the number in the name of the first "
                         f"time point's file, got {first!r}")
    if not src.urls:
        raise ValueError(f"the binding gives no url; {NAME} takes the files of one series, one TIFF volume per "
                         "time point: a zip member glob ('<zip url>::<folder>/t*.tif'), member urls or plain urls")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return _Series(io, _frames(urls, first), first)
