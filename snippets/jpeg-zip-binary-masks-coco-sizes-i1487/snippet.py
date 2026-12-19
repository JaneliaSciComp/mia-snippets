"""Binary masks kept as grey JPEGs, one per image and named after it, members of one zip, for images of differing
height and width that an MS COCO JSON lists (`images[]` with file_name, width, height): the masks of the images
of one size as one array, one mask per z plane, 1 where the stored grey is 128 or more and 0 elsewhere.

It is the label beside `jpeg-coco-boxes-zip-sizes-i486`, which reads the images of one size from their own zip
as one array: given the same COCO file and `size`, plane k of this array is the mask of the image in plane k of
that one. The images themselves are not read, and neither is their zip: an image is known by its `images[]`
entry, which gives its file name, height and width.

The urls are the zip of the masks and then the COCO file. `params.masks` is a mask's member name with `*` where
the image's file name without its extension stands ('Masks/*_mask.jpg': the mask of `0033.jpg` is
`Masks/0033_mask.jpg`). Every image of the COCO file must have a mask and every member that fits the pattern an
image, or open raises and names them. The planes are the images of `params.size` ([height, width]) in the
natural order of their file names. `open_array` reads the zip's directory and the JSON and no JPEG; `read`
fetches the mask of each plane it is asked for, one zip member at a time, and refuses one whose height and width
are not what the COCO file says of its image.
"""
import json
import re
from collections import Counter
from pathlib import Path
from typing import NamedTuple
from zipfile import BadZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

THRESHOLD = 128     # a pixel is 1 where the stored grey is at least this
GLOB_CHARS = "*?["
SHOWN = 30          # patterns or sizes listed in an error before it is cut
PAIRS = 8           # images without a mask, and masks without an image, named in an error
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


class _Mask(NamedTuple):
    """One plane: a mask in the zip and what the COCO file says of its image."""
    url: str                    # <zip url>::<member>
    image: str                  # the image's images[].file_name, without folders
    size: tuple[int, int]       # images[].height, images[].width


def _split(url: str) -> tuple[str, str | None]:
    """(file url, zip member or None), as the harness splits a url: at the first `::` of its path."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _members(url: str, io: IO) -> list[str]:
    """The zip's member names: its directory by range, or from the zip staged whole where the server gives no
    range."""
    try:
        return io.list(url)
    except NeedsFetch:
        io.fetch(url)
        return io.list(url)


def _file(url: str, io: IO) -> Path:
    """The whole file or zip member at `url`, staged. A member is one request for its own bytes; where the
    server gives no range, its zip is staged whole once and the member taken from there."""
    try:
        return io.fetch(url)
    except NeedsFetch:
        container, member = _split(url)
        if member is None:
            raise
        io.fetch(container)
        return io.fetch(url)


def _base(name: str) -> str:
    return name.rpartition("/")[2]


def _stem(base: str) -> str:
    """A file name without its extension ('Taenia spp. egg_0110.jpg' -> 'Taenia spp. egg_0110')."""
    return base.rpartition(".")[0] if "." in base[1:] else base


def _natural(name: str) -> tuple[list[tuple[int, int | str]], str]:
    """Sort key under which digit runs compare as numbers (image 9 before image 10), and before any other text.
    It is the key of jpeg-coco-boxes-zip-sizes-i486, so the two readers put one image in one plane."""
    return [(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", name) if t], name


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items) - shown} more)" if len(items) > shown else "")


def _offers(names: list[str]) -> str:
    """What the zip holds, as patterns a binding can use for params.masks: one per folder and extension, with
    its file count. The ending that the names of a folder share from a separator on ('_mask') is kept in the
    pattern, so that `*` is what is left of a name: the image's."""
    groups: dict[tuple[str, str], list[str]] = {}
    for name in names:
        folder, slash, base = name.rpartition("/")
        stem = _stem(base)
        groups.setdefault((folder + slash, base[len(stem):]), []).append(stem)
    out = []
    for (folder, ext), stems in sorted(groups.items()):
        tail = ""
        if len(stems) > 1:
            first, last = min(s[::-1] for s in stems), max(s[::-1] for s in stems)
            same = next((i for i, (a, b) in enumerate(zip(first, last)) if a != b), min(len(first), len(last)))
            found = re.search(r"[^0-9A-Za-z].*$", first[:same][::-1])   # from the first separator: not a digit
            tail = found.group(0) if found else ""                      # that the names happen to share
        out.append(f"'{folder}*{tail}{ext}' ({len(stems)})")
    return _cut(out)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _fit(names: list[str], pattern: object, url: str) -> dict[str, str]:
    """What stands for `*` -> the member, for the members that `pattern` names: those that begin with what is
    before its `*` and end with what is after it, with a file name's part (no `/`) between."""
    if (not isinstance(pattern, str) or pattern.count("*") != 1 or pattern.endswith("/")
            or any(ch in pattern for ch in GLOB_CHARS[1:])):
        raise ValueError("params.masks is required: a mask's member name with one `*` where the file name of its "
                         "image stands, without the image's extension, e.g. 'folder/*_mask.jpg' (the mask of "
                         f"'0033.jpg' is then 'folder/0033_mask.jpg'); got {pattern!r}. {url} holds: "
                         f"{_offers(names)}")
    head, tail = pattern.split("*")
    fits: dict[str, str] = {}
    for name in names:
        if name.startswith(head) and name.endswith(tail) and len(name) > len(head) + len(tail):
            middle = name[len(head):len(name) - len(tail)]
            if "/" not in middle:
                fits[middle] = name
    if not fits:
        raise ValueError(f"params.masks {pattern!r} names no member of {url}, which holds: {_offers(names)}")
    return fits


def _document(url: str, io: IO) -> dict:
    """The COCO JSON at `url` (a plain url or a zip member), parsed."""
    try:
        doc = json.loads(_file(url, io).read_bytes().decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a UTF-8 JSON document ({e}); the second url is the COCO JSON that lists "
                         "the images of the masks") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("images"), list):
        raise ValueError(f"{url}: not a COCO JSON (an object with an `images` list); the second url is the COCO "
                         "JSON that lists the images of the masks")
    return doc


def _listed(doc: dict, where: str) -> dict[str, tuple[int, int]]:
    """images[] as file name (without folders) -> (height, width)."""
    out: dict[str, tuple[int, int]] = {}
    for entry in doc["images"]:
        if not (isinstance(entry, dict) and isinstance(entry.get("file_name"), str)):
            continue                # not an image that a reader of the images could name either
        base = _base(entry["file_name"].replace("\\", "/"))
        if base in out:
            raise ValueError(f"{where}: two images[] entries have the file name {base!r}; the image's size and "
                             "mask are then not one")
        if not all(_whole(entry.get(k)) and entry[k] > 0 for k in ("height", "width")):
            raise ValueError(f"{where}: the images[] entry of {base!r} has no whole-number height and width: "
                             f"{str(entry)[:200]}")
        out[base] = (entry["height"], entry["width"])
    if not out:
        raise ValueError(f"{where}: images[] names no file (no entry has a file_name)")
    return out


def _pair(listed: dict[str, tuple[int, int]], fits: dict[str, str], pattern: str, zip_url: str,
          where: str) -> list[_Mask]:
    """Every image of the COCO file with its mask, in the natural order of the images' file names. An image
    without a mask and a mask without an image raise: the array is the label of exactly the listed images."""
    by_stem: dict[str, str] = {}
    for base in sorted(listed, key=_natural):
        if _stem(base) in by_stem:
            raise ValueError(f"{where}: the images {by_stem[_stem(base)]!r} and {base!r} differ in their "
                             "extension only, and a mask is named after its image without the extension")
        by_stem[_stem(base)] = base
    bare = [base for stem, base in by_stem.items() if stem not in fits]
    stray = sorted((name for middle, name in fits.items() if middle not in by_stem), key=_natural)
    if bare or stray:
        some = next(iter(by_stem.values()))
        raise ValueError(
            f"{where} lists {len(listed)} images and params.masks {pattern!r} names {len(fits)} members of "
            f"{zip_url}, which do not pair one to one: {len(bare)} images have no mask"
            + (f" ({_cut([repr(b) for b in bare], PAIRS)})" if bare else "")
            + f" and {len(stray)} masks have no image" + (f" ({_cut([repr(s) for s in stray], PAIRS)})" if stray else "")
            + f". The mask of an image is the member that params.masks names with the image's file name, without "
            f"its extension, in place of `*`: {pattern.replace('*', _stem(some))!r} for {some!r}. Give the "
            "COCO file that lists exactly the images of these masks, and the pattern of their names; the pattern "
            f"names e.g. {_cut([repr(n) for n in sorted(fits.values(), key=_natural)[:3]])}")
    return [_Mask(f"{zip_url}::{fits[stem]}", base, listed[base]) for stem, base in by_stem.items()]


def _of_size(masks: list[_Mask], size: object, where: str) -> list[_Mask]:
    """The masks of the array: those of the images of `size` ([height, width]), or all of them when the images
    have one size and none is given. Any other case raises with the sizes the COCO file states and the number of
    images of each."""
    count = Counter(mask.size for mask in masks)
    offer = (f"{where} states these [height, width] for its {len(masks)} images (with the number of images): "
             + _cut([f"[{ny}, {nx}] ({n})" for (ny, nx), n in sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))]))
    if size is None:
        if len(count) > 1:
            raise ValueError("the masks of one array have one height and width, and the images differ: give "
                             f"params.size, and bind one array per size. {offer}")
        return masks
    if not (isinstance(size, list) and len(size) == 2 and all(_whole(v) and v > 0 for v in size)):
        raise ValueError(f"params.size must be [height, width] in pixels, got {size!r}. {offer}")
    if tuple(size) not in count:
        raise ValueError(f"params.size {size} is the size of no image. {offer}")
    return [mask for mask in masks if mask.size == tuple(size)]


def _jpeg_header(data: bytes, name: str) -> tuple[int, int, int]:
    """(height, width, samples) from the frame header of an 8-bit JPEG; nothing is decoded."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r})")
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            break
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
            pos += 2
            continue
        if marker in SOF:
            if pos + 10 > len(data):
                break
            if data[pos + 4] != 8:
                raise ValueError(f"{name}: {data[pos + 4]}-bit JPEG; this snippet reads 8-bit JPEGs only")
            return (int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big"),
                    data[pos + 9])
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    raise ValueError(f"{name}: no JPEG start-of-frame segment found")


class _Masks:
    """One mask per z plane, all of one height and width: 1 where the stored grey is THRESHOLD or more."""
    axes = "zyx"
    access = "plane"            # any y/x region of a plane costs its whole file
    voxel_size_nm = None        # COCO states no pixel size, and a JPEG's density is a print size

    def __init__(self, io: IO, masks: list[_Mask], where: str) -> None:
        self._io, self._masks, self._where = io, masks, where
        self.shape: tuple[int, ...] = (len(masks), *masks[0].size)
        self.dtype = np.dtype("uint8")
        self._last: tuple[int, np.ndarray] | None = None    # the last plane decoded: boxes of one plane follow

    def _build(self, k: int) -> np.ndarray:
        mask = self._masks[k]
        data = _file(mask.url, self._io).read_bytes()       # the harness inflates the member and checks its CRC
        ny, nx, samples = _jpeg_header(data, mask.url)
        if samples != 1:
            raise ValueError(f"{mask.url}: a JPEG of {samples} samples; this snippet reads grey (one-sample) "
                             f"masks only, as 1 where the grey is {THRESHOLD} or more")
        if (ny, nx) != mask.size:
            raise ValueError(f"{mask.url}: the mask is {ny}x{nx} (height x width) but the images[] entry of its "
                             f"image {mask.image!r} in {self._where} says {mask.size[0]}x{mask.size[1]}; a mask "
                             "that is not of its image's size does not lie on it pixel by pixel")
        grey = np.asarray(imagecodecs.jpeg_decode(data))
        if grey.dtype != np.uint8 or grey.shape != (ny, nx):
            raise ValueError(f"{mask.url}: decoded as {grey.dtype} {grey.shape}, not uint8 ({ny}, {nx})")
        return (grey >= THRESHOLD).astype(self.dtype)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z])[idx].copy()     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    urls = list(src.urls)
    if len(urls) != 2 or _split(urls[0])[1] is not None or any(ch in (_split(urls[1])[1] or "") for ch in GLOB_CHARS):
        raise ValueError("the binding gives two urls: first the zip that holds the masks (a plain url; its members "
                         "are named by params.masks, not by a `::<glob>`), then the COCO JSON that lists their "
                         f"images (a plain url, or `<zip url>::<member>` for a file inside a zip); got {urls}")
    zip_url, where = urls
    try:
        names = [n for n in _members(zip_url, io) if not n.endswith("/")]
    except BadZipFile as e:
        raise ValueError(f"{zip_url} is not read as a zip ({e}); the first url is the zip that holds the masks, "
                         "the second the COCO JSON") from e
    pattern = params.get("masks")
    fits = _fit(names, pattern, zip_url)
    masks = _pair(_listed(_document(where, io), where), fits, str(pattern), zip_url, where)
    return _Masks(io, _of_size(masks, params.get("size"), where), where)
