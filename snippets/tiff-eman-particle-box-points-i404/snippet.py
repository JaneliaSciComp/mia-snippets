"""EMAN particle .box files as points on the grid of the TIFF micrograph each was boxed on, and those micrographs.

A particle .box file is a headerless text table, one row per particle: `x y w h`, the corner and the size of the
particle's box in pixels of its micrograph. It names no image and states neither an image size nor which way x and
y lie on the stored image. So the image of a box file is found by the file's name (`params.image`, a path with
`{stem}`), the grid is read from that TIFF's header, and the binding says how x and y run (`x_runs`, `y_runs`).

The urls are the .box files in both forms: the points (default) and, with `read: image`, the micrographs the same
box files stand for, plane for plane.
"""
from typing import BinaryIO, Literal

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

RUNS = ("right", "left", "down", "up")   # along the columns: right, left; along the rows: down, up
ALONG_COLUMNS = ("right", "left")
MAX_BOX_BYTES = 1 << 22                  # a particle .box is a few kB; anything this large is not one
MAX_RADIUS = 1024
PARAMS = ("image", "read", "no_image", "count", "x_runs", "y_runs", "radius")
Region = dict[str, int | slice]
Box = tuple[int, int, int, int]          # x, y, w, h as the file writes them


def _first(names: list[str], n: int = 6) -> str:
    return ", ".join(names[:n]) + (", ..." if len(names) > n else "")


def _holds(io: IO, folder: str) -> tuple[str, list[str]]:
    """What a folder's index names, as text for an error, and its subfolders."""
    names = io.list(folder)
    folders = [n for n in names if n.endswith("/")]
    files = [n for n in names if not n.endswith("/")]
    return f"{folder} holds {len(folders)} folders ({_first(folders)}) and {len(files)} files ({_first(files)})", folders


def _folder_name(url: str) -> tuple[str, str]:
    """A file url as its folder (ending in /) and its name."""
    if "::" in url:
        raise ValueError(f"{url}: a member of an archive; this snippet finds a box file's image through HTTP "
                         "directory indexes, so the .box files are plain urls or `<dir url>/::<glob>`")
    folder, _, name = url.rpartition("/")
    if "://" not in folder or not name:
        raise ValueError(f"{url}: not the url of a file")
    return folder + "/", name


def _stem(name: str) -> str:
    return name.rsplit(".", 1)[0] if "." in name[1:] else name


def _up(folder: str, ups: int) -> str:
    """The folder `ups` levels above `folder`."""
    scheme, _, rest = folder.partition("://")
    host, _, path = rest.partition("/")
    parts = [p for p in path.split("/") if p]
    if ups > len(parts):
        raise ValueError(f"params.image climbs {ups} folders, {folder} has {len(parts)} above it")
    return f"{scheme}://{host}/" + "".join(p + "/" for p in parts[:len(parts) - ups])


def _template(image: object) -> tuple[int, list[str], int]:
    """params.image as the number of leading `../`, the path's segments and the index of the one with {stem}."""
    form = ("params.image is the path of a box file's image from the box file's own folder: leading '../' steps, "
            "then folder and file names with {stem} exactly once for the box file's name without its extension, "
            "and no wildcard, e.g. '../{stem}/FinalImage.tif' or '{stem}.tif'")
    if not isinstance(image, str):
        raise ValueError(f"{form}; got {image!r}")
    segs = image.split("/")
    ups = 0
    while segs and segs[0] == "..":
        segs, ups = segs[1:], ups + 1
    bad = (not segs or any(s in ("", ".", "..") for s in segs) or "://" in image or "::" in image
           or image.count("{stem}") != 1 or any(ch in image.replace("{stem}", "") for ch in "*?[]{}"))
    if bad:
        raise ValueError(f"{form}; got {image!r}")
    return ups, segs, next(i for i, s in enumerate(segs) if "{stem}" in s)


def _offer(io: IO, boxes: list[str]) -> str:
    """What lies around the box files, for the error of a missing params.image."""
    folder, name = _folder_name(boxes[0])
    stem = _stem(name)
    said, _ = _holds(io, folder)
    out = [f"the first of the {len(boxes)} box files is {name} (stem {stem!r}); {said}"]
    try:
        parent = _up(folder, 1)
    except ValueError:
        return out[0]
    said, folders = _holds(io, parent)
    out.append(said)
    if stem + "/" in folders:
        out.append(_holds(io, parent + stem + "/")[0] + f", so its files are '../{{stem}}/<file name>'")
    return "; ".join(out)


def _planes(src: Source, io: IO) -> list[tuple[str, str]]:
    """(box url, image url) of every plane, in the order of the urls: each glob's matches sorted by name."""
    boxes = [u for url in src.urls for u in io.expand(url)]
    if not boxes:
        raise ValueError("no urls: the urls are the .box files, plain or as `<dir url>/::<glob>`")
    if len(set(boxes)) != len(boxes):
        raise ValueError(f"the urls name a box file twice: {_first(sorted({u for u in boxes if boxes.count(u) > 1}))}")
    if src.params.get("image") is None:
        raise ValueError("params.image is needed: a .box file does not name its image. It is the path of a box "
                         "file's image from the box file's folder, with {stem} for the box file's name without "
                         f"its extension, e.g. '../{{stem}}/FinalImage.tif'. Here {_offer(io, boxes)}")
    ups, segs, j = _template(src.params["image"])
    no_image = src.params.get("no_image", "error")
    if no_image not in ("error", "leave_out"):
        raise ValueError(f"params.no_image is 'error' (default) or 'leave_out', not {no_image!r}")
    listings: dict[str, set[str]] = {}
    pairs: list[tuple[str, str]] = []
    missing: list[str] = []
    where = ""
    for box in boxes:
        folder, name = _folder_name(box)
        base = _up(folder, ups)
        where = base + "".join(s + "/" for s in segs[:j])
        if where not in listings:
            listings[where] = set(io.list(where))
        entry = segs[j].replace("{stem}", _stem(name)) + ("/" if j < len(segs) - 1 else "")
        if entry in listings[where]:
            pairs.append((box, base + "/".join(segs).replace("{stem}", _stem(name))))
        else:
            missing.append(name)
    images = [image for _, image in pairs]
    if len(set(images)) != len(images):
        twice = sorted({u for u in images if images.count(u) > 1})
        raise ValueError(f"two box files of one name stand for one image: {_first(twice)}")
    if not pairs:
        raise ValueError(f"no box file has an image at params.image {src.params['image']!r}: for {missing[-1]} that "
                         f"is {entry!r} in {where}, and {_holds(io, where)[0]}")
    if missing and no_image == "error":
        raise ValueError(f"{len(missing)} of {len(boxes)} box files have no image at params.image "
                         f"{src.params['image']!r} ({_first(missing, 20)}): no {'folder' if entry.endswith('/') else 'file'} "
                         f"of their name in {where}. List only the box files that have one, or set no_image: "
                         "leave_out, which leaves them out of this array (set it on the image array and on its "
                         "labels alike)")
    count = src.params.get("count")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count != len(pairs)):
        raise ValueError(f"params.count is {count!r}, the urls stand for {len(pairs)} planes ({len(boxes)} box "
                         f"files, {len(missing)} without an image): {_stem(_folder_name(pairs[0][0])[1])} to "
                         f"{_stem(_folder_name(pairs[-1][0])[1])}")
    return pairs


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:
        return open(io.fetch(url), "rb")


class _Page:
    """The one page of a single-page grey TIFF: its grid, its type and where its rows lie."""

    def __init__(self, io: IO, url: str) -> None:
        with _open(io, url) as fh, tifffile.TiffFile(fh) as tif:
            page = tif.pages[0]
            if len(tif.pages) != 1 or page.axes != "YX":
                raise ValueError(f"{url}: not a single-page grey TIFF: {len(tif.pages)} pages, the first with axes "
                                 f"{page.axes!r}, shape {page.shape}, {page.dtype}")
            self.shape: tuple[int, int] = (int(page.shape[0]), int(page.shape[1]))
            self.dtype = np.dtype(page.dtype)
            self.stored = self.dtype.newbyteorder(tif.byteorder)
            self.rows_per_strip = int(page.rowsperstrip or self.shape[0])
            self.offsets = np.asarray(page.dataoffsets, dtype=np.int64)
            self.counts = np.asarray(page.databytecounts, dtype=np.int64)
            strips = -(-self.shape[0] // self.rows_per_strip)
            rows = np.minimum(self.rows_per_strip, self.shape[0] - np.arange(strips) * self.rows_per_strip)
            # rows that can be cut out of the file as they are stored: uncompressed strips of whole samples
            self.by_range = bool(
                page.compression == 1 and not page.is_tiled and page.fillorder == 1
                and page.bitspersample == 8 * self.dtype.itemsize and len(self.offsets) == strips
                and len(self.counts) == strips
                and np.array_equal(self.counts, rows * self.shape[1] * self.dtype.itemsize))

    def rows(self, io: IO, url: str, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of the page. Uncompressed strips are read by range, only those of these rows; any other
        page is decoded whole."""
        if hi <= lo:
            return np.empty((0, self.shape[1]), self.dtype)
        with _open(io, url) as fh:
            if not self.by_range:
                with tifffile.TiffFile(fh) as tif:
                    return np.asarray(tif.pages[0].asarray())[lo:hi]
            first, last = lo // self.rows_per_strip, (hi - 1) // self.rows_per_strip
            off, cnt = self.offsets[first:last + 1], self.counts[first:last + 1]
            if np.array_equal(off[1:], off[:-1] + cnt[:-1]):          # one run of bytes
                runs = [(int(off[0]), int(cnt.sum()))]
            else:
                runs = [(int(o), int(c)) for o, c in zip(off, cnt)]
            parts = []
            for start, length in runs:
                fh.seek(start)
                data = fh.read(length)
                if len(data) != length:
                    raise ValueError(f"{url}: {len(data)} of {length} bytes at offset {start}: the file is cut short")
                parts.append(data)
        block = np.frombuffer(b"".join(parts), self.stored).reshape(-1, self.shape[1])
        skip = lo - first * self.rows_per_strip
        return block[skip:skip + hi - lo].astype(self.dtype)


def _boxes(io: IO, url: str) -> list[Box]:
    """The rows of a particle .box file, in file order."""
    with _open(io, url) as fh:
        data = fh.read(MAX_BOX_BYTES + 1)
    if len(data) > MAX_BOX_BYTES:
        raise ValueError(f"{url}: more than {MAX_BOX_BYTES} bytes, not a particle .box file")
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not an EMAN .box text file: starts {data[:16]!r}") from None
    out: list[Box] = []
    for n, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        try:
            row = [int(f) for f in fields]
        except ValueError:
            raise ValueError(f"{url} line {n}: not whole numbers: {line[:80]!r}; a particle box row is 'x y w h'") from None
        if len(row) != 4:
            raise ValueError(f"{url} line {n}: {len(row)} columns, a particle box row has 4 (x y w h): {line[:80]!r}"
                             + ("; rows with a fifth column of -1 and -2 are helix boxes, another snippet's"
                                if len(row) == 5 else ""))
        if row[2] < 1 or row[3] < 1:
            raise ValueError(f"{url} line {n}: a box of {row[2]} x {row[3]} pixels: {line[:80]!r}")
        out.append((row[0], row[1], row[2], row[3]))
    return out


def _extent(boxes: list[Box]) -> str:
    x, y, w, h = (np.array(v) for v in zip(*boxes))
    sizes = sorted({(int(a), int(b)) for a, b in zip(w, h)})
    return (f"{len(boxes)} boxes, corners x {x.min()}..{x.max()} and y {y.min()}..{y.max()}, far edges x + w up to "
            f"{(x + w).max()} and y + h up to {(y + h).max()}, sizes w x h "
            + _first([f"{a} x {b}" for a, b in sizes]))


def _fits(boxes: list[Box], shape: tuple[int, int]) -> str:
    """Which of the two ways of laying x and y on the image keep every box inside it (a flip changes nothing)."""
    x, y, w, h = (np.array(v) for v in zip(*boxes))
    lo = min(x.min(), y.min()) >= 0
    columns = bool(lo and (x + w).max() <= shape[1] and (y + h).max() <= shape[0])
    rows = bool(lo and (x + w).max() <= shape[0] and (y + h).max() <= shape[1])
    say = {True: "every box lies inside the image", False: "boxes reach outside the image"}
    return (f"with x along the columns (x_runs right or left, y_runs down or up) {say[columns]}; with x along the "
            f"rows (x_runs down or up, y_runs right or left) {say[rows]}")


class _Array:
    """z = the box files that have an image, in url order: their micrographs, or their particles' centres."""

    access: Literal["chunk", "plane", "file"] = "plane"
    axes = "zyx"
    voxel_size_nm = None     # a .box states none, and the TIFFs' resolution tags are a print size, not the pixel's

    def __init__(self, src: Source, io: IO) -> None:
        unknown = sorted(set(src.params) - set(PARAMS))
        if unknown:
            raise ValueError(f"unknown params {unknown}; this snippet's are {list(PARAMS)}")
        self._io = io
        read = src.params.get("read", "points")
        if read not in ("points", "image"):
            raise ValueError(f"params.read is 'points' (default: the particles' centres, a label) or 'image' (the "
                             f"micrographs of the same box files), not {read!r}")
        self._image = read == "image"
        self._pairs = _planes(src, io)
        self._pages: dict[int, _Page] = {}
        self._rows: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        first = self._page(0)
        self._grid = first.shape
        self.shape: tuple[int, ...] = (len(self._pairs),) + first.shape
        points_only = [p for p in ("x_runs", "y_runs", "radius") if src.params.get(p) is not None]
        if self._image:
            if points_only:
                raise ValueError(f"params {points_only} place the points; an array with read: image takes only "
                                 "image, no_image and count")
            self.dtype = first.dtype
            return
        self.dtype = np.dtype(np.uint16)
        self._x, self._y = src.params.get("x_runs"), src.params.get("y_runs")
        ok = (self._x in RUNS and self._y in RUNS
              and (self._x in ALONG_COLUMNS) != (self._y in ALONG_COLUMNS))
        if not ok:
            box = self._pairs[0][0]
            first_boxes = _boxes(io, box)
            raise ValueError(
                f"params.x_runs and params.y_runs are needed, got {self._x!r} and {self._y!r}: a .box file does not "
                "say how its x and y lie on the stored image. Each is the direction in which the coordinate grows "
                "on the image as the TIFF stores it, row 0 at the top: 'right' or 'left' along the columns, 'down' "
                "or 'up' along the rows, one of them along the columns and the other along the rows. The image is "
                f"{self._grid[0]} rows by {self._grid[1]} columns; {box} has {_extent(first_boxes)}: "
                f"{_fits(first_boxes, self._grid)}. Between the choices that fit, look at the pixels: bind "
                "each, with a radius, and see on which the marks lie on the particles (EMAN itself counts x to "
                "the right and y from the bottom row: right and up, where the TIFF stores the image as EMAN saw it)")
        radius = src.params.get("radius", 0)
        if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= MAX_RADIUS:
            raise ValueError(f"params.radius is a whole number of pixels from 0 (default: the centre's pixel only) "
                             f"to {MAX_RADIUS}, not {radius!r}")
        self._radius = radius

    def _page(self, k: int) -> _Page:
        """The header of plane k's image, which must have the first image's grid (and type, when it is read)."""
        if k not in self._pages:
            page = _Page(self._io, self._pairs[k][1])
            if k and (page.shape != self._grid or (self._image and page.dtype != self.dtype)):
                raise ValueError(f"{self._pairs[k][1]}: {page.dtype} {page.shape}, not the {self._pages[0].dtype} "
                                 f"{self._grid} of the first image {self._pairs[0][1]}; the images of one array "
                                 "have one shape and dtype, so bind the box files of the others as a second array")
            self._pages[k] = page
        return self._pages[k]

    def _centres(self, k: int) -> tuple[np.ndarray, np.ndarray]:
        """(row, column) of the pixel that holds each box's centre in plane k, in file order."""
        if k not in self._rows:
            ny, nx = self._page(k).shape
            box = self._pairs[k][0]
            boxes = _boxes(self._io, box)
            if len(boxes) > np.iinfo(self.dtype).max:
                raise ValueError(f"{box}: {len(boxes)} boxes, more than {self.dtype} numbers")
            cx = np.array([x + w // 2 for x, _, w, _ in boxes], dtype=np.int64)
            cy = np.array([y + h // 2 for _, y, _, h in boxes], dtype=np.int64)
            put = {"right": lambda v: v, "left": lambda v: nx - 1 - v, "down": lambda v: v, "up": lambda v: ny - 1 - v}
            a, b = put[self._x](cx), put[self._y](cy)
            rows, cols = (b, a) if self._x in ALONG_COLUMNS else (a, b)
            out = (rows < 0) | (rows >= ny) | (cols < 0) | (cols >= nx)
            if out.any():
                n = int(np.flatnonzero(out)[0])
                raise ValueError(
                    f"{box}: the centres of {int(out.sum())} of its {len(boxes)} boxes lie outside the {ny} rows by "
                    f"{nx} columns of {self._pairs[k][1]} with x_runs {self._x} and y_runs {self._y}, the first "
                    f"row {n + 1}: {' '.join(map(str, boxes[n]))}. The file has {_extent(boxes)}: "
                    f"{_fits(boxes, (ny, nx))}. Either x and y lie the other way, or the boxes were made on "
                    "another image")
            self._rows[k] = (rows, cols)
        return self._rows[k]

    def _points(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1-1, columns x0..x1-1 of plane k: each box's 1-based row number at its centre, 0 elsewhere."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        r = self._radius
        best = np.full(out.shape, r * r, np.int32) if r else None
        for n, (row, col) in enumerate(zip(*(v.tolist() for v in self._centres(k))), 1):
            a0, a1, b0, b1 = max(row - r, y0), min(row + r + 1, y1), max(col - r, x0), min(col + r + 1, x1)
            if a0 >= a1 or b0 >= b1:
                continue
            if best is None:
                out[row - y0, col - x0] = n          # two centres in one pixel: the later row
                continue
            d2 = (np.arange(a0, a1)[:, None] - row) ** 2 + (np.arange(b0, b1)[None, :] - col) ** 2
            near = best[a0 - y0:a1 - y0, b0 - x0:b1 - x0]
            hit = d2 <= near                         # in the disc, and no earlier centre nearer; ties: the later row
            near[hit] = d2[hit]
            out[a0 - y0:a1 - y0, b0 - x0:b1 - x0][hit] = n
        return out

    def _pixels(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        return self._page(k).rows(self._io, self._pairs[k][1], y0, y1)[:, x0:x1]

    def read(self, region: Region) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region names axes {unknown}; this array's axes are {self.axes!r}")
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        y0, y1, in_y = _span(y, self.shape[1])
        x0, x1, in_x = _span(x, self.shape[2])
        make = self._pixels if self._image else self._points
        planes = range(self.shape[0])
        if isinstance(z, slice):
            out = [make(k, y0, y1, x0, x1)[in_y, in_x] for k in planes[z]]
            return np.stack(out) if out else np.empty((0, y1 - y0, x1 - x0), self.dtype)[:, in_y, in_x]
        return make(planes[z], y0, y1, x0, x1)[in_y, in_x]          # IndexError when out of range, like numpy


def _span(key: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The run lo..hi-1 of an axis of length n that holds what `key` asks for, and `key` within that run."""
    if isinstance(key, slice):
        r = range(n)[key]
        if not r:
            return 0, 0, slice(0)
        lo, hi = min(r[0], r[-1]), max(r[0], r[-1]) + 1
        stop = r.stop - lo
        return lo, hi, slice(r.start - lo, stop if stop >= 0 else None, r.step)
    i = range(n)[key]                                                # IndexError when out of range, like numpy
    return i, i + 1, 0


def open_array(src: Source, io: IO) -> Array:
    return _Array(src, io)
