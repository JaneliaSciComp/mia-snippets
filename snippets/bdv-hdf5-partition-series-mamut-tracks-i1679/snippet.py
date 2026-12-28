"""A BigDataViewer HDF5 sequence as one array with a time axis, and the MaMuT tracks made on it as a label.

Written for BioImage Archive S-BIAD1682 (five light-sheet movies of mouse embryos), a directory per movie:

    dataset.xml          BigDataViewer SpimData XML: the time points, per setup the size (x y z) and voxel size, per
                         time point and setup the affine from voxel indices to world space, and which partition
                         file holds which time point
    dataset-<i>-00.h5    a partition: one time point, t<5 digits>/s<2 digits>/<level>/cells per setup (z, y, x; int16
                         that holds uint16; gzip chunks of 4 x 32 x 32)
    Movie<N>-mamut.xml   a <TrackMate> document written by MaMuT: spots (world positions, FRAME) and the edges that
                         join them into lineage trees

What the urls are decides what is read:

    raw     the partition files (a glob, <dir>/::dataset-*.h5) and dataset.xml   -> tczyx, the setups as c
    label   the MaMuT document and dataset.xml                                   -> tzyx, a cell's id on the voxel
                                                                                    its spot's centre falls in

See README.md.
"""
import re
import struct
import xml.etree.ElementTree as ElementTree
from bisect import bisect_right
from collections import OrderedDict
from pathlib import Path
from typing import BinaryIO, Iterator
from urllib.parse import urljoin

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "bdv-hdf5-partition-series-mamut-tracks-i1679"
XML_LIMIT = 64 * 2 ** 20                     # a SpimData XML is read whole (the tested ones: 0.5 to 0.85 MB)
NM = {"nm": 1.0, "µm": 1e3, "μm": 1e3, "um": 1e3, "micron": 1e3, "microns": 1e3, "micrometer": 1e3,
      "micrometers": 1e3, "micrometre": 1e3, "micrometres": 1e3, "mm": 1e6}
IDS = ("cell", "track")
REGISTRATIONS = ("own", "first")
HDF5_NAME = re.compile(r"\.(h5|hdf5|hdf)$", re.IGNORECASE)
OPEN_FILES = 2                               # partition files kept open: a crop of several frames reads them in turn
NODE_GUESS = 8192                            # bytes asked for at a chunk B-tree node before its length is known
SHOWN = 12
Sel = int | slice


# ---------------------------------------------------------------------------------------------------- small things

def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:
        return open(io.fetch(url), "rb")


def _runs(numbers: Iterator[int] | list[int]) -> str:
    """Whole numbers as sorted runs: 0..194, 200, 202..249."""
    runs: list[list[int]] = []
    for n in sorted(set(numbers)):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    shown = [str(a) if a == b else f"{a}..{b}" for a, b in runs[:SHOWN]]
    return ", ".join(shown) + (f", ... ({len(runs)} runs, the last ends at {runs[-1][1]})" if len(runs) > SHOWN else "")


def _index(sel: Sel, n: int) -> Sel:
    """One axis selection: a non-negative int, or a positive-step slice with stop >= start."""
    if isinstance(sel, slice):
        start, stop, step = sel.indices(n)
        if step < 1:
            raise ValueError(f"{NAME} reads only positive slice steps, got {sel}")
        return slice(start, max(start, stop), step)
    return range(n)[sel]        # IndexError when out of range, like numpy


def _frame(region: dict[str, Sel], n: int) -> int:
    t = region.get("t", 0 if n == 1 else None)
    if isinstance(t, slice) or t is None:
        raise ValueError(f"{NAME} reads one frame a read: region['t'] must be an index into the {n} frames, got {t!r}")
    return range(n)[t]


def _setup_param(params: dict) -> int | None:
    value = params.get("setup")
    if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
        raise ValueError(f"{NAME}: params.setup must be a view setup's id (a whole number from 0), got {value!r}")
    return value


# ------------------------------------------------------------------------------------------- the SpimData XML

def _pattern(text: str) -> list[int]:
    """A BigDataViewer integer pattern: numbers, a-b and a-b:step, separated by commas."""
    out: list[int] = []
    for token in text.split(","):
        m = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+)\s*(?::\s*(\d+)\s*)?)?", token)
        if not m:
            raise ValueError(f"integer pattern entry {token.strip()[:40]!r}")
        first = int(m[1])
        out.extend(range(first, int(m[2] or first) + 1, int(m[3] or 1)))
    return out


class _Sequence:
    """What a BigDataViewer SpimData XML states: the time points in order, the setups (size, voxel size), which
    file holds which view, and the registrations."""

    def __init__(self, data: bytes, url: str):
        self.url = url
        if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
            raise ValueError(f"{NAME}: {url} declares a DOCTYPE or entities; a SpimData XML has none")
        try:
            root = ElementTree.fromstring(data)
        except ElementTree.ParseError as e:
            raise ValueError(f"{NAME}: {url} is not well-formed XML: {e}") from None
        desc = root.find("SequenceDescription")
        if root.tag != "SpimData" or desc is None:
            raise ValueError(f"{NAME}: {url} is an XML document <{root.tag}>, not a BigDataViewer <SpimData> with a "
                             "<SequenceDescription>")
        self.setups: dict[int, tuple[tuple[int, int, int], tuple[float, float, float] | None, str]] = {}
        try:
            for vs in desc.iterfind("ViewSetups/ViewSetup"):
                size = tuple(int(v) for v in (vs.findtext("size") or "").split())
                voxel = tuple(float(v) for v in (vs.findtext("voxelSize/size") or "").split())
                unit = NM.get((vs.findtext("voxelSize/unit") or "").strip())
                if len(size) != 3 or min(size) < 1:
                    raise ValueError(f"a ViewSetup of size {vs.findtext('size')!r}")
                nm = tuple(v * unit for v in voxel) if unit and len(voxel) == 3 and min(voxel) > 0 else None
                channel = (vs.findtext("attributes/channel") or "").strip()
                self.setups[int(vs.findtext("id") or "")] = (size, nm, f"name {(vs.findtext('name') or '').strip()[:40]!r}"
                                                             + (f", channel {channel[:20]}" if channel else ""))
            tp = desc.find("Timepoints")
            kind = None if tp is None else tp.get("type")
            if kind == "pattern":
                ids = _pattern(tp.findtext("integerpattern") or "")
            elif kind == "range":
                ids = list(range(int(tp.findtext("first") or ""), int(tp.findtext("last") or "") + 1))
            else:
                raise ValueError(f"<Timepoints type={kind!r}>; this snippet reads type=\"pattern\" (integerpattern) "
                                 "and type=\"range\" (first, last)")
            # BigDataViewer orders time points by their id, and frame n of MaMuT is the n-th of them
            self.timepoints = sorted(set(ids))
            loader = desc.find("ImageLoader")
            if loader is None or loader.get("format") != "bdv.hdf5" or not (loader.findtext("hdf5") or "").strip():
                raise ValueError(f"<ImageLoader format={None if loader is None else loader.get('format')!r}>; this "
                                 "snippet reads format=\"bdv.hdf5\"")
            self.master = urljoin(url, (loader.findtext("hdf5") or "").strip().replace("\\", "/"))
            # (time point id, setup id) -> (file, the time point's number in that file's group name)
            self.views: dict[tuple[int, int], tuple[str, int]] = {}
            self.partitioned = loader.find("partition") is not None
            for part in loader.iterfind("partition"):
                path = urljoin(url, (part.findtext("path") or "").strip().replace("\\", "/"))
                pairs = [(int(a), int(b or a)) for a, _, b in
                         (v.partition(":") for v in (part.findtext("timepoints") or "").split())]
                for s in (int(v.partition(":")[0]) for v in (part.findtext("setups") or "").split()):
                    for seq_id, own_id in pairs:
                        self.views[(seq_id, s)] = (path, own_id)
            if not self.partitioned:
                self.views = {(t, s): (self.master, t) for t in self.timepoints for s in self.setups}
            for part in loader.iterfind("partition"):       # a setup renumbered inside its partition is not read
                if any(":" in v and v.split(":")[0] != v.split(":")[1] for v in (part.findtext("setups") or "").split()):
                    raise ValueError(f"partition {(part.findtext('path') or '').strip()[:80]!r} renumbers its setups "
                                     f"({(part.findtext('setups') or '').strip()[:80]!r})")
        except ValueError as e:
            raise ValueError(f"{NAME}: {url}: cannot read the sequence description: {e}") from None
        if not self.setups or not self.timepoints:
            raise ValueError(f"{NAME}: {url} describes no setup or no time point")
        missing = desc.find("MissingViews")
        if missing is not None and len(missing):
            raise ValueError(f"{NAME}: {url} lists {len(missing)} missing views; this snippet reads a sequence that "
                             "has every setup at every time point")
        self._affines: dict[tuple[int, int], np.ndarray] = {}
        for reg in root.iterfind("ViewRegistrations/ViewRegistration"):
            try:
                key = (int(reg.get("timepoint") or ""), int(reg.get("setup") or ""))
                model = np.eye(4)
                for vt in reg.iterfind("ViewTransform"):      # the product in the order listed: the last is applied first
                    numbers = [float(v) for v in (vt.findtext("affine") or "").split()]
                    if len(numbers) != 12 or not np.isfinite(numbers).all():
                        raise ValueError
                    model = model @ np.vstack([np.reshape(numbers, (3, 4)), [0, 0, 0, 1]])
            except ValueError:
                raise ValueError(f"{NAME}: {url}: the ViewRegistration of timepoint {reg.get('timepoint')!r}, setup "
                                 f"{reg.get('setup')!r} is not made of <affine> transforms of 12 numbers") from None
            self._affines[key] = model[:3]

    def offers(self) -> str:
        return "; ".join(f"{k} ({what}, x y z {' '.join(map(str, size))})"
                         for k, (size, _, what) in sorted(self.setups.items())[:SHOWN])

    def chosen(self, setup: int | None) -> list[int]:
        """The setups an array is made of: the one named, else all of them, which must then share a grid."""
        if setup is not None:
            if setup not in self.setups:
                raise ValueError(f"{NAME}: params.setup {setup!r}: {self.url} describes the setups {self.offers()}")
            return [setup]
        ids = sorted(self.setups)
        if len({self.setups[k][:2] for k in ids}) > 1:
            raise ValueError(f"{NAME}: the setups of {self.url} differ in size or voxel size, so they are not the "
                             f"channels of one array; choose one with params.setup: {self.offers()}")
        return ids

    def voxel_nm(self, setup: int) -> dict[str, float] | None:
        nm = self.setups[setup][1]
        return None if nm is None else {"z": nm[2], "y": nm[1], "x": nm[0]}

    def affine(self, frame: int, setup: int) -> np.ndarray:
        """The 3 x 4 matrix that maps voxel indices (x y z) of `setup` at frame `frame` to world space."""
        tid = self.timepoints[frame]
        model = self._affines.get((tid, setup))
        if model is None:
            raise ValueError(f"{NAME}: {self.url} has no ViewRegistration of timepoint {tid} (frame {frame}), "
                             f"setup {setup}")
        if abs(np.linalg.det(model[:, :3])) < 1e-12:
            raise ValueError(f"{NAME}: {self.url}: the affine of timepoint {tid}, setup {setup} cannot be inverted")
        return model


# ------------------------------------------------------------------------------------------- raw: the cells

class _ChunkIndex:
    """Where the chunks of one `cells` dataset lie in its file, read from the dataset's chunk B-tree in as few
    rounds of requests as the tree is deep. It only says which bytes a read will need, so that they are asked for
    at once; h5py reads the dataset. A file laid out otherwise (HDF5's newer chunk indexes) has no such index and
    is read by h5py alone, a request at a time."""

    def __init__(self, io: IO, url: str, group: h5py.Group, cells: h5py.Dataset):
        self._many, self._url = getattr(io, "read_many", None), url
        self._rank, self._chunks, self._root = cells.ndim, cells.chunks, None
        if self._many is None or cells.chunks is None:
            return
        try:
            self._root = self._btree(int(group.id.links.get_info(b"cells").u))
        except Exception:       # not the layout this index reads: h5py reads without it
            self._root = None

    def _bytes(self, spans: list[tuple[int, int]]) -> list[bytes]:
        return [b or b"" for b in self._many([(self._url, a, a + n) for a, n in spans])]

    def _btree(self, header: int) -> int | None:
        """The address of the chunk B-tree, from the data layout message (version 3, chunked) of a version 1
        object header at `header`; None where the header is not laid out so."""
        head = self._bytes([(header, 16)])[0]
        if len(head) < 16 or head[0] != 1:
            return None
        blocks, seen = [(header + 16, struct.unpack("<I", head[8:12])[0])], 0
        while blocks and seen < 16:
            start, length = blocks.pop(0)
            data, pos, seen = self._bytes([(start, length)])[0], 0, seen + 1
            while pos + 8 <= len(data):
                kind, size = struct.unpack("<HH", data[pos:pos + 4])
                body = data[pos + 8:pos + 8 + size]
                if kind == 0x0010 and len(body) >= 16:          # continuation: more messages elsewhere
                    blocks.append(struct.unpack("<QQ", body[:16]))
                if kind == 0x0008 and len(body) >= 11 and body[0] == 3 and body[1] == 2 and body[2] == self._rank + 1:
                    return struct.unpack("<Q", body[3:11])[0]
                pos += 8 + size
        return None

    def _nodes(self, addresses: list[int]) -> dict[int, tuple[int, list[tuple[int, ...]], np.ndarray, np.ndarray]]:
        """B-tree nodes by address: (level, the first offset of each child, the children's addresses, their sizes)."""
        key = np.dtype([("size", "<u4"), ("mask", "<u4"), ("offset", "<u8", self._rank + 1), ("child", "<u8")])
        out = {}
        for address, data in zip(addresses, self._bytes([(a, NODE_GUESS) for a in addresses])):
            if data[:4] != b"TREE" or data[4] != 1:
                raise ValueError("not a chunk B-tree node")
            level, used = data[5], struct.unpack("<H", data[6:8])[0]
            if 24 + used * key.itemsize > len(data):
                data = self._bytes([(address, 24 + used * key.itemsize)])[0]
            entries = np.frombuffer(data, key, used, 24)
            out[address] = (level, [tuple(o[:self._rank]) for o in entries["offset"].tolist()],
                            entries["child"], entries["size"])
        return out

    def fetch(self, sel: tuple[Sel, ...]) -> None:
        """Ask for the stored bytes of every chunk under `sel` at once (they stay in the job's block cache)."""
        if self._root is None:
            return
        axes = [np.unique(np.arange(s.start, s.stop, s.step) // c) * c if isinstance(s, slice) else np.array([s // c * c])
                for s, c in zip(sel, self._chunks)]
        wanted = [tuple(int(v) for v in o) for o in np.stack(np.meshgrid(*axes, indexing="ij"), -1).reshape(-1, self._rank)]
        if not wanted:
            return
        try:
            level, spans = {self._root: wanted}, []
            while level:
                below: dict[int, list[tuple[int, ...]]] = {}
                for address, (depth, firsts, children, sizes) in self._nodes(list(level)).items():
                    for origin in level[address]:
                        i = bisect_right(firsts, origin) - 1
                        if i < 0:
                            continue                            # before the node's first chunk: never written
                        if depth:
                            below.setdefault(int(children[i]), []).append(origin)
                        elif firsts[i] == origin:
                            spans.append((int(children[i]), int(sizes[i])))
                level = below
        except (ValueError, IndexError, struct.error):          # not a tree this index reads: h5py reads without it
            self._root = None
            return
        self._bytes(spans)


class _Partition:
    """One HDF5 file of the sequence, open: the level-0 `cells` of the setups of one time point."""

    def __init__(self, io: IO, url: str, group: int, setups: list[int], shape: tuple[int, int, int], what: str):
        self._file = h5py.File(_open(io, url), "r")
        self.cells: list[h5py.Dataset] = []
        self.index: list[_ChunkIndex] = []
        try:
            for s in setups:
                # looked up by name: listing a group of a file with many time points reads link tables that lie
                # scattered through it
                where = f"t{group:05d}/s{s:02d}/0"
                level = self._file.get(where)
                cells = level.get("cells") if isinstance(level, h5py.Group) else None
                if not isinstance(cells, h5py.Dataset) or cells.ndim != 3 or cells.dtype.kind not in "iu":
                    found = "no dataset" if not isinstance(cells, h5py.Dataset) else \
                        f"a dataset of shape {list(cells.shape)} and dtype {cells.dtype}"
                    raise ValueError(f"{NAME}: {url} holds {found} at {where}/cells, where {what} has the level-0 "
                                     f"image of setup {s} (a 3-D integer dataset; the file's root holds: "
                                     f"{', '.join(sorted(self._file.keys())[:SHOWN])})")
                if tuple(cells.shape) != shape:
                    raise ValueError(f"{NAME}: {url}: {where}/cells is z y x {list(cells.shape)} and {what} gives "
                                     f"setup {s} the size z y x {list(shape)}: the XML is not this file's")
                self.cells.append(cells)
                self.index.append(_ChunkIndex(io, url, level, cells))
        except BaseException:
            self._file.close()
            raise
        # BigDataViewer writes unsigned 16-bit values into int16 datasets: the same bits, read back unsigned
        kinds = {np.dtype(np.uint16) if c.dtype == np.int16 else np.dtype(c.dtype).newbyteorder("=") for c in self.cells}
        if len(kinds) != 1:
            raise ValueError(f"{NAME}: {url}: the setups {setups} are stored as different types "
                             f"({', '.join(str(c.dtype) for c in self.cells)}); choose one with params.setup")
        self.dtype = kinds.pop()
        self.chunked = all(c.chunks is not None for c in self.cells)

    def close(self) -> None:
        try:
            self._file.close()
        except Exception:
            pass

    def read(self, which: list[int], sel: tuple[Sel, ...]) -> np.ndarray:
        """The setups `which` (indices) under `sel` (z, y, x), stacked: the chunks are asked for at once, then read."""
        for k in which:
            self.index[k].fetch(sel)
        return np.stack([self._one(self.cells[k], sel) for k in which])

    def _one(self, cells: h5py.Dataset, sel: tuple[Sel, ...]) -> np.ndarray:
        data = np.asarray(cells[sel])
        return data.view(self.dtype) if data.dtype == np.int16 else data.astype(self.dtype, copy=False)


class _Series:
    """The sequence as tczyx (tzyx for one setup): a frame is a time point in the XML's order, read from the
    partition file the XML names for it."""

    def __init__(self, io: IO, seq: _Sequence, setups: list[int], stacked: bool):
        self._io, self._seq, self._setups, self._stacked = io, seq, setups, stacked
        size = seq.setups[setups[0]][0]
        self._zyx = size[::-1]
        self._open_files: OrderedDict[int, _Partition] = OrderedDict()
        first = self._partition(0)          # the first frame's file says the type; the others must agree
        self.dtype = first.dtype
        self.access = "chunk" if first.chunked else "frame"
        self.axes = "tczyx" if stacked else "tzyx"
        self.shape = (len(seq.timepoints),) + ((len(setups),) if stacked else ()) + self._zyx
        self.voxel_size_nm = seq.voxel_nm(setups[0])

    def __del__(self) -> None:      # the harness never closes arrays; the file handles go with the array
        for part in getattr(self, "_open_files", {}).values():
            part.close()

    def _partition(self, frame: int) -> _Partition:
        if frame in self._open_files:
            self._open_files.move_to_end(frame)
            return self._open_files[frame]
        tid = self._seq.timepoints[frame]
        places = {self._seq.views[(tid, s)] for s in self._setups}
        if len(places) != 1:
            raise ValueError(f"{NAME}: {self._seq.url} keeps the setups {self._setups} of timepoint {tid} in "
                             f"{len(places)} files; this snippet reads a time point from one file, so choose one "
                             "setup with params.setup")
        url, group = places.pop()
        part = _Partition(self._io, url, group, self._setups, self._zyx, f"{self._seq.url} (timepoint {tid}, frame {frame})")
        if hasattr(self, "dtype") and part.dtype != self.dtype:
            part.close()
            raise ValueError(f"{NAME}: {url} stores {part.dtype} and the first frame {self.dtype}")
        self._open_files[frame] = part
        while len(self._open_files) > OPEN_FILES:
            self._open_files.popitem(last=False)[1].close()
        return part

    def read(self, region: dict[str, Sel]) -> np.ndarray:
        frame = _frame(region, self.shape[0])
        c = _index(region.get("c", slice(None)), len(self._setups)) if self._stacked else 0
        which = list(range(len(self._setups))[c]) if isinstance(c, slice) else [c]
        sel = tuple(_index(region.get(a, slice(None)), n) for a, n in zip("zyx", self._zyx))
        if not which or any(isinstance(s, slice) and s.stop <= s.start for s in sel):
            shape = [len(which)] + [len(range(s.start, s.stop, s.step)) for s in sel if isinstance(s, slice)]
            return np.zeros(shape if isinstance(c, slice) else shape[1:], self.dtype)
        data = self._partition(frame).read(which, sel)
        return data if isinstance(c, slice) else data[0]


def _open_series(io: IO, files: list[str], seq: _Sequence, params: dict) -> Array:
    for key in ("ids", "registration"):
        if key in params:
            raise ValueError(f"{NAME}: params.{key} is for a label (a MaMuT document and the dataset.xml of its "
                             "image); the urls here name HDF5 files, which are read as a raw")
    setup = _setup_param(params)
    setups = seq.chosen(setup)
    needed: dict[str, list[int]] = {}
    for frame, tid in enumerate(seq.timepoints):
        for s in setups:
            if (tid, s) not in seq.views:
                raise ValueError(f"{NAME}: {seq.url} names no partition for timepoint {tid} (frame {frame}), setup {s}")
            needed.setdefault(seq.views[(tid, s)][0], []).append(frame)
    given = set(files)
    absent = sorted(set(needed) - given, key=lambda u: needed[u][0])
    if absent:
        raise ValueError(f"{NAME}: {seq.url} names {len(needed)} HDF5 files for its {len(seq.timepoints)} time points "
                         f"and {len(absent)} of them are not among the urls (frames "
                         f"{_runs([f for u in absent for f in needed[u]])}), the first: {absent[0]}. Bind the "
                         f"partition files as a glob, <dir>/::dataset-*.h5, beside the XML"
                         + ("" if seq.partitioned else " (this sequence is one file: bind it beside the XML)"))
    strangers = sorted(given - set(needed) - {seq.master})
    if strangers:
        raise ValueError(f"{NAME}: {len(strangers)} of the HDF5 urls are not files that {seq.url} names (the "
                         f"first: {strangers[0]}): the XML is another sequence's, or the glob takes in other files")
    return _Series(io, seq, setups, stacked=setup is None)


# ------------------------------------------------------------------------------------------- label: the spots

class _Tracks:
    """A <TrackMate> document's spots (id, frame, world position), edges, tracks and what it says of its image."""

    def __init__(self, path: Path, url: str):
        ids, frames, positions = [], [], []
        self.edges: list[tuple[int, int]] = []
        self.track_of_edge: list[int] = []
        self.filtered: set[int] | None = None
        self.image: dict[str, str] = {}
        self.units = ""
        track, depth = None, 0
        try:
            with open(path, "rb") as f:
                head = f.read(4096)
                if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
                    raise ValueError(f"{NAME}: {url} declares a DOCTYPE or entities; a TrackMate document has none")
                f.seek(0)
                for event, el in ElementTree.iterparse(f, events=("start", "end")):
                    if event == "start":
                        depth += 1
                        if depth == 1 and el.tag != "TrackMate":
                            raise ValueError(f"{NAME}: {url} is an XML document <{el.tag}>, not a <TrackMate> "
                                             "document (a MaMuT or TrackMate file)")
                        if el.tag == "Track":
                            track = int(el.get("TRACK_ID", "-1"))
                        elif el.tag == "FilteredTracks":
                            self.filtered = set()
                        continue
                    depth -= 1
                    if el.tag == "Spot":
                        ids.append(int(el.get("ID", "")))
                        frames.append(int(float(el.get("FRAME", ""))))
                        positions.append([float(el.get(k, "")) for k in ("POSITION_X", "POSITION_Y", "POSITION_Z")])
                    elif el.tag == "Edge":
                        self.edges.append((int(el.get("SPOT_SOURCE_ID", "")), int(el.get("SPOT_TARGET_ID", ""))))
                        self.track_of_edge.append(-1 if track is None else track)
                    elif el.tag == "TrackID" and self.filtered is not None:
                        self.filtered.add(int(el.get("TRACK_ID", "")))
                    elif el.tag == "Track":
                        track = None
                    elif el.tag == "ImageData":
                        self.image = dict(el.attrib)
                    elif el.tag == "Model":
                        self.units = el.get("spatialunits", "")
                    if el.tag in ("Spot", "Edge", "SpotsInFrame", "Track", "TrackID", "Feature"):
                        el.clear()
        except ElementTree.ParseError as e:
            raise ValueError(f"{NAME}: {url} is not well-formed XML: {e}") from None
        except ValueError as e:
            if str(e).startswith(NAME):
                raise
            raise ValueError(f"{NAME}: {url}: a Spot, Edge or Track lacks a number this snippet reads (ID, FRAME, "
                             f"POSITION_X/Y/Z, SPOT_SOURCE_ID, SPOT_TARGET_ID, TRACK_ID): {e}") from None
        self.ids = np.array(ids, np.int64)
        self.frames = np.array(frames, np.int64)
        self.positions = np.array(positions, float).reshape(-1, 3)
        if len(set(ids)) != len(ids) or (len(ids) and (self.frames.min() < 0 or not np.isfinite(self.positions).all())):
            raise ValueError(f"{NAME}: {url}: the spots repeat an ID, or have a negative FRAME or a position that is "
                             "not a number")

    def numbered(self, mode: str, url: str) -> np.ndarray:
        """Per spot the id it is painted with, 0 for a spot of a track the document filters out.

        cell: one id per cell, a run of spots joined one to one by edges; a division (a spot with several
        successors) ends the mother and starts two daughters, a spot with several predecessors starts a new cell.
        Numbered from 1 in the order of each cell's first frame, then its first spot's ID.
        track: TRACK_ID + 1 of the <Track> that lists the spot's edges, the whole lineage tree; a spot without an
        edge follows the tracks, in the order of the spots' IDs."""
        place = {int(v): k for k, v in enumerate(self.ids)}
        try:
            ends = np.array([(place[a], place[b]) for a, b in self.edges], np.int64).reshape(-1, 2)
        except KeyError as e:
            raise ValueError(f"{NAME}: {url}: an edge names spot {e.args[0]}, which is not among the spots") from None
        later = self.frames[ends[:, 1]] < self.frames[ends[:, 0]]          # an edge runs from the earlier spot
        ends[later] = ends[later][:, ::-1]
        if len(ends) and (self.frames[ends[:, 0]] == self.frames[ends[:, 1]]).any():
            raise ValueError(f"{NAME}: {url}: an edge joins two spots of one frame")
        track = np.full(len(self.ids), -1, np.int64)
        track[ends[:, 0]] = track[ends[:, 1]] = np.array(self.track_of_edge, np.int64)
        kept = np.ones(len(self.ids), bool) if self.filtered is None else (track < 0) | np.isin(track, list(self.filtered))
        out = np.zeros(len(self.ids), np.int64)
        if mode == "track":
            lone = np.flatnonzero(track < 0)
            out[:] = track + 1
            out[lone[np.argsort(self.ids[lone])]] = max(int(track.max(initial=-1)) + 1, 0) + 1 + np.arange(lone.size)
        else:
            successors = np.bincount(ends[:, 0], minlength=len(self.ids))
            predecessors = np.bincount(ends[:, 1], minlength=len(self.ids))
            before = np.full(len(self.ids), -1, np.int64)
            before[ends[:, 1]] = ends[:, 0]
            count = 0
            for k in np.lexsort((self.ids, self.frames)).tolist():        # by frame, so a predecessor comes first
                if predecessors[k] == 1 and successors[before[k]] == 1:
                    out[k] = out[before[k]]
                else:
                    count += 1
                    out[k] = count
        out[~kept] = 0
        return out


class _Points:
    """Spots painted on the tzyx grid of the sequence: 0, and a spot's id on the voxel its centre falls in."""

    axes = "tzyx"
    access = "plane"        # a plane costs no bytes once the documents are read

    def __init__(self, shape: tuple[int, int, int, int], voxel_nm: dict[str, float] | None, frames: np.ndarray,
                 voxels: np.ndarray, ids: np.ndarray):
        self.shape, self.voxel_size_nm = shape, voxel_nm
        self.dtype = np.dtype(np.uint16 if int(ids.max(initial=0)) < 2 ** 16 else np.uint32)
        # by frame, and within a frame the highest id first: painted in this order, the lowest id keeps a voxel
        order = np.lexsort((-ids, frames))
        self._zyx, self._ids = voxels[order][:, ::-1], ids[order].astype(self.dtype)
        self._starts = np.searchsorted(frames[order], np.arange(shape[0] + 1))

    def read(self, region: dict[str, Sel]) -> np.ndarray:
        frame = _frame(region, self.shape[0])
        sel = [_index(region.get(a, slice(None)), n) for a, n in zip("zyx", self.shape[1:])]
        out = np.zeros([len(range(s.start, s.stop, s.step)) for s in sel if isinstance(s, slice)], self.dtype)
        zyx, ids = (v[self._starts[frame]:self._starts[frame + 1]] for v in (self._zyx, self._ids))
        inside, where = np.ones(len(ids), bool), []
        for axis, s in enumerate(sel):
            v = zyx[:, axis]
            if isinstance(s, slice):
                inside &= (v >= s.start) & (v < s.stop) & ((v - s.start) % s.step == 0)
                where.append((v - s.start) // s.step)
            else:
                inside &= v == s
        if out.size and inside.any():
            out[tuple(w[inside] for w in where)] = ids[inside]
        return out


def _open_points(path: Path, url: str, seq: _Sequence, params: dict) -> Array:
    mode = params.get("ids", IDS[0])
    if mode not in IDS:
        raise ValueError(f"{NAME}: params.ids {mode!r} is not one of: {', '.join(IDS)}")
    through = params.get("registration", REGISTRATIONS[0])
    if through not in REGISTRATIONS:
        raise ValueError(f"{NAME}: params.registration {through!r} is not one of: {', '.join(REGISTRATIONS)}")
    setup = _setup_param(params)
    setups = seq.chosen(setup)
    tracks = _Tracks(path, url)
    size, n = seq.setups[setups[0]][0], len(seq.timepoints)
    # what the document says of the image it was made on, against the XML bound beside it
    try:
        stated = tuple(int(tracks.image[k]) for k in ("width", "height", "nslices", "nframes"))
    except (KeyError, ValueError):
        stated = None
    if stated is not None and stated != size + (n,):
        raise ValueError(f"{NAME}: {url} was made on an image of x y z {stated[0]} {stated[1]} {stated[2]} with "
                         f"{stated[3]} frames (its <ImageData>, folder {tracks.image.get('folder', '')[:120]!r}), and "
                         f"{seq.url} describes x y z {' '.join(map(str, size))} with {n} time points: the tracks are "
                         "another sequence's. Bind the dataset.xml (and, for the raw, the partition files) of the "
                         "sequence of that size and length")
    ids = tracks.numbered(mode, url)
    keep = ids > 0
    frames, positions, ids, spot_ids = tracks.frames[keep], tracks.positions[keep], ids[keep], tracks.ids[keep]
    if len(frames) and frames.max() >= n:
        raise ValueError(f"{NAME}: {url} has spots at the frames {_runs(frames.tolist())} and {seq.url} describes "
                         f"{n} time points (frames 0..{n - 1}): the tracks are another sequence's")
    voxels = np.zeros((len(frames), 3), np.int64)
    for frame in np.unique(frames).tolist():
        # the setups share a grid; where they are registered differently the spots are in neither's voxels
        models = [seq.affine(frame if through == "own" else 0, s) for s in setups]
        if any(not np.allclose(m, models[0], rtol=0, atol=1e-9) for m in models[1:]):
            raise ValueError(f"{NAME}: {seq.url} registers the setups {setups} differently at timepoint "
                             f"{seq.timepoints[frame]}; choose the one the label is to lie on with params.setup: "
                             f"{seq.offers()}")
        at = frames == frame
        centre = (positions[at] - models[0][:, 3]) @ np.linalg.inv(models[0][:, :3]).T
        voxels[at] = np.floor(centre + 0.5).astype(np.int64)        # a whole index is a voxel's centre
    outside = np.flatnonzero(((voxels < 0) | (voxels >= np.array(size))).any(axis=1))
    if outside.size:
        k = outside[0]
        hint = ""
        if through == "own":        # are they all at frames that are registered otherwise than the first one?
            odd = [f for f in np.unique(frames).tolist()
                   if not np.allclose(seq.affine(f, setups[0]), seq.affine(0, setups[0]), rtol=0, atol=1e-9)]
            if set(frames[outside].tolist()) <= set(odd):
                hint = (f" All of them are at frames whose registration in the XML is not the first time point's "
                        f"(such frames with spots: {_runs(odd)}). params.registration: first reads every frame "
                        "through the first time point's registration, which is right where the tracks were made "
                        "before those time points were registered anew (README).")
        raise ValueError(f"{NAME}: {outside.size} of the {len(frames)} spots of {url} lie outside the grid x y z "
                         f"{' '.join(map(str, size))} of {seq.url}: the first, spot {spot_ids[k]} of frame "
                         f"{frames[k]} at {positions[k].round(3).tolist()}, is voxel {voxels[k].tolist()}." + (hint or
                         " The XML is not these tracks', or they were made on another image"))
    return _Points((n,) + size[::-1], seq.voxel_nm(setups[0]), frames, voxels, ids)


# ------------------------------------------------------------------------------------------- entry

def _document(io: IO, url: str) -> tuple[str, Path]:
    """What a url that is no HDF5 file is, by its root element: 'spimdata' or 'tracks', and the staged file. Both
    documents are read whole, so they are fetched whole: the host answers a request in seconds whatever its
    length, and a document read by range would be a request for every block."""
    path = io.fetch(url)
    with open(path, "rb") as f:
        head = f.read(4096)
    match = re.search(rb"<\s*([A-Za-z_][\w.-]*)", re.sub(rb"<\?.*?\?>|<!--.*?-->", b"", head, flags=re.DOTALL))
    root = match[1].decode("ascii", "replace") if match else ""
    kind = {"SpimData": "spimdata", "TrackMate": "tracks"}.get(root, f"neither (it starts {head[:40]!r})")
    return kind, path


def open_array(src: Source, io: IO) -> Array:
    urls = [u for given in src.urls for u in io.expand(given)]
    files = [u for u in urls if HDF5_NAME.search(u.split("?")[0])]
    documents = {u: _document(io, u) for u in urls if u not in files}
    xmls = [u for u, (kind, _) in documents.items() if kind == "spimdata"]
    tracks = [u for u, (kind, _) in documents.items() if kind == "tracks"]
    if len(xmls) != 1 or len(tracks) + len(xmls) != len(documents) or bool(files) == bool(tracks) or len(tracks) > 1:
        found = "; ".join(f"{u} is {'a SpimData XML' if k == 'spimdata' else 'a TrackMate document' if k == 'tracks' else k}"
                          for u, (k, _) in documents.items())
        raise ValueError(f"{NAME} takes the HDF5 files of a BigDataViewer sequence (a glob, <dir>/::dataset-*.h5) and "
                         "its dataset.xml (a raw), or one MaMuT/TrackMate document and the dataset.xml of the image "
                         f"it was made on (a label). Got {len(files)} files named .h5"
                         + (f" (the first: {files[0]})" if files else "") + f" and: {found or 'no other url'}")
    if documents[xmls[0]][1].stat().st_size > XML_LIMIT:
        raise ValueError(f"{NAME}: {xmls[0]} is {documents[xmls[0]][1].stat().st_size} bytes; this snippet reads at "
                         f"most {XML_LIMIT} of a SpimData XML")
    seq = _Sequence(documents[xmls[0]][1].read_bytes(), xmls[0])
    if files:
        return _open_series(io, files, seq, dict(src.params))
    return _open_points(documents[tracks[0]][1], tracks[0], seq, dict(src.params))
