"""A column of PNG images of differing sizes in Apache Parquet tables, one row per z plane on a canvas, and the
class of each row, from an integer column of the same tables, as a label on the same planes.

A Parquet file is a table: here each row is one sample, a column holds the sample's image as the bytes of a PNG
file (a Hugging Face `Image` column is a struct of `bytes` and `path`) and another column its class as a whole
number (a Hugging Face `ClassLabel`). The images differ in height and width from row to row, so a row is put
unchanged in the centre of a plane of `params.canvas` with 0 around it. z is the row of the tables, taken
through the urls in their order, without the rows the size params leave out.

The sizes are in the PNG headers and nowhere else in the file, so `open_array` reads the header of every row of
the image column: every data page of that column, nothing decoded. With them it knows before any read which rows
fit the canvas, and a label knows where each row's image lies on its plane. The pass is kept for the process, so
the arrays of one binding make it once.

No Parquet library is on the allowlist, so the file is parsed here: the footer and the page headers are Thrift
compact structs, a page's values are PLAIN (length-prefixed byte strings, little-endian integers) or indices
into a dictionary page, with definition levels in front that say which rows are null.
"""
import json
import operator
import struct
from bisect import bisect_right
from typing import BinaryIO, Callable, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAGIC = b"PAR1"
TYPES = ("boolean", "int32", "int64", "int96", "float", "double", "binary", "fixed-length binary")
INT32, INT64, BYTE_ARRAY = 1, 2, 6
INTEGERS = {INT32: "<i4", INT64: "<i8"}
INT_CONVERTED = range(11, 19)           # ConvertedType UINT_8 .. INT_64: a whole number, as one without a type is
CODECS = {0: "uncompressed", 1: "snappy", 2: "gzip", 3: "lzo", 4: "brotli", 5: "lz4 (Hadoop framing)", 6: "zstd",
          7: "lz4_raw"}
ENCODINGS = {0: "PLAIN", 2: "PLAIN_DICTIONARY", 3: "RLE", 4: "BIT_PACKED", 5: "DELTA_BINARY_PACKED",
             6: "DELTA_LENGTH_BYTE_ARRAY", 7: "DELTA_BYTE_ARRAY", 8: "RLE_DICTIONARY", 9: "BYTE_STREAM_SPLIT"}
PLAIN, DICTIONARY, RLE = 0, (2, 8), 3
DATA_V1, DICTIONARY_PAGE, DATA_V2 = 0, 2, 3     # PageHeader.type
HEADER_GUESS = 1024                     # bytes read for a page header at first; one with statistics can be longer
HEADER_MOST = 1 << 24
SPAN = 32 << 20                         # adjacent pages are read together up to this many bytes
T = TypeVar("T")
SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_HEADER = 33                         # signature (8) + IHDR chunk (4 length, 4 type, 13 data, 4 crc)
SAMPLES = {0: 1, 2: 3, 4: 2, 6: 4}      # PNG colour type -> samples per pixel: grey, RGB, grey+alpha, RGBA
KINDS = {0: "grey", 2: "RGB", 4: "grey+alpha", 6: "RGBA"}
DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 4: (8, 16), 6: (8, 16)}
LISTED = 300                            # class names an error lists


# ---- Thrift compact protocol: a struct is returned as {field id: value}, nested structs and lists alike ----

def _varint(b: bytes, p: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = b[p]
        p += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, p
        shift += 7


def _zigzag(n: int) -> int:
    return (n >> 1) ^ -(n & 1)


def _value(b: bytes, p: int, kind: int) -> tuple[object, int]:
    if kind in (1, 2):                              # a bool field: the value is in the type
        return kind == 1, p
    if kind == 3:
        return struct.unpack_from("b", b, p)[0], p + 1
    if kind in (4, 5, 6):                           # i16, i32, i64
        n, p = _varint(b, p)
        return _zigzag(n), p
    if kind == 7:
        return struct.unpack_from("<d", b, p)[0], p + 8
    if kind == 8:                                   # binary or string
        n, p = _varint(b, p)
        if p + n > len(b):
            raise IndexError("a string runs past the end")
        return bytes(b[p:p + n]), p + n
    if kind in (9, 10):                             # list, set
        head = b[p]
        p += 1
        n, kind = head >> 4, head & 15
        if n == 15:
            n, p = _varint(b, p)
        items = []
        for _ in range(n):
            if kind in (1, 2):                      # a bool in a list is a byte
                item, p = b[p] == 1, p + 1
            else:
                item, p = _value(b, p, kind)
            items.append(item)
        return items, p
    if kind == 12:
        return _struct(b, p)
    raise ValueError(f"Thrift compact type {kind} is not one Parquet metadata uses")


def _struct(b: bytes, p: int) -> tuple[dict, int]:
    """The struct at b[p:] and the position after it. A buffer that ends inside it raises IndexError or
    struct.error."""
    out: dict = {}
    field = 0
    while True:
        head = b[p]
        p += 1
        if not head:
            return out, p
        if head >> 4:
            field += head >> 4
        else:
            n, p = _varint(b, p)
            field = _zigzag(n)
        out[field], p = _value(b, p, head & 15)


# ---- Parquet ----

def _hybrid(b: bytes, p: int, width: int, n: int) -> np.ndarray:
    """n values of `width` bits in Parquet's RLE/bit-packed hybrid encoding, starting at b[p]."""
    out = np.empty(n, np.int64)
    done = 0
    while done < n:
        head, p = _varint(b, p)
        if head & 1:                                # groups of 8 values, bit-packed from the low bit
            size = (head >> 1) * width
            m = min((head >> 1) * 8, n - done)
            if p + size > len(b):
                raise IndexError("a bit-packed run runs past the end")
            bits = np.unpackbits(np.frombuffer(b, np.uint8, size, p), bitorder="little")[:m * width]
            out[done:done + m] = bits.reshape(m, width).astype(np.int64) @ (1 << np.arange(width, dtype=np.int64))
            p += size
        else:                                       # one value, repeated
            size = (width + 7) // 8
            m = min(head >> 1, n - done)
            if p + size > len(b):
                raise IndexError("a run's value runs past the end")
            out[done:done + m] = int.from_bytes(b[p:p + size], "little")
            p += size
        if not m:
            raise ValueError("an empty run")
        done += m
    return out


def _plain(b: memoryview, p: int, n: int) -> list[memoryview]:
    """n PLAIN byte strings (4-byte little-endian length, then the bytes) starting at b[p], not copied."""
    out = []
    for _ in range(n):
        (size,) = struct.unpack_from("<I", b, p)
        p += 4
        if p + size > len(b):
            raise IndexError("a value runs past the end of its page")
        out.append(b[p:p + size])
        p += size
    return out


def _inflate(what: str, data: memoryview, codec: int, size: int) -> memoryview:
    if codec == 0:
        return data
    raw = bytes(data)
    if codec == 1:
        out = imagecodecs.snappy_decode(raw)
    elif codec == 2:
        out = imagecodecs.gzip_decode(raw)
    elif codec == 4:
        out = imagecodecs.brotli_decode(raw)
    elif codec == 6:
        out = imagecodecs.zstd_decode(raw)
    elif codec == 7:
        out = imagecodecs.lz4_decode(raw, header=False, out=size)
    else:
        raise ValueError(f"{what}: pages compressed with {CODECS.get(codec, codec)}, which this snippet does not inflate "
                         "(it reads uncompressed, snappy, gzip, brotli, zstd and lz4_raw)")
    if len(out) != size:
        raise ValueError(f"{what}: a page inflates to {len(out)} bytes, its header says {size}")
    return memoryview(out)


def _reading(io: IO, url: str, work: Callable[[BinaryIO], T]) -> T:
    """`work(the open file)`: read by range, or from the whole file, staged, where ranges will not do (a
    server that ignores Range, a deflated zip member), which the open or the first read says."""
    try:
        with io.open(url) as fh:
            return work(fh)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            return work(fh)


def _footer(io: IO, url: str) -> tuple[dict, bytes]:
    """The file's FileMetaData, and the bytes it was parsed from (they tell one state of a file from another)."""
    def read(fh: BinaryIO) -> bytes:
        size = fh.seek(0, 2)
        fh.seek(max(size - 8, 0))
        tail = fh.read(8)
        if len(tail) < 8 or tail[4:] != MAGIC:
            fh.seek(0)
            what = ("an encrypted Parquet file (footer magic PARE), which this snippet does not read"
                    if tail[4:] == b"PARE" else f"not a Parquet file: it starts {fh.read(8)!r} and ends {tail!r}")
            raise ValueError(f"{url}: {what}")
        (length,) = struct.unpack("<I", tail[:4])
        if length > size - 8:
            raise ValueError(f"{url}: the footer says it is {length} bytes long in a file of {size}")
        fh.seek(size - 8 - length)
        return fh.read(length)

    data = _reading(io, url, read)
    try:
        meta, _ = _struct(data, 0)
        if not isinstance(meta.get(2), list) or not isinstance(meta.get(4, []), list):
            raise ValueError("no schema")
    except (IndexError, ValueError, struct.error, RecursionError) as e:
        raise ValueError(f"{url}: the Parquet footer cannot be parsed ({type(e).__name__}: {e})") from None
    return meta, data


class _Leaf:
    """A leaf of the schema: one stored column."""

    def __init__(self, index: int, path: tuple[str, ...], element: dict, max_def: int, max_rep: int):
        self.index, self.path, self.max_def, self.max_rep = index, path, max_def, max_rep
        self.type = element.get(1)
        self.text = 6 in element or 10 in element   # a converted or logical type: a string, JSON, a decimal...
        logical = element.get(10)
        self.whole = self.type in INTEGERS and (not self.text or element.get(6) in INT_CONVERTED
                                                or (isinstance(logical, dict) and 10 in logical))
        # how params.column names it: a struct of `bytes` and `path` (an Image column) by the struct's name
        self.name = ".".join(path[:-1] if len(path) > 1 and path[-1] == "bytes" else path)

    @property
    def images(self) -> bool:
        return self.type == BYTE_ARRAY and not self.text and not self.max_rep

    @property
    def classes(self) -> bool:
        return self.whole and not self.max_rep

    def __str__(self) -> str:
        kind = TYPES[self.type] if isinstance(self.type, int) and 0 <= self.type < len(TYPES) else "?"
        if self.type == BYTE_ARRAY and self.text:
            kind = "string"
        elif self.type in INTEGERS and not self.whole:
            kind += ", a date, time or decimal"
        return f"{'.'.join(self.path)} ({kind}{', a list' if self.max_rep else ''})"


def _leaves(schema: list[dict]) -> list[_Leaf]:
    leaves: list[_Leaf] = []

    def walk(i: int, path: tuple[str, ...], max_def: int, max_rep: int) -> int:
        element = schema[i]
        if i:       # the root is the table, not a column
            path += (element.get(4, b"").decode("utf-8", "replace"),)
            max_def += element.get(3, 0) != 0       # optional or repeated: one more definition level
            max_rep += element.get(3, 0) == 2
        children = element.get(5, 0)
        if i and not children:
            leaves.append(_Leaf(len(leaves), path, element, max_def, max_rep))
        i += 1
        for _ in range(children):
            i = walk(i, path, max_def, max_rep)
        return i

    walk(0, (), 0, 0)
    return leaves


def _names(meta: dict, column: str) -> list[str] | None:
    """The class names a Hugging Face `ClassLabel` column states in the footer (`huggingface` key: info.features),
    in the order of the column's numbers; None for a column the footer names no classes of."""
    for pair in meta.get(5) or []:
        if isinstance(pair, dict) and pair.get(1) == b"huggingface":
            try:
                feature = json.loads(pair.get(2, b""))["info"]["features"][column]
                names = feature["names"]
            except (ValueError, KeyError, TypeError):
                return None
            if isinstance(names, list) and names and all(isinstance(name, str) for name in names):
                return names
    return None


class _Chunk:
    """One column chunk: the rows of one column in one row group of one file."""

    def __init__(self, io: IO, url: str, leaf: _Leaf, group: int, rows: int, chunk: dict):
        meta = chunk.get(3)
        self.what = f"{url}: column {'.'.join(leaf.path)!r}, row group {group}"
        if chunk.get(1) or not isinstance(meta, dict):
            raise ValueError(f"{self.what}: its pages are in another file or its metadata is encrypted")
        self._io, self.url, self.rows = io, url, rows
        self._codec, self._max_def, self._type = meta[4], leaf.max_def, leaf.type
        data, dictionary = meta[9], meta.get(11) or 0
        self._start = dictionary if 0 < dictionary < data else data     # the chunk's first page
        self._end = self._start + meta[7]
        self._index = (chunk[4], chunk[5]) if chunk.get(4) and chunk.get(5) else None    # the OffsetIndex
        self._pages: list[tuple[int, int, int]] | None = None   # data pages: (first row, offset, size with header)
        self._walked = (self._start, 0)         # without an index: the next page header to read, the rows before it
        self._dictionary: list | None = None
        self._kept: tuple[int, list] = (0, [])  # the last page read: first row, its rows

    def row(self, i: int) -> memoryview | int:
        """The value of row i of the chunk."""
        first, values = self._kept
        if not first <= i < first + len(values):
            first, values = self._parsed(f"the page of row {i}", lambda fh: self._read(fh, i))
            if not i < first + len(values):
                raise ValueError(f"{self.what}: the page at row {first} holds {len(values)} rows, the page index "
                                 f"says row {i} is among them")
            self._kept = (first, values)
        value = values[i - first]
        if value is None:
            raise ValueError(f"{self.what}: row {i} is null")
        return value

    def each(self, take: Callable[[memoryview | int | None], T]) -> list[T]:
        """`take(value)` of every row of the chunk in row order, None being a null: every data page is read, the
        adjacent ones together, and no page is kept."""
        def work(fh: BinaryIO) -> list[T]:
            if self.rows:
                self._locate(fh, self.rows - 1)
            pages, out, k = self._pages or [], [], 0
            while k < len(pages):
                j, start, end = k, pages[k][1], pages[k][1] + pages[k][2]
                while j + 1 < len(pages) and pages[j + 1][1] == end and end + pages[j + 1][2] - start <= SPAN:
                    j, end = j + 1, end + pages[j + 1][2]
                fh.seek(start)
                data = memoryview(fh.read(end - start))
                for first, offset, size in pages[k:j + 1]:
                    if first != len(out):
                        raise ValueError(f"{self.what}: the page at byte {offset} starts at row {first} by the "
                                         f"page index, and the pages before it hold {len(out)} rows")
                    values = self._values(fh, *self._split(data[offset - start:offset - start + size], offset))
                    out.extend(take(value) for value in values)
                k = j + 1
            if len(out) != self.rows:
                raise ValueError(f"{self.what}: its pages hold {len(out)} rows, the footer says {self.rows}")
            return out

        return self._parsed("a page", work)

    def _parsed(self, which: str, work: Callable[[BinaryIO], T]) -> T:
        try:
            return _reading(self._io, self.url, work)
        except (IndexError, KeyError, TypeError, struct.error) as e:
            raise ValueError(f"{self.what}: {which} cannot be parsed ({type(e).__name__}: {e})") from None

    def _read(self, fh: BinaryIO, i: int) -> tuple[int, list]:
        """The data page that holds row i: its first row and its rows."""
        first, offset, size = self._locate(fh, i)
        fh.seek(offset)
        return first, self._values(fh, *self._split(memoryview(fh.read(size)), offset))

    def _locate(self, fh: BinaryIO, i: int) -> tuple[int, int, int]:
        """The data page that holds row i: (its first row, its offset, its size)."""
        if self._pages is None:
            self._pages = []
            if self._index:
                fh.seek(self._index[0])
                index, _ = _struct(fh.read(self._index[1]), 0)
                self._pages = [(loc[3], loc[1], loc[2]) for loc in index[1]]
                self._walked = (self._end, self.rows)
        offset, rows = self._walked
        while rows <= i:                        # no offset index: read page headers up to the row's page
            if offset >= self._end:
                raise ValueError(f"{self.what}: its pages hold {rows} rows, the footer says {self.rows}")
            header, length = self._header(fh, offset)
            n = {DATA_V1: lambda: header[5][1], DATA_V2: lambda: header[8][3]}.get(header[1], lambda: 0)()
            if header[3] < 0 or n < 0:
                raise ValueError(f"{self.what}: the page header at byte {offset} has a negative size")
            if n:
                self._pages.append((rows, offset, length + header[3]))
            offset, rows = offset + length + header[3], rows + n
            self._walked = (offset, rows)
        if not self._pages:
            raise ValueError(f"{self.what}: the page index names no page")
        return self._pages[max(bisect_right(self._pages, i, key=lambda page: page[0]) - 1, 0)]

    def _header(self, fh: BinaryIO, offset: int) -> tuple[dict, int]:
        """The page header at `offset` and its length."""
        size = HEADER_GUESS
        while True:
            fh.seek(offset)
            data = fh.read(size)
            try:
                return _struct(data, 0)
            except (IndexError, struct.error):
                if len(data) < size or size >= HEADER_MOST:
                    raise ValueError(f"{self.what}: no page header at byte {offset}") from None
                size *= 8

    def _split(self, data: memoryview, offset: int) -> tuple[dict, memoryview]:
        """The page whose bytes are `data` (it lies at `offset`): its header and its body as stored."""
        header, length = _struct(data, 0)
        if header[3] < 0 or length + header[3] > len(data):
            raise ValueError(f"{self.what}: the page at byte {offset} is {length + header[3]} bytes long by its "
                             f"header and {len(data)} by the page index or the file's end")
        return header, data[length:length + header[3]]

    def _values(self, fh: BinaryIO, header: dict, body: memoryview) -> list:
        """The rows of a data page: each value as stored (a byte string not copied, a whole number), None for a
        null."""
        width = self._max_def.bit_length()
        if header[1] == DATA_V1:
            n, encoding = header[5][1], header[5][2]
            data, p, levels = _inflate(self.what, body, self._codec, header[2]), 0, None
            if self._max_def:
                if header[5].get(3, RLE) != RLE:
                    raise ValueError(f"{self.what}: definition levels are {ENCODINGS.get(header[5][3])}-encoded, "
                                     "which this snippet does not read")
                (size,) = struct.unpack_from("<I", data, 0)
                levels, p = _hybrid(data, 4, width, n), 4 + size
        elif header[1] == DATA_V2:
            n, encoding, size = header[8][1], header[8][4], header[8].get(5, 0) + header[8].get(6, 0)
            levels = _hybrid(body, header[8].get(6, 0), width, n) if self._max_def else None
            data, p = body[size:], 0
            if header[8].get(7, True):
                data = _inflate(self.what, data, self._codec, header[2] - size)
        else:
            raise ValueError(f"{self.what}: a page of type {header[1]} where a data page is expected")
        present = np.ones(n, bool) if levels is None else levels == self._max_def
        count = int(present.sum())
        if encoding == PLAIN:
            stored = self._plain(data, p, count)
        elif encoding in DICTIONARY:
            if self._dictionary is None:
                self._dictionary = self._read_dictionary(fh)
            stored = [self._dictionary[k] for k in _hybrid(data, p + 1, data[p], count)] if count else []
        else:
            raise ValueError(f"{self.what}: values are {ENCODINGS.get(encoding, encoding)}-encoded, which this "
                             "snippet does not read (it reads PLAIN and dictionary pages)")
        values = iter(stored)
        return [next(values) if here else None for here in present]

    def _plain(self, data: memoryview, p: int, n: int) -> list:
        """n PLAIN values of the column's type starting at data[p]."""
        if self._type == BYTE_ARRAY:
            return _plain(data, p, n)
        kind = np.dtype(INTEGERS[self._type])
        if p + n * kind.itemsize > len(data):
            raise IndexError("the values run past the end of their page")
        return np.frombuffer(data, kind, n, p).tolist()

    def _read_dictionary(self, fh: BinaryIO) -> list:
        header, length = self._header(fh, self._start)
        if header[1] != DICTIONARY_PAGE or header[7].get(2, PLAIN) not in (PLAIN, 2):
            raise ValueError(f"{self.what}: a page refers to a dictionary, and the chunk does not start with a "
                             "PLAIN dictionary page")
        fh.seek(self._start)
        header, body = self._split(memoryview(fh.read(length + header[3])), self._start)
        return self._plain(_inflate(self.what, body, self._codec, header[2]), 0, header[7][1])


class _Table:
    """One Parquet file: its footer and the chunks of its columns."""

    def __init__(self, io: IO, url: str):
        self.io, self.url = io, url
        self.meta, self.footer = _footer(io, url)
        self.leaves = _leaves(self.meta[2])
        self.rows = sum(group.get(3, 0) for group in self.meta.get(4, []))

    def chunks(self, leaf: _Leaf) -> list[_Chunk]:
        chunks = []
        for group, row_group in enumerate(self.meta.get(4, [])):
            try:
                chunk = _Chunk(self.io, self.url, leaf, group, row_group[3], row_group[1][leaf.index])
            except (IndexError, KeyError, TypeError) as e:
                raise ValueError(f"{self.url}: row group {group} of the footer cannot be read "
                                 f"({type(e).__name__}: {e})") from None
            if chunk.rows:
                chunks.append(chunk)
        return chunks

    def columns(self) -> str:
        """What the table offers, for the errors: its columns by what they can be bound as."""
        images = [repr(leaf.name) for leaf in self.leaves if leaf.images]
        classes = []
        for leaf in self.leaves:
            if leaf.classes:
                names = _names(self.meta, leaf.name)
                classes.append(f"{leaf.name!r} ({TYPES[leaf.type]}"
                               + (f", a Hugging Face ClassLabel of {len(names)} names" if names else "") + ")")
        others = [str(leaf) for leaf in self.leaves if not leaf.images and not leaf.classes]
        return (f"The table has {self.rows} rows; its columns of binary values (params.column: one could hold image "
                f"files): {', '.join(images) or 'none'}; its columns of whole numbers (params.class_column: one "
                f"could hold each row's class): {', '.join(classes) or 'none'}; its other columns: "
                f"{', '.join(others) or 'none'}")

    def image_leaf(self, column: object) -> _Leaf:
        if isinstance(column, str):
            want = tuple(column.split("."))
            for leaf in self.leaves:
                if leaf.images and (leaf.path == want or leaf.path == want + ("bytes",) or leaf.name == column):
                    return leaf
        raise ValueError(f"{self.url}: params.column must name the column that holds the images, got {column!r}. "
                         f"{self.columns()}")

    def class_leaf(self, column: object) -> _Leaf:
        if isinstance(column, str):
            for leaf in self.leaves:
                if leaf.classes and ".".join(leaf.path) == column:
                    return leaf
        named = ""
        for leaf in self.leaves:
            names = _names(self.meta, leaf.name) if leaf.classes else None
            if names:
                named += (f". The class ids of {leaf.name!r} (its number + 1): "
                          + ", ".join(f"{i + 1} {n!r}" for i, n in enumerate(names[:LISTED]))
                          + (f" and {len(names) - LISTED} more" if len(names) > LISTED else ""))
        raise ValueError(f"{self.url}: params.class_column must name a column that holds one whole number per row, "
                         f"the row's class, got {column!r}. {self.columns()}{named}")


def _png_header(head: bytes, what: str) -> tuple[int, int, int, int]:
    """(height, width, colour type, bit depth) from the first PNG_HEADER bytes of a PNG file."""
    if len(head) < PNG_HEADER or head[:8] != SIGNATURE or head[12:16] != b"IHDR":
        raise ValueError(f"{what} is not a PNG file: it starts {head[:8]!r}; this snippet reads columns of PNG "
                         "files")
    height, width = int.from_bytes(head[20:24], "big"), int.from_bytes(head[16:20], "big")
    depth, colour = head[24], head[25]
    if colour == 3:
        raise ValueError(f"{what} is a palette PNG; the decoder would replace the stored indices by palette "
                         "colours, so this snippet does not read it")
    if colour not in SAMPLES or depth not in DEPTHS[colour] or not width or not height:
        raise ValueError(f"{what}: PNG colour type {colour}, bit depth {depth}, {width}x{height} is not a valid "
                         "PNG header")
    return height, width, colour, depth


# What a pass over a column gave, kept for the process: the arrays of one binding (a raw and its label, the size
# classes of one table) each need it. The key holds the footer's bytes, so another state of the url is another key.
_HEADERS: dict[tuple[str, tuple[str, ...], bytes], np.ndarray] = {}
_CLASSES: dict[tuple[str, tuple[str, ...], bytes], np.ndarray] = {}


def _headers(table: _Table, leaf: _Leaf, chunks: list[_Chunk]) -> np.ndarray:
    """(rows, 4) int64: height, width, colour type and bit depth of every row's PNG, from its header."""
    key = (table.url, leaf.path, table.footer)
    if key not in _HEADERS:
        found, row = [], 0
        for chunk in chunks:
            heads = chunk.each(lambda value: None if value is None else bytes(value[:PNG_HEADER]))
            for head in heads:
                what = f"{table.url}: row {row} of column {leaf.name!r}"
                if head is None:
                    raise ValueError(f"{what} is null ({sum(h is None for h in heads)} of the {len(heads)} rows of "
                                     "its row group are); this snippet reads a column with an image in every row")
                found.append(_png_header(head, what))
                row += 1
        _HEADERS[key] = np.array(found, np.int64).reshape(len(found), 4)
    return _HEADERS[key]


def _classes(table: _Table, leaf: _Leaf, chunks: list[_Chunk]) -> np.ndarray:
    """(rows,) int64: the number in the class column of every row."""
    key = (table.url, leaf.path, table.footer)
    if key not in _CLASSES:
        found: list[int] = []
        for chunk in chunks:
            values = chunk.each(lambda value: value)
            if any(value is None for value in values):
                at = len(found) + next(i for i, value in enumerate(values) if value is None)
                raise ValueError(f"{table.url}: row {at} of column {'.'.join(leaf.path)!r} is null "
                                 f"({sum(value is None for value in values)} of the {len(values)} rows of its row "
                                 "group are); this snippet reads a class column with a number in every row")
            found.extend(values)
        _CLASSES[key] = np.array(found, np.int64)
    return _CLASSES[key]


def _pair(params: dict, key: str) -> tuple[int, int] | None:
    value = params.get(key)
    if value is None:
        return None
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or any(not isinstance(n, int) or isinstance(n, bool) or n < 1 for n in value)):
        raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    return value[0], value[1]


def _indices(n: int, key: object, axis: str) -> tuple[np.ndarray, bool]:
    """The indices along an axis of length n that a region's entry names, and whether it is one index (the axis
    is then not in the answer)."""
    if isinstance(key, slice):
        return np.arange(n)[key], False
    i = operator.index(key)
    if not -n <= i < n:
        raise IndexError(f"{axis} index {i} is outside an axis of length {n}")
    return np.array([i % n]), True


class _Canvas:
    """The rows `rows` (numbers through all the tables) as z planes of `canvas`: the image column's pixels, or
    with `ids` the row's class id over the image's extent."""

    def __init__(self, chunks: list[_Chunk], headers: np.ndarray, rows: np.ndarray, canvas: tuple[int, int],
                 ids: np.ndarray | None, where: Callable[[int], str]):
        self._chunks, self._headers, self._rows, self._ids, self._where = chunks, headers, rows, ids, where
        self._firsts = [0]                      # the first row of each chunk, and the number of rows at the end
        for chunk in chunks:
            self._firsts.append(self._firsts[-1] + chunk.rows)
        colour, depth = (int(n) for n in headers[rows[0], 2:])
        self._colour = SAMPLES[colour] > 1 and ids is None
        self.axes = "zcyx" if self._colour else "zyx"
        self.shape = (len(rows),) + ((SAMPLES[colour],) if self._colour else ()) + canvas
        if ids is None:
            self.dtype = np.dtype(np.uint16 if depth == 16 else np.uint8)
        else:
            self.dtype = ids.dtype
        self.voxel_size_nm = None       # a table of image files states no pixel size, and z counts rows
        self.access = "plane"           # a row is one PNG: any region of it costs its page and decoding it whole
        self._decoded: tuple[int, np.ndarray] | None = None     # the last row decoded

    def _image(self, row: int) -> np.ndarray:
        """Row `row` decoded as the array presents an image, (h, w) or (C, h, w)."""
        if self._decoded is not None and self._decoded[0] == row:
            return self._decoded[1]
        k = bisect_right(self._firsts, row) - 1
        data, what = self._chunks[k].row(row - self._firsts[k]), self._where(row)
        header = height, width, colour, depth = _png_header(bytes(data[:PNG_HEADER]), what)
        if header != tuple(int(n) for n in self._headers[row]):
            raise ValueError(f"{what}: the page read now holds another PNG ({width}x{height}) than the one whose "
                             "header was read at open; the file changed or its page index is wrong")
        a = np.asarray(imagecodecs.png_decode(bytes(data)))
        stored = (height, width) + ((SAMPLES[colour],) if SAMPLES[colour] > 1 else ())
        if a.shape != stored or a.dtype != self.dtype:
            raise ValueError(f"{what} decoded as {a.dtype} {a.shape}, its header says {self.dtype} {stored}; a tRNS "
                             "chunk (transparency the decoder turns into an alpha sample) does that, and this "
                             "snippet does not read such a file")
        top = (1 << depth) - 1
        if depth < 8 and int(a.max()) > top:
            # libpng stretches 1/2/4-bit grey to 0..255 (stored * 255 / top); undo it, exactly or not at all
            if np.any(a % (255 // top)):
                raise ValueError(f"{what}: decoded values are not multiples of {255 // top}, so the stored "
                                 f"0..{top} values cannot be recovered")
            a = a // (255 // top)
        if a.ndim == 3:
            a = np.ascontiguousarray(np.moveaxis(a, 2, 0))
        self._decoded = (row, a)
        return a

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        taken = [_indices(n, region.get(axis, slice(None)), axis) for axis, n in zip(self.axes, self.shape)]
        out = np.zeros(tuple(len(indices) for indices, _ in taken), self.dtype)
        (ys, _), (xs, _) = taken[-2:]
        for k, z in enumerate(taken[0][0]):
            row = int(self._rows[z])
            height, width = (int(n) for n in self._headers[row, :2])
            top, left = (self.shape[-2] - height) // 2, (self.shape[-1] - width) // 2
            inside_y, inside_x = (ys >= top) & (ys < top + height), (xs >= left) & (xs < left + width)
            if not inside_y.any() or not inside_x.any():
                continue                        # the box lies on the fill of this plane: nothing is read
            if self._ids is not None:
                out[k][np.ix_(inside_y, inside_x)] = self._ids[z]
            elif self._colour:
                cs = taken[1][0]
                out[k][np.ix_(np.ones(len(cs), bool), inside_y, inside_x)] = \
                    self._image(row)[np.ix_(cs, ys[inside_y] - top, xs[inside_x] - left)]
            else:
                out[k][np.ix_(inside_y, inside_x)] = self._image(row)[np.ix_(ys[inside_y] - top, xs[inside_x] - left)]
        return out[tuple(0 if one else slice(None) for _, one in taken)]


def _sizes(headers: np.ndarray, rows: np.ndarray, where: Callable[[int], str]) -> str:
    """What the images of `rows` measure, ending in the smallest canvas that holds them all."""
    heights, widths = headers[rows, 0], headers[rows, 1]
    tallest, widest = int(rows[np.argmax(heights)]), int(rows[np.argmax(widths)])
    fits, edge = [], 64
    while True:
        n = int(((heights <= edge) & (widths <= edge)).sum())
        fits.append(f"{n} fit {edge}x{edge}")
        if n == len(rows):
            break
        edge *= 2
    return (f"the {len(rows)} images are {heights.min()} to {heights.max()} pixels high and {widths.min()} to "
            f"{widths.max()} wide (height x width; {', '.join(fits)}); the tallest is {where(tallest)} "
            f"({headers[tallest, 0]}x{headers[tallest, 1]}), the widest {where(widest)} "
            f"({headers[widest, 0]}x{headers[widest, 1]}); the smallest canvas that holds them all is "
            f"canvas: [{heights.max()}, {widths.max()}]")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    canvas, skip_fitting = _pair(p, "canvas"), _pair(p, "skip_fitting")
    skip_larger, count, class_column = p.get("skip_larger", False), p.get("count"), p.get("class_column")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    urls = [u for url in src.urls for u in io.expand(url)]
    if not urls:
        raise ValueError("the urls name no file")

    tables = [_Table(io, url) for url in urls]
    chunks: list[_Chunk] = []
    parts, name = [], ""
    for table in tables:                # the footers first: a column that a file lacks is said before the long read
        leaf = table.image_leaf(p.get("column"))
        name = leaf.name
        parts.append((table, leaf, table.chunks(leaf)))
    labels = [(table, table.class_leaf(class_column)) for table in tables] if class_column is not None else None
    headers = np.concatenate([_headers(*part) for part in parts])
    for _, _, part in parts:
        chunks.extend(part)
    if not len(headers):
        raise ValueError(f"{urls[0]}: column {name!r} has no rows")
    starts = np.cumsum([0] + [table.rows for table in tables])

    def where(row: int) -> str:
        k = int(np.searchsorted(starts, row, "right")) - 1
        return f"row {row - starts[k]} of column {name!r} of {urls[k]}"

    # ---- which rows are the array's planes ----
    rows = np.arange(len(headers))
    left = ""               # what skip_fitting left out, for the errors below
    if skip_fitting is not None:
        fitting = (headers[:, 0] <= skip_fitting[0]) & (headers[:, 1] <= skip_fitting[1])
        left = (f"; of the {len(headers)} rows of column {name!r}, {int(fitting.sum())} fit params.skip_fitting "
                f"{skip_fitting[0]}x{skip_fitting[1]} and are left out")
        rows = rows[~fitting]
        if not len(rows):
            raise ValueError(f"no image is left: all {len(headers)} fit params.skip_fitting "
                             f"{skip_fitting[0]}x{skip_fitting[1]}")
    if canvas is None:
        raise ValueError(f"params.canvas must give [height, width] of the planes: {_sizes(headers, rows, where)}"
                         f"{left}. Images far smaller than the largest make most of every plane fill: bind size "
                         "classes then (canvas with skip_larger and skip_fitting, see the README)")
    larger = (headers[rows, 0] > canvas[0]) | (headers[rows, 1] > canvas[1])
    if larger.any() and not skip_larger:
        one = int(rows[np.argmax(larger)])
        raise ValueError(f"params.canvas {canvas[0]}x{canvas[1]} does not hold {int(larger.sum())} of the images, "
                         f"e.g. {where(one)} ({headers[one, 0]}x{headers[one, 1]}), and nothing is cropped: give a "
                         "canvas that holds them, or skip_larger: true to leave them out of the array; "
                         f"{_sizes(headers, rows, where)}{left}")
    rows = rows[~larger]
    if not len(rows):
        raise ValueError(f"no image is left: none fits params.canvas {canvas[0]}x{canvas[1]}{left}")
    if count is not None and count != len(rows):
        raise ValueError(f"params.count is {count}, but the urls and the size params choose {len(rows)} rows of "
                         f"the {len(headers)} of column {name!r}")
    kinds, numbers = np.unique(headers[rows, 2:], axis=0, return_counts=True)
    if len(kinds) > 1:
        raise ValueError(f"the {len(rows)} images of column {name!r} are of {len(kinds)} kinds ("
                         + ", ".join(f"{KINDS[int(c)]} of {d} bits x{n}" for (c, d), n in zip(kinds, numbers))
                         + "); this snippet stacks images of one kind")

    # ---- the label: each row's class ----
    ids = None
    if labels is not None:
        values = np.concatenate([_classes(table, leaf, table.chunks(leaf)) for table, leaf in labels])
        if len(values) != len(headers):
            raise ValueError(f"column {class_column!r} has {len(values)} rows and column {name!r} {len(headers)}")
        listed = [_names(table.meta, class_column) for table in tables]
        names = listed[0]
        if any(other != names for other in listed):
            k = next(k for k, other in enumerate(listed) if other != names)
            raise ValueError(f"{urls[k]} names other classes for column {class_column!r} than {urls[0]} does, so "
                             "one number would be two classes")
        classes = len(names) if names else int(values.max()) + 1
        if values.min() < 0 or values.max() >= classes:
            bad = int(np.argmax((values < 0) | (values >= classes)))
            raise ValueError(f"{where(bad)}: column {class_column!r} holds {values[bad]} there, which is no class "
                             + (f"(the footer names {classes}, numbered from 0)" if names else
                                "(a class is a number from 0)")
                             + "; this snippet reads a class column with a class in every row")
        if classes > np.iinfo(np.uint32).max:
            raise ValueError(f"column {class_column!r} holds numbers up to {values.max()}, too many to be classes")
        kind = np.uint8 if classes <= 255 else np.uint16 if classes <= 65535 else np.uint32
        ids = (values[rows] + 1).astype(kind)   # 0 is the fill, so class number n is id n + 1
    return _Canvas(chunks, headers, rows, canvas, ids, where)
