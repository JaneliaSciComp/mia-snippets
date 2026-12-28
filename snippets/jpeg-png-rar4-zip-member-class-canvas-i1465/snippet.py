"""JPEG and PNG pictures that are members of one RAR 4 archive (the format of RAR 1.5 to 4.x,
`Rar!\\x1a\\x07\\x00`), the archive being a member of a zip (`<zip url>::<member>`) or at a plain url, chosen by a
glob over the member names, of differing height and width, one file per z plane on a canvas; and, with
`params.classes`, the class that each file's folder stands for as a label on the same planes.

- without `classes`: the pictures, `zcyx` uint8 with c = R, G, B. A grey file gives its one sample as R, G and B,
  so that the grey and the colour files of one folder are one array; an alpha sample is left out.
- with `classes` (folder name -> class id): a label, `zyx` uint8. Plane k holds the id of the folder that file k
  lies in over the file's own height x width, and 0 beyond.

A plane is the largest height and the largest width among the chosen files; each file sits unchanged at the top
left of its plane with 0 beyond it. `params.canvas` [height, width] gives the plane instead, and the array then
holds the files that fit on it; `params.above` [height, width] leaves out the files that fit on that size, so
that the arrays of a binding can hold the pictures of one folder in bands of about one size each. What a file is, is told by its first bytes, not by its name, and its height and
width are read from its header at open: the PNG IHDR, the JPEG frame header.

No dependency on the allowlist reads RAR and a snippet runs no subprocess, so the format is read here: the block
headers (`_entries`; a RAR 4 archive has no directory, its members are found by walking from header to header)
and the decompression of a member (`_unpack`: the LZ77 and Huffman coding of RAR 3 and 4, unpack version 29),
written from the format's public description and checked against the CRC-32 that the archive keeps of every
member. The archive is staged whole with `io.fetch`, once: a zip member that is deflated cannot be read by range,
and the headers of an archive of small pictures lie in every block of it.
"""
import re
import struct
import zlib
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Callable, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

SHOWN = 40                  # folders or kinds quoted by an error
NAMED = 3                   # member names quoted per kind
FIRST = 1024                # bytes of a member unpacked first for its header; more where a JPEG's lies deeper
Region = dict[str, int | slice]

PNG = b"\x89PNG\r\n\x1a\n"
ZIP = b"PK\x03\x04"
IHDR = 33                   # bytes of a PNG up to the end of its IHDR chunk: signature, length, type, 13, CRC
SOI = b"\xff\xd8\xff"       # a JPEG starts with the SOI marker and the first byte of the next marker
# PNG colour types, and the bit depths of each that are read: every one that decodes to samples of 8 bits
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
DEPTHS = {0: (8,), 2: (8,), 3: (1, 2, 4, 8), 4: (8,), 6: (8,)}
# the markers of a JPEG frame header (SOF0 ... SOF15 without DHT C4, JPG C8 and DAC CC)
FRAMES = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

RAR4 = b"Rar!\x1a\x07\x00"
RAR5 = b"Rar!\x1a\x07\x01\x00"
MAIN, FILE, END = 0x73, 0x74, 0x7B
STORED = 0x30               # the method byte of a member kept as it is; 0x31 ... 0x35 are compressed
NC, DC, LDC, RC, BC = 299, 60, 17, 28, 20       # symbols of the literal/length, distance, low distance, repeat
HUFF = NC + DC + LDC + RC                       # length and code length alphabets of unpack version 29
BAD = 0xFFF1                # table entry of a bit pattern no code has: a symbol out of every alphabet, 1 bit
LDECODE = (0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 14, 16, 20, 24, 28, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192,
           224)
LBITS = (0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5)
SDDECODE = (0, 4, 8, 16, 32, 64, 128, 192)
SDBITS = (2, 2, 3, 4, 5, 6, 6, 6)
DDECODE: list[int] = []     # the first distance of each of the 60 distance slots, and the bits that follow it
DBITS: list[int] = []
for _n, _count in enumerate((4, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 14, 0, 12)):
    for _ in range(_count):
        DBITS.append(_n)
        DDECODE.append(DDECODE[-1] + (1 << DBITS[-2]) if DDECODE else 0)


_LISTED: dict[str, list["_Entry"]] = {}                     # an archive's files, by its staged path
_IMAGES: dict[tuple[str, int], "_Image | str"] = {}         # a member's picture header, or what it is instead, by
                                                            # archive path and offset: read once for all arrays


class _Entry(NamedTuple):
    """One file of an archive, from its file header."""
    name: str               # folders divided by /
    offset: int             # of its packed data in the archive
    packed: int
    size: int               # unpacked
    crc: int                # CRC-32 of the unpacked data
    method: int             # 0x30 stored, 0x31 ... 0x35 compressed
    refused: str            # why this snippet cannot unpack it, "" when it can


def _name(raw: bytes, coded: bool) -> str:
    """A member's name from its header: plain bytes, or RAR's packed UTF-16 behind a zero byte."""
    plain, _, packed = raw.partition(b"\0")
    if coded and packed:
        try:
            units, p, high = bytearray(), 1, packed[0]
            flags = left = 0
            while p < len(packed):
                if not left:
                    flags, left, p = packed[p], 8, p + 1
                    continue
                left -= 2
                how = flags >> left & 3
                if how == 0:
                    units += bytes((packed[p], 0))
                    p += 1
                elif how == 1:
                    units += bytes((packed[p], high))
                    p += 1
                elif how == 2:
                    units += packed[p:p + 2]
                    p += 2
                else:
                    count = packed[p]
                    p += 1
                    add = 0
                    if count & 0x80:
                        add, p = packed[p], p + 1
                    for _ in range((count & 0x7F) + 2):
                        at = len(units) // 2
                        units += bytes(((plain[at] + add) & 0xFF, high if count & 0x80 else 0))
            name = units.decode("utf-16-le", "replace")
        except IndexError:
            name = plain.decode("latin-1")
    else:
        try:
            name = plain.decode("utf-8")
        except UnicodeDecodeError:
            name = plain.decode("latin-1")
    return name.replace("\\", "/")


def _entries(path: Path, url: str) -> list[_Entry]:
    """The files (not the directories) of the RAR 4 archive at `path`, in archive order, from its block headers.
    No member's data is read."""
    files: list[_Entry] = []
    solid = False
    with open(path, "rb") as fh:
        first = fh.read(8)
        if not first.startswith(RAR4):
            what = "a RAR 5 archive, which this snippet does not read (the catalog's rar5 snippets do)" \
                if first == RAR5 else "not a RAR archive"
            raise ValueError(f"{url} is {what}; its first bytes: {first!r}")
        p = len(RAR4)
        while True:
            fh.seek(p)
            head = fh.read(512)
            if not head and files:
                return files                                    # older archives have no end block
            if len(head) < 7:
                raise ValueError(f"{url}: the archive ends at byte {p} inside a block header (truncated)")
            crc, kind, flags, size = struct.unpack_from("<HBHH", head)
            if size > len(head):
                head += fh.read(size - len(head))
            if size < 7 or len(head) < size:
                raise ValueError(f"{url}: the block header at byte {p} states {size} bytes (corrupted or truncated "
                                 "archive)")
            head = head[:size]
            if kind in (MAIN, FILE) and zlib.crc32(head[2:]) & 0xFFFF != crc:
                raise ValueError(f"{url}: the header at byte {p} fails its checksum (corrupted archive, or "
                                 "encrypted headers)")
            data = 0
            if kind == END:
                return files
            if kind == MAIN:
                solid = bool(flags & 0x08)
                if flags & 0x80:
                    raise ValueError(f"{url}: the archive's headers are encrypted; this snippet reads no password")
                if flags & 0x01:
                    raise ValueError(f"{url} is one volume of a multi-volume archive, which this snippet does not "
                                     "read")
            elif kind == FILE:
                if size < 32:
                    raise ValueError(f"{url}: the file header at byte {p} has {size} bytes")
                data, unpacked, _, member_crc, _, version, method, length, _ = struct.unpack_from("<IIBIIBBHI", head, 7)
                q = 32
                if flags & 0x100:                               # sizes of 4 GiB and more
                    high_packed, high_unpacked = struct.unpack_from("<II", head, q)
                    data, unpacked, q = data | high_packed << 32, unpacked | high_unpacked << 32, q + 8
                refused = ""
                if flags & 0x03:
                    refused = "it continues in another volume"
                elif flags & 0x04:
                    refused = "it is encrypted; this snippet reads no password"
                elif method == STORED:
                    if data != unpacked:
                        refused = f"it is stored, but as {data} bytes for {unpacked}"
                elif not STORED < method <= 0x35:
                    refused = f"compression method 0x{method:02x}"
                elif version != 29:
                    refused = (f"it is packed for unpack version {version} (RAR {version // 10}.{version % 10}); "
                               "this snippet unpacks version 29, which RAR 3 and 4 write")
                elif solid or flags & 0x10:
                    refused = "the archive is solid (a member is packed against the ones before it)"
                if flags & 0xE0 != 0xE0:                        # not a directory
                    files.append(_Entry(_name(head[q:q + length], bool(flags & 0x200)), p + size, data, unpacked,
                                        member_crc, method, refused))
            elif flags & 0x8000:                                # any other block that carries data
                if size < 11:
                    raise ValueError(f"{url}: the block header at byte {p} has {size} bytes")
                data = struct.unpack_from("<I", head, 7)[0]
            p += size + data


def _table(lengths: list[int], fail: Callable[[str], Exception]) -> tuple[list[int], int]:
    """(table, bits): the canonical Huffman code of these code lengths as a table over the next `bits` bits of
    the stream (first bit highest), each entry `symbol << 4 | code length`."""
    bits = max(lengths)
    size = 1 << bits
    table = [BAD] * size
    pos = 0
    for symbol in sorted(range(len(lengths)), key=lengths.__getitem__):     # by length, then by symbol
        n = lengths[symbol]
        if n:
            span = 1 << (bits - n)
            table[pos:pos + span] = [symbol << 4 | n] * span
            pos += span
    if pos > size:
        raise fail("a Huffman table of the packed data is over-subscribed")
    return table, bits


def _read_tables(src: bytes, bit: int, old: list[int], fail: Callable[[str], Exception]) -> tuple[tuple, int]:
    """The four Huffman tables of the block that starts at the next whole byte from bit `bit` of `src`, and the
    bit behind them. `old` holds the code lengths of the block before, which the new ones are stated against."""
    pos = bit + (-bit & 7)

    def bits(n: int) -> int:
        nonlocal pos
        at = pos >> 3
        if at + 4 > len(src):
            raise fail("the packed data ends inside a block's Huffman tables")
        value = int.from_bytes(src[at:at + 4], "big") >> (32 - (pos & 7) - n) & ((1 << n) - 1)
        pos += n
        return value

    def symbol(table: tuple[list[int], int]) -> int:
        nonlocal pos
        codes, n = table
        e = codes[bits(n)]
        pos -= n - (e & 15)
        return e >> 4

    if bits(1):
        raise fail("a block is packed with PPMd (RAR's text compression), which this snippet does not unpack")
    if not bits(1):
        old[:] = [0] * HUFF
    pre: list[int] = []
    while len(pre) < BC:
        n = bits(4)
        if n == 15:
            zeros = bits(4)
            pre.extend([0] * (zeros + 2) if zeros else [15])
        else:
            pre.append(n)
    code = _table(pre[:BC], fail)
    lengths: list[int] = []
    while len(lengths) < HUFF:
        n = symbol(code)
        if n < 16:
            lengths.append((n + old[len(lengths)]) & 15)
        elif n < 18:
            if not lengths:
                raise fail("the code lengths start with a repeat")
            lengths.extend([lengths[-1]] * (bits(3) + 3 if n == 16 else bits(7) + 11))
        elif n < 20:
            lengths.extend([0] * (bits(3) + 3 if n == 18 else bits(7) + 11))
        else:
            raise fail("a code length symbol that no code has")
    del lengths[HUFF:]
    old[:] = lengths
    return (_table(lengths[:NC], fail), _table(lengths[NC:NC + DC], fail),
            _table(lengths[NC + DC:NC + DC + LDC], fail), _table(lengths[NC + DC + LDC:], fail)), pos


def _unpack(packed: bytes, size: int, where: str, upto: int | None = None) -> bytes:
    """The `size` bytes that RAR 3 / 4 packed into `packed` (unpack version 29, LZ blocks; not solid). With
    `upto`, only the member's first `upto` bytes: unpacking stops where they are complete."""

    def fail(what: str) -> ValueError:
        return ValueError(f"{where}: {what} (corrupted data, or a variant this unpacker does not know)")

    src = packed + bytes(24)                # the bit reader takes 8 bytes at a time
    limit = len(packed) + 8                 # a refill from beyond this byte has run out of the packed data
    out = bytearray()
    append, frombytes = out.append, int.from_bytes
    old = [0] * HUFF
    target = size if upto is None else min(size, upto)
    d0 = d1 = d2 = d3 = last = bit = 0
    while True:                             # one block
        ((ld, ldn), (dd, ddn), (ldd, lddn), (rd, rdn)), bit = _read_tables(src, bit, old, fail)
        ldm, ddm, lddm, rdm = (1 << ldn) - 1, (1 << ddn) - 1, (1 << lddn) - 1, (1 << rdn) - 1
        p, nb = bit + 7 >> 3, -bit & 7      # next byte of src; bits taken from src and not consumed: the low nb of buf
        buf = src[p - 1] if nb else 0
        low = repeats = 0                   # the last low distance bits, and how often they still repeat
        again = False
        while len(out) < target:
            if nb < 64:                     # one symbol with everything behind it takes at most 64 bits
                if p > limit:
                    raise fail(f"the packed data ends after {len(out)} of {size} unpacked bytes")
                buf = (buf & ((1 << nb) - 1)) << 64 | frombytes(src[p:p + 8], "big")
                p += 8
                nb += 64
            e = ld[buf >> (nb - ldn) & ldm]
            nb -= e & 15
            symbol = e >> 4
            if symbol < 256:
                append(symbol)
                continue
            if symbol >= 271:                               # a match: length, then distance
                slot = symbol - 271
                if slot >= 28:
                    raise fail("a literal/length symbol that no code has")
                length = LDECODE[slot] + 3
                n = LBITS[slot]
                if n:
                    nb -= n
                    length += buf >> nb & ((1 << n) - 1)
                e = dd[buf >> (nb - ddn) & ddm]
                nb -= e & 15
                slot = e >> 4
                if slot >= DC:
                    raise fail("a distance symbol that no code has")
                dist = DDECODE[slot] + 1
                n = DBITS[slot]
                if slot > 9:                                # its low 4 bits have a code of their own
                    if n > 4:
                        nb -= n - 4
                        dist += (buf >> nb & ((1 << (n - 4)) - 1)) << 4
                    if repeats:
                        repeats -= 1
                        dist += low
                    else:
                        e = ldd[buf >> (nb - lddn) & lddm]
                        nb -= e & 15
                        slot = e >> 4
                        if slot == 16:
                            repeats = 15
                            dist += low
                        elif slot < 16:
                            dist += slot
                            low = slot
                        else:
                            raise fail("a low distance symbol that no code has")
                elif n:
                    nb -= n
                    dist += buf >> nb & ((1 << n) - 1)
                if dist >= 0x2000:
                    length += 1
                    if dist >= 0x40000:
                        length += 1
                d3, d2, d1, d0 = d2, d1, d0, dist
                last = length
            elif symbol == 256:                             # end of the block: new tables, or the member's end
                nb -= 1
                again = bool(buf >> nb & 1)
                break
            elif symbol == 257:
                raise fail("the member is packed with a RAR filter (VM code), which this snippet does not undo")
            elif symbol == 258:                             # the last match again
                if not last:
                    continue
                dist, length = d0, last
            elif symbol < 263:                              # one of the four last distances, with a new length
                if symbol == 260:
                    d0, d1 = d1, d0
                elif symbol == 261:
                    d0, d1, d2 = d2, d0, d1
                elif symbol == 262:
                    d0, d1, d2, d3 = d3, d0, d1, d2
                dist = d0
                e = rd[buf >> (nb - rdn) & rdm]
                nb -= e & 15
                slot = e >> 4
                if slot >= RC:
                    raise fail("a repeat length symbol that no code has")
                length = LDECODE[slot] + 2
                n = LBITS[slot]
                if n:
                    nb -= n
                    length += buf >> nb & ((1 << n) - 1)
                last = length
            else:                                           # 263 ... 270: two bytes from a short distance
                slot = symbol - 263
                n = SDBITS[slot]
                nb -= n
                dist = SDDECODE[slot] + 1 + (buf >> nb & ((1 << n) - 1))
                d3, d2, d1, d0 = d2, d1, d0, dist
                length = last = 2
            start = len(out) - dist
            if start < 0 or not dist:
                raise fail(f"a match reaches {dist} bytes back after {len(out)} unpacked bytes")
            if dist >= length:
                out += out[start:start + length]
            else:
                out += (out[start:] * (length // dist + 1))[:length]
        bit = p * 8 - nb
        if not again:
            break
    if bit > len(packed) * 8 or len(out) < target:
        raise fail(f"the packed data ends after {len(out)} of {size} unpacked bytes")
    return bytes(out[:target])


def _member(path: Path, entry: _Entry, url: str, upto: int | None = None) -> bytes:
    """The unpacked bytes of one member, checked against the CRC-32 of its header. With `upto`, its first `upto`
    bytes only (a picture's header), which the CRC-32 of the whole cannot check."""
    where = f"{url}: member {entry.name!r}"
    if entry.refused:
        raise ValueError(f"{where} cannot be unpacked: {entry.refused}")
    stored = entry.method == STORED
    with open(path, "rb") as fh:
        fh.seek(entry.offset)
        data = fh.read(entry.packed if upto is None or not stored else min(upto, entry.packed))
    if len(data) < (entry.packed if upto is None or not stored else min(upto, entry.packed)):
        raise ValueError(f"{where}: the archive ends inside its {entry.packed} packed bytes")
    if upto is not None:
        return data if stored else _unpack(data, entry.size, where, upto)
    if not stored:
        data = _unpack(data, entry.size, where)
    if zlib.crc32(data) != entry.crc:
        raise ValueError(f"{where}: its {len(data)} unpacked bytes fail the CRC-32 of its header (corrupted "
                         "archive, or a variant of RAR's packing this snippet does not know)")
    return data


class _Image(NamedTuple):
    """What a picture's header says: its size, and what it is, for an error."""
    height: int
    width: int
    kind: str


class _Unread(ValueError):
    """A member that is not a picture this snippet reads; the text says what it is instead."""


def _png(head: bytes, where: str) -> _Image:
    """What the IHDR of a PNG says, from the file's first 33 bytes."""
    if len(head) < IHDR or head[8:16] != b"\x00\x00\x00\x0dIHDR" or \
            zlib.crc32(head[12:29]) != int.from_bytes(head[29:33], "big"):
        raise ValueError(f"{where}: a PNG signature without a valid IHDR chunk behind it (a damaged file)")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    bits, colour = head[24], head[25]
    kind = f"{bits}-bit {COLOURS.get(colour, f'colour type {colour}')} PNG"
    if not (width and height):
        raise ValueError(f"{where}: a PNG of {width} x {height} pixels (width x height)")
    if bits not in DEPTHS.get(colour, ()):
        raise _Unread(kind)
    return _Image(height, width, kind)


def _frame(data: bytes, where: str) -> _Image | int:
    """The frame header (SOF) of the JPEG that starts with `data`, or the number of the file's first bytes
    that finding it takes where `data` is shorter. The segments before it (JFIF, Exif, ICC profile, tables) are
    passed over by their lengths."""
    pos = 2
    while True:
        if len(data) < pos + 4:
            return pos + 4
        marker = data[pos + 1]
        if data[pos] != 0xFF:
            raise ValueError(f"{where}: byte {pos} of the JPEG is {data[pos]:#04x} where a marker starts with "
                             "0xff (a damaged file)")
        if marker == 0xFF:                                  # a fill byte before a marker
            pos += 1
        elif marker == 0x01 or 0xD0 <= marker <= 0xD7:      # markers without a segment
            pos += 2
        elif marker in (0xD9, 0xDA):
            raise ValueError(f"{where}: the JPEG has no frame header (SOF) before its "
                             f"{'first scan' if marker == 0xDA else 'end'} (a damaged file)")
        else:
            length = int.from_bytes(data[pos + 2:pos + 4], "big")
            if marker in FRAMES:
                if len(data) < pos + 10:
                    return pos + 10
                height = int.from_bytes(data[pos + 5:pos + 7], "big")
                width = int.from_bytes(data[pos + 7:pos + 9], "big")
                bits, samples = data[pos + 4], data[pos + 9]
                if length < 8 or not (height and width and samples):
                    raise ValueError(f"{where}: the JPEG's frame header states {width} x {height} pixels (width x "
                                     f"height) of {samples} components in {length} bytes; a height given after "
                                     "the scan (DNL) is not read")
                colour = "grey" if samples == 1 else "colour" if samples == 3 else f"{samples}-component"
                kind = f"{bits}-bit {colour} JPEG"
                if bits != 8 or samples not in (1, 3):
                    raise _Unread(kind)
                return _Image(height, width, kind)
            if length < 2:
                raise ValueError(f"{where}: the segment at byte {pos} of the JPEG states a length of {length} (a "
                                 "damaged file)")
            pos += 2 + length


def _image(path: Path, entry: _Entry, url: str) -> _Image:
    """The size of the picture a member holds, from as many of its first bytes as its header takes: read as they
    are from a stored member, unpacked from the start of a compressed one. Raises _Unread for a member that is
    not a picture this snippet reads. Kept for the process, so the arrays of one binding read a header once."""
    key = (str(path), entry.offset)
    known = _IMAGES.get(key)
    if known is None:
        where = f"{url}: member {entry.name!r}"
        n = FIRST
        while True:
            data = _member(path, entry, url, n)
            if data[:8] == PNG:
                try:
                    known = _png(data[:IHDR], where)
                except _Unread as what:
                    known = str(what)
                break
            if data[:3] != SOI:
                known = "not a PNG or a JPEG by its first bytes" if data else "an empty file"
                break
            try:
                found = _frame(data, where)
            except _Unread as what:
                known = str(what)
                break
            if isinstance(found, _Image):
                known = found
                break
            if len(data) >= entry.size:
                raise ValueError(f"{where}: the JPEG ends after {entry.size} bytes, before its frame header (a "
                                 "damaged file)")
            n = max(found + FIRST, 2 * n)
        _IMAGES[key] = known
    if isinstance(known, str):
        raise _Unread(known)
    return known


def _pixels(data: bytes, image: _Image, where: str) -> np.ndarray:
    """A picture's file as (3, height, width) uint8: R, G, B. A grey picture gives its sample three times; the
    alpha sample of a PNG is left out; a palette index is its palette colour."""
    decode = imagecodecs.png_decode if data[:8] == PNG else imagecodecs.jpeg8_decode
    try:
        a = np.asarray(decode(data))
    except Exception as e:          # imagecodecs raises its own error types
        raise ValueError(f"{where}: the {image.kind} could not be decoded ({type(e).__name__}: {e})") from None
    if a.ndim == 2:
        a = a[..., None]
    if a.dtype != np.uint8 or a.ndim != 3 or a.shape[:2] != (image.height, image.width) or \
            not 1 <= a.shape[2] <= 4:
        raise ValueError(f"{where} decodes to {a.dtype} {a.shape}, not to uint8 samples of the {image.height} x "
                         f"{image.width} pixels (height x width) its header states ({image.kind}); not read")
    if a.shape[2] <= 2:             # grey, or grey with alpha
        return np.ascontiguousarray(np.broadcast_to(a[..., 0], (3, image.height, image.width)))
    return np.ascontiguousarray(np.moveaxis(a[..., :3], 2, 0))


def _natural(name: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (img_2 before img_10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", name) if p], name


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.png`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _counted(count: dict[str, int], shown: int = SHOWN) -> str:
    """'name' (n), ... in natural order, cut after `shown`."""
    items = sorted(count.items(), key=lambda kv: _natural(kv[0]))
    return ", ".join(f"{k!r} ({n})" for k, n in items[:shown]) + \
        (f" and {len(items) - shown} more" if len(items) > shown else "")


def _ending(name: str) -> str:
    base = name.rpartition("/")[2]
    return base[base.rfind("."):] if "." in base else "(no ending)"


def _folder_said(path: Path, url: str, files: list[_Entry]) -> str:
    """The files of one folder for an error: how many of each ending, and the heights and widths of the pictures
    among them, from their headers."""
    endings: dict[str, int] = {}
    kinds: dict[str, int] = {}
    images: list[_Image] = []
    other = 0
    for e in files:
        endings[_ending(e.name)] = endings.get(_ending(e.name), 0) + 1
        try:
            image = _image(path, e, url)
        except ValueError:          # not a picture, or one this snippet cannot unpack: `members` says which
            other += 1
            continue
        images.append(image)
        kinds[image.kind] = kinds.get(image.kind, 0) + 1
    said = ", ".join(f"{n} {ending}" for ending, n in sorted(endings.items()))
    if images:
        heights, widths = sorted(i.height for i in images), sorted(i.width for i in images)
        half = len(images) // 2
        said += ("; " + ", ".join(f"{n} {kind}" for kind, n in sorted(kinds.items()))
                 + f"; {heights[0]} to {heights[-1]} high and {widths[0]} to {widths[-1]} wide, half at most "
                   f"{heights[half]} high and {widths[half]} wide")
    if other:
        said += f"; {other} not pictures this snippet reads"
    return said


def _offer(path: Path, url: str, entries: list[_Entry]) -> str:
    """What the archive holds, for an error: its folders as globs with their files by ending, what the pictures
    are and their heights and widths (read from each file's header), and the globs that span the folders of one
    parent."""
    folders: dict[str, list[_Entry]] = {}
    parents: dict[str, set[str]] = {}
    for e in entries:
        if _sidecar(e.name):
            continue
        folder = e.name.rpartition("/")[0]
        folders.setdefault(folder, []).append(e)
        if folder:
            parents.setdefault(folder.rpartition("/")[0], set()).add(folder)
    if not folders:
        return "the archive has no file members"
    names = sorted(folders, key=_natural)
    spans = {(p + "/" if p else "") + "*": sum(len(folders[f]) for f in inside)
             for p, inside in parents.items() if len(inside) > 1}
    return (f"the archive's {sum(map(len, folders.values()))} files lie in {len(folders)} "
            f"folder{'s' if len(folders) > 1 else ''}, here as globs with their files by ending, what the "
            "pictures are, and their heights and widths in pixels: "
            + "; ".join(f"{(f + '/' if f else '') + '*'!r} ({_folder_said(path, url, folders[f])})"
                        for f in names[:SHOWN])
            + (f"; and {len(names) - SHOWN} more folders" if len(names) > SHOWN else "")
            + (". A glob that spans the folders of one parent: " + _counted(spans, 12) if spans else ""))


def _matching(path: Path, url: str, entries: list[_Entry], pattern: object) -> list[_Entry]:
    """The files that params.members names (a glob whose `*` also crosses `/`, or one full name), in the order
    of their names."""
    if not (isinstance(pattern, str) and pattern):
        raise ValueError(f"{url}: set params.members to a glob over the member names of the RAR archive (fnmatch "
                         f"syntax, case-sensitive, * also crosses /) such as 'images/train/*', or to one member's "
                         f"full name; got {pattern!r}. {_offer(path, url, entries)}")
    pattern = pattern.replace("\\", "/")
    found = sorted((e for e in entries if e.name == pattern or (fnmatchcase(e.name, pattern)
                                                               and not _sidecar(e.name))),
                   key=lambda e: _natural(e.name))
    if not found:
        raise ValueError(f"{url}: no member matches params.members {pattern!r}; {_offer(path, url, entries)}")
    for a, b in zip(found, found[1:]):
        if a.name == b.name:
            raise ValueError(f"{url}: params.members {pattern!r} matches the member name {a.name!r}, which the "
                             "archive holds twice")
    for e in found:
        if e.refused:
            raise ValueError(f"{url}: member {e.name!r} cannot be unpacked: {e.refused}")
    return found


def _groups(items: list[tuple[str, str]]) -> str:
    """(group, member name) pairs as 'group (n files: first names)', the largest group first."""
    by: dict[str, list[str]] = {}
    for group, name in items:
        by.setdefault(group, []).append(name)
    groups = sorted(by.items(), key=lambda kv: -len(kv[1]))     # stable: ties in the order of their first member
    return "; ".join(f"{g} ({len(v)} file{'s' if len(v) > 1 else ''}: " + ", ".join(map(repr, v[:NAMED]))
                     + (", ..." if len(v) > NAMED else "") + ")" for g, v in groups[:SHOWN]) + \
        (f"; and {len(groups) - SHOWN} more" if len(groups) > SHOWN else "")


def _images(path: Path, url: str, matched: list[_Entry]) -> list[_Image]:
    """The header of every matched member, so that the canvas and each file's place on it are known before any
    read: the first bytes of a stored member, the start of a compressed one unpacked. No pixel is decoded."""
    images: list[_Image] = []
    unread: list[tuple[str, str]] = []
    for e in matched:
        try:
            images.append(_image(path, e, url))
        except _Unread as what:
            unread.append((str(what), e.name))
    if unread:
        raise ValueError(f"{url}: {len(unread)} of the {len(matched)} members that params.members matches are "
                         f"not pictures this snippet reads: {_groups(unread)}. It reads PNGs (grey, RGB, with "
                         "alpha or without, of 8 bits; palette) and JPEGs (grey or colour, 8 bits), told apart "
                         "by their first bytes. Narrow params.members so that it leaves these out")
    return images


def _sizes(matched: list[_Entry], images: list[_Image]) -> str:
    """The heights and widths of the matched pictures, for an error: what a canvas has to hold."""
    n = len(images)
    heights, widths = sorted(i.height for i in images), sorted(i.width for i in images)
    held, edge = [], 32
    while True:
        count = sum(i.height <= edge and i.width <= edge for i in images)
        held.append(f"[{edge}, {edge}] holds {count}")
        if count == n:
            break
        edge *= 2
    share = "; ".join(f"{name} are at most {heights[min(n - 1, int(n * q))]} high and "
                      f"{widths[min(n - 1, int(n * q))]} wide"
                      for q, name in ((0.5, "half"), (0.9, "90%"), (0.99, "99%")))
    largest = sorted(range(n), key=lambda k: -images[k].height * images[k].width)[:5]
    return (f"The {n} pictures that params.members matches are {heights[0]} to {heights[-1]} pixels high and "
            f"{widths[0]} to {widths[-1]} wide, in {len({(i.height, i.width) for i in images})} different sizes "
            f"(height x width): {share}. A canvas of {', of '.join(held)}; the smallest that holds them all is "
            f"[{heights[-1]}, {widths[-1]}], which is every plane when params.canvas and params.above are left "
            "out. The largest are "
            + ", ".join(f"{matched[k].name!r} ({images[k].height} x {images[k].width})" for k in largest))


def _fitting(url: str, matched: list[_Entry], images: list[_Image], canvas: object,
             above: object) -> tuple[list[int], tuple[int, int]]:
    """Which of the matched pictures the array holds, and the height and width of its planes: the ones that fit
    on params.canvas and do not fit on params.above, each where it is given, on params.canvas or else on the
    smallest canvas that holds them."""
    for name, value in (("canvas", canvas), ("above", above)):
        if value is not None and not (isinstance(value, list) and len(value) == 2 and all(
                isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value)):
            raise ValueError(f"{url}: params.{name} must be [height, width], got {value!r}. "
                             f"{_sizes(matched, images)}")
    kept = [k for k, i in enumerate(images)
            if (canvas is None or (i.height <= canvas[0] and i.width <= canvas[1]))
            and (above is None or i.height > above[0] or i.width > above[1])]
    if not kept:
        raise ValueError(f"{url}: no picture " + " and ".join(
            ([f"fits on params.canvas {canvas}"] if canvas is not None else [])
            + ([f"is higher or wider than params.above {above}"] if above is not None else []))
            + f". {_sizes(matched, images)}")
    if canvas is not None:
        return kept, (canvas[0], canvas[1])
    return kept, (max(images[k].height for k in kept), max(images[k].width for k in kept))


def _folder(name: str) -> str:
    """The name of the folder a member lies in: its class."""
    return name.rpartition("/")[0].rpartition("/")[2]


def _class_ids(url: str, matched: list[_Entry], classes: object) -> list[int]:
    """The id that params.classes gives each member's folder."""
    loose = [e.name for e in matched if "/" not in e.name]
    if loose:
        raise ValueError(f"{url}: {len(loose)} of the {len(matched)} members that params.members matches lie in "
                         f"no folder, so they have no class ({', '.join(map(repr, loose[:NAMED]))}"
                         f"{', ...' if len(loose) > NAMED else ''}). Narrow params.members to the files in class "
                         "folders")
    count: dict[str, int] = {}
    for e in matched:
        count[_folder(e.name)] = count.get(_folder(e.name), 0) + 1
    lie = (f"The {len(matched)} members that params.members matches lie in these folders (the name of a file's "
           f"folder is its class): {_counted(count)}")
    if not (isinstance(classes, dict) and classes and all(
            isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 255
            for k, v in classes.items())):
        raise ValueError(f"{url}: params.classes must map folder names to class ids from 1 to 255, such as "
                         f"{{normal: 1, teardrop: 2}}, got {classes!r}. {lie}")
    missing = {k: n for k, n in count.items() if k not in classes}
    if missing:
        raise ValueError(f"{url}: params.classes names no id for the folder{'s' if len(missing) > 1 else ''} "
                         f"{_counted(missing)}; it names {sorted(classes)}. {lie}. Give every folder an id in "
                         "params.classes, or narrow params.members to the folders that are classes")
    return [classes[_folder(e.name)] for e in matched]


class _Planes:
    """The chosen members as z planes on a canvas, each file at the top left of its plane and 0 beyond it. With
    `ids`, the label: plane k is ids[k] over the height x width of file k, and no file is read. Without, the
    pictures: a member is unpacked, checked and decoded when a read first asks for its plane; the plane decoded
    last is kept."""

    access = "plane"            # a picture is one compressed stream: any region of a plane costs its member whole
    voxel_size_nm = None        # the crops state no pixel size (JFIF density and PNG pHYs are print densities)
    dtype = np.dtype(np.uint8)

    def __init__(self, path: Path, url: str, members: list[_Entry], images: list[_Image],
                 canvas: tuple[int, int], ids: list[int] | None):
        self._path, self._url, self._members, self._images, self._ids = path, url, members, images, ids
        self._plane_shape = canvas if ids is not None else (3,) + canvas
        self.axes = "zyx" if ids is not None else "zcyx"
        self.shape = (len(members),) + self._plane_shape
        self._last: tuple[int, np.ndarray] | None = None

    def _built(self, k: int) -> np.ndarray:
        image = self._images[k]
        plane = np.zeros(self._plane_shape, self.dtype)
        if self._ids is not None:
            plane[:image.height, :image.width] = self._ids[k]
            return plane
        entry = self._members[k]
        where = f"{self._url}: member {entry.name!r}"
        plane[:, :image.height, :image.width] = _pixels(_member(self._path, entry, self._url), image, where)
        return plane

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = None       # the plane kept is dropped before the next one is built
            self._last = (k, self._built(k))
        return self._last[1]

    def read(self, region: Region) -> np.ndarray:
        index = tuple(region.get(a, slice(None)) for a in self.axes[1:])    # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.array(self._plane(range(len(self._members))[z])[index])   # IndexError out of range, as numpy
        planes = [np.array(self._plane(k)[index]) for k in range(len(self._members))[z]]
        if not planes:              # an empty z range, as numpy
            return np.empty((0,) + np.empty(self._plane_shape, bool)[index].shape, self.dtype)
        return np.stack(planes)


def _staged(io: IO, url: str) -> Path:
    """The archive, staged whole: the plain url of a RAR archive, or `<zip url>::<member>` for one that is a
    member of a zip (inflated and checked against the zip's CRC by io.fetch)."""
    zipped, _, member = url.partition("::") if url.find("::", url.find("://") + 3) >= 0 else (url, "", "")
    try:
        path = io.fetch(url)
    except KeyError:                # io's answer for a member the zip does not have
        names = [n for n in io.list(zipped) if not n.endswith("/")]
        if not member or member in names:
            raise
        raise ValueError(f"{url}: the zip has no member {member!r}; its {len(names)} members: "
                         f"{sorted(names, key=_natural)[:SHOWN]}"
                         + (f" and {len(names) - SHOWN} more" if len(names) > SHOWN else "")) from None
    with open(path, "rb") as fh:
        first = fh.read(4)
    if first == ZIP and not member:
        names = [n for n in io.list(url) if not n.endswith("/")]
        raise ValueError(f"{url} is a zip, not a RAR archive: name the member that is the RAR archive as "
                         f"'<zip url>::<member>'. Its {len(names)} members: {sorted(names, key=_natural)[:SHOWN]}"
                         + (f" and {len(names) - SHOWN} more" if len(names) > SHOWN else ""))
    return path


def open_array(src: Source, io: IO) -> Array:
    urls = list(src.urls)
    if len(urls) != 1:
        raise ValueError("urls: one url, the plain url of a RAR 4 archive or '<zip url>::<member>' for an archive "
                         "that is a member of a zip; the pictures inside it are chosen by params.members. Got "
                         f"{urls}")
    url = urls[0]
    path = _staged(io, url)
    entries = _LISTED.get(str(path))
    if entries is None:
        entries = _LISTED[str(path)] = _entries(path, url)
    matched = _matching(path, url, entries, src.params.get("members"))
    classes = src.params.get("classes")
    ids = None if classes is None else _class_ids(url, matched, classes)
    images = _images(path, url, matched)
    kept, canvas = _fitting(url, matched, images, src.params.get("canvas"), src.params.get("above"))
    return _Planes(path, url, [matched[k] for k in kept], [images[k] for k in kept], canvas,
                   None if ids is None else [ids[k] for k in kept])
