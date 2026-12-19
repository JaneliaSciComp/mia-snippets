"""Grey TIFF z stacks that lie in a zip inside a zip inside a zip, to any depth.

The url is `<outer zip url>::<zip member>`, the zip that `io` can stage (a fetch job stages it, and later opens are
cache hits). `params.inner` names the zips below it, one inside the other, joined by `::`, and `params.member` one
TIFF of the innermost zip or a glob over its members. One file is a z stack (`zyx`, its pages); several files are
their planes end to end along z, files in name order, so every plane is one whole page of one file. The dtype is
the files' (int32 and uint16 label ids included).

Nothing may be written beside `io`'s staging and a deflate stream has no index, so a deflated member, a zip or a
TIFF, is read in place: the first pass over it keeps a copy of the inflater's state every few MiB, and a later read
starts from the copy before the bytes it needs. Each level of nesting is such a file over the one above it, so
neither a zip of several GB nor a TIFF is ever held in memory, whole or packed. A member's length and CRC are
checked when the first pass reaches its end. What a process has opened it keeps (the zips' directories and the
kept states), so the arrays of one binding pass over a zip once.

Without `member`, with one that fits nothing, or with a url or `inner` that ends in a zip without TIFFs, the error
lists what the zip holds: its folders with file counts by extension, sizes and first names, and the zips in it."""
import io as stdio
import struct
import threading
import zipfile
import zlib
from bisect import bisect_right
from collections import Counter
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zstacks-deep-nested-zips-glob-i1461"
READ = 1 << 16      # packed bytes of a deflated member given to the inflater at a time
BLOCK = 1 << 18     # inflated bytes taken from it at a time
STEP = 1 << 22      # inflated bytes between two kept inflater states ...
MARKS = 1024        # ... or more, so that a member of any length keeps at most this many
SHOWN = 12          # folders, zips or names quoted in an error that lists what a zip holds
FIRST = 3           # file names quoted per folder
AXIS = {"Z": "z", "Q": "z", "I": "z", "Y": "y", "X": "x"}       # tifffile letter -> zyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
METHODS = {zipfile.ZIP_STORED: "stored", zipfile.ZIP_DEFLATED: "deflate", 9: "deflate64", 12: "bzip2",
           14: "lzma", 93: "zstd", 95: "xz", 99: "AES-encrypted"}
GLOB = "*?["

_LOCK = threading.RLock()       # the files below share their bases: one reader at a time
_HELD: list = [None, {}, {}]    # the io the entries belong to, its zips by url parts, its TIFFs by (parts, member)


class _Part(stdio.RawIOBase):
    """Bytes [offset, offset + length) of a seekable file as a file of its own. The place in the base file is set
    before every read, so several parts share one base."""

    def __init__(self, base: BinaryIO, offset: int, length: int):
        self._base, self._offset, self._length, self._pos = base, offset, length, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._length)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self._length if n is None or n < 0 else min(self._length, self._pos + n)
        if end <= self._pos:
            return b""
        self._base.seek(self._offset + self._pos)
        parts, left = [], end - self._pos
        while left:                         # a raw base may return fewer bytes than asked for
            piece = self._base.read(left)
            if not piece:
                break
            parts.append(piece)
            left -= len(piece)
        data = b"".join(parts)
        self._pos += len(data)
        return data

    def readall(self) -> bytes:
        return self.read(-1)

    def readinto(self, b) -> int:
        view = memoryview(b).cast("B")      # tifffile reads into arrays of wider items
        data = self.read(len(view))
        view[:len(data)] = data
        return len(data)


class _Index:
    """What is known of one deflated zip member: where its packed bytes are, the inflater states kept so far
    (zlib's `copy`: the 32 KiB window and the place in the stream) and the CRC of the bytes passed once."""

    def __init__(self, packed: BinaryIO, size: int, crc: int, name: str):
        self.packed, self.size, self.want, self.name = packed, size, crc, name
        self.step = max(STEP, -(-size // MARKS))
        self.marks: list[tuple[int, int, object]] = [(0, 0, zlib.decompressobj(-15))]   # (out, fed, inflater)
        self.at = [0]                       # the marks' inflated offsets, for bisect
        self.crc, self.summed = 0, 0        # the CRC of the first `summed` inflated bytes


class _Cursor:
    """An inflater somewhere in the stream: `out` inflated bytes are behind it, the last of them in `block`, and
    `fed` packed bytes have been handed to it (those it has not used yet are its `unconsumed_tail`)."""

    def __init__(self, inflater, out: int, fed: int):
        self.inflater, self.out, self.fed, self.block = inflater, out, fed, b""


class _Inflated(stdio.RawIOBase):
    """A deflated zip member as a seekable file that holds neither its packed nor its inflated bytes: one reader's
    place in the stream of an `_Index`, which every reader of the member shares.

    The stream is inflated forwards in blocks of at most BLOCK bytes. Whenever the pass that is furthest comes
    `step` inflated bytes past the last kept state, a copy of its inflater is kept with the offsets it stands at.
    A read behind the cursor, or far ahead of it, starts from a copy of the kept state before it. The first pass
    to reach the member's end checks its length and CRC against the zip's directory entry."""

    def __init__(self, index: _Index):
        self._x, self._pos = index, 0
        self._cursor = _Cursor(index.marks[0][2].copy(), 0, 0)

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._x.size)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def _advance(self, c: _Cursor) -> None:
        """One more block from the cursor's inflater."""
        x, d = self._x, c.inflater
        if d.eof:
            raise OSError(f"zip member {x.name!r} inflates to {c.out} bytes, its directory entry says {x.size}")
        data = d.unconsumed_tail
        if not data:
            x.packed.seek(c.fed)
            data = x.packed.read(READ)
            if not data:
                raise OSError(f"zip member {x.name!r}: its deflate stream ends after {c.out} inflated bytes, its "
                              f"directory entry says {x.size}")
            c.fed += len(data)
        try:
            c.block = d.decompress(data, BLOCK)
        except zlib.error as e:
            raise OSError(f"zip member {x.name!r}: not a deflate stream at inflated byte {c.out} ({e})") from None
        start, c.out = c.out, c.out + len(c.block)
        if c.out > x.size:
            raise OSError(f"zip member {x.name!r} inflates to more than the {x.size} bytes its directory entry says")
        if start <= x.summed < c.out:               # the first pass over these bytes
            x.crc = zlib.crc32(c.block[x.summed - start:], x.crc)
            x.summed = c.out
            if x.summed == x.size and x.crc != x.want:
                raise OSError(f"zip member {x.name!r} inflates to CRC {x.crc:08x}, its directory entry says "
                              f"{x.want:08x}")
        if c.out >= x.at[-1] + x.step and c.out < x.size:
            x.marks.append((c.out, c.fed, d.copy()))        # the copy keeps its unconsumed tail
            x.at.append(c.out)

    def read(self, n: int | None = -1) -> bytes:
        x = self._x
        end = x.size if n is None or n < 0 else min(x.size, self._pos + n)
        parts = []
        while self._pos < end:
            c = self._cursor
            out, fed, kept = x.marks[bisect_right(x.at, self._pos) - 1]
            if self._pos < c.out - len(c.block) or out > c.out:     # behind the cursor, or a kept state is nearer
                c = self._cursor = _Cursor(kept.copy(), out, fed)
            if self._pos >= c.out:
                self._advance(c)
                continue
            first = self._pos - (c.out - len(c.block))
            piece = c.block[first:first + end - self._pos]
            parts.append(piece)
            self._pos += len(piece)
        return b"".join(parts)

    def readall(self) -> bytes:
        return self.read(-1)

    def readinto(self, b) -> int:
        view = memoryview(b).cast("B")      # tifffile reads into arrays of wider items
        data = self.read(len(view))
        view[:len(data)] = data
        return len(data)


class _Zip:
    """One zip of the chain: `view()` is a file over its bytes with a place of its own, `z` its directory, `url` how
    an error names it, `ranged` whether a read of it costs the bytes read (range requests, nothing deflated above)."""

    def __init__(self, view: Callable[[], BinaryIO], z: zipfile.ZipFile, url: str, ranged: bool):
        self.view, self.z, self.url, self.ranged = view, z, url, ranged


def _quote(names: list[str], shown: int = SHOWN) -> str:
    return ", ".join(names[:shown]) + (f", ... ({len(names) - shown} more)" if len(names) > shown else "")


def _sidecar(name: str) -> bool:
    """What macOS adds to a zip: AppleDouble stubs (`__MACOSX/...`, `._x.tif`) and `.DS_Store`."""
    base = name.rpartition("/")[2]
    return name.startswith("__MACOSX/") or "/__MACOSX/" in name or base.startswith("._") or base == ".DS_Store"


def _is_tiff(name: str) -> bool:
    return name.lower().endswith((".tif", ".tiff")) and not _sidecar(name)


def _is_zip(name: str) -> bool:
    return name.lower().endswith(".zip") and not _sidecar(name)


def _offers(z: zipfile.ZipFile) -> str:
    """What a zip holds, for an error: per folder the files by extension, their bytes and the first names, then
    the zips in it."""
    files = sorted((i for i in z.infolist() if not i.is_dir() and not _sidecar(i.filename)), key=lambda i: i.filename)
    hidden = sum(1 for i in z.infolist() if not i.is_dir() and _sidecar(i.filename))
    zips = [i for i in files if _is_zip(i.filename)]
    folders: dict[str, list[zipfile.ZipInfo]] = {}
    for i in files:
        if not _is_zip(i.filename):
            folders.setdefault(i.filename.rpartition("/")[0], []).append(i)
    said = []
    for folder, held in folders.items():
        kinds = Counter("." + i.filename.rpartition("/")[2].rpartition(".")[2].lower()
                        if "." in i.filename.rpartition("/")[2] else "no extension" for i in held)
        first = [f"{i.filename.rpartition('/')[2]!r} ({i.file_size:,} B)" for i in held]
        said.append(f"folder {folder + '/' if folder else ''!r}: " + ", ".join(f"{n} {k}" for k, n in kinds.items())
                    + f" ({sum(i.file_size for i in held):,} B in all), first {_quote(first, FIRST)}")
    out = ("it holds " + _quote(said, SHOWN).replace(", folder ", "; folder ")) if said else "it holds no file but zips"
    if not any(_is_tiff(i.filename) for i in files):
        out += "; none is a .tif or .tiff"
    if zips:
        out += ("; zips in it (to read inside one, add its name to params.inner after '::'): "
                + _quote([f"{i.filename!r} ({i.file_size:,} B)" for i in zips]))
    return out + (f"; {hidden} macOS sidecar files (__MACOSX, ._*, .DS_Store) are not listed" if hidden else "")


def _parts(url: str, inner: object) -> tuple[str, ...]:
    """(what `io` opens, then the name of each zip below it): the url's parts after its first member and those of
    params.inner are zips, one inside the other."""
    path = url.find("/", url.find("://") + 3)       # as `io` splits: "::" in the path, not in an IPv6 host
    at = url.find("::", path) if path >= 0 else -1
    head, below = (url, []) if at < 0 else (url[:at], url[at + 2:].split("::"))
    if inner is not None:
        if not isinstance(inner, str) or not inner:
            raise ValueError(f"params.inner is the names of the zips below the url's, one inside the other, joined "
                             f"by '::' ('<zip in the url's zip>::<zip in that one>'); got {inner!r}")
        below += inner.split("::")
    if any(not name for name in below):
        raise ValueError(f"an empty name between '::' in the url or params.inner: {url}, inner {inner!r}")
    return (f"{head}::{below[0]}", *below[1:]) if below else (head,)


def _member_file(zp: _Zip, member: str) -> tuple[Callable[[], BinaryIO], bool]:
    """(a maker of seekable files over the member's bytes, whether the member is stored) for a file `zp` holds."""
    info = zp.z.NameToInfo[member]
    where = f"{zp.url}::{member}"
    if info.flag_bits & 1:
        raise ValueError(f"{where} is encrypted")
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        method = METHODS.get(info.compress_type, "unknown")
        raise ValueError(f"{where} is packed with zip method {info.compress_type} ({method}); this snippet reads "
                         "stored and deflated members")
    base = zp.view()
    base.seek(info.header_offset)
    head = base.read(30)
    if len(head) != 30 or head[:4] != b"PK\x03\x04":
        raise ValueError(f"{where}: no local file header at byte {info.header_offset} of the zip")
    name_len, extra_len = struct.unpack("<2H", head[26:30])
    offset = info.header_offset + 30 + name_len + extra_len
    if info.compress_type == zipfile.ZIP_STORED:
        return (lambda: _Part(zp.view(), offset, info.file_size)), True
    index = _Index(_Part(base, offset, info.compress_size), info.file_size, info.CRC, where)
    return (lambda: _Inflated(index)), False


def _top(url: str, io: IO) -> tuple[Callable[[], BinaryIO], bool]:
    """The zip `io` reaches, a plain url or `<zip url>::<member>`: by range when it can be, else staged whole with
    `io.fetch` (a deflated member, a server without Range)."""
    outer, _, member = url.partition("::") if "::" in url[url.find("://") + 3:] else (url, "", "")
    if member:                                      # split as `_parts` did
        at = url.find("::", url.find("/", url.find("://") + 3))
        outer, member = url[:at], url[at + 2:]
    try:
        try:
            base, ranged = io.open(url), True
        except NeedsFetch:
            base, ranged = open(io.fetch(url), "rb"), False
    except KeyError:
        if not member:
            raise
        files = [n for n in io.list(outer) if not n.endswith("/") and not _sidecar(n)]
        raise ValueError(f"{outer} has no member {member!r}; it holds: {_quote([repr(n) for n in files])}") from None
    if isinstance(base, stdio.RawIOBase):       # range reads: one buffer of a block serves zipfile's small reads
        base = stdio.BufferedReader(base, 1 << 20)
    else:
        ranged = False                          # a file the cache holds whole
    return (lambda: base), ranged


def _zip(parts: tuple[str, ...], io: IO) -> _Zip:
    """The zip that `parts` lead to, opened once per process."""
    zips = _HELD[1]
    if parts in zips:
        return zips[parts]
    url = "::".join(parts)
    if len(parts) == 1:
        view, ranged = _top(parts[0], io)
    else:
        above = _zip(parts[:-1], io)
        name = parts[-1]
        if name not in above.z.NameToInfo or above.z.NameToInfo[name].is_dir():
            raise ValueError(f"{above.url} has no file {name!r}, which the url or params.inner names as a zip in "
                             f"it; {_offers(above.z)}")
        view, stored = _member_file(above, name)
        ranged = above.ranged and stored
    try:
        z = zipfile.ZipFile(view())
    except zipfile.BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}); the url and params.inner name zips, the innermost of which "
                         "holds the TIFFs, and params.member names the TIFFs in it") from None
    zips[parts] = _Zip(view, z, url, ranged)
    return zips[parts]


class _File:
    """One TIFF of the innermost zip: a grey stack with a page per plane."""

    def __init__(self, fh: BinaryIO, where: str, ranged: bool):
        try:
            self.tif = tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{where} is not a TIFF file ({e})") from None
        self.where, self.ranged = where, ranged
        s = self.tif.series[0]
        keep = [(a, n) for a, n in zip(s.axes, s.shape) if n > 1 or a in "YX"]
        axes = "".join(AXIS.get(a, "?") for a, _ in keep)
        if axes not in ("zyx", "yx"):
            raise ValueError(f"tifffile reads {where} as axes {s.axes!r}, shape {tuple(s.shape)}: not a grey z "
                             "stack (pages of y by x), which is what this snippet reads")
        shape = tuple(n for _, n in keep)
        self.planes, self.page = (shape[0] if axes == "zyx" else 1), shape[-2:]
        if s.is_truncated or len(s.pages) != self.planes:
            raise ValueError(f"{where}: tifffile's series 0 has shape {tuple(s.shape)} (axes {s.axes!r}), "
                             f"{self.planes} planes, but {len(s.pages)} pages (one IFD for several planes, as "
                             "ImageJ writes a stack over 4 GiB); this snippet reads a page per plane")
        self.dtype = np.dtype(s.dtype)

    def plane(self, k: int) -> np.ndarray:
        return self.tif.asarray(key=k, series=0).reshape(self.page)


def _file(zp: _Zip, parts: tuple[str, ...], member: str) -> _File:
    files = _HELD[2]
    if (parts, member) not in files:
        make, stored = _member_file(zp, member)
        files[parts, member] = _File(make(), f"{zp.url}::{member}", zp.ranged and stored)
    return files[parts, member]


def _voxel_size(tif: tifffile.TiffFile, axes: str) -> dict[str, float] | None:
    """From OME PhysicalSize* or ImageJ unit/spacing + X/YResolution; None when the file doesn't say (a plain
    TIFF's resolution tags describe print size, not voxels)."""
    out = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if a in axes and v and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and tif.imagej_metadata.get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num:
                out[a] = den / num * scale
        if "z" in axes and tif.imagej_metadata.get("spacing"):
            out["z"] = float(tif.imagej_metadata["spacing"]) * scale
    return out or None


class _Stack:
    """The planes of the chosen files end to end: plane z is page `z - starts[i]` of file i."""
    axes = "zyx"

    def __init__(self, files: list[_File]):
        self._files = files
        self._starts = [0]
        for f in files:
            self._starts.append(self._starts[-1] + f.planes)
        self.shape = (self._starts[-1], *files[0].page)
        self.dtype = np.result_type(*(f.dtype for f in files))     # integer files of several types: one that holds all
        self.voxel_size_nm = _voxel_size(files[0].tif, self.axes)
        # stored all the way down and read by range, a read costs its pages; anything else cost a whole file
        self.access = "plane" if all(f.ranged for f in files) else "file"
        self._last: tuple[int, np.ndarray] | None = None        # the last page decoded

    def _plane(self, z: int) -> np.ndarray:
        with _LOCK:             # the zips have one file each, and a deflated member one cursor per reader
            if self._last is None or self._last[0] != z:
                i = bisect_right(self._starts, z) - 1
                self._last = (z, self._files[i].plane(z - self._starts[i]).astype(self.dtype, copy=False))
            return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, box = region.get("z", slice(None)), (region.get("y", slice(None)), region.get("x", slice(None)))
        if not isinstance(z, slice):
            z = int(z)
            if not -self.shape[0] <= z < self.shape[0]:
                raise IndexError(f"z {z} is outside the {self.shape[0]} planes")
            return self._plane(z % self.shape[0])[box].copy()
        planes = [self._plane(k)[box] for k in range(*z.indices(self.shape[0]))]
        if not planes:
            return np.empty((0, *np.empty(self.shape[1:], bool)[box].shape), self.dtype)
        return np.stack(planes)


def _chosen(zp: _Zip, member: object, partner: object, partners: Callable[[], list[str]]) -> list[str]:
    """The TIFFs of the innermost zip that params.member names, in the order they are read."""
    tiffs = sorted(i.filename for i in zp.z.infolist() if not i.is_dir() and _is_tiff(i.filename))
    if not isinstance(member, str) or not member:
        said = "is not set" if member is None else f"is {member!r}, not a name or a glob"
        raise ValueError(f"params.member {said}; it is the full name of one TIFF in {zp.url}, or a glob over its "
                         f"TIFFs ('*' crosses '/'), and {_offers(zp.z)}")
    names = [n for n in tiffs if fnmatchcase(n, member)] if any(ch in member for ch in GLOB) else \
        [n for n in tiffs if n == member]
    if not names:
        raise ValueError(f"params.member {member!r} fits no TIFF in {zp.url}; {_offers(zp.z)}")
    if partner is None:
        return names
    base = lambda n: n.rpartition("/")[2]       # noqa: E731
    theirs = Counter(base(n) for n in partners())
    mine = Counter(base(n) for n in names)
    twice = sorted(b for b, n in (mine | theirs).items() if n > 1)
    if twice:
        raise ValueError(f"params.partner pairs files by their name without folders, and {_quote(twice)} occur "
                         f"more than once among the files of params.member {member!r} or of params.partner "
                         f"{partner!r}; choose globs of one folder each")
    kept = sorted((n for n in names if base(n) in theirs), key=base)
    if not kept:
        raise ValueError(f"no file of params.member {member!r} in {zp.url} has a file of the same name among "
                         f"params.partner {partner!r}: the first are {_quote(sorted(mine), FIRST)} here and "
                         f"{_quote(sorted(theirs), FIRST)} there")
    return kept


def _partner_names(partner: object, top: tuple[str, ...], io: IO) -> list[str]:
    """The TIFFs params.partner names: `<zips below the url's, joined by '::'>::<name or glob>`."""
    if not isinstance(partner, str) or not partner:
        raise ValueError(f"params.partner is '<the zips below the url's zip, as params.inner>::<a name or glob over "
                         f"the TIFFs of the innermost>', the files this array's files are paired with; got "
                         f"{partner!r}")
    *below, glob = partner.split("::")
    zp = _zip((*top, *below), io)
    names = [i.filename for i in zp.z.infolist() if not i.is_dir() and _is_tiff(i.filename)
             and fnmatchcase(i.filename, glob)]
    if not names:
        raise ValueError(f"params.partner {partner!r} fits no TIFF in {zp.url}; {_offers(zp.z)}")
    return names


def _kind(f: _File) -> tuple[tuple[int, int], str]:
    """What the files of one array share: the page size, and the dtype or, of integers, that they are integers."""
    return f.page, "integers" if f.dtype.kind in "iu" else str(f.dtype)


def _size(size: object) -> tuple[int, int] | None:
    if size is None:
        return None
    try:
        h, w = (int(v) for v in str(size).lower().split("x"))
        return h, w
    except ValueError:
        raise ValueError(f"params.size is '<height>x<width>' in pixels, e.g. '284x285'; got {size!r}") from None


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} takes one url, the zip `io` stages ('<outer zip url>::<zip member>'); the zips "
                         f"below it are params.inner and the TIFFs params.member; got {len(src.urls)} urls")
    p = src.params
    with _LOCK:
        if _HELD[0] is not io:              # what another job's io opened is not this one's
            _HELD[:] = [io, {}, {}]
        top = _parts(src.urls[0], None)
        parts = _parts(src.urls[0], p.get("inner"))
        zp = _zip(parts, io)
        names = _chosen(zp, p.get("member"), p.get("partner"), lambda: _partner_names(p.get("partner"), top, io))
        files = [_file(zp, parts, n) for n in names]
        want = _size(p.get("size"))
        if want is not None:
            files = [f for f in files if f.page == want]
        if len({_kind(f) for f in files}) != 1:
            every: dict[tuple[tuple[int, int], str], list[_File]] = {}
            for f in (_file(zp, parts, n) for n in names):
                every.setdefault(_kind(f), []).append(f)
            said = [f"{h}x{w} {', '.join(sorted({str(f.dtype) for f in held}))}: {len(held)} files, "
                    f"{sum(f.planes for f in held)} planes, first "
                    + _quote([repr(f.where.rpartition('::')[2]) for f in held], FIRST)
                    for ((h, w), _), held in sorted(every.items(), key=lambda kv: -len(kv[1]))]
            why = (f"params.size {p.get('size')!r} fits none of them" if not files else
                   "they differ in page size or in kind of dtype, and one array has one of each")
            raise ValueError(f"params.member {p.get('member')!r} names {len(names)} TIFFs in {zp.url} and {why}; "
                             f"set params.size ('<height>x<width>') or a narrower member. By page size and dtype: "
                             + "; ".join(said))
        return _Stack(files)
