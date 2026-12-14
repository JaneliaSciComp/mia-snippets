"""RGB TIFF images of differing height and width, chosen by glob from the members of one or several zips, one image
per z plane with R, G and B as c (zcyx); or, with `params.masks`, the grey PNG mask of each of those images on the
same planes (zyx), values as stored.

An array has one shape, so every plane is `params.canvas` (height, width). An image's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is
`params.fill` (0 unless given; always 0 for masks). Nothing is cropped or resampled.

`open_array` reads each zip's directory and the first bytes of every image the glob chooses (a TIFF's first
directory: size, sample layout, ImageJ calibration), and in the label form the PNG header (IHDR) of every mask too,
so heights, widths and layouts are known before any pixel is. The headers of files that lie close together in the
zip come in one request, the local file header with them: a host that limits requests counts each. Images that do
not fit the canvas raise there or are left out (`skip_larger`), images that fit a smaller size can be left to
another array (`skip_fitting`), a mask of another size than its image raises there, and an error says what sizes
and layouts the files have. Raw and label of one binding take the same urls, glob and size params, so both choose
the same images and plane k of both is the k-th of them. A file that the glob matches twice
under two names (the same CRC-32 and size in the zips' directories) raises there, until `repeats` says to skip or to
keep the copies. `read` inflates and decodes the files of the planes it is
asked for, and none for a region that lies on the fill.
"""
import struct
import zlib
from collections import Counter
from collections.abc import Callable
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO, NamedTuple
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 29               # a PNG's signature (8) and its IHDR chunk up to the interlace byte
PREFIX = 4096               # bytes of a member's data, as the zip holds them, read for its header ...
HEAD = 1 << 16              # ... and the most they are inflated to
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # headers closer together than io's 1 MiB blocks are read in one request ...
RUN = 8 << 20               # ... of at most this many bytes (one piece of io's)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
PHOTOMETRIC = {0: "grey (white is zero)", 1: "grey", 2: "RGB", 3: "palette", 5: "CMYK", 6: "YCbCr"}
RGB = 2                     # the TIFF photometric interpretation read
TYPE_SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 16: 8}       # bytes of a TIFF tag value, by the types read ...
TYPE_CODE = {1: "B", 3: "H", 4: "I", 16: "Q"}           # ... and the struct code of the whole numbers among them
# what ImageJ's `unit=` names, in nm; `inch` is left out: a resolution in dots per inch is a print size
UNITS_NM = {"nm": 1.0, "micron": 1e3, "um": 1e3, "µm": 1e3, "\\u00B5m": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9}
SAME = 1e-6                 # pixel sizes that differ by less than this fraction are one pixel size
SHOWN = 24                  # distinct sizes, layouts or pixel sizes an error lists


class Tiff(NamedTuple):
    """What a TIFF's first directory says."""
    height: int
    width: int
    samples: int
    bits: tuple[int, ...]           # per sample
    sample_format: int              # 1 unsigned integer, 2 signed, 3 float
    photometric: int
    pages: bool                     # another directory follows the first
    pixel_nm: tuple[float, float] | None    # (y, x) from ImageJ's calibration, or None


Found = tuple[ZipFile, str, str, Tiff]      # (zip, its url, image member, its header)
Plane = tuple[ZipFile, str, str, int, int]  # (zip, its url, the member to decode, the height and width it has)


class _Short(Exception):
    """The bytes read of a TIFF do not hold all that its first directory names."""


def _sidecar(name: str) -> bool:
    """A macOS resource fork: `__MACOSX/<folder>/._<name>`, which has an image's name and none of its content."""
    return name.startswith("__MACOSX/") or "/__MACOSX/" in name or name.rpartition("/")[2].startswith("._")


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each and their endings, for an
    error message (macOS resource forks left out, as the glob leaves them out)."""
    count: dict[str, Counter] = {}
    for n in z.namelist():
        if not n.endswith("/") and not _sidecar(n):
            folder, _, base = n.rpartition("/")
            count.setdefault(folder + "/" if folder else "(top level)", Counter())[
                base.rpartition(".")[2].lower() if "." in base else "no extension"] += 1
    shown = [f"{folder} ({', '.join(f'{n} {ext}' for ext, n in sorted(c.items()))})" for folder, c in sorted(count.items())]
    return "; ".join(shown[:40]) + (f"; ... ({len(shown)} folders)" if len(shown) > 40 else "")


def _are(n: int) -> str:
    return f"{n} {'is' if n == 1 else 'are'}"


def _sizes(found: list[Found]) -> str:
    """What the images offer a canvas: the range of their heights and widths, and their sizes with the number of
    images of each; of more than SHOWN sizes, SHOWN that are evenly spaced from the smallest area to the largest."""
    sizes = Counter((f[3].height, f[3].width) for f in found)
    hs, ws = [h for h, _ in sizes], [w for _, w in sizes]
    order = sorted(sizes, key=lambda s: (s[0] * s[1], s))
    if len(order) > SHOWN:
        picked = [order[round(i * (len(order) - 1) / (SHOWN - 1))] for i in range(SHOWN)]
        what = f"{SHOWN} of the {len(order)} sizes, evenly spaced from the smallest area to the largest: "
    else:
        picked, what = order, ""
    shown = ", ".join(f"{_are(sizes[s])} {s[0]}x{s[1]}" for s in picked)
    return (f"the {len(found)} images are {min(hs)} to {max(hs)} pixels high and {min(ws)} to {max(ws)} wide "
            f"(height x width: {what}{shown})")


def _tiff_layout(t: Tiff) -> str:
    bits = "/".join(str(b) for b in t.bits)
    kind = {1: "unsigned", 2: "signed", 3: "float"}.get(t.sample_format, f"sample format {t.sample_format}")
    return (f"{PHOTOMETRIC.get(t.photometric, f'photometric {t.photometric}')} with {t.samples} "
            f"sample{'s' if t.samples != 1 else ''} of {bits} bit {kind}{', several pages' if t.pages else ''}")


def _counts(layouts: list[str], what: str) -> str:
    """What the files are: each layout with the number of files that have it."""
    kinds = Counter(layouts)
    shown = [f"{_are(n)} {k}" for k, n in sorted(kinds.items(), key=lambda s: (-s[1], s[0]))[:SHOWN]]
    return f"Of the {len(layouts)} {what}s, {', '.join(shown)}"


def _open_zip(url: str, io: IO) -> tuple[ZipFile, BinaryIO]:
    """The zip at `url` and the file it is read through: by range when it can be (a plain URL, a stored member of
    an outer zip), else staged whole (a deflated member of an outer zip, a server without Range)."""
    try:
        f = io.open(url)
    except NeedsFetch:
        f = open(io.fetch(url), "rb")
    return ZipFile(f), f


def _head(at: Callable[[int, int], bytes], info: ZipInfo, name: str) -> bytes:
    """The start of a member's data, inflated if need be: all of a member no longer than PREFIX in the zip, else
    what its first PREFIX bytes hold (at most HEAD bytes). `at(pos, n)` gives n bytes of the zip."""
    local = at(info.header_offset, 30)
    if len(local) != 30 or local[:4] != b"PK\x03\x04":
        raise ValueError(f"{name}: the zip has no local file header where its directory says")
    if info.flag_bits & 1:
        raise ValueError(f"{name} is encrypted")
    name_len, extra_len = struct.unpack("<2H", local[26:30])
    data = at(info.header_offset + 30 + name_len + extra_len, min(PREFIX, info.compress_size))
    if info.compress_type == ZIP_STORED:
        return data
    if info.compress_type == ZIP_DEFLATED:
        return zlib.decompressobj(-15).decompress(data, HEAD)
    raise ValueError(f"{name}: zip compression method {info.compress_type}; stored and deflated members are read")


def _heads(f: BinaryIO, infos: list[ZipInfo], url: str) -> list[bytes]:
    """The start of each member's data. Members that lie close together in the zip are read in one piece (io reads
    in 1 MiB blocks whatever is asked, and a request for a run is cheaper than one per member)."""
    span = {id(i): 30 + 2 * len(i.filename.encode()) + SLACK + PREFIX for i in infos}
    heads: dict[int, bytes] = {}
    order = sorted(infos, key=lambda i: i.header_offset)
    k = 0
    while k < len(order):
        start = order[k].header_offset
        end, j = start + span[id(order[k])], k + 1
        while j < len(order) and order[j].header_offset - end < GAP and order[j].header_offset - start < RUN:
            end, j = max(end, order[j].header_offset + span[id(order[j])]), j + 1
        f.seek(start)
        run = f.read(end - start)       # short at the end of the zip

        def at(pos: int, n: int, start: int = start, run: bytes = run) -> bytes:
            if start <= pos and pos + n <= start + len(run):
                return run[pos - start:pos - start + n]
            f.seek(pos)                 # an extra field longer than SLACK: read where the header points
            return f.read(n)

        for info in order[k:j]:
            heads[id(info)] = _head(at, info, f"{url}::{info.filename}")
        k = j
    return [heads[id(i)] for i in infos]


def _ihdr(head: bytes, name: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) from the start of a PNG."""
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {head[:8]!r})")
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    return height, width, depth, kind


def _tiff(head: bytes, name: str) -> Tiff:
    """A TIFF's first directory, read from the start of the file. Raises _Short when the directory, or a value it
    points to, lies past `head` (a TIFF may keep its directory after its pixels)."""
    order = {b"II": "<", b"MM": ">"}.get(head[:2])
    version = struct.unpack(f"{order}H", head[2:4])[0] if order and len(head) >= 4 else None
    if version not in (42, 43):
        raise ValueError(f"{name} is not a TIFF (starts {head[:8]!r})")
    big = version == 43     # BigTIFF: 8-byte offsets and counts

    def take(pos: int, n: int) -> bytes:
        if pos + n > len(head):
            raise _Short
        return head[pos:pos + n]

    ifd = struct.unpack(f"{order}Q", take(8, 8))[0] if big else struct.unpack(f"{order}I", take(4, 4))[0]
    n = struct.unpack(f"{order}Q", take(ifd, 8))[0] if big else struct.unpack(f"{order}H", take(ifd, 2))[0]
    first, entry, inline = (ifd + 8, 20, 8) if big else (ifd + 2, 12, 4)
    tags: dict[int, tuple] = {}
    for k in range(n):
        e = take(first + k * entry, entry)
        tag, kind = struct.unpack(f"{order}2H", e[:4])
        count = struct.unpack(f"{order}Q", e[4:12])[0] if big else struct.unpack(f"{order}I", e[4:8])[0]
        if tag not in (256, 257, 258, 262, 270, 277, 282, 283, 339) or kind not in TYPE_SIZE:
            continue
        size = TYPE_SIZE[kind] * count
        value = e[entry - inline:]
        raw = value[:size] if size <= inline else take(struct.unpack(f"{order}{'Q' if big else 'I'}", value)[0], size)
        if kind == 2:
            tags[tag] = (raw.split(b"\0")[0].decode("latin-1"),)
        elif kind == 5:
            tags[tag] = tuple(zip(*[iter(struct.unpack(f"{order}{2 * count}I", raw))] * 2))
        else:
            tags[tag] = struct.unpack(f"{order}{count}{TYPE_CODE[kind]}", raw)
    after = take(first + n * entry, inline)
    if 256 not in tags or 257 not in tags:
        raise ValueError(f"{name}: a TIFF whose first directory names no ImageWidth and ImageLength")
    samples = tags.get(277, (1,))[0]
    bits = tags.get(258, (1,))
    return Tiff(tags[257][0], tags[256][0], samples, tuple(bits) if len(bits) == samples else (bits[0],) * samples,
                tags.get(339, (1,))[0], tags.get(262, (None,))[0], any(after), _calibration(tags))


def _calibration(tags: dict[int, tuple]) -> tuple[float, float] | None:
    """(y, x) pixel size in nm from an ImageJ TIFF: XResolution and YResolution are pixels per `unit`, which
    ImageJ's description names. None for any other TIFF, an unknown unit, or a resolution of 0."""
    lines = tags.get(270, ("",))[0].splitlines()
    if not lines or not lines[0].startswith("ImageJ="):
        return None
    unit = next((ln[5:].strip() for ln in lines if ln.startswith("unit=")), None)
    if unit not in UNITS_NM or 282 not in tags or 283 not in tags:
        return None
    (xn, xd), (yn, yd) = tags[282][0], tags[283][0]
    if not (xn and xd and yn and yd):
        return None
    return UNITS_NM[unit] * yd / yn, UNITS_NM[unit] * xd / xn


class _Canvas:
    """One file per z plane, each in the centre of a canvas of `fill`. A file is decoded when a region that meets
    it is read; the last one decoded is kept, so the patches and channels of one image cost one decoding."""
    access = "plane"            # one file per z plane: a y/x region that meets the image costs decoding it whole

    def __init__(self, planes: list[Plane], canvas: tuple[int, int], dtype: np.dtype, fill: int,
                 samples: int | None, voxel_size_nm: dict[str, float] | None):
        self._planes, self._canvas, self._fill = planes, canvas, fill
        self._samples = samples         # the images' samples per pixel, the c axis; None: the files are masks
        self.axes = "zyx" if samples is None else "zcyx"
        self.shape = (len(planes), *(() if samples is None else (samples,)), *canvas)
        self.dtype = dtype
        self.voxel_size_nm = voxel_size_nm
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        keys = tuple(region.get(a, slice(None)) for a in self.axes[1:])
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._planes))[z], keys)   # IndexError when out of range, like numpy
        planes = [self._plane(k, keys) for k in range(len(self._planes))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[keys].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, keys: tuple[int | slice, ...]) -> np.ndarray:
        """The region `keys` ((c,) y, x) of plane k: file k's pixels where the region meets them, fill elsewhere."""
        (H, W), (h, w) = self._canvas, self._planes[k][3:]
        top, left = (H - h) // 2, (W - w) // 2
        ys, xs = np.arange(H)[keys[-2]], np.arange(W)[keys[-1]]     # the canvas rows and columns asked for
        cs = None if self._samples is None else np.arange(self._samples)[keys[0]]
        rows, cols = np.atleast_1d(ys), np.atleast_1d(xs)
        chans = [None] if cs is None else np.atleast_1d(cs).tolist()
        on_y, on_x = (rows >= top) & (rows < top + h), (cols >= left) & (cols < left + w)
        out = np.full((len(chans), len(rows), len(cols)), self._fill, self.dtype)
        if chans and on_y.any() and on_x.any():
            img = self._image(k)
            to = np.flatnonzero(on_y)[:, None], np.flatnonzero(on_x)[None, :]
            of = (rows[on_y] - top)[:, None], (cols[on_x] - left)[None, :]
            for i, c in enumerate(chans):
                out[i][to] = (img if c is None else img[..., c])[of]
        return out[tuple(0 if v is None or np.ndim(v) == 0 else slice(None) for v in (cs, ys, xs))]

    def _name(self, k: int) -> str:
        return f"{self._planes[k][1]}::{self._planes[k][2]}"

    def _image(self, k: int) -> np.ndarray:
        """File k decoded: an image as (h, w, samples), a mask as (h, w)."""
        if self._last is None or self._last[0] != k:
            z, _, member, h, w = self._planes[k]
            self._last = None                   # the image kept goes before the next one is held
            data = z.read(member)               # zipfile inflates the member and checks its CRC
            a = self._mask(data, k) if self._samples is None else self._picture(data, k)
            if a.shape[:2] != (h, w) or a.dtype != self.dtype:
                raise ValueError(f"{self._name(k)} decodes as {a.dtype} {a.shape[0]}x{a.shape[1]} (height x width), "
                                 f"but its header said {self.dtype} {h}x{w}")
            self._last = (k, a)
        return self._last[1]

    def _picture(self, data: bytes, k: int) -> np.ndarray:
        """The first page of a TIFF as (h, w, samples), whatever its compression and strips."""
        with tifffile.TiffFile(BytesIO(data)) as tif:
            page = tif.pages[0]
            a, axes = page.asarray(), page.axes
        if axes == "SYX":       # samples stored as separate planes
            a, axes = np.moveaxis(a, 0, -1), "YXS"
        if axes != "YXS" or a.shape[2] != self._samples:
            raise ValueError(f"{self._name(k)} decodes with axes {axes} and shape {a.shape}, not as the "
                             f"{self._samples} samples per pixel its header says")
        return a

    def _mask(self, data: bytes, k: int) -> np.ndarray:
        """A grey PNG as (h, w), values as stored."""
        if data[:8] != PNG:
            raise ValueError(f"{self._name(k)} is not a PNG (starts {data[:8]!r})")
        a = np.asarray(imagecodecs.png_decode(data))
        if a.ndim != 2:
            raise ValueError(f"{self._name(k)} decodes with shape {a.shape}, not as the grey mask its header says (a "
                             "PNG with a transparent colour, a tRNS chunk, decodes with an alpha sample); this "
                             "snippet reads grey masks")
        return a


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _voxel_size(chosen: list[Found]) -> dict[str, float] | None:
    """The pixel size the chosen images state, when every one states the same; None when none states one. Images
    that state different pixel sizes, or only some of which state one, raise: an array has one."""
    stated = Counter(f[3].pixel_nm for f in chosen)
    sizes = sorted(s for s in stated if s is not None)
    if not sizes:
        return None
    y, x = sizes[0]
    if None in stated or any(abs(sy - y) > SAME * y or abs(sx - x) > SAME * x for sy, sx in sizes):
        shown = [f"{_are(n)} " + ("without ImageJ calibration" if s is None else f"{s[0]:.6g} x {s[1]:.6g}")
                 for s, n in sorted(stated.items(), key=lambda s: (-s[1], s[0] or (0.0, 0.0)))[:SHOWN]]
        more = f", and {len(stated) - SHOWN} more" if len(stated) > SHOWN else ""
        raise ValueError(f"the {len(chosen)} images state different pixel sizes (nm, y x x: {', '.join(shown)}{more}), "
                         "and an array has one voxel size. Choose the images of one pixel size with params.glob, "
                         "an array for each; or give voxel_size: false to bind them together with no voxel size, "
                         "the planes then being of different scales")
    return {"y": y, "x": x}


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, masks, fill = p.get("glob"), p.get("canvas"), p.get("masks"), p.get("fill")
    count, skip_larger, skip_fitting = p.get("count"), p.get("skip_larger", False), p.get("skip_fitting")
    voxel_size, repeats = p.get("voxel_size", True), p.get("repeats")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'plates/*--img.tif', got {glob!r}")
    for key, value in (("canvas", canvas), ("skip_fitting", skip_fitting)):
        if value is not None and not _size(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if masks is not None and not (isinstance(masks, list) and len(masks) == 2 and masks[0] != masks[1]
                                  and all(isinstance(m, str) and m for m in masks)):
        raise ValueError("params.masks must be [old, new], two different pieces of text: an image's member name with "
                         f"`old` replaced by `new` is its mask's, e.g. ['--img.tif', '--msk.png']; got {masks!r}")
    if fill is not None and (not isinstance(fill, int) or isinstance(fill, bool) or fill < 0):
        raise ValueError(f"params.fill must be a whole number from 0 to the dtype's largest value, got {fill!r}")
    if masks is not None and fill is not None:
        raise ValueError("params.fill is for the raw form (without params.masks); a mask's plane is 0, background, "
                         "outside the mask. Drop it")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    for key, value in (("skip_larger", skip_larger), ("voxel_size", voxel_size)):
        if not isinstance(value, bool):
            raise ValueError(f"params.{key} must be true or false, got {value!r}")
    if repeats not in (None, "skip", "keep"):
        raise ValueError(f"params.repeats must be 'skip' or 'keep', got {repeats!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images (at most one '::'); the pattern "
                             "for the images inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the urls match no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    found: list[Found] = []
    mask_of: dict[tuple[str, str], tuple[str, tuple[int, int, int, int]]] = {}  # (url, image) -> mask and its header
    for url in urls:
        z, f = _open_zip(url, io)
        if glob is None:
            raise ValueError("params.glob is required: the member name pattern of the images, such as "
                             f"'*--img.tif'; {url} has {_folders(z)}")
        every = set(z.namelist())
        names = sorted(n for n in every if not n.endswith("/") and not _sidecar(n) and fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip has {_folders(z)}")
        partners: list[str] = []
        if masks is not None:       # the label form: every image's mask, found before anything is read
            for n in names:
                if n.count(masks[0]) != 1:
                    raise ValueError(f"{url}::{n} holds params.masks' first text {masks[0]!r} {n.count(masks[0])} "
                                     "times; it must occur once in every image's member name to be replaced")
                partners.append(n.replace(*masks))
                if partners[-1] not in every:
                    raise ValueError(f"{url}::{n} has no mask: params.masks {masks} names {partners[-1]}, which is "
                                     f"not in the zip; it has {_folders(z)}")
        heads = _heads(f, [z.getinfo(n) for n in names + partners], url)    # images and masks in the same requests
        for k, n in enumerate(names):
            try:
                header = _tiff(heads[k], f"{url}::{n}")
            except _Short:          # the directory follows the pixels: the whole file is read for it
                try:
                    header = _tiff(z.read(n), f"{url}::{n}")
                except _Short:
                    raise ValueError(f"{url}::{n}: a TIFF whose first directory lies outside the file") from None
            found.append((z, url, n, header))
            if partners:
                mask_of[url, n] = partners[k], _ihdr(heads[len(names) + k], f"{url}::{partners[k]}")

    seen: dict[tuple[int, int], str] = {}       # (CRC-32, size) of an image's file -> the first image that has them
    again: list[tuple[Found, str]] = []
    for f in found:
        info = f[0].getinfo(f[2])
        if (info.CRC, info.file_size) in seen:
            again.append((f, seen[info.CRC, info.file_size]))
        else:
            seen[info.CRC, info.file_size] = f"{f[1]}::{f[2]}"
    if again and repeats is None:
        shown = "; ".join(f"{f[1]}::{f[2]} repeats {before}" for f, before in again[:SHOWN])
        raise ValueError(f"{len(again)} of the {len(found)} images the glob matches are files that it matches already "
                         f"(the same CRC-32 and size under another name): {shown}"
                         f"{f'; and {len(again) - SHOWN} more' if len(again) > SHOWN else ''}. Give repeats: skip to "
                         "leave out each later copy (in plane order), or repeats: keep to have every copy as a plane")
    if repeats == "skip":
        found = [f for f in found if all(f is not g for g, _ in again)]
    first = found[0][3]
    for z, url, n, t in found:
        if (t.photometric != RGB or t.samples != 3 or t.sample_format != 1 or t.bits not in ((8,) * 3, (16,) * 3)
                or t.bits != first.bits or t.pages):
            raise ValueError(f"{url}::{n} is a TIFF of {_tiff_layout(t)}; this snippet reads single-page RGB images "
                             "of 3 samples of 8 or 16 unsigned bits, all of one bit depth. "
                             f"{_counts([_tiff_layout(f[3]) for f in found], 'image')}")
    if canvas is None:
        raise ValueError("params.canvas is required: [height, width] of every plane; "
                         f"{_sizes(found)}. Images larger than it raise, or are left out with skip_larger: true; "
                         "images that fit skip_fitting: [height, width] are left to another array")
    H, W = canvas
    larger = [f for f in found if f[3].height > H or f[3].width > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the {len(found)} images do not fit params.canvas {H}x{W}, e.g. "
                         f"{larger[0][1]}::{larger[0][2]} ({larger[0][3].height}x{larger[0][3].width}); "
                         f"{_sizes(found)}. Nothing is cropped: give a canvas that holds them, or skip_larger: true "
                         "to leave them out of the array")
    chosen = [f for f in found if f[3].height <= H and f[3].width <= W
              and not (skip_fitting and f[3].height <= skip_fitting[0] and f[3].width <= skip_fitting[1])]
    if not chosen:
        raise ValueError(f"no image is left: {len(larger)} do not fit params.canvas {H}x{W} and the others fit "
                         f"params.skip_fitting {skip_fitting}; {_sizes(found)}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but the urls, params.glob and the size params choose "
                         f"{len(chosen)} images (of {len(found)} the glob matches)")
    voxel_size_nm = _voxel_size(chosen) if voxel_size else None
    dtype = np.dtype("uint8" if first.bits[0] == 8 else "uint16")

    if masks is None:           # the raw form: the images, R, G and B as c
        if fill is not None and fill > np.iinfo(dtype).max:
            raise ValueError(f"params.fill is {fill}, but the images are {dtype}: at most {np.iinfo(dtype).max}")
        planes: list[Plane] = [(z, url, n, t.height, t.width) for z, url, n, t in chosen]
        return _Canvas(planes, (H, W), dtype, fill or 0, 3, voxel_size_nm)

    planes = []                 # the label form: the same planes, each read from its image's mask file
    headers = [mask_of[url, n][1] for _, url, n, _ in chosen]
    for (z, url, n, t), (member, (mh, mw, depth, kind)) in zip(chosen, (mask_of[url, n] for _, url, n, _ in chosen)):
        if (kind, depth) != (0, 8):
            raise ValueError(f"{url}::{member} is a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; this "
                             "snippet reads 8 bit grey masks, values as stored. "
                             + _counts([f"{d} bit {KINDS.get(c, f'colour type {c}')}" for _, _, d, c in headers], "mask"))
        if (mh, mw) != (t.height, t.width):
            other = sum(hd[:2] != (f[3].height, f[3].width) for f, hd in zip(chosen, headers))
            raise ValueError(f"{url}::{member} is {mh}x{mw} (height x width), but its image is {t.height}x{t.width}; "
                             f"a mask is placed where its image is, so the two must be equal ({other} of the "
                             f"{len(chosen)} masks differ in size from their images)")
        planes.append((z, url, member, mh, mw))
    return _Canvas(planes, (H, W), np.dtype("uint8"), 0, None, voxel_size_nm)
