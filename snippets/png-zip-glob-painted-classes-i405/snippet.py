"""8-bit RGB or RGB-with-alpha PNG files that are a grey image with sparse class annotations painted over it in
colour (seed marks, strokes), chosen by a zip member glob (or a directory glob, or named one by one) and stacked
along z in the order given, read as class ids (`zyx` uint8, `yx` for one file).

A pixel whose three colour samples are equal is the grey image showing through: unlabelled, id 0, whatever its
value (black and white included). Every other pixel is paint, and its id is the place `classes` gives its exact
colour, the first entry being id 1. A painted colour that `classes` does not list raises, and the error counts
the colours of the plane and says where they lie, which is what the classes are chosen from.

An alpha sample carries no class: it is left out where it is 255 on every pixel of its file, and a file with a
pixel that is not opaque raises. `unlabelled_edge` reads the outermost columns or rows of every file as id 0
whatever their colour, for files whose edge lost a sample when they were saved.

A stored member or a plain url is read by range; a deflated member, or a file on a server without Range, is
staged whole (NeedsFetch -> io.fetch).
"""
import struct
from typing import NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEADER = 33                 # the signature (8 bytes) and the IHDR chunk (length 4, type 4, data 13, CRC 4)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
RGB, RGBA = 2, 6            # the two this snippet reads
SHOWN = 6                   # names quoted per group in an error
FOLDERS = 8                 # folders quoted in an error
COLOURS = 12                # colours of one plane quoted in an error, the most frequent first
CENSUS = 5                  # planes, spread through the stack, whose colours an error at open counts
SIDES = ("left", "right", "top", "bottom")
Region = dict[str, int | slice]
Colour = tuple[int, int, int]

EXAMPLE = "[[255, 0, 0], [0, 0, 255]] reads pure red as id 1 and pure blue as id 2"
EDGE_EXAMPLE = "{left: 1} reads the first column (x 0) of every file as id 0"


def _split(url: str) -> tuple[str, str | None]:
    """(container url, member or glob) of `<container>::<member or glob>`, (url, None) of a plain url; the "::"
    is looked for in the path, as the harness does."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """A file's name without its folders."""
    container, member = _split(url)
    return (container if member is None else member).rstrip("/").rsplit("/", 1)[-1]


def _stem(url: str) -> str:
    """A file's name without its folders and its extension: what a painted image and its raw image share."""
    name = _name(url)
    return name[:name.rfind(".")] if name.rfind(".") > 0 else name


def _within(short: str, long: str) -> bool:
    """`short` is `long`, or a whole part of it: it stands there with no letter or digit next to it on either
    side ('A03_s1' in 'plate_A03_s1_w1', not in 'plate_A03_s11_w1')."""
    at = long.find(short)
    while at >= 0:
        before, after = long[:at][-1:], long[at + len(short):][:1]
        if not before.isalnum() and not after.isalnum():
            return True
        at = long.find(short, at + 1)
    return False


def _paired(a: str, b: str) -> bool:
    """Two file names (stems) are of one image: they are equal, or one is a whole part of the other."""
    return bool(a) and bool(b) and (_within(a, b) or _within(b, a))


def _sidecar(member: str) -> bool:
    """A macOS AppleDouble member (`__MACOSX/.../._x.png`): named like the file it describes, and not an image."""
    return member.startswith("__MACOSX/") or member.rsplit("/", 1)[-1].startswith("._")


def _offer(names: list[str]) -> str:
    """What a zip or a directory holds, for an error: per folder the number of files and the first of them."""
    files = [n for n in names if not n.endswith("/") and not _sidecar(n)]
    folders: dict[str, list[str]] = {}
    for n in sorted(files):
        folders.setdefault(n[:n.rfind("/") + 1], []).append(n)
    parts = [f"{len(v)} in {k!r}: " + ", ".join(repr(n[len(k):]) for n in v[:SHOWN])
             + (", ..." if len(v) > SHOWN else "") for k, v in sorted(folders.items())[:FOLDERS]]
    return f"it holds {len(files)} files (macOS sidecars not counted): " + "; ".join(parts) + \
        (f"; and {len(folders) - FOLDERS} more folders" if len(folders) > FOLDERS else "")


def _files(urls: list[str], io: IO, param: str) -> list[str]:
    """The file urls that `urls` stand for: a glob as its matches in name order without macOS sidecars, any other
    url as itself, in the order given. A glob that matches nothing, or a zip member that is not there, raises
    with what the container holds."""
    out: list[str] = []
    for url in urls:
        container, member = _split(url)
        if member is None:
            out.append(url)
            continue
        try:
            found = io.expand(url)
        except ValueError:      # the glob matches nothing
            raise ValueError(f"{param}: no file of {container} matches {member!r}; "
                             f"{_offer(io.list(container))}") from None
        if found == [url]:      # no glob: a member by its full name
            if not container.endswith("/") and member not in io.list(container):
                raise ValueError(f"{param}: {container} has no member {member!r}; {_offer(io.list(container))}")
        else:
            found = [u for u in found if not _sidecar(_split(u)[1] or "")]
            if not found:
                raise ValueError(f"{param}: {member!r} matches only macOS sidecar files (__MACOSX/, ._name) of "
                                 f"{container}; {_offer(io.list(container))}")
        out += found
    twice = sorted({u for u in out if out.count(u) > 1})
    if twice:
        raise ValueError(f"{param} name the same file more than once: {twice[:SHOWN]}")
    return out


def _colour(value: object) -> Colour | None:
    """[r, g, b] as a colour; None when the value is not three integers 0..255."""
    if isinstance(value, (list, tuple)) and len(value) == 3 and \
            all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 255 for v in value):
        return int(value[0]), int(value[1]), int(value[2])
    return None


def _classes(params: dict) -> list[list[Colour]] | None:
    """params.classes as the colours of class 1, 2, ...; None when it is not set."""
    value = params.get("classes")
    if value is None:
        return None
    wrong = ValueError(f"params.classes must be a list whose k-th entry is the painted colour [r, g, b] of class "
                       f"id k (the first is id 1), each sample an integer 0..255, or a list of such colours that "
                       f"are one class: {EXAMPLE}; got {value!r}")
    if not (isinstance(value, list) and value):
        raise wrong
    classes: list[list[Colour]] = []
    for entry in value:
        one = _colour(entry)
        several = [_colour(c) for c in entry] if one is None and isinstance(entry, list) and entry else []
        if one is None and (not several or None in several):
            raise wrong
        classes.append([one] if one is not None else [c for c in several if c is not None])
    if len(classes) > 255:
        raise ValueError(f"params.classes has {len(classes)} entries; the ids are uint8, so 255 classes at most")
    colours = [c for entry in classes for c in entry]
    grey = sorted({c for c in colours if c[0] == c[1] == c[2]})
    if grey:
        raise ValueError(f"params.classes lists {', '.join(map(str, grey))}, which is grey (r = g = b): a grey "
                         "pixel is the image under the paint and is always read as unlabelled, id 0. Paint in a "
                         "grey colour cannot be told from the image by this snippet")
    twice = sorted({c for c in colours if colours.count(c) > 1})
    if twice:
        raise ValueError(f"params.classes lists {', '.join(map(str, twice))} more than once; a colour is one class")
    return classes


class _Edge(NamedTuple):
    """Columns and rows at the sides of every file that are read as id 0 whatever their colour."""
    left: int = 0
    right: int = 0
    top: int = 0
    bottom: int = 0


def _edge(params: dict) -> _Edge:
    value = params.get("unlabelled_edge")
    if value is None:
        return _Edge()
    if not (isinstance(value, dict) and value and set(value) <= set(SIDES)
            and all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in value.values())
            and any(value.values())):
        raise ValueError(f"params.unlabelled_edge must be a mapping from {', '.join(SIDES)} (any of them) to the "
                         f"number of columns or rows at that side of every file that are read as id 0, at least "
                         f"one above 0: {EDGE_EXAMPLE}; got {value!r}")
    return _Edge(**value)


def _header(head: bytes, where: str) -> tuple[int, int, int]:
    """(height, width, colour type) from the first HEADER bytes of an 8-bit RGB or RGB with alpha PNG; any other
    file raises, saying what it is."""
    if head[:8] != PNG:
        raise ValueError(f"{where} is not a PNG file (header={head[:8]!r}); narrow the urls to the painted images")
    if len(head) < HEADER or head[8:16] != b"\x00\x00\x00\rIHDR":
        raise ValueError(f"{where}: the PNG does not start with a 13-byte IHDR chunk")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    told = f"a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG (colour type {kind}) of {height} x {width}"
    if kind in (0, 4):
        raise ValueError(f"{where} is a grey image ({told}): it has no colours, so no paint to read. This snippet "
                         "reads the RGB copies that have the annotations painted on them")
    if kind == 3:
        raise ValueError(f"{where} is a palette (indexed-colour) PNG ({told}): its stored values are indices into "
                         "a colour table, which this snippet does not read")
    if kind not in (RGB, RGBA) or depth != 8:
        raise ValueError(f"{where} is {told}; this snippet reads 8 bit RGB and RGB with alpha PNGs (colour types "
                         "2 and 6) only")
    return height, width, kind


class _Census(NamedTuple):
    """The paint of one plane: the pixels whose samples differ, outside the unlabelled edge."""
    paint: np.ndarray           # (Y, X) bool
    colours: np.ndarray         # the paint colours as 0xRRGGBB, ascending
    counts: np.ndarray          # pixels of each colour
    index: np.ndarray           # for each paint pixel, in the order of paint's nonzero, the place of its colour
    boxes: np.ndarray           # (colours, 4): the first and last y and the first and last x of each colour
    edge: int                   # pixels of the unlabelled edge


def _census(rgb: np.ndarray, edge: _Edge) -> _Census:
    """The paint of a (Y, X, >= 3) page."""
    height, width = rgb.shape[:2]
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    paint = (r != g) | (g != b)
    inner = np.zeros((height, width), bool)
    inner[edge.top:height - edge.bottom, edge.left:width - edge.right] = True
    paint &= inner
    ys, xs = np.nonzero(paint)
    codes = (r[ys, xs].astype(np.uint32) << 16) | (g[ys, xs].astype(np.uint32) << 8) | b[ys, xs]
    colours, index, counts = np.unique(codes, return_inverse=True, return_counts=True)
    index = index.reshape(-1)
    boxes = np.empty((len(colours), 4), np.int64)
    boxes[:, 0::2] = max(height, width)
    boxes[:, 1::2] = -1
    np.minimum.at(boxes[:, 0], index, ys)
    np.maximum.at(boxes[:, 1], index, ys)
    np.minimum.at(boxes[:, 2], index, xs)
    np.maximum.at(boxes[:, 3], index, xs)
    return _Census(paint, colours, counts, index, boxes, height * width - int(inner.sum()))


def _rgb(code: int) -> Colour:
    return code >> 16, (code >> 8) & 255, code & 255


def _span(boxes: np.ndarray) -> str:
    """The box that holds some colours' boxes, as text."""
    return f"y {int(boxes[:, 0].min())}..{int(boxes[:, 1].max())}, x {int(boxes[:, 2].min())}.." \
           f"{int(boxes[:, 3].max())}"


def _told(census: _Census, chosen: np.ndarray | None = None) -> str:
    """The colours of a plane as text (those of `chosen` only, where given), the most frequent first, each with
    its pixels and where they lie. Colours found only in the outermost column or row of the plane are told
    together, first: such a line is what a saved file's edge leaves behind, not paint."""
    colours, counts, boxes = census.colours, census.counts, census.boxes
    height, width = census.paint.shape
    left = np.ones(len(colours), bool) if chosen is None else chosen.copy()
    parts = []
    lines = (("first column (x 0)", boxes[:, 3] == 0, "left"),
             (f"last column (x {width - 1})", boxes[:, 2] == width - 1, "right"),
             ("first row (y 0)", boxes[:, 1] == 0, "top"),
             (f"last row (y {height - 1})", boxes[:, 0] == height - 1, "bottom"))
    for line, on, side in lines:
        group = np.nonzero(left & on)[0]
        if len(group) < 2:      # one colour there may as well be a mark at the edge: told with the others
            continue
        left[group] = False
        group = group[np.argsort(-counts[group], kind="stable")]
        parts.append(f"{len(group)} colours in {int(counts[group].sum())} pixels found only in the {line}, "
                     f"{_span(boxes[group])}: {', '.join(str(_rgb(int(colours[i]))) for i in group[:SHOWN])}"
                     f"{', ...' if len(group) > SHOWN else ''} (many colours along one edge line are what saving "
                     f"the file did to its edge, not paint: params.unlabelled_edge {{{side}: 1}} reads that line "
                     "as id 0)")
    order = np.nonzero(left)[0]
    order = order[np.argsort(-counts[order], kind="stable")]
    parts += [f"{_rgb(int(colours[i]))} in {int(counts[i])} pixels ({_span(boxes[i:i + 1])})"
              for i in order[:COLOURS]]
    if len(order) > COLOURS:
        rest = order[COLOURS:]
        parts.append(f"{len(rest)} more colours in {int(counts[rest].sum())} pixels ({_span(boxes[rest])}; so many "
                     "colours are a blend, an antialiased edge or a colour photograph, not paint in a few colours)")
    if chosen is not None:
        return "; ".join(parts)
    grey = census.paint.size - int(counts.sum()) - census.edge
    edge = [f"the unlabelled edge in {census.edge} pixels"] if census.edge else []
    return "; ".join(parts + [f"grey (r = g = b, unlabelled) in {grey} pixels"] + edge) + \
        f"; of {census.paint.size} pixels"


class _Painted:
    """The files as one array of class ids. A file is read and classified whole when a read first asks for its
    plane, and the plane classified last is kept: the crops of one plane are read one by one."""

    voxel_size_nm = None        # not read: see the README
    access = "plane"            # a file is one plane, read by range or staged whole
    dtype = np.dtype("uint8")

    def __init__(self, io: IO, urls: list[str], classes: list[list[Colour]] | None, edge: _Edge):
        self._io, self._urls, self._classes, self._edge = io, urls, classes, edge
        self._last: tuple[int, np.ndarray] | None = None
        height, width, _ = _header(self._bytes(0, HEADER), self._where(0))      # the header; no pixels
        self._plane_shape = (height, width)
        if edge.left + edge.right >= width or edge.top + edge.bottom >= height:
            raise ValueError(f"params.unlabelled_edge {dict(edge._asdict())} leaves nothing of a file of "
                             f"{height} rows and {width} columns ({self._where(0)})")
        self.axes = ("z" if len(urls) > 1 else "") + "yx"
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + self._plane_shape
        self._ids = {(r << 16) | (g << 8) | b: k
                     for k, entry in enumerate(classes or [], start=1) for r, g, b in entry}
        if classes is None:
            raise self._unclassed()

    def _where(self, k: int) -> str:
        container, member = _split(self._urls[k])
        return container if member is None else f"{container} member {member!r}"

    def _bytes(self, k: int, n: int = -1) -> bytes:
        """The first n bytes of file k (all of it by default): by range where the file can be read so (a stored
        member, a plain url), else from the staged file (a deflated member, a server without Range)."""
        try:
            with self._io.open(self._urls[k]) as fh:
                return fh.read(n)
        except NeedsFetch:
            with self._io.fetch(self._urls[k]).open("rb") as fh:
                return fh.read(n)

    def _pixels(self, k: int) -> np.ndarray:
        """File k decoded and checked against its header and the first file: (Y, X, 3 or 4) uint8, of which the
        first three samples are the colour. A fourth sample is 255 on every pixel, or this raises."""
        where = self._where(k)
        data = self._bytes(k)
        height, width, kind = _header(data[:HEADER], where)
        if (height, width) != self._plane_shape:
            raise ValueError(f"{where} is {height} x {width} (y, x), not {self._plane_shape[0]} x "
                             f"{self._plane_shape[1]} as the first file ({self._where(0)}); the files of one "
                             "array have one shape")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except Exception as e:      # imagecodecs raises its own PngError, and others for a file cut short
            raise ValueError(f"{where}: the PNG does not decode ({type(e).__name__}: {e})") from None
        # a fourth sample is the file's own alpha (colour type 6), or one the decoder makes for an RGB file that
        # names a transparent colour in a tRNS chunk: 0 on the pixels of that colour, 255 elsewhere
        samples = (4,) if kind == RGBA else (3, 4)
        if a.ndim != 3 or a.shape[:2] != (height, width) or a.shape[2] not in samples or a.dtype != np.uint8:
            raise ValueError(f"{where}: an 8 bit {KINDS[kind]} PNG of {height} x {width} decoded to {a.dtype} "
                             f"{a.shape}, which is not what its header says")
        if a.shape[2] == 4:
            clear = a[..., 3] != 255
            if clear.any():
                alphas = a[..., 3][clear]
                how = "its alpha sample" if kind == RGBA else "the transparent colour its tRNS chunk names"
                raise ValueError(
                    f"{where}: {int(clear.sum())} of the {height * width} pixels are not opaque by {how} (alpha "
                    f"{int(alphas.min())}..{int(alphas.max())}). This snippet leaves an alpha sample out only "
                    "where it is 255 on every pixel: a pixel that is not opaque is not the colour stored under "
                    "it, and no param reads it as a class")
        return a

    def _decoded(self, k: int) -> np.ndarray:
        """Plane k as class ids."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        census = _census(self._pixels(k), self._edge)
        lut = np.array([self._ids.get(int(c), 0) for c in census.colours], np.uint8)
        unlisted = np.array([int(c) not in self._ids for c in census.colours], bool)
        if unlisted.any():
            raise ValueError(
                f"{self._where(k)}: {int(census.counts[unlisted].sum())} pixels are painted in a colour that "
                f"params.classes {[[list(c) for c in entry] for entry in self._classes or []]} does not list: "
                f"{_told(census, unlisted)}. This plane holds {_told(census)}. Give every painted colour of the "
                "files a class, the k-th entry being id k, or list several colours in one entry to read them as "
                "one class; colours that lie only along an edge of the file and are not paint are left out with "
                f"params.unlabelled_edge ({EDGE_EXAMPLE})")
        ids = np.zeros(self._plane_shape, np.uint8)
        ids[census.paint] = lut[census.index]
        self._last = (k, ids)
        return ids

    def _unclassed(self) -> ValueError:
        """The error for a binding without params.classes: the colours of a few planes spread through the stack,
        which is what the classes are chosen from."""
        count = min(CENSUS, len(self._urls))
        seen = []
        for k in sorted({(2 * i + 1) * len(self._urls) // (2 * count) for i in range(count)}):
            seen.append(f"plane {k} ({_name(self._urls[k])!r}): {_told(_census(self._pixels(k), self._edge))}")
        return ValueError(f"params.classes is needed: the painted colour [r, g, b] of class id 1, 2, ... in turn, "
                          f"e.g. {EXAMPLE}; the same class painted in another shade in another file is a list of "
                          f"colours in one entry. A grey pixel (r = g = b) is the image under the paint and is id "
                          f"0. {len(seen)} of the {len(self._urls)} planes hold: " + " | ".join(seen))

    def _plane(self, k: int, region: Region) -> np.ndarray:
        return self._decoded(k)[tuple(region.get(a, slice(None)) for a in "yx")].copy()

    def read(self, region: Region) -> np.ndarray:
        if "z" not in self.axes:
            return self._plane(0, region)
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._urls))[sel], region)     # IndexError when out of range, like numpy
        planes = [self._plane(k, region) for k in range(len(self._urls))[sel]]
        if not planes:
            idx = tuple(region.get(a, slice(None)) for a in "yx")
            return np.empty((0,) + np.broadcast_to(np.False_, self._plane_shape)[idx].shape, self.dtype)
        return np.stack(planes)


def _check_pairs(urls: list[str], others: list[str]) -> None:
    """Raises unless the files of this array and those of the array it pairs with are of the same images, plane
    for plane: the two file names (without folders and extension) are equal, or one is a whole part of the
    other."""
    here, there = [_stem(u) for u in urls], [_stem(u) for u in others]
    if len(here) == len(there) and all(_paired(a, b) for a, b in zip(here, there)):
        return
    only_here = [a for a in here if not any(_paired(a, b) for b in there)]
    only_there = [b for b in there if not any(_paired(a, b) for a in here)]
    at = next((i for i, (a, b) in enumerate(zip(here, there)) if not _paired(a, b)), min(len(here), len(there)))
    raise ValueError(f"the {len(here)} files of this array and the {len(there)} of params.pair_urls do not pair "
                     f"plane for plane by file name (without folders and extension; two names pair when they are "
                     f"equal or one is a whole part of the other, as 'A03_s1' is of 'plate_A03_s1_w1'): "
                     f"{len(only_here)} here pair with none there {only_here[:SHOWN]}, {len(only_there)} there "
                     f"pair with none here {only_there[:SHOWN]}; the first plane that differs is {at} "
                     f"({here[at:at + 1]} here, {there[at:at + 1]} there). Both arrays take their files in the "
                     "order their urls give them, a glob's matches in name order")


def open_array(src: Source, io: IO) -> Array:
    classes, edge, pair_urls = _classes(src.params), _edge(src.params), src.params.get("pair_urls")
    if pair_urls is not None and not (isinstance(pair_urls, list) and pair_urls
                                      and all(isinstance(u, str) and u for u in pair_urls)):
        raise ValueError(f"params.pair_urls must be the list of urls of the array this one pairs with, as its "
                         f"binding lists them, got {pair_urls!r}")
    if not src.urls:
        raise ValueError("no url: give the painted images, e.g. <zip url>::annotated/*.png")
    urls = _files(list(src.urls), io, "the urls")
    if pair_urls is not None:
        # the files of the array this one is bound to pair with, resolved as this array's are; none is opened
        _check_pairs(urls, _files(pair_urls, io, "params.pair_urls"))
    return _Painted(io, urls, classes, edge)
