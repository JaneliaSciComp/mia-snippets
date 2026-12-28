"""An ImageJ hyperstack of channels and frames (one uncompressed page per channel per frame) at a plain URL as
one tcyx array, read by range from its first IFD, and the lineage track tables made on it (Label, POSITION_X,
POSITION_Y, FRAME) as tyx instance points on the movie's grid. See README.md."""
from __future__ import annotations

import csv
import re
import struct
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

HEAD = 1 << 16            # bytes of the file held from open: the first IFD and what it points at lie in them
TAIL_MAX = 64 << 20       # bytes of IFDs behind the pixels that the check of the pages reads (174 a page here)
LABELS_MAX = 16 << 20     # bytes of ImageJ slice labels that the check of the page order reads (86 a page here)
TABLE_MAX = 256 << 20     # bytes of a track table that are read (300 KB here)
TABLE_COLUMNS = ("Label", "POSITION_X", "POSITION_Y", "FRAME")
CELL = re.compile(r"ID(\d+(?:\.\d+)*)(M?)")
UNIT_NM = {"nm": 1.0, "micron": 1e3, "microns": 1e3, "um": 1e3, "\u00b5m": 1e3, "\u03bcm": 1e3, "mm": 1e6,
           "cm": 1e7, "inch": 2.54e7}
# TIFF field types: (struct letter, bytes); a rational is two longs
TYPES = {1: ("B", 1), 2: ("B", 1), 3: ("H", 2), 4: ("I", 4), 5: ("I", 4), 6: ("b", 1), 7: ("B", 1), 8: ("h", 2),
         9: ("i", 4), 10: ("i", 4)}
SAMPLES = {(1, 8): "u1", (1, 16): "u2", (1, 32): "u4", (2, 8): "i1", (2, 16): "i2", (2, 32): "i4", (3, 32): "f4",
           (3, 64): "f8"}
LAYOUT = {256: "ImageWidth", 257: "ImageLength", 258: "BitsPerSample", 259: "Compression",
          277: "SamplesPerPixel", 339: "SampleFormat"}


def _name(url: str) -> str:
    return url.rsplit("/", 1)[-1]


def _some(items: list[str], most: int = 8) -> str:
    return ", ".join(items[:most]) + (f", ... ({len(items)} in all)" if len(items) > most else "")


class _Stack:
    """An ImageJ hyperstack as ImageJ reads it: the first IFD says what a page is and where the first one lies,
    the header how many there are and what they are, and page p is the frame's bytes at start + p * frame."""

    def __init__(self, fh: BinaryIO, url: str):
        self.fh, self.url, self.name = fh, url, _name(url)
        name = self.name
        self.size = fh.seek(0, 2)
        fh.seek(0)
        self.head = fh.read(min(self.size, HEAD))
        if len(self.head) < 8 or self.head[:2] not in (b"II", b"MM"):
            raise ValueError(f"{name!r} is not a TIFF: it starts with {self.head[:4]!r}")
        self.order = o = "<" if self.head[:2] == b"II" else ">"
        if struct.unpack(o + "H", self.head[2:4])[0] != 42:
            raise ValueError(f"{name!r} starts with {self.head[:4]!r}: this reader takes the classic TIFF that "
                             "ImageJ writes, not BigTIFF")
        self.tags, self.next = self._ifd(self.at(*self._ifd_span(struct.unpack(o + "I", self.head[4:8])[0])))

        text = bytes(self._values(self.tags[270])).split(b"\0")[0].decode("latin-1") if 270 in self.tags else ""
        if not text.startswith("ImageJ="):
            raise ValueError(f"{name!r} has no ImageJ header (its ImageDescription starts {text[:60]!r}): this "
                             "reader takes hyperstacks that ImageJ wrote, whose header says what the pages are")
        self.meta = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        says = ", ".join(f"{k}={self.meta[k]}" for k in ("images", "channels", "slices", "frames", "hyperstack")
                         if k in self.meta)
        try:
            images, channels, slices, frames = (int(self.meta.get(k, "1")) for k in
                                                ("images", "channels", "slices", "frames"))
        except ValueError:
            raise ValueError(f"{name!r}: the ImageJ header's counts are not whole numbers ({says})") from None
        if min(images, channels, slices, frames) < 1 or channels * slices * frames != images:
            raise ValueError(f"{name!r}: the ImageJ header says {says}: channels x slices x frames is not its "
                             "number of images, so it does not say what each page is")
        if slices > 1 or "frames" not in self.meta:
            raise ValueError(
                f"{name!r} is not a time-lapse of 2D frames by its ImageJ header ({says}): this reader takes a "
                "hyperstack of frames and channels without z (frames=N, with or without channels=C), page = "
                "frame * channels + channel")
        self.images, self.channels, self.frames = images, channels, frames

        missing = [LAYOUT[t] for t in (256, 257) if t not in self.tags] + (["StripOffsets"] if 273 not in self.tags
                                                                          else [])
        if missing:
            raise ValueError(f"{name!r}: the first IFD has no {', '.join(missing)} (a tiled page?): this reader "
                             "takes pages stored in strips")
        self.layout = {t: self._one(self.tags, t, 1) for t in LAYOUT}
        height, width = self.layout[257], self.layout[256]
        if self.layout[259] != 1 or self.layout[277] != 1 or self._one(self.tags, 266, 1) != 1:
            raise ValueError(
                f"{name!r}: its pages are Compression {self.layout[259]}, SamplesPerPixel {self.layout[277]}, "
                f"FillOrder {self._one(self.tags, 266, 1)}: this reader takes uncompressed grey pages (1, 1, 1), "
                "which is what lets it read rows by range")
        if (self.layout[339], self.layout[258]) not in SAMPLES:
            raise ValueError(f"{name!r}: samples of {self.layout[258]} bits and SampleFormat {self.layout[339]}: "
                             "this reader takes 8, 16 and 32 bit integers and 32 and 64 bit floats")
        self.stored = np.dtype(SAMPLES[(self.layout[339], self.layout[258])]).newbyteorder(o)
        self.height, self.width = height, width
        self.frame = height * width * self.stored.itemsize        # the bytes of one page
        offsets = self._values(self.tags[273])
        counts = self._values(self.tags[279]) if 279 in self.tags else ()
        if len(offsets) > 1 and (len(counts) != len(offsets) or any(
                offsets[i] + counts[i] != offsets[i + 1] for i in range(len(offsets) - 1))):
            raise ValueError(f"{name!r}: the {len(offsets)} strips of its first page do not lie one after another")
        self.start = offsets[0]
        self.end = self.start + images * self.frame
        if self.end > self.size:
            raise ValueError(f"{name!r} is cut short: {images} pages of {self.frame} bytes from byte {self.start} "
                             f"end at byte {self.end} of a file of {self.size}")
        # ImageJ writes every page in one run and the IFDs of pages 1.. behind it (TiffEncoder), or no further
        # IFD at all for a stack past 4 GB. A file laid out otherwise is not read by ImageJ's arithmetic.
        if images > 1 and self.next not in (0, self.end):
            raise ValueError(
                f"{name!r} says ImageJ and images={images}, but is not laid out as ImageJ writes a stack: its "
                f"second IFD is at byte {self.next}, not behind the pixels of {images} pages at {self.end} "
                "(written by other software, with an IFD at each page?). This reader finds page p at "
                "first page + p * page bytes and cannot read this file")
        self.checked = False

    # -- bytes and IFDs

    def at(self, start: int, count: int) -> bytes:
        if start < 0 or count < 0 or start + count > self.size:
            raise ValueError(f"{self.name!r} is cut short or not a TIFF: its header points at bytes {start}.."
                             f"{start + count} of a file of {self.size}")
        if start + count <= len(self.head):
            return self.head[start:start + count]
        self.fh.seek(start)
        got = self.fh.read(count)
        if len(got) != count:
            raise OSError(f"{self.name!r}: read {len(got)} of {count} bytes at {start}")
        return got

    def _ifd_span(self, offset: int) -> tuple[int, int]:
        n = struct.unpack(self.order + "H", self.at(offset, 2))[0]
        return offset, 2 + n * 12 + 4

    def _ifd(self, body: bytes) -> tuple[dict[int, tuple[int, int, bytes]], int]:
        """An IFD's entries as {tag: (type, count, value field)}, and the offset of the next IFD."""
        o = self.order
        n = struct.unpack(o + "H", body[:2])[0]
        tags = {}
        for i in range(n):
            tag, kind, count = struct.unpack(o + "HHI", body[2 + i * 12:10 + i * 12])
            tags[tag] = (kind, count, body[10 + i * 12:14 + i * 12])
        return tags, struct.unpack(o + "I", body[2 + n * 12:6 + n * 12])[0]

    def _where(self, entry: tuple[int, int, bytes]) -> int:
        return struct.unpack(self.order + "I", entry[2])[0]

    def _values(self, entry: tuple[int, int, bytes], most: int = 1 << 20) -> tuple[int, ...]:
        """An entry's values as whole numbers (a rational as numerator, denominator; text as its bytes)."""
        kind, count, field = entry
        if kind not in TYPES:
            raise ValueError(f"{self.name!r}: a TIFF field of type {kind}")
        letter, width = TYPES[kind]
        n = count * (2 if kind in (5, 10) else 1)
        if n * width > most:
            raise ValueError(f"{self.name!r}: a TIFF field of {n * width} bytes in the first IFD")
        raw = field[:n * width] if n * width <= 4 else self.at(self._where(entry), n * width)
        return struct.unpack(f"{self.order}{n}{letter}", raw)

    def _one(self, tags: dict[int, tuple[int, int, bytes]], tag: int, default: int) -> int:
        if tag not in tags:
            return default
        kind, count, field = tags[tag]
        if kind not in (3, 4) or count != 1:        # a short or a long in the value field
            raise ValueError(f"{self.name!r}: TIFF tag {tag} is of type {kind} with {count} values")
        return struct.unpack(self.order + ("H" if kind == 3 else "I"), field[:2 if kind == 3 else 4])[0]

    def per_unit(self) -> tuple[float, float]:
        """Pixels per unit of the header's calibration along x and y (X- and YResolution): what a position that
        ImageJ or TrackMate states in that unit is multiplied by. 1 where the file states none."""
        out = []
        for tag in (282, 283):
            n, d = self._values(self.tags[tag])[:2] if tag in self.tags else (0, 0)
            out.append(n / d if n and d else 1.0)
        return out[0], out[1]

    def pixel_nm(self) -> dict[str, float] | None:
        """The pixel size as ImageJ reads it: 1 / X- and YResolution in the header's unit. None where the header
        names no unit of length, and where it states exactly one pixel per unit (never calibrated)."""
        unit = UNIT_NM.get(self.meta.get("unit", "").strip().lower())
        if unit is None or 282 not in self.tags or 283 not in self.tags:
            return None
        (xn, xd), (yn, yd) = self._values(self.tags[282])[:2], self._values(self.tags[283])[:2]
        if not (xn and xd and yn and yd) or (xn == xd and yn == yd):
            return None
        return {"y": yd / yn * unit, "x": xd / xn * unit}

    # -- the check of the pages, once, before the first pixel is returned

    def _labels_span(self) -> tuple[int, tuple[int, ...]] | None:
        """Where the slice labels lie in ImageJ's metadata (tags 50838, 50839) and how long each is."""
        try:
            counts = self._values(self.tags[50838])
            kind, total, _ = self.tags[50839]
            at = self._where(self.tags[50839])
            head = self.at(at, counts[0])
            if kind not in (1, 7) or total != sum(counts) or head[:4] not in (b"IJIJ", b"JIJI"):
                return None
            at, k = at + counts[0], 1
            for j in range((len(head) - 4) // 8):
                what, n = struct.unpack(self.order + "II", head[4 + 8 * j:12 + 8 * j])
                if what == 0x6C61626C:                                  # "labl"
                    span = counts[k:k + n]
                    return (at, span) if n == self.images and sum(span) <= LABELS_MAX else None
                at, k = at + sum(counts[k:k + n]), k + n
        except (KeyError, IndexError, ValueError, struct.error):       # optional metadata: none that can be read
            pass
        return None

    def check(self, io: IO) -> None:
        """What the file itself says about its pages, against ImageJ's arithmetic: the IFD of every page behind
        the pixels (its place, size and type) and the slice labels (which channel and frame a page is). Two
        ranges, asked for together; raises where a page is not where or what this reader takes it to be."""
        if self.checked:
            return
        labels = self._labels_span()
        spans = []
        if self.next:
            if self.size - self.next > TAIL_MAX:
                raise ValueError(f"{self.name!r}: {self.size - self.next} bytes behind the pixels, more than the "
                                 f"IFDs of {self.images} pages take")
            spans.append((self.next, self.size))
        if labels:
            spans.append((labels[0], labels[0] + sum(labels[1])))
        many = getattr(io, "read_many", None)
        if many and len(spans) > 1:
            bodies = many([(self.url, a, b) for a, b in spans])
        else:
            bodies = [self.at(a, b - a) for a, b in spans]
        if self.next:
            self._check_ifds(bodies[0])
        if labels:
            self._check_labels(bodies[-1], labels[1])
        self.checked = True

    def _check_ifds(self, tail: bytes) -> None:
        o, name, base = self.order, self.name, self.next
        at, page = self.next, 1
        while at:
            rel = at - base
            if rel < 0 or rel + 2 > len(tail):
                raise ValueError(f"{name!r}: the IFD of page {page} is at byte {at}, not behind the pixels with "
                                 "the others: not a stack as ImageJ writes it")
            n = struct.unpack(o + "H", tail[rel:rel + 2])[0]
            body = tail[rel:rel + 6 + n * 12]
            if len(body) != 6 + n * 12:
                raise ValueError(f"{name!r} is cut short in the IFD of page {page}")
            if page >= self.images:
                raise ValueError(f"{name!r} has more pages than its ImageJ header's images={self.images}")
            tags, at = self._ifd(body)
            layout = {t: self._one(tags, t, 1) for t in LAYOUT}
            if layout != self.layout:
                differs = ", ".join(f"{LAYOUT[t]} {layout[t]} (page 0: {self.layout[t]})" for t in LAYOUT
                                    if layout[t] != self.layout[t])
                raise ValueError(f"{name!r}: page {page} is not as page 0: {differs}")
            where = self._one(tags, 273, -1)
            if where != self.start + page * self.frame:
                raise ValueError(
                    f"{name!r}: page {page} lies at byte {where} by its IFD, and at {self.start + page * self.frame} "
                    "by ImageJ's count from the first page: the pages are not one run in page order")
            page += 1
        if page != self.images:
            raise ValueError(f"{name!r} has {page} pages and its ImageJ header says images={self.images}")

    def _check_labels(self, blob: bytes, counts: tuple[int, ...]) -> None:
        """ImageJ's slice labels state a page's place where they hold c:k/n or t:k/n: a frame's pages must then
        be of one t, a later frame of a later t, and the pages of every frame of the same c, rising."""
        coding = "utf-16-be" if self.order == ">" else "utf-16-le"
        texts, at = [], 0
        for count in counts:
            texts.append(blob[at:at + count].decode(coding, errors="replace"))
            at += count
        places = []
        for text in texts:
            c, t = re.search(r"(?:^|\s)c:(\d+)/\d+", text), re.search(r"(?:^|\s)t:(\d+)/\d+", text)
            places.append((int(t.group(1)) if t else None, int(c.group(1)) if c else None))
        if any(t is None for t, _ in places) and any(c is None for _, c in places):
            return                                                       # labels of another kind: they say nothing
        C = self.channels
        for f in range(self.frames):
            ts, cs = [p[0] for p in places[f * C:(f + 1) * C]], [p[1] for p in places[f * C:(f + 1) * C]]
            first = [p[1] for p in places[:C]]
            wrong = None
            if None not in ts and (len(set(ts)) > 1 or (f and ts[0] <= places[(f - 1) * C][0])):
                wrong = "t"
            if None not in cs and (cs != first or any(a >= b for a, b in zip(cs, cs[1:]))):
                wrong = "c"
            if wrong:
                raise ValueError(
                    f"{self.name!r}: the pages {f * C}..{(f + 1) * C - 1} (frame {f} by the header's "
                    f"channels={C}) are labelled {texts[f * C:(f + 1) * C]!r}: by their {wrong} the pages are not "
                    "in the order frame * channels + channel")


def _indices(region: dict, axis: str, extent: int) -> np.ndarray:
    """The indices a region asks for along an axis: a 0-d array for an index, 1-d for a slice (all when absent)."""
    return np.arange(extent)[region.get(axis, slice(None))]


class _Movie:
    """The hyperstack as tcyx (tyx where it has one channel). A read costs the rows of the frame's pages that
    the box touches, one range per channel, asked for together."""

    access: str = "chunk"

    def __init__(self, io: IO, stack: _Stack):
        self.io, self.stack, self.name = io, stack, stack.name
        self.axes: str = "tcyx" if stack.channels > 1 else "tyx"
        frame = (stack.height, stack.width)
        self.shape: tuple[int, ...] = (stack.frames, stack.channels, *frame) if stack.channels > 1 else \
            (stack.frames, *frame)
        self.dtype: np.dtype = stack.stored.newbyteorder("=")
        self.voxel_size_nm: dict[str, float] | None = stack.pixel_nm()

    def _frame(self, t: int, cs: np.ndarray, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
        s = self.stack
        channels = np.atleast_1d(cs)
        if channels.size == 0 or ys.size == 0 or xs.size == 0:
            return np.zeros((*cs.shape, *ys.shape, *xs.shape), self.dtype)
        low, high = int(ys.min()), int(ys.max()) + 1
        row = s.width * s.stored.itemsize
        spans = [(s.start + (t * s.channels + int(c)) * s.frame + low * row,
                  s.start + (t * s.channels + int(c)) * s.frame + high * row) for c in channels]
        many = getattr(self.io, "read_many", None)
        if many and len(spans) > 1:
            bodies = many([(s.url, a, b) for a, b in spans])
        else:
            bodies = [s.at(a, b - a) for a, b in spans]
        planes = []
        for c, (a, b), body in zip(channels, spans, bodies):
            if body is None or len(body) != b - a:
                raise OSError(f"{self.name!r}: read {0 if body is None else len(body)} of {b - a} bytes of frame "
                              f"{t}, channel {int(c)}")
            rows = np.frombuffer(body, s.stored).reshape(-1, s.width)
            planes.append(rows[ys - low][..., xs].astype(self.dtype))
        return np.stack(planes) if cs.ndim else planes[0]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        s = self.stack
        s.check(self.io)
        ts, ys, xs = _indices(region, "t", s.frames), _indices(region, "y", s.height), \
            _indices(region, "x", s.width)
        cs = _indices(region, "c", s.channels) if s.channels > 1 else np.array(0)
        if ts.ndim == 0:
            return self._frame(int(ts), cs, ys, xs)
        return np.stack([self._frame(int(t), cs, ys, xs) for t in ts]) if ts.size else \
            np.zeros((0, *cs.shape, *ys.shape, *xs.shape), self.dtype)


def _columns(header: list[str], name: str) -> list[int]:
    """Where the columns this reader takes lie in the table's header line."""
    names = [h.strip() for h in header]
    missing = [c for c in TABLE_COLUMNS if c not in names]
    if missing:
        raise ValueError(
            f"{name!r} is not a track table this reader takes: its first line has no column "
            f"{', '.join(missing)} (needed, by these names: {', '.join(TABLE_COLUMNS)}). It has {len(names)} "
            f"columns: {', '.join(names[:60])}{', ...' if len(names) > 60 else ''}")
    return [names.index(c) for c in TABLE_COLUMNS]


def _cells(labels: list[str], name: str) -> tuple[np.ndarray, int]:
    """The id of each row's cell, and the number of cells. A cell is a Label without the M that marks its
    mitotic frames (ID1.2M is ID1.2 in mitosis); the cells of the tables, ordered by their numbers (ID1.1 <
    ID1.1.1 < ID1.2 < ID2.1 < ID13271), are the ids 1, 2, 3, ..."""
    keys: dict[str, tuple[int, ...]] = {}
    strange = []
    for text in dict.fromkeys(labels):
        m = CELL.fullmatch(text.strip())
        if m:
            keys[text] = tuple(int(n) for n in m.group(1).split("."))
        else:
            strange.append(repr(text))
    if strange:
        raise ValueError(
            f"{name}: {len(strange)} of the {len(keys) + len(strange)} distinct Label values are not lineage "
            f"names as this reader takes them, ID<number>, ID<number>.<daughter>..., each with an M behind it on "
            f"a mitotic frame (ID13271, ID1.2, ID1.2.1M): {_some(strange)}. The ids are made from these names, "
            "and a name of another kind does not say which rows are one cell")
    order = {key: i + 1 for i, key in enumerate(sorted(set(keys.values())))}
    return np.array([order[keys[text]] for text in labels], dtype=np.int64), len(order)


class _Tracks:
    """The cells of the tables made on one movie as points on its grid: frame t holds, at the pixel of each row
    with FRAME == t, the id of the row's cell; a frame without rows is empty. The tables are read whole at the
    first read: they have no index of their frames, and the ids are the ranks of their cells."""

    axes: str = "tyx"
    access: str = "plane"       # the tables are held once read, so a plane costs no bytes: the harness may search it

    def __init__(self, tables: list[tuple[BinaryIO, str]], stack: _Stack):
        self.tables, self.movie = tables, stack.name
        self.shape: tuple[int, ...] = (stack.frames, stack.height, stack.width)
        self.dtype: np.dtype = np.dtype("uint32")
        self.voxel_size_nm: dict[str, float] | None = stack.pixel_nm()
        self.per_unit = stack.per_unit()
        self.unit = stack.meta.get("unit", "").strip() or "pixel"
        self.points: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None

    def _rows(self, fh: BinaryIO, name: str) -> tuple[list[str], list[np.ndarray], list[str]]:
        """One table's rows: the Label of each, its POSITION_X, POSITION_Y and FRAME as numbers, and where it
        stands ('name' line n) for the errors."""
        frames = self.shape[0]
        size = fh.seek(0, 2)
        if size > TABLE_MAX:
            raise ValueError(f"{name!r} has {size} bytes: more than a track table this reader holds")
        fh.seek(0)
        text = fh.read(size).decode("utf-8-sig", errors="replace")
        reader = csv.reader(text.splitlines())
        at = _columns(next(reader, []), name)
        labels: list[str] = []
        texts: list[list[str]] = [[], [], []]
        lines: list[str] = []
        for row in reader:
            if not any(field.strip() for field in row):
                continue
            if len(row) <= max(at):
                raise ValueError(f"{name!r} line {reader.line_num} has {len(row)} fields, fewer than its header")
            labels.append(row[at[0]])
            for k, i in enumerate(at[1:]):
                texts[k].append(row[i])
            lines.append(f"{name!r} line {reader.line_num}")
        if not labels:
            raise ValueError(f"{name!r} has no rows")
        columns = []
        for column, values in zip(TABLE_COLUMNS[1:], texts):
            try:
                numbers = np.array(values, dtype=np.float64)
            except ValueError as e:
                raise ValueError(f"{name!r}: column {column!r} holds a value that is not a number ({e})") from None
            if not np.all(np.isfinite(numbers)):
                bad = int(np.flatnonzero(~np.isfinite(numbers))[0])
                raise ValueError(f"{lines[bad]}: column {column!r} is {values[bad]!r}")
            columns.append(numbers)
        frame = columns[2]
        if np.any(frame != np.floor(frame)):
            bad = int(np.flatnonzero(frame != np.floor(frame))[0])
            raise ValueError(f"{lines[bad]}: FRAME {frame[bad]} is not a whole number")
        if frame.min() < 0 or frame.max() >= frames:
            raise ValueError(
                f"{name!r} has rows at FRAME {int(frame.min())}..{int(frame.max())} and the movie {self.movie!r} "
                f"has the frames 0..{frames - 1}: FRAME is the movie's frame counted from 0, so this table is of "
                "another movie")
        return labels, columns, lines

    def _load(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """(first row of each frame, rows, columns, ids) of the tables' rows, sorted by frame."""
        frames, height, width = self.shape
        parts = [self._rows(fh, name) for fh, name in self.tables]
        names = _some([repr(name) for _, name in self.tables])
        labels = [label for part in parts for label in part[0]]
        x, y, frame = (np.concatenate([part[1][k] for part in parts]) for k in range(3))
        lines = [line for part in parts for line in part[2]]
        ids, cells = _cells(labels, names)
        if cells > np.iinfo(np.uint32).max:
            raise ValueError(f"{names}: {cells} cells do not fit the label's uint32")
        # a position is a length in the unit of the movie's calibration, as TrackMate states it (measured on the
        # pixels, README): times the pixels per unit it is a pixel's index, a whole number being its centre
        px, py = self.per_unit
        col, row = np.floor(x * px + 0.5).astype(np.int64), np.floor(y * py + 0.5).astype(np.int64)
        outside = (col < 0) | (col >= width) | (row < 0) | (row >= height)
        if outside.any():
            bad = int(np.flatnonzero(outside)[0])
            raise ValueError(
                f"{names}: {int(outside.sum())} rows lie outside the frame of {width} x {height} pixels of the movie "
                f"{self.movie!r} ({lines[bad]}: POSITION_X {x[bad]:g}, POSITION_Y {y[bad]:g}; the rows span x "
                f"{x.min():g}..{x.max():g}, y {y.min():g}..{y.max():g}). POSITION_X and POSITION_Y are read as "
                f"lengths in the unit of the movie's calibration ({self.unit}, {px:g} and {py:g} pixels per unit "
                f"along x and y: columns {int(col.min())}..{int(col.max())}, rows {int(row.min())}.."
                f"{int(row.max())}), so a table is of another movie or in another unit")
        frame = frame.astype(np.int64)
        order = np.argsort(frame, kind="stable")
        frame, ids, col, row = frame[order], ids[order], col[order], row[order]
        for what, key in (("cell", ids), ("pixel", row * width + col)):
            pair = np.stack([frame, key], axis=1)
            _, first, times = np.unique(pair, axis=0, return_index=True, return_counts=True)
            if np.any(times > 1):
                bad = int(first[times > 1].min())
                same = np.flatnonzero((frame == frame[bad]) & (key == key[bad]))
                raise ValueError(
                    f"{names}: {int((times > 1).sum())} times several rows of one frame are of the same {what} (FRAME "
                    f"{int(frame[bad])}, pixel column {int(col[bad])}, row {int(row[bad])}: "
                    + "; ".join(f"{lines[int(order[i])]}, Label {labels[int(order[i])]!r}" for i in same[:4])
                    + "): a cell is at one place in a frame, and a pixel holds one id")
        starts = np.searchsorted(frame, np.arange(frames + 1))
        return starts, row, col, ids.astype(np.uint32)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if self.points is None:
            self.points = self._load()
        starts, row, col, ids = self.points
        ts, ys, xs = (_indices(region, axis, n) for axis, n in zip(self.axes, self.shape))

        def plane(t: int) -> np.ndarray:
            full = np.zeros(self.shape[1:], self.dtype)
            rows = slice(starts[t], starts[t + 1])
            full[row[rows], col[rows]] = ids[rows]
            return full[ys][..., xs]

        if ts.ndim == 0:
            return plane(int(ts))
        return np.stack([plane(int(t)) for t in ts]) if ts.size else np.zeros((0, *ys.shape, *xs.shape), self.dtype)


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    if not urls:
        raise ValueError("urls are one hyperstack (the raw), or the track tables made on a hyperstack and that "
                         "hyperstack (the label): got none")
    handles = [io.open(u) for u in urls]
    starts = []
    for fh in handles:
        fh.seek(0)
        starts.append(fh.read(4))
    movies = [i for i, s in enumerate(starts) if s in (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")]
    if len(movies) != 1:
        raise ValueError(
            f"urls must hold exactly one TIFF, and {len(movies)} of them start as a TIFF does ("
            + _some([f"{_name(u)}: {s!r}" for u, s in zip(urls, starts)]) + "); the raw is the hyperstack "
            "alone, a label the track tables made on one hyperstack and that hyperstack")
    m = movies[0]
    stack = _Stack(handles[m], urls[m])
    if len(urls) == 1:
        return _Movie(io, stack)
    tables = [(fh, _name(u)) for i, (fh, u) in enumerate(zip(handles, urls)) if i != m]
    for fh, name in tables:
        fh.seek(0)
        head = fh.read(1 << 20)
        if b"\n" not in head and len(head) == 1 << 20:
            raise ValueError(f"{name!r} has no line end in its first MiB: not a track table")
        line = head.split(b"\n", 1)[0].decode("utf-8-sig", errors="replace").rstrip("\r")
        _columns(next(csv.reader([line]), []), name)
    return _Tracks(tables, stack)
