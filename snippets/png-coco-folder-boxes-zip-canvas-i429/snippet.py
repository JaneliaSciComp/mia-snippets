"""PNG images of differing height and width in the folders of one zip, each folder with an MS COCO JSON of its
own that lists its images with their size and their `bbox` annotations: all the images as one array, one image
per z plane, or their boxes painted on the same planes.

`params.images` is a pattern over the zip's member names for the PNGs, of every folder at once.
`params.annotations` is the path from an image's folder to the COCO file that lists it (`../result.json`), so
each image is read with the file of its own folder; a member is the `images[]` entry of that file whose
`file_name` has its base name.

Every plane is a canvas, the largest height and the largest width that the COCO files state for the array's
images. A file sits at the top left of its plane and the rest of the plane is 0. The colour samples of a PNG are
the c axis (R, G, B; a grey file has none). An alpha sample is not a channel of the array: it says where the
file's picture is, so a pixel of alpha 0 is 0 in every colour sample, as the plane beyond the image is, and every
other pixel has the colour the file stores for it.

With `params.boxes` the array is the boxes, each `[x, y, width, height]` filled with its number among its image's
boxes (`instance`) or with its class (`semantic`). `params.classes` names the categories whose boxes are read; a
semantic box is then filled with the 1-based position of its category's name there, which keeps a category of
id 0 apart from the background and is one value in every COCO file whatever ids it gives. No `segmentation` is
needed or read.

`open_array` reads the zip's directory and the COCO files and, for an array of images, the first image's file for
what its header says. `read` fetches the PNG of each plane it is asked for, one zip member at a time.
"""
import json
import math
import posixpath
import re
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple
from zipfile import BadZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
SHOWN = 30          # folders, names or boxes listed in an error before it is cut
ID_MAX = 65535      # the boxes are uint16
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 33       # the signature and the IHDR chunk
COLOUR_TYPES = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
SAMPLES = {0: 1, 2: 3, 4: 2, 6: 4}      # the colour types this snippet reads, and their samples per pixel
ALPHA = (4, 6)      # the colour types whose last sample is alpha: it is not a channel of the array


class _Image(NamedTuple):
    """One plane: a zip member and what the COCO file of its folder says of it."""
    member: str                 # the member's name in the zip
    coco: str                   # the member that is its COCO file
    id: int                     # images[].id in that file
    size: tuple[int, int]       # images[].height, images[].width


class _Header(NamedTuple):
    """What a PNG's IHDR says."""
    size: tuple[int, int]       # height, width
    depth: int                  # bits per sample
    colour: int                 # colour type

    @property
    def colours(self) -> int:
        """The colour samples per pixel: the stored ones without an alpha."""
        return SAMPLES[self.colour] - (self.colour in ALPHA)

    @property
    def kind(self) -> str:
        return f"{self.depth}-bit {COLOUR_TYPES.get(self.colour, f'colour type {self.colour}')}"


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


def _file(zip_url: str, member: str, io: IO) -> Path:
    """The whole zip member, staged. It is one request for its own bytes; where the server gives no range, the
    zip is staged whole once and the member taken from there."""
    try:
        return io.fetch(f"{zip_url}::{member}")
    except NeedsFetch:
        io.fetch(zip_url)
        return io.fetch(f"{zip_url}::{member}")


def _base(name: str) -> str:
    return name.rpartition("/")[2]


def _natural(name: str) -> tuple[list[tuple[int, int | str]], str]:
    """Sort key under which digit runs compare as numbers (image 9 before image 10), and before any other text."""
    return [(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", name) if t], name


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _offers(names: list[str]) -> str:
    """What the zip holds, as patterns a binding can use: first the patterns that take the files of several
    folders at once (folders that differ in one part of their path, which becomes `*`), then one pattern per
    folder and extension, each with its file count."""
    count: Counter[tuple[str, str]] = Counter()
    for name in names:
        folder, _, base = name.rpartition("/")
        count[folder, f"*.{base.rpartition('.')[2]}" if "." in base[1:] else "*"] += 1
    joined: dict[str, list[int]] = {}
    for (folder, tail), n in count.items():
        parts = folder.split("/") if folder else []
        for k in range(len(parts)):
            joined.setdefault("/".join([*parts[:k], "*", *parts[k + 1:], tail]), []).append(n)
    several = [f"'{pattern}' ({sum(ns)} in {len(ns)} folders)" for pattern, ns in sorted(joined.items())
               if len(ns) > 1]
    single = [f"'{folder}/{tail}' ({n})" if folder else f"'{tail}' ({n})"
              for (folder, tail), n in sorted(count.items())]
    return (f"over several folders: {_cut(several)}; " if several else "") + f"folder by folder: {_cut(single)}"


def _pick(names: list[str], pattern: object, url: str) -> list[str]:
    """The members `pattern` matches, in the natural order of their names. A missing pattern and one that
    matches nothing raise."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("params.images is required: an fnmatch pattern over the zip's member names for the PNGs "
                         f"(`*` also crosses `/`), e.g. 'set/*/images/*.png'. {url} holds, {_offers(names)}")
    matched = sorted((n for n in names if fnmatchcase(n, pattern)), key=_natural)
    if not matched:
        raise ValueError(f"params.images {pattern!r} matches no member of {url}, which holds, {_offers(names)}")
    return matched


def _near(member: str, names: list[str]) -> list[str]:
    """The zip's .json members in the folder of `member` or in a folder above it, as paths from that folder,
    the nearest first: what params.annotations can be for this image."""
    folder = posixpath.dirname(member)
    out = []
    for name in names:
        above = posixpath.dirname(name)
        if name.lower().endswith(".json") and (not above or folder == above or folder.startswith(above + "/")):
            out.append(posixpath.relpath(name, folder or "."))
    return sorted(out, key=lambda path: (path.count("/"), path))


def _coco_of(matched: list[str], path: object, names: list[str], url: str) -> dict[str, str]:
    """member -> the member that is its COCO file: `path` taken from the member's folder. A missing path, and one
    that leads to no member of the zip for some image, raise with what the zip offers."""
    listed = set(names)
    near = _near(matched[0], names)
    jsons = [repr(n) for n in names if n.lower().endswith(".json")]
    offer = (f"From the folder of {matched[0]!r} the zip offers {_cut([repr(p) for p in near])}" if near else
             f"The zip has no .json in the folder of {matched[0]!r} or above it; its .json members are "
             f"{_cut(jsons) or 'none'}")
    if not isinstance(path, str) or not path or path.startswith("/"):
        raise ValueError("params.annotations is required: the path from an image's folder to the COCO JSON that "
                         "lists it, e.g. 'result.json' for a file beside the images or '../result.json' for one "
                         f"in the folder above, got {path!r}. {offer}")
    out: dict[str, str] = {}
    lone: list[str] = []
    for member in matched:
        target = posixpath.normpath(posixpath.join(posixpath.dirname(member), path))
        if target in listed:
            out[member] = target
        else:
            lone.append(f"{member!r} ({target!r})")
    if lone:
        raise ValueError(f"params.annotations {path!r}, taken from the folder of each image, is no member of "
                         f"{url} for {len(lone)} of the {len(matched)} images that params.images matches, e.g. "
                         f"{', '.join(lone[:3])}. {offer}")
    return out


def _document(zip_url: str, member: str, io: IO) -> dict:
    """The COCO JSON that is `member`, parsed."""
    where = f"{zip_url}::{member}"
    try:
        doc = json.loads(_file(zip_url, member, io).read_bytes().decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{where}: not a UTF-8 JSON document ({e}); params.annotations leads to the COCO JSON "
                         "of an image's folder") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("images"), list):
        raise ValueError(f"{where}: not a COCO JSON (an object with an `images` list); params.annotations leads "
                         "to the COCO JSON of an image's folder")
    return doc


def _images(matched: list[str], coco_of: dict[str, str], docs: dict[str, dict], zip_url: str) -> list[_Image]:
    """The matched members, each with the id, height and width that the images[] entry of its name (without
    folders) has in the COCO file of its folder. A member that its file does not list raises."""
    entries: dict[str, dict[str, list[dict]]] = {}      # COCO member -> base name -> its images[] entries
    for coco, doc in docs.items():
        where = f"{zip_url}::{coco}"
        by_base = entries[coco] = {}
        ids: dict[int, str] = {}
        for entry in doc["images"]:
            if not (isinstance(entry, dict) and isinstance(entry.get("file_name"), str) and entry["file_name"]):
                raise ValueError(f"{where}: an images[] entry without a file_name: {str(entry)[:200]}")
            base = _base(entry["file_name"].replace("\\", "/"))
            if not (_whole(entry.get("id")) and all(_whole(entry.get(k)) and entry[k] > 0
                                                    for k in ("height", "width"))):
                raise ValueError(f"{where}: the images[] entry of {base!r} has no whole-number id, height and "
                                 f"width: {str(entry)[:200]}")
            if entry["id"] in ids:
                raise ValueError(f"{where}: images[] gives the id {entry['id']} to {ids[entry['id']]!r} and to "
                                 f"{base!r}; an annotation names its image by id")
            ids[entry["id"]] = base
            by_base.setdefault(base, []).append(entry)
    out: list[_Image] = []
    lone: list[str] = []
    for member in matched:
        coco = coco_of[member]
        found = entries[coco].get(_base(member), [])
        if len(found) > 1:
            raise ValueError(f"{zip_url}::{coco}: {len(found)} images[] entries have the file name "
                             f"{_base(member)!r} (without folders); the image's size and boxes are then not one")
        if not found:
            lone.append(f"{member!r} (not in {coco!r})")
            continue
        out.append(_Image(member, coco, found[0]["id"], (found[0]["height"], found[0]["width"])))
    if lone:
        raise ValueError(f"{len(lone)} of the {len(matched)} members of {zip_url} that params.images matches are "
                         "not the file_name (without folders) of an images[] entry of the COCO file that "
                         f"params.annotations leads to from their folder: {_cut(lone)}. An image's size and boxes "
                         "come from that entry; match only the images that the files list")
    return out


def _categories(doc: dict, where: str) -> dict[int, str]:
    """categories[] as id -> name."""
    if not isinstance(doc.get("categories"), list):
        raise ValueError(f"{where}: no `categories` list; a box's class is a category of categories[]")
    out: dict[int, str] = {}
    for c in doc["categories"]:
        if not (isinstance(c, dict) and _whole(c.get("id")) and isinstance(c.get("name"), str)):
            raise ValueError(f"{where}: a categories[] entry without a whole-number id and a name: {str(c)[:200]}")
        if c["id"] in out:
            raise ValueError(f"{where}: categories[] gives the id {c['id']} to {out[c['id']]!r} and to "
                             f"{c['name']!r}")
        out[c["id"]] = c["name"]
    return out


def _counted(docs: dict[str, dict], images: list[_Image]) -> Counter[str]:
    """The number of boxes on the array's images per category name, for an error to show."""
    count: Counter[str] = Counter()
    for coco, doc in docs.items():
        names = {c.get("id"): c.get("name") for c in doc.get("categories", []) if isinstance(c, dict)}
        ids = {image.id for image in images if image.coco == coco}
        for a in doc.get("annotations", []):
            name = names.get(a.get("category_id")) if isinstance(a, dict) and a.get("image_id") in ids else None
            if isinstance(name, str):
                count[name] += 1
    return count


def _values(docs: dict[str, dict], images: list[_Image], mode: str, classes: object,
            zip_url: str) -> dict[str, dict[int, int] | None]:
    """Per COCO file, category_id -> the value a semantic box of it is filled with; only the categories whose
    boxes are read are in it. None stands for every category (instance boxes without `classes`).

    With `classes`, a category is read when the list names it, and its value is the 1-based position of its name
    there: one value in every file, whatever id a file gives the category. Without it every box is read and a
    semantic box is filled with its category_id, so the ids must be 1..65535 and mean one name in every file."""
    if classes is None and mode == "instance":
        return {coco: None for coco in docs}
    known = {coco: _categories(doc, f"{zip_url}::{coco}") for coco, doc in docs.items()}
    first = next(iter(known))
    count = _counted(docs, images)
    offer = (f"{zip_url}::{first} has the categories (id: name, with the number of boxes of that name on the "
             f"array's {len(images)} images) "
             + _cut([f"{i}: {name!r} ({count[name]})" for i, name in sorted(known[first].items())])
             + "; as params.classes in the order of their ids: "
             + json.dumps([name for _, name in sorted(known[first].items())][:SHOWN], ensure_ascii=False))
    if classes is None:
        for coco, cats in known.items():
            if cats != known[first]:
                raise ValueError(f"{zip_url}::{coco} and ::{first} do not give the same ids to the same category "
                                 "names, so a category_id is not one class over the array. Give params.classes, "
                                 f"the category names in the order of the values 1, 2, ...: {offer}")
        return {coco: {i: i for i in cats if 1 <= i <= ID_MAX} for coco, cats in known.items()}
    if not (isinstance(classes, list) and classes and all(isinstance(c, str) and c for c in classes)
            and len(set(classes)) == len(classes) and len(classes) <= ID_MAX):
        raise ValueError("params.classes must be a list of different category names (the boxes of these "
                         "categories are read, and a semantic box is filled with the 1-based position of its "
                         f"category's name in the list), got {str(classes)[:200]}. {offer}")
    out: dict[str, dict[int, int] | None] = {}
    for coco, cats in known.items():
        ids: dict[str, list[int]] = {}
        for i, name in cats.items():
            ids.setdefault(name, []).append(i)
        wrong = [c for c in classes if len(ids.get(c, [])) != 1]
        if wrong:
            raise ValueError(f"params.classes names {wrong}, each of which must be the name of exactly one "
                             f"category of every COCO file of the array, and is not in {zip_url}::{coco} "
                             f"(categories {_cut([f'{i}: {name!r}' for i, name in sorted(cats.items())])}). "
                             f"{offer}")
        out[coco] = {ids[c][0]: k + 1 for k, c in enumerate(classes)}
    return out


def _boxes(docs: dict[str, dict], images: list[_Image], mode: str, classes: object,
           zip_url: str) -> list[np.ndarray]:
    """Per plane, the read boxes of its image as rows (y0, x0, y1, x1, value) in painting order: largest first,
    by the area width * height that `bbox` gives, annotations[] order among equals.

    A `bbox` is COCO's [x, y, width, height] in image pixels, x right and y down from the image's top left corner.
    It covers the pixels whose centre lies in it: [ceil(y - 0.5), ceil(y + height - 0.5)) x [ceil(x - 0.5),
    ceil(x + width - 0.5)), i.e. each edge moved to the nearest pixel edge. The part beyond the image is cut, and
    a box that then covers no pixel raises. Boxes of categories that are not read are not looked at."""
    value_of = _values(docs, images, mode, classes, zip_url)
    plane_of = {(image.coco, image.id): k for k, image in enumerate(images)}
    rows: list[list[tuple[float, int, int, int, int, int]]] = [[] for _ in images]
    number = [0] * len(images)      # read boxes met so far, per image
    lost: list[str] = []
    for coco, doc in docs.items():
        where = f"{zip_url}::{coco}"
        if not isinstance(doc.get("annotations"), list):
            raise ValueError(f"{where}: no `annotations` list, so its images have no boxes to paint")
        values = value_of[coco]
        ids = set(_categories(doc, where)) if values is not None else set()
        for a in doc["annotations"]:
            # an annotation of an image that is not in this array, or of none, is not painted, whatever it holds
            if not isinstance(a, dict) or not _whole(a.get("image_id")) or (coco, a["image_id"]) not in plane_of:
                continue
            k = plane_of[coco, a["image_id"]]
            ny, nx = images[k].size
            at = f"annotation {a.get('id')} of {images[k].member!r} ({ny}x{nx})"
            if values is None:
                value = 0       # instance boxes of every category: numbered below
            else:
                category = a.get("category_id")
                if not _whole(category) or category not in ids:
                    raise ValueError(f"{where}: {at} has category_id {category!r}, which is not an id of "
                                     "categories[], so it cannot be said which class the box has")
                if category not in values:
                    if classes is not None:
                        continue        # a category that params.classes does not name: not read
                    raise ValueError(f"{where}: {at} has category_id {category}, which is not in 1..{ID_MAX} (0 "
                                     "is the background of the planes). Give params.classes, the category names "
                                     "in the order of the values 1, 2, ... their boxes are filled with, e.g. "
                                     + json.dumps([name for _, name in sorted(_categories(doc, where).items())]
                                                  [:SHOWN], ensure_ascii=False))
                value = values[category]
            number[k] += 1
            if mode == "instance":
                value = number[k]
                if value > ID_MAX:
                    raise ValueError(f"{where}: {at}: the image has more than {ID_MAX} read boxes, which do not "
                                     "fit uint16")
            bbox = a.get("bbox")
            if not isinstance(bbox, list) or len(bbox) != 4 or not all(
                    isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in bbox):
                raise ValueError(f"{where}: {at}: bbox is not a list of four numbers: {str(bbox)[:80]}")
            x, y, w, h = bbox
            if w < 0 or h < 0:
                raise ValueError(f"{where}: {at}: bbox {bbox}, read as [x, y, width, height], has a negative "
                                 "width or height; this snippet reads COCO's [x, y, width, height] and no corner "
                                 "pairs")
            y0, x0 = max(math.ceil(y - 0.5), 0), max(math.ceil(x - 0.5), 0)
            y1, x1 = min(math.ceil(y + h - 0.5), ny), min(math.ceil(x + w - 0.5), nx)
            if not (y0 < y1 and x0 < x1):
                why = ("no width or height" if w == 0 or h == 0 else
                       "outside the image" if y >= ny or x >= nx or y + h <= 0 or x + w <= 0 else
                       "between pixel centres")
                lost.append(f"{at}: bbox {bbox} ({why})")
                continue
            rows[k].append((float(w) * float(h), y0, x0, y1, x1, value))
    if lost:
        raise ValueError(f"{len(lost)} of the read boxes of the array's {len(images)} images, read as [x, y, "
                         f"width, height], cover no pixel of their image (height x width given): {_cut(lost)}. "
                         "A box without pixels cannot be painted; this snippet does not leave boxes out")
    out = []
    for boxes in rows:
        ordered = sorted(boxes, key=lambda b: -b[0])    # stable: of two equal boxes the later one is painted last
        out.append(np.array([b[1:] for b in ordered], np.int64).reshape(-1, 5))
    return out


def _png_header(data: bytes, name: str) -> _Header:
    """A PNG's IHDR, which is its first chunk; nothing is decoded. A palette PNG and one of 1-, 2- or 4-bit
    samples raise, saying what the file is."""
    if data[:8] != PNG_MAGIC:
        raise ValueError(f"{name} is not a PNG (starts {data[:4]!r}); params.images matches the PNGs")
    if len(data) < PNG_HEAD or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk at its start")
    header = _Header((int.from_bytes(data[20:24], "big"), int.from_bytes(data[16:20], "big")), data[24], data[25])
    if header.colour not in SAMPLES or header.depth not in (8, 16):
        raise ValueError(f"{name}: a {header.kind} PNG; this snippet reads 8- and 16-bit grey and RGB PNGs, with "
                         "or without an alpha sample (no palette, no 1-, 2- or 4-bit samples)")
    return header


class _Stack:
    """One image per z plane, each at the top left of a canvas of one height and width."""
    access = "plane"            # any y/x region of a plane costs its whole file; see the README for the boxes
    voxel_size_nm = None        # COCO states no pixel size, and neither do the PNGs of the example (README)

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self) -> None:
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _plane(self, k: int) -> np.ndarray:
        last = self._last
        if last is None or last[0] != k:
            last = self._last = (k, self._build(k))
        return last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z])[idx].copy()     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


class _Pixels(_Stack):
    """The PNGs: (Y, X) per plane for grey files, (C, Y, X) with c = R, G, B for colour files. An alpha sample
    is no channel: where it is 0 the plane is 0, as it is beyond the image; elsewhere the plane has the colour
    samples as stored (PNG stores them not multiplied by alpha)."""

    def __init__(self, io: IO, zip_url: str, images: list[_Image], canvas: tuple[int, int]) -> None:
        super().__init__()
        self._io, self._zip, self._images = io, zip_url, images
        # the first image's file, for its IHDR: the array's bit depth and channels. Nothing is decoded
        with _file(zip_url, images[0].member, io).open("rb") as fh:
            self._header = self._check(0, fh.read(PNG_HEAD))
        colours = self._header.colours
        self.axes = "zcyx" if colours > 1 else "zyx"
        self.shape = (len(images), *((colours,) if colours > 1 else ()), *canvas)
        self.dtype = np.dtype("uint8" if self._header.depth == 8 else "uint16")

    def _check(self, k: int, data: bytes) -> _Header:
        """The IHDR of image k, whose height and width must be what its images[] entry says."""
        image = self._images[k]
        header = _png_header(data, f"{self._zip}::{image.member}")
        if header.size != image.size:
            raise ValueError(f"{self._zip}::{image.member}: the PNG is {header.size[0]}x{header.size[1]} (height "
                             f"x width) but its images[] entry in {image.coco!r} says {image.size[0]}x"
                             f"{image.size[1]}; the canvas and the boxes are placed by that entry, so the two "
                             "must agree")
        return header

    def _build(self, k: int) -> np.ndarray:
        image = self._images[k]
        name = f"{self._zip}::{image.member}"
        data = _file(self._zip, image.member, self._io).read_bytes()    # the harness inflates it, checks its CRC
        header = self._check(k, data)
        if header[1:] != self._header[1:]:
            raise ValueError(f"{name}: a {header.kind} PNG, but the array's first image "
                             f"({self._images[0].member}) is {self._header.kind}; all images of one array must "
                             "agree")
        img = np.asarray(imagecodecs.png_decode(data))
        samples = SAMPLES[header.colour]
        want = (*image.size, samples) if samples > 1 else image.size
        if img.dtype != self.dtype or img.shape != want:
            # e.g. a tRNS chunk, which the decoder turns into an alpha sample the IHDR does not announce
            raise ValueError(f"{name}: decoded as {img.dtype} {img.shape}, not the {self.dtype} {want} its header "
                             "announces (a transparency chunk?); this snippet reads the samples a PNG stores")
        if header.colour in ALPHA:
            # the last sample is alpha, the others colour: a pixel of alpha 0 shows nothing of the file and is
            # 0 like the plane beyond the image; the colour of every other pixel is kept as stored
            alpha, img = img[..., -1], img[..., :-1].copy()
            img[alpha == 0] = 0
            if header.colours == 1:
                img = img[..., 0]
        plane = np.zeros(self.shape[1:], self.dtype)        # 0 beyond the image, in every channel
        plane[..., :image.size[0], :image.size[1]] = np.moveaxis(img, 2, 0) if header.colours > 1 else img
        return plane


class _Painted(_Stack):
    """The boxes of each image painted on its plane: uint16, 0 where no box is and beyond the image."""
    def __init__(self, boxes: list[np.ndarray], canvas: tuple[int, int]) -> None:
        super().__init__()
        self._boxes = boxes
        self.axes = "zyx"
        self.shape = (len(boxes), *canvas)
        self.dtype = np.dtype("uint16")

    def _build(self, k: int) -> np.ndarray:
        """Each box filled over its pixels, largest first, so the smaller of two overlapping boxes is on top."""
        plane = np.zeros(self.shape[1:], self.dtype)
        for y0, x0, y1, x1, value in self._boxes[k].tolist():
            plane[y0:y1, x0:x1] = value
        return plane


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode = params.get("boxes")
    urls = list(src.urls)
    if len(urls) != 1 or _split(urls[0])[1] is not None:
        raise ValueError("the binding gives one url, the zip that holds the PNGs and their COCO files (a plain "
                         "url; its members are chosen by params.images and params.annotations, not by a "
                         f"`::<member>` or `::<glob>`); got {urls}")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the images), got {mode!r}")
    if mode is None and "classes" in params:
        raise ValueError("params.classes names the categories whose boxes are read and belongs to an array of "
                         "boxes (params.boxes 'instance' or 'semantic'); this array is the images")
    zip_url = urls[0]
    try:
        names = [n for n in _members(zip_url, io) if not n.endswith("/")]
    except BadZipFile as e:
        raise ValueError(f"{zip_url} is not read as a zip ({e}); the url is the zip that holds the PNGs and "
                         "their COCO files") from e
    matched = _pick(names, params.get("images"), zip_url)
    coco_of = _coco_of(matched, params.get("annotations"), names, zip_url)
    docs = {coco: _document(zip_url, coco, io) for coco in sorted(set(coco_of.values()), key=_natural)}
    images = _images(matched, coco_of, docs, zip_url)
    canvas = (max(image.size[0] for image in images), max(image.size[1] for image in images))
    if mode is None:
        return _Pixels(io, zip_url, images, canvas)
    return _Painted(_boxes(docs, images, mode, params.get("classes"), zip_url), canvas)
