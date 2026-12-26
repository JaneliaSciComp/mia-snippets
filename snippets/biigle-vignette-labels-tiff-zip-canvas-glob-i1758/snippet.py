"""The two tables of a BIIGLE vignette export, `annotations.csv` and `labels.csv`, as a label over the vignettes
they describe: single-plane TIFFs of differing height and width that are members of a zip, on the canvas planes of
tiff-grey-lut-zip-canvas-glob-i493. Plane k holds either the class of vignette k (`label: class`) or the box of its
annotation (`label: box`), and 0 around it.

Such an export is a folder per slide image in a zip (Zenodo 5517381: six zips, 20 folders, 13,421 vignettes):

    <folder>/<slide>.anId_<id>.x_<x>.y_<y>.tif   one vignette per annotation, cut out of the slide image
    <folder>/annotations.csv   one row per vignette: AnnotationID, VignetteFilename, VignetteWidth, VignetteHeight
                               and the annotation's box in the vignette's own pixels, VignetteAnnotationX1/Y1/X2/Y2
    <folder>/labels.csv        one row per label attached to an annotation: AnnotationID, LabelName, LabelTreeId

Both tables are semicolon separated with a header line and text cells in double quotes. The vignettes are read by
tiff-grey-lut-zip-canvas-glob-i493, zyx, one per z plane, each unchanged in the centre of a canvas (height, width)
with 0 around it. This snippet presents the tables on those planes: the same members (`params.glob`), in the same
order (`params.key`, digit runs comparing as numbers), on the same canvas (`params.canvas`, or the largest height
and the largest width among the vignettes). Vignette k of h x w lies at rows (H - h) // 2 to + h and columns
(W - w) // 2 to + w of its plane.

A vignette's row in `annotations.csv` is the one of its own folder whose VignetteFilename is the member's file
name; that row's AnnotationID finds its rows in the folder's `labels.csv`.

- `label: class`, uint8: the vignette's rectangle holds the 1-based position in `params.classes` of its LabelName.
  An annotation may have several label rows (a taxon and 'pleural view'); its class is then the one of them that
  stands first in `params.classes`.
- `label: box`, uint32: the pixels of columns X1..X2 and rows Y1..Y2 of the vignette, both ends included, cut at
  the vignette's edges, hold the AnnotationID.

Every zip's directory and the tables of the folders the glob reaches are read when the array is opened. Of a
vignette only the height and width in its first IFD are read (no pixel is decoded): of every vignette at open when
the canvas is measured, of the first at open and of vignette k when plane k is read when the canvas is given.
"""
import csv
import re
import struct
from collections import Counter
from fnmatch import fnmatchcase
from io import StringIO
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "biigle-vignette-labels-tiff-zip-canvas-glob-i1758"
RAW = "tiff-grey-lut-zip-canvas-glob-i493"                  # the snippet that reads the vignettes on the same planes
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")     # classic and BigTIFF, either byte order
WIDTH, LENGTH = 256, 257                                    # the TIFF tags ImageWidth and ImageLength
WHOLE = {3: "H", 4: "I", 16: "Q"}                           # TIFF field types SHORT, LONG, LONG8 as struct codes
ANNOTATIONS, LABELS = "annotations.csv", "labels.csv"       # the two tables of a folder, as the export names them
ID, FILENAME, NAME_COLUMN, TREE = "AnnotationID", "VignetteFilename", "LabelName", "LabelTreeId"
SIZE = ("VignetteWidth", "VignetteHeight")
BOX = ("VignetteAnnotationX1", "VignetteAnnotationY1", "VignetteAnnotationX2", "VignetteAnnotationY2")
ANID = re.compile(r"(?:^|[._])anId_(\d+)(?=[._]|$)")     # the annotation id a vignette's file name carries
KINDS = ("class", "box")    # params.label
OFFER_MAX = 40              # folders or columns listed in an error
NAMES_MAX = 600             # label names listed in an error: the binding has to name every one of them
EXAMPLES = 10               # file names or rows named in an error
MAX_CLASSES = 255           # class ids are uint8, and 0 is the fill
MAX_ID = (1 << 32) - 1      # box ids are uint32
MAX_TABLE = 1 << 26         # bytes of a table this snippet reads whole
Key = tuple[str, ...]
Rect = tuple[int, int, int, int]    # rows r0..r1 and columns c0..c1 of a vignette, both ends included


# ---- the vignettes: the members of the zips, their order and their sizes (as tiff-grey-lut-zip-canvas-glob-i493) --

class _Zip:
    """One zip: its directory through `zipfile`, and the file it is read from (range reads, or a staged file)."""

    def __init__(self, url: str, number: int, io: IO) -> None:
        self.url, self.number = url, number     # its place among the urls
        try:
            self._fh: BinaryIO = io.open(url)   # a plain URL or a stored member of an outer zip: read by range
            self.zf = ZipFile(self._fh)
        except NeedsFetch:                      # a deflated member of an outer zip, a server without Range
            self._fh = open(io.fetch(url), "rb")
            self.zf = ZipFile(self._fh)
        self.size = self._fh.seek(0, 2)         # of the zip, in bytes
        self.infos = [i for i in self.zf.infolist() if not i.is_dir()]

    def whole(self, io: IO) -> None:
        """Take the zip whole: one download in large pieces, staged once and kept for the jobs that follow, where
        range reads are a request for every member."""
        self._fh = open(io.fetch(self.url), "rb")
        self.zf = ZipFile(self._fh)


def _tiff_size(f: BinaryIO, name: str) -> tuple[int, int]:
    """(height, width) of the first image of the TIFF that `f` reads from its start: ImageLength and ImageWidth
    of its first IFD. The file is read up to the end of that IFD and no further: a few hundred bytes where the
    IFD follows the header and the whole file where the IFD follows the pixels."""
    buf = bytearray()

    def first(n: int) -> bytearray:
        """The file's first `n` bytes."""
        if len(buf) < n:
            buf.extend(f.read(n - len(buf)))
        if len(buf) < n:
            raise ValueError(f"{name} starts like a TIFF but ends after {len(buf)} bytes, inside its header or "
                             f"before its first IFD (which needs {n})")
        return buf

    buf.extend(f.read(4))
    if bytes(buf) not in TIFF:
        raise ValueError(f"{name} is not a TIFF: its first bytes are {bytes(buf + f.read(4))!r}; params.glob must "
                         "match the vignettes only")
    order = "<" if buf[:2] == b"II" else ">"
    if 43 in buf[2:4]:      # BigTIFF: offsets and counts of 8 bytes, entries of 20
        offset = struct.unpack_from(order + "Q", first(16), 8)[0]
        count_code, count_size, entry_size, word = "Q", 8, 20, 8
    else:
        offset = struct.unpack_from(order + "I", first(8), 4)[0]
        count_code, count_size, entry_size, word = "H", 2, 12, 4
    entries = struct.unpack_from(order + count_code, first(offset + count_size), offset)[0]
    first(offset + count_size + entries * entry_size)
    found: dict[int, int] = {}
    for at in range(offset + count_size, offset + count_size + entries * entry_size, entry_size):
        tag, kind = struct.unpack_from(order + "HH", buf, at)
        if tag in (WIDTH, LENGTH):
            count = struct.unpack_from(order + count_code.replace("H", "I"), buf, at + 4)[0]
            if kind not in WHOLE or count != 1:
                raise ValueError(f"{name}: TIFF tag {tag} ({'ImageWidth' if tag == WIDTH else 'ImageLength'}) has "
                                 f"field type {kind} and count {count}, not one whole number")
            found[tag] = struct.unpack_from(order + WHOLE[kind], buf, at + 4 + word)[0]
    if not found.get(WIDTH) or not found.get(LENGTH):
        raise ValueError(f"{name}: the first IFD of the TIFF ({entries} entries at byte {offset}) states no "
                         f"ImageWidth and ImageLength above 0 (found {found}), so the image has no size")
    return found[LENGTH], found[WIDTH]


class _File:
    """One vignette: its zip, its member, the name errors call it by, its folder and the file name its row is
    found by; and, once its row is read, what the table says of it."""

    def __init__(self, z: _Zip, info: ZipInfo) -> None:
        self.zip, self.info = z, info
        self.name = f"{z.url}::{info.filename}"
        self.folder, _, self.base = info.filename.rpartition("/")
        self._size: tuple[int, int] | None = None
        self.annotation = 0                         # the AnnotationID of its row
        self.line = ""                              # where that row is, for an error
        self.stated: tuple[int, int] | None = None  # (height, width) its row states: checked where a box is read
        self.corners: Rect | None = None            # (x1, y1, x2, y2) of its row, in the vignette's pixels

    def size(self) -> tuple[int, int]:
        """(height, width) from the file's header, read once. A box is in the pixels of the vignette its row
        describes, so a row that states another size than the file has is refused."""
        if self._size is None:
            with self.zip.zf.open(self.info) as f:      # raises for an encrypted member
                size = _tiff_size(f, self.name)
            if self.stated is not None and self.stated != size:
                raise ValueError(f"{self.name}: the TIFF is {size[0]}x{size[1]} (height x width), but its row "
                                 f"({self.line}) states {SIZE[1]} {self.stated[0]} and {SIZE[0]} {self.stated[1]}; "
                                 "the row's box is in the pixels of the vignette it describes, which is not this "
                                 "file")
            self._size = size
        return self._size

    def rect(self) -> Rect:
        """The annotation's box as rows and columns of the vignette, both ends included, cut at its edges."""
        h, w = self.size()
        assert self.corners is not None
        x1, y1, x2, y2 = self.corners
        r0, r1, c0, c1 = max(y1, 0), min(y2, h - 1), max(x1, 0), min(x2, w - 1)
        if r0 > r1 or c0 > c1:
            raise ValueError(f"{self.name}: the box of its row ({self.line}), {BOX[0][:-2]}X1/Y1/X2/Y2 = "
                             f"{x1}, {y1}, {x2}, {y2}, lies outside the vignette of {h}x{w} (height x width), so "
                             "the annotation has no pixel on its plane")
        return r0, r1, c0, c1


def _natural(key: Key) -> list[list[tuple[int, int | str]]]:
    """Sort key under which digit runs compare as numbers (image 9 before image 10), and before any other text."""
    return [[(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", part) if t] for part in key]


def _offer(infos: list[ZipInfo]) -> str:
    """What a zip holds, as file counts by folder and extension: an error's reader chooses a glob from it."""
    counts: dict[str, dict[str, int]] = {}
    for info in infos:
        folder, _, base = info.filename.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        by_ext = counts.setdefault(folder + "/" if folder else "(top level)", {})
        by_ext[ext] = by_ext.get(ext, 0) + 1
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
             for folder, by_ext in sorted(counts.items())]
    more = [f"... ({len(lines)} folders in all)"] if len(lines) > OFFER_MAX else []
    return (f"it holds {len(infos)} files: " + "; ".join(lines[:OFFER_MAX] + more) + ". params.glob is the pattern "
            f"that the paired raw's snippet ({RAW}) is bound with: it matches the vignettes, and the tables are "
            f"found beside them ({ANNOTATIONS!r} and {LABELS!r} in each vignette's folder)")


def _images(urls: list[str], glob: object, key: object, io: IO) -> list[_File]:
    """The vignettes in plane order, as tiff-grey-lut-zip-canvas-glob-i493 chooses and orders them: the members of
    each zip that are no folder and match the glob, ordered by key (what the capture groups of `key` hold in the
    base name, or the base name without its extension), digit runs comparing as numbers."""
    rx = None
    if key is not None:
        if not isinstance(key, str) or not key:
            raise ValueError(f"params.key must be a regular expression with a capture group, got {key!r}")
        try:
            rx = re.compile(key)
        except re.error as e:
            raise ValueError(f"params.key {key!r} is not a regular expression: {e}") from None
        if not rx.groups:
            raise ValueError(f"params.key {key!r} has no capture group; a file's key is what its groups capture")
    for url in urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the vignettes (at most one '::'); the pattern "
                             "for the vignettes inside it goes in params.glob")
    urls = [u for url in urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    by_key: dict[Key, _File] = {}
    for number, url in enumerate(urls):
        try:
            z = _Zip(url, number, io)
        except (BadZipFile, ValueError) as e:      # ValueError: a file too short to seek its end record in
            raise ValueError(f"{url} is not a zip ({e}); a url names a zip that holds the vignettes and their "
                             "tables, as the paired raw is bound, and params.glob the vignettes inside it") from e
        if not isinstance(glob, str) or not glob:
            raise ValueError(f"params.glob is needed, a member name pattern such as 'export/*/*.anId_*.tif' (got "
                             f"{glob!r}); {url}: {_offer(z.infos)}")
        matched = sorted((i for i in z.infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not matched:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_offer(z.infos)}")
        for info in matched:
            file = _File(z, info)
            if rx is None:
                k: Key = (file.base.rpartition(".")[0] or file.base,)
            else:
                m = rx.fullmatch(file.base)
                if m is None:
                    raise ValueError(f"params.key {key!r} does not match the base name {file.base!r} of "
                                     f"{file.name}; it is matched against the whole base name of every file, "
                                     "extension included")
                k = tuple(g or "" for g in m.groups())
            if k in by_key:
                raise ValueError(f"{by_key[k].name} and {file.name} have the same key {k}; "
                                 + ("params.key must tell the files of one array apart" if rx is not None else
                                    "without params.key the key is the base name without its extension"))
            by_key[k] = file
    return [by_key[k] for k in sorted(by_key, key=_natural)]


# ---- the tables of a folder ----

def _more(items: list[str], limit: int) -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{', '.join(items[:limit]) or 'none'}{rest}"


class _Table:
    """One table of a folder as text: the name errors call it by, and its data rows as cells by column name, each
    with the line it ends on."""

    def __init__(self, z: _Zip, folder: str, base: str, needed: tuple[str, ...]) -> None:
        member = f"{folder}/{base}" if folder else base
        self.name = f"{z.url}::{member}"
        beside = sorted(i.filename.rpartition("/")[2] for i in z.infos if i.filename.rpartition("/")[0] == folder)
        if member not in (i.filename for i in z.infos):
            others = [repr(b) for b in beside if not b.lower().endswith((".tif", ".tiff"))]
            raise ValueError(f"{self.name} is not in the zip: this snippet reads a BIIGLE vignette export, where "
                             f"{ANNOTATIONS!r} and {LABELS!r} lie in the folder of the vignettes they describe. "
                             f"The folder {folder + '/'!r} holds {len(beside)} files, of which are no TIFF: "
                             f"{_more(others, OFFER_MAX)}")
        info = z.zf.getinfo(member)
        if info.file_size > MAX_TABLE:
            raise ValueError(f"{self.name} is {info.file_size} bytes, more than the {MAX_TABLE} of a table this "
                             "snippet reads whole")
        try:
            text = z.zf.read(info).decode("utf-8-sig")      # inflated whole, its CRC checked
        except UnicodeDecodeError as e:
            raise ValueError(f"{self.name} is not UTF-8 text ({e}), so it is not a table this snippet reads") from e
        header: list[str] | None = None
        self.rows: list[dict[str, str]] = []
        self.lines: list[int] = []
        reader = csv.reader(StringIO(text, newline=""), delimiter=";")
        try:
            for row in reader:
                cells = [cell.strip() for cell in row]
                if not any(cells):
                    continue
                if header is None:
                    header = cells
                    shown = _more([repr(h) for h in header], OFFER_MAX)
                    absent = [c for c in needed if header.count(c) != 1]
                    if absent:
                        raise ValueError(f"{self.name}: this snippet reads the semicolon separated table of a "
                                         f"BIIGLE vignette export, with a header line that names each of "
                                         f"{', '.join(needed)} once; this header does not so name "
                                         f"{', '.join(absent)}. Its {len(header)} columns are {shown}")
                elif len(cells) != len(header):
                    raise ValueError(f"{self.name} line {reader.line_num}: {len(cells)} fields, but the header "
                                     f"names {len(header)} columns ({shown})")
                else:
                    self.rows.append(dict(zip(header, cells)))
                    self.lines.append(reader.line_num)
        except csv.Error as e:
            raise ValueError(f"{self.name} line {reader.line_num}: not a semicolon separated table ({e})") from e
        if header is None:
            raise ValueError(f"{self.name} is empty: no header line")
        self.header = header

    def at(self, k: int) -> str:
        return f"{self.name} line {self.lines[k]}"

    def whole(self, k: int, column: str, lowest: int, highest: int) -> int:
        """Row k's cell in `column` as a whole number within the limits."""
        cell = self.rows[k][column]
        try:
            value = float(cell)
            if value != int(value) or not lowest <= value <= highest:    # inf raises OverflowError, nan ValueError
                raise ValueError
        except (ValueError, OverflowError):
            raise ValueError(f"{self.at(k)}: {column} is {cell!r}, not a whole number from {lowest} to {highest}; "
                             f"the row is {self.rows[k]}") from None
        return int(value)


def _annotate(files: list[_File], box: bool) -> None:
    """Give each vignette what its row in the `annotations.csv` of its own folder says: the AnnotationID, and for
    a box label the vignette's stated size and the box's corners. Refused: a vignette without a row, two rows that
    name one file."""
    folders: dict[tuple[int, str], list[_File]] = {}
    for file in files:
        folders.setdefault((file.zip.number, file.folder), []).append(file)
    no_row: list[str] = []
    for (_, folder), members in folders.items():
        table = _Table(members[0].zip, folder, ANNOTATIONS, (ID, FILENAME) + ((*SIZE, *BOX) if box else ()))
        row_of: dict[str, int] = {}
        for k, row in enumerate(table.rows):
            if row[FILENAME] in row_of:
                raise ValueError(f"{table.name}: lines {table.lines[row_of[row[FILENAME]]]} and {table.lines[k]} "
                                 f"both name the vignette {row[FILENAME]!r} in {FILENAME}; a vignette has one row, "
                                 "and this snippet does not choose between two")
            row_of[row[FILENAME]] = k
        for file in members:
            k = row_of.get(file.base, -1)
            if k < 0:
                no_row.append(file.name)
                continue
            file.annotation, file.line = table.whole(k, ID, 1, MAX_ID), table.at(k)
            said = ANID.search(file.base)       # the export writes the id into the file name as well
            if said is not None and int(said.group(1)) != file.annotation:
                raise ValueError(f"{file.name}: the file name says annotation {int(said.group(1))} ('anId_'), but "
                                 f"its row ({file.line}), found by {FILENAME}, has {ID} {file.annotation}; the "
                                 "two name one annotation in a BIIGLE export, and this snippet does not choose "
                                 "between them")
            if box:
                width, height = (table.whole(k, c, 1, 1 << 31) for c in SIZE)
                x1, y1, x2, y2 = (table.whole(k, c, -(1 << 31), 1 << 31) for c in BOX)
                file.stated = (height, width)
                file.corners = (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
        if no_row:
            raise ValueError(f"{len(no_row)} of the {len(members)} vignettes that params.glob matches in "
                             f"{folder + '/'!r} have no row in {table.name}: "
                             f"{_more([repr(n) for n in no_row], EXAMPLES)}. A vignette's row is the one whose "
                             f"{FILENAME} is the member's file name without folders, extension included "
                             f"({members[0].base!r}); the table has {len(table.rows)} rows, the first for "
                             f"{table.rows[0][FILENAME] if table.rows else None!r}. "
                             "params.glob must match the vignettes only")


def _class_ids(files: list[_File], classes: object) -> tuple[list[int], list[str]]:
    """Each vignette's class id, and the class names in id order. The label rows of a vignette are those of its
    folder's `labels.csv` with its AnnotationID; its class is the one of their LabelName values that stands first
    in `classes`, and its id that name's 1-based position. Refused: a list that is no list of distinct names, one
    that leaves out a LabelName a table holds, and a vignette without a label row."""
    names_of: dict[tuple[int, str, int], list[str]] = {}    # (zip, folder, AnnotationID) -> its LabelName values
    counts: Counter[tuple[str, str]] = Counter()            # (LabelTreeId, LabelName) -> rows
    tables: list[str] = []
    for number, folder, z in dict.fromkeys((f.zip.number, f.folder, f.zip) for f in files):
        table = _Table(z, folder, LABELS, (ID, NAME_COLUMN))
        tables.append(table.name)
        for k, row in enumerate(table.rows):
            names_of.setdefault((number, folder, table.whole(k, ID, 1, MAX_ID)), []).append(row[NAME_COLUMN])
            counts[(row.get(TREE, ""), row[NAME_COLUMN])] += 1
    several = [len(v) for v in names_of.values() if len(set(v)) > 1]
    trees: dict[str, list[str]] = {}
    for (tree, name), n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        trees.setdefault(tree, []).append(f"{name!r} (x{n})")
    listed = "; ".join((f"{TREE} {tree}: " if tree else "") + _more(names, NAMES_MAX) for tree, names in trees.items())
    distinct = {name for _, name in counts}
    holds = (f"the {LABELS} of the {len(tables)} folders that params.glob reaches hold {sum(counts.values())} rows "
             f"for {len(names_of)} annotations, with {len(distinct)} distinct {NAME_COLUMN} values, here with their "
             f"rows, most frequent first: {listed}. {len(several)} annotations have rows of several names"
             + (f" (up to {max(several)} rows)" if several else "") + ": such a vignette gets the one of its names "
             "that stands first in params.classes, so put the names that are to win first (the taxa before states "
             "such as 'pleural view')")
    named = [str(c).strip() if isinstance(c, (str, int)) and not isinstance(c, bool) else None
             for c in (classes if isinstance(classes, (list, tuple)) else [None])]
    if not named or None in named or "" in named or len(set(named)) != len(named) or len(named) > MAX_CLASSES:
        raise ValueError(f"params.classes is needed with label 'class', the {NAME_COLUMN} values in class id order "
                         f"(id = position, from 1; each once, at most {MAX_CLASSES}; got {classes!r}); {holds}")
    position = {str(c): k + 1 for k, c in enumerate(named)}
    unnamed = [f"{name!r} (x{sum(n for (_, m), n in counts.items() if m == name)})"
               for name in sorted(distinct) if name not in position]
    if unnamed:
        raise ValueError(f"params.classes leaves out {len(unnamed)} of the {NAME_COLUMN} values: "
                         f"{_more(unnamed, NAMES_MAX)}. Every value has to be named: a row whose name is no class "
                         f"has no id, and no vignette is left 0 for it; {holds}")
    ids: list[int] = []
    no_label: list[str] = []
    for file in files:
        names = names_of.get((file.zip.number, file.folder, file.annotation))
        if names is None:
            no_label.append(f"{file.name!r} ({ID} {file.annotation})")
        else:
            ids.append(min(position[name] for name in names))
    if no_label:
        raise ValueError(f"{len(no_label)} of the {len(files)} vignettes have no row in the {LABELS} of their "
                         f"folder: {_more(no_label, EXAMPLES)}. A vignette without a label has no class, and this "
                         "snippet leaves none 0; params.glob may leave such vignettes out, for this array and for "
                         "the raw alike")
    return ids, [str(c) for c in named]


# ---- the label ----

class _Canvas:
    """zyx, one plane per vignette. `label: class`: the class id of vignette k on the pixels vignette k occupies
    in the centre of its plane. `label: box`: its AnnotationID on the pixels of its box. 0 on the rest."""

    def __init__(self, files: list[_File], ids: np.ndarray, box: bool, canvas: tuple[int, int],
                 measured: bool) -> None:
        self._files, self._ids, self._box = files, ids, box     # one file and one id per z plane
        self._canvas, self._measured = canvas, measured
        self.annotations = [f.annotation for f in files]        # the AnnotationID of each plane's vignette
        self.classes: list[str] | None = None                   # label class: the names in id order
        self.axes: str = "zyx"                                  # z is there for one vignette too
        self.shape: tuple[int, ...] = (len(files), *canvas)
        self.dtype: np.dtype = ids.dtype
        self.voxel_size_nm: dict[str, float] | None = None      # the tables state none, and the raw states none
        # measured: every size is known and a read touches no file. Given: plane k costs the header of vignette k,
        # which is the start of its member, or all of it when the IFD follows the pixels
        self.access: str = "chunk" if measured else "plane"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = (region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z], y, x)    # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            empty = np.logical_and.outer(np.zeros(self._canvas[0], bool)[y], np.zeros(self._canvas[1], bool)[x])
            return np.zeros((0, *empty.shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (y, x) of plane k: vignette k's id where the region meets the vignette or its box, 0
        elsewhere."""
        file = self._files[k]
        (h, w), (H, W) = file.size(), self._canvas
        if h > H or w > W:
            hint = ("the file changed since open" if self._measured else
                    "nothing is cropped, so give the canvas the paired raw is bound with, one that holds the "
                    "largest vignette, or leave params.canvas out and the snippet measures it itself")
            raise ValueError(f"{file.name}: the vignette is {h}x{w} (height x width), larger than the canvas "
                             f"{H}x{W}; {hint}")
        r0, r1, c0, c1 = file.rect() if self._box else (0, h - 1, 0, w - 1)
        top, left = (H - h) // 2, (W - w) // 2          # where the raw's snippet puts the vignette: in the centre
        rows, cols = np.zeros(H, bool), np.zeros(W, bool)
        rows[top + r0:top + r1 + 1] = True
        cols[left + c0:left + c1 + 1] = True
        inside = np.logical_and.outer(rows[y], cols[x])     # IndexError for a row or column that is not there
        return np.asarray(inside, dtype=self.dtype) * self._ids[k]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    label, canvas, classes = (src.params.get(k) for k in ("label", "canvas", "classes"))
    if label not in KINDS:
        raise ValueError(f"params.label is needed, which of the export's two annotations the array holds (got "
                         f"{label!r}): 'class' is the {NAME_COLUMN} of each vignette's rows in {LABELS} as a class "
                         f"id on the vignette's pixels (semantic; it needs params.classes), 'box' is the "
                         f"annotation's box {BOX[0][:-2]}X1/Y1/X2/Y2 of {ANNOTATIONS}, filled with the {ID} "
                         "(instance)")
    if label == "box" and classes is not None:
        raise ValueError("params.classes belongs to label 'class'; a box is filled with its AnnotationID")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "without it the snippet measures the largest height and width itself")
    if not src.urls:
        raise ValueError(f"no urls: {NAME} takes the zips that hold the vignettes and their tables, as the paired "
                         "raw is bound, and params.glob names the vignettes inside them")
    files = _images(list(src.urls), src.params.get("glob"), src.params.get("key"), io)
    if canvas is None:
        # Measuring reads the header of every vignette. The raw's snippet measures the same canvas from the same
        # members and takes a zip whose matched members are half of it or more whole; so does this one, by the same
        # rule and before it reads a table, so that the two share one staged file and the label asks for no range
        # of its own.
        for z in {f.zip.url: f.zip for f in files}.values():
            if 2 * sum(f.info.compress_size for f in files if f.zip is z) >= z.size:
                z.whole(io)
    _annotate(files, label == "box")
    if label == "class":
        class_ids, names = _class_ids(files, classes)
        ids = np.array(class_ids, dtype=np.uint8)
    else:
        names = None
        ids = np.array([f.annotation for f in files], dtype=np.uint32)
    if canvas is not None:
        h, w = files[0].size()      # the first vignette's header only: the others are checked when read
        if h > canvas[0] or w > canvas[1]:
            raise ValueError(f"{files[0].name}: the vignette is {h}x{w} (height x width), larger than params.canvas "
                             f"{canvas[0]}x{canvas[1]}; nothing is cropped, so give the canvas the paired raw is "
                             "bound with, one that holds the largest vignette, or leave params.canvas out and the "
                             "snippet measures the largest height and width itself")
        if label == "box":
            files[0].rect()
        array = _Canvas(files, ids, label == "box", (canvas[0], canvas[1]), False)
    else:
        # in the order the vignettes lie in their zip: a range-read zip is then read front to back
        ordered = sorted(files, key=lambda f: (f.zip.number, f.info.header_offset))
        sizes = [f.size() for f in ordered]
        if label == "box":
            for f in ordered:
                f.rect()            # a box that lies outside its vignette raises here, not at a read
        array = _Canvas(files, ids, label == "box", (max(s[0] for s in sizes), max(s[1] for s in sizes)), True)
    array.classes = names
    return array
