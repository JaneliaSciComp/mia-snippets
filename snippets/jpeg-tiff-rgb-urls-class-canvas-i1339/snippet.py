"""Loose RGB pictures, each at a url of its own, one file per z plane on a canvas the binding gives; and, with
`params.class_id`, the class of those pictures as a label on the same planes.

The urls are the files, one per plane, in the order the binding lists them: plane k is `urls[k]`. This is for
files that no listing on their own host names: those of a Figshare article, each at
`https://ndownloader.figshare.com/files/<file id>`, a url that does not hold the file's name, on a host with no
directory index, so that no glob url can stand for them. The binding's author takes the urls from the article's
listing; this snippet reads the files and nothing else.

A file is one picture of three 8-bit samples a pixel, R, G, B, and what it is is read from its first bytes, not
from a name: a JPEG (8 bits, 3 components, as its decoder gives them), or a TIFF of one page (8 bits, RGB,
chunky). The article this was written for names all 790 files `.jpg` and 91 of them are uncompressed TIFFs that
ImageJ wrote. An array has one shape and the pictures differ in size, so every plane is `params.canvas` (height,
width): the file's pixels unchanged at the top left of its plane, 0 beyond them. Nothing is cropped or resampled:
a file larger than the canvas raises.

- without `class_id`: the pictures, `zcyx` uint8, the samples R, G, B as c;
- with `class_id` (1 to 255): a label, `zyx` uint8 on the same planes and canvas. Plane k holds the id over the
  height x width of file k as its header states them, and 0 beyond. The urls do not say what a picture shows, so
  the class is the binding's statement about all the files of the array: one array per class.

`open_array` reads the header of the first file. `read` fetches the file of each plane it is asked for, whole
(these are files of under 1 MiB, one block of a range read): the raw decodes it, the label reads its header
only. Without `canvas` the header of every file is read, several files at once, and the error states the canvas
that holds them all.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from typing import NamedTuple

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

JPEG = b"\xff\xd8"
TIFF = (b"II*\x00", b"MM\x00*")
# the frame headers SOF0 to SOF15, which hold a JPEG's height and width; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC)
# are other segments in the same range
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})        # markers with no length field: TEM, RSTn, SOI
RGB = 2             # a TIFF's PhotometricInterpretation
CHUNKY = 1          # a TIFF's PlanarConfiguration: the samples of a pixel together
PARALLEL = 4        # files fetched at once when every header is read for the canvas: the connections io has
NAMED = 6           # sizes and urls an error gives
TAKES = ("this snippet takes the urls of the picture files themselves, one plain url per z plane (for a "
         "Figshare article https://ndownloader.figshare.com/files/<file id>, the `download_url` of each file in "
         "the article's listing), each url once, with no '::' (no zip member, no glob) and no directory")


class _File(NamedTuple):
    plane: int      # its place in the binding's urls
    url: str

    def __str__(self) -> str:       # as an error names it
        return f"plane {self.plane} ({self.url})"


class _Header(NamedTuple):
    kind: str       # jpeg or tiff, by the file's first bytes
    height: int
    width: int


def _jpeg_header(data: bytes, f: _File) -> _Header:
    """A JPEG's frame header (SOFn), found by walking the segments before it; nothing is decoded."""
    pos = 2
    while True:
        if len(data) < pos + 10:
            raise ValueError(f"{f}: the JPEG ends after {len(data)} bytes, before a frame header")
        if data[pos] != 0xFF:
            raise ValueError(f"{f}: no JPEG marker at byte {pos} (found {data[pos:pos + 2]!r})")
        marker = data[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2), components (1)
            h, w = int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{f}: the JPEG's frame header gives {h}x{w} (height x width); a "
                                 "height that is defined after the scan (DNL) is not read")
            if data[pos + 9] != 3 or data[pos + 4] != 8:
                raise ValueError(f"{f} is a JPEG of {data[pos + 9]} component(s), {data[pos + 4]} "
                                 f"bits a sample, {h}x{w} (height x width); this snippet reads 8-bit JPEGs of 3 "
                                 "components (R, G, B) only. Leave its url out of the binding")
            return _Header("jpeg", h, w)
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{f}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")


def _tiff(data: bytes, f: _File, decode: bool) -> tuple[_Header, np.ndarray | None]:
    """A TIFF's height and width from the tags of its one page and, when asked, its samples (height, width, 3)."""
    try:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            pages, page = len(tif.pages), tif.pages[0]
            h, w = int(page.imagelength), int(page.imagewidth)
            if (pages != 1 or page.dtype != np.uint8 or page.samplesperpixel != 3 or page.shape != (h, w, 3)
                    or int(page.photometric) != RGB or int(page.planarconfig) != CHUNKY):
                raise ValueError(f"{f} is a TIFF of {pages} page(s), the first {page.dtype} "
                                 f"{page.shape} (axes {page.axes}), {page.samplesperpixel} sample(s) a pixel, "
                                 f"photometric {int(page.photometric)}, planar configuration "
                                 f"{int(page.planarconfig)}; this snippet reads a TIFF of one page of 8-bit RGB "
                                 "(photometric 2, 3 samples, planar configuration 1) only. Leave its url "
                                 "out of the binding")
            return _Header("tiff", h, w), np.asarray(page.asarray()) if decode else None
    except tifffile.TiffFileError as e:
        raise ValueError(f"{f} starts as a TIFF ({data[:4]!r}) and is not read as one: {e}") from e


def _picture(data: bytes, f: _File, decode: bool) -> tuple[_Header, np.ndarray | None]:
    """What the file is by its first bytes, its height and width from its header and, when asked, its samples
    (height, width, 3), R, G, B."""
    if data[:2] == JPEG:
        head = _jpeg_header(data, f)
        return head, np.asarray(imagecodecs.jpeg_decode(data)) if decode else None
    if data[:4] in TIFF:
        return _tiff(data, f, decode)
    raise ValueError(f"{f} is neither a JPEG nor a TIFF: "
                     + (f"{len(data)} bytes that start {data[:8]!r}" if data else "it is empty (0 bytes)")
                     + "; leave its url out of the binding")


def _data(io: IO, f: _File) -> bytes:
    """The file's bytes. It is fetched whole: a picture is decoded from its start, these are files of under
    1 MiB (one block of a range read), and a later job finds the file in the dataset cache."""
    return io.fetch(f.url).read_bytes()


def _sizes(io: IO, files: list[_File]) -> str:
    """What the files offer a canvas: their heights and widths, from every file's header (each file is fetched
    for it, PARALLEL at once), and the smallest canvas that holds them all."""
    def measure(f: _File) -> _Header:
        return _picture(_data(io, f), f, False)[0]

    with ThreadPoolExecutor(PARALLEL) as pool:
        heads = list(pool.map(measure, files))
    hs, ws = [h.height for h in heads], [h.width for h in heads]
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    sizes = Counter((h.height, h.width) for h in heads).most_common()
    kinds = Counter(h.kind for h in heads)
    return (f"the {len(files)} files of the array ({', '.join(f'{n} {k}' for k, n in sorted(kinds.items()))}, by "
            f"their first bytes) are {min(hs)} to {hs[kh]} pixels high and {min(ws)} to {ws[kw]} wide, in "
            f"{len(sizes)} different sizes (height x width: "
            + ", ".join(f"{h}x{w} x{n}" for (h, w), n in sizes[:NAMED]) + (", ..." if len(sizes) > NAMED else "")
            + f"); the tallest is {files[kh]}, {hs[kh]}x{ws[kh]}, the widest {files[kw]}, {hs[kw]}x{ws[kw]}; the "
            f"smallest canvas that holds them all is canvas: [{hs[kh]}, {ws[kw]}]")


class _Stack:
    """One file per z plane, each at the top left of a canvas of zeros: the picture's samples (R, G, B as c), or
    for a label the class id over the picture's height x width. The file of a plane is fetched when the plane is
    read; the last plane is kept, so the three channels and the patches of one picture cost one decoding."""
    access = "plane"            # one file per z plane: any region of it costs the whole file
    voxel_size_nm = None        # the files state no pixel size: a JFIF density is a print density
    dtype = np.dtype(np.uint8)

    def __init__(self, io: IO, files: list[_File], canvas: tuple[int, int], class_id: int | None) -> None:
        self._io, self._files, self._canvas, self._class_id = io, files, canvas, class_id
        self.axes = "zcyx" if class_id is None else "zyx"
        self._plane_shape = (3, *canvas) if class_id is None else canvas
        self.shape = (len(files), *self._plane_shape)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx].copy()  # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def picture(self, k: int, decode: bool) -> tuple[_Header, np.ndarray | None]:
        """The header of file k, which must be a picture this snippet reads and fit the canvas, and its samples
        when asked."""
        f, (H, W) = self._files[k], self._canvas
        head, tile = _picture(_data(self._io, f), f, decode)
        h, w = head.height, head.width
        if h > H or w > W:
            raise ValueError(f"{f} is {h}x{w} (height x width), larger than params.canvas {H}x{W}; nothing is "
                             "cropped. Bind without params.canvas once: the error then states the heights and "
                             "widths of all the array's files and the smallest canvas that holds them")
        if tile is not None and (tile.shape != (h, w, 3) or tile.dtype != self.dtype):
            raise ValueError(f"{f}: a {head.kind} of {h}x{w} and 3 samples a pixel by its header, decoded as "
                             f"{tile.dtype} {tile.shape}, not uint8 ({h}, {w}, 3)")
        return head, tile

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            label = self._class_id is not None
            head, tile = self.picture(k, not label)     # the header is all a label needs of the file
            h, w = head.height, head.width
            plane = np.zeros(self._plane_shape, self.dtype)
            if tile is None:
                plane[:h, :w] = self._class_id
            else:
                plane[:, :h, :w] = np.moveaxis(tile, 2, 0)      # R, G, B as the file gives them
            self._last = (k, plane)
        return self._last[1]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _files(urls: list[str]) -> list[_File]:
    """The array's files in plane order, the order of the urls. Each is a plain url of one file, named once."""
    bad = [u for u in urls if "::" in u or u.endswith("/")]
    twice = sorted(u for u, n in Counter(urls).items() if n > 1)
    if not urls or bad or twice:
        def some(us: list[str]) -> str:
            return ", ".join(us[:NAMED]) + (", ..." if len(us) > NAMED else "")

        raise ValueError(f"{TAKES}; got {len(urls)} url(s)"
                         + (f", {len(bad)} of them not such a url ({some(bad)})" if bad else "")
                         + (f", {len(twice)} of them more than once ({some(twice)}): a file is one plane"
                            if twice else ""))
    return [_File(k, u) for k, u in enumerate(urls)]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    canvas, class_id = p.get("canvas"), p.get("class_id")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(map(_whole, canvas))):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "leave it out to have the error state the largest height and width among the files")
    if class_id is not None and not (_whole(class_id) and class_id <= 255):
        raise ValueError("params.class_id makes the array the label of its files: one whole number from 1 to "
                         f"255, the class of every file of the array, got {class_id!r}. The urls do not say "
                         "what a picture shows: bind one array per class, each with the urls of that class's "
                         "files, and leave class_id out for the pictures themselves")
    files = _files(list(src.urls))
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(io, files)}")
    array = _Stack(io, files, (canvas[0], canvas[1]), class_id)
    array.picture(0, False)     # the first file is a picture this snippet reads, and fits
    return array
