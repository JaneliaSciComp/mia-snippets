"""One resolution level of an OME-Zarr v2 image (NGFF multiscales) at a plain HTTP(S) URL, optionally placed on
the voxel grid of another OME-Zarr v2 level by the two groups' coordinateTransformations.

The URL is a level array's directory or its `.zarray` object (`<image group>/s1/.zarray`). The group one directory
up names the array's axes, its voxel size and its position (`.zattrs` `multiscales`: `axes`, and the level's
`scale` and `translation`); the array itself needs no `.zattrs`. Chunk keys are derived from `.zarray`, so a store
with no directory index (an S3 bucket over https) works; a chunk object the server answers 404 for is an unwritten
chunk and reads as `fill_value`. With `params.grid` the array is presented on another level array's grid, at the
index the two translations put it: a label that is a crop of a much larger raw then has the raw's shape.
"""
import json
import zlib
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

AXES = "czyx"                                    # the axis names this snippet presents (no time axis)
CACHE_BYTES = 256 << 20                          # decoded chunks kept per array (most recently used)
SCALE_TOLERANCE = 1e-6                           # relative difference up to which two scales are the same
SHIFT_TOLERANCE = 1e-3                           # voxels a shift may be away from a whole number (decimal metadata)
NM_PER_UNIT = {"angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6, "centimeter": 1e7,
               "meter": 1e9}                     # NGFF (UDUNITS-2) names of the length units read
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
}


class _Level:
    """One `datasets` entry of a multiscale: its path, and scale and translation per axis as the group states
    them (dataset transformations first, then the multiscale's own). None where the entry does not give them."""

    def __init__(self, path: str, rank: int, transforms: list[object]):
        self.path = path
        scale, shift, found = [1.0] * rank, [0.0] * rank, False
        for listed in transforms:
            for tr in listed if isinstance(listed, list) else []:
                kind = tr.get("type") if isinstance(tr, dict) else None
                if kind not in ("scale", "translation"):
                    continue
                v = tr.get(kind)
                if (not isinstance(v, list) or len(v) != rank
                        or not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in v)):
                    scale, found = None, False
                    break
                if kind == "scale":
                    scale = [a * float(b) for a, b in zip(scale, v)]
                    shift = [a * float(b) for a, b in zip(shift, v)]
                    found = True
                else:
                    shift = [a + float(b) for a, b in zip(shift, v)]
            if scale is None:
                break
        ok = found and scale is not None and all(s > 0 for s in scale)
        self.scale: tuple[float, ...] | None = tuple(scale) if ok else None
        self.translation: tuple[float, ...] | None = tuple(shift) if ok else None

    def __str__(self) -> str:
        if self.scale is None or self.translation is None:
            return f"{self.path} (no usable scale)"
        return f"{self.path} scale {_fmt(self.scale)} translation {_fmt(self.translation)}"


class _Meta:
    """`.zarray` of one level array, and its axes, units and levels from the group's `.zattrs` multiscales."""

    def __init__(self, io: IO, url: str, what: str):
        self.url = _array_url(url)
        meta = _json(io, f"{self.url}/.zarray")
        if meta is None:
            raise FileNotFoundError(f"{what} {self.url}/.zarray not found (HTTP 404): the url must be a level array "
                                    "of an OME-Zarr v2 image (<image group>/s0 or <image group>/s0/.zarray), not "
                                    "the group and not a Zarr v3 array (zarr.json)")
        if meta.get("zarr_format") != 2:
            raise ValueError(f"{self.url}: zarr_format {meta.get('zarr_format')!r}, this snippet reads Zarr v2")
        self.shape = tuple(int(n) for n in meta["shape"])
        self.chunks = tuple(int(n) for n in meta["chunks"])
        if not self.shape or len(self.chunks) != len(self.shape) or min(self.chunks) < 1:
            raise ValueError(f"{self.url}: shape {self.shape} with chunks {self.chunks}")
        self.stored = np.dtype(meta["dtype"])       # as in the chunks, byte order included
        if self.stored.kind not in "biuf":
            raise ValueError(f"{self.url}: dtype {meta['dtype']!r} is not a plain bool, integer or float type")
        if meta.get("filters"):
            raise ValueError(f"{self.url}: filters {meta['filters']!r} are not supported")
        compressor = meta.get("compressor")
        if compressor is not None and compressor.get("id") not in DECODERS:
            raise ValueError(f"{self.url}: compressor {compressor.get('id')!r} is not one of {sorted(DECODERS)}")
        self.decode: Callable[[bytes], bytes] | None = DECODERS[compressor["id"]] if compressor else None
        self.order: str = meta.get("order", "C")
        if self.order not in ("C", "F"):
            raise ValueError(f"{self.url}: order {self.order!r}")
        self.separator: str = meta.get("dimension_separator") or "."
        fill = meta.get("fill_value")
        self.fill = np.zeros((), self.stored.newbyteorder("="))[()] if fill is None else \
            np.array(float(fill) if isinstance(fill, str) else fill).astype(self.stored.newbyteorder("="))[()]
        self.group, _, self.path = self.url.rpartition("/")
        self.axes, self.units, self.levels = _multiscale(io, self.group, self.path, len(self.shape))
        self.level = next(lv for lv in self.levels if lv.path == self.path)

    def voxel_nm(self) -> dict[str, float] | None:
        """The level's scale in nm per spatial axis; None without a scale or a length unit this snippet knows."""
        if self.level.scale is None:
            return None
        voxel = {a: s * NM_PER_UNIT.get(str(u), 0.0) for a, s, u in zip(self.axes, self.level.scale, self.units)
                 if a in "zyx"}
        return voxel if voxel and all(v > 0 for v in voxel.values()) else None

    def offered(self) -> str:
        """The levels of this array's group, for an error that names the choices."""
        return f"levels of {self.group} (axes {self.axes}): " + "; ".join(str(lv) for lv in self.levels)


class _OmeZarrArray:
    def __init__(self, io: IO, meta: _Meta, grid: _Meta | None):
        self._io, self._m = io, meta
        self.axes = meta.axes
        self.dtype = meta.stored.newbyteorder("=")
        self._shift = (0,) * len(meta.shape)        # index of this array's voxel 0 on the presented grid
        self.shape: tuple[int, ...] = meta.shape
        if grid is not None:
            self._shift, self.shape = _placement(meta, grid), grid.shape
        size, chunk = dict(zip(meta.axes, meta.shape)), dict(zip(meta.axes, meta.chunks))
        whole_plane = grid is None and all(chunk[a] >= size[a] for a in "yx")
        self.access = "plane" if whole_plane else "chunk"
        self.voxel_size_nm: dict[str, float] | None = meta.voxel_nm()
        self._missing: set[str] = set()             # chunk keys the server answered 404 for
        self._cache: dict[str, np.ndarray] = {}     # decoded chunks, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sels = [region.get(a, slice(None)) for a in self.axes]
        picks = [range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for s, n in zip(sels, self.shape)]     # an int out of range raises IndexError, like numpy
        if any(len(p) == 0 for p in picks):
            block = np.empty([len(p) for p in picks], self.dtype)
        else:
            lo = [min(p[0], p[-1]) for p in picks]
            hi = [max(p[0], p[-1]) + 1 for p in picks]
            block = self._box(lo, hi)
            for i, p in enumerate(picks):
                if p.step != 1:
                    block = np.take(block, np.asarray(p) - lo[i], axis=i)
        return block[tuple(slice(None) if isinstance(s, slice) else 0 for s in sels)]

    def _box(self, lo: list[int], hi: list[int]) -> np.ndarray:
        """Voxels [lo, hi) of the presented grid; whatever lies outside the stored array is fill_value."""
        m = self._m
        out = np.full([h - l for l, h in zip(lo, hi)], m.fill, self.dtype)
        # the same box in the stored array's own index, clipped to its extent
        a_lo = [max(l - s, 0) for l, s in zip(lo, self._shift)]
        a_hi = [min(h - s, n) for h, s, n in zip(hi, self._shift, m.shape)]
        if any(h <= l for l, h in zip(a_lo, a_hi)):
            return out                              # wholly outside the stored array: no request
        spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(a_lo, a_hi, m.chunks)]
        for idx in np.ndindex(*[len(s) for s in spans]):
            cidx = [s[i] for s, i in zip(spans, idx)]
            chunk = self._chunk(cidx)
            if chunk is None:
                continue
            src, dst = [], []
            for k, c, l, h, s, o in zip(cidx, m.chunks, a_lo, a_hi, self._shift, lo):
                start, stop = max(l, k * c), min(h, (k + 1) * c)        # in the stored array's index
                src.append(slice(start - k * c, stop - k * c))
                dst.append(slice(start + s - o, stop + s - o))
            out[tuple(dst)] = chunk[tuple(src)]
        return out

    def _chunk(self, cidx: list[int]) -> np.ndarray | None:
        """One decoded chunk (always the full chunk shape, as Zarr v2 stores it), or None when it was never written."""
        m = self._m
        key = m.separator.join(str(k) for k in cidx)
        if key in self._missing:
            return None
        if key in self._cache:
            self._cache[key] = self._cache.pop(key)     # most recently used last
            return self._cache[key]
        data = _body(self._io, f"{m.url}/{key}")
        if data is None:
            self._missing.add(key)
            return None
        if m.decode is not None:
            data = m.decode(data)
        if len(data) != int(np.prod(m.chunks)) * m.stored.itemsize:
            raise ValueError(f"{m.url}/{key}: {len(data)} bytes decoded, a {m.stored} chunk of {m.chunks} holds "
                             f"{int(np.prod(m.chunks)) * m.stored.itemsize}")
        chunk = np.frombuffer(data, m.stored).reshape(m.chunks, order=m.order).astype(self.dtype, copy=False)
        self._cache[key] = chunk
        while len(self._cache) > 1 and sum(c.nbytes for c in self._cache.values()) > CACHE_BYTES:
            del self._cache[next(iter(self._cache))]
        return chunk


def _fmt(values: tuple[float, ...]) -> str:
    return "[" + ", ".join(f"{v:.10g}" for v in values) + "]"


def _array_url(url: str) -> str:
    """The array directory's url without a trailing slash, from the directory url or its `.zarray` url."""
    url = url.rstrip("/")
    return url[:-len("/.zarray")] if url.endswith("/.zarray") else url


def _body(io: IO, url: str) -> bytes | None:
    """The whole object, or None when the server says 404 (in a Zarr store: this key was never written)."""
    try:
        try:
            with io.open(url) as fh:
                return fh.read()
        except NeedsFetch:      # no Content-Length, or a server without Range: stage the object whole
            return io.fetch(url).read_bytes()
    except Exception as e:      # io raises its HTTP client's status error; 404 is the only status read as absence
        if getattr(getattr(e, "response", None), "status_code", None) == 404:
            return None
        raise


def _json(io: IO, url: str) -> dict | None:
    data = _body(io, url)
    if data is None:
        return None
    doc = json.loads(data)
    if not isinstance(doc, dict):
        raise ValueError(f"{url} is not a JSON object")
    return doc


def _multiscale(io: IO, group: str, path: str, rank: int) -> tuple[str, list[str | None], list[_Level]]:
    """(axes, unit per axis, every level) of the multiscale in `group`/.zattrs whose `datasets` name `path`."""
    attrs = _json(io, f"{group}/.zattrs")
    if attrs is None:
        raise FileNotFoundError(f"{group}/.zattrs not found (HTTP 404): the url must be a level array directly "
                                f"inside an OME-Zarr v2 image group, and {group} has no group attributes")
    multiscales = attrs.get("multiscales")
    listed = [ms for ms in multiscales if isinstance(ms, dict)] if isinstance(multiscales, list) else []
    paths: list[str] = []
    for ms in listed:
        datasets = [ds for ds in ms.get("datasets") or [] if isinstance(ds, dict)]
        names = [str(ds.get("path")).strip("/") for ds in datasets]
        paths += names
        if path in names:
            axes, units = _axes(ms.get("axes"), rank, group)
            levels = [_Level(n, rank, [ds.get("coordinateTransformations"), ms.get("coordinateTransformations")])
                      for n, ds in zip(names, datasets)]
            return axes, units, levels
    raise ValueError(f"{group}/.zattrs has no multiscales dataset with path {path!r}: the url must be a level array "
                     f"directly inside an OME-Zarr v2 image group. This group's multiscales list the levels {paths}"
                     + ("" if paths else f" (its keys are {sorted(attrs)[:20]}: it is not an image group)"))


def _axes(listed: object, rank: int, group: str) -> tuple[str, list[str | None]]:
    """Axis letters in storage order and each axis's unit, from a multiscale's `axes` (NGFF 0.4 objects or 0.3
    names)."""
    items = listed if isinstance(listed, list) else []
    names = [str(a.get("name") if isinstance(a, dict) else a).lower() for a in items]
    units = [a.get("unit") if isinstance(a, dict) else None for a in items]
    if (len(names) != rank or any(n not in tuple(AXES) for n in names) or len(set(names)) != rank
            or not {"y", "x"} <= set(names)):
        raise ValueError(f"{group}/.zattrs multiscales axes {listed!r} are not {rank} distinct axes named c, z, y, x "
                         "with y and x among them (this snippet reads images without a time axis)")
    return "".join(names), units


def _world(meta: _Meta, grid: _Meta) -> tuple[list[float], list[float], list[float], list[float]]:
    """(scale, translation) of `meta`'s level and of `grid`'s, per axis in one unit: nm where both groups give a
    length unit this snippet knows, else the stated numbers, which both groups must then give in the same unit."""
    for m in (meta, grid):
        if m.level.scale is None:
            raise ValueError(f"params.grid needs a coordinateTransformations scale (one positive number per axis) "
                             f"for both levels; level {m.path!r} of {m.group} has none. {m.offered()}")
    factors = []
    for a, u, g in zip(meta.axes, meta.units, grid.units):
        if str(u) in NM_PER_UNIT and str(g) in NM_PER_UNIT:
            factors.append((NM_PER_UNIT[str(u)], NM_PER_UNIT[str(g)]))
        elif u == g:
            factors.append((1.0, 1.0))
        else:
            raise ValueError(f"axis {a}: {meta.group} gives unit {u!r}, params.grid {grid.group} gives {g!r}; the "
                             f"two cannot be compared (known length units: {sorted(NM_PER_UNIT)})")
    return ([s * f for s, (f, _) in zip(meta.level.scale, factors)],
            [t * f for t, (f, _) in zip(meta.level.translation, factors)],
            [s * f for s, (_, f) in zip(grid.level.scale, factors)],
            [t * f for t, (_, f) in zip(grid.level.translation, factors)])


def _placement(meta: _Meta, grid: _Meta) -> tuple[int, ...]:
    """Index on `grid` of `meta`'s voxel 0: (translation - grid translation) / scale per axis, from the two
    groups' multiscales for the two levels. The scales must be equal and the shift a whole number of voxels."""
    if meta.axes != grid.axes:
        raise ValueError(f"{meta.url} has axes {meta.axes}, params.grid {grid.url} has axes {grid.axes}; an array "
                         "is only placed on a grid with its own axes")
    scale, shift, g_scale, g_shift = _world(meta, grid)
    if any(abs(s - g) > SCALE_TOLERANCE * max(s, g) for s, g in zip(scale, g_scale)):
        same = [f"{a.path} with grid {b.path}" for a in meta.levels for b in grid.levels
                if a.scale is not None and b.scale is not None
                and all(abs(s - g) <= SCALE_TOLERANCE * max(s, g) for s, g in zip(a.scale, b.scale))]
        raise ValueError(f"level {meta.path!r} of {meta.group} has scale {_fmt(meta.level.scale)}, params.grid level "
                         f"{grid.path!r} of {grid.group} has {_fmt(grid.level.scale)}; an array is only placed on "
                         f"a grid of its own voxel size. Levels of equal stated scale: {same or 'none'}. "
                         f"{meta.offered()}. {grid.offered()}")
    voxels = [(t - g) / s for t, g, s in zip(shift, g_shift, scale)]
    if any(abs(v - round(v)) > SHIFT_TOLERANCE for v in voxels):
        raise ValueError(f"level {meta.path!r} of {meta.group} (translation {_fmt(meta.level.translation)}) is "
                         f"{_fmt(tuple(voxels))} voxels from params.grid level {grid.path!r} of {grid.group} "
                         f"(translation {_fmt(grid.level.translation)}) at scale {_fmt(meta.level.scale)}: not a "
                         f"whole number of voxels on every axis. {meta.offered()}. {grid.offered()}")
    return tuple(int(round(v)) for v in voxels)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"ome-zarr2-http-grid-i360 reads one level array, got {len(src.urls)} urls")
    meta = _Meta(io, src.urls[0], "url")
    grid = src.params.get("grid")
    if grid is not None and not isinstance(grid, str):
        raise ValueError(f"params.grid must be the url of an OME-Zarr v2 level array (<image group>/s0/.zarray), "
                         f"got {grid!r}")
    return _OmeZarrArray(io, meta, _Meta(io, grid, "params.grid") if grid is not None else None)
