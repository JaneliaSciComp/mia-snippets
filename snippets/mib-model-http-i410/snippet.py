"""The label volume of one Microscopy Image Browser (MIB) `.model` file.

A `.model` file is a MATLAB 7.3 MAT-file: an HDF5 file behind a 512-byte MATLAB header. MIB saves the variables
`mibModel` (the material id of every voxel), `modelMaterialNames`, `modelMaterialColors`, `BoundingBox`,
`modelVariable` and `modelType`. MATLAB writes an array with its dimensions reversed, so the model's
(height, width, depth) is the HDF5 dataset's (z, x, y); this snippet returns it as zyx. See README.md.
"""
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "mib-model-http-i410"
MODEL = "mibModel"           # the variable MIB saves the model under, unless `modelVariable` names another
ALL = "all"
SHOWN = 100                  # materials or root members listed in an error before it is cut
CUT = 80                     # characters of one name shown in an error
Sel = int | slice


class _Model:
    """`mibModel` as zyx (yx for a 2-D model): the ids as stored, or 1 where one material is and 0 elsewhere."""

    def __init__(self, f: h5py.File, ds: h5py.Dataset, flip_y: bool, material: int | None):
        self._f, self._ds, self._flip_y, self._material = f, ds, flip_y, material
        *depth, width, height = (int(n) for n in ds.shape)      # stored (z, x, y), or (x, y)
        self.axes = "zyx" if depth else "yx"
        self.shape = (*depth, height, width)
        self.dtype = np.dtype(np.uint8) if material is not None else np.dtype(ds.dtype).newbyteorder("=")
        self.voxel_size_nm = None       # BoundingBox gives lengths in a unit the file does not name
        self.access = "chunk" if ds.chunks else "plane"

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    def read(self, region: dict[str, Sel]) -> np.ndarray:
        size = dict(zip(self.axes, self.shape))
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"{NAME}: region names {unknown}, the array's axes are {self.axes!r}")
        plan = {a: _stored(region.get(a, slice(None)), size[a], a == "y" and self._flip_y) for a in self.axes}
        stored_axes = self.axes[:-2] + "xy"
        if all(plan[a][0].stop > plan[a][0].start for a in stored_axes):
            # h5py reads the hyperslab: of a chunked dataset only the chunks it crosses are inflated
            block = np.asarray(self._ds[tuple(plan[a][0] for a in stored_axes)])
        else:
            block = np.zeros([len(range(*plan[a][0].indices(size[a]))) for a in stored_axes], self._ds.dtype)
        block = block.swapaxes(-1, -2)                           # (.., x, y) -> (.., y, x)
        block = block[tuple(slice(None, None, -1) if plan[a][1] else slice(None) for a in self.axes)]
        block = block[tuple(0 if isinstance(region.get(a, slice(None)), (int, np.integer)) else slice(None)
                            for a in self.axes)]
        if self._material is not None:
            return np.asarray(block == self._material, dtype=np.uint8)
        return np.asarray(block, dtype=self.dtype, order="C")


def _stored(sel: Sel, n: int, flip: bool) -> tuple[slice, bool]:
    """One axis selection as (the ascending slice of the stored axis that holds it, whether what is read must be
    reversed to come in the order asked for). An int is a slice of one. `flip`: index i is stored at n - 1 - i."""
    if isinstance(sel, slice):
        picked = range(n)[sel]
    else:
        i = range(n)[sel]           # IndexError when out of range, like numpy
        picked = range(i, i + 1)
    if len(picked) == 0:
        return slice(0, 0, 1), False
    first, last, step = picked[0], picked[-1], picked.step
    if flip:
        first, last, step = n - 1 - first, n - 1 - last, -step
    if step < 0:
        return slice(last, first + 1, -step), True
    return slice(first, last + 1, step), False


def _show(text: str) -> str:
    return repr(text if len(text) <= CUT else text[:CUT] + "...")


def _text(ds: h5py.Dataset) -> str | None:
    """A MATLAB char array as a string; None for anything else. MATLAB stores it as UTF-16 code units in a
    uint16 dataset, and an empty one as its two dimensions with the attribute MATLAB_empty."""
    if _class(ds) != "char":
        return None
    if ds.attrs.get("MATLAB_empty"):
        return ""
    return np.asarray(ds[()]).astype("<u2").tobytes().decode("utf-16-le", "replace")


def _class(node: h5py.Dataset | h5py.Group) -> str:
    value = node.attrs.get("MATLAB_class", b"")
    return value.decode("ascii", "replace") if isinstance(value, bytes) else str(value)


def _members(f: h5py.File) -> str:
    """The file's variables for an error message: name, MATLAB class and stored shape of each."""
    out = []
    for name in sorted(f.keys())[:SHOWN]:
        node = f[name]
        what = f"{_class(node) or 'no MATLAB class'}"
        out.append(f"{name} ({what}, stored shape {list(node.shape)})" if isinstance(node, h5py.Dataset)
                   else f"{name} (group)")
    return ", ".join(out) + (f", ... ({len(f.keys())} in all)" if len(f.keys()) > SHOWN else "")


def _model(f: h5py.File) -> h5py.Dataset:
    """The dataset that holds the model: the variable `modelVariable` names, `mibModel` without it."""
    name = MODEL
    if isinstance(f.get("modelVariable"), h5py.Dataset):
        name = _text(f["modelVariable"]) or MODEL
    ds = f.get(name)
    if not isinstance(ds, h5py.Dataset):
        raise ValueError(f"{NAME}: the file has no model variable {name!r}, so it is not a MIB model file as MIB 2 "
                         f"saves it; it holds: {_members(f)}")
    if ds.attrs.get("MATLAB_empty"):
        raise ValueError(f"{NAME}: the model variable {name!r} is an empty array")
    if ds.dtype.kind not in "ui":
        raise ValueError(f"{NAME}: the model variable {name!r} is of MATLAB class {_class(ds)!r} (dtype {ds.dtype}), "
                         "and a model holds integer material ids")
    if ds.ndim not in (2, 3):
        raise ValueError(f"{NAME}: the model variable {name!r} is stored with shape {list(ds.shape)}, MATLAB's "
                         f"{list(ds.shape[::-1])}; this snippet reads a model of one volume (height, width, depth) "
                         "or one image (height, width), not a time series")
    return ds


def _names(f: h5py.File) -> list[str | None]:
    """The material names in id order (the first is id 1); None for an entry that is not text. `modelMaterialNames`
    is a MATLAB cell array: a dataset of object references to one char array each."""
    ds = f.get("modelMaterialNames")
    if not isinstance(ds, h5py.Dataset) or ds.attrs.get("MATLAB_empty"):
        return []
    if _class(ds) == "char":        # one name saved as text and not as a cell
        return [_text(ds)]
    if ds.dtype != h5py.ref_dtype:
        return []
    out: list[str | None] = []
    for ref in np.asarray(ds[()]).ravel().tolist():
        node = f[ref] if ref else None
        out.append(_text(node) if isinstance(node, h5py.Dataset) else None)
    return out


def _limit(f: h5py.File, ds: h5py.Dataset) -> int:
    """The largest id the model can hold: `modelType` (63, 255, 65535 or 4294967295), within the stored dtype."""
    top = int(np.iinfo(ds.dtype).max)
    kind = f.get("modelType")
    if isinstance(kind, h5py.Dataset) and kind.size == 1 and kind.dtype.kind in "uif":
        value = float(np.asarray(kind[()]).ravel()[0])
        if np.isfinite(value) and 1 <= value <= top:
            return int(value)
    return top


def _offer(names: list[str | None], limit: int) -> str:
    """What the file offers for params.material."""
    if not names:
        return f"the file names no materials (modelMaterialNames); the model can hold the ids 1..{limit}"
    listed = ", ".join(f"{i} {'(not text)' if n is None else _show(n)}" for i, n in enumerate(names[:SHOWN], 1))
    return (f"the model has {len(names)} material{'s' if len(names) != 1 else ''} (id name): {listed}"
            + (f", ... (the last is {len(names)})" if len(names) > SHOWN else "")
            + f"; it can hold the ids 1..{limit} (modelType)")


def _material(want: object, names: list[str | None], limit: int) -> int | None:
    """params.material as the id to select, None for 'all'. A name is matched exactly, before a number."""
    offer = _offer(names, limit)
    if want is None:
        raise ValueError(f"{NAME} needs params.material: '{ALL}' for the material id of every voxel as stored "
                         "(0 = no material), or one material by its name or its id for a mask of it (1 where it "
                         f"is, 0 elsewhere); {offer}")
    if isinstance(want, bool) or not isinstance(want, (str, int)):
        raise ValueError(f"params.material must be '{ALL}', a material's name or its id, got {want!r}; {offer}")
    if isinstance(want, str):
        hits = [i for i, n in enumerate(names, 1) if n == want]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise ValueError(f"params.material {want!r} is the name of materials {hits}; give the id of one; {offer}")
        if want == ALL:
            return None
        if not (want.isascii() and want.isdigit()):
            raise ValueError(f"params.material {want!r} is not '{ALL}', a material's name or its id; {offer}")
    number = int(want)
    if not 1 <= number <= (len(names) if names else limit):
        raise ValueError(f"params.material {want!r}: there is no material {number}; {offer}")
    return number


def _flip(want: object) -> bool:
    if not isinstance(want, bool):
        raise ValueError(f"{NAME} needs params.flip_y, true or false{'' if want is None else f', got {want!r}'}: "
                         "the model's row 0 is the top row of the image as MIB showed it. true when the raw the "
                         "label pairs with is an MRC file read in the order its rows are stored (MIB loads an MRC "
                         "volume with the first stored row at the bottom, so the model is upside down against the "
                         "stored rows); false when the raw's rows are read in the order MIB shows them (a TIFF)")
    return want


def _open(io: IO, url: str) -> h5py.File:
    try:
        fh: BinaryIO | None = io.open(url)
    except NeedsFetch:      # a deflated zip member, or a server without Range
        fh = None
    try:
        return h5py.File(fh, "r") if fh is not None else h5py.File(io.fetch(url), "r", locking=False)
    except OSError as e:
        if fh is None:
            with open(io.fetch(url), "rb") as staged:
                start = staged.read(24)
        else:
            fh.seek(0)
            start = fh.read(24)
        hint = (": a MATLAB 5 MAT-file, which is not HDF5; MIB saves a model as MATLAB 7.3"
                if start.startswith(b"MATLAB 5.0 MAT-file") else "")
        raise ValueError(f"{NAME}: {url} is not a MATLAB 7.3 MAT-file (HDF5); it starts with {start!r}{hint}") from e


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one .model file, got {len(src.urls)} urls")
    f = _open(io, src.urls[0])
    try:
        ds = _model(f)
        chosen: dict[str, int | bool | None] = {}
        problems = []       # both params in one error: each is chosen from what its message says
        for param, choose in (("material", lambda: _material(src.params.get("material"), _names(f), _limit(f, ds))),
                              ("flip_y", lambda: _flip(src.params.get("flip_y")))):
            try:
                chosen[param] = choose()
            except ValueError as e:
                problems.append(str(e))
        if problems:
            raise ValueError(" | ".join(problems))
        return _Model(f, ds, bool(chosen["flip_y"]), chosen["material"])
    except BaseException:
        f.close()
        raise
