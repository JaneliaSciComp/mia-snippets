"""Several named 2-D variables of one MATLAB v5 MAT-file as one binary label: 1 where any of them is 1.

For masks that a file keeps as one variable each (BW1, BW2, ... drawn region by region) and that may overlap, so
that only their union is one array. The MAT-file is parsed here (level 5 format: a 128-byte header, then one
element per variable, each usually zlib-compressed), with numpy and the standard library only. A variable's rows
are y and its columns x.

`open_array` reads each variable's header: the file's first bytes and a few KiB where each variable starts. `read`
gets the bytes of the named variables only, each once, and inflates them as far as the region asked for needs: a
MAT-file stores columns first, so that is every column up to the region's last. What has been decoded is kept.
"""
import struct
import zlib
from pathlib import Path
from typing import Iterator, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAGIC = b"MATLAB 5.0 MAT-file"
HEADER = 128                        # descriptive text, subsystem offset, version, then the endian indicator
MI_INT8, MI_INT32, MI_UINT32, MI_MATRIX, MI_COMPRESSED = 1, 5, 6, 14, 15
STORED = {1: "i1", 2: "u1", 3: "<i2", 4: "<u2", 5: "<i4", 6: "<u4", 7: "<f4", 9: "<f8", 12: "<i8", 13: "<u8"}
NUMERIC = range(6, 16)              # the classes double, single and int8 to uint64
NAMES = {1: "cell", 2: "struct", 3: "object", 4: "char", 5: "sparse", 6: "double", 7: "single", 8: "int8",
         9: "uint8", 10: "int16", 11: "uint16", 12: "int32", 13: "uint32", 14: "int64", 15: "uint64",
         16: "function handle", 17: "opaque"}
OPAQUE = 17                         # the one class whose element has no dimensions before its name
COMPLEX, LOGICAL = 0x08, 0x02       # bits of the array flags' second byte
PEEK = 4096                         # bytes read where a variable starts, and inflated, for its name, class and size
SLICE = 1 << 20                     # compressed bytes given to zlib at a time
STEP = 16 << 20                     # bytes inflated at a time: how far a read may decode past what it needs


class _Var(NamedTuple):
    name: str
    mclass: int
    flags: int
    dims: tuple[int, ...]
    data: int           # offset of the real part's tag, from the start of the variable's miMATRIX element
    at: int             # offset in the file of the top-level element's body (after its 8-byte tag)
    nbytes: int         # that body's length
    compressed: bool    # the body is a zlib stream holding the miMATRIX element

    def describe(self) -> str:
        kind = NAMES.get(self.mclass, f"class {self.mclass}")
        return f"{self.name!r} ({'logical ' * bool(self.flags & LOGICAL)}{kind} {list(self.dims)})"


class _File:
    """Byte ranges of one file: by range requests, or from the staged file where ranges will not do."""

    def __init__(self, io: IO, url: str):
        self._io, self.url = io, url
        self._path: Path | None = None
        self.size = self._do(lambda fh: fh.seek(0, 2))

    def read(self, at: int, n: int) -> bytes:
        def get(fh) -> bytes:
            fh.seek(at)
            return fh.read(n)
        return self._do(get)

    def _do(self, work):
        if self._path is None:
            try:
                with self._io.open(self.url) as fh:
                    return work(fh)
            except NeedsFetch:      # a deflated zip member, or a server without Range: stage the whole file
                self._path = self._io.fetch(self.url)
        with self._path.open("rb") as fh:
            return work(fh)


def _tag(buf: bytes | memoryview, pos: int) -> tuple[int, int, int, int]:
    """(type, byte count, data offset, next element's offset) of the sub-element whose tag is at `pos`. A small
    element (1 to 4 data bytes) packs type and count into the first word and the data into the second."""
    word, = struct.unpack_from("<I", buf, pos)
    if word >> 16:
        if word >> 16 > 4:
            raise ValueError(f"a small data element of {word >> 16} bytes")
        return word & 0xFFFF, word >> 16, pos + 4, pos + 8
    n, = struct.unpack_from("<I", buf, pos + 4)
    return word, n, pos + 8, pos + 8 + n + (-n % 8)


def _header(buf: bytes | memoryview, at: int, nbytes: int, compressed: bool) -> _Var | None:
    """What a miMATRIX element says before its data: `buf` starts at its tag and need not hold all of it. None
    for an element without a name (an empty one, or an opaque object)."""
    mtype, n = struct.unpack_from("<II", buf, 0)
    if mtype != MI_MATRIX:
        raise ValueError(f"an element of type {mtype} where a miMATRIX ({MI_MATRIX}) belongs")
    if n == 0:
        return None
    t, n, start, pos = _tag(buf, 8)
    if t != MI_UINT32 or n != 8:
        raise ValueError(f"array flags of type {t} and {n} bytes, not miUINT32 and 8")
    word, = struct.unpack_from("<I", buf, start)
    mclass, flags = word & 0xFF, (word >> 8) & 0xFF
    if mclass == OPAQUE:
        return None
    t, n, start, pos = _tag(buf, pos)
    if t != MI_INT32 or n % 4:
        raise ValueError(f"dimensions of type {t} and {n} bytes, not miINT32")
    dims = struct.unpack_from(f"<{n // 4}i", buf, start)
    t, n, start, pos = _tag(buf, pos)
    if t != MI_INT8 or start + n > len(buf):
        raise ValueError(f"a name of type {t} and {n} bytes, not miINT8 within the first {len(buf)} bytes")
    return _Var(bytes(buf[start:start + n]).decode("latin-1"), mclass, flags, dims, pos, at, nbytes, compressed)


def _variables(src: _File) -> list[_Var]:
    """The named variables of a MAT-file, in file order, from the first PEEK bytes of each."""
    head = src.read(0, HEADER)
    if len(head) < HEADER or head[:len(MAGIC)] != MAGIC:
        raise ValueError(f"{src.url}: not a MATLAB v5 MAT-file: header={head[:20]!r} (a v7.3 file is HDF5, see "
                         "hdf5-zip-member)")
    if head[126:128] != b"IM":
        raise ValueError(f"{src.url}: endian indicator {head[126:128]!r}, not b'IM': a big-endian (b'MI') or "
                         "damaged MAT-file, which this snippet does not read")
    found, pos = [], HEADER
    while pos < src.size:
        try:
            buf = src.read(pos, 8 + PEEK)
            mtype, n = struct.unpack_from("<II", buf, 0)
            if pos + 8 + n > src.size:
                raise ValueError(f"its {n} bytes run past the end of the file ({src.size} bytes)")
            if mtype == MI_COMPRESSED:
                var = _header(zlib.decompressobj().decompress(buf[8:8 + n], PEEK), pos + 8, n, True)
            elif mtype == MI_MATRIX:
                var = _header(buf[:8 + n], pos + 8, n, False)
            else:
                raise ValueError(f"type {mtype}, neither miMATRIX ({MI_MATRIX}) nor miCOMPRESSED ({MI_COMPRESSED})")
        except (ValueError, struct.error, zlib.error) as e:
            raise ValueError(f"{src.url}: the element at byte {pos} is not a MAT v5 variable: {e}") from None
        if var is not None:
            found.append(var)
        pos += 8 + n        # top-level elements follow each other without padding
    return found


def _inflated(body: memoryview, compressed: bool) -> Iterator[bytes | memoryview]:
    """The miMATRIX element that `body` holds, in pieces of at most STEP bytes, inflated as they are asked for."""
    if not compressed:
        yield from (body[i:i + STEP] for i in range(0, len(body), STEP))
        return
    z = zlib.decompressobj()
    for i in range(0, len(body), SLICE):
        piece = body[i:i + SLICE]
        while not z.eof:
            out = z.decompress(piece, STEP)
            piece = z.unconsumed_tail
            if out:
                yield out
            if not piece and len(out) < STEP:   # this slice is used up and zlib holds nothing back
                break


class _Mask:
    """One variable while it is decoded: `advance(n)` ORs its first n values, in file order, into the union."""

    def __init__(self, src: _File, var: _Var, union: np.ndarray):
        self._src, self._var, self._union = src, var, union
        self._pieces: Iterator[bytes | memoryview] | None = None
        self._held = b""        # inflated bytes not used yet: the element before its data, later part of a value
        self._stored: np.dtype | None = None    # the type the values are stored in, known from the data's tag
        self._done = 0          # values taken so far

    def advance(self, upto: int) -> None:
        var = self._var
        if self._done >= upto:
            return
        try:
            if self._pieces is None:    # the variable's bytes, in one read: a long one is few requests, not many
                at, n = (var.at, var.nbytes) if var.compressed else (var.at - 8, var.nbytes + 8)
                self._pieces = _inflated(memoryview(self._src.read(at, n)), var.compressed)
            while self._done < upto:
                piece = next(self._pieces, None)
                if piece is None:
                    raise ValueError(f"its data ends after {self._done} of {self._union.size} values")
                self._take(piece)
        except (struct.error, zlib.error) as e:
            raise ValueError(f"{self._src.url}: variable {var.describe()} is damaged: {e}") from None
        except ValueError as e:
            raise ValueError(f"{self._src.url}: variable {var.describe()}: {e}") from None

    def _take(self, piece: bytes | memoryview) -> None:
        buf, count = memoryview(self._held + bytes(piece) if self._held else piece), self._union.size
        if self._stored is None:
            if len(buf) < self._var.data + 8:
                self._held = bytes(buf)
                return
            t, n, start, _ = _tag(buf, self._var.data)
            if t not in STORED:
                raise ValueError(f"its data is of type {t}, not a numeric type")
            self._stored = np.dtype(STORED[t])
            if n != count * self._stored.itemsize:
                raise ValueError(f"its data is {n} bytes of {self._stored}, not {count} values")
            buf = buf[start:]
        n = min(len(buf) // self._stored.itemsize, count - self._done)
        values = np.frombuffer(buf, self._stored, n)
        ones = values == 1
        if np.count_nonzero(ones) + np.count_nonzero(values == 0) != n:
            k = int(np.flatnonzero(~ones & (values != 0))[0])
            row, column = divmod(self._done + k, self._var.dims[0])[::-1]
            raise ValueError(f"it holds {values[k].item()!r} at row {row}, column {column}: not a mask, whose values are "
                             "0 and 1 (an image or a label of several ids is not read as a mask here)")
        part = self._union[self._done:self._done + n]
        np.bitwise_or(part, ones.view(np.uint8), out=part)
        self._done += n
        self._held = bytes(buf[n * self._stored.itemsize:]) if self._done < count else b""
        if self._done == count:
            self._pieces = None     # the variable is whole: its bytes are not needed again


class _Union:
    def __init__(self, src: _File, variables: list[_Var]):
        self._src, self._vars = src, variables
        self.axes, self.shape, self.dtype = "yx", tuple(int(d) for d in variables[0].dims), np.dtype("uint8")
        self.access = "plane"           # any region costs the columns before it, and what is decoded is kept
        self.voxel_size_nm = None       # a MAT-file has no calibration
        self._masks: list[_Mask] | None = None
        self._plane: np.ndarray | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        rows, columns = self.shape
        ys, xs = region.get("y", slice(None)), region.get("x", slice(None))
        if isinstance(xs, slice):
            wanted = range(columns)[xs]
            last = max(wanted[0], wanted[-1]) if wanted else -1
        else:
            last = range(columns)[xs]       # IndexError when out of range, like numpy
        if self._masks is None:             # the union in file order, columns first; zeros cost nothing untouched
            union = np.zeros(rows * columns, np.uint8)
            self._masks = [_Mask(self._src, var, union) for var in self._vars]
            self._plane = union.reshape((rows, columns), order="F")
        for mask in self._masks:
            mask.advance((last + 1) * rows)
        return np.ascontiguousarray(self._plane[ys, xs])


def _keys(params: dict, offers: str) -> list[str]:
    keys = params.get("keys")
    if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k for k in keys):
        raise ValueError(f"params.keys is required: the names of the variables whose union is the mask, as a list, "
                         f"e.g. [BW1, BW2] (got {keys!r}); {offers}")
    if len(set(keys)) != len(keys):
        raise ValueError(f"params.keys names a variable twice: {keys!r}")
    return keys


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(urls) != 1:
        raise ValueError(f"this snippet reads one MAT-file, and the urls name {len(urls)}: {urls[:20]}; several "
                         "files are several entries of the binding")
    file = _File(io, urls[0])
    found = _variables(file)
    offers = f"{file.url} holds {', '.join(v.describe() for v in found) or 'no variables'}"
    keys = _keys(src.params, offers)
    by_name = {v.name: v for v in found}
    if missing := [k for k in keys if k not in by_name]:
        raise ValueError(f"no variable {', '.join(map(repr, missing))}; {offers}")
    chosen = [by_name[k] for k in keys]
    for var in chosen:
        if var.mclass not in NUMERIC or var.flags & COMPLEX or len(var.dims) != 2 or min(var.dims) < 1:
            raise ValueError(f"variable {var.describe()} is not a real numeric 2-D array, which a mask is "
                             f"({'complex; ' * bool(var.flags & COMPLEX)}rows are y, columns x); {offers}")
    if len({v.dims for v in chosen}) > 1:
        raise ValueError(f"the variables of one mask must have one size, and these differ: "
                         f"{', '.join(v.describe() for v in chosen)}; {offers}")
    return _Union(file, chosen)
