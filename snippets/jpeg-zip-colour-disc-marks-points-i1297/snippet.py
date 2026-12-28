"""Point marks painted on copies of colour pictures, as a points label: each JPEG named by `params.glob` is a
picture saved again with a filled disc of pure red, green or blue painted over every object it marks, and
`params.images` names the same pictures without the paint, members of the same zip. One marked picture per z
plane, in member name order; each mark gives one pixel, the centre of its disc.

The paint is found by comparison, not by colour alone: a pixel belongs to a mark where the marked picture differs
from its picture by 40 or more of 255 in some sample, and such a patch is a mark when it holds pixels whose red,
green or blue exceeds both other samples by 100 or more. JPEG blurs the rim of a disc and leaves its middle
alone, so the patch is the disc and its centroid the point. A patch that is not one round filled disc (a drawn
outline, two discs that touch, a filled region) raises: nothing here closes or fills a contour.

Each url names one zip (`<zip url>` or `<outer zip url>::<inner zip member>`). `open_array` reads each zip's
directory and the header of the first marked picture; `read` decodes the two files of each plane it needs.
"""
import math
import re
import struct
from fnmatch import fnmatchcase
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

COLOURS = ("red", "green", "blue")  # the paints that are told apart, in the decoded image's sample order
VALUES = ("number", "colour")       # what a mark's pixel holds
CHANGED = 40            # a pixel is changed where a sample differs from the picture's by at least this
PAINT = 100             # a changed pixel is paint of a colour where that sample exceeds both others by this
MAX_CHANGED = 0.10      # a marked picture with a larger share of changed pixels is not its picture with marks
SPECK = 40              # a changed patch without paint and smaller than this is what saving again left
MIN_ACROSS = 5          # a mark is at least this many pixels high and wide
ROUND = 0.8             # the shorter side of a disc's box over the longer is at least this
FILL = (0.8, 1.15)      # a disc's pixels over the ellipse its box holds (a filled square: 1.27, a ring: far less)
SAME_SIZE = 0.25        # the discs of one plane are within this share of their median diameter
SURVEY = 256            # planes looked at for the error that lists the colours, evenly spaced
FRAME = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}   # the markers of a frame header (SOF0 ... SOF15)
BARE = frozenset(range(0xD0, 0xD9)) | {0x01}                # markers with no length after them
SHOWN = 5               # names an error quotes of each kind
ROWS = 60               # rows (a folder and a kind of name) an error lists


class _Points:
    def __init__(self, files: list[tuple[ZipFile, str, str, str]], size: tuple[int, int], colours: list[str],
                 values: str):
        self._files = files                             # (open zip, its url, marked member, picture member) per plane
        self._size = size                               # (Y, X) of the first marked picture; every file must match
        self._colours, self._values = colours, values
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: the crops of one plane share it
        n = len(files)
        self.axes = "zyx" if n > 1 else "yx"
        self.shape = ((n,) if n > 1 else ()) + size
        self.dtype = np.dtype(np.uint16 if values == "number" else np.uint8)     # a colour's id is at most 3
        self.voxel_size_nm = None       # a JPEG's JFIF density is a print size, not a pixel size
        self.access = "plane"           # two files per plane: any y/x region costs decoding both whole

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._plane(0)[y, x]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[y, x]    # IndexError like numpy
        planes = [self._plane(k)[y, x] for k in range(len(self._files))[z]]
        if planes:
            return np.stack(planes)
        blank = np.empty(self._size, self.dtype)[y, x]              # an empty z range, as numpy
        return np.empty((0, *blank.shape), self.dtype)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k (Y, X): 0, and at the centre of each mark its number or the id of its colour."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        marks = _marks(self._files[k], self._size, self._colours)
        plane = np.zeros(self._size, self.dtype)
        for number, (row, column, colour) in enumerate(marks, 1):
            plane[row, column] = number if self._values == "number" else self._colours.index(colour) + 1
        self._last = (k, plane)
        return plane


def _decode(z: ZipFile, url: str, name: str, size: tuple[int, int], role: str) -> np.ndarray:
    """One member as a colour image (Y, X, 3) of `size`; anything else raises."""
    what = f"{url}::{name}"
    data = z.read(name)                     # zipfile inflates the member and checks its CRC
    height, width, parts = _frame(data, what)
    if parts != 3:
        raise ValueError(f"{what} is a grey JPEG (one component); {role} is a colour JPEG of three, since the "
                         "marks are told by their colour")
    if (height, width) != size:
        raise ValueError(f"{what} is {height} x {width} (height x width), the first marked picture "
                         f"{size[0]} x {size[1]}; all files of one array must have one size. Does the pattern "
                         "match files of another kind as well?")
    img = np.asarray(imagecodecs.jpeg_decode(data))
    if img.dtype != np.uint8 or img.shape != (*size, 3):
        raise ValueError(f"{what}: decoded as {img.dtype} {img.shape}, its header says uint8 {(*size, 3)}")
    return img


def _marks(file: tuple[ZipFile, str, str, str], size: tuple[int, int], colours: list[str]) -> list[tuple[int, int, str]]:
    """The marks of one plane as (row, column, colour) of each disc's centre, in the order of row, then column.
    Raises for a marked picture that is not its picture with discs of `colours` painted on it."""
    z, url, name, picture = file
    what = f"{url}::{name}"
    marked = _decode(z, url, name, size, "a marked picture").astype(np.int16)
    plain = _decode(z, url, picture, size, "a picture").astype(np.int16)
    changed = np.abs(marked - plain).max(axis=-1) >= CHANGED
    n = int(np.count_nonzero(changed))
    if n > MAX_CHANGED * changed.size:
        raise ValueError(f"{what} differs from {picture!r} by {CHANGED} or more of 255 in {n / changed.size:.1%} of "
                         f"its pixels; a picture with marks painted on it differs in the marks only (at most "
                         f"{MAX_CHANGED:.0%} is taken). Do params.glob and params.images name the same pictures, "
                         "with and without the marks?")
    top = np.sort(marked, axis=-1)
    paint = np.where(changed & (top[..., 2] - top[..., 1] >= PAINT), marked.argmax(axis=-1), -1)    # 0, 1, 2 or -1
    marks: list[tuple[int, int, str, float]] = []
    for rows, columns in _patches(changed):
        y0, y1, x0, x1 = int(rows.min()), int(rows.max()), int(columns.min()), int(columns.max())
        where = f"rows {y0} to {y1}, columns {x0} to {x1} ({rows.size} pixels)"
        held = np.bincount(paint[rows, columns] + 1, minlength=4)[1:]       # paint pixels by colour
        found = [COLOURS[c] for c in range(3) if held[c]]
        if not found:
            if rows.size < SPECK:
                continue
            r, g, b = (int(round(float(v))) for v in marked[rows, columns].mean(axis=0))
            raise ValueError(f"{what} differs from {picture!r} in a patch at {where} that holds no red, green or "
                             f"blue paint (its mean colour is {r}, {g}, {b}); this snippet reads marks of those "
                             "three colours only")
        if len(found) > 1:
            raise ValueError(f"{what}: the patch at {where} holds paint of {' and '.join(found)}: marks of two "
                             "colours that touch are not told apart")
        if found[0] not in colours:
            raise ValueError(f"{what} holds a {found[0]} mark at {where}, and params.colours is {colours}; list "
                             f"every colour the marks have, of {list(COLOURS)}")
        high, wide = y1 - y0 + 1, x1 - x0 + 1
        fill = rows.size / (math.pi / 4 * high * wide)
        if (min(high, wide) < MIN_ACROSS or min(high, wide) < ROUND * max(high, wide)
                or not FILL[0] <= fill <= FILL[1] or y0 == 0 or x0 == 0 or y1 == size[0] - 1 or x1 == size[1] - 1):
            raise ValueError(f"{what}: the {found[0]} paint at {where} is not one whole filled disc (its box is "
                             f"{high} x {wide} and it fills {fill:.2f} of the ellipse in that box; a disc is at "
                             f"least {MIN_ACROSS} across, its box's sides within {ROUND} of each other, it fills "
                             f"{FILL[0]} to {FILL[1]}, and it does not touch the picture's edge). This snippet "
                             "reads point marks, each a disc whose centre is the point; an outline, a line, a "
                             "filled region, discs that touch and a disc the edge cuts are not read as points")
        marks.append((int(math.floor(rows.mean() + 0.5)), int(math.floor(columns.mean() + 0.5)), found[0],
                      2 * math.sqrt(rows.size / math.pi)))
    if marks:
        median = float(np.median([m[3] for m in marks]))
        odd = [m for m in marks if abs(m[3] - median) > SAME_SIZE * median]
        if odd:
            raise ValueError(f"{what}: its {len(marks)} marks are not discs of one size: the median is {median:.1f} "
                             f"pixels across, and the one centred at row {odd[0][0]}, column {odd[0][1]} is "
                             f"{odd[0][3]:.1f} (more than {SAME_SIZE:.0%} off). Point marks are one stamp; painted "
                             "regions of different sizes are masks, which this snippet does not read as points")
    return sorted(m[:3] for m in marks)


def _patches(mask: np.ndarray) -> list[tuple[np.ndarray, np.ndarray]]:
    """The 8-connected patches of a boolean image, each as its (rows, columns)."""
    left = set(zip(*(a.tolist() for a in np.nonzero(mask))))
    out = []
    while left:
        stack, patch = [left.pop()], []
        while stack:
            y, x = stack.pop()
            patch.append((y, x))
            for near in ((y - 1, x - 1), (y - 1, x), (y - 1, x + 1), (y, x - 1), (y, x + 1),
                         (y + 1, x - 1), (y + 1, x), (y + 1, x + 1)):
                if near in left:
                    left.remove(near)
                    stack.append(near)
        rows, columns = np.array(patch).T
        out.append((rows, columns))
    return out


def _frame(data: bytes, what: str) -> tuple[int, int, int]:
    """(height, width, components) of an 8-bit JPEG of one or three components, from its frame header; any other
    file raises."""
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{what} is not a JPEG (starts {data[:8]!r}); params.glob and params.images name JPEGs")
    i = 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if marker == 0xFF:                  # a fill byte before the marker
            i += 1
        elif marker in BARE:
            i += 2
        elif marker in FRAME and i + 10 <= len(data):
            bits, height, width, parts = struct.unpack_from(">BHHB", data, i + 4)
            if parts not in (1, 3):
                raise ValueError(f"{what} is a JPEG of {parts} components ({height} x {width}); this snippet reads "
                                 "colour JPEGs of three")
            if bits != 8:
                raise ValueError(f"{what} is a {bits}-bit JPEG; this snippet reads 8-bit JPEGs only")
            return height, width, parts
        elif marker in (0xDA, 0xD9) or marker in FRAME:     # the scan, or the end, before any whole frame header
            break
        else:
            i += 2 + struct.unpack_from(">H", data, i + 2)[0]
    raise ValueError(f"{what}: no JPEG frame header in its {len(data)} bytes (cut short or damaged)")


def _fixed(glob: str) -> tuple[str, str]:
    """The text of a pattern before its first wildcard and after its last one: what every match starts and ends
    with."""
    first = min((glob.index(ch) for ch in "*?[" if ch in glob), default=len(glob))
    if first == len(glob):
        return glob, ""
    return glob[:first], glob[max(first, *(glob.rfind(ch) for ch in "*?]")) + 1:]


def _keys(names: list[str], glob: str) -> list[str]:
    """What is left of each name between the pattern's fixed start and end: the part that pairs a marked picture
    with its picture."""
    start, end = _fixed(glob)
    return [n[len(start):len(n) - len(end)] for n in names]


def _quote(names: list[str]) -> str:
    return ", ".join(repr(n) for n in names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _offers(url: str, members: list[str]) -> str:
    """What a zip holds that is named as a JPEG, for an error: the choices of a pattern. One row per kind of
    name, which is the member name with each run of digits written `#`, since a zip may keep a numbered folder
    per picture and tell the marked pictures from the others by the file name only."""
    kinds: dict[str, list[str]] = {}
    for n in sorted(members):
        if n.lower().endswith((".jpg", ".jpeg")):
            kinds.setdefault(re.sub(r"[0-9]+", "#", n), []).append(n)
    if not kinds:
        return f"{url} has no member named .jpg or .jpeg among its {len(members)}: {_quote(sorted(members))}"
    rows = [f"{kind!r} {len(names)} (e.g. {names[0]!r})" for kind, names in kinds.items()]
    more = f"; ... ({len(rows)} rows in all)" if len(rows) > ROWS else ""
    return (f"{url} holds these .jpg/.jpeg members, by kind of name (# stands for a run of digits): "
            + "; ".join(rows[:ROWS]) + more)


def _pairs(url: str, glob: str, marked: list[str], images: str, pictures: list[str]) -> None:
    """Raise unless marked picture k and picture k, each list sorted by member name, are the same name between
    their pattern's fixed start and end."""
    if set(marked) & set(pictures):
        raise ValueError(f"{url}: params.glob {glob!r} and params.images {images!r} match the same members "
                         f"({_quote(sorted(set(marked) & set(pictures)))}); glob names the pictures with the "
                         "marks painted on, images the same pictures without them")
    marked_keys, picture_keys = _keys(marked, glob), _keys(pictures, images)
    if marked_keys == picture_keys:
        return
    how = (f"{url}: the {len(marked)} marked pictures of params.glob {glob!r} and the {len(pictures)} pictures of "
           f"params.images {images!r} do not pair. A marked picture belongs to the picture whose name is the same "
           f"between its pattern's fixed start and end ({_fixed(glob)[0]!r} ... {_fixed(glob)[1]!r} for the marked "
           f"ones, {_fixed(images)[0]!r} ... {_fixed(images)[1]!r} for the pictures)")
    lone_marked = [n for n, k in zip(marked, marked_keys) if k not in set(picture_keys)]
    lone_pictures = [n for n, k in zip(pictures, picture_keys) if k not in set(marked_keys)]
    if lone_marked or lone_pictures:
        raise ValueError(f"{how}: {len(lone_marked)} marked pictures have no picture"
                         + (f" ({_quote(lone_marked)})" if lone_marked else "")
                         + f" and {len(lone_pictures)} pictures no marked one"
                         + (f" ({_quote(lone_pictures)})" if lone_pictures else "")
                         + f". What is left of the names to pair them by: {_quote(marked_keys)} of the marked "
                         f"ones, {_quote(picture_keys)} of the pictures; narrow both patterns to the pictures "
                         "that have both files")
    k = next(i for i, (a, b) in enumerate(zip(marked_keys, picture_keys)) if a != b)
    raise ValueError(f"{how}; every marked picture has its picture, but sorted by member name they come in "
                     f"another order: plane {k} is {marked[k]!r} and the picture {pictures[k]!r}")


def _survey(files: list[tuple[ZipFile, str, str, str]], size: tuple[int, int]) -> str:
    """The colours the marks have, for an error: marks and planes per colour over up to SURVEY planes."""
    step = max(1, -(-len(files) // SURVEY))
    looked = files[::step]
    marks, planes = dict.fromkeys(COLOURS, 0), dict.fromkeys(COLOURS, 0)
    for file in looked:
        found = [colour for _, _, colour in _marks(file, size, list(COLOURS))]
        for colour in COLOURS:
            marks[colour] += found.count(colour)
            planes[colour] += colour in found
    rows = [f"{colour}: {marks[colour]} marks in {planes[colour]} planes" for colour in COLOURS if marks[colour]]
    of = f"all {len(files)} planes" if step == 1 else f"{len(looked)} of the {len(files)} planes (every {step}th)"
    return f"Looked at {of}: " + ("; ".join(rows) if rows else "no mark of red, green or blue in any")


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def open_array(src: Source, io: IO) -> Array:
    glob, images = src.params.get("glob"), src.params.get("images")
    colours, values = src.params.get("colours"), src.params.get("values")
    for key, value in (("glob", glob), ("images", images)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{key} must be a member name pattern such as '*/GroundTruth.jpg', got {value!r}")
    if colours is not None and (not isinstance(colours, list) or not colours or len(set(map(str, colours))) != len(colours)
                                or not set(map(str, colours)) <= set(COLOURS)):
        raise ValueError(f"params.colours must be a list of distinct colours of {list(COLOURS)}, such as "
                         f"['blue', 'red'], got {colours!r}")
    if values not in VALUES:
        raise ValueError(f"params.values is needed, one of {list(VALUES)}, got {values!r}: 'number' gives the "
                         "centre of each mark its 1-based number in its plane (marks in the order of row, then "
                         "column; an instance label), 'colour' the 1-based position of its colour in "
                         "params.colours (a class label)")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the "
                             "patterns for the files inside it go in params.glob and params.images")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    files: list[tuple[ZipFile, str, str, str]] = []
    for url in urls:
        z = _open_zip(url, io)
        members = [n for n in z.namelist() if not n.endswith("/")]
        for key, value, role in (("glob", glob, "the pictures with the marks painted on"),
                                 ("images", images, "the same pictures without the marks")):
            if value is None:
                raise ValueError(f"params.{key} is needed: the pattern of the member names of {role} (fnmatch; "
                                 f"`*` also crosses `/`). {_offers(url, members)}")
            if not any(fnmatchcase(n, value) for n in members):
                raise ValueError(f"no member matches params.{key} {value!r}. {_offers(url, members)}")
        marked = sorted(n for n in members if fnmatchcase(n, glob))
        pictures = sorted(n for n in members if fnmatchcase(n, images))
        _pairs(url, glob, marked, images, pictures)
        files += [(z, url, m, p) for m, p in zip(marked, pictures)]
    z, url, name, _ = files[0]
    height, width, _ = _frame(z.read(name), f"{url}::{name}")
    if colours is None:
        raise ValueError(f"params.colours is needed: the colours of the marks, a list of {list(COLOURS)}; with "
                         "values 'colour' a mark's pixel holds the 1-based position of its colour in the list. "
                         f"{_survey(files, (height, width))}")
    return _Points(files, (height, width), [str(c) for c in colours], values)
