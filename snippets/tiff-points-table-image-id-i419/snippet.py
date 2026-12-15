"""A set of single-image TIFFs, or one point table shared by the whole set, from zip members or directory files
chosen by glob (or listed one by one), stacked along z, one image per plane.

An image is the first series of its TIFF, one page of grey (`zyx`) or colour samples (`zcyx`, an RGB page as three
`c` planes). The label form is the one with `params.images`: its planes are those images, in that order, so they
pair with the image form bound with the same urls. Its one url is a text table with one point per row: the image
the point is on (an id), and the point's x and y in that image's pixels. An id is the image's file name, or, with
`params.index`, the id of a row of a second table that names the file (`S01` -> `live dead_90 3_ch00_SV.tif`).
The pixel holding a point is the point's class id (`params.classes`, read from a column of the table) or its
1-based number in its plane; every other pixel is 0.
`open_array` reads the first image's header and, for a label, the two tables (which are not pixel data), and
decodes no pixel; `read` decodes only the strips of the rows it is asked for and draws only those rows of a label.
"""
import csv
import math
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

Region = dict[str, int | slice]
Table = tuple[list[str], list[tuple[int, list[str]]]]   # the columns, and (line number, fields) per row
SHOWN = 40                              # how many names an error lists of a longer set


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _some(items: list, limit: int = SHOWN) -> str:
    """A list as an error shows it: whole, or its first `limit` entries and how many there are."""
    return f"{items}" if len(items) <= limit else f"{items[:limit]} and {len(items) - limit} more"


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


def _header(io: IO, url: str) -> tuple[tuple[int, ...], np.dtype]:
    """((Y, X) or (C, Y, X), dtype) of a TIFF's image as `_rows` returns it, from its tags; no pixel is decoded."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        page = _page(tif, url)
        shape = tuple(int(n) for n in page.shape)
        return (shape[2:] + shape[:2] if page.axes == "YXS" else shape), np.dtype(page.dtype)


def _rows(io: IO, url: str, lo: int, hi: int) -> np.ndarray:
    """Rows lo..hi-1 of a TIFF's image as stored, (hi - lo, X) or with the samples first (C, hi - lo, X). Of a page
    in strips with its samples together only the strips of those rows are read and decoded; any other page (tiles,
    samples in separate planes) is decoded whole."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        page = _page(tif, url)
        if lo >= hi:
            a = np.empty((0,) + tuple(page.shape[1:]), page.dtype)
        elif page.is_tiled or (page.samplesperpixel > 1 and page.planarconfig != 1):
            a = np.asarray(page.asarray())[lo:hi]
        else:
            rps = min(int(page.rowsperstrip), int(page.shape[0]))
            strips = []
            for i in range(lo // rps, (hi - 1) // rps + 1):
                fh.seek(page.dataoffsets[i])
                segment = page.decode(fh.read(page.databytecounts[i]), i)[0]    # (1, rows, X, samples)
                strips.append(np.asarray(segment).reshape((-1,) + tuple(page.shape[1:])))
            first = lo // rps * rps
            a = np.concatenate(strips)[lo - first:hi - first]
        return np.ascontiguousarray(np.moveaxis(a, 2, 0)) if page.axes == "YXS" else a


def _table(io: IO, url: str, what: str) -> Table:
    """A text table: its header line names the columns and says, by holding a tab or not, whether the fields are
    separated by tabs or by commas. Blank lines are skipped; cells are stripped of surrounding blanks."""
    with _file(io, url) as fh:
        data = fh.read()
    if b"\0" in data[:4096] or data[:4] in (b"II*\0", b"MM\0*", b"\xd0\xcf\x11\xe0", b"PK\x03\x04"):
        raise ValueError(f"{url}: binary data (first bytes {data[:8]!r}), not a text table; {what} is a .csv or "
                         "tab-separated text file, the TIFFs are named in params.images, and a workbook is not read")
    lines = data.decode("utf-8-sig", errors="replace").splitlines()
    head = next((n for n, line in enumerate(lines) if line.strip()), None)
    if head is None:
        raise ValueError(f"{url}: {what} is empty, without the header line that names its columns")
    tabs = "\t" in lines[head]
    reader = csv.reader(lines[head:], delimiter="\t" if tabs else ",",
                        quoting=csv.QUOTE_NONE if tabs else csv.QUOTE_MINIMAL)
    columns = [c.strip() for c in next(reader)]
    rows = [(n, [f.strip() for f in fields]) for n, fields in enumerate(reader, head + 2)
            if any(f.strip() for f in fields)]
    return columns, rows


def _column(columns: list[str], want: str, param: str, url: str) -> int:
    """The index of the column named `want`: as written, or else the one column that differs only in case."""
    hits = [i for i, c in enumerate(columns) if c == want] or [i for i, c in enumerate(columns)
                                                              if c.lower() == want.lower()]
    if len(hits) != 1:
        raise ValueError(f"{url}: the table has {len(hits)} columns named {want!r} ({param}); its columns are "
                         f"{columns}")
    return hits[0]


def _cell(fields: list[str], i: int) -> str:
    return fields[i] if i < len(fields) else ""


def _values(rows: list[tuple[int, list[str]]], i: int) -> str:
    """What a column holds, as an error lists it: each distinct value with the number of its rows."""
    counts: dict[str, int] = {}
    for _, fields in rows:
        counts[_cell(fields, i)] = counts.get(_cell(fields, i), 0) + 1
    shown = [f"{v!r} ({n} rows)" for v, n in list(counts.items())[:SHOWN]]
    return ", ".join(shown) + (f" and {len(counts) - SHOWN} more values" if len(counts) > SHOWN else "")


def _base(name: str) -> str:
    """A file's name without its folders: what follows the last `/`, `\\` or `::`."""
    return name.replace("\\", "/").rpartition("::")[2].rpartition("/")[2]


def _stem(name: str) -> str:
    return name.rpartition(".")[0] or name


def _owners(names: list[str], images: list[str], what: str) -> dict[str, int]:
    """Which image each of `names` (file names as a table writes them) is: the one image of that file name, folders
    aside, or else the one of that name without the extensions. A name that no image has maps to nothing (the
    binding may bind a part of the set); one that several images have raises."""
    by_base: dict[str, list[int]] = {}
    by_stem: dict[str, list[int]] = {}
    for k, url in enumerate(images):
        by_base.setdefault(_base(url), []).append(k)
        by_stem.setdefault(_stem(_base(url)), []).append(k)
    out: dict[str, int] = {}
    for name in names:
        hits = by_base.get(_base(name)) or by_stem.get(_stem(_base(name))) or []
        if len(hits) > 1:
            raise ValueError(f"{what} names the file {name!r}, and {len(hits)} of the images in params.images have "
                             f"that name: {[images[k] for k in hits[:4]]}; a table names files without their "
                             "folders, so bind the images of one name as separate arrays")
        if hits:
            out[name] = hits[0]
    return out


class _Marks:
    """The points of each image of a label array, read from the one table at open. `points[k]` is an (n, 2) array
    of the pixel (row, column) of the points of image k in table order, `values[k]` what each is drawn as."""

    def __init__(self, io: IO, url: str, images: list[str], p: dict, shape: tuple[int, int]):
        columns, rows = _table(io, url, "the point table")
        ids = _column(columns, p["id_column"], "params.id_column", url)
        ix = _column(columns, p["x_column"], "params.x_column", url)
        iy = _column(columns, p["y_column"], "params.y_column", url)
        for name, wanted in p["where"].items():
            i = _column(columns, name, "a column of params.where", url)
            absent = [w for w in wanted if not any(_cell(f, i) == w for _, f in rows)]
            if absent:
                raise ValueError(f"{url}: no row has {absent} in the column {columns[i]!r} (params.where); the column "
                                 f"holds {_values(rows, i)}")
            rows = [(n, f) for n, f in rows if _cell(f, i) in wanted]
        classes = p["classes"]
        if classes is None:
            self.dtype, ic = np.dtype("uint32"), None
        else:
            self.dtype, ic = np.dtype("uint8"), _column(columns, p["class_column"], "params.class_column", url)
            unlisted = [(n, f) for n, f in rows if _cell(f, ic) not in classes]
            if unlisted:
                raise ValueError(f"{url}: {len(unlisted)} of the {len(rows)} rows have a value in the column "
                                 f"{columns[ic]!r} that params.classes {classes} does not list; the column holds "
                                 f"{_values(rows, ic)}. List every value (its place in the list, from 1, is "
                                 "its id), or leave rows out with params.where")
        names = list(dict.fromkeys(_cell(f, ids) for _, f in rows))
        offsets = np.zeros((len(images), 2))
        if p["index"] is None:
            owner = _owners(names, images, f"the column {columns[ids]!r} of {url}")
            unknown: list[str] = []
            how = (f"the column {columns[ids]!r} holds the image's file name; when it holds an id that another "
                   "table gives a file name for, name that table's url in params.index")
        else:
            owner, offsets, unknown = self._index(io, p, images, names)
            how = f"an image's rows are those with its id from {p['index']} in the column {columns[ids]!r}"
        if unknown:
            raise ValueError(f"{url}: {len(unknown)} of the {len(names)} values of the column {columns[ids]!r} are no "
                             f"id of {p['index']}: {_some(unknown)}")
        if names and not owner:
            raise ValueError(f"{url}: none of the {len(names)} values of the column {columns[ids]!r} is an image of "
                             f"params.images ({_some(names, 8)} against {_some([_base(u) for u in images], 8)}); {how}")
        per: list[list[tuple[int, list[str]]]] = [[] for _ in images]
        for n, f in rows:
            k = owner.get(_cell(f, ids))
            if k is not None:
                per[k].append((n, f))
        bare = [images[k] for k, rs in enumerate(per) if not rs]
        if bare and p["no_rows"] != "empty":
            marked = [images[k] for k, rs in enumerate(per) if rs]
            raise ValueError(f"{len(bare)} of the {len(images)} image(s) in params.images have no row in {url}"
                             f"{' that params.where keeps' if p['where'] else ''}: {_some(bare)}; {how}. Name only "
                             "the images that have rows (and bind the same ones as the raw), or set params.no_rows "
                             "to 'empty' when an image without rows is an image without points (its plane is then "
                             f"all 0). The {len(marked)} with rows are {_some(marked)}")
        self.points: list[np.ndarray] = []
        self.values: list[np.ndarray] = []
        outside: list[str] = []
        n_outside = n_points = 0
        for k, rs in enumerate(per):
            xy = np.empty((len(rs), 2))
            for j, (n, f) in enumerate(rs):
                try:
                    xy[j] = float(_cell(f, ix)), float(_cell(f, iy))
                except ValueError:
                    xy[j] = math.nan
                if not np.isfinite(xy[j]).all():
                    raise ValueError(f"{url}: line {n} is {f[:12]}, without numbers in the columns {columns[ix]!r} "
                                     f"and {columns[iy]!r} of {columns}")
            xy -= offsets[k]
            rc = np.floor(xy[:, ::-1]).astype(np.int64)         # (row, column) = (floor(y), floor(x))
            out = np.flatnonzero((rc < 0).any(axis=1) | (rc[:, 0] >= shape[0]) | (rc[:, 1] >= shape[1]))
            n_outside, n_points = n_outside + len(out), n_points + len(rs)
            if len(out) and len(outside) < 3:
                j = int(out[0])
                outside.append(f"line {rs[j][0]} at x {xy[j, 0]:g}, y {xy[j, 1]:g} on {_base(images[k])}")
            self.points.append(rc)
            self.values.append(np.arange(1, len(rs) + 1, dtype=self.dtype) if classes is None else
                               np.array([classes.index(_cell(f, ic)) + 1 for _, f in rs], dtype=self.dtype))
        if n_outside:
            hint = (f"after params.offset_columns {p['offset_columns']} was subtracted" if p["offset_columns"] else
                    "as the table stands. If they were measured from another origin that the index table states "
                    "per image, params.offset_columns names the index's two columns [x, y] that are subtracted "
                    "from every point of the image" +
                    (f"; the index's columns are {self.index_columns}" if p["index"] else " (it needs params.index)"))
            raise ValueError(f"{url}: {n_outside} of the {n_points} points lie outside their image of {shape[1]} x "
                             f"{shape[0]} pixels (x by y), e.g. {'; '.join(outside)}. The points are not in the "
                             f"images' pixels {hint}")

    def _index(self, io: IO, p: dict, images: list[str],
               names: list[str]) -> tuple[dict[str, int], np.ndarray, list[str]]:
        """From the index table: which image each id of the point table is, the (x, y) subtracted from the points
        of each image, and the ids the index does not have."""
        url = p["index"]
        columns, rows = _table(io, url, "the index table (params.index)")
        self.index_columns = columns
        ii = _column(columns, p["id_column"], "params.id_column, in the index", url)
        fi = _column(columns, p["file_column"], "params.file_column", url)
        cols = [_column(columns, c, "params.offset_columns", url) for c in p["offset_columns"] or []]
        file_of: dict[str, str] = {}
        row_of: dict[str, tuple[int, list[str]]] = {}
        for n, f in rows:
            if _cell(f, ii) in file_of:
                raise ValueError(f"{url}: line {n} gives the id {_cell(f, ii)!r} a second file; an id names one image")
            file_of[_cell(f, ii)], row_of[_cell(f, ii)] = _cell(f, fi), (n, f)
        owner_of_file = _owners(list(file_of.values()), images, f"the column {columns[fi]!r} of {url}")
        taken: dict[int, str] = {}
        for i, name in file_of.items():
            k = owner_of_file.get(name)
            if k is not None and taken.setdefault(k, i) != i:
                raise ValueError(f"{url}: the ids {taken[k]!r} and {i!r} both name the file of {images[k]}")
        lone = [u for k, u in enumerate(images) if k not in taken]
        if lone:
            raise ValueError(f"{len(lone)} of the {len(images)} image(s) in params.images are no file of the column "
                             f"{columns[fi]!r} of {url}: {_some(lone, 8)}; the column holds "
                             f"{_some(list(file_of.values()), 8)}. An image is the row's whose file name is its own, "
                             "folders aside")
        offsets = np.zeros((len(images), 2))
        for k, i in taken.items():
            n, f = row_of[i]
            try:
                offsets[k] = [float(_cell(f, c)) for c in cols] or 0.0
            except ValueError:
                offsets[k] = math.nan
            if not np.isfinite(offsets[k]).all():
                raise ValueError(f"{url}: line {n} is {f[:12]}, without numbers in the columns "
                                 f"{[columns[c] for c in cols]} (params.offset_columns) of {columns}")
        owner = {i: owner_of_file[file_of[i]] for i in names if i in file_of and file_of[i] in owner_of_file}
        return owner, offsets, [i for i in names if i not in file_of]

    def paint(self, k: int, lo: int, hi: int, nx: int, radius: int) -> np.ndarray:
        """Rows lo..hi-1 of plane k: each point marks its pixel with its value. With a radius every pixel whose
        centre is within it of a point's pixel is marked too, a pixel in reach of several points taking the nearest
        (of equally near ones, and of two points in one pixel, the later in the table)."""
        out = np.zeros((max(hi - lo, 0), nx), self.dtype)
        near = (self.points[k][:, 0] >= lo - radius) & (self.points[k][:, 0] < hi + radius)
        ys, xs, values = self.points[k][near, 0] - lo, self.points[k][near, 1], self.values[k][near]
        if not len(ys) or not out.size:
            return out
        reach = range(-radius, radius + 1)
        offsets = [(dy, dx) for dy in reach for dx in reach if dy * dy + dx * dx <= radius * radius]
        for dy, dx in sorted(offsets, key=lambda o: -(o[0] ** 2 + o[1] ** 2)):  # farthest first, so the nearest stays
            yy, xx = ys + dy, xs + dx
            ok = (yy >= 0) & (yy < out.shape[0]) & (xx >= 0) & (xx < nx)
            out[yy[ok], xx[ok]] = values[ok]
        return out


class _Planes:
    """One image per z plane. Images: (Y, X) or (C, Y, X) per file, axes z[c]yx, `marks` None. Labels: (Y, X),
    axes zyx, drawn from `marks`."""

    def __init__(self, io: IO, images: list[str], label: dict | None, table: str = ""):
        self._io, self._images = io, images
        self._last: tuple[tuple[int, int, int], np.ndarray] | None = None   # the last rows read: (file, lo, hi)
        self._file_shape, self.dtype = _header(io, images[0])
        self._marks: _Marks | None = None
        if label is not None:
            self._file_shape, self._radius = self._file_shape[-2:], label["radius"]
            self._marks = _Marks(io, table, images, label, self._file_shape)
            self.dtype = self._marks.dtype
        self.axes = "z" + ("c" if len(self._file_shape) == 3 else "") + "yx"
        self.shape = (len(images),) + self._file_shape
        self.access = "plane"           # a y/x region costs its file: one member, staged whole when deflated
        self.voxel_size_nm = None       # the tables state none, and a plain TIFF's resolution is a print size

    def read(self, region: Region) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region names axes {unknown}; this array's axes are {self.axes!r}")
        key = {a: region.get(a, slice(None)) for a in self.axes}
        inner = tuple(key[a] for a in self.axes[1:-2])      # c, when there is one
        files = range(len(self._images))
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
            make = self._pixels if self._marks is None else self._labels
            self._last = ((k, lo, hi), make(k, lo, hi))
        return self._last[1][inner + (within, x)]

    def _pixels(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of image k, (hi - lo, X) or (C, hi - lo, X), checked against the first file."""
        url = self._images[k]
        shape, dtype = _header(self._io, url) if k else (self._file_shape, self.dtype)
        if shape != self._file_shape or dtype != self.dtype:
            raise ValueError(f"{url}: {dtype} {shape}, not the first file's {self.dtype} {self._file_shape}; all "
                             "images of one array must have one shape and dtype, so bind the files of another as "
                             "a second array")
        return _rows(self._io, url, lo, hi)

    def _labels(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of the label plane of image k, on the grid that image's own header gives."""
        url = self._images[k]
        shape = _header(self._io, url)[0][-2:] if k else self._file_shape
        if shape != self._file_shape:
            raise ValueError(f"{url}: the image is {shape}, not the first image's {self._file_shape}; all images "
                             "of one array must have one shape, so bind the files of another as a second array")
        return self._marks.paint(k, lo, hi, shape[1], self._radius)


def _expand(urls: list[str], io: IO, what: str) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) as its matching files, sorted by name as `io.expand`
    sorts them; other urls pass through. The order of the urls is kept."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError(f"{what} name no file")
    if len(set(out)) != len(out):
        raise ValueError(f"{what} (after glob expansion) name the same file twice")
    return out


def _name(p: dict, key: str, default: str) -> str:
    value = p.get(key)
    if value is None:
        return default
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"params.{key} must be the name of a column, got {value!r}")
    return value.strip()


def _text(value: object) -> str | None:
    """A yaml scalar as the text a table cell is compared with (a number written without quotes included)."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    return str(value).strip()


def _label_params(p: dict) -> dict:
    """The label form's params, checked and with their defaults."""
    index, where, classes = p.get("index"), p.get("where"), p.get("classes")
    radius, no_rows, offset = p.get("radius"), p.get("no_rows"), p.get("offset_columns")
    if index is not None and (not isinstance(index, str) or not index.strip()):
        raise ValueError(f"params.index must be the url of the table that names each image id's file, got {index!r}")
    if where is None:
        where = {}
    if not isinstance(where, dict):
        raise ValueError(f"params.where must be {{column: value}} or {{column: [values]}}, got {where!r}")
    kept: dict[str, list[str]] = {}
    for column, wanted in where.items():
        values = [_text(v) for v in (wanted if isinstance(wanted, list) else [wanted])]
        if not isinstance(column, str) or not column.strip() or not values or None in values:
            raise ValueError("params.where must be {column: value} or {column: [values]} with text or numbers as "
                             f"values, got {where!r}")
        kept[column.strip()] = values
    if classes is not None:
        names = [_text(c) for c in classes] if isinstance(classes, list) else []
        if not names or None in names or "" in names or len(set(names)) != len(names) or len(names) > 255:
            raise ValueError("params.classes must be the list of the class column's values, 1 to 255 different ones; "
                             f"the first is drawn as 1, the next as 2 and so on, got {classes!r}")
        classes = names
    elif p.get("class_column") is not None:
        raise ValueError("params.class_column names the column of params.classes, which is missing: list the "
                         "column's values there in the order of their ids (a wrong list raises with the values the "
                         "column holds), or drop class_column to have the points numbered")
    if radius is None:
        radius = 0
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= 64:
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to 64, got {radius!r}")
    if no_rows not in (None, "error", "empty"):
        raise ValueError(f"params.no_rows must be 'error' (the default) or 'empty', got {no_rows!r}")
    if offset is not None:
        if (not isinstance(offset, list) or len(offset) != 2
                or not all(isinstance(c, str) and c.strip() for c in offset)):
            raise ValueError("params.offset_columns must be the names of two columns of the index table, [x, y], "
                             f"got {offset!r}")
        if index is None:
            raise ValueError("params.offset_columns names columns of the index table, so it needs params.index")
        offset = [c.strip() for c in offset]
    if index is None and p.get("file_column") is not None:
        raise ValueError("params.file_column names a column of the index table, so it needs params.index")
    return {"index": index.strip() if index else None, "where": kept, "classes": classes, "radius": radius,
            "no_rows": no_rows or "error", "offset_columns": offset, "id_column": _name(p, "id_column", "image_id"),
            "file_column": _name(p, "file_column", "file"), "x_column": _name(p, "x_column", "x"),
            "y_column": _name(p, "y_column", "y"), "class_column": _name(p, "class_column", "label")}


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    images = p.get("images")
    if images is None:
        given = sorted(k for k, v in p.items() if v is not None)
        if given:
            raise ValueError(f"params {given} belong to the label form, whose url is the point table and whose "
                             "params.images names the TIFFs; drop them for images")
        return _Planes(io, _expand(list(src.urls), io, "the urls"), None)
    if not isinstance(images, list) or not images or not all(isinstance(u, str) and u for u in images):
        raise ValueError("params.images must be the list of the urls (globs included) of the TIFFs the table's "
                         f"points are on, as the image array's binding lists them, got {images!r}")
    label = _label_params(p)
    tables = _expand(list(src.urls), io, "the urls")
    if len(tables) != 1:
        raise ValueError(f"the urls of a label must be the one point table of the image set, got {len(tables)}: "
                         f"{_some(tables, 4)}; the TIFFs go in params.images, the table that names each image id's "
                         "file in params.index, and a second point table is a second label")
    return _Planes(io, _expand(images, io, "params.images"), label, tables[0])
