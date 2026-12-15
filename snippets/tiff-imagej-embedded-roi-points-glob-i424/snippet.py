"""A set of single-image TIFFs, or the ImageJ point ROIs those same TIFFs carry inside them, from zip members or
directory files chosen by glob (or listed one by one), stacked along z, one image per plane.

An image is the first series of its TIFF, one page of grey (`zyx`) or colour samples (`zcyx`, an RGB page as three
`c` planes); further series are read past only when they are smaller copies (a thumbnail). ImageJ saves the
selection that is active on an image into the TIFF itself: the `roi ` entry of its private IJMetadata tag (50839)
holds the bytes a `.roi` file would. With `params.content: points` the array is that selection of every file, a
point or multi-point ROI (type 10), marked on the file's own y, x grid: the pixel holding a point is the point's
1-based number in its file, every other pixel 0, one file per z plane in the order of the urls, so that it pairs
with the image array bound with the same urls (`zyx` also where the images are `zcyx`).

No ImageJ ROI library is on the harness allowlist, so the ROI is parsed here: its 64-byte big-endian header and
the coordinate block after it (shorts relative to the bounding box, then floats when the ROI has sub-pixel
resolution). No pixel is decoded at open. The plain image form reads the first file's header there; the points
form, and the image form that leaves out the files without points, read every file's header, so that a file
without a ROI is known before any plane is asked for. `read` opens the file of each image plane it is asked for,
and of an uncompressed page in strips it gets only the bytes of the rows asked for; a points plane costs nothing
more than the open did.
"""
import math
import struct
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

Region = dict[str, int | slice]
Point = tuple[float, float]             # x, y in image pixels, from the image's upper left corner

IJ_METADATA = 50839                     # ImageJ's private tag: Info, Labels, Ranges, LUTs, Plot, ROI, Overlays, ...
ROI_TYPES = {0: "polygon", 1: "rectangle", 2: "oval", 3: "line", 4: "freeline", 5: "polyline", 6: "noRoi",
             7: "freehand", 8: "traced", 9: "angle", 10: "point"}
ROI_POINT = 10
ROI_HEADER = 64                         # bytes before the coordinates
SUB_PIXEL = 128                         # header option bit: float coordinates follow the integer ones
LABEL = np.dtype("uint32")
MAX_RADIUS = 64
# The units ImageJ writes for a calibration someone set or a microscope format gave. 'inch' and 'cm' are not
# among them: ImageJ takes those from a TIFF's ResolutionUnit, which states a print size.
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3, "micron": 1e3, "microns": 1e3,
      "micrometer": 1e3, "mm": 1e6}


class _Header(NamedTuple):
    """What one TIFF's tags say; no pixel is decoded for it."""
    shape: tuple[int, ...]              # (Y, X) or (C, Y, X), as `_image` returns the file
    dtype: np.dtype
    voxel: dict[str, float] | None      # nm per pixel along y and x, when the file is calibrated
    entries: list[str]                  # the names of the entries of its IJMetadata tag
    roi: bytes | None                   # the `roi ` entry: the active selection, as a .roi file holds one


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _page(tif: tifffile.TiffFile, url: str) -> tifffile.TiffPage:
    """The page of the file's image: its first series, one page with axes YX or YXS. Any further series must be
    smaller in y and x (a thumbnail), so that no second image of the file is passed over unseen."""
    series = tif.series
    first = series[0] if series else None
    if first is None or len(first.pages) != 1 or first.axes not in ("YX", "YXS"):
        found = [f"{s.axes!r} {tuple(s.shape)} in {len(s.pages)} page(s)" for s in series[:8]]
        raise ValueError(f"{url}: series 0 of the TIFF must be one page with axes YX or YXS (RGB); the file has "
                         f"{len(series)} series: {found}")
    for n, s in enumerate(series[1:], 1):
        size = dict(zip(s.axes, s.shape))
        if not (size.get("Y", math.inf) < first.shape[0] and size.get("X", math.inf) < first.shape[1]):
            raise ValueError(f"{url}: series {n} of the TIFF is {s.axes!r} {tuple(s.shape)}, not a smaller copy of "
                             f"series 0 {first.axes!r} {tuple(first.shape)}; this snippet reads one image per file")
    return first.pages[0]


def _voxel_size(tif: tifffile.TiffFile, page: tifffile.TiffPage) -> dict[str, float] | None:
    """ImageJ's calibration: the unit its ImageDescription names and pixels per unit in X/YResolution. None when
    the unit is not a length someone calibrated (absent, 'pixel', 'inch', 'cm') or a resolution is missing."""
    unit = (tif.imagej_metadata or {}).get("unit") if tif.is_imagej else None
    if not isinstance(unit, str) or unit not in NM:
        return None
    out: dict[str, float] = {}
    for axis, name in (("y", "YResolution"), ("x", "XResolution")):
        value = page.tags[name].value if name in page.tags else None
        if not isinstance(value, tuple) or len(value) != 2 or not value[0] > 0 or not value[1] > 0:
            return None
        out[axis] = value[1] / value[0] * NM[unit]
    return out


def _header(tif: tifffile.TiffFile, url: str) -> _Header:
    page = _page(tif, url)
    shape = tuple(int(n) for n in page.shape)
    tag = page.tags.get(IJ_METADATA)
    entries = tag.value if tag is not None and isinstance(tag.value, dict) else {}
    roi = entries.get("ROI")
    if isinstance(roi, (list, tuple)):          # tifffile lists an entry type the tag holds more than once
        if len(roi) != 1:
            raise ValueError(f"{url}: the TIFF's ImageJ metadata holds {len(roi)} ROI entries; ImageJ writes one, "
                             "the active selection")
        roi = roi[0]
    return _Header(shape[2:] + shape[:2] if page.axes == "YXS" else shape, np.dtype(page.dtype).newbyteorder("="),
                   _voxel_size(tif, page), sorted(str(k) for k in entries), None if roi is None else bytes(roi))


def _same_voxel(a: dict[str, float] | None, b: dict[str, float] | None) -> bool:
    if a is None or b is None:
        return a is b
    return all(math.isclose(a[k], b[k], rel_tol=1e-6) for k in "yx")


def _rows(fh: BinaryIO, tif: tifffile.TiffFile, page: tifffile.TiffPage, lo: int, hi: int, url: str) -> np.ndarray:
    """Rows lo..hi-1 of a page as stored, (hi - lo, X) or (hi - lo, X, S), in native byte order. A page in strips
    costs the strips of those rows: of an uncompressed strip only the bytes of the rows themselves are read, a
    compressed one is read and decoded. A page in tiles is decoded whole. (`_page` has refused a page whose samples
    are in separate planes, so the samples of a row lie together.)"""
    cell = tuple(int(n) for n in page.shape[1:])
    dtype = np.dtype(page.dtype).newbyteorder("=")
    if lo >= hi:
        return np.empty((0,) + cell, dtype)
    if page.is_tiled:
        return np.asarray(page.asarray())[lo:hi].astype(dtype, copy=False)
    ny = int(page.shape[0])
    rps = min(int(page.rowsperstrip), ny)
    row_bytes = int(np.prod(cell)) * dtype.itemsize
    plain = (page.compression == 1 and page.predictor == 1 and page.fillorder == 1 and dtype.kind in "uif"
             and page.bitspersample == 8 * dtype.itemsize)
    parts = []
    for i in range(lo // rps, (hi - 1) // rps + 1):
        top = i * rps
        rows = min(top + rps, ny) - top                     # the rows this strip holds
        first, last = max(lo, top) - top, min(hi, top + rows) - top
        if plain and page.databytecounts[i] >= rows * row_bytes:
            fh.seek(page.dataoffsets[i] + first * row_bytes)
            data = fh.read((last - first) * row_bytes)
            if len(data) != (last - first) * row_bytes:
                raise ValueError(f"{url}: strip {i} ends after {len(data)} of the {(last - first) * row_bytes} "
                                 f"bytes of its rows {first}..{last - 1}; the file is cut short")
            stored = np.frombuffer(data, dtype.newbyteorder(tif.byteorder)).reshape((last - first,) + cell)
            parts.append(stored.astype(dtype))              # a copy: the bytes read are not writable
        else:
            fh.seek(page.dataoffsets[i])
            segment = page.decode(fh.read(page.databytecounts[i]), i)[0]        # (1, rows, X, samples)
            parts.append(np.asarray(segment).reshape((-1,) + cell)[first:last].astype(dtype, copy=False))
    return parts[0] if len(parts) == 1 else np.concatenate(parts)


def _roi_points(b: bytes, url: str) -> list[Point]:
    """The points of one ImageJ point / multi-point ROI as (x, y) in image pixels, in the ROI's own order: the
    floats of a ROI with sub-pixel resolution, else the bounding box corner plus each short, as ImageJ's RoiDecoder
    reads them. The counter block (which counter of the multi-point tool, which stack slice) is not read."""
    if len(b) < ROI_HEADER or b[:4] != b"Iout":
        raise ValueError(f"{url}: the ROI entry of the TIFF's ImageJ metadata is not an ImageJ ROI (it starts with "
                         f"{b[:4]!r} and has {len(b)} bytes)")
    version, kind = struct.unpack_from(">hB", b, 4)
    top, left, _bottom, _right, n = struct.unpack_from(">4hH", b, 8)
    options, = struct.unpack_from(">H", b, 50)
    if kind != ROI_POINT:
        raise ValueError(f"{url}: the ROI in the TIFF's ImageJ metadata is of type {kind} "
                         f"({ROI_TYPES.get(kind, 'unknown')}), not 10 (point / multi-point); this snippet marks "
                         "points only, so leave this file out of the urls")
    if n == 0:          # more than 65535 points: the count is in the 4 bytes after the short
        n, = struct.unpack_from(">i", b, 18)
    sub_pixel = bool(options & SUB_PIXEL) and version >= 222
    end = ROI_HEADER + (12 if sub_pixel else 4) * n
    if n < 0 or end > len(b):
        raise ValueError(f"{url}: the ROI's {n} points need {end} bytes, the entry has {len(b)}")
    if sub_pixel:
        xs = struct.unpack_from(f">{n}f", b, ROI_HEADER + 4 * n)
        ys = struct.unpack_from(f">{n}f", b, ROI_HEADER + 8 * n)
    else:               # ImageJ reads a negative short as 0
        xs = tuple(float(left + max(v, 0)) for v in struct.unpack_from(f">{n}h", b, ROI_HEADER))
        ys = tuple(float(top + max(v, 0)) for v in struct.unpack_from(f">{n}h", b, ROI_HEADER + 2 * n))
    return [(float(x), float(y)) for x, y in zip(xs, ys)]


def _roi_marks(header: _Header, url: str) -> list[Point]:
    """The points of a file's embedded ROI, each inside the image; none for a file without ROI entry. A point
    outside the image raises: the ROI was not drawn on this file's grid."""
    if header.roi is None:
        return []
    points = _roi_points(header.roi, url)
    ny, nx = header.shape[-2:]
    outside = [n for n, (x, y) in enumerate(points) if not (0 <= x < nx and 0 <= y < ny)]
    if outside:
        n = outside[0]
        raise ValueError(f"{url}: {len(outside)} of the {len(points)} points of the embedded ROI lie outside the "
                         f"image of {nx} x {ny} pixels (x by y), the first being point {n + 1} at x {points[n][0]}, "
                         f"y {points[n][1]}; the ROI was not drawn on this image's grid")
    return points


def _paint(shape: tuple[int, int], points: list[Point], radius: int, lo: int, hi: int) -> np.ndarray:
    """Rows lo..hi-1 of a (Y, X) plane of point numbers: point n (from 1) marks pixel (floor(y), floor(x)), where
    pixel (i, j) covers x in [j, j + 1) and y in [i, i + 1) from the upper left corner. With a radius every pixel
    whose centre is within it of a point's pixel is marked too, a pixel in reach of several points taking the
    nearest. Two points in one pixel: the later one is kept."""
    nx = shape[1]
    out = np.zeros((max(hi - lo, 0), nx), LABEL)
    if not points:
        return out
    xs = np.floor(np.array([p[0] for p in points])).astype(np.int64)
    ys = np.floor(np.array([p[1] for p in points])).astype(np.int64)
    ids = np.arange(1, len(points) + 1, dtype=LABEL)
    reach = range(-radius, radius + 1)
    offsets = [(dy, dx) for dy in reach for dx in reach if dy * dy + dx * dx <= radius * radius]
    for dy, dx in sorted(offsets, key=lambda o: -(o[0] ** 2 + o[1] ** 2)):  # farthest first, so the nearest stays
        yy, xx = ys + dy, xs + dx
        ok = (yy >= lo) & (yy < hi) & (xx >= 0) & (xx < nx)
        out[yy[ok] - lo, xx[ok]] = ids[ok]
    return out


class _Planes:
    """One file per z plane. Images: (Y, X) or (C, Y, X) per file, axes z[c]yx. Points: (Y, X), axes zyx.

    The points form, and the image form with `no_roi` 'skip', read every file's header at open (never a pixel):
    which files carry points decides what the array holds, and an array that opened reads on every plane. The
    plain image form reads the first file's header only and checks each other file when its plane is read."""

    def __init__(self, io: IO, urls: list[str], points: bool, no_roi: str | None, radius: int):
        self._io, self._points, self._radius = io, points, radius
        self._last: tuple[tuple[int, int, int], np.ndarray] | None = None   # the last rows made: (file, lo, hi)
        self._first = self._header(urls[0])
        self._checked = {urls[0]}
        self._marks: dict[str, list[Point]] = {}
        if points or no_roi == "skip":
            lacking = []
            for url in urls:
                header = self._first if url == urls[0] else self._header(url)
                self._check(url, header)
                self._marks[url] = _roi_marks(header, url)
                if not self._marks[url]:
                    lacking.append((url, header))
            if lacking and no_roi in (None, "error"):
                url, header = lacking[0]
                has = f"has the entries {header.entries}" if header.entries else "has no entry (no tag 50839)"
                raise ValueError(f"{len(lacking)} of the {len(urls)} TIFFs carry no point in their ImageJ metadata "
                                 f"(no ROI entry, or a point ROI without points): {[u for u, _ in lacking[:5]]}; "
                                 f"the first of them {has}. Set params.no_roi to 'empty' when such a file is an "
                                 "image with nothing to mark (its plane is then all 0), or to 'skip' here and on "
                                 "the image array bound with the same urls when what it shows was not marked "
                                 "(both arrays then leave these files out)")
            if no_roi == "skip":
                urls = [u for u in urls if self._marks[u]]
                if not urls:
                    raise ValueError(f"none of the {len(lacking)} TIFFs carries a point in its ImageJ metadata, "
                                     "so params.no_roi 'skip' leaves no file")
        self._urls = urls
        self._file_shape, self.dtype = (self._first.shape[-2:], LABEL) if points else self._first[:2]
        self.axes = "z" + ("c" if len(self._file_shape) == 3 else "") + "yx"
        self.shape = (len(urls),) + self._file_shape
        self.access = "plane"           # a plane is one file: a region of it costs that file's header and rows
        self.voxel_size_nm = self._first.voxel

    def read(self, region: Region) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region names axes {unknown}; this array's axes are {self.axes!r}")
        key = {a: region.get(a, slice(None)) for a in self.axes}
        inner = tuple(key[a] for a in self.axes[1:-2])      # c, when there is one
        files = range(len(self._urls))
        if isinstance(key["z"], slice):
            planes = [self._plane(k, inner, key["y"], key["x"]) for k in files[key["z"]]]
            if planes:
                return np.stack(planes)
            return np.empty((0,) + self._file_shape, self.dtype)[(slice(None),) + inner + (key["y"], key["x"])]
        return self._plane(files[key["z"]], inner, key["y"], key["x"])   # IndexError when out of range, like numpy

    def _plane(self, k: int, inner: tuple, y: int | slice, x: int | slice) -> np.ndarray:
        """Plane k indexed by ([c,] y, x): only the rows from the first to the last one asked for are made."""
        ny = self._file_shape[-2]
        if isinstance(y, slice):
            rows = range(ny)[y]
            lo, hi = (min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1) if rows else (0, 0)
            stop = rows.stop - lo
            within: int | slice = slice(rows.start - lo, stop if stop >= 0 else None, rows.step) if rows else slice(0)
        else:
            lo = range(ny)[y]           # IndexError when out of range, like numpy
            hi, within = lo + 1, 0
        if self._last is None or self._last[0] != (k, lo, hi):
            url = self._urls[k]
            rows_made = (_paint(self._file_shape, self._marks[url], self._radius, lo, hi) if self._points
                         else self._image(url, lo, hi))
            self._last = ((k, lo, hi), rows_made)
        return self._last[1][inner + (within, x)]

    def _header(self, url: str) -> _Header:
        with _file(self._io, url) as fh, tifffile.TiffFile(fh) as tif:
            return _header(tif, url)

    def _check(self, url: str, header: _Header) -> None:
        """Every file must be of the first one's grid: the array has one shape, dtype and voxel size. The points
        form asks for the same y and x only (it does not read the pixels)."""
        first = self._first
        if header.shape[-2:] != first.shape[-2:] or (not self._points and header[:2] != first[:2]):
            raise ValueError(f"{url}: {header.dtype} {header.shape}, not the first file's {first.dtype} "
                             f"{first.shape}; all files of one array must have one shape and dtype, so bind the "
                             "files of another as a second array")
        if not _same_voxel(header.voxel, first.voxel):
            raise ValueError(f"{url}: the TIFF's ImageJ calibration gives {header.voxel} nm per pixel, the first "
                             f"file's {first.voxel}; all files of one array must have one pixel size, so bind the "
                             "files of another as a second array")
        self._checked.add(url)

    def _image(self, url: str, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of one file's image, (hi - lo, X) or (C, hi - lo, X)."""
        with _file(self._io, url) as fh, tifffile.TiffFile(fh) as tif:
            if url not in self._checked:
                self._check(url, _header(tif, url))
            page = _page(tif, url)
            a = _rows(fh, tif, page, lo, hi, url)
            return np.ascontiguousarray(np.moveaxis(a, 2, 0)) if page.axes == "YXS" else a


def _expand(urls: list[str], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) as its matching files, sorted by name as `io.expand`
    sorts them; other urls pass through. The order of the urls is kept."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError("the urls name no file")
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    content, no_roi, radius = p.get("content"), p.get("no_roi"), p.get("radius")
    if content not in (None, "image", "points"):
        raise ValueError("params.content must be 'image' (the default: the TIFFs' pixels) or 'points' (the point "
                         f"ROI embedded in each TIFF's ImageJ metadata, as a label), got {content!r}")
    points = content == "points"
    if no_roi not in (None, "error", "empty", "skip"):
        raise ValueError(f"params.no_roi must be 'error' (the default), 'empty' or 'skip', got {no_roi!r}")
    if not points and no_roi not in (None, "skip"):
        raise ValueError(f"params.no_roi {no_roi!r} belongs to params.content 'points'; the images take 'skip' "
                         "only (leave out the files without points, as the points array bound with the same urls "
                         "and no_roi 'skip' does)")
    if not points and radius is not None:
        raise ValueError("params.radius belongs to params.content 'points'; drop it for the images")
    if radius is None:
        radius = 0
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= MAX_RADIUS:
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to {MAX_RADIUS}, got {radius!r}")
    return _Planes(io, _expand(list(src.urls), io), points, no_roi, radius)
