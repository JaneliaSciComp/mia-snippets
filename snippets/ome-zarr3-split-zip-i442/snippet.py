"""One level array of an OME-Zarr 0.5 image (Zarr v3) whose store is a zip split into parts (`name.z01`,
`name.z02`, ..., `name.zip`).

The urls are the parts in order, the `.zip` that ends them last. The directory of a split zip is in its last
part and gives, for each member, the part its local header is in and the offset within that part; a member's
bytes run on into the next part where a part ends. `zipfile` (and with it `io.list` and `<zip>::<member>` urls)
refuses such an archive, so the directory is parsed here and every member is read by range from the part or
parts that hold it. A zip of one part is read the same way.

`params.array` names the array's directory inside the zip (`0` is the full resolution of a multiscale image).
Its chunks are members `<array>/c/<i>/<j>/<k>`, each one chunk or one shard (`sharding_indexed`): a shard's index
says where each inner chunk lies in the member, and a read asks for the inner chunks its region touches only.
The group one directory up names the axes and the voxel size (`attributes.ome.multiscales`). The array is
presented with its axes in the order c, z, y, x, whatever order the store keeps them in (x, y, z in the store
this was written for).

A read is many requests (a member's header, a shard's index, the inner chunks), and the host this was written
for is reached through a proxy that refuses a share of them. So the inner chunks of a read that lie near each
other in a shard are asked for together, and a request that still fails in transit after `io`'s own attempts is
tried again after a wait (WAITS), which costs only the blocks it did not get.
"""
import json
import re
import struct
import time
import zlib
from typing import BinaryIO, Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "ome-zarr3-split-zip-i442"
END, END64, LOCATOR64, CENTRAL, LOCAL = b"PK\x05\x06", b"PK\x06\x06", b"PK\x06\x07", b"PK\x01\x02", b"PK\x03\x04"
TAIL = 22 + 0xFFFF + 20                          # the longest end record (22 bytes, a comment) and the zip64 locator
STORED, DEFLATED = 0, 8
INFLATE = 1 << 30                                # the largest deflated member that is inflated (whole, in memory)
ORDER = "czyx"                                   # the order the axes are presented in
NM_PER_UNIT: dict[str, float] = {                # OME-Zarr space units (UDUNITS-2 names) this snippet converts
    "picometer": 1e-3, "angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6,
    "centimeter": 1e7, "decimeter": 1e8, "meter": 1e9,
}
DTYPES: dict[str, str] = {                       # Zarr v3 data_type -> numpy type code, without byte order
    "bool": "b1", "int8": "i1", "int16": "i2", "int32": "i4", "int64": "i8", "uint8": "u1", "uint16": "u2",
    "uint32": "u4", "uint64": "u8", "float16": "f2", "float32": "f4", "float64": "f8",
}
WHOLE: dict[str, Callable[[bytes], bytes]] = {   # compressors of a chunk
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
    "gzip": lambda b: zlib.decompress(b, 31),
}
FLOATS = {"NaN": float("nan"), "Infinity": float("inf"), "-Infinity": float("-inf")}
MISSING = 2**64 - 1                              # offset and length of an inner chunk the shard does not hold
CACHE_BYTES = 256 << 20                          # decoded chunks that are kept per array (most recently used)
INDEXES = 64                                     # shard indexes kept per array
GAP = 2 << 20                                    # inner chunks of a read this near in a member share a request
RUN = 32 << 20                                   # the most bytes of a member that are asked for at once
LISTED = 16                                      # arrays an error lists with their shapes
WAITS = (5.0, 15.0, 30.0, 60.0, 120.0, 120.0)    # seconds before each further try of a request that failed in transit
T = TypeVar("T")
PARTS = "the urls must be the archive's parts, complete and in order (.z01, .z02, ..., then the .zip)"

_CRC_TABLE: list[int] = []
for _i in range(256):
    for _ in range(8):
        _i = (_i >> 1) ^ (0x82F63B78 if _i & 1 else 0)
    _CRC_TABLE.append(_i)


def _crc32c(data: bytes) -> int:
    """CRC-32C (Castagnoli) of `data`, as the `crc32c` codec appends it (little endian) to a shard index."""
    crc = 0xFFFFFFFF
    for b in data:
        crc = _CRC_TABLE[(crc ^ b) & 0xFF] ^ (crc >> 8)
    return crc ^ 0xFFFFFFFF


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (a proxy's 502 to the CONNECT, a
    timeout, a connection dropped or cut inside a body) and 5xx/429 answers. Told by class name, since a snippet
    may not import the client."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    return "TransportError" in names or ("HTTPStatusError" in names and isinstance(status, int)
                                         and (status >= 500 or status == 429))


def _retry(step: Callable[[], T]) -> T:
    """`step()`, tried again after each of WAITS while it fails in transit; any other error (the byte cap, a
    host that is not allowed, a 404, NeedsFetch) is raised at once, and so is the failure of the last try. `io`
    keeps the 1 MiB blocks a read got before it failed, so a read tried again asks only for those it lacks."""
    for wait in WAITS:
        try:
            return step()
        except Exception as e:
            if not _transient(e):
                raise
            time.sleep(wait)
    return step()


class _Member(NamedTuple):
    name: str
    raw_name: bytes     # as the directory stores it: the local header must repeat it
    flags: int
    method: int
    crc: int
    stored: int         # bytes in the archive
    size: int           # bytes of content
    part: int           # index of the part the local header is in, from 0
    offset: int         # of the local header within that part


class _Zip:
    """A zip archive in one part, or split into several (`urls` in order, the part with the directory last)."""

    def __init__(self, urls: list[str], io: IO):
        self.urls, self._io = urls, io
        self._files: dict[int, BinaryIO] = {}
        self._sizes: dict[int, int] = {}
        self._starts: dict[str, tuple[int, int]] = {}       # member -> part and offset of its first data byte
        self._inflated: tuple[str, bytes] | None = None     # the last deflated member read
        self.members = self._directory()

    def _file(self, part: int) -> BinaryIO:
        if part not in self._files:
            try:
                self._files[part] = _retry(lambda: self._io.open(self.urls[part]))
            except NeedsFetch:      # a server that names no length: the part is staged whole
                self._files[part] = open(_retry(lambda: self._io.fetch(self.urls[part])), "rb")
        return self._files[part]

    def _length(self, part: int) -> int:
        if part not in self._sizes:
            self._sizes[part] = self._file(part).seek(0, 2)
        return self._sizes[part]

    def _read(self, part: int, offset: int, count: int) -> bytes:
        def ranged() -> bytes:
            f.seek(offset)
            return f.read(count)

        f = self._file(part)
        try:
            return _retry(ranged)
        except NeedsFetch:          # a server that ignores Range: the part is staged whole
            f = self._files[part] = open(_retry(lambda: self._io.fetch(self.urls[part])), "rb")
            return ranged()

    def at(self, part: int, offset: int, count: int) -> bytes:
        """`count` bytes from `offset` of part `part`, running on into the parts after it."""
        out = bytearray()
        while count:
            if part >= len(self.urls):
                raise ValueError(f"the zip's directory names bytes past the end of its last part "
                                 f"({self.urls[-1]}); {PARTS}")
            length = self._length(part)
            if offset >= length:
                part, offset = part + 1, offset - length
                continue
            data = self._read(part, offset, min(count, length - offset))
            if not data:
                raise OSError(f"{self.urls[part]}: no bytes at {offset} of {length}")
            out += data
            offset, count = offset + len(data), count - len(data)
        return bytes(out)

    def _directory(self) -> dict[str, _Member]:
        """The archive's members by name, from the directory at the end of its last part."""
        last = len(self.urls) - 1
        length = self._length(last)
        tail = self.at(last, max(0, length - TAIL), min(length, TAIL))
        i = tail.rfind(END)
        while i >= 0 and (i + 22 > len(tail) or i + 22 + struct.unpack_from("<H", tail, i + 20)[0] != len(tail)):
            i = tail.rfind(END, 0, i)
        if i < 0:
            raise ValueError(f"{self.urls[last]} does not end with a zip's end record, so it is not a zip, or not "
                             "the last part of one: a split zip's parts are named .z01, .z02, ... and the .zip, "
                             "which holds the directory and comes last in the urls")
        this, first, _, count, size, offset = struct.unpack_from("<4H2L", tail, i + 4)
        wide = i >= 20 and tail[i - 20:i - 16] == LOCATOR64  # more than 65535 members, or 4 GiB: the zip64 records
        if wide:
            part64, offset64, parts = struct.unpack_from("<LQL", tail, i - 16)
            this = max(parts - 1, part64) if this == 0xFFFF or parts > this + 1 else this
        if this + 1 != len(self.urls):
            raise ValueError(
                f"{self.urls[last]} is part {this + 1} of a zip that is split into {this + 1} parts, and "
                f"{len(self.urls)} {'url was' if last == 0 else 'urls were'} given. Give all {this + 1} in order: "
                f"the files beside it named .z01 to .z{this:02d}, then this one")
        if wide:
            record = self.at(part64, offset64, 56)
            if record[:4] != END64:
                raise ValueError(f"no zip64 end record at byte {offset64} of part {part64 + 1} of "
                                 f"{len(self.urls)}; {PARTS}")
            _, first, _, count, size, offset = struct.unpack_from("<2L4Q", record, 16)
        directory = self.at(first, offset, size)
        found: dict[str, _Member] = {}
        at = 0
        for _ in range(count):
            if directory[at:at + 4] != CENTRAL or at + 46 > len(directory):
                raise ValueError(f"{self.urls[last]}: the zip's directory is damaged at byte {at} of "
                                 f"{len(directory)}")
            (flags, method, _, _, crc, stored, inflated, n_name, n_extra, n_comment, part, _, _,
             where) = struct.unpack_from("<4H3L5H2L", directory, at + 8)
            raw_name = directory[at + 46:at + 46 + n_name]
            extra = directory[at + 46 + n_name:at + 46 + n_name + n_extra]
            at += 46 + n_name + n_extra + n_comment
            wide = _zip64_field(extra)      # the values that do not fit their fields, in this order
            if inflated == 0xFFFFFFFF:
                inflated, wide = struct.unpack_from("<Q", wide)[0], wide[8:]
            if stored == 0xFFFFFFFF:
                stored, wide = struct.unpack_from("<Q", wide)[0], wide[8:]
            if where == 0xFFFFFFFF:
                where, wide = struct.unpack_from("<Q", wide)[0], wide[8:]
            if part == 0xFFFF:
                part = struct.unpack_from("<L", wide)[0]
            name = raw_name.decode("utf-8" if flags & 0x800 else "cp437")
            found[name] = _Member(name, raw_name, flags, method, crc, stored, inflated, part, where)
        return found

    def _data(self, m: _Member) -> tuple[int, int]:
        """The part and the offset in it of the member's first data byte, after its local header."""
        if m.name not in self._starts:
            if m.flags & 1:
                raise ValueError(f"zip member {m.name} is encrypted")
            if m.method not in (STORED, DEFLATED):
                raise ValueError(f"zip member {m.name} is compressed by method {m.method}; stored and deflated "
                                 "members are read")
            where = f"byte {m.offset} of part {m.part + 1} ({self.urls[min(m.part, len(self.urls) - 1)]})"
            head = self.at(m.part, m.offset, 30)
            if head[:4] != LOCAL:
                raise ValueError(f"zip member {m.name}: no local header at {where}; {PARTS}")
            n_name, n_extra = struct.unpack_from("<2H", head, 26)
            name = self.at(m.part, m.offset + 30, n_name)
            if name != m.raw_name:
                raise ValueError(f"zip member {m.name}: the header at {where} is that of {name!r}; {PARTS}")
            self._starts[m.name] = m.part, m.offset + 30 + n_name + n_extra
        return self._starts[m.name]

    def read(self, m: _Member, start: int = 0, count: int | None = None) -> bytes:
        """`count` bytes from `start` of the member's content, or all that follow `start`. A stored member is
        read by range; a deflated one is inflated whole (the last one is kept). Whatever is read whole is checked
        against the directory's length and CRC."""
        count = m.size - start if count is None else count
        if start < 0 or count < 0 or start + count > m.size:
            raise ValueError(f"zip member {m.name}: bytes {start} to {start + count} are not within its {m.size}")
        part, offset = self._data(m)
        if m.method == STORED:
            data = self.at(part, offset + start, count)
            if count == m.size and zlib.crc32(data) != m.crc:
                raise ValueError(f"zip member {m.name}: CRC {zlib.crc32(data):08x}, where the directory says "
                                 f"{m.crc:08x}; {PARTS}")
            return data
        if self._inflated is None or self._inflated[0] != m.name:
            if max(m.size, m.stored) > INFLATE:
                raise ValueError(f"zip member {m.name} is deflated to {m.stored} bytes from {m.size}: it would "
                                 f"have to be inflated whole, and members over {INFLATE} bytes are not")
            try:
                data = zlib.decompressobj(-15).decompress(self.at(part, offset, m.stored), m.size + 1)
            except zlib.error as e:
                raise ValueError(f"zip member {m.name}: its bytes do not inflate ({e}); {PARTS}") from None
            if len(data) != m.size or zlib.crc32(data) != m.crc:
                raise ValueError(f"zip member {m.name}: {len(data)} bytes with CRC {zlib.crc32(data):08x}, where "
                                 f"the directory says {m.size} bytes with CRC {m.crc:08x}; {PARTS}")
            self._inflated = m.name, data
        return self._inflated[1][start:start + count]

    def json(self, name: str) -> dict:
        doc = json.loads(self.read(self.members[name]))
        if not isinstance(doc, dict):
            raise ValueError(f"zip member {name} is not a JSON object")
        return doc


def _zip64_field(extra: bytes) -> bytes:
    """The data of the zip64 field (id 1) among a directory entry's extra fields, or nothing."""
    at = 0
    while at + 4 <= len(extra):
        kind, length = struct.unpack_from("<2H", extra, at)
        if kind == 1:
            return extra[at + 4:at + 4 + length]
        at += 4 + length
    return b""


def _natural(key: str) -> list[int | str]:
    """A sort key that puts `2` before `10`: the runs of digits in `key` compare as numbers."""
    return [int(t) if i % 2 else t for i, t in enumerate(re.split(r"(\d+)", key))]


def _offered(archive: _Zip, arrays: list[str]) -> str:
    """The arrays of the zip as an error lists them: directory, axes, shape as stored and type of the first
    LISTED (each costs reading its zarr.json), the directories of the rest."""
    if not arrays:
        return ("none (no <dir>/zarr.json member: not a Zarr v3 store"
                + (", but it has .zarray members: Zarr v2" if any(n.endswith(".zarray") for n in archive.members)
                   else "") + ")")
    lines = []
    for a in arrays[:LISTED]:
        try:
            meta = archive.json(f"{a}/zarr.json" if a else "zarr.json")
            names = meta.get("dimension_names")
            lines.append(f"'{a}' ({''.join(map(str, names)) + ' ' if isinstance(names, list) else ''}"
                         f"{meta.get('shape')} {meta.get('data_type')})")
        except (ValueError, KeyError, OSError):
            lines.append(f"'{a}'")
    rest = arrays[LISTED:]
    return "; ".join(lines) + (f"; and {len(rest)} more: {', '.join(rest[:200])}" if rest else "")


class _Meta:
    """`zarr.json` of one array inside the zip, and what the group above it says: axes and voxel size."""

    def __init__(self, archive: _Zip, array: object):
        names = archive.members
        nodes = {n[:-len("zarr.json")].rstrip("/") for n in names if n == "zarr.json" or n.endswith("/zarr.json")}
        parents = {n[:i] for n in nodes for i, ch in enumerate(n) if ch == "/"} | ({""} if nodes - {""} else set())
        arrays = sorted(nodes - parents, key=_natural)      # the nodes with no node below them
        if array is None and len(arrays) == 1:
            array = arrays[0]
        if array is None or isinstance(array, (bool, float, list, dict)):
            raise ValueError(
                f"params.array {'is missing' if array is None else f'{array!r} is not a directory name'}: the "
                f"directory, inside the zip, of the one Zarr v3 array to read (a level of a multiscale image; the "
                f"image group's multiscales say which is which, '0' being the full resolution). "
                f"Arrays in this zip: {_offered(archive, arrays)}")
        member = str(array).strip("/")
        if member == "zarr.json" or member.endswith("/zarr.json"):
            member = member[:-len("zarr.json")].rstrip("/")
        prefix = f"{member}/" if member else ""
        self.name, self.prefix_dir = member or "(the zip's root)", prefix
        if member not in nodes:
            raise ValueError(f"params.array {array!r} is not an array of this zip ({prefix}zarr.json is not a "
                             f"member). Arrays in this zip: {_offered(archive, arrays)}")
        meta = archive.json(f"{prefix}zarr.json")
        if meta.get("zarr_format") != 3 or meta.get("node_type") != "array":
            below = [a for a in arrays if a.startswith(prefix)]
            raise ValueError(f"params.array {array!r}: {prefix}zarr.json is a {meta.get('node_type')!r} of "
                             f"zarr_format {meta.get('zarr_format')!r}, not a Zarr v3 array. Arrays below it: "
                             f"{_offered(archive, below)}")
        what = f"array {self.name}"
        self.shape = tuple(int(n) for n in meta["shape"])
        rank = len(self.shape)
        grid = meta.get("chunk_grid") or {}
        if grid.get("name") != "regular":
            raise ValueError(f"{what}: chunk_grid {grid.get('name')!r}, only 'regular' is read")
        self.chunks = _shape(grid["configuration"]["chunk_shape"], rank, f"{what}: chunk_shape")
        if str(meta.get("data_type")) not in DTYPES:
            raise ValueError(f"{what}: data_type {meta.get('data_type')!r} is not one of {sorted(DTYPES)}")
        if meta.get("storage_transformers"):
            raise ValueError(f"{what}: storage_transformers {meta['storage_transformers']!r} are not read")
        codecs = _codecs(meta.get("codecs"), f"{what}: codecs")
        self.sharded = [c[0] for c in codecs] == ["sharding_indexed"]
        self.inner = self.chunks                    # the unit that is compressed: an inner chunk, or the chunk
        self.index_big, self.index_crc, self.index_at_end = False, False, True
        if self.sharded:
            conf = codecs[0][1]
            self.inner = _shape(conf.get("chunk_shape"), rank, f"{what}: sharding chunk_shape")
            if any(c % i for c, i in zip(self.chunks, self.inner)):
                raise ValueError(f"{what}: inner chunks {self.inner} do not divide the shard {self.chunks}")
            index = _codecs(conf.get("index_codecs"), f"{what}: index_codecs")
            if [c[0] for c in index] not in (["bytes"], ["bytes", "crc32c"]):
                raise ValueError(f"{what}: index_codecs {[c[0] for c in index]} are not bytes or bytes, crc32c")
            self.index_big = index[0][1].get("endian") == "big"
            self.index_crc = len(index) == 2
            if conf.get("index_location", "end") not in ("start", "end"):
                raise ValueError(f"{what}: index_location {conf.get('index_location')!r}")
            self.index_at_end = conf.get("index_location", "end") == "end"
            codecs = _codecs(conf.get("codecs"), f"{what}: sharding codecs")
        self.per = tuple(c // i for c, i in zip(self.chunks, self.inner))    # inner chunks per shard, per axis
        listed = [c[0] for c in codecs]
        if (not listed or listed[0] != "bytes" or listed[1:] not in
                [tail for z in ([], *([n] for n in WHOLE)) for tail in (z, z + ["crc32c"])]):
            raise ValueError(f"{what}: codecs {listed} are not bytes, then at most one of {sorted(WHOLE)}, then "
                             "at most crc32c" + (" (inside sharding_indexed)" if self.sharded else ""))
        order = {"little": "<", "big": ">"}.get(str(codecs[0][1].get("endian", "little")))
        if order is None:
            raise ValueError(f"{what}: bytes codec endian {codecs[0][1].get('endian')!r}")
        self.stored = np.dtype(DTYPES[str(meta["data_type"])]).newbyteorder(order)   # as in the chunks
        self.compressor: str | None = listed[1] if len(listed) > 1 and listed[1] != "crc32c" else None
        self.checksum = listed[-1] == "crc32c"      # 4 bytes after each encoded chunk; not checked
        fill = meta.get("fill_value")
        if isinstance(fill, str) and fill not in FLOATS or self.stored.kind != "f" and isinstance(fill, str):
            raise ValueError(f"{what}: fill_value {fill!r} is not read")
        native = self.stored.newbyteorder("=")
        self.fill = np.array(0 if fill is None else FLOATS.get(fill, fill) if isinstance(fill, str) else fill
                             ).astype(native)[()]
        encoding = meta.get("chunk_key_encoding") or {}
        style, conf = encoding.get("name", "default"), encoding.get("configuration") or {}
        if style not in ("default", "v2"):
            raise ValueError(f"{what}: chunk_key_encoding {style!r}")
        self.separator: str = conf.get("separator") or ("/" if style == "default" else ".")
        self.key_prefix = f"c{self.separator}" if style == "default" else ""

        group = member.rpartition("/")[0]
        doc = f"{group}/zarr.json" if group else "zarr.json"
        attrs = (archive.json(doc).get("attributes") or {}) if member and doc in names else {}
        ome = attrs.get("ome") if isinstance(attrs.get("ome"), dict) else attrs
        found = _multiscale(ome, member.rpartition("/")[2])
        self.voxel_nm: dict[str, float] | None = None
        if found is not None:
            axes = found[0].get("axes") if isinstance(found[0].get("axes"), list) else []
            names_ = [str(a.get("name") if isinstance(a, dict) else a).lower() for a in axes]
            units = [a.get("unit") if isinstance(a, dict) else None for a in axes]
            source = f"{doc} multiscales axes"
        else:                                       # no image group lists this array: its own dimension_names
            names_ = [str(n).lower() for n in meta.get("dimension_names") or []]
            units = [None] * len(names_)
            source = f"{prefix}zarr.json dimension_names (no multiscales of {doc} lists dataset " \
                     f"{member.rpartition('/')[2]!r})"
        if (len(names_) != rank or any(n not in tuple(ORDER) for n in names_) or len(set(names_)) != rank
                or not {"y", "x"} <= set(names_)):
            raise ValueError(f"{source} {names_} are not {rank} distinct axes named c, z, y, x with y and x among "
                             f"them, one per dimension of the array {self.shape}"
                             + (": an array with a time axis is not read by this snippet" if "t" in names_ else ""))
        self.axes = "".join(names_)                 # in the order the array is stored
        if found is not None:
            self.voxel_nm = _voxel_nm(self.axes, units, [found[1].get("coordinateTransformations"),
                                                         found[0].get("coordinateTransformations")])


class _SplitZipZarr3:
    """The array with its axes in the order c, z, y, x; chunks are read through the split zip's directory."""

    def __init__(self, archive: _Zip, meta: _Meta):
        self._zip, self._m = archive, meta
        self.axes = "".join(sorted(meta.axes, key=ORDER.index))
        self._perm = [meta.axes.index(a) for a in self.axes]     # the stored position of each presented axis
        self.shape: tuple[int, ...] = tuple(meta.shape[i] for i in self._perm)
        self.dtype = meta.stored.newbyteorder("=")
        self.voxel_size_nm: dict[str, float] | None = meta.voxel_nm
        self.access = "chunk"
        self._indexes: dict[str, np.ndarray] = {}               # shard member -> its index, (inner chunks, 2)
        self._whole: dict[tuple[str, int], np.ndarray] = {}     # (member, offset) -> decoded chunk, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        """The region, from the inner chunks it touches: those kept from an earlier read, and the others fetched
        member by member in runs of chunks that lie near each other (`_runs`), each decoded whole. Up to
        CACHE_BYTES of decoded chunks are kept, and always the last."""
        m = self._m
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region keys {unknown} are not axes of this array ({self.axes})")
        picks: list[np.ndarray] = []                # per stored axis, the stored indices read
        kept: list[bool] = []                       # whether the axis is in the result
        for a, n in zip(m.axes, m.shape):
            index = np.arange(n)[region.get(a, slice(None))]     # an int out of range raises IndexError
            kept.append(index.ndim == 1)
            picks.append(index.reshape(-1))
        out = np.full([len(p) for p in picks], m.fill, self.dtype)
        if out.size:
            groups = []                             # per axis: (inner chunk index, positions in out, indices in it)
            for p, size in zip(picks, m.inner):
                ks = p // size
                groups.append([(int(k), np.flatnonzero(ks == k), p[ks == k] - k * size) for k in np.unique(ks)])
            wanted: dict[str, list[tuple[int, int, list]]] = {}     # member -> (offset, bytes, where it goes)
            for combo in np.ndindex(*[len(g) for g in groups]):
                parts = [g[i] for g, i in zip(groups, combo)]
                found = self._locate([k for k, _, _ in parts])
                if found is None:
                    continue                        # never written: the fill value stays
                name, offset, nbytes = found
                if (name, offset) in self._whole:
                    self._whole[name, offset] = self._whole.pop((name, offset))      # most recently used last
                    _paste(out, self._whole[name, offset], parts)
                else:
                    wanted.setdefault(name, []).append((offset, nbytes, parts))
            for name, chunks in wanted.items():
                for run in _runs(sorted(chunks, key=lambda c: c[0])):
                    start = run[0][0]
                    data = self._zip.read(self._zip.members[name], start, run[-1][0] + run[-1][1] - start)
                    for offset, nbytes, parts in run:
                        block = self._decode(name, offset, data[offset - start:offset - start + nbytes])
                        self._whole[name, offset] = block
                        while len(self._whole) > 1 and sum(c.nbytes for c in self._whole.values()) > CACHE_BYTES:
                            del self._whole[next(iter(self._whole))]
                        _paste(out, block, parts)
        out = np.ascontiguousarray(out.transpose(self._perm))    # stored order -> c, z, y, x
        return out.reshape([out.shape[j] for j, i in enumerate(self._perm) if kept[i]])

    def _locate(self, k: list[int]) -> tuple[str, int, int] | None:
        """Where inner chunk `k` (the chunk, where there are no shards) is: the zip member, the offset in it and
        the number of bytes; None when it was never written."""
        m = self._m
        name = m.prefix_dir + m.key_prefix + m.separator.join(str(i // n) for i, n in zip(k, m.per))
        member = self._zip.members.get(name)
        if member is None:
            return None                             # the zip has no member for this chunk (shard)
        if not m.sharded:
            return name, 0, member.size
        if name not in self._indexes:
            self._indexes[name] = self._index(member)
            while len(self._indexes) > INDEXES:
                del self._indexes[next(iter(self._indexes))]
        within = [i % n for i, n in zip(k, m.per)]
        offset, nbytes = (int(v) for v in self._indexes[name][np.ravel_multi_index(within, m.per)])
        return None if offset == MISSING and nbytes == MISSING else (name, offset, nbytes)

    def _decode(self, name: str, offset: int, data: bytes) -> np.ndarray:
        """The inner chunk (the chunk, where there are no shards) that `data`, from `offset` of the member, encodes."""
        m = self._m
        where = f"zip member {name}" + (f" inner chunk at byte {offset}" if m.sharded else "")
        size, nbytes = int(np.prod(m.inner)) * m.stored.itemsize, len(data)
        if m.checksum:
            data = data[:-4]
        if m.compressor is not None:
            try:
                data = WHOLE[m.compressor](data)
            except Exception as e:
                raise ValueError(f"{where}: its {nbytes} bytes do not decode as {m.compressor} "
                                 f"({type(e).__name__}: {e}); {PARTS}") from None
        if len(data) != size:
            raise ValueError(f"{where}: {len(data)} bytes decoded, a {m.stored} chunk of {m.inner} holds {size}")
        return np.frombuffer(data, m.stored).reshape(m.inner)

    def _index(self, member: _Member) -> np.ndarray:
        """A shard's index: (offset, length) in the member of each inner chunk, in C order."""
        m = self._m
        count = int(np.prod(m.per))
        nbytes = 16 * count + 4 * m.index_crc
        where = f"zip member {member.name}"
        if member.size < nbytes:
            raise ValueError(f"{where}: {member.size} bytes cannot hold the shard index of {count} inner chunks "
                             f"({nbytes})")
        data = self._zip.read(member, member.size - nbytes if m.index_at_end else 0, nbytes)
        if m.index_crc and _crc32c(data[:-4]) != struct.unpack("<I", data[-4:])[0]:
            raise ValueError(f"{where}: the shard index does not match its crc32c checksum; {PARTS}")
        index = np.frombuffer(data[:16 * count], ">u8" if m.index_big else "<u8").reshape(count, 2).astype(np.uint64)
        held = index[(index != MISSING).any(axis=1)]
        if len(held) and int((held[:, 0] + held[:, 1]).max()) > member.size:
            raise ValueError(f"{where}: the shard index points past the member's {member.size} bytes")
        return index


def _paste(out: np.ndarray, block: np.ndarray, parts: list) -> None:
    """The elements of the decoded chunk `block` that a read asked for, into their places in `out`; `parts` is,
    per axis, (inner chunk index, positions in out, indices in the chunk)."""
    out[np.ix_(*[pos for _, pos, _ in parts])] = block[np.ix_(*[local for _, _, local in parts])]


def _runs(chunks: list[tuple[int, int, list]]) -> list[list[tuple[int, int, list]]]:
    """The chunks of one member, sorted by offset, in the runs they are asked for: a chunk joins the run before
    it when it starts within GAP of that run's end and the run stays within RUN bytes. What lies between the
    chunks of a run is fetched with them and not decoded."""
    runs: list[list[tuple[int, int, list]]] = []
    for chunk in chunks:
        if runs and (chunk[0] <= runs[-1][-1][0] + runs[-1][-1][1] + GAP
                     and chunk[0] + chunk[1] - runs[-1][0][0] <= RUN):
            runs[-1].append(chunk)
        else:
            runs.append([chunk])
    return runs


def _shape(listed: object, rank: int, what: str) -> tuple[int, ...]:
    if (not isinstance(listed, list) or len(listed) != rank
            or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 1 for n in listed)):
        raise ValueError(f"{what} {listed!r} is not {rank} positive integers")
    return tuple(listed)


def _codecs(listed: object, what: str) -> list[tuple[str, dict]]:
    """(name, configuration) of each codec; a codec may be written as its bare name."""
    if not isinstance(listed, list) or not all(isinstance(c, (dict, str)) for c in listed):
        raise ValueError(f"{what} {listed!r} is not a list of codecs")
    return [(c, {}) if isinstance(c, str) else (str(c.get("name")), c.get("configuration") or {}) for c in listed]


def _multiscale(ome: dict, path: str) -> tuple[dict, dict] | None:
    """(multiscale, dataset) of the entry of the group's `multiscales` whose `datasets` list the directory `path`."""
    multiscales = ome.get("multiscales")
    for ms in multiscales if isinstance(multiscales, list) else []:
        for ds in ms.get("datasets") or [] if isinstance(ms, dict) else []:
            if isinstance(ds, dict) and str(ds.get("path")).strip("/") == path:
                return ms, ds
    return None


def _voxel_nm(axes: str, units: list[object], transforms: list[object]) -> dict[str, float] | None:
    """The dataset's `scale` (times the multiscale's own, when it has one) in nm for each spatial axis; None when
    there is no scale, one is malformed or not positive, or a spatial axis has no length unit this snippet knows.
    `translation` is not read."""
    scale, found = [1.0] * len(axes), False
    for listed in transforms:
        for tr in listed if isinstance(listed, list) else []:
            if isinstance(tr, dict) and tr.get("type") == "scale":
                s = tr.get("scale")
                if (not isinstance(s, list) or len(s) != len(axes)
                        or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in s)):
                    return None
                scale, found = [a * float(b) for a, b in zip(scale, s)], True
    voxel = {a: s * NM_PER_UNIT.get(str(u), 0.0) for a, s, u in zip(axes, scale, units) if a in "zyx"}
    return voxel if found and voxel and all(v > 0 for v in voxel.values()) else None


def open_array(src: Source, io: IO) -> Array:
    urls = list(src.urls)
    if not urls or len(set(urls)) != len(urls) or any("::" in u.partition("://")[2] for u in urls):
        raise ValueError(f"{NAME}: the urls must be the parts of one zip in order (for a split zip the files named "
                         ".z01, .z02, ... and last the .zip that ends them; for a zip of one part that zip), each "
                         f"once and none with a `::member` part: the array is chosen by params.array. Got {urls}")
    archive = _Zip(urls, io)
    return _SplitZipZarr3(archive, _Meta(archive, src.params.get("array")))
