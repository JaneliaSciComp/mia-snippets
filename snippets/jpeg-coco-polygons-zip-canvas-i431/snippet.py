"""The polygon segmentations one MS COCO JSON file holds for JPEG images of differing height and width, both
members of one zip: a label array with one image per z plane, on a canvas the binding gives.

The url is the zip. `params.glob` picks the images among its members, sorted by name, and `params.annotations`
names the COCO file, wherever in the zip it lies. An image's polygons are those of the `images` entry whose
`file_name` ends the member's name (`P0359_1.jpg` for `images/P0359/P0359_1.jpg`), filled on a grid of the
`height` and `width` that entry states. An array has one shape, so every plane is `params.canvas` (height, width):
the image's grid sits in the centre of its plane, at row (H - h) // 2 and column (W - w) // 2, and the rest of the
plane is 0. That is where jpeg-zip-canvas-glob puts the image itself, so with the same `glob` and `canvas` the two
arrays pair plane by plane and pixel by pixel.

`params.vertices` says what a polygon coordinate is: a position on the image, whole numbers lying between pixels
('corners', COCO's own reading: a pixel is filled when its centre is inside the outline), or a pixel index, as an
outline traced through the boundary pixels of a mask has it ('pixels': the pixels on the outline are filled too).

`open_array` reads the zip's directory and the whole COCO file, and checks every annotation of the images it
binds. `read` draws the planes it is asked for; the first time a plane is drawn, the frame header of its JPEG is
read, and a size other than the entry's raises. No image is decoded.
"""
import json
import math
from fnmatch import fnmatchcase
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

IDS = ("instance", "semantic")
VERTICES = ("corners", "pixels")
JPEG_NAMES = (".jpg", ".jpeg")
HEAD = 1 << 16      # bytes of a JPEG searched first for its frame header; the whole member only when that is not enough
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
SHOWN = 40          # entries an error lists before it cuts the list

Grid = tuple[int, int]                                  # (height, width)
Shape = tuple[np.ndarray, ...]                          # one annotation: its rings, each (n, 2) float64 of x, y
Plane = tuple[str, Grid, tuple[tuple[int, Shape], ...]]  # member name, its image's grid, (value, shape) per annotation


def _listed(items: list, shown: int = SHOWN) -> str:
    return ", ".join(str(i) for i in items[:shown]) + (f" and {len(items) - shown} more" if len(items) > shown else "")


def _pixels(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _key(v: object) -> bool:
    """An id that images and annotations can be matched by."""
    return isinstance(v, (int, str)) and not isinstance(v, bool)


def _sizes(counts: dict[Grid, int]) -> str:
    return ", ".join(f"{h}x{w}: {n}" for (h, w), n in sorted(counts.items()))


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when the server allows it, else staged whole."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _jpeg_frame(data: bytes) -> Grid | None:
    """(height, width) from the start-of-frame segment, or None when `data` ends before it; nothing is decoded."""
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
        elif marker == 0x01 or 0xD0 <= marker <= 0xD8:  # markers without a length
            pos += 2
        elif marker in SOF:                             # length, sample precision, height, width
            if pos + 9 > len(data):
                break
            return int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big")
        elif marker in (0xDA, 0xD9):                    # the scan or the end: no frame header came before it
            break
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    return None


def _jpeg_grid(zf: ZipFile, name: str, where: str) -> Grid:
    """(height, width) the JPEG member `name` states in its frame header. Its start is read, the rest only when
    the header lies further in (after a large thumbnail or profile)."""
    with zf.open(name) as f:
        head = f.read(HEAD)
        if head[:3] != b"\xff\xd8\xff":
            raise ValueError(f"{where} is not a JPEG (starts {head[:4]!r}); this snippet draws the polygons of "
                             "JPEG images, whose size it checks in the JPEG's frame header")
        grid = _jpeg_frame(head) or _jpeg_frame(head + f.read())
    if grid is None or min(grid) < 1:
        raise ValueError(f"{where}: no JPEG start-of-frame segment with an image size found")
    return grid


def _rings(annotation: dict, where: str) -> Shape:
    """The rings of one annotation's `segmentation`, each checked: 3 or more points of finite numbers."""
    seg = annotation.get("segmentation")
    if isinstance(seg, dict):
        raise ValueError(f"{where}: the segmentation is a run-length mask (RLE), not polygons; this snippet "
                         "reads polygon segmentations only")
    if not isinstance(seg, list) or not seg:
        raise ValueError(f"{where}: no polygon in `segmentation` ({str(seg)[:80]}); a box-only annotation is not "
                         "a segmentation and this snippet does not fill boxes")
    out = []
    for ring in seg:
        try:
            a = np.array(ring) if isinstance(ring, list) else np.empty(0, object)
        except ValueError:                              # a ragged list
            a = np.empty(0, object)
        if a.ndim != 1 or a.dtype.kind not in "iuf" or len(a) < 6 or len(a) % 2 or not np.isfinite(a).all():
            raise ValueError(f"{where}: a segmentation ring must be [x0, y0, x1, y1, ...] with 3 or more points "
                             f"of finite numbers, got {str(ring)[:80]}")
        out.append(a.astype(np.float64).reshape(-1, 2))
    return tuple(out)


def _span_of_bbox(annotation: dict, lo: np.ndarray, hi: np.ndarray) -> str:
    """How the annotation's `bbox` [x, y, width, height] relates to the span of its outline, lo..hi in x and y."""
    box = annotation.get("bbox")
    if not (isinstance(box, list) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box)):
        return "no bbox"
    extra = (box[2] - (hi[0] - lo[0]), box[3] - (hi[1] - lo[1]))
    return {(0.0, 0.0): "the span", (1.0, 1.0): "the span + 1"}.get(extra, "neither")


def _bind(data: bytes, where: str, names: list[str], glob: str, categories: list[str] | None,
          ids: str, vertices: str | None) -> tuple[list[Plane], str]:
    """The planes of the members `names`, from the COCO file `data`: each member's `images` entry, the grid it
    states, and the (value, rings) of its annotations of the chosen categories, in file order. With them, what
    the annotations show of their coordinates: what `params.vertices` is chosen from."""
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except ValueError as e:
        raise ValueError(f"{where}: not JSON: {e}") from None
    if not (isinstance(doc, dict) and all(isinstance(doc.get(k), list) and all(isinstance(e, dict) for e in doc[k])
                                          for k in ("images", "annotations", "categories"))):
        raise ValueError(f"{where}: not a COCO file: it needs the lists `images`, `annotations` and `categories`")

    cats: dict[int, str] = {}
    for c in doc["categories"]:
        if not (isinstance(c.get("id"), int) and isinstance(c.get("name"), str)) or c["id"] in cats:
            raise ValueError(f"{where}: a category needs an integer `id` of its own and a `name`, got {str(c)[:120]}")
        cats[c["id"]] = c["name"]
    offers = f"the file's categories (id, name) are {sorted(cats.items())}"
    chosen = set(cats)
    if categories is not None:
        chosen = set()
        for name in categories:
            found = [i for i, n in cats.items() if n == name]
            if len(found) != 1:
                raise ValueError(f"{where}: params.categories names {name!r}, which is the name of {len(found)} "
                                 f"categories; {offers}")
            chosen.add(found[0])

    # each member's entry: the one whose file_name is the member's name, or the end of it from a folder on
    by_name: dict[str, list[int]] = {}
    for i, im in enumerate(doc["images"]):
        if not isinstance(im.get("file_name"), str) or not im["file_name"]:
            raise ValueError(f"{where}: an `images` entry has no `file_name`: {str(im)[:120]}")
        by_name.setdefault(im["file_name"].rpartition("/")[2], []).append(i)
    used: dict[int, str] = {}
    missing: list[str] = []
    for name in names:
        found = [i for i in by_name.get(name.rpartition("/")[2], [])
                 if f"/{name}".endswith(f"/{doc['images'][i]['file_name']}")]
        if len(found) > 1:
            raise ValueError(f"{where}: {len(found)} `images` entries have the file name of the member {name!r} "
                             f"(ids {_listed([doc['images'][i].get('id') for i in found])}); a plane needs "
                             "exactly one")
        if not found:
            missing.append(name)
        elif found[0] in used:
            raise ValueError(f"{where}: the members {used[found[0]]!r} and {name!r} both end in the file name "
                             f"{doc['images'][found[0]]['file_name']!r} of one `images` entry, so the file does "
                             "not tell them apart; narrow params.glob to the folder the file is about")
        else:
            used[found[0]] = name
    if missing:
        raise ValueError(f"{where}: {len(missing)} of the {len(names)} members params.glob {glob!r} matches have "
                         f"no `images` entry (an entry's file_name must be the member's name or the end of it "
                         f"from a folder on): {_listed(missing, 10)}. The file lists {len(doc['images'])} images, "
                         f"file_name e.g. {_listed([im['file_name'] for im in doc['images']], 5)}. An image the "
                         "file does not list is not known to be free of objects and gets no plane here: narrow "
                         "the glob to the images the file lists")

    entries = {name: doc["images"][i] for i, name in used.items()}
    id_count: dict[object, int] = {}
    for im in doc["images"]:
        if _key(im.get("id")):
            id_count[im["id"]] = id_count.get(im["id"], 0) + 1
    wanted = set()
    for name, im in entries.items():
        if not _key(im.get("id")) or id_count[im["id"]] != 1:
            raise ValueError(f"{where}: the `images` entry of {name!r} has the id {im.get('id')!r}, which "
                             f"{'is no id' if not _key(im.get('id')) else 'other entries have too'}; its "
                             "annotations cannot be told")
        if not (_pixels(im.get("height")) and _pixels(im.get("width"))):
            raise ValueError(f"{where}: the `images` entry of {name!r} states height {im.get('height')!r} and "
                             f"width {im.get('width')!r}, not a size in pixels; this snippet places an image's "
                             "polygons by the size its entry states")
        wanted.add(im["id"])
    of_image: dict[object, list[dict]] = {}
    for a in doc["annotations"]:        # annotations of an image_id that no bound entry has are not read
        if _key(a.get("image_id")) and a["image_id"] in wanted:
            of_image.setdefault(a["image_id"], []).append(a)

    planes: list[Plane] = []
    whole, boxes = 0, {"the span": 0, "the span + 1": 0, "neither": 0, "no bbox": 0}
    for name in names:
        im = entries[name]
        grid = (im["height"], im["width"])
        shapes: list[tuple[int, Shape]] = []
        for a in of_image.get(im["id"], []):
            what = f"{where}: annotation {a.get('id')!r} of {im['file_name']!r}"
            category = a.get("category_id")
            if not isinstance(category, int) or category not in cats:
                raise ValueError(f"{what} has category_id {category!r}, which is none of the file's; {offers}")
            if category not in chosen:
                continue
            value = len(shapes) + 1 if ids == "instance" else category
            if not 1 <= value <= 65535:
                raise ValueError(f"{what} needs the id {value} "
                                 f"({'its number in its image' if ids == 'instance' else 'its COCO category id'}), "
                                 "outside 1..65535: 0 is background and the array is uint16")
            shape = _rings(a, what)
            lo, hi = np.min([r.min(axis=0) for r in shape], axis=0), np.max([r.max(axis=0) for r in shape], axis=0)
            named = all((r == np.round(r)).all() for r in shape)    # every coordinate could name a pixel
            if vertices == "pixels" and not named:
                raise ValueError(f"{what} has coordinates that are not whole numbers, so they do not name "
                                 "pixels; params.vertices 'pixels' is for outlines traced through the pixels "
                                 "of a mask, and this file needs 'corners'")
            whole += named
            boxes[_span_of_bbox(a, lo, hi)] += 1
            if hi[0] < 0 or lo[0] > grid[1] or hi[1] < 0 or lo[1] > grid[0]:
                raise ValueError(f"{what} spans x {lo[0]:g}..{hi[0]:g}, y {lo[1]:g}..{hi[1]:g}, wholly outside "
                                 f"the image of {grid[0]}x{grid[1]} (height x width) its entry states; is this "
                                 "the image the polygons were drawn on?")
            shapes.append((value, shape))
        planes.append((name, grid, tuple(shapes)))
    if categories is not None and not any(shapes for _, _, shapes in planes):
        raise ValueError(f"{where}: no annotation of the {len(planes)} images is of params.categories "
                         f"{categories}; {offers}")
    total = sum(len(shapes) for _, _, shapes in planes)
    shows = (f"for the {total} annotations read, every coordinate is a whole number in {whole} of them; `bbox` "
             f"width and height are the outline's x and y span + 1 in {boxes['the span + 1']}, the span itself in "
             f"{boxes['the span']}, neither in {boxes['neither']}, and {boxes['no bbox']} have no bbox")
    return planes, shows


def _fill(shape: Shape, grid: Grid, named: bool) -> tuple[int, int, np.ndarray]:
    """(y0, x0, mask) of one annotation inside its image's grid: mask[j, i] is True when the centre of pixel
    (y0 + j, x0 + i) is inside one of the rings, each closed and filled by the even-odd rule. With corner
    coordinates that centre is (x0 + i + 0.5, y0 + j + 0.5). With coordinates that name pixels (`named`, all whole
    numbers) it is (x0 + i, y0 + j), and the pixels a ring runs through are filled as well. The mask spans the
    rings' bounding box, cut to the grid."""
    if named:       # the same grid in corner coordinates: a named pixel's centre lies half a pixel further on
        shape = tuple(r + 0.5 for r in shape)
    lo = np.floor(np.min([r.min(axis=0) for r in shape], axis=0))
    hi = np.ceil(np.max([r.max(axis=0) for r in shape], axis=0))
    x0, x1 = (int(np.clip(v, 0, grid[1])) for v in (lo[0], hi[0]))
    y0, y1 = (int(np.clip(v, 0, grid[0])) for v in (lo[1], hi[1]))
    ny, nx = max(0, y1 - y0), max(0, x1 - x0)
    mask = np.zeros((ny, nx), bool)
    if not mask.size:
        return y0, x0, mask
    for ring in shape:
        xa, ya = ring[:, 0], ring[:, 1]
        xb, yb = np.roll(xa, -1), np.roll(ya, -1)           # edge k runs from point k to point k + 1
        # an edge crosses the centre line of row r when min(ya, yb) <= r + 0.5 < max(ya, yb)
        first = np.clip(np.ceil(np.minimum(ya, yb) - 0.5), y0, y1).astype(np.int64)
        count = np.clip(np.ceil(np.maximum(ya, yb) - 0.5), y0, y1).astype(np.int64) - first
        edge = np.repeat(np.arange(len(count)), count)      # one entry per (edge, row it crosses)
        row = first[edge] + np.arange(len(edge)) - np.repeat(np.cumsum(count) - count, count)
        x = xa[edge] + (row + 0.5 - ya[edge]) * (xb[edge] - xa[edge]) / (yb[edge] - ya[edge])
        # the crossing changes inside/outside from the first pixel whose centre is at or right of it
        column = np.clip(np.ceil(x - 0.5), x0, x1).astype(np.int64) - x0
        flips = np.bincount((row - y0) * (nx + 1) + column, minlength=ny * (nx + 1)).reshape(ny, nx + 1)
        mask |= (np.cumsum(flips[:, :nx], axis=1) & 1).astype(bool)
        if named:   # the pixels on the outline: the whole-number points of every edge, its end left to the next edge
            ax, ay = np.floor(xa).astype(np.int64), np.floor(ya).astype(np.int64)
            dx, dy = np.floor(xb).astype(np.int64) - ax, np.floor(yb).astype(np.int64) - ay
            count = np.maximum(np.gcd(dx, dy), 1)           # an edge of no length is its one point
            edge = np.repeat(np.arange(len(count)), count)
            step = np.arange(len(edge)) - np.repeat(np.cumsum(count) - count, count)
            px, py = ax[edge] + step * (dx // count)[edge], ay[edge] + step * (dy // count)[edge]
            keep = (px >= x0) & (px < x1) & (py >= y0) & (py < y1)
            mask[py[keep] - y0, px[keep] - x0] = True
    return y0, x0, mask


def _paint(shapes: tuple[tuple[int, Shape], ...], grid: Grid, canvas: Grid, named: bool) -> np.ndarray:
    """One image's annotations on a canvas of zeros, the image's grid in its centre. The annotations covering
    more pixels are painted first, so where two overlap the smaller is on top (the later in the file among
    equals). 0 is background and the canvas around the image."""
    plane = np.zeros(canvas, np.uint16)
    top, left = (canvas[0] - grid[0]) // 2, (canvas[1] - grid[1]) // 2
    image = plane[top:top + grid[0], left:left + grid[1]]       # a view: the image's own grid
    masks = []
    for value, shape in shapes:
        y0, x0, mask = _fill(shape, grid, named)
        masks.append((int(mask.sum()), value, y0, x0, np.packbits(mask, axis=1), mask.shape[1]))
    for _, value, y0, x0, packed, nx in sorted(masks, key=lambda m: -m[0]):
        mask = np.unpackbits(packed, axis=1, count=nx).view(bool)
        image[y0:y0 + mask.shape[0], x0:x0 + nx][mask] = value
    return plane


class _Planes:
    """One image per z plane, uint16 ids on the canvas."""
    access = "plane"            # a y/x region costs the drawing of its whole image
    voxel_size_nm = None        # a COCO file states no pixel size, and a JPEG's density is a print size

    def __init__(self, zf: ZipFile, url: str, planes: list[Plane], canvas: Grid, where: str, named: bool):
        self._zf, self._url, self._planes, self._canvas, self._where = zf, url, planes, canvas, where
        self._named = named                     # the coordinates name pixels (params.vertices 'pixels')
        self._checked: set[int] = set()         # the planes whose JPEG header was compared with the entry
        self._last: tuple[int, np.ndarray] | None = None
        self.axes = "zyx"
        self.shape = (len(planes), *canvas)
        self.dtype = np.dtype(np.uint16)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._planes))[z])[inner]      # IndexError when out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(len(self._planes))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, bool)[inner].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            name, grid, shapes = self._planes[k]
            if k not in self._checked:
                got = _jpeg_grid(self._zf, name, f"{self._url}::{name}")
                if got != grid:
                    raise ValueError(f"{self._url}::{name} is {got[0]}x{got[1]} (height x width) by its JPEG "
                                     f"header, but its entry in {self._where} states {grid[0]}x{grid[1]}: the "
                                     "polygons are not in this image's pixels, and would not lie where the "
                                     "image lies on the canvas")
                self._checked.add(k)
            self._last = (k, _paint(shapes, grid, self._canvas, self._named))
        return self._last[1]


def _jpeg_folders(members: list[str]) -> str:
    """The zip's folders that hold JPEG members, with their number: what `params.glob` is chosen from."""
    folders: dict[str, int] = {}
    for n in members:
        if n.lower().endswith(JPEG_NAMES):
            folder = n.rpartition("/")[0]
            folders[folder] = folders.get(folder, 0) + 1
    if not folders:
        return f"the zip has no .jpg or .jpeg member; its members: {_listed(members)}"
    return ("the zip's folders with JPEG members (folder: number of them) are "
            + _listed([f"{f + '/' if f else '(top level)'}: {n}" for f, n in sorted(folders.items())]))


def open_array(src: Source, io: IO) -> Array:
    glob, canvas, annotations = src.params.get("glob"), src.params.get("canvas"), src.params.get("annotations")
    categories, ids = src.params.get("categories"), src.params.get("ids", "instance")
    vertices = src.params.get("vertices")
    if ids not in IDS:
        raise ValueError(f"params.ids must be one of {IDS}, got {ids!r}")
    if vertices is not None and vertices not in VERTICES:
        raise ValueError(f"params.vertices must be one of {VERTICES}, got {vertices!r}")
    if categories is not None and not (isinstance(categories, list) and categories
                                       and len(set(map(str, categories))) == len(categories)
                                       and all(isinstance(n, str) and n for n in categories)):
        raise ValueError(f"params.categories must be a list of distinct COCO category names, got {categories!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(map(_pixels, canvas))):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    member = src.urls[0].rpartition("::")[2] if len(src.urls) == 1 and "::" in src.urls[0] else ""
    if len(src.urls) != 1 or any(ch in member for ch in "*?["):
        raise ValueError(f"the urls must be one url, the zip that holds the images and the COCO file, got "
                         f"{list(src.urls)}; the pattern for the images inside it goes in params.glob and the "
                         "COCO file's member name in params.annotations")
    url = src.urls[0]
    zf = _open_zip(url, io)
    members = [n for n in zf.namelist() if not n.endswith("/")]

    problems = []
    names = sorted(n for n in members if fnmatchcase(n, glob)) if isinstance(glob, str) and glob else []
    if not names:
        problems.append(f"params.glob must be a pattern over the member names of {url} that matches the images "
                        f"(fnmatch, `*` also crosses `/`), e.g. 'images/*.jpg'; got {glob!r}, which matches "
                        f"nothing; {_jpeg_folders(members)}")
    if not isinstance(annotations, str) or annotations not in members:
        jsons = sorted(n for n in members if n.lower().endswith(".json"))
        problems.append(f"params.annotations must be the member name of the COCO file in {url}; got "
                        f"{annotations!r}, which is no member; its .json members are {_listed(jsons)}"
                        if jsons else
                        f"params.annotations must be the member name of the COCO file in {url}, got "
                        f"{annotations!r}; the zip has no .json member, so this snippet cannot read it")
    elif annotations in names:
        problems.append(f"params.glob {glob!r} matches the COCO file {annotations!r} itself; it must match the "
                        "images only")
    if problems:
        raise ValueError("; ".join(problems))

    where = f"{url}::{annotations}"
    planes, shows = _bind(zf.read(annotations), where, names, glob, categories, ids, vertices)   # CRC-checked
    counts: dict[Grid, int] = {}
    for _, grid, _ in planes:
        counts[grid] = counts.get(grid, 0) + 1
    need = [max(h for h, _ in counts), max(w for _, w in counts)]
    if vertices is None:
        problems.append(f"params.vertices must say what a polygon coordinate of {where} is, one of {VERTICES}: "
                        "'corners' for positions on the image, which spans 0..width and 0..height, a whole "
                        "number lying between pixels (COCO's own reading; a pixel is filled when its centre is "
                        "inside the outline), or 'pixels' for pixel indices, the outline running through the "
                        "centres of the boundary pixels of a mask (as OpenCV's findContours traces one; the "
                        f"pixels on the outline are filled too). What the file shows: {shows}. Whole numbers "
                        "with boxes of span + 1 say 'pixels'; fractions, or boxes of the span itself, say "
                        "'corners'")
    if canvas is None or canvas[0] < need[0] or canvas[1] < need[1]:
        problems.append(f"params.canvas must be [height, width] of every plane and hold the largest image, got "
                        f"{canvas!r}; the `images` entries of {where} state for the {len(planes)} images "
                        f"params.glob {glob!r} matches (height x width: number of images) {_sizes(counts)}, so "
                        f"the smallest canvas is {need}. Nothing is cropped; give the raw array the same canvas")
    if problems:
        raise ValueError("; ".join(problems))
    return _Planes(zf, url, planes, (canvas[0], canvas[1]), where, vertices == "pixels")
