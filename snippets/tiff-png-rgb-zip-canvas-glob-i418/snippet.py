"""Colour pictures of differing height and width, 8-bit RGB TIFF or PNG whatever their names say, with 3 or with 4
samples a pixel, chosen by glob from the members of a zip: one picture per z plane, R, G, B as the c axis.

A file is a PNG or a TIFF by its first bytes. An array has one shape, so every plane is a canvas (height, width):
a picture's pixels sit unchanged in the centre of its plane and the rest of the plane is 0, placed exactly as
`tiff-png-zip-canvas-glob-i393` places a grey image, so that a folder of pictures read by this snippet and a folder
of their masks read by that one pair plane for plane and pixel for pixel. Nothing is cropped or resampled.

A fourth sample (alpha) is never returned. It is left out where it is 255 on every pixel of the picture; a picture
with other alpha values raises, until the binding says `alpha: ignore`. So files of 3 and of 4 samples are one array
of 3 channels.

Each url names one zip; `params.glob` picks the pictures inside it. The planes are ordered by a key taken from each
member's name (`params.key`), the same key and order as `tiff-png-zip-canvas-glob-i393`. The canvas is
`params.canvas`, or, without it, the largest height and the largest width among the pictures, which `open_array`
reads from every picture's header. No pixel is decoded at open; `read` decodes the pictures it needs.
"""
import re
import struct
import zlib
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")     # classic and BigTIFF, either byte order
PNG_HEAD = 29               # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
EXTRA = {0: "unspecified", 1: "associated (premultiplied) alpha", 2: "unassociated alpha"}  # TIFF ExtraSamples
DTYPE = np.dtype("uint8")   # of every array
CHANNELS = 3                # R, G, B
HEADER = 30                 # a zip member's local header before its name
SLACK = 1024                # bytes read past a local header as guessed: its extra field is not in the directory
OFFER_MAX = 40              # folders, or names, listed in an error
GREY_READER = "tiff-png-zip-canvas-glob-i393"   # places grey images of 8 or 16 bits the same way
Key = tuple[str, ...]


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

    def head(self, info: ZipInfo, n: int) -> bytes:
        """The first n bytes of a member; no more of it is inflated than they need."""
        with self.zf.open(info) as member:      # raises for an encrypted member
            return member.read(n)

    def read(self, info: ZipInfo) -> bytes:
        """A member whole, inflated, its length and CRC checked. Its local header and its data are one read of the
        zip: `io` asks for a long read in pieces, several at once, where `zipfile` reads a member a few KiB after
        another, which over a network is one request after another."""
        name = f"{self.url}::{info.filename}"
        if info.flag_bits & 1:
            raise ValueError(f"{name} is encrypted")
        if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
            raise ValueError(f"{name} is compressed by zip method {info.compress_type}; this snippet reads stored "
                             "and deflated members")
        self._fh.seek(info.header_offset)
        buf = self._fh.read(HEADER + len(info.filename.encode()) + SLACK + info.compress_size)
        if len(buf) < HEADER or buf[:4] != b"PK\x03\x04":
            raise ValueError(f"{name}: no local file header at byte {info.header_offset} of the zip")
        start = HEADER + sum(struct.unpack("<2H", buf[26:HEADER]))  # past the name and the extra field
        raw = buf[start:start + info.compress_size]
        if len(raw) < info.compress_size:       # an extra field longer than guessed
            self._fh.seek(info.header_offset + start + len(raw))
            raw += self._fh.read(info.compress_size - len(raw))
        try:        # at most one byte more than the directory says, so a wrong directory cannot fill the memory
            data = raw if info.compress_type == ZIP_STORED else \
                zlib.decompressobj(-15).decompress(raw, info.file_size + 1)
        except zlib.error as e:
            raise ValueError(f"{name} cannot be inflated: {e}") from e
        if len(data) != info.file_size or zlib.crc32(data) != info.CRC:
            raise ValueError(f"{name}: the member's bytes do not have the length and CRC the zip's directory states")
        return data


class _File:
    """One picture: its zip, its member and the name errors call it by."""

    def __init__(self, z: _Zip, info: ZipInfo):
        self.zip, self.info = z, info
        self.name = f"{z.url}::{info.filename}"

    def size(self) -> tuple[int, int]:
        """(height, width) from the file's header; a file this snippet does not read raises. A PNG's header is
        its first 29 bytes; a TIFF's tags may follow its pixels, so a TIFF member is read (and inflated) whole."""
        head = self.zip.head(self.info, PNG_HEAD)
        if head[:8] == PNG:
            return _png_size(head, self.name)
        if head[:4] not in TIFF:
            raise ValueError(f"{self.name} is neither a PNG nor a TIFF: its first bytes are {head[:8]!r}")
        with _tiff(self.zip.read(self.info), self.name) as tif:
            return _tiff_size(tif, self.name)

    def pixels(self, ignore_alpha: bool) -> np.ndarray:
        """The picture decoded whole: (height, width, 3) uint8, R, G, B as stored. A fourth sample is left out when
        it is 255 on every pixel or the binding says to ignore it, and raises otherwise."""
        data = self.zip.read(self.info)
        if data[:8] == PNG:
            h, w = _png_size(data, self.name)
            img, fourth = np.asarray(imagecodecs.png_decode(data)), "alpha"
        elif data[:4] in TIFF:
            with _tiff(data, self.name) as tif:
                h, w = _tiff_size(tif, self.name)
                page, series = tif.pages[0], tif.series[0]
                img = np.asarray(tif.asarray(series=0))
                axes = "".join(a for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX")
                img = img.reshape([n for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX"])
                img = img.transpose([axes.index(a) for a in "YXS"])     # separate sample planes (SYX) to YXS
                extra = [int(e) for e in page.extrasamples]
                fourth = f"fourth sample (ExtraSamples: {EXTRA.get(extra[0], extra[0]) if extra else 'not stated'})"
        else:
            raise ValueError(f"{self.name} is neither a PNG nor a TIFF: its first bytes are {data[:8]!r}")
        # a fourth sample is the file's own, or one the PNG decoder makes for a file that names a transparent colour
        if img.dtype != DTYPE or img.ndim != 3 or img.shape[:2] != (h, w) or img.shape[2] not in (3, 4):
            raise ValueError(f"{self.name}: a picture of {h}x{w} decoded as {img.dtype} {img.shape}; this snippet "
                             "reads 8-bit pictures of 3 or 4 samples a pixel")
        if img.shape[2] == 4 and not ignore_alpha:
            alpha = img[:, :, 3]
            clear = alpha != 255
            if clear.any():
                rows, cols = np.flatnonzero(clear.any(axis=1)), np.flatnonzero(clear.any(axis=0))
                raise ValueError(
                    f"{self.name}: {int(clear.sum())} of the picture's {alpha.size} pixels ({clear.mean():.2%}) "
                    f"are not opaque: its {fourth} is {int(alpha[clear].min())}..{int(alpha[clear].max())} there "
                    f"({int((alpha == 0).sum())} pixels are 0), in rows {int(rows[0])}..{int(rows[-1])} and columns "
                    f"{int(cols[0])}..{int(cols[-1])} of {h}x{w}, over stored colour samples "
                    f"{int(img[:, :, :3][clear].min())}..{int(img[:, :, :3][clear].max())}. The fourth sample is "
                    "left out only where it is 255 on every pixel of a picture: this snippet returns R, G and B "
                    "and has no way to say which pixels a file does not show. params.alpha: ignore reads the "
                    "stored R, G, B of every pixel as they are, whatever the fourth sample says")
        return img[:, :, :3]


def _png_size(head: bytes, name: str) -> tuple[int, int]:
    """(height, width) from a PNG's IHDR, for an RGB picture of 8 bits a sample, with alpha or without. Grey,
    palette and 16-bit files raise."""
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    bits, colour = head[24], head[25]
    if colour not in (2, 6) or bits != 8:
        raise ValueError(f"{name} is a PNG of {PNG_COLOURS.get(colour, f'colour type {colour}')}, {bits} bits a "
                         "sample; this snippet reads RGB pictures of 8 bits a sample, with alpha or without (PNG "
                         f"colour types 2 and 6). {GREY_READER} reads grey PNGs of 8 or 16 bits")
    return height, width


def _tiff(data: bytes, name: str) -> tifffile.TiffFile:
    """The member's bytes as a TIFF; bytes that start like a TIFF and are none raise with the file's name."""
    try:
        return tifffile.TiffFile(BytesIO(data))
    except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
        raise ValueError(f"{name} starts like a TIFF but cannot be read as one: {e}") from e


def _tiff_size(tif: tifffile.TiffFile, name: str) -> tuple[int, int]:
    """(height, width) of a TIFF that holds one RGB picture of 8 bits a sample, 3 or 4 samples a pixel; any other
    TIFF raises and says what the file holds."""
    if not len(tif.pages) or not len(tif.series):       # a file cut short after its header
        raise ValueError(f"{name} starts like a TIFF but holds no image")
    page, series = tif.pages[0], tif.series[0]
    axes = "".join(a for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX")
    dtype, samples = np.dtype(series.dtype), int(page.samplesperpixel)
    what = (f"a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the first with axes {series.axes!r} "
            f"{tuple(series.shape)}, {dtype.name} samples, {samples} a pixel, photometric {page.photometric!r}")
    if len(tif.pages) != 1 or len(tif.series) != 1 or sorted(axes) != sorted("YXS"):
        grey = f". {GREY_READER} reads one grey plane per file" if axes == "YX" and len(tif.pages) == 1 else ""
        raise ValueError(f"{name}: {what}; this snippet reads one colour picture per file, a single page with "
                         f"axes YXS (or SYX, the samples in separate planes){grey}")
    if dtype != DTYPE or int(page.photometric) != 2 or samples not in (3, 4):
        raise ValueError(f"{name}: {what}; this snippet reads RGB pictures of 8 bits a sample only (photometric "
                         "RGB, 3 samples a pixel, or 4 with alpha)")
    sizes = dict(zip(series.axes, series.shape))
    return int(sizes["Y"]), int(sizes["X"])


def _run(index: np.ndarray) -> slice | np.ndarray:
    """An index array as a slice when it counts up by one (the usual region), else as it is."""
    if index.size == 1 or (index.size > 1 and index[1] - index[0] == 1):
        return slice(int(index[0]), int(index[-1]) + 1)
    return index


class _Canvas:
    axes = "zcyx"               # z is there for one picture too; c is R, G, B
    access = "plane"            # one file per z plane: any y/x region costs inflating and decoding that picture
    voxel_size_nm = None        # the files of one array need not share a pixel size, and a plane has one grid
    dtype = DTYPE

    def __init__(self, files: list[_File], canvas: tuple[int, int], measured: bool, ignore_alpha: bool):
        self._files = files                             # one per z plane
        self._canvas, self._measured, self._ignore_alpha = canvas, measured, ignore_alpha
        self.shape = (len(files), CHANNELS, *canvas)
        self._last: tuple[int, np.ndarray] | None = None    # the last picture decoded

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # each axis as the indices it takes: an int gives a 0-d array (IndexError when out of range, like numpy)
        z, c, y, x = (np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape))
        planes, chans, rows, cols = z.ravel(), c.ravel(), y.ravel(), x.ravel()
        out = np.zeros((planes.size, chans.size, rows.size, cols.size), DTYPE)
        for i, k in enumerate(planes.tolist()):
            img = self._picture(k)          # decoded whatever the region: its size says where the fill is
            (h, w), (H, W) = img.shape[:2], self._canvas
            top, left = (H - h) // 2, (W - w) // 2
            # the rows and columns asked for that lie in the picture: one run of the region, as it is a slice
            inside_y = np.flatnonzero((rows >= top) & (rows < top + h))
            inside_x = np.flatnonzero((cols >= left) & (cols < left + w))
            if not (inside_y.size and inside_x.size and chans.size):
                continue
            block = img[_run(rows[inside_y] - top)][:, _run(cols[inside_x] - left)][:, :, chans]
            out[i, :, inside_y[0]:inside_y[-1] + 1, inside_x[0]:inside_x[-1] + 1] = block.transpose(2, 0, 1)
        return out.reshape(z.shape + c.shape + y.shape + x.shape)

    def _picture(self, k: int) -> np.ndarray:
        """Picture k decoded whole, (h, w, 3); one larger than the canvas raises."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        file = self._files[k]
        img = file.pixels(self._ignore_alpha)
        (h, w), (H, W) = img.shape[:2], self._canvas
        if h > H or w > W:
            hint = ("the file changed since open" if self._measured else
                    "nothing is cropped, so give a canvas that holds the largest picture, or leave params.canvas "
                    "out and the snippet measures the largest height and width itself")
            raise ValueError(f"{file.name}: the picture is {h}x{w} (height x width), larger than the canvas {H}x{W}; "
                             f"{hint}")
        self._last = (k, img)
        return img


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
    return f"it holds {len(infos)} files: " + "; ".join(lines[:OFFER_MAX] + more)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    glob, key, canvas, alpha = (src.params.get(k) for k in ("glob", "key", "canvas", "alpha"))
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'images/*.tif', got {glob!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "without it the snippet measures the largest height and width itself")
    if alpha is not None and alpha != "ignore":
        raise ValueError(f"params.alpha is 'ignore' or absent, got {alpha!r}: without it a fourth sample is left "
                         "out where it is 255 on every pixel of a picture and raises otherwise; with 'ignore' it is "
                         "left out whatever it holds")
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
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the pictures, and params.glob the pictures "
                         "inside it")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the pattern "
                             "for the pictures inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    by_key: dict[Key, _File] = {}
    for url in urls:
        try:
            z = _Zip(url, io)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); a url names the zip that holds the pictures, and "
                             "params.glob the pictures inside it") from e
        infos = [i for i in z.zf.infolist() if not i.is_dir()]
        if glob is None:
            raise ValueError(f"params.glob is needed: a member name pattern such as 'images/*.tif' that picks the "
                             f"pictures of {url}; {_offer(infos)}")
        matched = sorted((i for i in infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not matched:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_offer(infos)}")
        for info in matched:
            file = _File(z, info)
            base = info.filename.rpartition("/")[2]
            if rx is None:
                k: Key = (base.rpartition(".")[0] or base,)
            else:
                m = rx.fullmatch(base)
                if m is None:
                    bases = sorted({i.filename.rpartition("/")[2] for i in matched})
                    more = f", ... ({len(bases)} in all)" if len(bases) > OFFER_MAX else ""
                    raise ValueError(f"params.key {key!r} does not match the base name {base!r} of {file.name}; "
                                     "it is matched against the whole base name of every file, extension included. "
                                     f"The base names params.glob matches: {', '.join(bases[:OFFER_MAX])}{more}")
                k = tuple(g or "" for g in m.groups())
            if k in by_key:
                raise ValueError(f"{by_key[k].name} and {file.name} have the same key {k}; "
                                 + ("params.key must tell the files of one array apart" if rx is not None else
                                    "without params.key the key is the base name without its extension"))
            by_key[k] = file
    files = [by_key[k] for k in sorted(by_key, key=_natural)]
    if canvas is not None:      # no picture is read: each is checked against the canvas when it is read
        return _Canvas(files, (canvas[0], canvas[1]), False, alpha == "ignore")
    # every picture's header, in the order the pictures lie in their zip: a range-read zip is then read front to back
    sizes = [f.size() for f in sorted(files, key=lambda f: (urls.index(f.zip.url), f.info.header_offset))]
    return _Canvas(files, (max(h for h, _ in sizes), max(w for _, w in sizes)), True, alpha == "ignore")
