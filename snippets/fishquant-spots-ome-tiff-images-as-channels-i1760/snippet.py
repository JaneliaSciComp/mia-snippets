"""One OME-TIFF z-stack whose channels are spread over several OME Images, and the FISH-QUANT spot table that
was detected on it.

Stack form (one url): the OME Images of the file that `images` names, by default all of them, joined along c in
that order: Image 0 (SizeC 3) and Image 1 (SizeC 1) are czyx with four channels. The axes are c, z, y, x, c and z
where there is more than one; there is never a t axis, and a file with SizeT above 1 is refused. Images are joined
only where they state the same SizeZ, SizeY, SizeX, pixel type and physical pixel size, and the same stage
position for every plane both give one for. Which page holds plane (c, z) is read from the OME-XML (TiffData,
DimensionOrder); a read takes of a page only the rows under its box.

Label form (two urls, the table and the stack, in any order, told apart by their first bytes): the spots of a
FISH-QUANT summary table ("FISH-QUANT" on line 1, a preamble, "SPOTS", then a header line starting File, Cell,
Pos_Y, Pos_X, Pos_Z) whose File column is `file`, each marked in one voxel of the stack's z, y, x grid with its
1-based number among the rows of that File. `position` says which of the table's two positions is marked: the
detected voxel (Z_det, Y_det, X_det, counted from 1) or the fitted centre (Pos_Z, Pos_Y, Pos_X in nm over the
table's own Pix-Z and Pix-XY)."""
from __future__ import annotations

import math
import operator
import threading
from collections import Counter
from xml.etree import ElementTree

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "fishquant-spots-ome-tiff-images-as-channels-i1760"
ORDERS = ("XYZCT", "XYZTC", "XYCZT", "XYCTZ", "XYTZC", "XYTCZ")       # what OME's DimensionOrder may be
TYPES = {"int8": "int8", "int16": "int16", "int32": "int32", "uint8": "uint8", "uint16": "uint16",
         "uint32": "uint32", "float": "float32", "double": "float64"}     # OME Pixels Type -> numpy
NM = {"pm": 1e-3, "Å": 0.1, "nm": 1.0, "µm": 1e3, "μm": 1e3, "um": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9}
JPEG = (6, 7, 33007, 34892)     # compressions whose segments need the page's tables: such a page is decoded whole
POSITIONS = ("detected", "fit")
NEEDED = ("File", "Pos_Y", "Pos_X", "Pos_Z", "Y_det", "X_det", "Z_det")
TABLE_MAX = 64 << 20            # bytes; a spot table is text of a few hundred kB


def _local(tag: str) -> str:
    """An element's name without its XML namespace."""
    return tag.rsplit("}", 1)[-1]


def _children(element: ElementTree.Element, name: str) -> list[ElementTree.Element]:
    return [child for child in element if _local(child.tag) == name]


def _span(key: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The indices lo..hi-1 that `key` needs of an axis of n, and `key` as an index into those."""
    if isinstance(key, slice):
        idx = range(n)[key]
        if not len(idx):
            return 0, 0, slice(0, 0)
        lo, hi = min(idx[0], idx[-1]), max(idx[0], idx[-1]) + 1
        stop = idx.stop - lo
        return lo, hi, slice(idx.start - lo, stop if stop >= 0 else None, idx.step)
    i = operator.index(key)
    i += n if i < 0 else 0
    if not 0 <= i < n:
        raise IndexError(f"index {key} out of range for an axis of {n}")
    return i, i + 1, 0


def _describe(i: int, image: ElementTree.Element) -> str:
    """One line on an OME Image, for an error that lists what the file holds."""
    pixels = _children(image, "Pixels")
    a = pixels[0].attrib if pixels else {}
    sizes = " ".join(f"{letter}={a.get('Size' + letter, '?')}" for letter in "TCZYX")
    names = [c.attrib.get("Name", "(unnamed)") for c in _children(pixels[0], "Channel")] if pixels else []
    return (f"{i}: {image.attrib.get('Name') or image.attrib.get('ID') or '(unnamed)'!r} {sizes} "
            f"{a.get('Type', '?')}, channels {names}")


def _number(text: str | None) -> float | None:
    try:
        value = float(text) if text is not None else math.nan
    except ValueError:
        return None
    return value if math.isfinite(value) else None


class _Image:
    """What the OME-XML states of one Image: sizes, type, the page of each plane, pixel sizes, stage positions."""

    def __init__(self, url: str, root: ElementTree.Element, index: int, image: ElementTree.Element):
        self.what = what = f"OME Image {_describe(index, image)}"
        pixels = _children(image, "Pixels")
        if len(pixels) != 1:
            raise ValueError(f"{url}: {what} has {len(pixels)} Pixels elements, not one")
        a = pixels[0].attrib
        try:
            self.sizes = sizes = {letter: int(a["Size" + letter]) for letter in "TCZYX"}
        except (KeyError, ValueError) as e:
            raise ValueError(f"{url}: {what}: the Pixels element does not give SizeT, SizeC, SizeZ, SizeY and "
                             f"SizeX as whole numbers ({type(e).__name__}: {e})") from None
        order = a.get("DimensionOrder")
        if order not in ORDERS or min(sizes.values()) < 1:
            raise ValueError(f"{url}: {what}: DimensionOrder {order!r} and sizes {sizes} are not what OME allows "
                             f"(one of {', '.join(ORDERS)}; every size at least 1)")
        if sizes["T"] != 1:
            raise ValueError(f"{url}: {what} is a time series (SizeT {sizes['T']}). {NAME} presents stacks "
                             "without time and no t axis; a time series is another reader's")
        if a.get("Type") not in TYPES:
            raise ValueError(f"{url}: {what}: this reader does not read pixels of OME Type {a.get('Type')!r} "
                             f"(it reads {', '.join(TYPES)})")
        channels = _children(pixels[0], "Channel")
        samples = [c.attrib.get("SamplesPerPixel", "1") for c in channels]
        if any(s != "1" for s in samples):
            raise ValueError(f"{url}: {what}: its channels have SamplesPerPixel {samples}: several channels lie in "
                             "one page (RGB), and this reader reads pages of one sample per pixel")
        self.dtype = np.dtype(TYPES[a["Type"]])
        self.names = [c.attrib.get("Name") for c in channels]
        self.ifd = self._planes(url, root, pixels[0], order)             # (C, Z) -> page, -1 where none
        self.physical = {axis: (a.get(f"PhysicalSize{axis}"), a.get(f"PhysicalSize{axis}Unit", "µm"))
                         for axis in "XYZ"}
        self.positions: dict[int, dict[str, tuple[float, str]]] = {}     # TheZ -> axis -> (position, unit)
        for plane in _children(pixels[0], "Plane"):
            p = plane.attrib
            if p.get("TheC", "0") != "0" or p.get("TheT", "0") != "0" or not p.get("TheZ", "0").isdigit():
                continue
            at = {axis: (value, p.get(f"Position{axis}Unit", "reference frame")) for axis in "XYZ"
                  if (value := _number(p.get(f"Position{axis}"))) is not None}
            self.positions[int(p.get("TheZ", "0"))] = at

    def _planes(self, url: str, root: ElementTree.Element, pixels: ElementTree.Element, order: str) -> np.ndarray:
        """Which page (IFD of the file's main chain) holds plane (c, z), from the TiffData elements. A block starts
        at its First indices on page `IFD` and its planes follow in DimensionOrder, whose third letter runs
        fastest; PlaneCount is 1 when only IFD is given and all the planes that follow when neither is."""
        slow_first = order[:1:-1]                                # XYTZC -> "CZT": the slowest index first
        shape = tuple(self.sizes[letter] for letter in slow_first)
        total = int(np.prod(shape))
        ifd = np.full(total, -1, np.int64)
        blocks = _children(pixels, "TiffData")
        if not blocks:
            raise ValueError(f"{url}: {self.what} has no TiffData element: the OME-XML does not say that its "
                             "planes are pages of this file")
        own = url.rsplit("::", 1)[-1].rsplit("/", 1)[-1].lower()
        for block in blocks:
            b = block.attrib
            for uuid in _children(block, "UUID")[:1]:
                name = uuid.attrib.get("FileName", "")
                here = (uuid.text or "").strip() == root.attrib.get("UUID") or name.rsplit("/", 1)[-1].lower() == own
                if not here:
                    raise ValueError(f"{url}: {self.what} has planes in another file ({name!r}): a multi-file "
                                     "OME-TIFF, which this reader of one file does not join")
            try:
                first = [int(b.get("First" + letter, 0)) for letter in slow_first]
                page = int(b.get("IFD", 0))
                count = int(b["PlaneCount"]) if "PlaneCount" in b else 1 if "IFD" in b else None
            except ValueError:
                raise ValueError(f"{url}: {self.what}: a TiffData element has attributes that are not whole "
                                 f"numbers: {dict(b)}") from None
            if page < 0 or any(not 0 <= i < n for i, n in zip(first, shape)):
                continue        # a block for planes the Pixels element does not have
            start = int(np.ravel_multi_index(first, shape))
            count = total - start if count is None else min(count, total - start)
            ifd[start:start + count] = np.arange(page, page + count)
        return np.moveaxis(ifd.reshape(shape), [slow_first.index(letter) for letter in "CZ"], [0, 1])[..., 0]

    def voxel_size(self) -> dict[str, float]:
        """nm per axis. x and y from PhysicalSizeX/Y; z from PhysicalSizeZ, or, where the file gives none, from
        the stage's PositionZ of the planes when they are evenly spaced."""
        out: dict[str, float] = {}
        for axis in "ZYX":
            text, unit = self.physical[axis]
            size = _number(text)
            if size is not None and size > 0 and unit in NM:
                out[axis.lower()] = size * NM[unit]
        if "z" not in out and self.sizes["Z"] > 1:
            at = [self.positions.get(z, {}).get("Z") for z in range(self.sizes["Z"])]
            if all(p is not None for p in at) and len({p[1] for p in at}) == 1 and at[0][1] in NM:
                steps = np.diff([p[0] for p in at])
                step = float(np.median(steps))
                if step != 0 and float(np.abs(steps - step).max()) <= 0.01 * abs(step):
                    out["z"] = round(abs(step) * NM[at[0][1]], 6)
        return out


class _Stack:
    def __init__(self, tif: tifffile.TiffFile, access: str | None, url: str, images: list[int] | None):
        self.tif, self._url = tif, url
        self._lock = threading.Lock()       # one plane at a time: looking a page up moves the file's position
        root = self._ome()
        elements = _children(root, "Image")
        listed = "; ".join(_describe(i, im) for i, im in enumerate(elements))
        if not elements:
            other = _children(root, "BinaryOnly")
            where = (f": it is a BinaryOnly file whose metadata is in {other[0].attrib.get('MetadataFile')!r}, "
                     "which this reader does not take") if other else ""
            raise ValueError(f"{url}: the OME-XML holds no Image{where}")
        if images is None:
            images = list(range(len(elements)))
        elif (not isinstance(images, list) or not images or len(set(images)) != len(images)
              or any(isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < len(elements) for i in images)):
            raise ValueError(f"{url}: params.images {images!r} must be a list of different 0-based indices of the "
                             f"file's OME Images (0..{len(elements) - 1}), in the order their channels are to "
                             f"follow each other. The file holds: {listed}")
        chosen = [_Image(url, root, i, elements[i]) for i in images]
        head = chosen[0]
        for other in chosen[1:]:
            self._same_grid(head, other, listed)
        self.dtype = head.dtype
        self._height, self._width = head.sizes["Y"], head.sizes["X"]
        self._ifd = np.concatenate([image.ifd for image in chosen])                  # (c, z) -> page
        self._of = [f"{image.what}, channel {c}" for image in chosen for c in range(image.sizes["C"])]
        self.channel_names = [name for image in chosen for name in image.names]
        sizes = {"c": self._ifd.shape[0], "z": self._ifd.shape[1], "y": self._height, "x": self._width}
        self.axes = "".join(axis for axis in "czyx" if axis in "yx" or sizes[axis] > 1)
        self.shape = tuple(sizes[axis] for axis in self.axes)
        self.voxel_size_nm = {k: v for k, v in head.voxel_size().items() if k in self.axes} or None
        self.access = access or self._cost()

    def __del__(self) -> None:      # the harness never closes arrays; a staged file's handle goes with the array
        if hasattr(self, "tif"):
            self.tif.close()

    def _ome(self) -> ElementTree.Element:
        """The root of the OME-XML in the first page's ImageDescription."""
        text = self.tif.pages[0].description or ""
        try:
            root = ElementTree.fromstring(text)
        except ElementTree.ParseError as e:
            root, why = None, f"it is not XML ({e})"
        else:
            why = f"its root element is {_local(root.tag)!r}"
        if root is None or _local(root.tag) != "OME":
            start = " ".join(text[:120].split())
            raise ValueError(f"{self._url}: not an OME-TIFF: the first page's ImageDescription is not OME-XML "
                             f"({why}; it starts {start!r}). {NAME} takes the page of every plane from OME-XML "
                             "and reads no other TIFF")
        return root

    def _same_grid(self, head: _Image, other: _Image, listed: str) -> None:
        """Refuse to put two Images side by side as channels unless the file says they are one grid."""
        why = []
        for letter in "ZYX":
            if head.sizes[letter] != other.sizes[letter]:
                why.append(f"Size{letter} {head.sizes[letter]} against {other.sizes[letter]}")
            if head.physical[letter] != other.physical[letter] and (head.physical[letter][0] is not None
                                                                    or other.physical[letter][0] is not None):
                why.append(f"PhysicalSize{letter} {head.physical[letter]} against {other.physical[letter]}")
        if head.dtype != other.dtype:
            why.append(f"type {head.dtype.name} against {other.dtype.name}")
        for z in sorted(set(head.positions) & set(other.positions)):
            a, b = head.positions[z], other.positions[z]
            for axis in sorted(set(a) & set(b)):
                if a[axis][1] != b[axis][1] or abs(a[axis][0] - b[axis][0]) > 1e-9 * max(1.0, abs(a[axis][0])):
                    why.append(f"plane z={z} at stage Position{axis} {a[axis][0]} {a[axis][1]} against "
                               f"{b[axis][0]} {b[axis][1]}")
                    break
            if len(why) > 6:
                break
        if why:
            raise ValueError(f"{self._url}: {head.what} and {other.what} are not stated to be one grid "
                             f"({'; '.join(why[:6])}), so they are not joined as channels. Set params.images to "
                             f"the Images of one grid, e.g. [0], and bind the others as raws of their own. The "
                             f"file holds: {listed}")

    def _direct(self, page: tifffile.TiffPage) -> bool:
        """Whether a page's strips are the rows as stored, so that rows are read by range without decoding."""
        return page.compression == 1 and not page.is_tiled and page.fillorder == 1 and page.predictor == 1

    def _cost(self) -> str:
        page = self.tif.pages[0]
        if not isinstance(page, tifffile.TiffPage):
            return "plane"
        if self._direct(page) or page.is_tiled:
            return "chunk"
        if page.compression in JPEG or int(page.rowsperstrip) >= page.imagelength:
            return "plane"
        return "chunk"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        outer = tuple(region.get(axis, slice(None)) if axis in self.axes else 0 for axis in "cz")
        where = np.arange(self._ifd.size).reshape(self._ifd.shape)[outer]      # the planes asked for, by position
        y0, y1, ykey = _span(region.get("y", slice(None)), self._height)
        x0, x1, xkey = _span(region.get("x", slice(None)), self._width)
        inner = np.empty((y1 - y0, x1 - x0), self.dtype)[ykey, xkey].shape
        out = np.empty((int(np.size(where)),) + inner, self.dtype)
        for i, plane in enumerate(np.ravel(where)):
            out[i] = self._box(int(plane), y0, y1, x0, x1)[ykey, xkey]
        return out.reshape(np.shape(where) + inner)

    def _box(self, plane: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1-1 and columns x0..x1-1 of one plane, from the strips or tiles that hold them."""
        c, z = (int(i) for i in np.unravel_index(plane, self._ifd.shape))
        index = int(self._ifd[c, z])
        at = f"{self._url}: plane c={c} z={z} ({self._of[c]})"
        if index < 0:
            raise ValueError(f"{at}: no TiffData element names a page for it")
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        with self._lock:
            try:
                page = self.tif.pages[index]
            except IndexError:
                raise ValueError(f"{at} is page {index} by the OME-XML, and the file has no such page (it has "
                                 f"{len(self.tif.pages)})") from None
            height, width = self._height, self._width
            if not isinstance(page, tifffile.TiffPage) or page.samplesperpixel != 1 or page.imagedepth != 1 \
                    or (page.imagelength, page.imagewidth) != (height, width) or page.dtype != self.dtype:
                has = (f"{page.imagelength}x{page.imagewidth} {page.dtype}, {page.samplesperpixel} sample(s) per "
                       f"pixel" if isinstance(page, tifffile.TiffPage) else type(page).__name__)
                raise ValueError(f"{at}: page {index} is {has}, not the {height}x{width} {self.dtype.name} of one "
                                 f"sample per pixel that the OME-XML states")
            if not out.size:
                return out
            if page.compression in JPEG:
                return np.asarray(page.asarray())[y0:y1, x0:x1]
            direct = self._direct(page)
            if page.is_tiled:
                across = -(-width // page.tilewidth)
                rows = int(page.tilelength)
                segments = [row * across + col for row in range(y0 // rows, (y1 - 1) // rows + 1)
                            for col in range(x0 // page.tilewidth, (x1 - 1) // page.tilewidth + 1)]
            else:
                rows = min(int(page.rowsperstrip), height)
                segments = list(range(y0 // rows, (y1 - 1) // rows + 1))
            offsets, counts = page.dataoffsets, page.databytecounts
            if len(offsets) != len(counts) or segments[-1] >= len(offsets):
                raise ValueError(f"{at}: page {index} lists {len(offsets)} strip or tile offsets and {len(counts)} "
                                 f"byte counts, and the box needs number {segments[-1]}")
            fh = self.tif.filehandle
            stored = self.dtype.newbyteorder(self.tif.byteorder)
            for i in segments:
                if direct:      # an uncompressed strip: only the rows of it that the box covers are read
                    top = i * rows
                    a0, a1 = max(top, y0), min(top + rows, height, y1)
                    if not (offsets[i] and counts[i]):
                        continue                    # a strip without bytes is one that was never written: zeros
                    line = width * stored.itemsize
                    if counts[i] < (min(top + rows, height) - top) * line:
                        raise ValueError(f"{at}: page {index}, strip {i} holds {counts[i]} bytes, fewer than its "
                                         f"{min(top + rows, height) - top} rows of {line} bytes")
                    fh.seek(offsets[i] + (a0 - top) * line)
                    data = fh.read((a1 - a0) * line)
                    if len(data) != (a1 - a0) * line:
                        raise OSError(f"{at}: page {index}, strip {i}: {len(data)} of {(a1 - a0) * line} bytes read")
                    out[a0 - y0:a1 - y0] = np.frombuffer(data, stored).reshape(a1 - a0, width)[:, x0:x1]
                    continue
                data = None
                if offsets[i] and counts[i]:
                    fh.seek(offsets[i])
                    data = fh.read(counts[i])
                    if len(data) != counts[i]:
                        raise OSError(f"{at}: page {index}, segment {i}: {len(data)} of {counts[i]} bytes read")
                segment, (_, _, top, left, _), _ = page.decode(data, i)
                if segment is None:
                    continue
                part = np.asarray(segment)[0, :height - top, :width - left, 0]     # (depth, rows, columns, samples)
                a0, a1 = max(top, y0), min(top + part.shape[0], y1)
                b0, b1 = max(left, x0), min(left + part.shape[1], x1)
                if a0 < a1 and b0 < b1:
                    out[a0 - y0:a1 - y0, b0 - x0:b1 - x0] = part[a0 - top:a1 - top, b0 - left:b1 - left]
        return out


class _Spots:
    """Points on a grid: 0 where there is none and a spot's id in its voxel. Built at open; a read costs no bytes."""
    access: str = "chunk"

    def __init__(self, at: np.ndarray, ids: np.ndarray, axes: str, shape: tuple[int, ...],
                 voxel_size_nm: dict[str, float] | None) -> None:
        self.axes, self.shape = axes, shape
        self.dtype = np.dtype(np.uint16 if len(ids) < 65536 else np.uint32)
        self.voxel_size_nm = voxel_size_nm          # the grid's, as the stack's OME-XML states it
        order = np.argsort(-ids, kind="stable")     # written highest id first: where two share a voxel the lower stays
        self._at, self._ids = at[order], ids[order].astype(self.dtype)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        spans = [_span(region.get(axis, slice(None)), n) for axis, n in zip(self.axes, self.shape)]
        lo = np.array([s[0] for s in spans])
        hi = np.array([s[1] for s in spans])
        out = np.zeros(tuple(int(n) for n in hi - lo), self.dtype)
        if out.size and len(self._ids):
            inside = np.all((self._at >= lo) & (self._at < hi), axis=1)
            out[tuple((self._at[inside] - lo).T)] = self._ids[inside]
        return out[tuple(s[2] for s in spans)]


def _fields(line: str) -> list[str]:
    """The tab-separated fields of a line without the empty ones that pad its end."""
    fields = [f.strip() for f in line.rstrip("\r").split("\t")]
    while fields and not fields[-1]:
        fields.pop()
    return fields


def _table(url: str, data: bytes) -> tuple[dict[str, float], list[str], list[tuple[int, list[str]]]]:
    """A FISH-QUANT summary table as (the preamble's parameters, the header's names, the rows with their line
    numbers)."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    lines = [_fields(line) for line in text.split("\n")]
    if not lines or lines[0][:1] != ["FISH-QUANT"]:
        start = " ".join(text[:80].split())
        raise ValueError(f"{url}: not a FISH-QUANT results file: its first line is not 'FISH-QUANT' (it starts "
                         f"{start!r})")
    params: dict[str, float] = {}
    header = None
    for n, fields in enumerate(lines):
        if "Pix-XY" in fields and n + 1 < len(lines) and len(lines[n + 1]) >= len(fields):
            params = {name: value for name, text_ in zip(fields, lines[n + 1])
                      if (value := _number(text_)) is not None}
        if {"Pos_Y", "Pos_X", "Pos_Z"} <= set(fields):
            header = n
            break
    if header is None:
        raise ValueError(f"{url}: a FISH-QUANT file without a line of column names (Pos_Y, Pos_X, Pos_Z ...) "
                         f"in its {len(lines)} lines")
    names = lines[header]
    missing = [name for name in NEEDED if name not in names]
    if missing or len(set(names)) != len(names):
        hint = (" Without a File column this is the result file of one image (cells between CELL_START and "
                "SPOTS_END), which this reader of a summary of many files does not take.") if "File" in missing else ""
        raise ValueError(f"{url}: the header on line {header + 1} lacks the columns {missing} or repeats a name; "
                         f"it has {names}.{hint}")
    for key in ("Pix-XY", "Pix-Z"):
        if not params.get(key, 0) > 0:
            raise ValueError(f"{url}: the preamble before line {header + 1} gives no positive {key} (a line "
                             f"'Pix-XY Pix-Z ...' and its values on the next); found {params}")
    rows = []
    for n in range(header + 1, len(lines)):
        if not lines[n]:
            continue
        if len(lines[n]) != len(names):
            raise ValueError(f"{url}: line {n + 1} has {len(lines[n])} fields where the header on line "
                             f"{header + 1} names {len(names)} columns: {lines[n][:6]}")
        rows.append((n + 1, lines[n]))
    return params, names, rows


def _open_spots(url: str, data: bytes, stack: _Stack, file: object, position: object) -> _Spots:
    params, names, rows = _table(url, data)
    col = {name: i for i, name in enumerate(names)}
    files = Counter(row[col["File"]] for _, row in rows)
    offered = ", ".join(f"{name!r} ({n} rows)" for name, n in sorted(files.items()))
    if file is None and len(files) == 1:
        file = next(iter(files))
    if file not in files:
        said = "is missing" if file is None else f"{file!r} is not a value of the table's File column"
        raise ValueError(f"{url}: params.file {said}. One table lists "
                         f"the spots of several stacks; set params.file to the one this stack is (a File value "
                         f"need not be the name of a file of the deposit). The column holds: {offered or 'no rows'}")
    if position is None:
        position = "detected"
    if position not in POSITIONS:
        raise ValueError(f"{url}: params.position {position!r} is not one of {list(POSITIONS)}: 'detected' marks "
                         "the voxel Z_det, Y_det, X_det (counted from 1), 'fit' the voxel nearest to Pos_Z, Pos_Y, "
                         f"Pos_X (nm) over the table's Pix-Z {params['Pix-Z']:g} and Pix-XY {params['Pix-XY']:g}")

    def column(name: str) -> np.ndarray:
        values = np.array([v if (v := _number(row[col[name]])) is not None else math.nan for _, row in rows])
        if np.isnan(values).any():
            n, row = rows[int(np.flatnonzero(np.isnan(values))[0])]
            raise ValueError(f"{url}: line {n}: column {name} is {row[col[name]]!r}, not a number")
        return values

    # every row of the table, whatever its File: the two positions must be what this reader takes them for
    det = np.stack([column(name) for name in ("Z_det", "Y_det", "X_det")], axis=1)
    pix = np.array([params["Pix-Z"], params["Pix-XY"], params["Pix-XY"]])
    fit = np.stack([column(name) for name in ("Pos_Z", "Pos_Y", "Pos_X")], axis=1) / pix
    if len(rows):
        if (det != np.round(det)).any() or det.min() < 1:
            raise ValueError(f"{url}: Z_det, Y_det, X_det are not all whole numbers from 1 (the smallest is "
                             f"{det.min():g}): this reader takes them for voxel indices counted from 1")
        off = np.median(fit - (det - 1), axis=0)
        if np.abs(off).max() > 0.5:
            raise ValueError(f"{url}: Pos_Z, Pos_Y, Pos_X over Pix-Z {pix[0]:g} and Pix-XY {pix[1]:g} do not lie "
                             f"on Z_det, Y_det, X_det minus 1: the median difference over {len(rows)} rows is "
                             f"{off[0]:.2f}, {off[1]:.2f}, {off[2]:.2f} voxels (z, y, x). This reader takes Pos_* "
                             "for nm from the centre of the first voxel and *_det for indices from 1, and places "
                             "neither where the table says otherwise")
    keep = np.array([row[col["File"]] == file for _, row in rows], bool)
    numbers = [n for (n, _), k in zip(rows, keep) if k]
    if "TH_fit" in col:
        bad = [n for (n, row), k in zip(rows, keep) if k and _number(row[col["TH_fit"]]) != 1]
        if bad:
            raise ValueError(f"{url}: {len(bad)} of the {len(numbers)} rows of {file!r} have TH_fit other than 1 "
                             f"(first on line {bad[0]}): spots that FISH-QUANT's thresholds rejected, which this "
                             "reader does not mark as spots")
    grid = {axis: n for axis, n in zip(stack.axes, stack.shape) if axis != "c"}
    size = np.array([grid.get(axis, 1) for axis in "zyx"])
    said = f"the stack's grid z, y, x {size.tolist()} ({stack._url})"
    for what, index in (("Z_det, Y_det, X_det minus 1", det[keep] - 1), ("Pos_Z, Pos_Y, Pos_X over Pix-Z and Pix-XY, "
                                                                        "to the nearest voxel", np.floor(fit[keep] + 0.5))):
        if what.startswith("Pos") and position != "fit":
            continue
        out = np.flatnonzero(((index < 0) | (index >= size)).any(axis=1))
        if len(out):
            i = int(out[0])
            raise ValueError(f"{url}: {len(out)} of the {len(numbers)} rows of {file!r} lie outside {said} by "
                             f"{what}; the first is line {numbers[i]} at z, y, x {index[i].astype(int).tolist()}. "
                             f"Is this the stack that File value stands for? The column holds: {offered}")
    index = (np.floor(fit[keep] + 0.5) if position == "fit" else det[keep] - 1).astype(np.int64)
    axes = "".join(axis for axis in stack.axes if axis != "c")
    at = index[:, ["zyx".index(axis) for axis in axes]]
    return _Spots(at, np.arange(1, len(at) + 1, dtype=np.int64), axes, tuple(grid[axis] for axis in axes),
                  stack.voxel_size_nm)


def _open_stack(url: str, io: IO, images: list[int] | None) -> _Stack:
    try:
        tif, access = tifffile.TiffFile(io.open(url)), None
    except NeedsFetch:      # a deflated zip member, or a server without Range: the file cannot be read in part
        tif, access = tifffile.TiffFile(io.fetch(url)), "file"
    return _Stack(tif, access, url, images)


def _is_tiff(url: str, io: IO) -> bool:
    try:
        with io.open(url) as fh:
            magic = fh.read(4)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            magic = fh.read(4)
    return magic in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")


def _whole(url: str, io: IO) -> bytes:
    try:
        with io.open(url) as fh:
            data = fh.read(TABLE_MAX + 1)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            data = fh.read(TABLE_MAX + 1)
    if len(data) > TABLE_MAX:
        raise ValueError(f"{url}: longer than {TABLE_MAX} bytes, not a spot table this reader takes")
    return data


def open_array(src: Source, io: IO) -> Array:
    urls, params = list(src.urls), src.params
    images, file, position = params.get("images"), params.get("file"), params.get("position")
    if len(urls) == 1:
        if file is not None or position is not None:
            raise ValueError(f"{NAME}: params.file and params.position belong to the label form (two urls: the "
                             "FISH-QUANT table and the stack); one url is a stack")
        return _open_stack(urls[0], io, images)
    if len(urls) != 2:
        raise ValueError(f"{NAME} takes one url (an OME-TIFF stack) or two (a FISH-QUANT spot table and the "
                         f"OME-TIFF stack its spots were detected on), got {len(urls)}")
    tiff = [_is_tiff(url, io) for url in urls]
    if sum(tiff) != 1:
        raise ValueError(f"{NAME}: of two urls one must be the FISH-QUANT table (text) and one the OME-TIFF stack; "
                         f"{sum(tiff)} of these are TIFF: {urls}")
    table, stack_url = (urls[1], urls[0]) if tiff[0] else (urls[0], urls[1])
    return _open_spots(table, _whole(table, io), _open_stack(stack_url, io, images), file, position)
