"""8-bit JPEGs that are separate files numbered in their names, on a host with no directory index: each url is
the first file of a run (`.../a_control/a_control_001.jpg`) and `counts` says how many files the run has. One
file per z plane; with `classes`, the class of each run as a label on the same planes. See README.md."""
from __future__ import annotations

import re
import struct
from typing import BinaryIO

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, HostNotAllowed, Source

SPEC_VERSION = 1

HEAD_STEP = 1 << 16          # a header is read in steps of this many bytes until its frame header is found
HEAD_MOST = 1 << 24          # ... and is given up beyond this: no JPEG keeps 16 MiB of metadata before its frame
PROBE_MOST = 1 << 20         # the longest run a probe looks for
NUMBER = re.compile(r"\d+")
# the frame headers (SOFn): every marker 0xC0-0xCF but DHT (C4), JPG (C8) and DAC (CC)
FRAMES = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


class _Run:
    """The files `<before><number><after>` of one url, the number counting up from the url's own."""

    def __init__(self, url: str) -> None:
        if "::" in url:
            raise ValueError(f"{url}: a url is a plain file here, the first of its run; zip members and globs "
                             "are not read")
        cut = url.rfind("/") + 1
        name = url[cut:]
        numbers = list(NUMBER.finditer(name.split("?", 1)[0]))
        if not numbers:
            raise ValueError(f"{url}: the file name {name!r} holds no number to count up from; a url is the "
                             "first file of a numbered run, e.g. .../a_control/a_control_001.jpg")
        last = numbers[-1]
        self.first_url = url
        self.before, self.after = url[:cut + last.start()], url[cut + last.end():]
        self.width, self.first = len(last.group()), int(last.group())
        self.count = 0

    def url(self, k: int) -> str:
        """The url of file k of the run (0 is the url itself): the number as wide as the first one's, with
        leading zeros, and wider where it needs more digits."""
        return f"{self.before}{self.first + k:0{self.width}d}{self.after}"

    def pattern(self) -> str:
        return f"{self.before}{'N' * self.width}{self.after}"


def _status(error: Exception) -> int | None:
    return getattr(getattr(error, "response", None), "status_code", None)


def _there(io: IO, url: str) -> bool | None:
    """Whether the host has the file: one size request, no bytes. None where the job cannot ask (a job that
    reads from the cache alone knows the files it holds and no others)."""
    many = getattr(io, "read_many", None)
    try:
        if many is not None:
            return many([(url, 0, 0)])[0] is not None
        io.open(url).close()
        return True
    except HostNotAllowed:
        return None
    except Exception as e:
        if _status(e) in (404, 410):
            return False
        raise


def _probe(io: IO, run: _Run) -> int:
    """How many files the run has, counting up from its first until one is not there: the lengths 1, 2, 4, ...
    until a file is missing, then halving between the last one found and that one. About two size requests per
    binary digit of the answer, and right for a run without a gap, which is what the snippet reads."""
    def has(k: int) -> bool:
        there = _there(io, run.url(k))
        if there is None:
            raise ValueError(f"{run.url(k)}: this job cannot ask the host whether the file is there")
        return there

    low, high = 0, 1          # file `low` is there (the first was read), file `high` is not known yet
    while has(high):
        low, high = high, high * 2
        if high > PROBE_MOST:
            raise ValueError(f"{run.pattern()}: more than {PROBE_MOST} files answer; this is no numbered run")
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (middle, high) if has(middle) else (low, middle)
    return low + 1


def _frame(fh: BinaryIO, url: str) -> tuple[int, int, int]:
    """(height, width, components) from a JPEG's frame header, reading no more of the file than holds it."""
    data = b""

    def need(n: int) -> bool:
        nonlocal data
        while len(data) < n:
            if len(data) >= HEAD_MOST:
                raise ValueError(f"{url}: no frame header in its first {HEAD_MOST} bytes")
            more = fh.read(max(HEAD_STEP, n - len(data)))
            if not more:
                return False
            data += more
        return True

    if not need(2) or data[:2] != b"\xff\xd8":
        raise ValueError(f"{url}: not a JPEG (it starts with {data[:8].hex() or 'nothing'}, a JPEG with ffd8)")
    at = 2
    while need(at + 4):
        if data[at] != 0xFF:
            raise ValueError(f"{url}: not a JPEG marker at byte {at} ({data[at:at + 2].hex()})")
        marker = data[at + 1]
        if marker == 0xFF:                               # fill bytes before a marker
            at += 1
            continue
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:     # markers that stand alone
            at += 2
            continue
        if marker in (0xD9, 0xDA):                       # the end, or the scan: a frame header comes before both
            break
        (length,) = struct.unpack(">H", data[at + 2:at + 4])
        if marker in FRAMES:
            if length < 8 or not need(at + 10):
                break
            precision, height, width, components = struct.unpack(">BHHB", data[at + 4:at + 10])
            if precision != 8:
                raise ValueError(f"{url}: a JPEG of {precision} bits a sample; this snippet reads 8-bit JPEGs")
            if components not in (1, 3):
                raise ValueError(f"{url}: a JPEG of {components} components; this snippet reads grey (1) and "
                                 "colour (3) JPEGs")
            if not height or not width:
                raise ValueError(f"{url}: its frame header states {height} rows of {width} (a height given "
                                 "later, by a DNL marker, is not read)")
            return height, width, components
        at += 2 + length
    raise ValueError(f"{url}: a JPEG without a frame header")


def _counts(params: dict, runs: list[_Run]) -> list[int] | None:
    counts = params.get("counts")
    if counts is None:
        return None
    if isinstance(counts, int) and not isinstance(counts, bool):
        counts = [counts]
    good = isinstance(counts, list) and all(isinstance(n, int) and not isinstance(n, bool) and n > 0
                                            for n in counts)
    if not good or len(counts) != len(runs):
        raise ValueError(f"counts {counts!r}: one whole number of files, 1 or more, for each of the {len(runs)} "
                         f"urls, in their order: {[run.first_url for run in runs]}")
    return list(counts)


def _classes(params: dict, runs: list[_Run]) -> list[int] | None:
    classes = params.get("classes")
    if classes is None:
        return None
    if isinstance(classes, int) and not isinstance(classes, bool):
        classes = [classes]
    good = isinstance(classes, list) and all(isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= 255
                                             for n in classes)
    if not good or len(classes) != len(runs):
        raise ValueError(f"classes {classes!r}: one class id from 1 to 255 for each of the {len(runs)} urls, in "
                         f"their order (two urls may share an id): {[run.first_url for run in runs]}")
    return list(classes)


class _Series:
    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype
    voxel_size_nm: dict[str, float] | None
    access: str

    def __init__(self, src: Source, io: IO) -> None:
        if not src.urls:
            raise ValueError("no url: each url is the first file of a numbered run")
        self._io = io
        runs = [_Run(url) for url in src.urls]
        if len({run.pattern() for run in runs}) != len(runs):
            raise ValueError(f"two urls name the same run: {[run.first_url for run in runs]}")
        counts, classes = _counts(src.params, runs), _classes(src.params, runs)

        frames = []
        for run in runs:
            try:
                with io.open(run.first_url) as fh:
                    frames.append(_frame(fh, run.first_url))
            except Exception as e:
                if _status(e) in (404, 410):
                    raise ValueError(f"{run.first_url} is not there (HTTP {_status(e)}): a url is the first "
                                     "file of its run, as the host spells it") from e
                raise
        if len(set(frames)) > 1:
            sizes = {run.first_url: f"{h}x{w}, {c} component{'s' * (c > 1)}" for run, (h, w, c) in zip(runs, frames)}
            raise ValueError(f"the runs differ in the size or colour of their first files, and one array has "
                             f"one: {sizes}. Bind one array for the urls of each kind")
        height, width, self._components = frames[0]

        if counts is None:
            found = [_probe(io, run) for run in runs]
            raise ValueError(f"counts is needed: the number of files of each url's run, in the urls' order. "
                             f"Counting up from each url until a file is not there gives counts: {found} "
                             f"for {[run.pattern() for run in runs]}")
        for run, count in zip(runs, counts):
            run.count = count
            last, after = _there(io, run.url(count - 1)), _there(io, run.url(count))
            if last is False or after is True:
                found = [_probe(io, run) for run in runs]
                what = (f"{run.url(count - 1)} is not there" if last is False else
                        f"{run.url(count)} is there as well")
                raise ValueError(f"counts {counts} does not fit: {what}. Counting up from each url until a "
                                 f"file is not there gives counts: {found} for {[run.pattern() for run in runs]}")

        self._runs = runs
        self._ends = np.cumsum(counts)
        self._classes = classes
        planes = int(self._ends[-1])
        self._plane_shape: tuple[int, ...] = (height, width)
        if classes is None and self._components == 3:
            self.axes, self.shape = "zcyx", (planes, 3, height, width)
            self._plane_shape = (3, height, width)
        else:
            self.axes, self.shape = "zyx", (planes, height, width)
        self.dtype = np.dtype(np.uint8)
        self.voxel_size_nm = None     # a JFIF density is a print size, and one array is many files
        self.access = "plane"         # a JPEG is one entropy-coded stream: any box of a plane costs its file
        self._kept: tuple[int, np.ndarray] | None = None

    # ---------------------------------------------------------------------------------------------- planes

    def _where(self, k: int) -> tuple[int, int]:
        """(run, file within the run) of plane k."""
        r = int(np.searchsorted(self._ends, k, side="right"))
        return r, k - (int(self._ends[r - 1]) if r else 0)

    def url(self, k: int) -> str:
        r, i = self._where(k)
        return self._runs[r].url(i)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k whole: (height, width), or (3, height, width) for a colour picture."""
        if self._classes is not None:
            return np.full(self._plane_shape, self._classes[self._where(k)[0]], np.uint8)
        if self._kept is not None and self._kept[0] == k:
            return self._kept[1]
        url = self.url(k)
        try:
            path = self._io.fetch(url)
        except Exception as e:
            if _status(e) in (404, 410):
                raise ValueError(f"{url} (plane {k}) is not there (HTTP {_status(e)}): the run has a gap, "
                                 "and this snippet reads runs without one") from e
            raise
        picture = imagecodecs.jpeg_decode(path.read_bytes())
        want = self._plane_shape if self._components == 1 else (*self._plane_shape[1:], 3)
        if picture.dtype != np.uint8 or picture.shape != want:
            raise ValueError(f"{url} (plane {k}) decodes to {picture.shape} {picture.dtype}, not the "
                             f"{want} uint8 of the first file ({self._runs[0].first_url}); the files of one "
                             "array are of one size and colour")
        plane = picture if self._components == 1 else np.moveaxis(picture, -1, 0)
        self._kept = (k, plane)
        return plane

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(axis, slice(None)) for axis in self.axes[1:])
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._box(range(self.shape[0])[z], inner)       # IndexError when out of range, like numpy
        ks = list(range(self.shape[0])[z])
        if not ks:
            return np.empty((0, *self._plane_shape), self.dtype)[(slice(None), *inner)]
        fetch_all = getattr(self._io, "fetch_all", None)
        if self._classes is None and fetch_all is not None and len(ks) > 1:
            try:
                fetch_all([self.url(k) for k in ks])               # side by side; each plane then costs nothing
            except Exception as e:
                if _status(e) not in (404, 410):                   # a missing file is named below, by its plane
                    raise
        return np.stack([self._box(k, inner) for k in ks])

    def _box(self, k: int, inner: tuple[int | slice, ...]) -> np.ndarray:
        """The region of plane k as its own array: a view would keep the whole decoded plane alive."""
        plane = self._plane(k)
        box = plane[inner]
        return box if box.size == plane.size else box.copy()


def open_array(src: Source, io: IO) -> Array:
    """Open the runs of numbered JPEGs the urls start. Reads the frame header of each url's file and asks the
    host whether each run ends where `counts` says; no picture is decoded before `read`."""
    return _Series(src, io)
