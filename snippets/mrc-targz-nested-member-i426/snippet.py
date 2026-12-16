"""One MRC volume that is a member of a tar archive inside one or more gzip layers, as `zyx`: an ordinary
`tomos.tar.gz`, or one that was gzipped again (a gzip stream that inflates to a `.tar.gz`), for a member of any
size. Neither the archive, nor a layer of it, nor the member is ever held in memory or written anywhere.

A gzip stream has no index and starts only at its first byte. Each layer here builds its own index while it is
read: as the layer is inflated it keeps the inflater's state (zlib's `copy()`, about 40 kB: the 32 kB window and
the bit position) every 8 MiB of inflated bytes, with the offset in the bytes below it that the state stands at.
A layer takes its compressed bytes from the layer below it by offset, and the lowest one from `io.open` (range
requests in `io`'s 1 MiB blocks, cached by `io`, counted against the job's cap). A read of rows that lie behind
a kept state starts every layer from its nearest state before them, so it inflates 8 MiB a layer at most; rows
ahead of every state extend the indexes up to them, and nothing behind the last row read is asked for.

How many layers a file has is read from the file: what a layer inflates to is another layer when it starts with
the gzip magic and is no tar header, and the tar otherwise.

The MRC header is parsed here (modes 0, 1, 2, 6, 12; either byte order; extended header skipped), with mode 0 read
as mrc-http-3 reads it. `ids: true` returns a float volume of label ids (a 0/1 mask stored as float32) as int32.
"""
import bisect
import posixpath
import struct
import tarfile
import zlib
from fnmatch import fnmatchcase
from typing import Any, BinaryIO, NamedTuple, Protocol

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1
NAME = "mrc-targz-nested-member-i426"

MODES = {0: "i1", 1: "i2", 2: "f4", 6: "u2", 12: "f2"}   # MRC2014 mode -> dtype (mode 0 is signed)
IMOD_STAMP = 1146047817         # "IMOD" as an int32 at byte 152; imodFlags at 156
IMOD_SIGNED_BYTES = 1           # imodFlags bit 0: mode 0 is stored as value - 128
MODES0 = ("uint8",)             # values of the `mode0` param
SUFFIXES = (".mrc", ".rec", ".map")     # what the default member (no params.member) ends in
ID_DTYPE = np.dtype(np.int32)   # what float ids are returned as
ID_MAX = 1 << 24                # up to here every whole number is a float32
SHOWN = 8                       # values an error about ids shows at most

GZIP = 31                       # zlib wbits: a gzip header and trailer around the deflate stream
MAGIC = b"\x1f\x8b\x08"         # how a gzip stream starts: the magic and the one method there is (deflate)
MAX_LAYERS = 4                  # gzip layers around the tar this snippet follows; a file with more is refused
SPACING = 8 << 20               # inflated bytes between two kept inflater states, in every layer
STEP = 1 << 18                  # compressed bytes handed to zlib in one call
BLOCK = 1 << 20                 # compressed reads end on a multiple of this: the blocks io caches
MAX_READ = 32 << 20             # the most compressed bytes asked for at once: four 8 MiB range requests side by side
NAMES_MAX = 40                  # member names an error lists


class _Bytes(Protocol):
    """Bytes by offset: the archive as its server stores it, or what a gzip layer of it inflates to."""
    what: str       # for error messages

    def read(self, start: int, stop: int) -> bytes: ...     # [start, stop), short only at the end of the bytes


class _Stored:
    """The archive's own bytes, through io."""

    def __init__(self, io: IO, url: str) -> None:
        self._io, self._url, self.what = io, url, url
        try:
            self._fh: BinaryIO = io.open(url)
        except NeedsFetch:      # a server without Content-Length: the archive has to be staged whole
            self._fh = self._whole()
        self._size = self._fh.seek(0, 2)

    def _whole(self) -> BinaryIO:
        return open(self._io.fetch(self._url), "rb")

    def read(self, start: int, stop: int) -> bytes:
        stop = min(stop, self._size)
        if stop <= start:
            return b""
        self._fh.seek(start)
        try:
            data = self._fh.read(stop - start)
        except NeedsFetch:      # a server that answers a range request with the whole file: staged whole, once
            self._fh = self._whole()
            self._fh.seek(start)
            data = self._fh.read(stop - start)
        if len(data) != stop - start:
            raise ValueError(f"{self._url}: {len(data)} bytes read at {start}, {stop - start} asked for")
        return data


class _State(NamedTuple):
    """A point a gzip stream can be inflated from."""
    out: int        # inflated bytes before it
    at: int         # offset, in the bytes the stream is read from, of the next compressed byte
    z: Any          # a zlib decompress object standing there; copied before use, never advanced


class _Inflated:
    """What the gzip stream held by `below` inflates to, by offset, through an index of inflater states that
    grows as far as the reads go. `below` is the archive or another of these: a layer under this one."""

    def __init__(self, below: _Bytes, url: str, layer: int) -> None:
        self._below = below
        self.what = f"{url} (gzip layer {layer}" + (")" if layer == 1 else f": what layer {layer - 1} inflates to)")
        self._marks = [_State(0, 0, zlib.decompressobj(GZIP))]   # one per SPACING inflated bytes, as far as read
        self._last = self._marks[0]             # where the latest read ended: the next rows often follow it
        self._end: int | None = None            # the inflated length, once a read has met the stream's end

    def _compressed(self, at: int, out: int, stop: int, missed: int) -> tuple[memoryview, bool, int]:
        """Compressed bytes from `at` on, whether they are the last there are, and `missed` for the next call of
        the same read. As many as the inflated bytes up to `stop` take at the ratio seen so far, between one
        block and MAX_READ: a far target is fetched in few large reads, and a near one is not overshot by more
        than a block. The ratio so far says little where it changes (the empty planes at the start of a mask
        deflate to a thousandth, the planes behind them to much more), and a block at a time would be a request
        a block: a read whose estimate fell short (`missed`, the bytes it took) takes twice that next, so a read
        asks for at most twice the compressed bytes it needed. Before a block is inflated there is no ratio, and
        one block is taken to see it."""
        guess = int((stop - out) * at / out) if out >= BLOCK else 1
        want = min(max(guess, 2 * missed, 1), MAX_READ)
        end = -(-(at + want) // BLOCK) * BLOCK
        data = self._below.read(at, end)
        return memoryview(data), len(data) < end - at, len(data) if guess < MAX_READ and out >= BLOCK else missed

    def read(self, start: int, stop: int) -> bytes:
        """Inflated bytes [start, stop), short only where the stream ends before `stop`. A stream that is cut
        short gives the bytes before the cut, and raises when asked for bytes from the cut on."""
        if self._end is not None:
            stop = min(stop, self._end)
        if stop <= start:
            return b""
        marks = self._marks
        state = marks[bisect.bisect_right(marks, start, key=lambda m: m.out) - 1]
        if state.out < self._last.out <= start:
            state = self._last
        out, at, z = state.out, state.at, state.z.copy()
        buf, i, dry, missed = memoryview(b""), 0, False, 0      # dry: nothing compressed lies behind buf
        kept: list[bytes] = []
        while out < stop:
            if i >= len(buf) and not dry:
                (buf, dry, missed), i = self._compressed(at, out, stop, missed), 0
            piece = buf[i:i + STEP]
            # up to the next of: the first byte wanted, the last, a multiple of SPACING (where a state is kept)
            limit = min(stop if out >= start else start, (out // SPACING + 1) * SPACING) - out
            try:
                data = z.decompress(piece, limit)
            except zlib.error as e:
                raise ValueError(f"{self.what}: not a gzip stream at byte {at} "
                                 f"({out} bytes inflated before it): {e}") from None
            used = len(piece) - len(z.unused_data if z.eof else z.unconsumed_tail)
            if out >= start:
                kept.append(data)
            i, at, out = i + used, at + used, out + len(data)
            if z.eof:   # the end of one gzip member; a gzip file may hold several, one after another
                if len(buf) - i < 2 and not dry:
                    (buf, dry, missed), i = self._compressed(at, out, stop, missed), 0
                if bytes(buf[i:i + 2]) != MAGIC[:2]:        # nothing, or padding that is no gzip member
                    self._end = out
                    break
                z = zlib.decompressobj(GZIP)
            elif not data and not used and dry and i >= len(buf):
                if out > start:     # the bytes before the cut are good: the read that starts at the cut fails
                    break
                self._below.read(at, at + 1)    # a layer below that is itself cut short says so here
                raise ValueError(f"{self.what}: the gzip stream is cut short: its {at} bytes inflate to {out}, "
                                 "and the stream has not ended")
            if out % SPACING == 0 and out > marks[-1].out:
                marks.append(_State(out, at, z.copy()))
        else:
            self._last = _State(out, at, z)
        return b"".join(kept)


def _layers(io: IO, url: str) -> tuple[_Inflated, int]:
    """The bytes of the tar, under however many gzip layers the file has, and that number. What a layer inflates
    to is a further layer when it starts as a gzip stream does and has no tar header's magic; a tar begins with
    its first member's name, which those three bytes are not."""
    stored = _Stored(io, url)
    head = stored.read(0, 512)
    if head[:3] != MAGIC:
        raise ValueError(f"{url}: not a gzip file: it starts with {head[:8].hex()}, a gzip stream with "
                         f"{MAGIC.hex()}. This snippet reads a tar inside gzip (.tar.gz), not a plain .tar or another "
                         "compression")
    below: _Bytes = stored
    for layer in range(1, MAX_LAYERS + 1):
        gz = _Inflated(below, url, layer)
        head = gz.read(0, 512)
        if head[:3] != MAGIC or head[257:262] == b"ustar":
            return gz, layer
        below = gz
    raise ValueError(f"{url}: {MAX_LAYERS} gzip layers inflated and the bytes under them are a gzip stream again; "
                     f"this snippet follows {MAX_LAYERS} layers at most")


class _Seekable:
    """The inflated archive as the seekable file tarfile walks: a seek costs nothing, and the read behind it
    inflates up to its bytes. So tarfile, which reads a member's 512-byte header and seeks past its data, has
    the data of a member that is not wanted inflated in one pass of large compressed reads, and never returned."""

    def __init__(self, gz: _Inflated) -> None:
        self._gz, self._pos = gz, 0

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        if whence != 0 or pos < 0:
            raise OSError(f"seek({pos}, {whence}): only a position from the start is taken")
        self._pos = pos
        return pos

    def read(self, n: int) -> bytes:
        data = self._gz.read(self._pos, self._pos + n)
        self._pos += len(data)
        return data


def _name(name: str) -> str:
    """A member name as it is compared: `./a/tomo.mrc` and `a/tomo.mrc` are one member."""
    return posixpath.normpath(name)


def _find(gz: _Inflated, where: str, member: str | None) -> tarfile.TarInfo:
    """The tar header of the member to read: the first regular member that `member` names (its name, or an fnmatch
    pattern), or without it the first one ending in SUFFIXES. The archive is inflated up to that header and no
    further; only an archive without such a member is inflated to its end, and the error then lists what it holds."""
    want = None if member is None else _name(member)
    seen: list[str] = []
    try:
        with tarfile.open(fileobj=_Seekable(gz), mode="r:") as tar:
            for info in tar:
                name = _name(info.name)
                plain = info.isreg() and not info.issparse()
                if want is not None and name == want and not plain:
                    raise ValueError(f"{where}: member {info.name!r} is not a regular file stored in one piece "
                                     f"(tar type {info.type!r}{', sparse' if info.issparse() else ''}"
                                     f"{', a link to ' + repr(info.linkname) if info.linkname else ''})")
                # `._<name>` beside a file is the AppleDouble record macOS tar adds for it, not the file: only
                # its exact name reads it
                real = not posixpath.basename(name).startswith("._")
                if plain and (name == want or real and (
                        name.lower().endswith(SUFFIXES) if want is None else fnmatchcase(name, want))):
                    return info
                if info.isreg():
                    seen.append(f"{name} ({info.size} bytes)")
    except tarfile.TarError as e:
        raise ValueError(f"{gz.what}: the gzip stream does not hold a tar archive this snippet can walk: {e}; "
                         f"what it inflates to starts with {gz.read(0, 16).hex()}") from None
    asked = f"no member {member!r}" if member is not None else f"no member ending in {SUFFIXES}"
    listed = ", ".join(seen[:NAMES_MAX]) + (f", ... ({len(seen)} in all)" if len(seen) > NAMES_MAX else "")
    raise ValueError(f"{where} has {asked}; set params.member to one of its {len(seen)} files: {listed or 'none'}")


def _byte_order(h: bytes) -> str:
    """`<` or `>`: from MACHST (0x44 little, 0x11 big); a file that leaves it unset is read in the order that
    gives a mode MRC knows."""
    if h[212] in (0x44, 0x11):
        return "<" if h[212] == 0x44 else ">"
    return next((o for o in "<>" if 0 <= struct.unpack_from(o + "i", h, 12)[0] <= 101), "<")


class _Mrc:
    axes = "zyx"

    def __init__(self, gz: _Inflated, where: str, member: str | None, mode0: str | None, ids: bool) -> None:
        info = _find(gz, where, member)
        self._gz, self._where = gz, f"{where} member {info.name}"
        if info.size < 1024:
            raise ValueError(f"{self._where}: {info.size} bytes, too short for an MRC header")
        h = self._bytes(info.offset_data, 1024)
        order = _byte_order(h)
        nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
        mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
        maps = struct.unpack_from(order + "3i", h, 64)
        (nsymbt,) = struct.unpack_from(order + "i", h, 92)
        stamp, flags = struct.unpack_from(order + "2i", h, 152)
        if mode not in MODES:
            raise ValueError(f"{self._where}: unsupported MRC mode {mode} (supported: {sorted(MODES)}); "
                             f"its first bytes are {h[:16].hex()} and bytes 208..212 {h[208:212]!r} "
                             "('MAP ' in an MRC2014 file)")
        if min(nx, ny, nz) < 1 or nsymbt < 0:
            raise ValueError(f"{self._where}: bad MRC header: n = {nx, ny, nz}, nsymbt = {nsymbt}")
        if maps != (1, 2, 3):
            raise ValueError(f"{self._where}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3 is read")
        # Mode 0 in a file IMOD wrote holds 8-bit data 0..255: as value - 128 when the signed-bytes flag is set
        # (IMOD >= 4.2.15, the default), as the value itself when it is clear (older IMOD). Either way the values
        # are uint8, read as unsigned bytes and, for signed storage, with the top bit flipped (= stored + 128).
        # Without the stamp mode 0 is the MRC2014 int8, unless the binding says the bytes are unsigned.
        imod_bytes = mode == 0 and stamp == IMOD_STAMP
        if mode0 is not None and mode != 0:
            raise ValueError(f"{self._where}: mode0: {mode0} is set but the file is MRC mode {mode} "
                             f"({np.dtype(MODES[mode]).name}); remove the param")
        if mode0 is not None and imod_bytes:
            raise ValueError(f"{self._where}: mode0: {mode0} is set but the file has the IMOD stamp (imodFlags "
                             f"{flags}), which already says how its mode 0 bytes are stored; remove the param")
        self._flip = 0x80 if imod_bytes and flags & IMOD_SIGNED_BYTES else 0
        unsigned = imod_bytes or mode0 == "uint8"
        self._file_dtype = np.dtype("u1" if unsigned else order + MODES[mode])
        # ids stored as floats are returned as integers, each value unchanged; an integer mode already is what a
        # label needs, and `ids` changes nothing there
        self._float_ids = ids and self._file_dtype.kind == "f"
        self.dtype: np.dtype = ID_DTYPE if self._float_ids else self._file_dtype.newbyteorder("=")
        self.shape: tuple[int, ...] = (nz, ny, nx)
        self._data = info.offset_data + 1024 + nsymbt       # offset of the first voxel in the inflated archive
        need = 1024 + nsymbt + nx * ny * nz * self._file_dtype.itemsize
        if info.size < need:
            raise ValueError(f"{self._where}: the member is {info.size} bytes, its header says the data ends at "
                             f"{need} ({nz} x {ny} x {nx} {self._file_dtype.name} after {1024 + nsymbt} header "
                             "bytes)")
        # cell is in Å over m samples (MRC2014); fall back to n when m is unset
        n = [m if m > 0 else k for m, k in zip((mx, my, mz), (nx, ny, nz))]
        self.voxel_size_nm: dict[str, float] | None = (
            {a: c / k / 10 for a, c, k in zip("xyz", cell, n)} if all(c > 0 for c in cell) else None)
        # a read inflates from the kept state before its rows, SPACING at most: where a plane is no longer than
        # that, the plane is the cheapest unit; a larger plane is read by its rows
        self.access = "plane" if ny * nx * self._file_dtype.itemsize <= SPACING else "chunk"

    def _bytes(self, start: int, n: int) -> bytes:
        """`n` bytes of the inflated archive from `start`: all of them, or an error that says where it ends."""
        data = self._gz.read(start, start + n)
        if len(data) != n:
            self._gz.read(start + len(data), start + n)     # raises here when the stream is cut, not ended
            raise ValueError(f"{self._where}: the archive inflates to {start + len(data)} bytes and ends inside "
                             f"the member: bytes {start}..{start + n} are wanted")
        return data

    def _rows(self, k: int, rows: np.ndarray, x: int | slice) -> np.ndarray:
        """Columns `x` of rows `rows` of plane k: one run of inflated bytes from the first row to the last."""
        _, ny, nx = self.shape
        if not rows.size:
            return np.empty((0, nx), self.dtype)[:, x]
        lo, hi = int(rows.min()), int(rows.max()) + 1
        row = nx * self._file_dtype.itemsize
        start = self._data + (k * ny + lo) * row
        block = np.frombuffer(self._bytes(start, (hi - lo) * row), self._file_dtype).reshape(hi - lo, nx)
        values = block[rows - lo][:, x]
        if self._float_ids:
            _refuse_fractions(values, k, self._where)
        out = values.astype(self.dtype)
        return out ^ np.uint8(self._flip) if self._flip else out

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        planes, rows = np.arange(nz)[z], np.arange(ny)[y]       # an int or a slice each, checked against the shape
        todo, wanted = np.atleast_1d(planes), np.atleast_1d(rows)
        out = np.empty((todo.size, wanted.size) + np.empty((0, nx), self.dtype)[:, x].shape[1:], self.dtype)
        for j in np.argsort(todo, kind="stable"):   # in rising order: each plane continues where the last ended
            out[j] = self._rows(int(todo[j]), wanted, x)
        if rows.ndim == 0:
            out = out[:, 0]
        return out[0] if planes.ndim == 0 else out


def _refuse_fractions(values: np.ndarray, plane: int, where: str) -> None:
    """Float values that are to be ids are whole numbers, every one: a fraction, a NaN or a number past what a
    float32 counts exactly means the file holds something else, and rounding it would make a label of it."""
    v = values.astype(np.float64)         # float16 cannot hold ID_MAX to be compared with
    whole = np.isfinite(v) & (v == np.rint(v)) & (np.abs(v) <= ID_MAX)
    if whole.all():
        return
    bad = values[~whole]
    seen = np.unique(bad)                 # sorted, NaN once and last
    shown = ", ".join(f"{s:.6g}" for s in seen[:SHOWN]) + (f", ... ({len(seen)} different)" if len(seen) > SHOWN else "")
    raise ValueError(f"{where}: ids: true, but plane {plane} holds values that are not whole numbers up to {ID_MAX}: "
                     f"{shown} ({bad.size} of the {values.size} values read). This member does not hold label ids as "
                     f"floats (it is an intensity volume, a probability map or a distance map): remove ids, which "
                     f"returns it as {values.dtype.newbyteorder('=').name}, and do not bind it as a label of ids")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one member of one archive, got {len(src.urls)} urls")
    url, member, mode0, ids = (src.urls[0], src.params.get("member"), src.params.get("mode0"), src.params.get("ids"))
    if "::" in url[url.find("/", url.find("://") + 3):]:
        raise ValueError(f"{url}: the url is the archive's own; name the member with params.member "
                         "(io reads `::` as a zip member)")
    if member is not None and not (isinstance(member, str) and member):
        raise ValueError(f"params.member must be the member's name in the archive or a pattern for it, got {member!r}")
    if mode0 is not None and mode0 not in MODES0:
        raise ValueError(f"params.mode0 must be one of {MODES0} or absent, got {mode0!r}")
    if ids is not None and not isinstance(ids, bool):
        raise ValueError(f"params.ids must be true, false or absent (false: values as the file's mode stores them), "
                         f"got {ids!r}")
    gz, layers = _layers(io, url)
    where = url if layers == 1 else f"{url} (a tar inside {layers} gzip layers)"
    return _Mrc(gz, where, member, mode0, bool(ids))
