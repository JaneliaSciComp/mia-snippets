"""Single-page TIFFs chosen by glob from the members of a zip (or from an HTTP directory, or listed one by one),
one file per z plane in plain name order (`zyx`), each plane one sample of its file. Among them the single-page
Zeiss LSM files that tifffile's LSM handling stops on with `IndexError: index out of range`.

Such a file (BBBC019 Init/images/*.tif, Software 'ZIF 1.81 MAR-93': a Zeiss scanner older than the LSM 510) is
an ordinary baseline TIFF that also carries tag 34412 (CZ_LSMINFO). tifffile takes the tag to mean an LSM 510
file, whose every image page is followed by a thumbnail page, and looks at a second page that this file does not
have. The snippet opens every file with that handling off (`is_lsm=False`) and reads the one page as the TIFF it
is.

The page of such a file holds the channels of the scan as samples (three planes under photometric RGB: here a
fluorescence channel, the transmitted-light image and a channel of zeros), which are separate images and not the
colours of one picture. An array is one of them, `params.sample`; without it a file of several samples raises
with what each sample of the file measures, which is what the choice is made from.

`open_array` reads the first file's tags; `read` reads, of each file it is asked for, the strips (or tiles) that
hold the rows, columns and sample asked for, and checks the file against the first.
"""
import logging
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-lsm-sample-zip-glob-i413"
LSM_TAG = 34412             # CZ_LSMINFO: a Zeiss LSM file
SOFTWARE_TAG = 305
BITS = (8, 16, 32, 64)      # whole-byte samples; a 1-bit mask is tiff-zip-member-bilevel-i335's
PHOTOMETRICS = ("MINISBLACK", "RGB")
OFFERED = 40                # folder and extension patterns an error lists before it only counts the rest
TEXT = 60                   # characters of a file's own text an error quotes


class _Layout(NamedTuple):
    """What the files of one array share."""
    height: int
    width: int
    dtype: np.dtype
    samples: int

    def __str__(self) -> str:
        return (f"{self.dtype} {self.height}x{self.width} (height x width), "
                f"{self.samples} sample{'s' if self.samples != 1 else ''} a pixel")


class _NoLsmInfo(logging.Filter):
    """Drops tifffile's log line about a CZ_LSMINFO block it cannot parse (that of these older files is not the
    LSM 510's): the snippet does not use the block, and the line reads like a failure in a job's log."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "CZ_LSMINFO" not in record.getMessage()


def _quoted(value: object) -> str:
    """A string a file states, safe for an error: printable ASCII only, cut short."""
    text = "".join(ch if " " <= ch <= "~" else "?" for ch in str(value).rstrip("\x00"))
    return repr(text[:TEXT] + ("..." if len(text) > TEXT else ""))


def _holds(page: tifffile.TiffPage, pages: int) -> str:
    """What a TIFF holds, for an error: its pages, the first page's layout and who wrote it."""
    samples = page.samplesperpixel
    stored = "" if samples == 1 else (", one plane per sample (planar)" if page.planarconfig == 2
                                      else ", interleaved (chunky)")
    cut = (f"tiles of {page.tilelength}x{page.tilewidth}" if page.is_tiled
           else f"strips of {page.rowsperstrip} row{'s' if page.rowsperstrip != 1 else ''}")
    depth = f", image depth {page.imagedepth}" if page.imagedepth != 1 else ""
    text = (f"a TIFF of {pages} page{'s' if pages != 1 else ''}, the first {page.dtype} "
            f"{page.imagelength}x{page.imagewidth} (height x width){depth}, {page.bitspersample} bits a sample, "
            f"{samples} sample{'s' if samples != 1 else ''} a pixel{stored}, photometric {page.photometric.name}, "
            f"compression {page.compression.name}, in {cut}")
    if LSM_TAG in page.tags:
        text += f"; a Zeiss LSM file (tag {LSM_TAG}, CZ_LSMINFO)"
    if SOFTWARE_TAG in page.tags:
        text += f"; Software {_quoted(page.tags[SOFTWARE_TAG].value)}"
    return text


@contextmanager
def _tiff(io: IO, url: str) -> Iterator[tifffile.TiffPage]:
    """The one page of the single-page TIFF at `url`, open for reading; any other file raises, saying what it
    holds. A file that can be read by range is read by range; a deflated zip member (or a server without Range)
    is staged whole."""
    handle: BinaryIO | None = None
    source: BinaryIO | Path
    try:
        handle = source = io.open(url)
    except NeedsFetch:
        source = io.fetch(url)
    log = logging.getLogger("tifffile")
    quiet = _NoLsmInfo()
    log.addFilter(quiet)
    try:
        # is_lsm=False: a single-page LSM file is read as the plain TIFF it also is (module docstring)
        with tifffile.TiffFile(source, is_lsm=False) as tif:
            pages = len(tif.pages)
            page = tif.pages[0]
            if not isinstance(page, tifffile.TiffPage):
                raise ValueError(f"{url}: the first page of the TIFF has no tags of its own")
            if (pages != 1 or page.imagedepth != 1 or page.dtype is None or page.dtype.kind not in "uif"
                    or page.bitspersample not in BITS or page.photometric.name not in PHOTOMETRICS
                    or page.is_subsampled or not page.imagelength or not page.imagewidth):
                more = ("; an LSM file of several pages (a stack, a time series, thumbnails) is tifffile's own "
                        "to read, as tiff-zip-member does" if LSM_TAG in page.tags and pages != 1 else "")
                raise ValueError(f"{url}: {_holds(page, pages)}. {NAME} reads single-page TIFFs of "
                                 f"{', '.join(map(str, BITS))} bits a sample, photometric "
                                 f"{' or '.join(PHOTOMETRICS)}, only{more}")
            yield page
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: tifffile cannot read it as a TIFF ({e}); the urls must stand for TIFFs only, so "
                         "end the glob in the files' extension and anchor it at their folder (a bare '*.tif' "
                         "also matches macOS sidecars such as '__MACOSX/images/._a.tif')") from None
    finally:
        log.removeFilter(quiet)
        if handle is not None:
            handle.close()


def _layout(page: tifffile.TiffPage) -> _Layout:
    return _Layout(int(page.imagelength), int(page.imagewidth), np.dtype(page.dtype).newbyteorder("="),
                   int(page.samplesperpixel))


def _span(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The part [lo, hi) of an axis of length n that `sel` reads, and `sel` restated for that part alone."""
    if not isinstance(sel, slice):
        i = range(n)[sel]           # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[sel]
    if not len(r):
        return 0, 0, slice(0, 0)
    lo, hi = min(r[0], r[-1]), max(r[0], r[-1]) + 1
    return lo, hi, slice(r.start - lo, r.stop - lo if r.step > 0 else None, r.step)


def _pixels(page: tifffile.TiffPage, url: str, sample: int, y: int | slice, x: int | slice) -> np.ndarray:
    """`[y, x]` of one sample of the page, decoding only the strips or tiles that hold it."""
    height, width, dtype, samples = _layout(page)
    y0, y1, ysel = _span(y, height)
    x0, x1, xsel = _span(x, width)
    planar = samples > 1 and page.planarconfig == 2
    plane, within = (sample, 0) if planar else (0, sample)      # the plane of segments, the sample inside one
    length, across_width = (page.tilelength, page.tilewidth) if page.is_tiled else (page.rowsperstrip, width)
    if length <= 0 or across_width <= 0:
        raise ValueError(f"{url}: the TIFF states {'tiles' if page.is_tiled else 'strips'} of "
                         f"{length}x{across_width} pixels")
    down, across = -(-height // length), -(-width // across_width)
    expected = down * across * (samples if planar else 1)
    if len(page.dataoffsets) != expected or len(page.databytecounts) != expected:
        raise ValueError(f"{url}: the TIFF lists {len(page.dataoffsets)} offsets and {len(page.databytecounts)} "
                         f"byte counts of {'tiles' if page.is_tiled else 'strips'} where its tags make it "
                         f"{expected} ({down} down, {across} across"
                         f"{f', {samples} planes' if planar else ''})")
    out = np.zeros((y1 - y0, x1 - x0), dtype)
    filled = 0
    fh = page.parent.filehandle
    for row in range(y0 // length, -(-y1 // length)):
        for col in range(x0 // across_width, -(-x1 // across_width)):
            index = (plane * down + row) * across + col
            count = int(page.databytecounts[index])
            fh.seek(int(page.dataoffsets[index]))
            data = fh.read(count)
            if not count or len(data) != count:
                raise ValueError(f"{url}: {'tile' if page.is_tiled else 'strip'} {index} of the TIFF is {count} "
                                 f"bytes at offset {int(page.dataoffsets[index])}, of which the file holds "
                                 f"{len(data)}")
            segment, where, _ = page.decode(data, index)
            top, left = row * length, col * across_width
            if segment is None or tuple(where[:4]) != (plane, 0, top, left) or segment.ndim != 4:
                raise ValueError(f"{url}: {'tile' if page.is_tiled else 'strip'} {index} of the TIFF decodes to "
                                 f"{None if segment is None else segment.shape} at {tuple(where)}, expected at "
                                 f"sample plane {plane}, row {top}, column {left}")
            part = segment[0, :height - top, :width - left, within]     # a tile may reach past the image
            a, b = max(top, y0), min(top + part.shape[0], y1)
            c, d = max(left, x0), min(left + part.shape[1], x1)
            out[a - y0:b - y0, c - x0:d - x0] = part[a - top:b - top, c - left:d - left]
            filled += max(b - a, 0) * max(d - c, 0)
    if filled != out.size:
        raise ValueError(f"{url}: the {'tiles' if page.is_tiled else 'strips'} of the TIFF hold {filled} of the "
                         f"{out.size} pixels of rows {y0}..{y1 - 1}, columns {x0}..{x1 - 1}")
    return out[ysel, xsel]


def _measured(page: tifffile.TiffPage, url: str) -> str:
    """What each sample of a file holds, for the error `params.sample` is chosen from."""
    samples = int(page.samplesperpixel)
    planes = [_pixels(page, url, s, slice(None), slice(None)) for s in range(samples)]
    lines = []
    for s, a in enumerate(planes):
        lo, hi = a.min().item(), a.max().item()
        same = [t for t in range(s) if np.array_equal(planes[t], a)]
        lines.append(f"sample {s} " + (f"is {lo} everywhere" if lo == hi else
                                       f"holds {lo}..{hi}, mean {float(a.mean()):.4g}")
                     + (f" (equal to sample {same[0]})" if same and lo != hi else ""))
    return "; ".join(lines)


def _choices(page: tifffile.TiffPage, url: str, sample: int | None) -> str:
    """The error for a `params.sample` that is missing or does not fit the first file."""
    samples = int(page.samplesperpixel)
    holds = _holds(page, 1)
    if samples == 1:
        return (f"params.sample {sample} is given and {url} holds one sample a pixel ({holds}): leave "
                "params.sample out")
    got = "it is not given" if sample is None else f"got {sample}"
    return (f"{url} holds {samples} samples a pixel ({holds}) and an array of {NAME} is one of them: set "
            f"params.sample to one of {', '.join(map(str, range(samples)))} ({got}). In this file "
            f"{_measured(page, url)}. The samples of a microscope's file are its channels, separate images (the "
            "transmitted-light image beside a fluorescence channel, an unused channel of zeros), not the red, "
            "green and blue of one picture; where they are a colour picture, tiff-rgb-zip-sizes-glob-i412 reads "
            "them as a c axis")


class _Stack:
    axes = "zyx"                # z is there for one file too: a stack of separate images in name order, not depth
    access = "plane"            # one file per plane; a deflated zip member is staged whole whatever the region
    voxel_size_nm = None        # resolution tags of such files are a print size; the CZ_LSMINFO block is not read

    def __init__(self, io: IO, urls: list[str], layout: _Layout, sample: int | None):
        self._io, self._urls, self._layout, self._sample = io, urls, layout, sample
        self.shape = (len(urls), layout.height, layout.width)
        self.dtype = layout.dtype

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, y, x = (region.get(k, slice(None)) for k in "zyx")
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z], y, x)     # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(len(self._urls))[z]]
        if planes:
            return np.stack(planes)
        blank = np.empty(self.shape[1:], self.dtype)[y, x]          # an empty z range, as numpy
        return np.empty((0, *blank.shape), self.dtype)

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """`[y, x]` of the array's sample of file k, which must be laid out as the first file is."""
        url = self._urls[k]
        with _tiff(self._io, url) as page:
            if _layout(page) != self._layout:
                raise ValueError(f"{url}: {_holds(page, 1)}; the array's first file ({self._urls[0]}) is "
                                 f"{self._layout}. The files of one array share height, width, type and number "
                                 "of samples: narrow the glob to the files of one kind and bind the others in "
                                 "an array of their own")
            return _pixels(page, url, self._sample or 0, y, x)


def _offers(names: list[str]) -> str:
    """What a zip or directory holds, short enough for an error: its files counted by folder and extension."""
    count: Counter[str] = Counter()
    sidecars = 0
    for n in names:
        if n.endswith("/"):
            continue
        if n.startswith("__MACOSX/"):
            sidecars += 1
            continue
        folder, _, base = n.rpartition("/")
        count[f"{folder + '/' if folder else ''}*{'.' + base.rpartition('.')[2] if '.' in base[1:] else ''}"] += 1
    lines = [f"{pattern} ({count[pattern]})" for pattern in sorted(count)]
    more = [f"and {len(lines) - OFFERED} more"] if len(lines) > OFFERED else []
    mac = [f"and {sidecars} macOS sidecars under __MACOSX/, which are not images"] if sidecars else []
    return ", ".join(lines[:OFFERED] + more + mac)


def _files(urls: tuple[str, ...], io: IO) -> list[str]:
    """The array's files in plane order: each url expanded (a glob's files sorted by name as strings), in binding
    order."""
    files: list[str] = []
    for url in urls:
        try:
            files += io.expand(url)
        except ValueError as e:         # a glob that matches nothing: say what there is to match
            container = url.split("::", 1)[0]
            raise ValueError(f"{e}. {container} holds {_offers(io.list(container))}") from None
    if not files:
        raise ValueError(f"{NAME} needs at least one url: a glob over a zip's members such as "
                         "'<zip url>::Init/images/*.tif', or the files one by one")
    if len(set(files)) != len(files):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return files


def open_array(src: Source, io: IO) -> Array:
    sample = src.params.get("sample")
    if sample is not None and (isinstance(sample, bool) or not isinstance(sample, int) or sample < 0):
        raise ValueError(f"params.sample must be the 0-based index of one sample of the files, got {sample!r}")
    files = _files(src.urls, io)
    with _tiff(io, files[0]) as page:
        layout = _layout(page)
        if (sample is None) != (layout.samples == 1) or (sample is not None and sample >= layout.samples):
            raise ValueError(_choices(page, files[0], sample))
    return _Stack(io, files, layout, sample)
