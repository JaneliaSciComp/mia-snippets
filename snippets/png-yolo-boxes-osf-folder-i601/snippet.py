"""A YOLO detection set that lies in the folders of an OSF project (osf.io), `<dir>/images/<stem>.png` with
`<dir>/labels/<stem>.txt`, found through the OSF API's listing of a folder: the 8-bit PNG images, one per z plane,
or (with `params.boxes`) the boxes of their label tables painted on the same planes.

The url is the OSF API's listing of a project's storage or of a folder in it,
https://api.osf.io/v2/nodes/<node>/files/<provider>/ or .../<provider>/<folder id>/: a JSON:API document, not an
HTML index, so `io.list` and a glob url cannot read it. The page of the storage in the OSF web app,
https://osf.io/<node>/files/<provider> (a record's download_url), is taken too: it lists nothing, so the listing
is asked of the API. `params.glob` is a pattern over the paths of the files below that folder and picks the
images, also for the array of boxes: the table of `<dir>/images/<stem>.png` is `<dir>/labels/<stem>.txt`, so a raw
and its label given one glob hold the same images in the same order (path order).

A project may hold a hundred thousand files, a hundred to a page of a listing, so `open_array` lists only what the
array needs: the folders on the way to the glob's text before its first wildcard and those below it, and for the
boxes the `labels` folders of the images it found. Without a glob it looks at the first page of a few folders and
says what they hold.

Every file is one request to OSF's storage, which allows a few hundred in some minutes, so nothing is read before
it is needed: open reads the listing and the first image (its header is the grid of every plane), and a plane is
fetched when it is read: its image for a raw; for the boxes its table, and its image for the header alone (the
image is not decoded). A table is one row per box, `class x_center y_center width height`, the four numbers as
fractions of the image's width and height; every row of a table is checked when its plane is read.
"""
import json
import math
import re
from collections import Counter
from fnmatch import fnmatchcase

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33               # a PNG's signature (8 bytes) and its IHDR chunk
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
GLOB_CHARS = "*?["
PAGE = 100              # entries asked for per page of a subfolder's listing: the API's largest (it sends 10 unasked)
PAGES = 400             # listing pages one open reads at most: 40,000 entries
LOOKED = 60             # folders whose first page an open without a glob looks at
SIBLINGS = 6            # ... of which the subfolders of one folder: the first few of many alike say what they hold
LISTED = 40             # folders an error lists
NAMED = 3               # file names an error gives per folder
SHOWN = 12              # images, class ids or folders named in an error before the list is cut
SURVEY = 100            # tables an error about params.classes reads to say which class ids they hold
ID_MAX = 65535          # the boxes are uint16
EDGE = 1e-6             # pixels: a box edge this close to a pixel boundary is on it (the fractions are rounded)
WEB_PAGE = re.compile(r"https?://osf\.io/([a-z0-9]+)/files/([a-z0-9]+)/?")     # a project's storage in the web app
API = "https://api.osf.io/v2/nodes"
TAKES = ("this snippet takes the OSF API's listing of a project's storage or of a folder in it, "
         "https://api.osf.io/v2/nodes/<node>/files/<provider>/ or .../<provider>/<folder id>/, or the page of the "
         "storage in the OSF web app, https://osf.io/<node>/files/<provider>")
GLOB_SAYS = ("the pattern of the images over their paths below the folder the url lists, such as "
             "'<dir>/images/*.png' (the array of boxes takes its raw's glob: the table of <dir>/images/<stem>.png "
             "is <dir>/labels/<stem>.txt)")

Head = tuple[int, int, int]                         # Y, X, samples (1 grey, 3 RGB)
Row = tuple[int, float, float, float, float]        # class id, x_center, y_center, width, height


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _at(doc: object, *keys: str) -> object:
    """doc[k0][k1]..., or None where a level is missing or is no mapping: the listing is a server's answer."""
    for k in keys:
        doc = doc.get(k) if isinstance(doc, dict) else None
    return doc


def _sized(url: str) -> str:
    """A subfolder's listing url asking for PAGE entries a page, unless it names a page size itself."""
    if "page[size]" in url or "page%5Bsize%5D" in url:
        return url
    return f"{url}{'&' if '?' in url else '?'}page[size]={PAGE}"


class _Folder:
    """What was read of one folder's listing."""

    def __init__(self, url: str) -> None:
        self.files: dict[str, str] = {}         # name -> the url of the file's bytes
        self.folders: dict[str, str] = {}       # name -> the url of the subfolder's listing
        self.total: int | None = None           # the entries the listing says the folder has (links.meta.total)
        self.next: str | None = url             # the next page to read, None when every page was read
        self.seen: set[str] = set()             # the pages read


class _Tree:
    """The folders below the bound one, each listed when it is asked for and once."""

    def __init__(self, io: IO, url: str) -> None:
        self._io = io
        self.read: dict[str, _Folder] = {"": _Folder(url)}      # by path below the bound folder, '' for itself
        self._left = PAGES

    def folder(self, path: str, whole: bool = True) -> _Folder:
        """The listing of the folder at `path` (as `a/b/`, a folder that a listing read before names): every page
        of it (`links.next`), or with `whole` false its first page alone. The API answers no range request, so
        each page is taken whole."""
        f = self.read[path]
        while f.next is not None and (whole or not f.seen):
            url = f.next
            if url in f.seen:
                raise ValueError(f"{url}: the listing's links.next leads back to a page already read")
            if self._left == 0:
                raise ValueError(f"the listing takes more than {PAGES} pages of {PAGE} entries; bind a folder "
                                 "further down, or give a params.glob whose text before its first wildcard names "
                                 "the folder of the images, so that only that folder is listed")
            f.seen.add(url)
            self._left -= 1
            data = self._io.fetch(url).read_bytes()
            try:
                doc = json.loads(data)
            except ValueError:
                doc = None
            if not isinstance(_at(doc, "data"), list):
                raise ValueError(f"{url} is not an OSF file listing (a JSON document with a `data` list; it starts "
                                 f"{data[:60]!r}); {TAKES}")
            for e in doc["data"]:
                self._entry(e, f, path, url)
            total = _at(doc, "links", "meta", "total")
            f.total = total if isinstance(total, int) and not isinstance(total, bool) else f.total
            nxt = _at(doc, "links", "next")
            f.next = nxt if isinstance(nxt, str) and nxt else None
        return f

    def _entry(self, e: object, f: _Folder, path: str, page: str) -> None:
        name, kind = _at(e, "attributes", "name"), _at(e, "attributes", "kind")
        if not isinstance(name, str) or not name or "/" in name:
            raise ValueError(f"{page}: an entry of the listing has no usable attributes.name ({name!r})")
        if kind == "folder":
            href = _at(e, "relationships", "files", "links", "related", "href")
            if not isinstance(href, str) or not href.startswith(("https://", "http://")):
                raise ValueError(f"{page}: the folder {path}{name}/ has no relationships.files link to its listing")
            f.folders[name] = _sized(href)
            self.read.setdefault(f"{path}{name}/", _Folder(f.folders[name]))
        else:
            # the file's storage url (WaterButler): what links.download, https://osf.io/download/<id>/, redirects
            # to. Read there, a file costs osf.io no request; osf.io and the storage host each refuse requests
            # (429) after a few hundred
            target = _at(e, "links", "upload") or _at(e, "links", "download")
            if not isinstance(target, str) or not target.startswith(("https://", "http://")):
                raise ValueError(f"{page}: the file {path}{name} has no links.upload or links.download url")
            f.files[name] = target

    def find(self, path: str) -> str | None:
        """The url of the file at `path` below the bound folder, None when the listing has no such file. The
        folders on the way are listed."""
        *folders, name = path.split("/")
        at = ""
        for sub in folders:
            if sub not in self.folder(at).folders:
                return None
            at = f"{at}{sub}/"
        return self.folder(at).files.get(name)

    def walk(self, glob: str) -> tuple[dict[str, str], list[str]]:
        """(the files of every folder a match of `glob` can lie in, by path; the folders not listed because none
        can). A folder is listed when its path and the glob's text before its first wildcard begin alike."""
        literal = glob[:min([glob.find(c) for c in GLOB_CHARS if c in glob] or [len(glob)])]
        files: dict[str, str] = {}
        unlisted: list[str] = []
        todo = [""]
        while todo:
            at = todo.pop()
            f = self.folder(at)
            files.update({f"{at}{name}": url for name, url in f.files.items()})
            for name in f.folders:
                sub = f"{at}{name}/"
                (todo if sub.startswith(literal) or literal.startswith(sub) else unlisted).append(sub)
        return files, sorted(unlisted)

    def look(self) -> list[str]:
        """Look at the first page of up to LOOKED folders, the nearest first, and of the subfolders of one folder
        at the first SIBLINGS; the folders not looked at."""
        todo, left, looked = [""], [], 0
        while todo and looked < LOOKED:
            at = todo.pop(0)
            subs = [f"{at}{name}/" for name in sorted(self.folder(at, whole=False).folders)]
            todo += subs[:SIBLINGS]
            left += subs[SIBLINGS:]
            looked += 1
        return sorted(left + todo)

    def offer(self, unlisted: list[str], why: str) -> str:
        """What the listings read so far offer a glob, for an error: each folder that holds files, with how many
        and the first names, and the folders that were not listed (`why` says why not)."""
        shown = []
        for path, f in sorted(self.read.items()):
            if f.seen and f.files:
                names = sorted(f.files)
                size = (f"{len(names)} files" if f.next is None else
                        f"{f.total} entries, of which the first page was read" if f.total is not None else
                        "more than one page of entries")
                shown.append(f"{path or '(the folder itself)'} ({size}: {', '.join(names[:NAMED])}"
                             f"{', ...' if len(names) > NAMED else ''})")
        text = ("the folders listed hold " + ", ".join(shown[:LISTED])
                + (f", ... ({len(shown)} folders with files)" if len(shown) > LISTED else "")
                if shown else "the folders listed hold no file")
        return text + (f"; {why}: {_cut(unlisted, LISTED)}" if unlisted else "")


def _listing(io: IO, url: str) -> str:
    """The address of the listing that the bound `url` stands for: the url itself, or for the page of a project's
    storage in the OSF web app (https://osf.io/<node>/files/<provider>) the API's listing of that storage."""
    page = WEB_PAGE.fullmatch(url)
    if page is None:
        return url          # the API's listing, as it is given
    # The page is fetched although it lists nothing (the web app's shell, the same for every project): the
    # harness records the validators of a bound url as the array's source, and keeps the page in the dataset
    # cache with the listing, where a job without the hosts finds both. It costs osf.io one small file an open.
    io.fetch(url)
    return _sized(f"{API}/{page[1]}/files/{page[2]}/")


def _table_path(image: str) -> str | None:
    """`<dir>/labels/<stem>.txt` for `<dir>/images/<stem>.<ext>`: the last `images` folder of the path becomes
    `labels` (the rule Ultralytics loads a set by). None for an image that is under no `images` folder."""
    parts = image.split("/")
    if "images" not in parts[:-1]:
        return None
    parts[len(parts) - 2 - parts[-2::-1].index("images")] = "labels"
    parts[-1] = (parts[-1].rpartition(".")[0] or parts[-1]) + ".txt"
    return "/".join(parts)


def _head(io: IO, path: str, url: str) -> Head:
    """(Y, X, samples) of the image at `url` from its IHDR chunk, the first 33 bytes of the PNG; nothing is
    decoded. The file is fetched whole: it is the file its raw plane reads, a later job finds it in the dataset
    cache, and a range read would cost the host as many requests."""
    with open(io.fetch(url), "rb") as fh:
        data = fh.read(HEAD)
    if data[:8] != PNG:
        raise ValueError(f"{path} ({url}) is not a PNG file: "
                         + (f"it starts {data[:8]!r}" if data else "it is empty (0 bytes)")
                         + "; give a params.glob that picks the PNG images alone")
    if len(data) < HEAD or data[12:16] != b"IHDR":
        raise ValueError(f"{path} ({url}): a PNG that does not start with an IHDR chunk")
    nx, ny, bits, kind = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"), data[24], data[25]
    if bits != 8 or kind not in (0, 2) or not (ny and nx):
        raise ValueError(f"{path}: a PNG of {bits} bits a sample, {KINDS.get(kind, f'colour type {kind}')}, "
                         f"{ny}x{nx} (Y x X); this snippet reads 8-bit RGB and 8-bit grey PNGs (no alpha, palette "
                         "or 16-bit); give a params.glob that leaves it out")
    return ny, nx, 3 if kind == 2 else 1


def _rows(data: bytes, where: str) -> list[Row]:
    """The rows of a YOLO box table, in file order (blank lines are not rows); [] for an empty file (an image
    without boxes). Every row is checked: five fields, a whole class id, a centre on the image and a width and a
    height that are fractions of it and not 0."""
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{where}: not a text file, so not a YOLO box table") from None
    rows: list[Row] = []
    for n, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 5 or not re.fullmatch(r"\d+", fields[0]):
            raise ValueError(f"{where} line {n}: {line[:80]!r} is not a YOLO box row 'class x_center y_center "
                             f"width height' ({len(fields)} fields; a row with more numbers is a polygon or an "
                             "oriented box, which this snippet does not read)")
        try:
            xc, yc, w, h = (float(v) for v in fields[1:])
        except ValueError:
            raise ValueError(f"{where} line {n}: {line[:80]!r} has a field that is not a number") from None
        if not (0 <= xc <= 1 and 0 <= yc <= 1 and 0 <= w <= 1 and 0 <= h <= 1):     # NaN and inf fail here too
            raise ValueError(f"{where} line {n}: {line[:80]!r} is not a box in fractions of its image: the centre "
                             "must lie in 0..1 and width and height in 0..1. Numbers above 1 are pixels, which "
                             "this snippet does not read")
        if w == 0 or h == 0:
            raise ValueError(f"{where} line {n}: {line[:80]!r} is a box without area (a width or a height of 0): "
                             "it covers no pixel, and this snippet leaves no row out unsaid")
        rows.append((int(fields[0]), xc, yc, w, h))
    if len(rows) > ID_MAX:
        raise ValueError(f"{where}: {len(rows)} boxes do not fit uint16 ids")
    return rows


def _paint(rows: list[Row], ny: int, nx: int, semantic: bool) -> np.ndarray:
    """The boxes of one table on a plane `ny` high and `nx` wide. A box covers every pixel it touches: its edges
    `(centre -+ size / 2) * image size` are moved outwards to pixel boundaries, then clipped to the image. The
    boxes are painted largest first, so the smaller of two that overlap is on top (file order breaks ties).
    instance: the 1-based row number in the table; semantic: class id + 1. 0 is background."""
    boxes = []
    for i, (cls, xc, yc, w, h) in enumerate(rows, 1):
        x0, x1 = max(math.floor((xc - w / 2) * nx + EDGE), 0), min(math.ceil((xc + w / 2) * nx - EDGE), nx)
        y0, y1 = max(math.floor((yc - h / 2) * ny + EDGE), 0), min(math.ceil((yc + h / 2) * ny - EDGE), ny)
        boxes.append((-(x1 - x0) * (y1 - y0), i, x0, y0, x1, y1, cls))
    out = np.zeros((ny, nx), np.uint16)
    for _, i, x0, y0, x1, y1, cls in sorted(boxes):
        out[y0:y1, x0:x1] = cls + 1 if semantic else i
    return out


def _ids_held(io: IO, tables: list[tuple[str, str]]) -> str:
    """Which class ids the array's tables hold and in how many boxes, for an error about params.classes. Each
    table is a file of its own, so at most SURVEY of them are read, evenly spaced through the array, one after
    another: the storage host allows a number of requests in a time, and asking for several at once only brings
    its refusals sooner."""
    step = max(1, math.ceil(len(tables) / SURVEY))
    read = tables[::step]
    ids = Counter(row[0] for path, url in read for row in _rows(io.fetch(url).read_bytes(), path))
    which = f"the {len(tables)} tables of this array" if step == 1 else (
        f"{len(read)} of the {len(tables)} tables of this array (every {step}th in path order; the others were "
        "not read)")
    if not ids:
        return f"{which} hold no box"
    return f"{which} hold the class ids {_cut([f'{i} ({n} boxes)' for i, n in sorted(ids.items())], 40)}"


class _Stack:
    """One image per z plane. Images: zcyx (RGB, c = R, G, B) or zyx (grey), uint8. Boxes: zyx, uint16."""

    def __init__(self, io: IO, images: list[tuple[str, str]], first: Head, tables: list[tuple[str, str]] | None,
                 mode: str | None, classes: list[str] | None) -> None:
        self._io, self._images, self._tables, self._mode, self._classes = io, images, tables, mode, classes
        self._yx, self._samples = first[:2], first[2]
        self._heads: dict[int, Head] = {0: first}
        self._colour = tables is None and first[2] == 3
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: its c planes are read in turn
        self.axes = "z" + ("c" if self._colour else "") + "yx"
        self.shape = (len(images),) + ((3,) if self._colour else ()) + self._yx
        self.dtype = np.dtype("uint8" if tables is None else "uint16")
        self.voxel_size_nm = None       # a box table has none, and a PNG's pHYs chunk is a print density
        self.access = "plane"           # one file per plane: any y/x region costs that whole image

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._images))[z])[inner].copy()   # IndexError out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(len(self._images))[z]]
        if planes:
            return np.stack(planes)
        return np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape, self.dtype)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._decoded(k) if self._tables is None else self._painted(k))
        return self._last[1]

    def _measured(self, k: int) -> Head:
        """Image k's (Y, X, samples) from its header, held against the first image's, which is the array's."""
        path, url = self._images[k]
        if k not in self._heads:
            self._heads[k] = _head(self._io, path, url)
        ny, nx, samples = self._heads[k]
        if (ny, nx) != self._yx:
            raise ValueError(f"{path} is {ny}x{nx} (Y x X) and the first image of the array ({self._images[0][0]}) "
                             f"{self._yx[0]}x{self._yx[1]}: this snippet reads images of one shape, and nothing "
                             "is padded or cropped. Narrow params.glob to the images of one shape")
        if self._tables is None and samples != self._samples:
            raise ValueError(f"{path} has {samples} sample(s) a pixel and the first image of the array "
                             f"({self._images[0][0]}) {self._samples}: an array holds grey or RGB images, not "
                             "both. Narrow params.glob to one kind")
        return ny, nx, samples

    def _decoded(self, k: int) -> np.ndarray:
        """Image k as (Y, X) or (3, Y, X), decoded whole: a PNG's rows are one deflate stream, each filtered
        against the row above."""
        ny, nx, samples = self._measured(k)
        path, url = self._images[k]
        a = np.asarray(imagecodecs.png_decode(self._io.fetch(url).read_bytes()))
        want = (ny, nx) + ((3,) if samples == 3 else ())
        if a.dtype != np.uint8 or a.shape != want:      # a tRNS chunk gives the decoded image an alpha sample
            raise ValueError(f"{path}: decoded as {a.dtype} {a.shape}, its header says uint8 {want}; this snippet "
                             "reads PNGs without transparency only")
        return np.moveaxis(a, 2, 0) if a.ndim == 3 else a

    def _painted(self, k: int) -> np.ndarray:
        """The boxes of image k's table on its plane. The image's own header is read (the image is not decoded):
        its shape must be the array's, the first image's."""
        ny, nx, _ = self._measured(k)
        path, url = self._tables[k]
        rows = _rows(self._io.fetch(url).read_bytes(), path)
        if self._classes is not None and any(row[0] >= len(self._classes) for row in rows):
            ids = Counter(row[0] for row in rows)
            raise ValueError(f"{path} holds the class ids {_cut([f'{i} ({n} boxes)' for i, n in sorted(ids.items())])}"
                             f", but params.classes names {len(self._classes)} class(es), ids 0.."
                             f"{len(self._classes) - 1}; params.classes is the class names in id order from 0, "
                             "one for every id the tables hold")
        return _paint(rows, ny, nx, self._mode == "semantic")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, mode, classes, count = (p.get(k) for k in ("glob", "boxes", "classes", "count"))
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be {GLOB_SAYS}, got {glob!r}")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (for the array of boxes; none for the images), "
                         f"got {mode!r}")
    if classes is not None and mode != "semantic":
        raise ValueError("params.classes belongs to boxes: semantic, whose values it names; leave it out for the "
                         f"images and for boxes: instance, which needs no class names (params.boxes is {mode!r})")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names in class id order, got {classes!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be the number of images, a whole number above 0, got {count!r}")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{TAKES}: one url, with no '::' (the pattern for the images below it goes in "
                         f"params.glob), got {list(src.urls)}")

    tree = _Tree(io, _listing(io, src.urls[0]))
    if glob is None:
        left = tree.look()
        raise ValueError(f"params.glob is required: {GLOB_SAYS}. Of the first page of each listing, "
                         + tree.offer(left, f"not looked at (the nearest {LOOKED} folders were, and the first "
                                            f"{SIBLINGS} subfolders of each)"))
    files, unlisted = tree.walk(glob)
    not_listed = "not listed, as no match of params.glob can lie in them"
    images = sorted((path, url) for path, url in files.items() if fnmatchcase(path, glob))
    if not images:
        raise ValueError(f"no file matches params.glob {glob!r}; {tree.offer(unlisted, not_listed)}")
    if count is not None and count != len(images):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} matches {len(images)} files; "
                         f"{tree.offer(unlisted, not_listed)}")
    if mode is None:
        return _Stack(io, images, _head(io, *images[0]), None, None, None)

    paths = [_table_path(path) for path, _ in images]
    if off := [path for (path, _), table in zip(images, paths) if table is None]:
        raise ValueError(f"params.glob {glob!r} matches {len(off)} file(s) under no `images` folder, e.g. {off[0]}"
                         f": with params.boxes it must be {GLOB_SAYS}")
    urls = [tree.find(table) for table in paths]
    if missing := [path for (path, _), url in zip(images, urls) if url is None]:
        raise ValueError(f"{len(missing)} of the {len(images)} images have no box table in the listing "
                         f"(<dir>/labels/<stem>.txt for <dir>/images/<stem>.png): {_cut(missing)}. An image "
                         "without boxes has an empty table; this snippet does not take a missing one for it")
    tables = list(zip(paths, urls))
    if mode == "semantic" and classes is None:
        raise ValueError("params.boxes 'semantic' needs params.classes: the class names in class id order, the "
                         "first is id 0 (a value is its class id + 1). The tables hold ids only, and the listing "
                         f"is not searched for a file that names them; {_ids_held(io, tables)}. boxes: instance "
                         "needs no class names")
    return _Stack(io, images, _head(io, *images[0]), tables, mode, classes)
