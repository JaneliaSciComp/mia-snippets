"""A label only. The class of each picture, the name of the folder that holds it, as a label on the canvas planes
of png-zip-canvas-glob-i333, for a zip with more classes than a binding can list and more pictures than can be
looked at when the array is opened.

Such a dataset is a zip of PNG pictures of differing height and width in one folder per class (Kaggle
stanleyhua/cytoimagenet: 890,737 pictures in 894 folders, `<class>/<class>-<index>.png`, 56 GB). The pictures are
read by png-zip-canvas-glob-i333, one per z plane, each unchanged in the centre of a canvas (height, width) with 0
around it. This snippet presents the class on those planes, zyx uint16: the same members (`params.glob`, sorted by
name as strings within a zip, the zips in url order), and on plane k the rectangle picture k occupies, rows
(H - h) // 2 to + h and columns (W - w) // 2 to + w, filled with the id of its class. The fill around a picture is
0: it is no picture, so it has no class.

The snippet numbers the classes itself: the distinct names of the folders that hold the matched pictures, sorted
as strings, from 1. The binding states how many there are (`params.classes`), and without that number, or with
another, open fails and lists every class with its id and the number of its pictures.

Open reads the directory of each zip and nothing else: no picture is touched. A read of plane k reads the PNG
header (IHDR) of picture k, for its height and width, the first 29 bytes of the member, which lie in the block of
the zip that a read of the same plane of the raw takes. A picture larger than the canvas raises there, naming the
file, as the raw does. No pixel is ever decoded.
"""
import struct
from fnmatch import fnmatchcase
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 29                   # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
DTYPE = np.dtype("uint16")
MOST = int(np.iinfo(DTYPE).max)     # the largest class id, so the most classes
LISTED = 3000               # classes an error lists; a set with more is cut there
FOLDERS = 60                # folders an error lists when the glob is missing or matches nothing


class _Zip:
    """One zip: its directory through `zipfile`, and the file it is read from (range reads, or a staged file)."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            self._fh: BinaryIO = io.open(url)   # a plain URL or a stored member of an outer zip: read by range
            self.zf = ZipFile(self._fh)
        except NeedsFetch:                      # a deflated member of an outer zip, a server without Range
            self._fh = open(io.fetch(url), "rb")
            self.zf = ZipFile(self._fh)

    def head(self, info: ZipInfo) -> bytes:
        """The first HEAD bytes of a member: a deflated member is inflated from its start, as far as that."""
        with self.zf.open(info) as member:      # raises for an encrypted member
            return member.read(HEAD)


class _Classes:
    axes = "zyx"                # z is there for one picture too
    access = "plane"            # one file per z plane: any region of a plane costs the block its header lies in
    voxel_size_nm = None        # the pictures state none, and the raw reports None

    def __init__(self, files: list[tuple[_Zip, ZipInfo]], ids: list[int], canvas: tuple[int, int],
                 classes: dict[str, int]):
        self._files, self._ids = files, ids             # one per z plane
        self._canvas = canvas
        self.classes = classes                          # folder name -> class id, for whoever opens the array
        self.shape = (len(files), *canvas)
        self.dtype = DTYPE
        self._sizes: dict[int, tuple[int, int]] = {}    # plane -> (height, width) of its picture, once read

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        (H, W), z = self._canvas, region.get("z", slice(None))
        rows = np.arange(H)[region.get("y", slice(None))]       # the rows and columns asked for, as numpy
        cols = np.arange(W)[region.get("x", slice(None))]       # indexes them: IndexError when out of range
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z], rows, cols)
        planes = [self._plane(k, rows, cols) for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *rows.shape, *cols.shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
        """Plane k on the rows and columns asked for: the id of picture k's class where the picture lies."""
        (h, w), (H, W) = self._size(k), self._canvas
        y, x = (H - h) // 2, (W - w) // 2
        inside = np.multiply.outer((rows >= y) & (rows < y + h), (cols >= x) & (cols < x + w))
        return np.where(inside, self.dtype.type(self._ids[k]), self.dtype.type(0))

    def _size(self, k: int) -> tuple[int, int]:
        """(height, width) of picture k, from its PNG header; a picture larger than the canvas raises."""
        if k not in self._sizes:
            z, info = self._files[k]
            name, data = f"{z.url}::{info.filename}", z.head(info)
            if data[:8] != PNG or len(data) < HEAD or data[12:16] != b"IHDR":
                raise ValueError(f"{name} is not a PNG (starts {data[:4]!r}); params.glob must match the pictures "
                                 "that the paired raw reads and nothing else")
            w, h = struct.unpack(">II", data[16:24])
            H, W = self._canvas
            if h > H or w > W:
                raise ValueError(f"{name}: the picture is {h}x{w} (height x width), larger than params.canvas "
                                 f"{H}x{W}; nothing is cropped, so the canvas, here and on the paired raw, must "
                                 "hold the largest picture")
            self._sizes[k] = (h, w)
        return self._sizes[k]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _folders(z: _Zip) -> str:
    """The folders of a zip with the number of files in each, for an error to choose a glob from."""
    count: dict[str, int] = {}
    for info in z.zf.infolist():
        if not info.is_dir():
            folder = info.filename.rpartition("/")[0] + "/"
            count[folder] = count.get(folder, 0) + 1
    shown = ", ".join(f"{f!r} (x{n})" for f, n in sorted(count.items())[:FOLDERS])
    return (f"its {sum(count.values())} files lie in {len(count)} folders ('/' is the top level): {shown}"
            f"{f', ... and {len(count) - FOLDERS} more' if len(count) > FOLDERS else ''}")


def open_array(src: Source, io: IO) -> Array:
    glob, canvas = src.params.get("glob"), src.params.get("canvas")
    count, classes = src.params.get("count"), src.params.get("classes")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as '*/*.png', got {glob!r}")
    if canvas is None or not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError("params.canvas is needed: [height, width] of every plane, two positive whole numbers, the "
                         f"canvas the paired raw (png-zip-canvas-glob-i333) is bound with, got {canvas!r}. This "
                         "snippet reads no picture at open, so it cannot measure one; a picture larger than the "
                         "canvas raises when its plane is read, naming the file")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be the number of z planes, a positive whole number, got {count!r}")
    if classes is not None and not _whole(classes):
        raise ValueError(f"params.classes must be the number of classes, a positive whole number, got {classes!r}; "
                         "leave it out and the error lists the classes")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the pattern "
                             "for the pictures inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    files: list[tuple[_Zip, ZipInfo]] = []
    for url in urls:
        try:
            z = _Zip(url, io)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); a url names the zip that holds the pictures, and "
                             "params.glob the pictures inside it") from e
        if glob is None:
            raise ValueError("params.glob is needed: the glob the paired raw is bound with, an fnmatch pattern over "
                             f"the member names of {url} (`*` also crosses `/`), such as '*/*.png'; {_folders(z)}")
        infos = sorted((i for i in z.zf.infolist() if not i.is_dir() and fnmatchcase(i.filename, glob)),
                       key=lambda i: i.filename)
        if not infos:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_folders(z)}")
        files += [(z, i) for i in infos]
    names: list[str] = []
    for z, info in files:
        folder = info.filename.rpartition("/")[0].rpartition("/")[2]
        if not folder:
            raise ValueError(f"{z.url}::{info.filename} lies in no folder, so it has no class: the class of a "
                             "picture is the name of the folder that holds it. params.glob must match only "
                             "pictures in class folders ('*/*.png', not '*.png')")
        names.append(folder)
    pictures: dict[str, int] = {}
    for name in names:
        pictures[name] = pictures.get(name, 0) + 1
    ids = {name: n for n, name in enumerate(sorted(pictures), 1)}
    if len(ids) > MOST:
        raise ValueError(f"params.glob {glob!r} matches {len(files)} pictures in {len(ids)} folders, more classes "
                         f"than a {DTYPE} label has ids ({MOST}); the class of a picture is the name of the folder "
                         "that holds it, so the glob must match pictures in class folders")
    if classes != len(ids):
        listed = ", ".join(f"{n} = {name!r} (x{pictures[name]})" for name, n in list(ids.items())[:LISTED])
        raise ValueError(
            ("params.classes is needed: the number of classes" if classes is None else
             f"params.classes is {classes}, but the number of classes") + f" is {len(ids)}. A class is the name of "
            f"a folder that holds pictures params.glob {glob!r} matches ({len(files)} pictures), and its id is its "
            "place among those names sorted as strings, from 1 (0 is the fill around a picture). The binding "
            "states the number so that a changed zip fails at open instead of renumbering the classes. The ids, "
            f"each with its class and the number of its pictures: {listed}"
            f"{f', ... and {len(ids) - LISTED} more' if len(ids) > LISTED else ''}")
    if count is not None and count != len(files):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} matches {len(files)} pictures in "
                         f"{len(ids)} folders; count is the number of z planes, that of the paired raw")
    return _Classes(files, [ids[name] for name in names], (canvas[0], canvas[1]), ids)
