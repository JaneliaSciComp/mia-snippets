"""One TIFF stack (multi-page or single page) from a zip member (`<zip url>::<member>`) or a plain URL, read with
tifffile: as stored, or, with `above`, as the mask of the voxels whose stored value is greater than that number.

A deposit may keep its annotation as a copy of the image with everything outside the annotated tissue set to 0.
Such a file holds hundreds of intensities, not label ids. `above: 0` returns it as uint8, 1 where the stored
value is greater than 0 and 0 elsewhere, in the file's own shape. The same param reads a mask stored as 0/255,
whatever its type (uint8, uint32, float32), as the same 0/1.

Only the member is fetched: a stored member (or a plain file) is read by range, a deflated one is staged whole
with `io.fetch(<zip url>::<member>)`, which takes the member's own bytes out of the zip and nothing else of it.
A read takes the pages its region names and, of a page, the rows the region covers: by byte offset where the
page is plain rows, from the strips that hold them where it is stored in strips, else from the whole page.
"""
import threading

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-member-foreground-i886"
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6, "millimeter": 1e6}                      # ImageJ's escaped form
JPEG = (6, 7, 34892)     # compressions whose strips are not decoded from their own bytes alone (the page's tables)
TIFF_ENDINGS = (".tif", ".tiff")
NAMES_MAX = 60           # member names one error lists
MASK = np.dtype("uint8")


class _Stack:
    def __init__(self, tif: tifffile.TiffFile, access: str, url: str, above: int | float | None):
        self.tif, self.access, self._url = tif, access, url
        self._lock = threading.RLock()                             # one seek and read of the file at a time
        s = tif.series[0]
        page = tuple(int(n) for n in s.keyframe.shape)
        if tuple(s.shape[len(s.shape) - len(page):]) != page:
            raise ValueError(f"{url}: series shape {tuple(s.shape)} does not end in its page shape {page}")
        self._outer = tuple(int(n) for n in s.shape[:len(s.shape) - len(page)])    # dims that index pages
        self._page = page
        self._stored = np.dtype(s.dtype)
        offers = f"{url} has tifffile axes {s.axes!r} {tuple(s.shape)}, {self._stored.name}"
        planes = int(np.prod(self._outer))
        if s.is_truncated and planes > 1:
            raise ValueError(f"{offers}, with one page for its {planes} planes (an ImageJ stack over 4 GiB), "
                             f"which {NAME} does not read: it reads a page per plane")
        _upright(s.keyframe, url)
        self._ndim = len(s.shape)
        self._rows_first = len(page) >= 2 and s.keyframe.axes[0] == "Y"   # else a page is decoded whole
        self._keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        self.shape = tuple(int(s.shape[i]) for i in self._keep)
        self.axes = "".join(AXIS.get(s.axes[i], "?") for i in self._keep)
        if "?" in self.axes or len(set(self.axes)) != len(self.axes):
            raise ValueError(f"{offers}: the axes do not map to czyx (Z/Q/I -> z, C/S -> c, Y, X; an axis of "
                             f"length 1 other than Y and X is dropped). {NAME} has no axes override")
        self._above = _threshold(above, self._stored, self.axes, offers)
        self.dtype = self._stored if self._above is None else MASK
        self.voxel_size_nm = _voxel_size(tif, self.axes)

    def __del__(self) -> None:  # the harness never closes arrays; a staged file's handle goes with the array
        self.tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx: list[int | slice] = [0] * self._ndim                  # dropped size-1 axes are index 0
        for i, a in zip(self._keep, self.axes):
            idx[i] = region.get(a, slice(None))
        n = len(self._outer)
        keys = np.arange(int(np.prod(self._outer))).reshape(self._outer)[tuple(idx[:n])]
        within = tuple(idx[n:])
        if np.size(keys) == 0:  # an empty run of planes: no page to read
            empty = np.broadcast_to(np.zeros((), self.dtype), self._page)[within]
            return np.zeros(np.shape(keys) + empty.shape, self.dtype)
        pages = [self._of_page(int(k), within) for k in np.ravel(keys)]
        out = np.stack(pages).reshape(np.shape(keys) + pages[0].shape)   # a new array, not a view of a page
        if self._above is None:
            return out
        return (out > self._above).astype(MASK)     # NaN is not greater than any number: 0

    def _of_page(self, k: int, within: tuple[int | slice, ...]) -> np.ndarray:
        """Page k indexed by `within`, as stored: from the rows `within` covers where the page's rows can be
        read apart (`_rows`), else from the whole page as tifffile decodes it."""
        page = self.tif.series[0].pages[k]
        if page is None or not self._rows_first:
            with self._lock:
                return self.tif.asarray(key=k, series=0).reshape(self._page)[within]
        lo, hi, sel = _span(within[0], self._page[0])              # an int out of range raises IndexError
        if hi == lo:
            return np.empty((0,) + self._page[1:], self._stored)[(sel,) + within[1:]]
        return self._rows(page, k, lo, hi)[(sel,) + within[1:]]

    def _rows(self, page: tifffile.TiffPage | tifffile.TiffFrame, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi (hi excluded) of page k at their full width, in native byte order."""
        row = int(np.prod(self._page[1:])) * self._stored.itemsize
        start = _plain_offset(page, self._page[0] * row)
        if start is not None:   # plain rows one after another: the bytes of these rows and no others
            data = self._bytes(start + lo * row, (hi - lo) * row, f"plane {k}")
            block = np.frombuffer(data, self._stored.newbyteorder(self.tif.byteorder))
            return block.reshape((hi - lo,) + self._page[1:]).astype(self._stored, copy=False)
        rps = _strips(page)
        if rps is None:         # tiled, JPEG, samples stored apart: the whole page
            with self._lock:
                return self.tif.asarray(key=k, series=0).reshape(self._page)[lo:hi]
        key, height, parts = page.keyframe, self._page[0], []
        first, last = lo // rps, (hi - 1) // rps
        for i in range(first, last + 1):    # the strips that hold the rows, each decoded from its own bytes
            data = self._bytes(int(page.dataoffsets[i]), int(page.databytecounts[i]), f"plane {k} strip {i}")
            segment, _, shape = key.decode(data, i)
            rows = min(rps, height - i * rps)
            if segment is None or shape[1] != rows:
                raise ValueError(f"{self._url}: plane {k} strip {i} decodes to "
                                 f"{None if segment is None else shape[1]} rows, not its {rows}")
            parts.append(np.asarray(segment).reshape((rows,) + self._page[1:]))
        block = np.concatenate(parts).astype(self._stored, copy=False)
        return block[lo - first * rps:hi - first * rps]

    def _bytes(self, offset: int, count: int, what: str) -> bytes:
        fh = self.tif.filehandle
        with self._lock:
            fh.seek(offset)
            data = fh.read(count)
        if len(data) != count:
            raise OSError(f"{self._url}: {what}: {len(data)} of {count} bytes read; the file ends early")
        return data


def _threshold(above: object, stored: np.dtype, axes: str, offers: str) -> int | float | None:
    """params.above checked against the file: a finite number that some values of the file's type are greater
    than and some are not, on a file of real numbers without a channel axis. Raises ValueError otherwise."""
    if above is None:
        return None
    if isinstance(above, bool) or not isinstance(above, (int, float)) or not np.isfinite(above):
        raise ValueError(f"params.above must be a finite number (0: every stored value greater than 0 is "
                         f"foreground), got {above!r}; {offers}")
    if stored.kind not in "biuf":
        raise ValueError(f"params.above is set, but {offers}, which are not real numbers to compare with it. "
                         "Leave it out to get the values as stored")
    if "c" in axes:
        raise ValueError(f"params.above is set, but {offers}: the array has a channel axis (axes {axes!r}) and "
                         f"{NAME} makes a mask of a stack of single values. Leave it out to get the values as "
                         "stored")
    if stored.kind != "f":
        lo, hi = (0, 1) if stored.kind == "b" else (np.iinfo(stored).min, np.iinfo(stored).max)
        if not lo <= above < hi:
            raise ValueError(f"params.above {above} would make a mask that is all {1 if above < lo else 0}: "
                             f"{stored.name} holds {lo} to {hi}, so it must be at least {lo} and less than {hi}; "
                             f"{offers}")
    return above


def _span(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """A selection on an axis of n rows as the run `lo`..`hi` (hi excluded) of them that it lies in, and the
    same selection, in the same order, on that run. An empty slice gives an empty run; an int out of range
    raises IndexError."""
    if not isinstance(sel, slice):
        i = range(n)[sel]
        return i, i + 1, 0
    r = range(n)[sel]
    if len(r) == 0:
        return 0, 0, slice(0, 0)
    # a step up starts at the run's first index and a step down at its last, which is where such a slice starts
    return min(r[0], r[-1]), max(r[0], r[-1]) + 1, slice(None, None, r.step)


def _plain_offset(page: tifffile.TiffPage | tifffile.TiffFrame, nbytes: int) -> int | None:
    """The file offset of a page's picture when it is stored as plain rows from the top, one after another
    (uncompressed strips that follow each other, whole bytes per sample, the samples of a pixel together), else
    None."""
    key = page.keyframe
    if not key.is_final or key.is_tiled or key.bitspersample not in (8, 16, 32, 64):
        return None
    offsets, counts = page.dataoffsets, page.databytecounts
    if not offsets or len(offsets) != len(counts) or sum(counts) != nbytes:
        return None
    at = int(offsets[0])
    for offset, count in zip(offsets, counts):
        if int(offset) != at:
            return None
        at += int(count)
    return int(offsets[0])


def _strips(page: tifffile.TiffPage | tifffile.TiffFrame) -> int | None:
    """Rows per strip of a page whose strips can be decoded one by one, each a run of whole rows: not tiled, one
    plane, samples of a pixel together, every strip present, and no JPEG (its strips need the page's tables).
    None for any other page, which is decoded whole."""
    key = page.keyframe
    if key.is_tiled or key.dtype is None or key.imagedepth != 1 or key.compression in JPEG:
        return None
    if key.samplesperpixel != 1 and key.planarconfig != 1:
        return None
    if key.shape[0] != key.imagelength or len(key.shape) != (2 if key.samplesperpixel == 1 else 3):
        return None
    rps = min(int(key.rowsperstrip), key.imagelength)
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != len(counts) or len(offsets) != -(-key.imagelength // rps):
        return None
    if not all(offsets) or not all(counts):
        return None
    return rps


def _upright(page: tifffile.TiffPage, url: str) -> None:
    """Raises for a page whose Orientation tag says that its rows or columns are not stored from the top left:
    this snippet presents them as stored, which would lay such a file mirrored or turned over its pair."""
    tag = page.tags.get("Orientation")
    try:
        value = int(tag.value) if tag is not None else 1
    except (TypeError, ValueError):
        value = 1
    if 2 <= value <= 8:
        raise ValueError(f"{url}: the TIFF Orientation tag is {value} (1, or no tag, is row 0 at the top and column "
                         f"0 at the left). {NAME} reads rows and columns in the order they are stored and does not "
                         "turn them; this file needs a snippet that applies the tag")


def _stated(page: tifffile.TiffPage) -> dict[str, str]:
    """The `key=value` lines of the page's first ImageDescription, as ImageJ writes its calibration."""
    out: dict[str, str] = {}
    for line in str(page.description or "").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() and key.strip() not in out:
            out[key.strip()] = value.strip()
    return out


def _voxel_size(tif: tifffile.TiffFile, axes: str) -> dict[str, float] | None:
    """From OME PhysicalSize*, or from the first ImageDescription's `unit` and `spacing` lines with X/YResolution
    in pixels per that unit (as ImageJ writes its calibration); None when the file names no length unit."""
    out: dict[str, float] = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if a in axes and v and unit in NM:
                out[a] = float(v) * NM[unit]
        return out or None
    page = tif.pages[0]
    stated = _stated(page)
    scale = NM.get(stated.get("unit", ""))
    if scale is None:           # no unit, or `pixel`, `inch`, ...: resolution tags then describe print size
        return None
    for a, name in (("y", "YResolution"), ("x", "XResolution")):
        tag = page.tags.get(name)
        try:
            num, den = tag.value if tag is not None else (0, 0)
            if num > 0 and den > 0:
                out[a] = den / num * scale
        except (TypeError, ValueError):
            pass
    try:
        spacing = float(stated.get("spacing", ""))
    except ValueError:
        spacing = 0.0
    if "z" in axes and np.isfinite(spacing) and spacing != 0:
        out["z"] = abs(spacing) * scale     # ImageJ writes a negative spacing for a stack acquired downwards
    return out or None


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member) of `<zip url>::<member>`, or (url, None); the "::" is looked for in the path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _tiff_name(name: str) -> bool:
    """Whether a member is named as a TIFF; a `._<name>` beside one is macOS's note about it, not a picture."""
    return name.lower().endswith(TIFF_ENDINGS) and not name.rpartition("/")[2].startswith("._")


def _offers(io: IO, zip_url: str, member: str) -> str:
    """What the zip holds, for the error of a member it does not have: the TIFFs of the member's folder, or
    else every folder with its number of files and one name."""
    files = sorted(n for n in io.list(zip_url) if not n.endswith("/"))
    folder = member.rpartition("/")[0]
    here = [n for n in files if n.rpartition("/")[0] == folder and _tiff_name(n)]
    if here:
        more = len(here) - NAMES_MAX
        return (f"its folder {folder + '/' if folder else '(top level)'} holds {len(here)} TIFFs:"
                + "".join(f"\n  {n}" for n in here[:NAMES_MAX]) + (f"\n  ... and {more} more" if more > 0 else ""))
    inside: dict[str, list[str]] = {}
    for n in files:
        inside.setdefault(n.rpartition("/")[0], []).append(n)
    lines = []
    for folder, names in sorted(inside.items())[:NAMES_MAX]:
        tiffs = [n for n in names if _tiff_name(n)]
        lines.append(f"\n  {folder + '/' if folder else '(top level)'}  files: {len(names)}, TIFF: {len(tiffs)}, "
                     f"e.g. {(tiffs or names)[0].rpartition('/')[2]}")
    more = len(inside) - NAMES_MAX
    return (f"the zip's {len(files)} files are in these folders:" + "".join(lines)
            + (f"\n  ... and {more} more folders" if more > 0 else ""))


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, got {len(src.urls)} urls")
    url = src.urls[0]
    zip_url, member = _split(url)
    try:
        try:
            fh, access = io.open(url), "plane"
        except NeedsFetch:      # a deflated member, or a server without Range: this file whole, and only it
            fh, access = io.fetch(url), "file"
    except KeyError as e:       # io: the zip has no member of that name
        if member is None:
            raise
        raise ValueError(f"no member of {zip_url} is named {member!r}; {_offers(io, zip_url, member)}") from e
    try:
        tif = tifffile.TiffFile(fh)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url} is not a TIFF file ({e})") from e
    try:
        return _Stack(tif, access, url, src.params.get("above"))
    except Exception:
        tif.close()
        raise
