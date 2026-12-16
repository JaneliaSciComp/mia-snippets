"""Single-page 8-bit RGB TIFFs of differing height and width, chosen by glob from the members of a zip (or from
an HTTP directory, or listed one by one), one file per z plane with red, green and blue as the c axis (`zcyx`,
uint8).

An array has one shape and the files may have several, and a file's height and width are in its TIFF header
only. Where the header is cheap (a stored member or a plain URL whose server takes ranges) it costs a block;
where the member is deflated it costs the whole file, because a deflated member cannot be read from the middle
and such TIFFs keep their directory after their pixels. So the binding says how the array gets its one shape:

- `params.size` [height, width]: every file of the array is that size, each plane exactly its file. Open reads
  no file. `read` checks each file it reads and raises on another size, stating it; such a file is named in
  `params.skip` and bound in an array of its own.
- `params.measure: true`: open reads the header of every file and takes the one size they share; where they
  differ it raises with every size, its number of files and their names.
- `params.canvas` [height, width]: every file, unchanged in the centre of a plane of that size with 0 around it.
  Open reads no file; a file larger than the canvas raises at read.

`read` takes the files of the planes it is asked for, each whole (a file is one plane).
"""
from collections import Counter
from io import BytesIO
from pathlib import Path
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

LISTED = 12         # sizes, or file names of one size, an error lists
CHOICES = ("size", "measure", "canvas")

Size = tuple[int, int]      # (height, width)


def _name(url: str) -> str:
    """The file name of a plain or member url: what follows its last `/` (or the `::` of a top-level member)."""
    return url.rsplit("/", 1)[-1].rsplit("::", 1)[-1]


def _page(tif: tifffile.TiffFile, url: str) -> tifffile.TiffPage:
    """The one page of a single-page 8-bit RGB TIFF; any other file raises, saying what it holds."""
    pages = len(tif.pages)
    page = tif.pages[0]
    if (pages != 1 or page.axes not in ("YXS", "SYX") or page.samplesperpixel != 3 or page.dtype != np.uint8
            or page.photometric != tifffile.PHOTOMETRIC.RGB):
        raise ValueError(f"{url}: a TIFF of {pages} page{'s' if pages != 1 else ''}, the first {page.dtype} "
                         f"{page.axes} {tuple(page.shape)}, photometric {page.photometric.name}; this snippet reads "
                         "single-page 8-bit RGB TIFFs (three samples per pixel) only")
    return page


def _tiff(io: IO, url: str, pixels: bool) -> tuple[Size, np.ndarray | None]:
    """(height, width) of the TIFF at `url` from its header and, with `pixels`, its samples as (3, Y, X).

    A file that can be read by range gives its header for the blocks that hold it; a deflated zip member (or a
    server without Range) is staged whole, which is also what its pixels cost."""
    handle: BinaryIO | None = None
    source: BinaryIO | Path
    try:
        handle = io.open(url)
        source = BytesIO(handle.read()) if pixels else handle
    except NeedsFetch:
        source = io.fetch(url)
    try:
        with tifffile.TiffFile(source) as tif:
            page = _page(tif, url)
            size = (int(page.imagelength), int(page.imagewidth))
            a = page.asarray() if pixels else None
            planar = page.axes == "SYX"
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: not a TIFF file ({e}); the urls must stand for TIFFs only, so end the glob in "
                         "the files' extension (a bare '*' also matches e.g. .DS_Store)") from None
    finally:
        if handle is not None:
            handle.close()
    if a is None:
        return size, None
    a = np.asarray(a)
    if a.shape != ((3, *size) if planar else (*size, 3)):
        raise ValueError(f"{url}: the page decodes as {a.shape} where its header states {size[0]}x{size[1]} "
                         "(height x width) of three samples")
    return size, np.ascontiguousarray(a if planar else np.moveaxis(a, 2, 0))


class _Pictures:
    axes = "zcyx"
    dtype = np.dtype(np.uint8)
    access = "plane"            # one file per z plane: any y/x region of it costs the file
    voxel_size_nm = None        # the resolution tags of such files (72 dpi) are a print size, not a pixel size

    def __init__(self, io: IO, urls: list[str], plane: Size, how: str):
        self._io, self._urls, self._plane_size, self._how = io, urls, plane, how   # how: one of CHOICES
        self._plane_shape = (3, *plane)
        self.shape = (len(urls), *self._plane_shape)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes share it

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "cyx")      # within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z])[idx]      # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as (3, Y, X): file k itself, or with a canvas file k in the centre of zeros."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url = self._urls[k]
        (h, w), plane = _tiff(self._io, url, pixels=True)
        H, W = self._plane_size
        if self._how == "canvas":
            if h > H or w > W:
                raise ValueError(f"{url}: the file is {h}x{w} (height x width), larger than params.canvas {H}x{W}; "
                                 "nothing is cropped, so give a canvas that holds the largest file of the array")
            y, x = (H - h) // 2, (W - w) // 2
            img, plane = plane, np.zeros(self._plane_shape, self.dtype)
            plane[:, y:y + h, x:x + w] = img
        elif (h, w) != (H, W):
            stated = f"params.size {H}x{W}" if self._how == "size" else f"the {H}x{W} open measured"
            raise ValueError(f"{url}: the file is {h}x{w} (height x width), not {stated}. An array holds files of "
                             f"one size: name this file in params.skip ({_name(url)!r}) and bind it in an array of "
                             f"its own (its url, size [{h}, {w}]), which adds nothing to a picture; or give every "
                             "plane a params.canvas, which puts 0 around the smaller files")
        self._last = (k, plane)
        return plane


def _files(urls: tuple[str, ...], io: IO, skip: list[str]) -> list[str]:
    """The array's files in plane order: each url expanded (a glob's files sorted by name) in binding order, minus
    the files `skip` names."""
    files = [u for url in urls for u in io.expand(url)]
    if len(set(files)) != len(files):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    for s in skip:
        hits = sum(_name(u) == s for u in files)
        if hits != 1:
            what = ("is the name of several files of this array; bind one folder per array, so that a name is "
                    "one file") if hits else (f"is not the name (the part after the last /) of any of the "
                                              f"{len(files)} files of this array, e.g. {_name(files[0])!r}")
            raise ValueError(f"params.skip {s!r} {what}")
    kept = [u for u in files if _name(u) not in skip]
    if not kept:
        raise ValueError("params.skip leaves the array no file")
    return kept


def _offered(urls: list[str], sizes: list[Size]) -> str:
    """What measured files offer `size`, `skip` and `canvas`: each size with its number of files and their names,
    the most frequent first, and the canvas that holds them all with the share of it that would be fill."""
    count = Counter(sizes)
    names: dict[Size, list[str]] = {}
    for u, s in zip(urls, sizes):
        names.setdefault(s, []).append(_name(u))
    order = sorted(count, key=lambda s: (-count[s], s))

    def line(s: Size) -> str:
        shown = ", ".join(names[s][:LISTED]) + (f", and {count[s] - LISTED} more" if count[s] > LISTED else "")
        return f"[{s[0]}, {s[1]}] has {count[s]} ({shown})"

    listed = "; ".join(line(s) for s in order[:LISTED])
    if len(order) > LISTED:
        listed += f"; and {len(order) - LISTED} more sizes"
    H, W = max(s[0] for s in sizes), max(s[1] for s in sizes)
    fill = 1 - sum(h * w for h, w in sizes) / (len(sizes) * H * W)
    return (f"the {len(urls)} files have {len(order)} different sizes [height, width]: {listed}. The canvas that "
            f"holds them all is [{H}, {W}], of which {fill:.0%} would be fill")


def _pair(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    size, canvas, measure, skip = p.get("size"), p.get("canvas"), p.get("measure", False), p.get("skip")
    for key, value in (("size", size), ("canvas", canvas)):
        if value is not None and not _pair(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if not isinstance(measure, bool):
        raise ValueError(f"params.measure must be true or false, got {measure!r}")
    if skip is not None and not (isinstance(skip, list) and all(isinstance(s, str) and s for s in skip)
                                 and len(set(skip)) == len(skip)):
        raise ValueError(f"params.skip must be a list of different file names, got {skip!r}")
    files = _files(src.urls, io, skip or [])
    chosen = [key for key, given in zip(CHOICES, (size is not None, measure, canvas is not None)) if given]
    if len(chosen) != 1:
        got = f"params.{' and params.'.join(chosen)} are given together" if chosen else "none is given"
        raise ValueError(f"an array has one shape, and the binding says how with exactly one of params.size, "
                         f"params.measure and params.canvas; {got}. The urls stand for {len(files)} files (the first "
                         f"is {_name(files[0])}) whose heights and widths are in their TIFF headers. measure: true "
                         "has open read every header and state the sizes found, which costs each file whole where "
                         "it is a deflated zip member: use it on the few files a test binding names. size "
                         "[height, width] says every file is that size (open reads none, read checks each); canvas "
                         "[height, width] puts every file in the centre of a plane of that size with 0 around it")
    if size is not None:
        return _Pictures(io, files, (size[0], size[1]), "size")
    if canvas is not None:
        return _Pictures(io, files, (canvas[0], canvas[1]), "canvas")
    sizes = [_tiff(io, u, pixels=False)[0] for u in files]
    if len(set(sizes)) != 1:
        raise ValueError(f"the files differ in size and an array has one shape: {_offered(files, sizes)}. Give "
                         "params.size the size of most files, name the files of every other size in params.skip "
                         "and bind those in arrays of their own, which adds nothing to a picture; or give that "
                         "canvas as params.canvas, which puts 0 around every smaller file")
    return _Pictures(io, files, sizes[0], "measure")
