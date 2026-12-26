"""The single-page grey TIFFs of one folder of a GitHub repository, one file per z plane (`zyx`, the files' own
type), found through the folder's own listing; or, with `params.points`, the points each of those images has in a
headerless two-column text table of its own (one point per line, two numbers separated by a comma, a tab or
spaces, whole or with fractions, in pixels of that image), marked on the image's grid as a `zyx` uint16 label: a
point's pixel holds the 1-based number of its line (a points table, not masks).

The url is the folder's page on github.com, `https://github.com/<owner>/<repo>/tree/<ref>/<folder>` (ref: a
branch, a tag or a commit). raw.githubusercontent.com, which serves the files, has no directory index, so
`io.list` and a glob url cannot stand for them; the page is HTML that embeds the folder's listing as JSON (a
`<script data-target="react-app.embeddedData">` whose `payload.codeViewTreeRoute` holds `path`, the folder,
`refInfo.currentOid`, the commit, and `tree.items`, `{"name", "path", "contentType": "file" | "directory"}` per
entry, with `tree.totalCount`). The images are the folder's files that `params.glob` matches (fnmatch over the
file name; without it the .tif and .tiff files), sorted by name, and a file's url is
`https://raw.githubusercontent.com/<owner>/<repo>/<commit>/<path>`. Plain urls of TIFF files are taken instead of
a page, in the order the binding gives them.

The files of one folder differ in height and width. An array has one shape and one type:

- `params.size` [height, width]: the files of exactly that size, each plane its file and nothing added (one
  array per size). Open measures: it reads the header of every file chosen.
- `params.canvas` [height, width]: every file, unchanged at the top left of a plane of that size, 0 beyond it.
  Open reads the listing and the first file's header, nothing else.
- neither: open measures; files of one size are the array as they are, files of several sizes raise with the
  sizes and types that are there.

A label names the images of its raw (the same urls, `glob`, `size`, `canvas`) and `params.points`, the place of
an image's table relative to the image's folder with `{name}` for the image's file name without its extension
(`../Training Manual Coord/{name}_coords.csv`). `params.columns` says whether a line is `row column` (yx) or
`column row` (xy), and `params.origin` what the centre of the first pixel is called: 1 (MATLAB) or 0. A point
marks the pixel it lies in, `floor(coordinate - origin + 0.5)`.
"""
import json
import math
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
from typing import Callable, NamedTuple, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, BudgetExceeded, HostNotAllowed, NeedsFetch, Source

SPEC_VERSION = 1

UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~-")
HEX = frozenset("0123456789abcdef")
TIFF_ENDS = (".tif", ".tiff")
PAGE_HOST = "github.com"
FILE_HOST = "raw.githubusercontent.com"
EMBEDDED = b'data-target="react-app.embeddedData">'
BLOCK = 1 << 20      # a header read by range costs the file's first block: a file up to this long is staged whole
PIECE = 8 * BLOCK    # a file up to this long is one request when staged whole: `read` stages it
PARALLEL = 4         # headers measured at once
NAMED = 6            # names an error gives
LISTED = 60          # sizes an error lists
MAX_POINTS = 65535   # the label is uint16
COLUMNS = ("xy", "yx")
ORIGINS = (1, 0)
OUTSIDE = ("raise", "drop")
LABEL_ONLY = ("columns", "origin", "outside")
SEPARATOR = re.compile(r"\s*,\s*|\s+")
TAKES = ("this snippet takes either one url, the page of a folder of a GitHub repository, "
         f"https://{PAGE_HOST}/<owner>/<repo>/tree/<branch, tag or commit>/<folder>, whose files params.glob "
         "chooses (without it the folder's .tif and .tiff files), or plain urls of TIFF files (no '::', no "
         "params.glob)")
T = TypeVar("T")
Size = tuple[int, int]      # (height, width)


class _File(NamedTuple):
    path: str               # in the repository (Images and Results/.../x.tif), or the url of a plain file
    url: str                # where its bytes are
    points: str | None      # the url of its table, for a label


class _Head(NamedTuple):
    h: int
    w: int
    dtype: str              # the name of a native numpy type: uint8


class _Marks(NamedTuple):
    """How the points of a table are put on their image; None where the binding does not say."""
    yx: bool | None         # a line is row, column
    origin: int | None      # what the centre of the first pixel is called
    drop: bool              # a point off its image is left out instead of raising


class _Folder(NamedTuple):
    """What the page of a folder says."""
    path: str               # of the folder in the repository; "" for its top
    commit: str             # the commit the listing is of
    files: list[str]        # names, sorted
    folders: list[str]


def _quote(text: str) -> str:
    """Percent-encoded, every byte but the unreserved characters (a `/`, a space and a `+` too)."""
    return "".join(c if c in UNRESERVED else "".join(f"%{b:02X}" for b in c.encode()) for c in text)


def _quoted(path: str) -> str:
    return "/".join(_quote(part) for part in path.split("/"))


def _some(names: list[str]) -> str:
    return ", ".join(names[:NAMED]) + (f", ... ({len(names)} in all)" if len(names) > NAMED else "")


def _stem(name: str) -> str:
    return name.rpartition(".")[0] or name


# -- the files of the array


def _repository(url: str) -> tuple[str, str] | None:
    """(owner, repo) of the url of a folder's page on github.com; None for any other url."""
    scheme, sep, rest = url.partition("?")[0].partition("#")[0].partition("://")
    host, _, path = rest.partition("/")
    parts = path.split("/")     # <owner>, <repo>, tree, <ref>[, <folder> ...]
    if not (sep and scheme == "https" and host.lower() == PAGE_HOST and len(parts) >= 4 and all(parts[:4])
            and parts[2] == "tree"):
        return None
    return parts[0], parts[1]


def _folder(io: IO, url: str) -> _Folder:
    """The listing that the page of a folder embeds."""
    data = io.fetch(url).read_bytes()
    start = data.find(EMBEDDED)
    end = data.find(b"</script>", start)
    route = None
    if start >= 0 and end >= 0:
        try:
            doc = json.loads(data[start + len(EMBEDDED):end])
        except ValueError:
            doc = None
        payload = doc.get("payload") if isinstance(doc, dict) else None
        if isinstance(payload, dict):
            route = payload.get("codeViewTreeRoute", payload)
    ref = route.get("refInfo") if isinstance(route, dict) else None
    tree = route.get("tree") if isinstance(route, dict) else None
    items = tree.get("items") if isinstance(tree, dict) else None
    commit = ref.get("currentOid") if isinstance(ref, dict) else None
    if not (isinstance(items, list) and isinstance(route.get("path"), str) and isinstance(commit, str)
            and len(commit) == 40 and set(commit) <= HEX
            and all(isinstance(i, dict) and isinstance(i.get("name"), str) and i["name"]
                    and isinstance(i.get("contentType"), str) for i in items)):
        raise ValueError(f"{url} is not the page of a folder of a GitHub repository as this snippet reads it: "
                         "HTML with a <script type=\"application/json\" data-target=\"react-app.embeddedData\"> "
                         "whose payload.codeViewTreeRoute holds `path`, `refInfo.currentOid` (the commit) and "
                         "`tree.items` ({\"name\", \"path\", \"contentType\"} per entry). The url of a file "
                         f"(/blob/) is not one. It starts {data[:80]!r}. Where GitHub has changed its page, give "
                         f"the files as plain urls: https://{FILE_HOST}/<owner>/<repo>/<commit>/<path>; {TAKES}")
    total = tree.get("totalCount")
    if isinstance(total, int) and total != len(items):
        raise ValueError(f"{url}: the page lists {len(items)} of the folder's {total} entries (GitHub cuts a long "
                         "listing short), so the folder's files cannot be taken from it; give them as plain urls: "
                         f"https://{FILE_HOST}/<owner>/<repo>/<commit>/<path>")
    return _Folder(route["path"].strip("/"), commit,
                   sorted({i["name"] for i in items if i["contentType"] == "file"}),
                   sorted({i["name"] for i in items if i["contentType"] != "file"}))


def _holds(folder: _Folder) -> str:
    """What a folder offers: its files by extension, some of their names, and its folders."""
    ends = Counter(("." + n.rpartition(".")[2].lower()) if "." in n else "(no extension)" for n in folder.files)
    return (f"the folder {folder.path or '(the top of the repository)'} at commit {folder.commit} holds "
            f"{len(folder.files)} files"
            + (" (" + ", ".join(f"{n} {e}" for e, n in sorted(ends.items())) + f"): {_some(folder.files)}"
               if folder.files else "")
            + (f"; and {len(folder.folders)} folders, each with a page of its own: {_some(folder.folders)}"
               if folder.folders else ""))


def _beside(folder: list[str], template: str, name: str) -> list[str] | None:
    """The parts of the path that `template` names from `folder` (`..` is the folder above, {name} the image's
    file name without its extension); None when it leaves the top folder."""
    parts = list(folder)
    for part in template.split("/"):
        if part == "..":
            if not parts:
                return None
            parts.pop()
        elif part not in ("", "."):
            parts.append(part.replace("{name}", name))
    return parts


def _from_page(io: IO, url: str, owner: str, repo: str, glob: object,
               template: str | None) -> tuple[list[_File], str]:
    """(the files of the folder that `glob` matches, sorted by name; what the folder offers)."""
    folder = _folder(io, url)
    offer = _holds(folder)
    if glob is not None and (not isinstance(glob, str) or not glob or "/" in glob):
        raise ValueError("params.glob must be an fnmatch pattern over the names of the folder's files (no '/'), "
                         f"such as '*_aligned.tif', got {glob!r}; {offer}")
    chosen = [n for n in folder.files if (fnmatchcase(n, glob) if glob else n.lower().endswith(TIFF_ENDS))]
    if not chosen:
        raise ValueError((f"no file of the folder matches params.glob {glob!r}" if glob else
                          "the folder holds no .tif or .tiff file") + f"; {offer}")
    root = f"https://{FILE_HOST}/{owner}/{repo}/{folder.commit}/"
    here = [part for part in folder.path.split("/") if part]

    def at(parts: list[str]) -> str:
        return root + "/".join(_quote(part) for part in parts)

    if template is None:
        return [_File("/".join(here + [n]), at(here + [n]), None) for n in chosen], offer
    where = _beside(here, template.rpartition("/")[0], "")
    if where is None or "{name}" in template.rpartition("/")[0]:
        raise ValueError(f"params.points {template!r}: with the page of a folder, the tables are the files of one "
                         "folder of the same repository, so {name} is in the file name only and '..' does not "
                         f"leave the repository; the images are in {folder.path or 'its top folder'}")
    if where == here:
        tables = folder
    else:       # the same commit as the images, whatever the branch has become since
        page = f"https://{PAGE_HOST}/{owner}/{repo}/tree/{folder.commit}" + "".join("/" + _quote(p) for p in where)
        try:
            tables = _folder(io, page)
        except (HostNotAllowed, BudgetExceeded, MemoryError):
            raise
        except Exception as e:
            raise ValueError(f"params.points {template!r} names the folder {'/'.join(where) or '(the top)'} of the "
                             f"repository, relative to the images' folder {folder.path or '(the top)'}, and its "
                             f"page {page} could not be read ({type(e).__name__}: {str(e)[:200]}). A folder "
                             "beside the images' is '../<its name>/{name}<the rest of the table's name>', the "
                             f"name written as it is (spaces as spaces). Of the images' folder: {offer}") from e
    held, files, missing = set(tables.files), [], []
    for n in chosen:
        table = template.rpartition("/")[2].replace("{name}", _stem(n))
        if table not in held or (where == here and table == n):
            missing.append(f"{n} (its table would be {table})")
        files.append(_File("/".join(here + [n]), at(here + [n]), at(where + [table])))
    if missing:
        stem = _stem(chosen[0])
        near = [t for t in tables.files if t != chosen[0] and stem in t]
        raise ValueError(f"params.points {template!r} names no file for {len(missing)} of the {len(chosen)} "
                         f"images: {_some(missing)}. It is the place of an image's table relative to the image's "
                         "folder, with {name} for the image's file name without its extension, e.g. "
                         f"'../Manual Coord/{{name}}_coords.csv'. Of the tables' folder: {_holds(tables)}. Its "
                         f"files that hold the name of the first image, {stem}: {_some(near) or 'none'}. Of the "
                         f"images' folder: {offer}")
    return files, offer


def _given(urls: list[str], template: str | None) -> list[_File]:
    """Plain file urls, in the order given, each with the url its table has."""
    files = []
    for url in urls:
        scheme, sep, rest = url.partition("?")[0].partition("#")[0].partition("://")
        host, _, path = rest.partition("/")
        if "::" in url or not (sep and scheme in ("http", "https") and host and path and not path.endswith("/")):
            raise ValueError(f"{TAKES}, got {url}")
        table = None
        if template is not None:
            *folder, name = path.split("/")
            parts = _beside(folder, "/".join(_quote(part).replace("%7Bname%7D", "{name}")
                                             for part in template.split("/")), _stem(name))
            if parts is None:
                raise ValueError(f"params.points {template!r} leaves the host of {url}: it is the place of the "
                                 "image's table relative to the image's folder, e.g. "
                                 "'../Manual Coord/{name}_coords.csv'")
            table = f"{scheme}://{host}/" + "/".join(parts)
        files.append(_File(url, url, table))
    if len(set(urls)) != len(urls):
        raise ValueError(f"the urls name a file twice: {_some(sorted(u for u, n in Counter(urls).items() if n > 1))}")
    return files


# -- TIFF files


def _use(io: IO, f: _File, work: Callable[[tifffile.TiffFile], T], whole: int) -> T:
    """`work` on the TIFF of `f`, read by range; a file up to `whole` long, or one whose host serves no ranges,
    is staged whole (into the dataset cache) and read from there."""
    try:
        try:
            fh = io.open(f.url)
            try:
                if fh.seek(0, 2) > whole:
                    fh.seek(0)
                    with tifffile.TiffFile(fh) as tif:
                        return work(tif)
            finally:
                fh.close()
        except NeedsFetch:
            pass
        with tifffile.TiffFile(io.fetch(f.url)) as tif:
            return work(tif)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{f.path} ({f.url}) is not a TIFF file ({e}); leave it out of the array's files") from None


def _ranged(io: IO, f: _File, whole: int) -> bool:
    """Whether the file is read by range: it is longer than `whole` and its host says how long it is."""
    try:
        fh = io.open(f.url)
    except NeedsFetch:
        return False
    try:
        return fh.seek(0, 2) > whole
    finally:
        fh.close()


def _page(tif: tifffile.TiffFile, f: _File) -> tifffile.TiffPage:
    """The one page of a single-page grey TIFF; any other file raises, saying what it holds."""
    pages = len(tif.pages)
    page = tif.pages[0]
    dtype = np.dtype(page.dtype) if page.dtype is not None else None
    if (pages != 1 or page.axes != "YX" or page.samplesperpixel != 1 or dtype is None or dtype.kind not in "uif"
            or page.photometric != tifffile.PHOTOMETRIC.MINISBLACK):
        raise ValueError(f"{f.path} ({f.url}): a TIFF of {pages} page{'s' if pages != 1 else ''}, the first "
                         f"{page.dtype} {page.axes} {tuple(page.shape)}, photometric {page.photometric.name}; this "
                         "snippet reads single-page grey TIFFs (one sample per pixel, an integer or float type, "
                         "min-is-black) only. Leave the file out of the array's files")
    return page


def _head(tif: tifffile.TiffFile, f: _File) -> _Head:
    page = _page(tif, f)
    return _Head(int(page.imagelength), int(page.imagewidth), np.dtype(page.dtype).newbyteorder("=").name)


def _measure(io: IO, files: list[_File]) -> list[_Head]:
    """The height, width and type of every file, from its TIFF header, several files at once."""
    def measure(f: _File) -> _Head:
        return _use(io, f, lambda tif: _head(tif, f), BLOCK)

    if len(files) < 2:
        return [measure(f) for f in files]
    with ThreadPoolExecutor(PARALLEL) as pool:
        return list(pool.map(measure, files))


def _offered(files: list[_File], heads: list[_Head]) -> str:
    """What measured files offer `size` and `canvas`: their sizes and types."""
    kinds: dict[_Head, list[str]] = {}
    for f, head in zip(files, heads):
        kinds.setdefault(head, []).append(f.path.rpartition("/")[2])
    listed = sorted(kinds.items(), key=lambda item: (-len(item[1]), item[0]))
    return (f"the {len(files)} files are, as height x width and type, the most frequent first: "
            + "; ".join(f"{k.h}x{k.w} {k.dtype} x{len(v)} (e.g. {v[0]})" for k, v in listed[:LISTED])
            + (f"; ... ({len(listed) - LISTED} more)" if len(listed) > LISTED else "")
            + f". The smallest canvas that holds them all is canvas: [{max(k.h for k in kinds)}, "
              f"{max(k.w for k in kinds)}]")


# -- point tables


def _table(data: bytes, where: str) -> np.ndarray:
    """The lines of a headerless two-column table as (points, 2) floats, in file order; blank lines are not
    points, and an empty file is an image without points."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{where}: not a text file, so not a table of points") from None
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        fields = SEPARATOR.split(line.strip())
        try:
            a, b = (float(v) for v in fields)       # ValueError too when there are not two fields
        except ValueError:
            raise ValueError(f"{where} line {n}: {line[:80]!r} is not a point, two numbers separated by a comma, "
                             f"a tab or spaces ({len(fields)} fields); this snippet reads headerless tables of "
                             "two columns, one point per line") from None
        if not (math.isfinite(a) and math.isfinite(b)):
            raise ValueError(f"{where} line {n}: {line[:80]!r} is not a point on an image")
        rows.append((a, b))
    if len(rows) > MAX_POINTS:
        raise ValueError(f"{where}: {len(rows)} points do not fit the uint16 ids of this label")
    return np.array(rows, np.float64).reshape(-1, 2)


def _pixels(table: np.ndarray, yx: bool, origin: int) -> np.ndarray:
    """(points, 2) whole (y, x): the pixel each point lies in, pixel k reaching from k - 0.5 to k + 0.5 about
    its centre, which the table calls k + origin."""
    return np.floor((table if yx else table[:, ::-1]) - origin + 0.5).astype(np.int64)


def _on(pixels: np.ndarray, head: _Head) -> np.ndarray:
    return (pixels >= 0).all(axis=1) & (pixels[:, 0] < head.h) & (pixels[:, 1] < head.w)


def _fit(table: np.ndarray, head: _Head, image: np.ndarray | None = None) -> str:
    """What a table offers `columns` and `origin`: how its points lie on its image read each way."""
    if not len(table):
        return "the table holds no point"
    said = []
    for yx in (False, True):
        for origin in ORIGINS:
            pixels = _pixels(table, yx, origin)
            on = _on(pixels, head)
            text = f"columns {'yx' if yx else 'xy'}, origin {origin}: {int(on.sum())} of them lie on the image"
            if image is not None and on.any():
                text += f", where its mean is {float(image[pixels[on, 0], pixels[on, 1]].mean()):.6g}"
            said.append(text)
    lo, hi = table.min(axis=0), table.max(axis=0)
    whole = bool((table == np.floor(table)).all())
    return (f"the table holds {len(table)} points ({'whole numbers' if whole else 'with fractions'}), its first "
            f"column running {lo[0]:.9g} to {hi[0]:.9g} and its second {lo[1]:.9g} to {hi[1]:.9g}; the image is "
            f"{head.h}x{head.w} (height x width)"
            + (f" with a mean of {float(image.mean()):.6g}" if image is not None else "") + "; "
            + "; ".join(said) + " (a point marks pixel floor(coordinate - origin + 0.5))")


class _Planes:
    """One file per z plane, each at the top left of its plane and 0 beyond it: the images as they are stored,
    or (with `marks`) the points of each image's table as ids."""
    axes = "zyx"
    voxel_size_nm = None        # the files state no calibration (no resolution tags, or the writer's default)

    def __init__(self, io: IO, files: list[_File], heads: list[_Head] | None, plane: Size,
                 marks: _Marks | None) -> None:
        self._io, self._files, self._plane, self._marks = io, files, plane, marks
        self._heads: dict[int, _Head] = dict(enumerate(heads)) if heads is not None else {}
        self._measured = heads is not None
        self.shape = (len(files), *plane)
        # the first file is checked now: it is a picture this snippet reads and fits its plane
        first, pieces = _use(io, files[0], lambda tif: self._first(tif), BLOCK)
        self._heads.setdefault(0, first)
        self._type = np.dtype(first.dtype)      # of the images; a label's own type is uint16
        self.dtype = self._type if marks is None else np.dtype(np.uint16)
        # the first file's: a region costs the whole file when it is staged whole or is one compressed strip, and
        # the strips or rows that hold it when the file is read by range. A label plane costs its table
        self.access = "chunk" if marks is None and pieces and _ranged(io, files[0], PIECE) else "plane"
        self._strips: tuple[int, dict[int, np.ndarray]] = (-1, {})   # decoded strips of the last file read
        self._whole: tuple[int, np.ndarray] | None = None            # the last file decoded whole
        self._last: tuple[int, np.ndarray] | None = None             # the last label plane made
        if marks is not None:
            if marks.yx is None or marks.origin is None:
                self._undecided()
            self._last = (0, self._label(0))    # a first table that is no such table fails at open

    def _first(self, tif: tifffile.TiffFile) -> tuple[_Head, bool]:
        page = self._checked(0, tif)
        return _head(tif, self._files[0]), self._striped(page) and (self._plain(page) or len(page.dataoffsets) > 1)

    @staticmethod
    def _striped(page: tifffile.TiffPage) -> bool:
        return not page.is_tiled

    @staticmethod
    def _plain(page: tifffile.TiffPage) -> bool:
        """Whether the strips hold the samples as they are, so that single rows can be asked for."""
        return page.compression == 1 and page.predictor == 1 and page.fillorder == 1

    def _checked(self, k: int, tif: tifffile.TiffFile) -> tifffile.TiffPage:
        """The page of file k, which must be a grey picture of the size and type its plane expects."""
        f, (H, W) = self._files[k], self._plane
        page = _page(tif, f)
        head = _head(tif, f)
        if self._measured and head != self._heads[k]:
            was = self._heads[k]
            raise ValueError(f"{f.path} ({f.url}), plane {k}, is {head.h}x{head.w} {head.dtype} (height x width), "
                             f"but open measured {was.h}x{was.w} {was.dtype}: the file changed while it was read")
        if head.h > H or head.w > W:
            raise ValueError(f"{f.path} ({f.url}), plane {k}, is {head.h}x{head.w} (height x width), larger than "
                             f"params.canvas {H}x{W}; nothing is cropped. Bind without params.canvas and "
                             "params.size once: the error then states the sizes of all the array's files and the "
                             "smallest canvas that holds them")
        if k and head.dtype != self._type.name:
            raise ValueError(f"{f.path} ({f.url}), plane {k}, is {head.dtype} and the first file of the array "
                             f"({self._files[0].path}) {self._type.name}: an array has one type, and no value is "
                             "converted. Narrow the array's files to those of one type")
        self._heads.setdefault(k, head)
        return page

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ysel, xsel = region.get("y", slice(None)), region.get("x", slice(None))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._part(range(len(self._files))[z], ysel, xsel)      # IndexError when out of range, like numpy
        parts = [self._part(k, ysel, xsel) for k in range(len(self._files))[z]]
        if not parts:       # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane, bool)[ysel, xsel].shape), self.dtype)
        return np.stack(parts)

    def _part(self, k: int, ysel: int | slice, xsel: int | slice) -> np.ndarray:
        """Plane k at (ysel, xsel): the file (or its points) where it lies, 0 beyond its height and width."""
        height, width = self._plane
        if self._marks is not None:
            if self._last is None or self._last[0] != k:
                self._last = (k, self._label(k))
            return self._last[1][ysel, xsel].copy()
        ys = np.arange(height)[ysel]        # IndexError when out of range, like numpy
        lo, hi = (int(ys.min()), int(ys.max()) + 1) if ys.size else (0, 0)
        band = np.zeros((hi - lo, width), self.dtype)
        if ys.size:
            rows = self._file_rows(k, lo, hi)       # (the rows of [lo, hi) that the file has, its width)
            band[:rows.shape[0], :rows.shape[1]] = rows
        return band[ys - lo][..., xsel]

    # -- images

    def _file_rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of file k, as many of them as the file has, as (rows, its width)."""
        f = self._files[k]

        def rows(tif: tifffile.TiffFile) -> np.ndarray:
            page = self._checked(k, tif)
            h, w = int(page.imagelength), int(page.imagewidth)
            top = min(hi, h)
            if lo >= top:
                return np.empty((0, w), self.dtype)
            if not self._striped(page):     # tiles: the page is decoded whole
                if self._whole is None or self._whole[0] != k:
                    a = np.asarray(page.asarray())
                    if a.shape != (h, w):
                        raise ValueError(f"{f.path} ({f.url}): the page decodes as {a.dtype} {a.shape} where its "
                                         f"header states {h}x{w} (height x width)")
                    self._whole = (k, a.astype(self.dtype, copy=False))
                return self._whole[1][lo:top]
            per = min(int(page.rowsperstrip), h)
            if len(page.dataoffsets) != -(-h // per) or len(page.databytecounts) != len(page.dataoffsets):
                raise ValueError(f"{f.path} ({f.url}): {len(page.dataoffsets)} strips of {per} rows do not make "
                                 f"{h} rows")
            if self._strips[0] != k:
                self._strips = (k, {})
            parts = []
            for s in range(lo // per, (top - 1) // per + 1):
                first, a, b = s * per, max(lo, s * per), min(top, s * per + per)
                parts.append(self._strip(tif, page, f, s, min(per, h - first), w, a - first, b - first))
            return np.concatenate(parts)

        return _use(self._io, f, rows, PIECE)

    def _strip(self, tif: tifffile.TiffFile, page: tifffile.TiffPage, f: _File, s: int, rows: int, w: int,
               a: int, b: int) -> np.ndarray:
        """Rows [a, b) of strip s, which holds `rows` rows, as (b - a, w): their bytes alone when the strip is
        plain, else the decoded strip, kept while its file is the one being read."""
        offset, count = int(page.dataoffsets[s]), int(page.databytecounts[s])
        fh = tif.filehandle
        if self._plain(page):
            stored = self._type.newbyteorder(tif.byteorder)
            row = w * stored.itemsize
            if count < rows * row:
                raise ValueError(f"{f.path} ({f.url}): strip {s} is {count} bytes, {rows} rows of {w} "
                                 f"{self._type.name} pixels need {rows * row}")
            fh.seek(offset + a * row)
            data = fh.read((b - a) * row)
            if len(data) != (b - a) * row:
                raise ValueError(f"{f.path} ({f.url}): strip {s} ends early")
            return np.frombuffer(data, stored).reshape(b - a, w).astype(self.dtype, copy=False)
        kept = self._strips[1]
        if s not in kept:
            fh.seek(offset)
            decoded = page.decode(fh.read(count), s)[0] if count else None
            if decoded is None:     # an empty segment: tifffile reads it as 0
                decoded = np.zeros((rows, w), self.dtype)
            if decoded.size < rows * w or decoded.size % w:
                raise ValueError(f"{f.path} ({f.url}): strip {s} decodes to {decoded.size} {decoded.dtype} "
                                 f"samples, not {rows} rows of {w} pixels")
            kept[s] = decoded.reshape(-1, w)[:rows].astype(self.dtype, copy=False)
        return kept[s][a:b]

    # -- points

    def _size_of(self, k: int) -> _Head:
        """Image k's height, width and type, from its header (the image is not decoded)."""
        if k not in self._heads:
            _use(self._io, self._files[k], lambda tif: self._checked(k, tif), BLOCK)
        return self._heads[k]

    def _table_of(self, k: int) -> tuple[np.ndarray, str]:
        f = self._files[k]
        where = f"{f.points} (the points of {f.path})"
        return _table(self._io.fetch(f.points).read_bytes(), where), where

    def _label(self, k: int) -> np.ndarray:
        """The points of image k on its plane: ids on the image's own grid, 0 beyond it."""
        head, marks = self._size_of(k), self._marks
        table, where = self._table_of(k)
        pixels = _pixels(table, marks.yx, marks.origin)
        on = _on(pixels, head)
        if not on.all() and not marks.drop:
            n = int(np.flatnonzero(~on)[0])
            raise ValueError(f"{where}: {int((~on).sum())} of its points are not on the image, the first on line "
                             f"{n + 1} of its points ({table[n, 0]:.9g} {table[n, 1]:.9g}); a point off its image "
                             f"is not moved onto it. {_fit(table, head)}. Check params.columns and params.origin "
                             "against that; where they are right and a few points lie past an edge all the same, "
                             "params.outside: drop leaves those points out (their line numbers mark no pixel)")
        out = np.zeros(self._plane, np.uint16)
        ids = np.arange(1, len(pixels) + 1, dtype=np.uint16)[on]   # a line keeps its number when another is dropped
        out[pixels[on, 0], pixels[on, 1]] = ids     # two points in one pixel: the later line is kept
        return out

    def _undecided(self) -> None:
        """The error of a label bound without `columns` or `origin`: how the first table lies on its image."""
        f = self._files[0]
        head = self._size_of(0)
        image = _use(self._io, f, lambda tif: np.asarray(_page(tif, f).asarray()), PIECE)
        table, where = self._table_of(0)
        raise ValueError("params.columns and params.origin are required with params.points. columns: 'xy' when a "
                         "line of the table is column, row of the image (x first), 'yx' when it is row, column. "
                         "origin: what the table calls the centre of the image's first pixel, 1 (MATLAB, ImageJ's "
                         "1-based tables) or 0 (numpy, Python). The files do not say; the deposit's documentation "
                         f"does. Of the array's first image, {where}: {_fit(table, head, image)}. Points lie on "
                         "what they mark (where the image is brighter or darker than its mean); a table of an "
                         "image that is not square fits one way only when its points reach past the shorter "
                         "side; and a table that holds a coordinate below 0.5 is of origin 0, one that holds a "
                         "coordinate of width + 0.5 or more of origin 1")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _box(params: dict, key: str) -> Size | None:
    value = params.get(key)
    if value is None:
        return None
    if not (isinstance(value, list) and len(value) == 2 and all(map(_whole, value))):
        raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    return value[0], value[1]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    canvas, size = _box(p, "canvas"), _box(p, "size")
    glob, count, template = p.get("glob"), p.get("count"), p.get("points")
    columns, origin, outside = p.get("columns"), p.get("origin"), p.get("outside", "raise")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if canvas is not None and size is not None:
        raise ValueError("params.canvas and params.size are given together; an array is either every file on "
                         "planes of one canvas (canvas) or the files of one size as they are (size)")
    if template is None:
        if given := [k for k in LABEL_ONLY if k in p]:
            raise ValueError(f"params {given} belong to a label, which params.points makes of the array (the "
                             "place of an image's table relative to the image's folder, e.g. "
                             "'../Manual Coord/{name}_coords.csv'); leave them out for the images")
    elif not isinstance(template, str) or "{name}" not in template.rpartition("/")[2]:
        raise ValueError("params.points must be the place of an image's table relative to the image's folder, "
                         "with {name} for the image's file name without its extension in the table's file name, "
                         f"such as '../Manual Coord/{{name}}_coords.csv', got {template!r}")
    if columns is not None and columns not in COLUMNS:
        raise ValueError(f"params.columns must be one of {COLUMNS}, got {columns!r}")
    if origin is not None and (isinstance(origin, bool) or origin not in ORIGINS):
        raise ValueError(f"params.origin must be one of {ORIGINS}, got {origin!r}")
    if outside not in OUTSIDE:
        raise ValueError(f"params.outside must be one of {OUTSIDE}, got {outside!r}")
    marks = None if template is None else _Marks(None if columns is None else columns == "yx",
                                                 None if origin is None else int(origin), outside == "drop")

    if not src.urls:
        raise ValueError(f"{TAKES}, got no url")
    repository = [_repository(u) for u in src.urls]
    if any(repository):
        if len(src.urls) != 1:
            raise ValueError(f"{TAKES}, got {list(src.urls)}")
        files, offer = _from_page(io, src.urls[0], *repository[0], glob, template)
    else:
        if glob is not None:
            raise ValueError("params.glob chooses among the files of a folder's page, and the urls are plain "
                             f"files; {TAKES}")
        files, offer = _given(list(src.urls), template), ""

    def counted(chosen: list[_File], offered: str) -> list[_File]:
        if count is not None and len(chosen) != count:
            raise ValueError(f"{len(chosen)} files are selected ({_some([f.path.rpartition('/')[2] for f in chosen])}"
                             f"), not params.count {count}: the folder changed, or the binding is wrong; {offered}")
        return chosen

    if canvas is not None:      # nothing to measure
        return _Planes(io, counted(files, offer), None, canvas, marks)

    heads = _measure(io, files)
    offered = _offered(files, heads)
    if size is None:
        sizes = {(head.h, head.w) for head in heads}
        if len(sizes) > 1:
            raise ValueError("the array's files are of several sizes, and an array has one shape. Give "
                             "params.size [height, width] for the files of exactly that size as they are (one "
                             "array per size), or params.canvas [height, width] for every file on planes of that "
                             "size, each unchanged at the top left with 0 beyond it (open then reads no header "
                             f"but the first file's). Of the files chosen, {offered}")
        size = sizes.pop()
    kept = [i for i, head in enumerate(heads) if (head.h, head.w) == size]
    if not kept:
        raise ValueError(f"no file measures params.size {size[0]}x{size[1]} (height x width); {offered}")
    if len({heads[i].dtype for i in kept}) > 1:
        raise ValueError(f"the files of {size[0]}x{size[1]} (height x width) are of several types, and an array "
                         f"has one: choose the files of one type (a narrower params.glob); {offered}")
    return _Planes(io, counted([files[i] for i in kept], offered), [heads[i] for i in kept], size, marks)
