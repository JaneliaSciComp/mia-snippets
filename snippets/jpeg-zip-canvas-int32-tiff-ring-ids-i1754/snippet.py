"""Colour JPEG pictures of differing height and width, chosen by glob from the members of one zip, one per z plane
on a canvas; and their label maps, integer TIFFs of the same stem in another folder of the zip, as instance ids on
the same canvas and planes.

The two arrays of one binding:

- the pictures (no `params.masks`): zcyx uint8, c = R, G, B. Every member that `params.glob` matches is one z
  plane, the planes ordered by member name;
- the label maps (`params.masks`, the glob of the TIFFs, beside the same `params.glob`): zyx uint32. Plane k is the
  TIFF whose stem (the base name without folders and extension) is that of picture k: a/inputimages/x.jpg and
  a/annotations/x.tiff. Each is one page of one integer sample a pixel, signed or unsigned, of at most 32 bits. A
  stored value of 1 or more is an id and is returned as stored; 0 and -1 are returned as 0; a value below -1
  raises when it is read.

An array has one shape, so every plane is a canvas (height, width): a file sits unchanged in the centre of its
plane, at row (H - h) // 2 and column (W - w) // 2, and the rest of the plane is 0. A label map must have its
picture's height and width (checked against the picture's frame header when the map is read), so both land on the
same pixels. The canvas is `params.canvas` or, without it, the largest height and the largest width among the
array's files, read from every header at open. Nothing is decoded at open; `read` decodes the files of the planes
it is asked for (of a TIFF in strips, the strips under the rows asked for) and returns the region.
"""
import logging
import struct
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO, NamedTuple
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SOI = b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers with no length field: TEM, RSTn, SOI
PNG = b"\x89PNG\r\n\x1a\n"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")     # classic and BigTIFF, either byte order
TIFF_NAMES = (".tif", ".tiff")
HEAD = 1 << 16              # bytes of a file read for its header; one whose header lies later is read whole
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
SHOWN = 5                   # names an error quotes
OFFER_MAX = 40              # folders an error lists
LOWEST = -1                 # the lowest value a label map may store: outside the section
MAPS = ("this snippet reads label maps of one page with one integer sample a pixel, signed or unsigned, of at most "
        "32 bits: a TIFF with axes YX and photometric MINISBLACK")


class _Held:
    """A zip's file with one run of its bytes held in memory, for zipfile to read through. `io` answers every
    read from 1 MiB blocks, each read anew for every few KiB zipfile asks for, so a member is taken in one read
    of the run it lies in; a read outside the run goes to the file."""

    def __init__(self, f: BinaryIO):
        self._f, self._start, self._run = f, 0, b""

    def hold(self, start: int, end: int) -> None:
        if not (self._start <= start and end <= self._start + len(self._run)):
            self._f.seek(start)
            self._start, self._run = start, self._f.read(end - start)      # short at the end of the zip

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._f.tell()

    def seek(self, pos: int, whence: int = 0) -> int:
        return self._f.seek(pos, whence)

    def read(self, n: int = -1) -> bytes:
        k = self._f.tell() - self._start
        if 0 <= k and 0 <= n and k + n <= len(self._run):
            self._f.seek(n, 1)
            return self._run[k:k + n]
        return self._f.read(n)


class _Zip:
    """The zip: its directory through `zipfile`, read by range where it can be (a plain URL, a stored member of
    an outer zip), else from the staged file (a deflated member of an outer zip, a server without Range)."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            try:
                self._f = _Held(io.open(url))
                self.zf = ZipFile(self._f)      # zipfile needs seek, tell and read of its file, no more
            except NeedsFetch:
                self._f = _Held(open(io.fetch(url), "rb"))
                self.zf = ZipFile(self._f)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); the url names the zip, and the params the files inside it "
                             "(glob the pictures, masks their label maps)") from e
        self.infos = [i for i in self.zf.infolist() if not i.is_dir()]

    def data(self, info: ZipInfo, limit: int | None = None) -> bytes:
        """A member inflated, whole (zipfile then checks its CRC) or its first `limit` bytes."""
        start = info.header_offset
        stored = info.compress_size if limit is None else min(info.compress_size, limit + SLACK)
        self._f.hold(start, start + 30 + len(info.filename.encode()) + SLACK + stored)
        if limit is None:
            return self.zf.read(info)           # raises for an encrypted member
        with self.zf.open(info) as member:
            return member.read(limit)


class _File(NamedTuple):
    zip: _Zip
    info: ZipInfo
    stem: str           # the base name without its extension: what pairs a label map with its picture

    @property
    def name(self) -> str:
        return f"{self.zip.url}::{self.info.filename}"


def _some(items: list, limit: int = SHOWN, sep: str = ", ") -> str:
    return sep.join(str(i) for i in items[:limit]) + (f"{sep}... ({len(items)} in all)" if len(items) > limit else "")


def _offer(z: _Zip) -> str:
    """What the zip holds, as file counts by folder and extension with a first name of each folder: an error's
    reader chooses a glob from it."""
    counts: dict[str, dict[str, int]] = {}
    first: dict[str, str] = {}
    for info in sorted(z.infos, key=lambda i: i.filename):
        folder, _, base = info.filename.rpartition("/")
        folder = folder + "/" if folder else "(top level)"
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        counts.setdefault(folder, {})[ext] = counts.get(folder, {}).get(ext, 0) + 1
        first.setdefault(folder, info.filename)
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items())) + f", e.g. {first[folder]}"
             for folder, by_ext in sorted(counts.items())]
    return f"{z.url} holds {len(z.infos)} files: " + _some(lines, OFFER_MAX, "; ") if lines else f"{z.url} is empty"


def _chosen(z: _Zip, glob: object, param: str, example: str) -> list[_File]:
    """The members a pattern chooses, by member name; a pattern that is none or chooses none raises with what the
    zip holds."""
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.{param} must be a member name pattern (fnmatch; `*` also crosses `/`) such as "
                         f"{example!r}, got {glob!r}. {_offer(z)}")
    matched = sorted((i for i in z.infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
    if not matched:
        raise ValueError(f"params.{param} {glob!r} matches no member: {_offer(z)}")
    files = []
    for info in matched:
        base = info.filename.rpartition("/")[2]
        files.append(_File(z, info, base.rpartition(".")[0] or base))
    return files


def _by_stem(files: list[_File], param: str) -> dict[str, _File]:
    """The files by stem; two files of one stem raise."""
    by: dict[str, _File] = {}
    for f in files:
        if f.stem in by:
            raise ValueError(f"{by[f.stem].name} and {f.name} have the same stem {f.stem!r} (the base name without "
                             f"folders and extension), which is what pairs a label map with its picture; choose "
                             f"with params.{param} files whose stems differ")
        by[f.stem] = f
    return by


def _frame(head: bytes, name: str) -> tuple[int, int] | None:
    """(height, width) from the frame header (SOFn) of a colour JPEG of 8 bits, walking the segments before it;
    None when `head`, the start of the file, ends before the header does. Nothing is decoded."""
    if head[:2] != SOI:
        what = "a PNG" if head[:8] == PNG else "a TIFF" if head[:4] in TIFF else f"starts {head[:8]!r}"
        raise ValueError(f"{name} is not a JPEG ({what}). params.glob chooses the pictures, colour JPEGs; their "
                         "label maps (TIFF) are chosen by params.masks")
    pos = 2
    while pos + 4 <= len(head):
        if head[pos] != 0xFF:
            raise ValueError(f"{name}: no JPEG marker at byte {pos} (found {head[pos:pos + 2]!r})")
        marker = head[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2), components (1)
            if pos + 10 > len(head):
                return None
            bits, n = head[pos + 4], head[pos + 9]
            h, w = int.from_bytes(head[pos + 5:pos + 7], "big"), int.from_bytes(head[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{name}: the JPEG's frame header gives {h}x{w} (height x width); a height that "
                                 "is defined after the scan (DNL) is not read")
            if bits != 8 or n != 3:
                raise ValueError(f"{name}: a {bits} bit JPEG with {n} components; this snippet reads colour "
                                 "pictures, 8 bit JPEGs with three components")
            return h, w
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


def _picture_size(file: _File, data: bytes | None = None) -> tuple[int, int]:
    """(height, width) of a picture from its frame header: in its first 64 KiB, or, behind a long EXIF block or
    colour profile, in the whole file (`data`, where the caller has it)."""
    size = _frame(file.zip.data(file.info, HEAD) if data is None else data, file.name)
    if size is None and data is None and file.info.file_size > HEAD:
        size = _frame(file.zip.data(file.info), file.name)
    if size is None:
        raise ValueError(f"{file.name}: the JPEG ends after {file.info.file_size} bytes, before a frame header (SOF)")
    return size


def _tiff(data: bytes, name: str, whole: bool = True) -> tuple[tifffile.TiffFile, int, int]:
    """A label map, open, and its (height, width); any other TIFF raises and says what it holds. `data` is the
    file, or (not `whole`) its start, where the tags lie as most writers lay them out: tifffile's warnings of
    strip tables that reach past it (a strip a row makes them long) are then not logged."""
    log = logging.getLogger("tifffile")
    level = log.level
    if not whole:
        log.setLevel(logging.CRITICAL)
    try:
        return _label_map(data, name)
    finally:
        log.setLevel(level)


def _label_map(data: bytes, name: str) -> tuple[tifffile.TiffFile, int, int]:
    if data[:4] not in TIFF:
        what = "a PNG" if data[:8] == PNG else "a JPEG" if data[:2] == SOI else f"its first bytes are {data[:8]!r}"
        raise ValueError(f"{name} is not a TIFF ({what}); {MAPS}. params.masks chooses the label maps")
    try:
        # the first page's tags alone: ImageJ's series would be checked against the length of the file
        tif = tifffile.TiffFile(BytesIO(data), is_imagej=False)
    except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
        raise ValueError(f"{name} starts like a TIFF but cannot be read as one: {e}") from e
    try:
        if not len(tif.pages) or not len(tif.series):
            raise ValueError(f"{name} starts like a TIFF but holds no image")
        page, series = tif.pages[0], tif.series[0]
        axes = "".join(a for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX")
        sizes, dtype = dict(zip(series.axes, series.shape)), np.dtype(series.dtype)
        if not (len(tif.pages) == 1 and len(tif.series) == 1 and axes == "YX" and dtype.kind in "iu"
                and dtype.itemsize <= 4 and int(page.photometric) == 1 and int(page.samplesperpixel) == 1):
            raise ValueError(f"{name}: a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the first with "
                             f"axes {series.axes!r} {tuple(series.shape)}, {dtype.name} samples, "
                             f"{int(page.samplesperpixel)} a pixel, photometric {page.photometric!r}; {MAPS}")
        return tif, int(sizes["Y"]), int(sizes["X"])
    except Exception:
        tif.close()
        raise


def _map_size(file: _File) -> tuple[int, int]:
    """(height, width) of a label map from its tags: in its first 64 KiB or, where they are not all there (they
    may follow the pixels), in the whole file. Nothing is decoded."""
    head = file.zip.data(file.info, HEAD)
    try:
        tif, h, w = _tiff(head, file.name, whole=file.info.file_size <= len(head))
    except Exception:
        if file.info.file_size <= len(head) or head[:4] not in TIFF:
            raise
        tif, h, w = _tiff(file.zip.data(file.info), file.name)
    tif.close()
    return h, w


def _rows(tif: tifffile.TiffFile, h: int, w: int, y0: int, y1: int) -> np.ndarray:
    """Rows y0 to y1 of a label map, as stored: of a file in strips the strips that hold them are decoded, of any
    other layout, and for every row, the page."""
    page = tif.pages[0]
    rps = int(page.rowsperstrip or h)
    n = -(-h // rps)
    if page.is_tiled or len(page.dataoffsets) != n or len(page.databytecounts) != n or (y0, y1) == (0, h):
        return np.asarray(page.asarray()).reshape(h, w)[y0:y1]
    fh, parts = tif.filehandle, []
    for i in range(y0 // rps, (y1 - 1) // rps + 1):
        fh.seek(page.dataoffsets[i])
        strip = page.decode(fh.read(page.databytecounts[i]), i)[0]
        want = min(rps, h - i * rps)
        if strip is None or strip.size != want * w:
            raise ValueError(f"strip {i} of {n} does not decode to its {want} rows of {w} pixels")
        parts.append(strip.reshape(want, w))
    first = (y0 // rps) * rps
    return np.concatenate(parts)[y0 - first:y1 - first]


def _span(index: np.ndarray) -> slice | np.ndarray:
    """An index array as a slice where it counts up by one (the usual region), else as it is."""
    if not index.size:
        return slice(0, 0)
    if np.array_equal(index, np.arange(index[0], index[0] + index.size)):
        return slice(0, index.size)
    return index - index.min()


class _Canvas:
    """One file per z plane, each in the centre of a plane of the canvas' height and width."""
    access = "plane"            # one file per z plane: any y/x region costs inflating its member, and a JPEG whole
    voxel_size_nm = None        # neither the JPEGs nor the TIFFs state a pixel size, and a plane has one grid

    def __init__(self, files: list[_File], canvas: tuple[int, int]):
        self._files, self._canvas = files, canvas
        self._held: tuple[int, object] | None = None    # the last file read: its plane and what `_load` gave

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        index = [region.get(a, slice(None)) for a in self.axes]
        z, (y, x) = index[0], index[-2:]
        H, W = self._canvas
        ys, xs = np.arange(H)[y], np.arange(W)[x]       # IndexError out of range, as numpy
        between = tuple(index[1:-2])                    # c of the pictures
        cut = (*between, _span(ys) if ys.ndim else 0, slice(None))
        y0, y1 = (int(ys.min()), int(ys.max()) + 1) if ys.size else (0, 0)
        x0, x1 = (int(xs.min()), int(xs.max()) + 1) if xs.size else (0, 0)

        def asked(box: np.ndarray) -> np.ndarray:       # of the box that spans the region, what the region names
            return box[cut][..., _span(xs) if xs.ndim else 0]

        nothing = y0 == y1 or x0 == x1
        if not isinstance(z, slice):
            k = range(len(self._files))[z]              # IndexError out of range, as numpy
            return np.array(asked(self._zeros(y0, y1, x0, x1) if nothing else self._box(k, y0, y1, x0, x1)))
        planes = [asked(self._zeros(y0, y1, x0, x1) if nothing else self._box(k, y0, y1, x0, x1))
                  for k in range(len(self._files))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *asked(self._zeros(y0, y1, x0, x1)).shape), self.dtype)
        return np.stack(planes)

    def _zeros(self, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        return np.zeros((*self.shape[1:-2], y1 - y0, x1 - x0), self.dtype)

    def _box(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0 to y1 and columns x0 to x1 of plane k of the canvas, with every sample of the pictures."""
        file = self._files[k]
        if self._held is None or self._held[0] != k:
            self._held = None                           # the last file is let go before the next is decoded
            self._held = (k, self._load(k, file))
        h, w = self._size(self._held[1])
        H, W = self._canvas
        if h > H or w > W:
            raise ValueError(f"{file.name} is {h}x{w} (height x width), larger than the canvas {H}x{W} "
                             f"(params.canvas). Nothing is cropped: leave params.canvas out and open measures the "
                             "largest height and width among the array's files, the y and x of the shape it reports")
        top, left = (H - h) // 2, (W - w) // 2
        box = self._zeros(y0, y1, x0, x1)
        a, b, c, d = max(y0, top), min(y1, top + h), max(x0, left), min(x1, left + w)
        if a < b and c < d:
            box[..., a - y0:b - y0, c - x0:d - x0] = self._pixels(file, self._held[1], a - top, b - top,
                                                                 c - left, d - left)
        return box

    def _load(self, k: int, file: _File) -> object:
        raise NotImplementedError

    def _size(self, held: object) -> tuple[int, int]:
        raise NotImplementedError

    def _pixels(self, file: _File, held: object, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        raise NotImplementedError


class _Pictures(_Canvas):
    """zcyx: the colour JPEGs, c = R, G, B. A JPEG is decoded whole, and the last one decoded is kept."""
    axes, dtype = "zcyx", np.dtype("uint8")

    def __init__(self, files: list[_File], canvas: tuple[int, int]):
        super().__init__(files, canvas)
        self.shape = (len(files), 3, *canvas)

    def _load(self, k: int, file: _File) -> np.ndarray:
        data = file.zip.data(file.info)
        h, w = _picture_size(file, data)        # raises for a file that is not a colour JPEG of 8 bits
        img = np.asarray(imagecodecs.jpeg_decode(data))
        if img.shape != (h, w, 3) or img.dtype != np.uint8:
            raise ValueError(f"{file.name}: decoded as {img.dtype} {img.shape}, but its frame header gives "
                             f"{h}x{w} (height x width) with three components of 8 bits")
        return img

    def _size(self, held: np.ndarray) -> tuple[int, int]:
        return held.shape[0], held.shape[1]

    def _pixels(self, file: _File, held: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        return held[y0:y1, x0:x1].transpose(2, 0, 1)


class _Maps(_Canvas):
    """zyx uint32: the label maps of the pictures, in the pictures' order. Ids of 1 and more as stored, 0 and -1
    as 0. The last member inflated is kept, and its strips are decoded for the rows asked for."""
    axes, dtype = "zyx", np.dtype("uint32")

    def __init__(self, files: list[_File], pictures: list[_File], canvas: tuple[int, int]):
        super().__init__(files, canvas)
        self._pictures = pictures
        self.shape = (len(files), *canvas)

    def _load(self, k: int, file: _File) -> tuple[bytes, int, int]:
        data = file.zip.data(file.info)
        tif, h, w = _tiff(data, file.name)
        tif.close()
        picture = self._pictures[k]
        ph, pw = _picture_size(picture)
        if (ph, pw) != (h, w):
            raise ValueError(f"{file.name} is {h}x{w} (height x width) and its picture {picture.name} is {ph}x{pw}: "
                             "a label map lies on its picture pixel for pixel, and one of another size would be "
                             "centred on the canvas apart from it")
        return data, h, w

    def _size(self, held: tuple[bytes, int, int]) -> tuple[int, int]:
        return held[1], held[2]

    def _pixels(self, file: _File, held: tuple[bytes, int, int], y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        data, h, w = held
        tif, _, _ = _tiff(data, file.name)
        with tif:
            try:
                rows = _rows(tif, h, w, y0, y1)
            except ValueError as e:
                raise ValueError(f"{file.name}: {e}") from e
        low = int(rows.min())
        if low < LOWEST:
            below = rows[rows < LOWEST]
            raise ValueError(f"{file.name} stores {below.size} pixels below {LOWEST} in its rows {y0} to {y1} (the "
                             f"lowest {low}; values {_some(np.unique(below).tolist(), OFFER_MAX)}). This snippet "
                             f"reads ids of 1 and more as stored and returns 0 and {LOWEST} (the ring boundaries "
                             "and what lies outside the section) as 0; it gives another negative value no meaning")
        rows = rows[:, x0:x1]
        return np.where(rows > 0, rows, 0).astype(np.uint32)


def _measure(files: list[_File], size, canvas: tuple[int, int] | None) -> tuple[int, int]:
    """The canvas: the binding's, checked against the first file's header, or the largest height and the largest
    width among the headers of every file."""
    if canvas is not None:
        h, w = size(files[0])
        if h > canvas[0] or w > canvas[1]:
            raise ValueError(f"{files[0].name} is {h}x{w} (height x width), larger than params.canvas "
                             f"{list(canvas)}. Leave params.canvas out and open measures the largest height and "
                             "width among the array's files, the y and x of the shape it reports")
        return canvas
    sizes = [size(f) for f in files]
    return max(h for h, _ in sizes), max(w for _, w in sizes)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    canvas = p.get("canvas")
    if canvas is not None:
        if not (isinstance(canvas, list) and len(canvas) == 2
                and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in canvas)):
            raise ValueError(f"params.canvas must be [height, width], two whole numbers above 0, got {canvas!r}; "
                             "without it open measures the largest height and width among the array's files")
        canvas = (canvas[0], canvas[1])
    urls = list(src.urls)
    if len(urls) != 1 or urls[0].count("::", max(urls[0].find("/", urls[0].find("://") + 3), 0)) > 1:
        raise ValueError(f"this snippet reads one zip an array: its one url names the zip (a plain URL, or a zip "
                         f"that is a member of another, `<outer zip>::<inner zip>`), got {urls!r}; the files inside "
                         "it are chosen by params.glob (the pictures) and params.masks (their label maps)")
    z = _Zip(urls[0], io)
    pictures = _chosen(z, p.get("glob"), "glob", "DO/inputimages/*.jpg")
    if p.get("masks") is None:
        return _Pictures(pictures, _measure(pictures, _picture_size, canvas))

    by_stem = _by_stem(pictures, "glob")
    found = _chosen(z, p["masks"], "masks", "DO/annotations/*.tiff")
    taken = {f.info.filename for f in pictures}
    maps = [f for f in found if f.info.filename.lower().endswith(TIFF_NAMES) and f.info.filename not in taken]
    if not maps:
        raise ValueError(f"params.masks {p['masks']!r} matches {len(found)} members, none of them a label map named "
                         f".tif or .tiff that is not a picture of params.glob {p['glob']!r}: "
                         f"{_some([f.info.filename for f in found])}. {_offer(z)}")
    theirs = _by_stem([f for f in maps if f.stem in by_stem], "masks")
    lone = [f.info.filename for f in pictures if f.stem not in theirs]
    if lone:
        raise ValueError(
            f"{len(lone)} of the {len(pictures)} pictures that params.glob {p['glob']!r} chooses have no label map "
            f"among the {len(maps)} .tif/.tiff files that params.masks {p['masks']!r} chooses: {_some(lone)}. A "
            "label map belongs to the picture whose stem (the base name without folders and extension) is its own, "
            "as a/inputimages/x.jpg and a/annotations/x.tiff; the files of params.masks are named e.g. "
            f"{_some([f.info.filename for f in maps])}. Choose with params.glob the pictures that have a label map, "
            f"and bind the raw array with that glob. {_offer(z)}")
    files = [theirs[f.stem] for f in pictures]
    return _Maps(files, pictures, _measure(files, _map_size, canvas))
