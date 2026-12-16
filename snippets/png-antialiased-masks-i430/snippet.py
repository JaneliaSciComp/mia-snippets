"""One anti-aliased mask PNG per file, 8 or 16 bit, from plain URLs, zip members or files chosen by glob, stacked
along z: masks drawn as filled shapes on black and rendered with smooth edges, so that a pixel on an edge holds
the share of it that the shape covers instead of all or nothing. The first file's colour type says which of two
arrays this is, and every file of the array must be of that kind:

- grey, or grey with alpha: a binary mask. A pixel is 1 where its grey sample is at least `threshold` of full
  scale (half unless given) and 0 elsewhere, `uint8`.
- RGB, or RGB with alpha: an instance mask in which every object is filled with one flat colour. A pixel on an
  edge is a blend of its object's colour and black, and is no colour of its own: it goes to the adjoining flat
  colour when that colour covers at least `threshold` of it, and to the background otherwise. Each connected
  region of one flat colour then gets an id, 1, 2, ... in the order of the regions' first pixels (top row first,
  left to right); black is 0, `uint32`.

An alpha sample must be fully opaque and is left out. The array is one integer plane per file (`yx` / `zyx`) and
never the stored samples.

`open_array` reads the first file's header only; `read` fetches and decodes the files it needs, one file per z
plane, and decodes the whole plane, because a PNG is inflated from its start and an id depends on the regions
before it.
"""
import math
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEADER = 33                         # the signature (8 bytes) and the IHDR chunk (length 4, type 4, data 13, CRC 4)
LAYOUTS = {0: ("grey", 1, "mask"), 4: ("grey with alpha", 2, "mask"),           # IHDR colour type -> its name,
           2: ("RGB", 3, "instances"), 6: ("RGB with alpha", 4, "instances")}   # samples per pixel, what is read
DEPTHS = (8, 16)
SHOWN = 8                           # alpha values, or stray pixels, named in an error
STEPS = ((-1, 0), (1, 0), (0, -1), (0, 1))      # the four neighbours across an edge


def _threshold(value: object) -> float:
    if value is None:
        return 0.5
    if type(value) not in (int, float) or not 0 < value <= 1:
        raise ValueError(f"params.threshold must be a number above 0 and at most 1, the share of full scale (of a "
                         f"grey mask) or of a pixel that its object's colour covers (of a colour mask) from which "
                         f"a pixel belongs to the object; 0.5 without it. Got {value!r}")
    return float(value)


def _layout(head: bytes, url: str) -> tuple[int, int, int, int]:
    """(height, width, colour type, bit depth) from the first HEADER bytes of a PNG this snippet reads."""
    if head[:8] != PNG:
        raise ValueError(f"{url}: not a PNG file: header={head[:8]!r}")
    if len(head) < HEADER or head[8:16] != b"\x00\x00\x00\rIHDR":
        raise ValueError(f"{url}: PNG does not start with a 13-byte IHDR chunk")
    width, height, depth, colour = struct.unpack(">IIBB", head[16:26])
    if colour not in LAYOUTS or depth not in DEPTHS:
        raise ValueError(f"{url}: PNG colour type {colour}, bit depth {depth}; this snippet reads anti-aliased "
                         "masks of 8 or 16 bits: grey (colour type 0) and grey with alpha (4) as a binary mask, "
                         "RGB (2) and RGB with alpha (6) as an instance mask of one flat colour per object. A "
                         "palette mask (3) stores an index per pixel and has no blended edges")
    return height, width, colour, depth


def _describe(colour: int, depth: int) -> str:
    return f"{depth} bit {LAYOUTS[colour][0]} (read as {LAYOUTS[colour][2]})"


def _samples(data: bytes, url: str, layout: tuple[int, int, int, int]) -> np.ndarray:
    """The decoded file as (Y, X, 1) grey or (Y, X, 3) RGB samples, uint8 or uint16. An alpha sample must be
    opaque everywhere and is left out: what a transparent pixel of a mask means is not known here."""
    height, width, colour, depth = layout
    count = LAYOUTS[colour][1]
    a = np.asarray(imagecodecs.png_decode(data))
    if a.ndim == 2:
        a = a[:, :, None]
    if a.shape != (height, width, count) or a.dtype != np.dtype(f"uint{depth}"):
        raise ValueError(f"{url}: decoded to {a.dtype} {a.shape}, not uint{depth} {(height, width, count)} as its "
                         "header says")
    if count in (2, 4):
        alpha = a[:, :, -1]
        full = (1 << depth) - 1
        if int(alpha.min()) != full:
            values, counts = np.unique(alpha, return_counts=True)
            named = ", ".join(f"{int(v)} ({int(n)} px)" for v, n in zip(values[:SHOWN], counts[:SHOWN]))
            more = f" and {len(values) - SHOWN} more" if len(values) > SHOWN else ""
            raise ValueError(f"{url}: the alpha sample is not {full} everywhere: {named}{more}. This snippet reads "
                             "opaque masks; it does not decide whether a transparent pixel is background")
        a = a[:, :, :-1]
    return a


def _flat(key: np.ndarray) -> np.ndarray:
    """(Y, X) bool: the pixels that are not black and hold the colour of all eight of their neighbours, i.e. the
    inside of a flat region. An edge pixel is a blend that changes from pixel to pixel and is never one."""
    height, width = key.shape
    flat = np.zeros(key.shape, bool)
    if height < 3 or width < 3:
        return flat
    centre = key[1:-1, 1:-1]
    inside = centre != 0
    for dy in range(3):
        for dx in range(3):
            if (dy, dx) != (1, 1):
                inside &= centre == key[dy:height - 2 + dy, dx:width - 2 + dx]
    flat[1:-1, 1:-1] = inside
    return flat


def _beside(taken: np.ndarray) -> np.ndarray:
    """(Y, X) bool: the pixels with a neighbour across an edge in `taken`."""
    near = np.zeros(taken.shape, bool)
    near[1:] |= taken[:-1]
    near[:-1] |= taken[1:]
    near[:, 1:] |= taken[:, :-1]
    near[:, :-1] |= taken[:, 1:]
    return near


def _colour_regions(rgb: np.ndarray, threshold: float, url: str) -> np.ndarray:
    """(Y, X, 3) samples as (Y, X) int64: 0 for background, else 1 + the index of the flat colour a pixel belongs
    to.

    The flat colours are those of the pixels that equal all eight neighbours. From these pixels the regions grow
    one ring at a time across pixel edges. A pixel beside a region is compared with the flat colour of each
    neighbour: the colour's share `s` of the pixel is the least-squares fit of pixel = s * colour, the rest being
    black, which at an edge to the background is the part of the pixel that the object covers. A colour whose
    share is at least `threshold` can take the pixel, and of the colours that can, the pixel joins the one that
    leaves the smallest remainder: on a seam of two objects, the one it is more like. A pixel that no neighbour
    takes stays background. A bright pixel that no region ever reaches is not an edge of anything this snippet
    found, and raises."""
    height, width = rgb.shape[:2]
    full = int(np.iinfo(rgb.dtype).max)
    wide = rgb.astype(np.uint64)
    key = wide[:, :, 0] << 32 | wide[:, :, 1] << 16 | wide[:, :, 2]
    del wide
    index = np.zeros((height, width), np.int64)
    flat = _flat(key)
    colours = np.unique(key[flat])                  # sorted, never 0
    if len(colours):
        index[flat] = np.searchsorted(colours, key[flat]) + 1
        palette = np.stack([colours >> 32, colours >> 16 & 0xFFFF, colours & 0xFFFF], axis=1).astype(np.float64)
        norm = (palette * palette).sum(axis=1)
        free = (key != 0) & ~flat
        while True:
            ys, xs = np.nonzero(free & _beside(index > 0))
            if not len(ys):
                break
            pixel = rgb[ys, xs].astype(np.float64)
            best = np.zeros(len(ys), np.int64)
            best_rest = np.full(len(ys), np.inf)
            for dy, dx in STEPS:
                k = index[np.clip(ys + dy, 0, height - 1), np.clip(xs + dx, 0, width - 1)]  # past a border: itself
                colour = palette[k - 1]                                                     # (unused where k is 0)
                share = (pixel * colour).sum(axis=1) / norm[k - 1]
                rest = ((pixel - np.clip(share, 0.0, 1.0)[:, None] * colour) ** 2).sum(axis=1)
                better = (k > 0) & (share >= threshold) & (rest < best_rest)
                best[better], best_rest[better] = k[better], rest[better]
            join = best > 0
            if not join.any():
                break
            index[ys[join], xs[join]] = best[join]
            free[ys[join], xs[join]] = False
    cut = math.ceil(threshold * full)
    stray = (index == 0) & (rgb.max(axis=2) >= cut) & ~_beside(index > 0)
    n = int(np.count_nonzero(stray))
    if n:
        ys, xs = np.nonzero(stray)
        named = ", ".join(f"(y {int(y)}, x {int(x)}) {rgb[y, x].tolist()}" for y, x in zip(ys[:SHOWN], xs[:SHOWN]))
        more = f" and {n - SHOWN} more" if n > SHOWN else ""
        raise ValueError(f"{url}: {n} pixels with a sample of at least {cut} (threshold {threshold:g} of {full}) "
                         f"lie in or beside no flat colour region: {named}{more}. The file has {len(colours)} flat "
                         "colours (colours that fill a pixel and its eight neighbours). This snippet reads masks "
                         "whose objects are each filled with one flat colour on black, with blended edges; an "
                         "object too thin to hold a 3x3 block of its colour, a gradient, a drawn line or a "
                         "photograph is not that")
    return index


def _label(c: np.ndarray) -> np.ndarray:
    """(Y, X) integers, 0 the background, as (Y, X) uint32 ids: each region of one nonzero value whose pixels
    connect across edges gets an id of its own, 1, 2, ... in the order of the regions' first pixels (row by row,
    left to right).

    Runs of one value along a row are the nodes; a run is joined to each run of the same value directly below
    it, by union-find over the distinct run pairs, each tree rooted at its first run."""
    height, width = c.shape
    out = np.zeros((height, width), np.uint32)
    fg = c != 0
    start = fg.copy()                               # the first pixel of each run
    start[:, 1:] &= c[:, 1:] != c[:, :-1]
    n = int(np.count_nonzero(start))
    if n == 0:
        return out
    run = (np.cumsum(start.ravel(), dtype=np.int64) - 1).reshape(height, width)    # meaningful where fg
    same = fg[:-1] & (c[:-1] == c[1:])
    edges = np.unique(run[:-1][same] * n + run[1:][same])                          # upper run < lower run

    parent = list(range(n))
    for i, j in zip((edges // n).tolist(), (edges % n).tolist()):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        while parent[j] != j:
            parent[j] = parent[parent[j]]
            j = parent[j]
        if i < j:
            parent[j] = i
        elif j < i:
            parent[i] = j
    root = np.asarray(parent, np.int64)
    while True:                                     # every run to its tree's root
        up = root[root]
        if np.array_equal(up, root):
            break
        root = up
    ids = np.cumsum(root == np.arange(n), dtype=np.uint32)[root]       # roots numbered in run order, from 1
    out[fg] = ids[run[fg]]
    return out


class _MaskPlanes:
    def __init__(self, io: IO, urls: list[str], threshold: float):
        self._io, self._urls, self._threshold = io, urls, threshold
        self._last: tuple[int, np.ndarray] | None = None        # the last file decoded, as the plane it is read as
        height, width, colour, depth = _layout(self._head(urls[0]), urls[0])
        self._plane_shape = (height, width)                     # every file must match
        self._first = (colour, depth)
        self._kind = LAYOUTS[colour][2]
        # a mask is 0/1; the number of regions of an instance mask is not known before a file is read
        self.dtype = np.dtype(np.uint8 if self._kind == "mask" else np.uint32)
        self.axes = "zyx" if len(urls) > 1 else "yx"
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + self._plane_shape
        self.access = "plane"           # one file per z plane: any region of it costs the whole file
        self.voxel_size_nm = None       # a PNG's pHYs chunk describes print size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in "yx")
        if "z" not in self.axes:
            return self._plane(0)[idx]
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._urls))[sel])[idx]    # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """File k as (Y, X) 0/1 or instance ids."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url = self._urls[k]
        try:
            with self._io.open(url) as fh:
                data = fh.read()
        except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
            data = self._io.fetch(url).read_bytes()
        layout = _layout(data[:HEADER], url)
        if layout[:2] != self._plane_shape:
            raise ValueError(f"{url}: {layout[:2]} differs from the first file's {self._plane_shape} (y, x); all "
                             "files of one array must agree")
        if LAYOUTS[layout[2]][2] != self._kind:
            raise ValueError(f"{url}: {_describe(*layout[2:])}, but the first file, {self._urls[0]}, is "
                             f"{_describe(*self._first)}; one array is binary masks or instance masks, not both. "
                             "Bind the two kinds as separate labels")
        a = _samples(data, url, layout)
        if self._kind == "mask":
            cut = math.ceil(self._threshold * np.iinfo(a.dtype).max)
            plane = (a[:, :, 0] >= cut).astype(np.uint8)
        else:
            plane = _label(_colour_regions(a, self._threshold, url))
        self._last = (k, plane)
        return plane

    def _head(self, url: str) -> bytes:
        try:
            with self._io.open(url) as fh:
                return fh.read(HEADER)
        except NeedsFetch:
            with self._io.fetch(url).open("rb") as fh:
                return fh.read(HEADER)


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by name; other urls
    pass through. Binding order is kept across urls."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError("the urls name no file")
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def open_array(src: Source, io: IO) -> Array:
    threshold = _threshold(src.params.get("threshold"))
    return _MaskPlanes(io, _expand(src.urls, io), threshold)
