"""A z stack of 8-bit PNG files, one file per z plane, that are separate files numbered in their names
(`Z00_<stack>_<...>.png`, `Z01_...`) on a host that lists no folder, such as media.githubusercontent.com (Git LFS).

What the first file is decides what the array is:

- RGB with alpha (colour type 6): a mask whose ALPHA sample is the annotation and whose R, G, B are a colour
  rendering of it. The array is `zyx` uint8: 1 where alpha >= `params.threshold` (on the 0-255 scale), else 0.
- RGB (colour type 2): the picture, `zcyx` uint8 with c = R, G, B, the samples unchanged.

The files are named by the first slice's url and `params.last`, the number of the last slice: the FIRST run of
digits of the file name is counted up to it with the same zero padding. Or by every url, ordered by that number.

Open reads the first file's header and asks the host, without reading a byte, whether the stack ends at `last`.
A read fetches and decodes the file of each plane it is asked for. See README.md.
"""
from __future__ import annotations

import re

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, HostNotAllowed, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33               # a PNG's signature (8 bytes) and its IHDR chunk (25)
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}    # IHDR colour types
NUMBER = re.compile(r"\d+")
NAMED = 5               # urls an error gives before its list is cut
LEVELS = (1, 2, 16, 64, 128, 192, 255)      # the thresholds whose masks the error of a missing threshold measures


def _cut(items: list[str]) -> str:
    return ", ".join(items[:NAMED]) + (f", ... ({len(items)} in all)" if len(items) > NAMED else "")


class _Name:
    """A slice file's url as `<before><number><after>`: the number is the first run of digits of the file name."""

    def __init__(self, url: str) -> None:
        if "::" in url:
            raise ValueError(f"{url}: a url is a plain PNG file here, one z slice; zip members and globs are not "
                             "read (the host lists no folder)")
        cut = url.rfind("/") + 1
        name = url[cut:].split("?", 1)[0]
        found = NUMBER.search(name)
        if found is None:
            raise ValueError(f"{url}: the file name {name!r} holds no number; a slice file carries its z number "
                             "as the first run of digits of its name, e.g. Z00_925f2aa0_confocal_mask.png")
        self.url = url
        self.before, self.after = url[:cut + found.start()], url[cut + found.end():]
        self.digits = found.group()
        self.number = int(self.digits)

    def at(self, number: int) -> str:
        """The url of slice `number`: as wide as this one's number, with leading zeros."""
        return f"{self.before}{number:0{len(self.digits)}d}{self.after}"

    def pattern(self) -> str:
        return f"{self.before}{'N' * len(self.digits)}{self.after}"


def _status(error: Exception) -> int | None:
    return getattr(getattr(error, "response", None), "status_code", None)


def _there(io: IO, url: str) -> bool | None:
    """Whether the host has the file: one size request, no bytes. None where the job cannot ask (a job that
    reads from its cache alone knows the files it holds and no others)."""
    many = getattr(io, "read_many", None)
    try:
        if many is not None:
            return many([(url, 0, 0)])[0] is not None
        io.open(url).close()
        return True
    except HostNotAllowed:
        return None
    except NeedsFetch:
        return True
    except Exception as e:
        if _status(e) in (404, 410):
            return False
        raise


def _probe(io: IO, first: _Name) -> str:
    """What the host holds of the series, for the error of a `last` that does not fit: the number of the last
    file, found by asking for the numbers 1, 2, 4, ... after the first until one is not there, then between."""
    def has(k: int) -> bool:
        return _there(io, first.at(first.number + k)) is True

    if not has(1):
        return f"the host holds no {first.at(first.number + 1)}: the stack is the one file, without params.last"
    low, high = 1, 2            # file `low` after the first is there; `high` is the first one asked that is not
    while has(high):
        low, high = high, high * 2
        if high > 1 << 20:
            return "the files go on beyond a million"
    while high - low > 1:
        mid = (low + high) // 2
        low, high = (mid, high) if has(mid) else (low, mid)
    return (f"counting up from {first.url} until a file is not there gives last: {first.number + low} "
            f"({low + 1} files, the last {first.at(first.number + low)})")


def _files(urls: tuple[str, ...], last: object, io: IO) -> list[str]:
    """The slice files in z order: counted from the one url up to `last`, or the urls given, by their numbers."""
    if not urls:
        raise ValueError("the binding gives no url: the first slice file's url with params.last, or every slice's")
    names = [_Name(url) for url in urls]
    first = names[0]
    if last is None:
        names.sort(key=lambda n: n.number)
        twice = [f"{a.url} and {b.url}" for a, b in zip(names, names[1:]) if a.number == b.number]
        if twice:
            raise ValueError(f"two urls carry the same slice number (the first run of digits of the file name "
                             f"orders the slices): {_cut(twice)}")
        if len(names) == 1 and _there(io, first.at(first.number + 1)) is True:
            raise ValueError(f"{first.url} is one slice and the host holds {first.at(first.number + 1)} as well: "
                             f"set params.last to the number of the last slice file; {_probe(io, first)}")
        return [n.url for n in names]
    if isinstance(last, bool) or not isinstance(last, int):
        raise ValueError(f"params.last must be a whole number, the number of the last slice file, got {last!r}")
    if len(names) != 1:
        raise ValueError(f"params.last counts up from one url, the first slice; got {len(names)} urls "
                         f"({_cut([n.url for n in names])}). Give the first slice alone, or leave last out")
    if last <= first.number or (len(str(last)) > len(first.digits) and first.digits.startswith("0")):
        raise ValueError(f"params.last {last} does not fit {first.url}, slice number {first.number} written with "
                         f"{len(first.digits)} digit(s) (files {first.pattern()}): the url is the first slice and "
                         f"last the number of the last one, above it and no wider than the padding; "
                         f"{_probe(io, first)}")
    end, after = _there(io, first.at(last)), _there(io, first.at(last + 1))
    if end is False or after is True:
        what = f"{first.at(last)} is not there" if end is False else f"{first.at(last + 1)} is there as well"
        raise ValueError(f"params.last {last} does not fit: {what}; {_probe(io, first)}")
    return [first.at(n) for n in range(first.number, last + 1)]


def _header(data: bytes, url: str) -> tuple[int, int, int, int]:
    """(height, width, bits a sample, colour type) from the IHDR chunk, the first 33 bytes of a PNG."""
    if data[:8] != PNG:
        raise ValueError(f"{url} is not a PNG file: "
                         + (f"it starts {data[:8]!r}" if data else "it is empty (0 bytes)"))
    if len(data) < HEAD or data[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG signature and no IHDR chunk after it ({len(data)} bytes)")
    w, h = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if h == 0 or w == 0:
        raise ValueError(f"{url}: a PNG whose header states {h}x{w} (height x width), no picture")
    return h, w, data[24], data[25]


def _kind(bits: int, colour: int) -> str:
    return f"{bits}-bit {COLOURS.get(colour, f'colour type {colour}')}"


def _first(io: IO, url: str) -> tuple[int, int, int, int]:
    """The header of the first file, by a range read where the host serves one."""
    try:
        try:
            with io.open(url) as fh:
                data = fh.read(HEAD)
        except NeedsFetch:
            with open(io.fetch(url), "rb") as fh:
                data = fh.read(HEAD)
    except Exception as e:
        if _status(e) in (404, 410):
            raise ValueError(f"{url} is not there (HTTP {_status(e)}): the url is the first slice file, as the "
                             "host spells it") from e
        raise
    return _header(data, url)


def _offer(io: IO, url: str) -> str:
    """What the first file's alpha holds, for the error of a threshold that is missing or does not fit: the one
    file is decoded for it."""
    rgba = np.asarray(imagecodecs.png_decode(io.fetch(url).read_bytes()))
    if rgba.ndim != 3 or rgba.shape[2] != 4:
        return f"{url} decodes to {rgba.shape}, without an alpha sample"
    alpha = rgba[..., 3]
    values = np.unique(alpha)
    shown = ", ".join(map(str, values.tolist())) if len(values) <= 8 else \
        f"{len(values)} distinct values from {int(values[0])} to {int(values[-1])}"
    coloured = rgba[..., :3].max(axis=2) > 0
    same = "exactly" if np.array_equal(coloured, alpha > 0) else "not"
    parts = ", ".join(f"{t}: {float((alpha >= t).mean()):.6f}" for t in LEVELS)
    return (f"the alpha of {url} holds {shown}; the fraction of pixels a threshold keeps is {parts}; its R, G, B "
            f"are nonzero on {float(coloured.mean()):.6f} of the pixels, {same} where alpha > 0. threshold 1 "
            "keeps every pixel with any alpha, 255 the opaque ones only")


class _Stack:
    """One PNG per z plane. The file of a plane is fetched when the plane is read; the last plane decoded is
    kept, so the patches and channels of one plane cost one decoding."""
    access = "plane"            # a PNG's rows are one deflate stream: any box of a plane costs its file
    voxel_size_nm = None        # these PNGs state no pixel size (a pHYs chunk, where one is, is a print density)
    dtype = np.dtype(np.uint8)

    def __init__(self, io: IO, files: list[str], head: tuple[int, int, int, int], threshold: int | None) -> None:
        self._io, self._files, self._head, self._threshold = io, files, head, threshold
        h, w = head[:2]
        if threshold is None:
            self.axes, self.shape = "zcyx", (len(files), 3, h, w)
        else:
            self.axes, self.shape = "zyx", (len(files), h, w)
        self._kept: tuple[int, np.ndarray] | None = None

    def url(self, k: int) -> str:
        return self._files[k]

    def _plane(self, k: int) -> np.ndarray:
        if self._kept is not None and self._kept[0] == k:
            return self._kept[1]
        url, (h, w, bits, colour) = self._files[k], self._head
        try:
            data = self._io.fetch(url).read_bytes()
        except Exception as e:
            if _status(e) in (404, 410):
                raise ValueError(f"{url} (plane {k}) is not there (HTTP {_status(e)}): the series has a gap, and "
                                 "this snippet reads slices numbered without one") from e
            raise
        head = _header(data, url)
        if head[2:] != (bits, colour):
            raise ValueError(f"{url} (plane {k}) is a {_kind(*head[2:])} PNG, the first file ({self._files[0]}) "
                             f"a {_kind(bits, colour)} one"
                             + ("; a mask is read from the alpha sample, which this file does not have"
                                if self._threshold is not None else "") + ". The files of one array are of one kind")
        if head[:2] != (h, w):
            raise ValueError(f"{url} (plane {k}) is {head[0]}x{head[1]} (height x width), the first file "
                             f"({self._files[0]}) {h}x{w}; the slices of one stack are of one size, and nothing is "
                             "cropped or padded")
        samples = 3 if self._threshold is None else 4
        tile = np.asarray(imagecodecs.png_decode(data))
        if tile.shape != (h, w, samples) or tile.dtype != self.dtype:      # e.g. a tRNS chunk on an RGB file
            raise ValueError(f"{url} (plane {k}): a {_kind(bits, colour)} PNG of {h}x{w} by its header, decoded as "
                             f"{tile.dtype} {tile.shape}, not uint8 ({h}, {w}, {samples})")
        if self._threshold is None:
            plane = np.ascontiguousarray(np.moveaxis(tile, 2, 0))
        else:
            plane = (tile[..., 3] >= self._threshold).astype(np.uint8)
        self._kept = (k, plane)
        return plane

    def _box(self, k: int, inner: tuple[int | slice, ...]) -> np.ndarray:
        plane = self._plane(k)
        box = plane[inner]
        return box if box.size == plane.size else box.copy()        # a view would keep the whole plane alive

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(axis, slice(None)) for axis in self.axes[1:])
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._box(range(self.shape[0])[z], inner)        # IndexError out of range, like numpy
        ks = list(range(self.shape[0])[z])
        if not ks:
            return np.empty((0, *self.shape[1:]), self.dtype)[(slice(None), *inner)]
        fetch_all = getattr(self._io, "fetch_all", None)
        if fetch_all is not None and len(ks) > 1:
            try:
                fetch_all([self._files[k] for k in ks])             # side by side; each plane then costs nothing
            except Exception as e:
                if _status(e) not in (404, 410):                    # a missing file is named below, by its plane
                    raise
        return np.stack([self._box(k, inner) for k in ks])


def open_array(src: Source, io: IO) -> Array:
    """Open the stack. Reads the first file's header and asks the host whether the stack ends where `last`
    says; no file is decoded before `read` (but for the error that states what a threshold would keep)."""
    threshold = src.params.get("threshold")
    files = _files(src.urls, src.params.get("last"), io)
    head = _first(io, files[0])
    h, w, bits, colour = head
    if bits != 8 or colour not in (2, 6):
        raise ValueError(f"{files[0]} is a {_kind(bits, colour)} PNG of {h}x{w} (height x width); this snippet "
                         "reads 8-bit RGB with alpha (a mask in the alpha sample, with params.threshold) and "
                         "8-bit RGB (the picture), no grey, palette or 16-bit files")
    if colour == 2:
        if threshold is not None:
            raise ValueError(f"{files[0]} is an 8-bit RGB PNG without an alpha sample: it is read as the picture "
                             f"(zcyx, c = R, G, B) and takes no params.threshold (got {threshold!r}). A mask is an "
                             "RGB-with-alpha file; is this the images/ url where the masks/ one was meant?")
        return _Stack(io, files, head, None)
    if isinstance(threshold, bool) or not isinstance(threshold, int) or not 1 <= threshold <= 255:
        said = ("params.threshold is needed" if threshold is None
                else f"params.threshold must be a whole number from 1 to 255, got {threshold!r}")
        raise ValueError(f"{said}: {files[0]} is an 8-bit RGB PNG with alpha, read as a mask that is 1 where alpha "
                         f">= threshold and 0 elsewhere; {_offer(io, files[0])}")
    return _Stack(io, files, head, threshold)
