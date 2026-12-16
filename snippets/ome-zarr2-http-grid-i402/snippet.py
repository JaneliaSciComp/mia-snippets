"""One resolution level of an OME-Zarr v2 image or label (NGFF multiscales) at a plain HTTP(S) URL, optionally
presented on the voxel grid of another level array by both groups' multiscales scale and translation.

The URL is a level array's directory or its `.zarray` object (`<group>/s0/.zarray`). The group one directory up
names the array's axes, its voxel size and where its voxel 0 lies (`.zattrs` `multiscales`: `axes`, and the level's
`coordinateTransformations` scale and translation). With `params.grid`, the url of another level array, the array
takes that array's shape along z, y and x: its voxel 0 sits at index (translation - grid translation) / scale, and
whatever lies outside its own extent reads as `fill_value`. That places a small annotated block on its raw's grid,
or presents the part of a raw that lies under such a block. Chunk keys are derived from `.zarray`, so a store with
no directory index (an S3 bucket over https) works; a chunk object the server answers 404 for is an unwritten chunk
and reads as `fill_value`.

A CellMap annotation (`.zattrs` `cellmap.annotation.annotation_type`) reserves a value for voxels that were not
annotated (`encoding.unknown`, 255). It is not an object id, so `params.unknown` says how it is read whenever the
file does not state that the array holds no such voxel.

Such an annotation also counts its absent voxels (`complement_counts`). An array whose counts say that no voxel
holds its class is an empty label, and is opened only when the binding says so (`params.empty`): the store writes
such an array also for a class that the block's `all` array does hold. `params.values` reads a class from an array
of class ids such as `all`: 1 where the stored value is one of those named, 0 elsewhere.
"""
import json
import zlib
from math import prod
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "ome-zarr2-http-grid-i402"
STORED_AXES = "tczyx"                            # the axis names an OME-Zarr image may have
SPATIAL = "zyx"
CACHE_BYTES = 128 << 20                          # decoded chunks kept per array (most recently used)
SCALE_TOLERANCE = 1e-6                           # relative difference up to which two voxel sizes are the same
SHIFT_TOLERANCE = 1e-3                           # voxels a placement may be away from a whole number of voxels
NM_PER_UNIT = {"angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6, "centimeter": 1e7,
               "meter": 1e9}                     # NGFF (UDUNITS-2) names of the length units read
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
}
UNKNOWN_CHOICES = ("absent", "keep")
EMPTY_CHOICE = "keep"
PROBE_BYTES = 16 << 20                           # largest coarsest level read whole to list its values in an error
LISTED = 64                                      # values or class names listed in an error

# (voxel size, position of the centre of voxel 0), both in nm per spatial axis; None when the multiscales does not
# give them in a length unit this snippet knows
Geometry = tuple[dict[str, float], dict[str, float]] | None


class _Level:
    """`.zarray` of one level array, and what the `multiscales` of its group say about it and its sibling levels."""

    def __init__(self, io: IO, url: str):
        self.url = _array_url(url)
        self.group, _, self.path = self.url.rpartition("/")
        meta = _json(io, f"{self.url}/.zarray")
        if meta is None:
            raise FileNotFoundError(f"{self.url}/.zarray not found (HTTP 404): the url must be a level array of an "
                                    f"OME-Zarr v2 group (<group>/s0 or <group>/s0/.zarray), not the group and not "
                                    f"a Zarr v3 array (zarr.json){_group_hint(io, self.url)}")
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
        self.group_attrs: dict = _json(io, f"{self.group}/.zattrs") or {}
        self.axes, self.levels = _multiscale(self.group_attrs, self.group, self.path, len(self.shape))
        self.geometry: Geometry = dict(self.levels)[self.path]


class _GridArray:
    def __init__(self, io: IO, level: _Level, shift: dict[str, int], sizes: dict[str, int] | None,
                 remap: tuple[int, int] | None, values: tuple[int, ...] | None):
        self._io, self._m = io, level
        own = dict(zip(level.axes, level.shape))
        self.axes = level.axes.replace("t", "")     # a t axis has length 1 here (open_array) and is not presented
        self.shape: tuple[int, ...] = tuple(sizes[a] if sizes and a in SPATIAL else own[a] for a in self.axes)
        self.dtype = level.stored.newbyteorder("=")
        chunk = dict(zip(level.axes, level.chunks))
        self.access = "plane" if sizes is None and all(chunk[a] >= own[a] for a in "yx") else "chunk"
        scale = level.geometry[0] if level.geometry else None
        self.voxel_size_nm: dict[str, float] | None = {a: scale[a] for a in self.axes if a in SPATIAL} if scale else None
        # per stored axis: the index on the presented grid of the stored array's voxel 0, and the presented length
        self._shift = [shift.get(a, 0) for a in level.axes]
        self._sizes = [1 if a == "t" else self.shape[self.axes.index(a)] for a in level.axes]
        self._remap = remap                         # (the file's code for unknown, the code it is read as)
        self._values = values                       # stored values read as 1, every other as 0; None: as stored
        self._missing: set[str] = set()             # chunk keys the server answered 404 for
        self._cache: dict[str, np.ndarray] = {}     # decoded chunks, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        """numpy-style selection of the presented array, one int or slice per axis; an int drops its axis."""
        sels: list[int | slice] = [0 if a == "t" else region.get(a, slice(None)) for a in self._m.axes]
        picks = [range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for s, n in zip(sels, self._sizes)]    # an int out of range raises IndexError, like numpy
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
        """Voxels [lo, hi) of the presented grid. Whatever lies outside the stored array, and every chunk that was
        never written, is fill_value; a box wholly outside the stored array costs no request. With `values`, the
        stored array reads 1 where it holds one of them and 0 elsewhere, and what lies outside it reads 0."""
        m = self._m
        out = np.full([h - l for l, h in zip(lo, hi)], m.fill if self._values is None else 0, self.dtype)
        first = [max(l - s, 0) for l, s in zip(lo, self._shift)]            # the box in stored indices, clipped
        last = [min(h - s, n) for h, s, n in zip(hi, self._shift, m.shape)]
        if any(a >= b for a, b in zip(first, last)):
            return out
        inside = tuple(slice(a + s - l, b + s - l) for a, b, s, l in zip(first, last, self._shift, lo))
        out[inside] = m.fill                        # what a chunk that was never written holds
        spans = [range(a // c, (b - 1) // c + 1) for a, b, c in zip(first, last, m.chunks)]
        for idx in np.ndindex(*[len(s) for s in spans]):
            cidx = [s[i] for s, i in zip(spans, idx)]
            chunk = self._chunk(cidx)
            if chunk is None:
                continue
            src, dst = [], []
            for k, c, a, b, l, s in zip(cidx, m.chunks, first, last, lo, self._shift):
                start, stop = max(a, k * c), min(b, (k + 1) * c)
                src.append(slice(start - k * c, stop - k * c))
                dst.append(slice(start + s - l, stop + s - l))
            out[tuple(dst)] = chunk[tuple(src)]
        if self._values is not None:
            out[inside] = np.isin(out[inside], self._values)
        if self._remap is not None:
            out[out == self._remap[0]] = self._remap[1]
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


def _datasets(attrs: dict) -> list[tuple[dict, list[dict]]]:
    """Every multiscale of a group's `.zattrs` with its datasets, leaving out whatever is not a JSON object."""
    multiscales = attrs.get("multiscales")
    found = []
    for ms in multiscales if isinstance(multiscales, list) else []:
        if isinstance(ms, dict):
            listed = ms.get("datasets")
            found.append((ms, [ds for ds in listed if isinstance(ds, dict)] if isinstance(listed, list) else []))
    return found


def _group_hint(io: IO, url: str) -> str:
    """For a url that is no array: the level arrays it holds, when it is an OME-Zarr group."""
    paths = [str(ds.get("path")) for _, datasets in _datasets(_json(io, f"{url}/.zattrs") or {}) for ds in datasets]
    return f". {url} is an OME-Zarr group; bind one of its level arrays: {', '.join(paths)}" if paths else ""


def _multiscale(attrs: dict, group: str, path: str, rank: int) -> tuple[str, list[tuple[str, Geometry]]]:
    """(axes in storage order, [(level path, its geometry)]) of the multiscale in the group's `.zattrs` whose
    `datasets` name the array directory `path`."""
    found = _datasets(attrs)
    for ms, datasets in found:
        paths = [str(ds.get("path")).strip("/") for ds in datasets]
        if path in paths:
            axes, units = _axes(ms.get("axes"), rank, group)
            return axes, [(p, _geometry(axes, units, [ds.get("coordinateTransformations"),
                                                      ms.get("coordinateTransformations")]))
                          for p, ds in zip(paths, datasets)]
    listed = [str(ds.get("path")) for _, datasets in found for ds in datasets]
    raise ValueError(f"{group}/.zattrs has no multiscales dataset with path {path!r} (it lists "
                     f"{', '.join(listed) or 'none'}): the url must be a level array directly inside an OME-Zarr "
                     f"v2 group")


def _axes(listed: object, rank: int, group: str) -> tuple[str, list[str | None]]:
    """Axis letters in storage order and each axis's unit, from a multiscale's `axes` (NGFF 0.4 objects, 0.3
    names; before 0.3 there is none and an image is tczyx)."""
    if listed is None and rank == 5:
        return STORED_AXES, [None] * 5
    items = listed if isinstance(listed, list) else []
    names = [str(a.get("name") if isinstance(a, dict) else a).lower() for a in items]
    units = [a.get("unit") if isinstance(a, dict) else None for a in items]
    if (len(names) != rank or any(n not in tuple(STORED_AXES) for n in names) or len(set(names)) != rank
            or not {"y", "x"} <= set(names)):
        raise ValueError(f"{group}/.zattrs multiscales axes {listed!r} are not {rank} distinct axes named "
                         f"t, c, z, y, x with y and x among them")
    return "".join(names), units


def _geometry(axes: str, units: list[str | None], transforms: list[object]) -> Geometry:
    """A level's voxel size and the position of its voxel 0 in nm per spatial axis: its own
    `coordinateTransformations` applied in the order listed, then the multiscale's. None when there is no scale,
    a transformation is malformed, a scale is not positive, or a spatial axis has no length unit read here."""
    scale, origin, scaled = [1.0] * len(axes), [0.0] * len(axes), False
    for listed in transforms:
        for tr in listed if isinstance(listed, list) else []:
            kind = tr.get("type") if isinstance(tr, dict) else None
            if kind not in ("scale", "translation"):
                continue
            v = tr.get(kind)
            if (not isinstance(v, list) or len(v) != len(axes)
                    or not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in v)):
                return None
            if kind == "scale":
                scale, origin, scaled = [a * b for a, b in zip(scale, v)], [a * b for a, b in zip(origin, v)], True
            else:
                origin = [a + b for a, b in zip(origin, v)]
    to_nm = {a: NM_PER_UNIT.get(str(u), 0.0) for a, u in zip(axes, units)}
    size = {a: s * to_nm[a] for a, s in zip(axes, scale) if a in SPATIAL}
    if not scaled or not all(v > 0 for v in size.values()):
        return None
    return size, {a: o * to_nm[a] for a, o in zip(axes, origin) if a in SPATIAL}


def _geometry_text(geometry: Geometry) -> str:
    if geometry is None:
        return "no scale in a known length unit"
    size, origin = geometry
    return (f"voxel {' '.join(f'{a} {size[a]:g}' for a in size)} nm, voxel 0 at "
            f"{' '.join(f'{a} {origin[a]:g}' for a in origin)} nm")


def _shift(geometry: Geometry, grid: Geometry) -> dict[str, float] | None:
    """Voxels from voxel 0 of a level with geometry `grid` to voxel 0 of one with `geometry`, per spatial axis; None
    when either has no geometry or the two differ in voxel size."""
    if geometry is None or grid is None:
        return None
    (size, origin), (grid_size, grid_origin) = geometry, grid
    if any(abs(size[a] - grid_size[a]) > SCALE_TOLERANCE * grid_size[a] for a in size):
        return None
    return {a: (origin[a] - grid_origin[a]) / size[a] for a in size}


def _whole(shift: dict[str, float]) -> bool:
    return all(abs(v - round(v)) <= SHIFT_TOLERANCE for v in shift.values())


def _fits(level: _Level, grid: _Level) -> str:
    """For an error: the levels of the two groups, and the pairs of them that share a voxel grid."""
    def sizes(lv: _Level) -> str:
        return ", ".join(f"{p} {' '.join(f'{a} {v:g}' for a, v in g[0].items()) if g else 'no scale'}"
                         for p, g in lv.levels)

    pairs = [f"{p} on {q}" for p, g in level.levels for q, h in grid.levels
             for shift in [_shift(g, h)] if shift is not None and _whole(shift)]
    return (f"Voxel sizes in nm: {level.group} has {sizes(level)}; {grid.group} has {sizes(grid)}. Levels of the "
            f"first that lie on the voxel grid of a level of the second: {', '.join(pairs) or 'none'}")


def _placement(level: _Level, grid: _Level) -> dict[str, int]:
    """Per spatial axis, the index on `grid` of `level`'s voxel 0: (translation - grid translation) / scale, which
    has to be a whole number of voxels on a grid of the same voxel size."""
    spatial = [a for a in level.axes if a in SPATIAL]
    if sorted(spatial) != sorted(a for a in grid.axes if a in SPATIAL):
        raise ValueError(f"{level.url} has axes {level.axes}, params.grid {grid.url} has {grid.axes}; an array is "
                         f"placed on a grid with the same spatial axes")
    for lv in (level, grid):
        if lv.geometry is None:
            raise ValueError(f"params.grid needs a scale (and its translation) in one of the units "
                             f"{', '.join(NM_PER_UNIT)} for every spatial axis of both arrays; the multiscales of "
                             f"{lv.group}/.zattrs give none for {lv.path!r}")
    shift = _shift(level.geometry, grid.geometry)
    if shift is None:
        raise ValueError(f"{level.url} ({_geometry_text(level.geometry)}) and params.grid {grid.url} "
                         f"({_geometry_text(grid.geometry)}) differ in voxel size; an array is placed only on a "
                         f"grid of its own voxel size, never resampled. {_fits(level, grid)}")
    if not _whole(shift):
        raise ValueError(f"{level.url} ({_geometry_text(level.geometry)}) lies "
                         f"{' '.join(f'{a} {v:g}' for a, v in shift.items())} voxels from voxel 0 of params.grid "
                         f"{grid.url} ({_geometry_text(grid.geometry)}), which is not a whole number of voxels: "
                         f"the two levels are on different grids, and nothing is rounded or resampled. "
                         f"{_fits(level, grid)}")
    whole = {a: round(v) for a, v in shift.items()}
    sizes, grid_sizes = dict(zip(level.axes, level.shape)), dict(zip(grid.axes, grid.shape))
    if any(whole[a] >= grid_sizes[a] or whole[a] + sizes[a] <= 0 for a in spatial):
        raise ValueError(f"{level.url} ({level.axes} {list(level.shape)}) would start at index "
                         f"{' '.join(f'{a} {whole[a]}' for a in spatial)} of params.grid {grid.url} ({grid.axes} "
                         f"{list(grid.shape)}): the two do not overlap, so nothing of it could be read")
    return whole


def _annotation(io: IO, level: _Level) -> dict | None:
    """The CellMap annotation attributes of a level array: its own `.zattrs` `cellmap.annotation` (which adds
    `complement_counts`, how many voxels hold each reserved value), else its group's."""
    for attrs in (_json(io, f"{level.url}/.zattrs") or {}, level.group_attrs):
        cellmap = attrs.get("cellmap")
        annotation = cellmap.get("annotation") if isinstance(cellmap, dict) else None
        if isinstance(annotation, dict) and isinstance(annotation.get("annotation_type"), dict):
            return annotation
    return None


def _code(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _unknown(level: _Level, annotation: dict | None, choice: object) -> tuple[int, int] | None:
    """(the file's code for unknown, the code it is read as) when `params.unknown` has such voxels read as absent,
    else None. Raises, saying what the file's annotation_type gives, when the choice is needed and missing, is
    not one of the choices, or is made for an array whose attributes reserve no value for unknown."""
    kind = annotation["annotation_type"] if annotation else {}
    encoding = kind.get("encoding") if isinstance(kind.get("encoding"), dict) else {}
    unknown, absent = _code(encoding.get("unknown")), _code(encoding.get("absent"))
    if unknown is None:
        if choice is not None:
            raise ValueError(f"params.unknown is set, but neither {level.url}/.zattrs nor {level.group}/.zattrs "
                             f"has a cellmap.annotation.annotation_type whose encoding reserves a value for "
                             f"'unknown' (annotation_type: {json.dumps(kind) if kind else 'none'}): every value "
                             f"of this array is read as stored; leave params.unknown out")
        return None
    counts = annotation.get("complement_counts") if annotation else None
    count = _code(counts.get("unknown")) if isinstance(counts, dict) else None
    says = (f"{level.url} is a CellMap annotation: class_name {annotation.get('class_name')!r}, annotation_type "
            f"{kind.get('type')!r}, encoding {json.dumps(encoding)}, complement_counts "
            f"{json.dumps(counts) if isinstance(counts, dict) else 'not stated for this level'}. The value "
            f"{unknown} marks voxels that were not annotated; it is not an object id and not a class")
    choices = (f"params.unknown: 'absent' reads them as {absent if absent is not None else 'the absent code'}, "
               f"'keep' reads them as stored ({unknown})")
    if choice is None:
        if count == 0:
            return None                             # the file says there is no such voxel: nothing to decide
        raise ValueError(f"{says}. This array {'holds ' + str(count) if count else 'may hold'} such voxels, so "
                         f"set {choices}")
    if choice not in UNKNOWN_CHOICES:
        raise ValueError(f"params.unknown must be one of {list(UNKNOWN_CHOICES)}, got {choice!r}. {says}. With "
                         f"{choices}")
    if choice == "absent":
        if absent is None:
            raise ValueError(f"params.unknown 'absent' needs an 'absent' code in the encoding. {says}")
        return unknown, absent
    return None


def _stated_empty(io: IO, level: _Level, annotation: dict) -> tuple[str, dict, int] | None:
    """(the level array that says so, its complement_counts, its number of voxels) when the store states that no
    voxel of a CellMap annotation holds its class: the counts of the level bound, else those of the first level
    the multiscales lists (full resolution, which the others were made from), give every voxel as absent or
    unknown. None when the counts are not stated or leave voxels over."""
    where, counts, voxels = level.url, annotation.get("complement_counts"), prod(level.shape)
    if not isinstance(counts, dict):
        first = level.levels[0][0]
        if first == level.path:
            return None
        where = f"{level.group}/{first}"
        cellmap = (_json(io, f"{where}/.zattrs") or {}).get("cellmap")
        full = cellmap.get("annotation") if isinstance(cellmap, dict) else None
        counts = full.get("complement_counts") if isinstance(full, dict) else None
        meta = _json(io, f"{where}/.zarray") if isinstance(counts, dict) else None
        shape = meta.get("shape") if meta else None
        if not isinstance(shape, list) or not all(_code(n) is not None for n in shape):
            return None
        voxels = prod(shape)
    absent = _code(counts.get("absent"))
    if absent is None or absent + (_code(counts.get("unknown")) or 0) != voxels:
        return None
    return where, counts, voxels


def _empty(io: IO, level: _Level, annotation: dict | None, choice: object) -> None:
    """Raises unless `params.empty` is 'keep' exactly when the store states that this annotation holds its class
    on no voxel; the error says what is stated and where the block's other annotation is."""
    stated = _stated_empty(io, level, annotation) if annotation else None
    if stated is None:
        if choice is not None:
            raise ValueError(f"params.empty is set, but the store does not state that {level.url} is empty: it "
                             f"has no cellmap.annotation complement_counts (its own, or those of "
                             f"{level.group}/{level.levels[0][0]}) that give every voxel as absent; leave "
                             f"params.empty out")
        return
    if choice == EMPTY_CHOICE:
        return
    where, counts, voxels = stated
    crop = level.group.rpartition("/")[0]
    raise ValueError(f"{'params.empty must be ' + repr(EMPTY_CHOICE) + f', got {choice!r}. ' if choice is not None else ''}"
                     f"{level.url} is a CellMap annotation of class {annotation.get('class_name')!r} that the "
                     f"store states to be empty: {where}/.zattrs complement_counts {json.dumps(counts)} of "
                     f"{voxels} voxels, so no voxel holds the class and the label is 0 everywhere. That is right "
                     f"where the block was annotated for the class and has none of it. The store writes such an "
                     f"array as well for a class whose voxels are only in the block's array of class ids "
                     f"({crop}/all), which then is the annotation to bind: look at that array (bind it with "
                     f"params.values '?', the error lists its values) and at the raw before choosing. Set "
                     f"params.empty: {EMPTY_CHOICE!r} to read this array as it is, an empty label, or bind "
                     f"{crop}/all with params.values, the values of the class")


def _offers(io: IO, level: _Level) -> str:
    """For an error about `params.values`: the values the array can hold, those its coarsest level holds, and
    the class names its block states."""
    info = np.iinfo(level.stored) if level.stored.kind in "iu" else None
    says = [f"{level.url} is {level.stored.name}" + (f", values {info.min} to {info.max}" if info else "")]
    coarse = level.levels[-1][0]
    lv = level if coarse == level.path else _Level(io, f"{level.group}/{coarse}")
    if prod(lv.shape) * lv.stored.itemsize <= PROBE_BYTES:
        ids, counts = np.unique(_GridArray(io, lv, {}, None, None, None)._box([0] * len(lv.shape), list(lv.shape)),
                                return_counts=True)
        listed = ", ".join(f"{i} ({n} voxels)" for i, n in zip(ids.tolist()[:LISTED], counts.tolist()))
        says.append(f"the coarsest level of its group, {coarse} ({lv.axes} {list(lv.shape)}), holds the values "
                    f"{listed}{' ... (cut)' if len(ids) > LISTED else ''}; a value on few voxels of a finer level "
                    f"may be missing there")
    else:
        says.append(f"the coarsest level of its group, {coarse} ({lv.axes} {list(lv.shape)}), is too large to be "
                    f"read for its values")
    crop = level.group.rpartition("/")[0]
    cellmap = (_json(io, f"{crop}/.zattrs") or {}).get("cellmap") if crop.count("/") > 2 else None
    block = cellmap.get("annotation") if isinstance(cellmap, dict) else None
    names = block.get("class_names") if isinstance(block, dict) else None
    if isinstance(names, list) and names:
        says.append(f"{crop}/.zattrs cellmap.annotation.class_names lists {len(names)} classes: "
                    f"{', '.join(str(n) for n in names[:LISTED])}{' ... (cut)' if len(names) > LISTED else ''}")
    says.append("the store does not state which value is which class: take the values of a class from a block of "
                "the same dataset in which the class has an array of its own, by comparing the two")
    return "; ".join(says)


def _values(io: IO, level: _Level, params: dict) -> tuple[int, ...] | None:
    """`params.values` as the stored values that are read as 1, or None without it. Raises, saying what the array
    offers, when it is not a list of distinct whole numbers the array's type can hold."""
    choice = params.get("values")
    if choice is None:
        return None
    for other in ("unknown", "empty"):
        if params.get(other) is not None:
            raise ValueError(f"params.values and params.{other} are both set: with values, every voxel whose "
                             f"stored value is not named reads as 0, so there is nothing for params.{other} to "
                             f"decide; leave it out")
    if level.stored.kind in "iu" and isinstance(choice, list) and choice and len(set(map(repr, choice))) == len(choice):
        info = np.iinfo(level.stored)
        if all(_code(v) is not None and info.min <= v <= info.max for v in choice):
            return tuple(choice)
    raise ValueError(f"params.values must be a list of distinct whole numbers that the array can hold (the stored "
                     f"values that make up one class, e.g. [3, 4]), got {choice!r}. {_offers(io, level)}")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one level array, got {len(src.urls)} urls")
    level = _Level(io, src.urls[0])
    if "t" in level.axes and level.shape[level.axes.index("t")] != 1:
        raise ValueError(f"{level.url} has {level.shape[level.axes.index('t')]} timepoints ({level.axes} "
                         f"{list(level.shape)}); this snippet reads arrays without a time axis, or with one of "
                         f"length 1")
    grid = src.params.get("grid")
    shift: dict[str, int] = {}
    sizes: dict[str, int] | None = None
    if grid is not None:
        if not isinstance(grid, str) or not grid:
            raise ValueError(f"params.grid must be the url of a level array of an OME-Zarr v2 group "
                             f"(<group>/s0/.zarray), got {grid!r}")
        on = _Level(io, grid)
        shift, sizes = _placement(level, on), dict(zip(on.axes, on.shape))
    values = _values(io, level, src.params)
    if values is not None:
        return _GridArray(io, level, shift, sizes, None, values)
    annotation = _annotation(io, level)
    remap = _unknown(level, annotation, src.params.get("unknown"))
    _empty(io, level, annotation, src.params.get("empty"))
    return _GridArray(io, level, shift, sizes, remap, None)
