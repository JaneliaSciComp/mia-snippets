"""One real-valued column of a per-picture table, thresholded, as a binary label over pictures that are members
of a zip, on the planes of jpeg-png-zip-sizes-glob-i565: plane k is 1 on the pixels picture k occupies where
float(the cell of `params.column` in the row of picture k) > `params.threshold`, and 0 everywhere else (zyx,
uint8).

Such a dataset is a zip of tiles whose only annotation is a table of scores: one row per tile, a column with
the tile's path and one column of non-negative reals per class (Zenodo 1470797, plaquebox: `Tiles.zip` holds
`tiles/<split>/<slide>/<tile>.jpg` and `tiles/<split>.csv` with `imagename` = `<slide>/<tile>.jpg` and the
columns cored, diffuse and CAA, cells such as 0.0, 0.3953, 1.0, 2.0 and 3.4807692307692313, which the authors'
code turns into labels with `> 0.99`). Several columns can pass the threshold in one row, so each column is one
binary array: a binding lists this snippet once per column it presents.

The pictures are read by jpeg-png-zip-sizes-glob-i565, and this snippet chooses, orders and places them as that
one does: the members `params.glob` matches, sorted by name as strings within a zip, the zips in url order;
with `params.size` the pictures of exactly that size, each plane its picture; with `params.canvas` every
picture, each in the centre of a plane of that size (rows (H - h) // 2 to + h, columns (W - w) // 2 to + w)
with 0 around it, which is fill and has no label.

A row belongs to the picture whose member name is `params.prefix` followed by the row's cell of
`params.path_column`, as text ('tiles/validation/' + 'NA_4896_02_AB17-24/neg_NA_4896_02_AB17-24_0_10_1.jpg').
The pictures the glob matches and the rows of the tables must name each other one to one: a picture without a
row, a row without a picture, a path in two rows, a member that does not lie below the prefix and a cell of
the column that is not a plain decimal number are refused with what the files hold.

With `canvas`, open reads the zips' directories and the tables and no picture; `read` reads the header of the
picture of a plane whose value is 1 (where it lies decides which pixels are 1) and nothing of a plane whose
value is 0. With `size`, or with neither, open reads the header of every matched picture, as the raw's snippet
does. No pixel is ever decoded.
"""
import csv
import math
import re
import struct
from collections import Counter
from fnmatch import fnmatchcase
from io import StringIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-threshold-column-jpeg-png-zip-sizes-glob-i1761"
RAW = "jpeg-png-zip-sizes-glob-i565"    # the snippet that reads the pictures on the same planes
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
HEAD = 1 << 16              # bytes of a JPEG read first when only its header is wanted
TABLE_ENDS = (".csv", ".tsv")
SEPARATORS = {",": "','", ";": "';'", "\t": "a tab"}
MAX_TABLE = 1 << 28         # bytes of a table this snippet reads whole
SIZES = 12                  # sizes an error lists
FOLDERS = 12                # folders an error lists
COLUMNS = 80                # columns an error lists
EXAMPLES = 8                # pictures, rows or cells named in an error
CUT = 80                    # characters of a cell or name shown in an error
NUMBER = re.compile(r"\d+")
# a cell this snippet reads as a number: a plain decimal, with an exponent or not ('0.0', '3.4807692307692313',
# '2', '1e-3'); not 'nan', 'inf', '1_0', '0x1' or an empty cell, which float() would take or which say nothing
DECIMAL = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")

Size = tuple[int, int]      # (height, width)


class _Picture:
    """One member that the glob matches: its zip, its member name, the name errors call it by, and its key,
    the member name below params.prefix, which a row's cell of params.path_column equals."""

    def __init__(self, z: ZipFile, url: str, member: str) -> None:
        self.zip, self.member = z, member
        self.name = f"{url}::{member}"
        self.key = ""


def _show(text: str) -> str:
    """`text` as an error shows it: quoted, and cut when it is long (cells and member names are untrusted)."""
    return repr(text if len(text) <= CUT else text[:CUT] + "...")


def _more(items: list[str], limit: int = EXAMPLES) -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{', '.join(items[:limit]) or 'none'}{rest}"


# ---- the pictures: the members of the zips, their order and their sizes (as jpeg-png-zip-sizes-glob-i565) ----

def _jpeg_size(data: bytes) -> Size | None:
    """(height, width) from the frame header (SOFn) of the JPEG whose first bytes are `data`, or None when the
    frame header lies past them."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise ValueError("no marker where one is due")
        marker = data[i + 1]
        if marker == 0xFF:                                      # a fill byte before a marker
            i += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # markers without a segment
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # SOFn: length, precision, Y, X
            if i + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return height, width
        elif marker in (0xD9, 0xDA):
            raise ValueError("image data before any frame header")
        else:
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _header(p: _Picture) -> Size:
    """(height, width) of picture `p` from its header (a PNG's IHDR, a JPEG's frame header), told to be one or
    the other by its first bytes: the first bytes of the member are inflated, not the member. Which PNGs and
    JPEGs can be decoded is the raw's snippet's to judge; a label needs the size only."""
    with p.zip.open(p.member) as member:
        data = member.read(32)      # a PNG's signature and IHDR
        if data[:8] == PNG:
            if len(data) < 24 or data[12:16] != b"IHDR":
                raise ValueError(f"{p.name}: a PNG cut short or without an IHDR chunk")
            width, height = struct.unpack(">II", data[16:24])
            size: Size | None = (height, width)
        elif data[:3] == JPEG:
            data += member.read(HEAD)   # a JPEG's frame header follows its metadata segments
            try:
                size = _jpeg_size(data)
                if size is None:        # metadata (EXIF, a colour profile, a thumbnail) longer than HEAD
                    size = _jpeg_size(data + member.read())
            except ValueError as e:
                raise ValueError(f"{p.name}: not a readable JPEG header ({e})") from None
            if size is None:
                raise ValueError(f"{p.name}: a JPEG without a frame header")
        else:
            raise ValueError(f"{p.name} is neither a PNG nor a JPEG (starts {data[:8]!r}); params.glob must "
                             f"match the pictures only, as the glob of the paired raw ({RAW}) does")
    if not size[0] or not size[1]:
        raise ValueError(f"{p.name}: the header states the size {size[0]}x{size[1]} (height x width)")
    return size


def _open_zip(url: str, io: IO, staged: bool) -> ZipFile:
    """The zip at `url`: staged whole when the binding asks for it, else read by range when it can be (a plain
    URL, a stored member of an outer zip) and staged whole when it cannot (a deflated member of an outer zip, a
    server without Range)."""
    try:
        if staged:
            return ZipFile(io.fetch(url))
        try:
            return ZipFile(io.open(url))
        except NeedsFetch:
            return ZipFile(io.fetch(url))
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}); the urls are the zips that hold the pictures, as the paired "
                         f"raw ({RAW}) is bound with them, and the tables, urls whose path ends .csv or .tsv") from e


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files of each extension, largest first. Folders
    that differ only in their numbers are one line, each number written `#` (`images/#day/mice#/`)."""
    found: dict[str, Counter[str]] = {}
    folders: dict[str, set[str]] = {}
    for n in z.namelist():
        if not n.endswith("/"):
            folder, _, file = n.rpartition("/")
            line = NUMBER.sub("#", folder) + "/" if folder else "(top level)"
            folders.setdefault(line, set()).add(folder)
            found.setdefault(line, Counter())[
                "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))}"
             + (f" in {len(folders[d])} folders)" if len(folders[d]) > 1 else ")") for d in order[:FOLDERS]]
    return "; ".join(lines) + (f"; and {len(order) - FOLDERS} more folders" if len(order) > FOLDERS else "")


def _matched(urls: list[str], glob: object, staged: bool, io: IO) -> list[_Picture]:
    """The pictures the glob matches, in the raw's order (sorted by name as strings within a zip, the zips in
    url order), from the zips' directories alone."""
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'set/images/*', got {glob!r}")
    for url in urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the pattern "
                             "for the pictures inside it goes in params.glob")
    urls = [u for url in urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    found: list[_Picture] = []
    for url in urls:
        z = _open_zip(url, io, staged)
        names = sorted(n for n in z.namelist() if not n.endswith("/") and fnmatchcase(n, glob or ""))
        if not names:
            what = f"no member of {url} matches {glob!r}" if glob else "params.glob is missing"
            raise ValueError(f"{what}; give params.glob the pattern the paired raw ({RAW}) is bound with, a "
                             "pattern over the member names anchored at the folder of the pictures, such as "
                             f"'<folder>/*'. {url} holds: {_folders(z)}")
        found += [_Picture(z, url, n) for n in names]
    return found


def _offered(pictures: list[_Picture], sizes: list[Size]) -> str:
    """What the pictures offer `size` and `canvas`: each size with its number of files, the most frequent
    first, and the canvas that holds them all with the share of it that would be fill."""
    count = Counter(sizes)
    first: dict[Size, str] = {}
    for p, s in zip(pictures, sizes):
        first.setdefault(s, p.member)
    order = sorted(count, key=lambda s: (-count[s], s))
    listed = "; ".join(f"[{s[0]}, {s[1]}] has {count[s]} (the first is {first[s]})" for s in order[:SIZES])
    if len(order) > SIZES:
        listed += f"; and {len(order) - SIZES} more sizes"
    H, W = max(s[0] for s in sizes), max(s[1] for s in sizes)
    fill = 1 - sum(h * w for h, w in sizes) / (len(sizes) * H * W)
    return (f"the {len(pictures)} files matched have {len(order)} different sizes [height, width]: {listed}. The "
            f"canvas that holds them all is [{H}, {W}], of which {fill:.0%} would be fill")


class _Table:
    """A CSV table as text: the header's names, and each data row with the line it ends on."""

    def __init__(self, url: str, separator: str, header: list[str], rows: list[list[str]], lines: list[int]) -> None:
        self.url, self.separator, self.header, self.rows, self.lines = url, separator, header, rows, lines

    def column(self, index: int) -> list[str]:
        return [row[index] for row in self.rows]


def _is_table(url: str) -> bool:
    """Whether the url names a table: its path, or the member it names, ends .csv or .tsv (a query and a
    trailing /content left out)."""
    path = url.partition("?")[0].partition("#")[0].lower()
    return path.removesuffix("/content").endswith(TABLE_ENDS)


def _separator(text: str) -> str:
    """The table's separator: of comma, semicolon and tab, the one that cuts the header line into the most
    fields."""
    best, most = ",", 1
    for separator in SEPARATORS:
        try:
            fields = len(next(csv.reader(StringIO(text[:1 << 20], newline=""), delimiter=separator), []))
        except csv.Error:
            continue
        if fields > most:
            best, most = separator, fields
    return best


def _read_table(path: Path, url: str) -> _Table:
    """The table at `path` (UTF-8, a BOM accepted; separated by commas, semicolons or tabs): a header line, then
    one row per picture. Names and cells lose the blanks around them. Empty lines are passed over; a row with
    another number of fields than the header raises."""
    if path.stat().st_size > MAX_TABLE:
        raise ValueError(f"{url} is {path.stat().st_size} bytes, more than the {MAX_TABLE} of a table this "
                         "snippet reads whole")
    data = path.read_bytes()
    if data[:4] == b"PK\x03\x04":
        raise ValueError(f"{url} is a zip, not a table: a url whose path ends .csv or .tsv is read as a table")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{url} is not UTF-8 text ({e}), so it is not a table this snippet reads") from e
    separator = _separator(text)
    header: list[str] | None = None
    rows: list[list[str]] = []
    lines: list[int] = []
    reader = csv.reader(StringIO(text, newline=""), delimiter=separator)
    try:
        for row in reader:
            if not any(cell.strip() for cell in row):
                continue
            cells = [cell.strip() for cell in row]
            if header is None:
                header = cells
            elif len(cells) != len(header):
                raise ValueError(f"{url} line {reader.line_num}: {len(cells)} fields, but the header names "
                                 f"{len(header)} columns ({_more([_show(h) for h in header], COLUMNS)}); this "
                                 f"snippet reads a table with a header line, separated by {SEPARATORS[separator]} "
                                 "here")
            else:
                rows.append(cells)
                lines.append(reader.line_num)
    except csv.Error as e:
        raise ValueError(f"{url} line {reader.line_num}: not CSV ({e})") from e
    if header is None or not rows:
        raise ValueError(f"{url} has no rows under a header line: not a table with one row per picture")
    return _Table(url, separator, header, rows, lines)


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _offer(tables: list[_Table], threshold: object) -> str:
    """What the tables offer `column` and `path_column`: the columns whose cells are all numbers, each with its
    range, its cells above 0 and (where params.threshold is a number) its cells above the threshold; the columns
    whose cells all differ, with examples; and the others. The columns are those of the first table; the
    counts are over all the tables that share its header."""
    first = tables[0]
    same = [t for t in tables if t.header == first.header]
    rows = sum(len(t.rows) for t in same)
    numeric: list[str] = []
    ids: list[str] = []
    others: list[str] = []
    for i, name in enumerate(first.header):
        cells = [v for t in same for v in t.column(i)]
        distinct = set(cells)
        if all(DECIMAL.fullmatch(v) for v in distinct):
            numbers = np.array([float(v) for v in cells])
            said = (f"{_show(name)} ({len(distinct)} values from {numbers.min():g} to {numbers.max():g}, "
                    f"{int((numbers > 0).sum())} cells > 0")
            if _number(threshold):
                said += f", {int((numbers > threshold).sum())} cells > {threshold!r}"
            numeric.append(said + ")")
        elif len(distinct) == len(cells):
            ids.append(f"{_show(name)} (e.g. {_more([_show(v) for v in cells], 3)})")
        else:
            others.append(f"{_show(name)} ({len(distinct)} values, e.g. {_more([_show(v) for v in sorted(distinct)], 3)})")
    where = first.url
    if len(tables) > 1:
        where = f"the {len(same)} of the {len(tables)} tables that have the header of {first.url}"
    return (f"{where}: {rows} rows and {len(first.header)} columns, separated by {SEPARATORS[first.separator]}. "
            f"Columns whose cells are all numbers, of which params.column is one: {_more(numeric, COLUMNS)}. "
            f"Columns of text whose cells all differ, of which params.path_column is one: {_more(ids, COLUMNS)}. "
            f"The other columns: {_more(others, COLUMNS)}")


def _column(tables: list[_Table], table: _Table, name: object, param: str, what: str, threshold: object) -> int:
    """The index in `table` of the column `name`, which must be one of its header's, once."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"params.{param} is needed, the name of the column that holds {what} (got {name!r}); "
                         f"{_offer(tables, threshold)}")
    at = [i for i, h in enumerate(table.header) if h == name.strip()]
    if len(at) != 1:
        problem = "is not a column of" if not at else f"names {len(at)} columns of"
        raise ValueError(f"params.{param}: {name!r} {problem} {table.url}; {_offer(tables, threshold)}")
    return at[0]


def _keys(pictures: list[_Picture], prefix: object, cells: list[str]) -> None:
    """Gives each picture its key: its member name below `prefix`. `cells` are the paths as the table writes
    them, shown (with the prefix that would fit them, where one does) when the prefix is missing or does not
    fit."""
    known = set(cells)
    fits = ""
    for p in pictures[:EXAMPLES]:       # the prefix that makes a member a cell: the member less a cell it ends on
        cuts = [0] + [i + 1 for i, c in enumerate(p.member) if c == "/"]
        found = [p.member[:i] for i in cuts if p.member[i:] in known]
        if found:
            fits = (f". {_show(p.member)} is the prefix {found[0]!r} followed by the cell "
                    f"{_show(p.member[len(found[0]):])}")
            break
    asked = ("the text a row's cell of params.path_column lacks to be the member name of its picture, the folder "
             "the cells are relative to with its '/', e.g. 'tiles/validation/' where the member is "
             "'tiles/validation/slide/a.jpg' and the cell 'slide/a.jpg'; '' where the cell is the whole member name. "
             f"The member names are {_more([_show(p.member) for p in pictures], 4)}; the cells of "
             f"params.path_column are {_more([_show(c) for c in cells], 4)}{fits}")
    if not isinstance(prefix, str):
        raise ValueError(f"params.prefix is needed: {asked} (got {prefix!r})")
    outside = [_show(p.member) for p in pictures if not p.member.startswith(prefix)]
    if outside:
        raise ValueError(f"params.prefix {prefix!r} is not the start of {len(outside)} of the {len(pictures)} "
                         f"member names params.glob matches: {_more(outside)}. Every picture has a row, so every "
                         f"member lies below the prefix; it is {asked}")
    for p in pictures:
        p.key = p.member[len(prefix):]


def _values(tables: list[_Table], pictures: list[_Picture], params: dict) -> np.ndarray:
    """For each picture 1 where its cell of `params.column` is above `params.threshold`, else 0: the cell of the
    row whose `params.path_column` is the picture's member name below `params.prefix`. Refused: a cell that is
    not a plain decimal number, a path in two rows, two pictures of one path, a picture without a row and a row
    without a picture."""
    threshold = params.get("threshold")
    cells: dict[str, tuple[float, str]] = {}    # path -> (its cell of the column, where its row is)
    twice: list[str] = []
    wrong: list[str] = []
    shown: list[str] = []
    rows = 0
    name = ""
    for table in tables:
        path_column = _column(tables, table, params.get("path_column"), "path_column",
                              "each picture's path below params.prefix", threshold)
        column = _column(tables, table, params.get("column"), "column", "a number for each picture", threshold)
        if path_column == column:
            raise ValueError(f"params.column and params.path_column both name {table.header[column]!r}: one "
                             f"holds a number for each picture, the other the picture's path; "
                             f"{_offer(tables, threshold)}")
        name = table.header[column]
        rows += len(table.rows)
        for row, line in zip(table.rows, table.lines):
            key, cell = row[path_column], row[column]
            where = f"{table.url} line {line}" if len(tables) > 1 else f"line {line}"
            shown.append(key)
            number = float(cell) if DECIMAL.fullmatch(cell) else math.nan
            if not math.isfinite(number):
                wrong.append(f"{_show(cell)} ({where}, path {_show(key)})")
            if key in cells:
                twice.append(f"{_show(key)} ({cells[key][1]} and {where})")
            else:
                cells[key] = (number, where)
    if wrong:
        raise ValueError(f"column {name!r} holds {len(wrong)} cells that are not plain decimal numbers: "
                         f"{_more(wrong)}. This snippet compares a number with params.threshold and does not "
                         f"guess what another cell means (an empty cell is not 0); {_offer(tables, threshold)}")
    if not _number(threshold):
        raise ValueError(f"params.threshold is needed, a number: a picture has the class where float(its cell of "
                         f"params.column) > threshold, and has it not where the cell is equal or below (got "
                         f"{threshold!r}). The table does not say it: take it from the record's documents or the "
                         f"authors' code (0.99 where the code reads `labels > 0.99`). {_offer(tables, threshold)}")
    if twice:
        raise ValueError(f"column {params['path_column']!r} holds {len(twice)} paths in more than one row: "
                         f"{_more(twice)}. A picture has one row, and this snippet does not choose between two")
    _keys(pictures, params.get("prefix"), shown)
    by_key: dict[str, _Picture] = {}
    shared: list[str] = []
    for p in pictures:
        if p.key in by_key:
            shared.append(f"{_show(p.key)} ({by_key[p.key].name} and {p.name})")
        by_key.setdefault(p.key, p)
    if shared:
        raise ValueError(f"{len(shared)} paths below params.prefix {params['prefix']!r} are those of more than "
                         f"one picture: {_more(shared)}. A row belongs to one picture: bind the zips that hold "
                         "the same member names as separate arrays, each with its table")
    bare = [_show(p.key) for p in pictures if p.key not in cells]
    stray = [f"{_show(key)} ({where})" for key, (_, where) in cells.items() if key not in by_key]
    if bare or stray:
        raise ValueError(f"the tables and the zips do not name the same pictures: params.glob matches "
                         f"{len(pictures)} pictures and column {params['path_column']!r} holds {rows} rows; "
                         f"{len(bare)} pictures have no row: {_more(bare)}; {len(stray)} rows have no picture: "
                         f"{_more(stray)}. A row belongs to the picture whose member name is params.prefix "
                         f"{params['prefix']!r} followed by the row's cell of params.path_column, as text. Bind "
                         "the zips together with their tables, a glob that matches the pictures the tables "
                         "list, and the prefix the cells are relative to")
    return np.array([cells[p.key][0] > threshold for p in pictures], dtype=np.uint8)


# ---- the label ----

class _ColumnPlanes:
    """zyx uint8, one plane per picture: 1 on the pixels the picture occupies where its cell of the column is
    above the threshold, 0 on the other pictures and on the fill of a canvas."""

    axes = "zyx"                    # z is there for one picture too
    dtype = np.dtype(np.uint8)
    voxel_size_nm = None            # a table states none, and the raw's snippet states none

    def __init__(self, pictures: list[_Picture], values: np.ndarray, plane: Size, padded: bool, column: str,
                 threshold: float) -> None:
        self.column = column                            # the column's name as the table writes it
        self.threshold = threshold
        self.members = [p.name for p in pictures]       # the picture of each z plane
        self.values = values                            # 1 where the picture's cell > threshold, of each z plane
        self._pictures = pictures
        self._plane = plane
        self._padded = padded       # True: a canvas, pictures centred in 0. False: every picture is the plane
        self._sizes: dict[int, Size] = {}               # the sizes of the canvas pictures read so far
        self.shape: tuple[int, ...] = (len(pictures), *plane)
        # canvas: a read of any box of a plane whose value is 1 costs that picture's header, so the unit is the
        # plane. size: every header was read at open and a read touches no file
        self.access: str = "plane" if padded else "chunk"

    def _rect(self, k: int) -> tuple[int, int, int, int]:
        """(top, left, height, width) of picture k on its plane."""
        H, W = self._plane
        if not self._padded:
            return 0, 0, H, W
        if k not in self._sizes:
            self._sizes[k] = _header(self._pictures[k])
        h, w = self._sizes[k]
        if h > H or w > W:
            raise ValueError(f"{self._pictures[k].name}: the picture is {h}x{w} (height x width), larger than "
                             f"params.canvas {H}x{W}; nothing is cropped, so give the canvas the paired raw "
                             f"({RAW}) is bound with, one that holds the largest picture of the array")
        return (H - h) // 2, (W - w) // 2, h, w

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        ks, ys, xs = np.arange(self.shape[0])[z], np.arange(self._plane[0])[y], np.arange(self._plane[1])[x]
        k, rows, cols = np.atleast_1d(ks), np.atleast_1d(ys), np.atleast_1d(xs)     # IndexError as numpy raises it
        out = np.zeros((len(k), len(rows), len(cols)), self.dtype)
        for i, plane in enumerate(k.tolist()):
            if self.values[plane]:      # a plane whose value is 0 is 0 throughout, wherever its picture lies
                top, left, h, w = self._rect(plane)
                on_y = (rows >= top) & (rows < top + h)
                on_x = (cols >= left) & (cols < left + w)
                out[i] = on_y[:, None] & on_x[None, :]
        return out[tuple(0 if np.ndim(a) == 0 else slice(None) for a in (ks, ys, xs))]


def _pair(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    size, canvas, staged = p.get("size"), p.get("canvas"), p.get("staged", False)
    for key, value in (("size", size), ("canvas", canvas)):
        if value is not None and not _pair(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if size is not None and canvas is not None:
        raise ValueError(f"params.size {size} and params.canvas {canvas} are both given: an array is the pictures "
                         "of one size as they are (size), or every picture on a canvas (canvas), not both; give "
                         f"the one the paired raw ({RAW}) is bound with")
    if not isinstance(staged, bool):
        raise ValueError(f"params.staged must be true or false, got {staged!r}")
    if p.get("threshold") is not None and not _number(p["threshold"]):
        raise ValueError(f"params.threshold must be a number such as 0.99, got {p['threshold']!r}")
    tables = [u for u in src.urls if _is_table(u)]
    zips = [u for u in src.urls if not _is_table(u)]
    if not tables or not zips:
        raise ValueError(f"{NAME} takes the zips that hold the pictures, as the paired raw ({RAW}) is bound with "
                         "them, and the tables that hold a row for each of their pictures, urls whose path ends "
                         f".csv or .tsv (a plain url, or a zip member as <zip url>::<member>); got {list(src.urls)}")
    if len(set(tables)) != len(tables):
        raise ValueError("the urls name the same table twice")

    pictures = _matched(zips, p.get("glob"), staged, io)
    values = _values([_read_table(io.fetch(url), url) for url in tables], pictures, p)
    column, threshold = p["column"].strip(), float(p["threshold"])
    if canvas is not None:
        return _ColumnPlanes(pictures, values, (canvas[0], canvas[1]), True, column, threshold)
    sizes = [_header(q) for q in pictures]
    if size is None and len(set(sizes)) == 1:       # one size: the array is every picture as it is
        return _ColumnPlanes(pictures, values, sizes[0], False, column, threshold)
    if size is None:
        raise ValueError(f"the pictures differ in size and an array has one shape: {_offered(pictures, sizes)}. "
                         f"Give params.size or params.canvas as the paired raw ({RAW}) is bound with it")
    kept = [k for k, s in enumerate(sizes) if s == (size[0], size[1])]
    if not kept:
        raise ValueError(f"no matched picture has params.size {size}: {_offered(pictures, sizes)}")
    return _ColumnPlanes([pictures[k] for k in kept], values[kept], (size[0], size[1]), False, column, threshold)
