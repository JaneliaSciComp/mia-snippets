"""One-page RGB or RGBA TIFF files of 8 or 16 bits a sample that are a grey image with class annotations painted
over it in colour, named one by one (plain urls or zip members) or chosen by a glob, stacked along z in binding
order and read as class ids (`zyx` uint8, `yx` for one file).

A pixel whose three colour samples are equal is the grey image showing through: id 0, whatever its value (black
and white included). Every other pixel is paint, and its id is the place `classes` gives its exact colour, the
first entry being id 1. The colours are the stored samples: 0..255 in an 8-bit file, 0..65535 in a 16-bit one. A
painted colour that `classes` does not list raises, and the error counts the colours that were read, which is
what the classes are chosen from. A fourth sample must be alpha and opaque wherever it is read.

A file has one page in its chain of IFDs. A reduced copy kept in a SubIFD (the thumbnail GIMP writes) is not a
page and is never read. Pages stored raw in strips are read by range, the rows a read covers and no more; a
compressed page, one with separate sample planes, a deflated zip member or a file on a server without Range is
decoded whole (NeedsFetch -> io.fetch for the last two).
"""
from pathlib import Path
from typing import BinaryIO, Callable, NamedTuple, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SHOWN = 6                   # names quoted per group in an error
FOLDERS = 8                 # folders quoted in an error
COLOURS = 12                # colours quoted in an error, the most frequent first
CENSUS = 5                  # planes, spread through the stack, whose colours an error at open counts
Region = dict[str, int | slice]
Colour = tuple[int, int, int]
T = TypeVar("T")

EXAMPLE = "[[255, 0, 0], [0, 0, 255]] reads pure red as id 1 and pure blue as id 2 in 8-bit files, " \
          "[[65535, 0, 0], [0, 0, 65535]] in 16-bit files"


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
    """A file's name without its folders and its extension."""
    name = _name(url)
    return name[:name.rfind(".")] if name.rfind(".") > 0 else name


def _sidecar(member: str) -> bool:
    """A macOS AppleDouble member (`__MACOSX/.../._x.tif`): named like the file it describes, and not an image."""
    return member.startswith("__MACOSX/") or member.rsplit("/", 1)[-1].startswith("._")


def _offer(names: list[str]) -> str:
    """What a zip or a directory holds, for an error: per folder the number of files and the first of them."""
    files = [n for n in names if not n.endswith("/") and not _sidecar(n)]
    folders: dict[str, list[str]] = {}
    for n in sorted(files):
        folders.setdefault(n[:n.rfind("/") + 1], []).append(n)
    parts = [f"{len(v)} in {k!r}: " + ", ".join(repr(n[len(k):]) for n in v[:SHOWN])
             + (", ..." if len(v) > SHOWN else "") for k, v in sorted(folders.items())[:FOLDERS]]
    return f"it holds {len(files)} files: " + "; ".join(parts) + \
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
    """[r, g, b] as a colour; None when the value is not three integers 0..65535."""
    if isinstance(value, (list, tuple)) and len(value) == 3 and \
            all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 65535 for v in value):
        return int(value[0]), int(value[1]), int(value[2])
    return None


def _classes(params: dict) -> list[list[Colour]] | None:
    """params.classes as the colours of class 1, 2, ...; None when it is not set."""
    value = params.get("classes")
    if value is None:
        return None
    wrong = ValueError(f"params.classes must be a list whose k-th entry is the painted colour [r, g, b] of class "
                       f"id k (the first is id 1), each sample an integer as the file stores it (0..255 in an "
                       f"8-bit file, 0..65535 in a 16-bit one), or a list of such colours that are one class: "
                       f"{EXAMPLE}; got {value!r}")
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
                         "pixel is the image under the paint and is always read as id 0. Paint in a grey colour "
                         "cannot be told from the image by this snippet")
    twice = sorted({c for c in colours if colours.count(c) > 1})
    if twice:
        raise ValueError(f"params.classes lists {', '.join(map(str, twice))} more than once; a colour is one class")
    return classes


class _Layout(NamedTuple):
    height: int
    width: int
    bits: int                   # 8 or 16, of every sample
    samples: int                # 3 (RGB) or 4 (RGB and alpha)
    planar: bool                # the samples are stored as separate planes (syx), not per pixel (yxs)
    # where the page is stored raw in strips of whole rows, sample after sample: the byte order, the rows of a
    # strip and each strip's offset; None for a page that has to be decoded whole
    raw: tuple[str, int, tuple[int, ...]] | None

    def grid(self) -> tuple[int, int, int]:
        """What the files of one array share."""
        return self.height, self.width, self.bits

    def __str__(self) -> str:
        return f"uint{self.bits} {'RGBA' if self.samples == 4 else 'RGB'} ({self.height}, {self.width}, " \
               f"{self.samples})"


def _layout(tif: tifffile.TiffFile, where: str) -> tuple[tifffile.TiffPage, _Layout]:
    """The one page of a painted TIFF and its layout; anything else raises, saying what the file is. A SubIFD of
    the page (a thumbnail) is not in `tif.pages` and is not looked at."""
    if len(tif.pages) != 1:
        raise ValueError(f"{where} has {len(tif.pages)} pages; this snippet reads files of one page, one painted "
                         "image per file")
    page = tif.pages[0]
    extra = tuple(int(e) for e in page.extrasamples)
    told = f"a page of axes {page.axes!r}, shape {tuple(page.shape)}, dtype {page.dtype}, photometric " \
           f"{page.photometric.name}, {page.samplesperpixel} samples a pixel, extra samples {extra}"
    if page.photometric == tifffile.PHOTOMETRIC.PALETTE:
        raise ValueError(f"{where} is a palette (indexed-colour) TIFF ({told}): its stored values are indices "
                         "into a colour map, which this snippet does not read")
    if page.axes == "YX":
        raise ValueError(f"{where} is a grey image ({told}): it has no colours, so no paint to read. This snippet "
                         "reads the RGB copies that have the annotations painted on them")
    samples = int(page.samplesperpixel)
    if page.axes not in ("YXS", "SYX") or page.dtype not in (np.uint8, np.uint16) or samples not in (3, 4) \
            or page.photometric != tifffile.PHOTOMETRIC.RGB:
        raise ValueError(f"{where} is {told}; this snippet reads RGB pages of 3 samples, or of 4 with alpha, "
                         "that are uint8 or uint16")
    if samples == 4 and extra not in ((1,), (2,)):
        raise ValueError(f"{where} is {told}: its fourth sample is not declared as alpha (ExtraSamples 1 or 2), "
                         "so this snippet cannot tell what it holds")
    planar = page.axes == "SYX"
    height, width = (int(n) for n in (page.shape[1:] if planar else page.shape[:2]))
    bits = 8 * page.dtype.itemsize
    raw = None
    row = width * samples * page.dtype.itemsize
    rps = min(int(page.rowsperstrip or height), height)
    offsets, counts = tuple(int(o) for o in page.dataoffsets), tuple(int(c) for c in page.databytecounts)
    strips = -(-height // rps)
    if page.compression == 1 and not planar and not page.is_tiled and page.predictor == 1 and page.fillorder == 1 \
            and len(offsets) == len(counts) == strips \
            and all(counts[i] == min(rps, height - i * rps) * row for i in range(strips)):
        raw = (tif.byteorder, rps, offsets)
    return page, _Layout(height, width, bits, samples, planar, raw)


def _census(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Of pixels (..., 3 or more samples): which are paint (their colour samples differ), the paint colours as
    r << 32 | g << 16 | b in ascending order, how many pixels each has, and for each paint pixel the index of its
    colour."""
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    paint = (r != g) | (g != b)
    codes = (r[paint].astype(np.uint64) << np.uint64(32)) | (g[paint].astype(np.uint64) << np.uint64(16)) \
        | b[paint].astype(np.uint64)
    colours, index, counts = np.unique(codes, return_inverse=True, return_counts=True)
    return paint, colours, counts, index.reshape(-1)


def _code(colour: Colour) -> int:
    return (colour[0] << 32) | (colour[1] << 16) | colour[2]


def _rgb(code: int) -> Colour:
    return code >> 32, (code >> 16) & 65535, code & 65535


def _told(colours: np.ndarray, counts: np.ndarray, total: int) -> str:
    """The colours of some pixels as text, the most frequent first."""
    order = np.argsort(-counts, kind="stable")
    parts = [f"{_rgb(int(colours[i]))} in {int(counts[i])} pixels" for i in order[:COLOURS]]
    if len(order) > COLOURS:
        parts.append(f"{len(order) - COLOURS} more colours in {int(counts[order[COLOURS:]].sum())} pixels (so many "
                     "colours are a blend, an antialiased edge or a colour photograph, not paint in a few colours)")
    grey = total - int(counts.sum())
    return ", ".join(parts + [f"grey (r = g = b, id 0) in {grey} pixels"]) + f", of {total} pixels"


class _Painted:
    """The files as one array of class ids. A file's header is read when a read first asks for its plane. Of a
    page stored raw the rows under the box are read and classified; any other page is decoded and classified
    whole, and the plane classified last is kept."""

    voxel_size_nm = None        # not read: see the README

    dtype = np.dtype("uint8")

    def __init__(self, io: IO, urls: list[str], classes: list[list[Colour]] | None):
        self._io, self._urls, self._classes = io, urls, classes
        self._staged: set[int] = set()              # files that are not read by range
        self._layouts: dict[int, _Layout] = {}
        self._last: tuple[int, np.ndarray] | None = None
        first = self._file(0)                       # the header; no pixels
        self._plane_shape = (first.height, first.width)
        self._bits = first.bits
        # what a read costs: the rows under the box where the first file is read so, otherwise its plane
        self.access = "chunk" if first.raw is not None and 0 not in self._staged else "plane"
        self.axes = ("z" if len(urls) > 1 else "") + "yx"
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + self._plane_shape
        if classes is None:
            raise self._unclassed()
        colours = [c for entry in classes for c in entry]
        if self._bits == 8 and any(max(c) > 255 for c in colours):
            raise ValueError(f"params.classes lists {[list(c) for c in colours if max(c) > 255]}, but the files "
                             f"are of 8 bits a sample ({self._where(0)} is {first}): a colour is given as the "
                             f"stored samples, 0..255 here, e.g. {EXAMPLE}")
        self._ids = {_code(c): k for k, entry in enumerate(classes, start=1) for c in entry}

    def _where(self, k: int) -> str:
        container, member = _split(self._urls[k])
        return container if member is None else f"{container} member {member!r}"

    def _use(self, k: int, use: Callable[[BinaryIO], T]) -> T:
        """`use` of file k as a seekable file: read by range, or staged whole where ranges will not do."""
        url = self._urls[k]
        if k not in self._staged:
            try:
                fh: BinaryIO = self._io.open(url)
                try:
                    return use(fh)
                finally:
                    fh.close()
            except NeedsFetch:      # a deflated member, or a server without Range: the whole file
                self._staged.add(k)
        path: Path = self._io.fetch(url)
        with path.open("rb") as staged:
            return use(staged)

    def _tiff(self, k: int, use: Callable[[tifffile.TiffFile, str], T]) -> T:
        """`use` of file k opened as a TIFF."""
        where = self._where(k)

        def attempt(fh: BinaryIO) -> T:
            try:
                with tifffile.TiffFile(fh, name=_name(self._urls[k])) as tif:
                    return use(tif, where)
            except tifffile.TiffFileError as e:
                raise ValueError(f"{where} is not a TIFF file ({e}); narrow the urls to the painted images") from None

        return self._use(k, attempt)

    def _file(self, k: int) -> _Layout:
        """The layout of file k, from its header, read once; a file that does not fit the first raises."""
        if k not in self._layouts:
            layout = self._tiff(k, lambda tif, where: _layout(tif, where)[1])
            if k and layout.grid() != self._layouts[0].grid():
                raise ValueError(f"{self._where(k)} is {layout}, not {self._layouts[0]} as the first file "
                                 f"({self._where(0)}); the files of one array have one height, width and bit "
                                 "depth. Bind files of another size or bit depth as an array of their own")
            self._layouts[k] = layout
        return self._layouts[k]

    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi of file k as (rows, width, samples) in the machine's byte order: read by range where the
        page is stored raw, cut from the decoded page otherwise."""
        layout = self._file(k)
        if layout.raw is None:
            def decode(tif: tifffile.TiffFile, where: str) -> np.ndarray:
                a = _layout(tif, where)[0].asarray()
                return np.moveaxis(a, 0, -1) if layout.planar else a

            page = self._tiff(k, decode)
            if page.shape != self._plane_shape + (layout.samples,):
                raise ValueError(f"{self._where(k)} decodes to shape {page.shape}, "
                                 f"{self._plane_shape + (layout.samples,)} expected")
            return page[lo:hi]
        order, rps, offsets = layout.raw
        dtype = np.dtype(f"{order}u{layout.bits // 8}")
        row = layout.width * layout.samples * dtype.itemsize

        def read(fh: BinaryIO) -> bytes:
            parts = []
            for strip in range(lo // rps, (hi - 1) // rps + 1):
                a, b = max(lo, strip * rps), min(hi, (strip + 1) * rps)
                fh.seek(offsets[strip] + (a - strip * rps) * row)
                data = fh.read((b - a) * row)
                if len(data) != (b - a) * row:
                    raise ValueError(f"{self._where(k)} ends inside strip {strip}: {len(data)} of "
                                     f"{(b - a) * row} bytes of rows {a}..{b} were read")
                parts.append(data)
            return b"".join(parts)

        out = np.frombuffer(self._use(k, read), dtype).reshape(hi - lo, layout.width, layout.samples)
        return out.astype(dtype.newbyteorder("="), copy=False)

    def _classify(self, k: int, pixels: np.ndarray, what: str) -> np.ndarray:
        """Pixels (..., samples) of file k as class ids; `what` says which pixels they are, for an error."""
        if pixels.shape[-1] == 4:
            alpha, opaque = pixels[..., 3], (1 << self._bits) - 1
            if (alpha != opaque).any():
                values, counts = np.unique(alpha[alpha != opaque], return_counts=True)
                raise ValueError(
                    f"{self._where(k)}: {int((alpha != opaque).sum())} pixels of {what} are not opaque (alpha "
                    f"{opaque}): alpha " + ", ".join(f"{int(v)} in {int(c)} pixels" for v, c in
                                                     list(zip(values, counts))[:COLOURS])
                    + (", ..." if len(values) > COLOURS else "") + ". The colour of a pixel that is not opaque "
                    "is not what was painted, so this snippet does not read it as a class")
        paint, colours, counts, index = _census(pixels)
        lut = np.array([self._ids.get(int(c), 0) for c in colours], np.uint8)
        unlisted = np.array([int(c) not in self._ids for c in colours], bool)
        if unlisted.any():
            raise ValueError(
                f"{self._where(k)}: {int(counts[unlisted].sum())} pixels of {what} are painted in a colour that "
                f"params.classes {[[list(c) for c in entry] for entry in self._classes or []]} does not list: "
                f"{', '.join(str(_rgb(int(c))) for c in colours[unlisted][:COLOURS])}"
                f"{', ...' if int(unlisted.sum()) > COLOURS else ''}. They hold "
                f"{_told(colours, counts, paint.size)} (samples as stored, uint{self._bits}). Give every painted "
                "colour of the files a class, the k-th entry being id k, or list several colours in one entry to "
                "read them as one class")
        ids = np.zeros(pixels.shape[:-1], np.uint8)
        ids[paint] = lut[index]
        return ids

    def _unclassed(self) -> ValueError:
        """The error for a binding without params.classes: the colours of a few planes spread through the stack,
        which is what the classes are chosen from."""
        count = min(CENSUS, len(self._urls))
        seen = []
        for k in sorted({(2 * i + 1) * len(self._urls) // (2 * count) for i in range(count)}):
            paint, colours, counts, _ = _census(self._rows(k, 0, self._plane_shape[0]))
            seen.append(f"plane {k} ({_name(self._urls[k])!r}): {_told(colours, counts, paint.size)}")
        return ValueError(f"params.classes is needed: the painted colour [r, g, b] of class id 1, 2, ... in turn, "
                          f"as the files store it (they are of {self._bits} bits a sample, so a sample is "
                          f"0..{(1 << self._bits) - 1}), e.g. {EXAMPLE}. A grey pixel (r = g = b) is the image "
                          f"under the paint and is id 0. {len(seen)} of the {len(self._urls)} planes hold: "
                          + "; ".join(seen))

    def _plane(self, k: int, region: Region) -> np.ndarray:
        height, width = self._plane_shape
        rows, cols = np.arange(height)[region.get("y", slice(None))], np.arange(width)[region.get("x", slice(None))]
        if rows.size == 0 or cols.size == 0:
            return np.empty(rows.shape + cols.shape, self.dtype)
        if self._file(k).raw is None:       # decoded whole: classify the plane once, keep it
            if self._last is None or self._last[0] != k:
                self._last = (k, self._classify(k, self._rows(k, 0, height), "the plane"))
            ids = self._last[1]
            return ids[np.ix_(np.atleast_1d(rows), np.atleast_1d(cols))].reshape(rows.shape + cols.shape)
        lo, hi = int(rows.min()), int(rows.max()) + 1
        pixels = self._rows(k, lo, hi)[np.ix_(np.atleast_1d(rows) - lo, np.atleast_1d(cols))]
        what = f"rows {lo}..{hi}, columns {int(cols.min())}..{int(cols.max()) + 1}"
        return self._classify(k, pixels, what).reshape(rows.shape + cols.shape)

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


def open_array(src: Source, io: IO) -> Array:
    classes, pair_urls, suffix = _classes(src.params), src.params.get("pair_urls"), src.params.get("pair_suffix")
    if pair_urls is not None and not (isinstance(pair_urls, list) and pair_urls
                                      and all(isinstance(u, str) and u for u in pair_urls)):
        raise ValueError(f"params.pair_urls must be the list of urls of the array this one pairs with, as its "
                         f"binding lists them, got {pair_urls!r}")
    if suffix is not None and not (isinstance(suffix, str) and suffix and pair_urls is not None):
        raise ValueError(f"params.pair_suffix must be the text that ends the name (without extension) of each "
                         f"file of this array and not of its pair's, e.g. '_mask', and is given with "
                         f"params.pair_urls; got {suffix!r}")
    if not src.urls:
        raise ValueError("no url: give the painted images, e.g. <url>/a_mask.tif or <zip url>::annotated/*.tif")
    urls = _files(list(src.urls), io, "the urls")
    if pair_urls is not None:
        # the files of the array this one is bound to pair with, resolved as this array's are; none is opened
        here, there = [_stem(u) for u in urls], [_stem(u) for u in _files(pair_urls, io, "params.pair_urls")]
        if suffix:
            without = [s for s in here if not s.endswith(suffix)]
            if without:
                raise ValueError(f"params.pair_suffix {suffix!r} does not end the name of {len(without)} of the "
                                 f"{len(here)} files of this array: {without[:SHOWN]}")
            here = [s[:-len(suffix)] for s in here]
        if here != there:
            only_here, only_there = [s for s in here if s not in set(there)], [s for s in there if s not in set(here)]
            at = next((i for i, (a, b) in enumerate(zip(here, there)) if a != b), min(len(here), len(there)))
            raise ValueError(f"the {len(here)} files of this array and the {len(there)} of params.pair_urls do not "
                             f"pair plane for plane by file name (without folders and extension"
                             f"{', and without ' + repr(suffix) + ' here' if suffix else ''}): {len(only_here)} "
                             f"only here {only_here[:SHOWN]}, {len(only_there)} only there {only_there[:SHOWN]}; "
                             f"the first plane that differs is {at} ({here[at:at + 1]} here, {there[at:at + 1]} "
                             "there)")
    return _Painted(io, urls, classes)
