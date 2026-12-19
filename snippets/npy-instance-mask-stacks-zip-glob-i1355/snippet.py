"""Instance masks kept as NumPy `.npy` stacks, one file per image, members of a zip chosen by glob: each file's
binary masks merged into one plane of instance ids, one file per z plane in sorted name order (`zyx`).

A file is what `np.save` writes of a stack with one binary mask per object: `(instances, y, x)`, or
`(instances, 1, y, x)` with a second axis of length one, which is dropped. The two shapes may be mixed in one
folder and the number of instances differs from file to file. The pixels of mask k (counted from 0) get the id
k + 1 and 0 is background; where two masks overlap, the one covering fewer pixels is on top. A file without
instances (`(0, y, x)`, or an empty array of any shape) is a plane of zeros.

Every value must be exactly 0 or 1 (False or True): a file that holds anything else is not a stack of binary
masks, and its plane raises. The header is parsed with `numpy.lib.format` and the values are taken from the
member's bytes; nothing is unpickled.

Each url names the zip; `params.glob` picks the files inside it. The zip is read by range through `io.open`: its
directory and the first file's header when the array is opened, a file's bytes when its plane is read.
"""
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NPY = b"\x93NUMPY"
MAX_HEADER = 10000          # bytes of header text; numpy's own limit for a header it parses
# format 3.0 has the layout of 2.0 (its header is UTF-8, for field names; a dtype with fields is refused below)
HEADERS = {(1, 0): np.lib.format.read_array_header_1_0, (2, 0): np.lib.format.read_array_header_2_0,
           (3, 0): np.lib.format.read_array_header_2_0}
MAX_ID = 65535              # ids are uint16
READS = ("(instances, y, x), or (instances, 1, y, x) with a second axis of length one, one binary mask per "
         "instance")

Member = tuple[ZipFile, str, str]       # (open zip, its url, member name)


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.npy`): named like the file it describes, and not an array."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _files(zf: ZipFile) -> list[str]:
    """The zip's files: its members without folders and macOS sidecars."""
    return [n for n in zf.namelist() if not n.endswith("/") and not _sidecar(n)]


def _folders(names: list[str]) -> str:
    """What a zip offers a glob, for an error: its files as `<folder>/*.<extension>` patterns with their counts."""
    counts: dict[str, int] = {}
    for n in names:
        folder, _, base = n.rpartition("/")
        pattern = (folder + "/" if folder else "") + ("*." + base.rpartition(".")[2] if "." in base[1:] else base)
        counts[pattern] = counts.get(pattern, 0) + 1
    shown = [f"{p} ({c})" for p, c in sorted(counts.items())]
    return ", ".join(shown[:30]) + (f", ... ({len(shown) - 30} more)" if len(shown) > 30 else "") or "no file"


def _stem(name: str) -> str:
    """A member's file name without its folders and its extension."""
    base = name.rsplit("/", 1)[-1]
    return base.rpartition(".")[0] if "." in base[1:] else base


class _File:
    """One `.npy` member of a zip: its header when made, its masks merged to one plane of ids when asked."""

    def __init__(self, zf: ZipFile, url: str, member: str):
        self._zf = zf
        self.name = f"{url}::{member}"
        self._info = zf.getinfo(member)
        with zf.open(self._info) as fh:
            self._header(fh)

    def _header(self, fh: BinaryIO) -> None:
        """The shape, dtype and order the header states, and where the values start; refuses what is not read."""
        head = fh.read(8)
        if head[:6] != NPY:
            what = " (a zip: an .npz holds several arrays and is not read here)" if head[:2] == b"PK" else ""
            raise ValueError(f"{self.name} is not a .npy file: it starts {head!r}{what}")
        version = (head[6], head[7])
        if version not in HEADERS:
            raise ValueError(f"{self.name}: .npy format version {version[0]}.{version[1]}; this snippet reads 1.0, "
                             "2.0 and 3.0")
        # the header's length field (2 bytes in 1.0, 4 after) and its text, read here and parsed from memory
        field = fh.read(2 if version == (1, 0) else 4)
        length = int.from_bytes(field, "little")
        if length > MAX_HEADER:
            raise ValueError(f"{self.name}: its .npy header says it is {length} bytes long; one of a bool, integer "
                             f"or float array is a few hundred, and more than {MAX_HEADER} is not read")
        text = fh.read(length)
        self._offset = 8 + len(field) + length
        try:
            shape, fortran, stored = HEADERS[version](BytesIO(field + text))
        except Exception as e:          # a damaged header, a dtype description numpy does not take
            raise ValueError(f"{self.name}: its .npy header does not parse: {type(e).__name__}: {e}") from None
        self.shape = tuple(int(n) for n in shape)
        self.stored, self.fortran = np.dtype(stored), bool(fortran)
        self.holds = f"{self.stored} {self.shape}"
        if self.stored.hasobject:
            raise ValueError(f"{self.name}: an object array ({self.holds}); its values are pickled, and nothing is "
                             "unpickled here")
        if self.stored.fields is not None or self.stored.kind not in "biuf":
            raise ValueError(f"{self.name}: dtype {self.holds}; this snippet reads bool, integer and float masks "
                             "whose values are 0 and 1")
        # (instances, height, width) of the stack. An array without a value (np.array([]) is (0,), a stack of no
        # masks (0, y, x)) is a file without instances; one whose shape gives no height and width says no size.
        if len(self.shape) == 3:
            n, h, w = self.shape
        elif len(self.shape) == 4 and self.shape[1] == 1:
            n, _, h, w = self.shape
        elif 0 in self.shape:
            n = h = w = 0
        else:
            other = (": a 2-D file is one plane with no instance axis, npy-planes-zip-glob-krokicki-179 stacks "
                     "those" if len(self.shape) == 2 else
                     f": its second axis has {self.shape[1]} entries, and which of them is a mask is not decided "
                     "here" if len(self.shape) == 4 else "")
            raise ValueError(f"{self.name}: shape {self.shape} ({self.stored}); this snippet reads {READS}{other}")
        self.count = n if h and w else 0
        self.plane: tuple[int, int] | None = (h, w) if h and w else None
        if self.count > MAX_ID:
            raise ValueError(f"{self.name}: {self.count} instances ({self.holds}), more than the {MAX_ID} ids of "
                             "uint16")
        if self._info.file_size < self._offset + int(np.prod(self.shape)) * self.stored.itemsize:
            raise ValueError(f"{self.name}: the file is {self._info.file_size} bytes, which ends before the "
                             f"{self.holds} its header promises is complete")

    def ids(self) -> np.ndarray:
        """(height, width) uint16: k + 1 on the pixels of mask k; where masks overlap, the one covering fewer
        pixels is on top (of two that cover as many, the later one). Raises on a value other than 0 and 1."""
        assert self.plane is not None
        h, w = self.plane
        out = np.zeros((h, w), np.uint16)
        area = np.zeros((h, w), np.int64)       # how many pixels the mask on top of each pixel covers
        size = h * w * self.stored.itemsize
        with self._zf.open(self._info) as fh:
            stack = None
            if self.fortran:                    # a Fortran-ordered file spreads a mask over all of its bytes
                data = fh.read()[self._offset:self._offset + self.count * size]
                if len(data) != self.count * size:
                    raise ValueError(f"{self.name}: the file ends before the {self.holds} its header promises is "
                                     "complete")
                stack = np.frombuffer(data, self.stored).reshape(self.shape, order="F").reshape(self.count, h, w)
            else:
                fh.read(self._offset)
            for k in range(self.count):         # one mask in memory at a time, not the stack
                if stack is not None:
                    values = stack[k]
                else:
                    data = fh.read(size)
                    if len(data) != size:
                        raise ValueError(f"{self.name}: the file ends inside mask {k} of the {self.holds} its "
                                         "header promises")
                    values = np.frombuffer(data, self.stored).reshape(h, w)
                mask = values != 0              # a NaN is not 0 and not 1: it is refused below
                wrong = mask & (values != 1)
                if wrong.any():
                    found = ", ".join(repr(v.item()) for v in np.unique(values[wrong])[:8])
                    raise ValueError(f"{self.name}: mask {k} of {self.count} ({self.holds}) holds {found} "
                                     f"({int(wrong.sum())} values that are neither 0 nor 1); this snippet reads "
                                     "stacks of binary masks, one per instance, and the plane is not read. Such a "
                                     "file holds ids or measurements, not one mask per instance")
                rows, cols = np.flatnonzero(mask.any(axis=1)), np.flatnonzero(mask.any(axis=0))
                if not rows.size:
                    continue                    # a mask that covers nothing: its id is not in the plane
                box = (slice(rows[0], rows[-1] + 1), slice(cols[0], cols[-1] + 1))
                mask, n = mask[box], int(np.count_nonzero(mask))
                top = mask & ((area[box] == 0) | (area[box] >= n))
                out[box][top] = k + 1
                area[box][top] = n
            if stack is None:
                fh.read()                       # to the member's end, where zipfile checks its CRC
        return out


class _Planes:
    """One `.npy` file per z plane, its masks merged to ids. The last plane merged is kept, so the patches of one
    plane read its file once."""
    axes = "zyx"
    dtype = np.dtype(np.uint16)
    voxel_size_nm = None        # an .npy file is its values and nothing else: no calibration
    # One file is one z plane, and which mask is on top of a pixel depends on how many pixels each mask of the
    # file covers: any region costs the whole file.
    access = "plane"

    def __init__(self, members: list[Member]):
        self._members = members
        self._opened: dict[int, _File] = {}     # the files whose headers were read at open
        self._sized = None
        for k, m in enumerate(members):         # normally the first: a file without a value says no size
            f = self._opened[k] = _File(*m)
            if f.plane is not None:
                self._sized = f
                break
        if self._sized is None:
            raise ValueError(f"none of the {len(members)} files holds a value (the first, {self._opened[0].name}, "
                             f"holds {self._opened[0].holds}), so nothing says the height and width of the array; "
                             f"this snippet reads {READS}")
        assert self._sized.plane is not None
        self._plane_shape = self._sized.plane
        self.shape = (len(members), *self._plane_shape)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.array(self._plane(range(len(self._members))[z])[y, x])    # IndexError out of range, like numpy
        planes = [self._plane(k)[y, x] for k in range(len(self._members))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[y, x].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: the ids of file k, whose height and width are checked against the array's."""
        if self._last is None or self._last[0] != k:
            f = self._opened.get(k) or _File(*self._members[k])
            if f.plane is None:         # no value, so no size to check: a file without instances
                ids = np.zeros(self._plane_shape, self.dtype)
            elif f.plane != self._plane_shape:
                raise ValueError(f"{f.name} holds {f.holds}, masks of {f.plane[0]}x{f.plane[1]} (y, x), but the "
                                 f"array's are {self._plane_shape[0]}x{self._plane_shape[1]}, from "
                                 f"{self._sized.name} ({self._sized.holds}); the files of one array must have one "
                                 "height and width (their instance counts may differ), so choose the files of "
                                 "each size with a narrower params.glob")
            else:
                ids = f.ids()
            self._last = (k, ids)
        return self._last[1]


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be, else staged whole (a server without Range)."""
    try:
        try:
            return ZipFile(io.open(url))
        except NeedsFetch:
            return ZipFile(io.fetch(url))
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip file ({e}); a url names the zip that holds the .npy files") from None


def _check_pairs(url: str, masks: list[str], glob: str, images: list[str], pattern: str, holds: str) -> None:
    """Raises unless the masks and the images they pair with have the same stems in the same order."""
    if not images:
        raise ValueError(f"no member of {url} matches params.images {pattern!r}; the zip holds: {holds}")
    ours, theirs = [_stem(n) for n in masks], [_stem(n) for n in images]
    if ours == theirs:
        return
    only_masks, only_images = sorted(set(ours) - set(theirs)), sorted(set(theirs) - set(ours))

    def some(stems: list[str]) -> str:
        return f"{len(stems)}" + (f" ({', '.join(map(repr, stems[:5]))}{', ...' if len(stems) > 5 else ''})"
                                  if stems else "")
    if only_masks or only_images:
        detail = f"stems only among the masks: {some(only_masks)}; only among the images: {some(only_images)}"
    elif len(ours) != len(theirs):
        detail = "the same stems, but one of them more than once"
    else:
        at = next(i for i, (a, b) in enumerate(zip(ours, theirs)) if a != b)
        detail = f"the same stems in another order: plane {at} is {ours[at]!r} of the masks and {theirs[at]!r} of " \
                 "the images"
    raise ValueError(f"{url}: params.glob {glob!r} matches {len(ours)} files and params.images {pattern!r} "
                     f"{len(theirs)}, and their stems (file names without folder and extension) do not pair plane "
                     f"for plane; {detail}")


def open_array(src: Source, io: IO) -> Array:
    glob, images = src.params.get("glob"), src.params.get("images")
    for key, value in (("glob", glob), ("images", images)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{key} must be a member name pattern such as 'masks/*.npy', got {value!r}")
    if not src.urls:
        raise ValueError("the binding gives no url")
    for url in src.urls:
        at = url.find("::", max(url.find("/", url.find("://") + 3), 0))
        if at >= 0:
            raise ValueError(f"{url}: a url names the zip itself and params.glob the files inside it, so write "
                             f"urls: [{url[:at]}] and glob: {url[at + 2:]!r}. The zip is then one download for "
                             "`harness fetch`, where a member url is one download per file")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same zip twice")
    members: list[Member] = []
    for url in src.urls:
        zf = _open_zip(url, io)
        files = _files(zf)
        if glob is None:
            raise ValueError("params.glob is needed: the member name pattern of the .npy files, one per z plane, "
                             f"such as 'masks/*.npy'. {url} holds: {_folders(files)}")
        names = sorted(n for n in files if fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip holds: {_folders(files)}")
        if images is not None:
            _check_pairs(url, names, glob, sorted(n for n in files if fnmatchcase(n, images)), images,
                         _folders(files))
        members += [(zf, url, n) for n in names]
    return _Planes(members)
