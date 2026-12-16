"""Objects of an IMOD binary model (.mod), a plain file or a zip member (a deflated one is staged whole), on the
model's own image grid. Scattered-point objects are balls: each point a ball of the radius the model states for it
(its own size, else its object's sphere size; the array and the listing say which), as one id per point or as a
{0,1} mask. Contour objects make a {0,1} mask: planar contours filled or outlined, the sections between drawn ones
taken from the model's meshes, contours that run through z drawn as 3D lines; an object flagged open whose contours
are planar loops is filled when the binding says to close them."""
import struct

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "imod-model-spheres-closed-fill-i423"
HEADER = 240                      # "IMODV1.2" + the 232-byte model structure; everything is big-endian
OBJ_OPEN, OBJ_SCATTERED = 1 << 3, 1 << 9          # OBJT flags
CONT_OPEN = 1 << 3                                # CONT flag: an open contour inside a closed object
MODEL_FLIPYZ = 1 << 16                            # model flag: y and z were swapped when the model was made
MESH_RES_SHIFT, MESH_RES_MASK = 20, 0xF           # MESH flag bits 20..23: 0 is the full-resolution mesh
# the index list of a MESH: a run of vertex indices after each command. -25: triangles of vertex indices (each
# vertex's normal is the next entry of the vertex list); -23: triangles of (normal, vertex) index pairs
MESH_END, MESH_ENDPOLY, MESH_POLYNORM, MESH_POLYNORM2 = -1, -22, -23, -25
SNAP = 1e-3                       # a mesh vertex this near a section number is on that section (30.99999 is 31)
DRAW = ("fill", "outline")
BETWEEN = ("mesh", "none")
Y_ORIGIN = ("top", "bottom")
SCATTERED = "scattered points"
SPHERES = ("instance", "binary")


def _model(b: bytes, url: str) -> tuple[tuple[int, int, int], float, dict | None, list[dict]]:
    """(nx, ny, nz) of the model's image, its z scale, its MINX chunk (the image it was saved on) and its objects:
    name, flags, sphere radius, contours ([points n x 3, flags, per-point sizes or None]) and meshes."""
    if len(b) < HEADER or b[:8] != b"IMODV1.2":
        raise ValueError(f"{url} is not an IMOD V1.2 binary model: it starts {b[:8]!r}")
    nx, ny, nz, _, flags = struct.unpack_from(">4iI", b, 136)
    (zscale,) = struct.unpack_from(">f", b, 192)
    if min(nx, ny, nz) < 1 or not 0 < zscale < float("inf"):
        raise ValueError(f"{url}: bad IMOD model header, image dims x, y, z = {nx, ny, nz}, z scale {zscale}")
    if flags & MODEL_FLIPYZ:
        raise ValueError(f"{url}: the model has the flipped-y/z flag set; its contours are not on xy planes")
    objects: list[dict] = []
    minx: dict | None = None
    last: list | None = None                                  # the contour a SIZE chunk belongs to: the one before it
    p = HEADER
    while p + 4 <= len(b):
        cid = b[p:p + 4]
        p += 4
        if cid == b"IEOF":
            break
        if cid == b"OBJT":                                    # name[64] extra[64] contsize flags axis drawmode
            (oflags,) = struct.unpack_from(">I", b, p + 132)  # red green blue pdrawsize ... (176 bytes)
            (pdrawsize,) = struct.unpack_from(">i", b, p + 156)
            objects.append({"name": b[p:p + 64].split(b"\0")[0].decode("latin-1"), "flags": oflags,
                            "radius": float(pdrawsize), "contours": [], "meshes": []})
            last = None
            p += 176
        elif cid == b"CONT":                                  # psize flags time surf, then psize * (x, y, z)
            psize, cflags = struct.unpack_from(">iI", b, p)
            p += 16
            if psize < 0 or p + 12 * psize > len(b) or not objects:
                raise ValueError(f"{url}: truncated IMOD model, a contour of {psize} points at byte {p - 20}")
            last = [np.frombuffer(b, ">f4", 3 * psize, p).reshape(psize, 3).astype(np.float64), cflags, None]
            if psize:
                objects[-1]["contours"].append(last)
            p += 12 * psize
        elif cid == b"MESH":                                  # vsize lsize flag time surf, vertices, index list
            vsize, lsize, mflags = struct.unpack_from(">2iI", b, p)
            p += 16
            if min(vsize, lsize) < 0 or p + 12 * vsize + 4 * lsize > len(b) or not objects:
                raise ValueError(f"{url}: truncated IMOD model, a mesh of {vsize} vertices at byte {p - 20}")
            objects[-1]["meshes"].append((mflags >> MESH_RES_SHIFT & MESH_RES_MASK, p, vsize, lsize))
            p += 12 * vsize + 4 * lsize
        else:                                                 # every other chunk: id, byte count, data
            (size,) = struct.unpack_from(">i", b, p)
            if size < 0 or p + 4 + size > len(b):
                raise ValueError(f"{url}: bad IMOD chunk {cid!r} at byte {p - 4}")
            if cid == b"SIZE":                                # one float per point of the contour before it
                if last is None or size != 4 * len(last[0]):
                    raise ValueError(f"{url}: a SIZE chunk of {size} bytes at byte {p - 4} does not fit the contour "
                                     f"before it")
                last[2] = np.frombuffer(b, ">f4", size // 4, p + 4).astype(np.float64)
            elif cid == b"MINX" and size >= 72:               # old scale, trans, rot; current scale, trans, rot
                v = struct.unpack_from(">9f", b, p + 4 + 36)
                minx = {"scale": v[0:3], "translation": v[3:6], "rotation": v[6:9]}
            p += 4 + size
    for o in objects:
        z = [np.floor(c[:, 2] + 0.5).astype(np.int64) for c, _, _ in o["contours"]]   # IMOD's rounding to a section
        o["kind"] = SCATTERED if o["flags"] & OBJ_SCATTERED else "open" if o["flags"] & OBJ_OPEN else "closed"
        o["planar"] = all(s.min() == s.max() for s in z)
        o["sections"] = sorted({int(v) for s in z for v in np.unique(s)})
        # a point's sphere: its own size where the contour's SIZE chunk gives one (>= 0), else the object's
        own = np.concatenate([np.full(len(c), -1.0) if s is None else s for c, _, s in o["contours"]] or [np.empty(0)])
        o["radii"] = np.where(own >= 0, own, o["radius"])
        o["own"] = (own >= 0) & (o["radii"] > 0)                 # which points the radius is the point's own for
        # an open planar contour as a loop to close: how far its last point is from its first, and how wide it is
        loops = [c[:, :2] for c, cflags, _ in o["contours"]
                 if (o["kind"] == "open" or cflags & CONT_OPEN) and len(c) > 2] if o["planar"] else []
        o["gaps"] = np.array([np.hypot(*(q[0] - q[-1])) for q in loops])
        o["extents"] = np.array([np.ptp(q, axis=0).max() for q in loops])
    return (nx, ny, nz), float(zscale), minx, objects


def _offered(objects: list[dict]) -> str:
    rows = []
    for k, o in enumerate(objects, 1):
        s = o["sections"]
        if o["kind"] == SCATTERED:
            where = f" on sections z {s[0]}..{s[-1]}" if s else ""
            rows.append(f"{k}: {o['name']!r} {o['kind']}, {len(o['radii'])} points{where}, {_radii(o)}")
            continue
        where = ("no points" if not s else f"on {len(s)} sections of z {s[0]}..{s[-1]}" if o["planar"] else
                 f"running through z {s[0]}..{s[-1]} (3D lines)")
        loops = (f"; {len(o['gaps'])} open contours whose ends are {np.median(o['gaps']):.3g} voxels apart at the "
                 f"median and {o['gaps'].max():.3g} at most, their extent {np.median(o['extents']):.3g} at the median"
                 if len(o["gaps"]) else "")
        rows.append(f"{k}: {o['name']!r} {o['kind']}, {len(o['contours'])} contours {where}, "
                    f"{'with' if o['meshes'] else 'no'} mesh{loops}")
    return "; ".join(rows[:100])


def _radii(o: dict) -> str:
    """Which radius the points of a scattered-point object have and where the model states it."""
    r, own = o["radii"], int(o["own"].sum())
    none = int((r <= 0).sum())
    obj = len(r) - own - none
    said = []
    if own:
        v = r[o["own"]]
        said.append(f"{own} points by a size of their own (SIZE chunk), {v.min():.4g}..{v.max():.4g} voxels "
                    f"(median {np.median(v):.4g})")
    if obj:
        said.append(f"{obj} points by the object's sphere size, {o['radius']:.4g} voxels")
    if none:
        said.append(f"{none} points without a radius (no size above 0 of their own, object sphere size "
                    f"{o['radius']:.4g})")
    return "radius: " + ", ".join(said or ["no points"])


def _triangles(b: bytes, mesh: tuple[int, int, int, int], what: str) -> np.ndarray:
    """One MESH chunk as triangles (n, 3, 3): the x, y, z of each corner."""
    _, p, vsize, lsize = mesh
    verts = np.frombuffer(b, ">f4", 3 * vsize, p).reshape(vsize, 3).astype(np.float64)
    near = np.round(verts[:, 2])
    verts[:, 2] = np.where(np.abs(verts[:, 2] - near) < SNAP, near, verts[:, 2])
    index = np.frombuffer(b, ">i4", lsize, p + 12 * vsize).astype(np.int64)
    cuts = np.flatnonzero(index < 0)
    if len(index) and (not len(cuts) or cuts[0] != 0):
        raise ValueError(f"{what}: its mesh's index list starts with no command")
    found = []
    for s, e in zip(cuts.tolist(), cuts[1:].tolist() + [len(index)]):
        cmd, run = int(index[s]), index[s + 1:e]
        if cmd == MESH_END:
            break
        if cmd == MESH_POLYNORM2 and len(run) % 3 == 0:
            found.append(run.reshape(-1, 3))
        elif cmd == MESH_POLYNORM and len(run) % 6 == 0:
            found.append(run[1::2].reshape(-1, 3))
        elif cmd != MESH_ENDPOLY or len(run):
            raise ValueError(f"{what}: its mesh has index command {cmd} followed by {len(run)} indices; only "
                             f"triangle lists (-25, -23) are read. between: none leaves the mesh out")
    tri = np.concatenate(found) if found else np.empty((0, 3), np.int64)
    if tri.size and tri.max() >= vsize:
        raise ValueError(f"{what}: its mesh indexes vertex {tri.max()} of {vsize}")
    return verts[tri]


def _cut(tri: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
    """The segments (ends a and b, as x and y) in which the plane z = k cuts the triangles. A corner that lies on
    the plane counts as above it, so that a surface through contour points cuts into closed lines there too."""
    up = tri[:, :, 2] >= k
    n = np.arange(len(tri))
    lone = np.where(up.sum(axis=1) == 1, up.argmax(axis=1), up.argmin(axis=1))     # the corner alone on its side
    c, ends = tri[n, lone], []
    for step in (1, 2):
        o = tri[n, (lone + step) % 3]
        ends.append(c[:, :2] + ((k - c[:, 2]) / (o[:, 2] - c[:, 2]))[:, None] * (o[:, :2] - c[:, :2]))
    return ends[0], ends[1]


def _inside(a: np.ndarray, b: np.ndarray, lo: int, hi: int, nx: int, what: str) -> np.ndarray:
    """Even-odd fill of rows lo..hi by the edges a -> b: a pixel is 1 when its centre is inside an odd number of
    the closed lines they form."""
    r0 = np.clip(np.ceil(np.minimum(a[:, 1], b[:, 1]) - 0.5), lo, hi).astype(np.int64)
    r1 = np.clip(np.ceil(np.maximum(a[:, 1], b[:, 1]) - 0.5), lo, hi).astype(np.int64)
    n = r1 - r0                                                # the pixel-centre rows each edge crosses
    e = np.repeat(np.arange(len(a)), n)
    rows = np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n) + r0[e]
    xc = a[e, 0] + (rows + 0.5 - a[e, 1]) * (b[e, 0] - a[e, 0]) / (b[e, 1] - a[e, 1])
    first = np.clip(np.ceil(xc - 0.5), 0, nx).astype(np.int64)             # first pixel centre right of the edge
    count = np.bincount((rows - lo) * (nx + 1) + first, minlength=(hi - lo) * (nx + 1)).reshape(hi - lo, nx + 1)
    odd = np.flatnonzero(count.sum(axis=1) & 1)
    if len(odd):
        raise ValueError(f"{what}: its lines are not closed on row {lo + int(odd[0])}, so they have no inside "
                         f"there; draw: outline draws the lines")
    return (np.cumsum(count, axis=1)[:, :nx] & 1).astype(np.uint8)


def _samples(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """The cells that the segments a -> b pass through, each sampled every half cell of its longest extent."""
    d = b - a
    n = np.ceil(np.abs(d).max(axis=1) * 2).astype(np.int64) + 1            # samples per segment, ends included
    seg = np.repeat(np.arange(len(a)), n)
    t = (np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)) / np.repeat(np.maximum(n - 1, 1), n)
    return np.floor(a[seg] + d[seg] * t[:, None]).astype(np.int64)


class _Object:
    """One contour object of the model, drawn plane by plane."""

    def __init__(self, b: bytes, obj: dict, what: str, shape: tuple[int, int, int], draw: str, between: str,
                 y_origin: str) -> None:
        self._what, self._shape, self._draw = what, shape, draw
        nz, ny, nx = shape
        # the model's x, y, z -> column, row, section. Pixel i spans [i, i + 1) in x and y, and a point drawn on
        # section k has z = k. IMOD counts y up from the image's first stored row (MRC) or its last (TIFF, which
        # 3dmod flips at load): y_origin says which the raw's reader calls row 0
        flip = y_origin == "bottom"

        def place(p: np.ndarray) -> np.ndarray:
            return np.column_stack([p[:, 0], ny - p[:, 1] if flip else p[:, 1], p[:, 2]])

        closed_obj = obj["kind"] == "closed"
        contours = [(place(p), closed_obj and not cflags & CONT_OPEN and len(p) > 2)
                    for p, cflags, _ in obj["contours"]]
        self._edges: dict[int, tuple[np.ndarray, np.ndarray]] = {}       # fill: section -> its contours' edges
        self._starts = np.zeros(nz + 1, np.int64)                        # outline: the lines' voxels, by section
        self._voxels = (np.empty(0, np.int64), np.empty(0, np.int64))
        if draw == "fill":                                     # each contour as a loop: its last point joins its first
            by_z: dict[int, list[np.ndarray]] = {}
            for p, _ in contours:
                by_z.setdefault(int(np.floor(p[0, 2] + 0.5)), []).append(p[:, :2])
            for z, polys in by_z.items():
                polys = [q for q in polys if len(q) >= 3]
                if polys:
                    self._edges[z] = (np.concatenate(polys), np.concatenate([np.roll(q, -1, axis=0) for q in polys]))
        else:
            found = []
            for p, closed in contours:
                q = p + (0.0, 0.0, 0.5)
                a, c = (q, np.roll(q, -1, axis=0)) if closed or len(q) == 1 else (q[:-1], q[1:])
                v = np.unique(_samples(a, c), axis=0)
                found.append(v[(v >= 0).all(axis=1) & (v[:, 0] < nx) & (v[:, 1] < ny) & (v[:, 2] < nz)])
            v = np.concatenate(found) if found else np.empty((0, 3), np.int64)
            v = v[np.argsort(v[:, 2], kind="stable")]
            self._starts, self._voxels = np.searchsorted(v[:, 2], np.arange(nz + 1)), (v[:, 1], v[:, 0])
        # the surfaces between drawn sections: the object's meshes of the finest resolution it has. An object
        # whose contours run through z is its lines; its mesh (a tube round each line) is not drawn
        self._tri = np.empty((0, 3, 3))
        if between == "mesh" and obj["planar"] and (draw == "outline" or closed_obj):
            finest = min(m[0] for m in obj["meshes"])
            self._tri = np.concatenate([_triangles(b, m, what) for m in obj["meshes"] if m[0] == finest])
            if flip:
                self._tri[:, :, 1] = ny - self._tri[:, :, 1]
        self._zlo, self._zhi = self._tri[:, :, 2].min(axis=1), self._tri[:, :, 2].max(axis=1)

    def plane(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi of section k, all columns."""
        nx = self._shape[2]
        a, b = _cut(self._tri[(self._zlo < k) & (self._zhi >= k)], k)
        if self._draw == "fill":
            out = _inside(a, b, lo, hi, nx, f"{self._what}, the mesh on section {k}")
            if k in self._edges:
                out |= _inside(*self._edges[k], lo, hi, nx, f"{self._what}, the contours of section {k}")
            return out
        out = np.zeros((hi - lo, nx), np.uint8)
        s = slice(int(self._starts[k]), int(self._starts[k + 1]))
        vy, vx = self._voxels[0][s], self._voxels[1][s]
        if len(a):
            v = _samples(a, b)
            vy, vx = np.concatenate([vy, v[:, 1]]), np.concatenate([vx, v[:, 0]])
        keep = (vy >= lo) & (vy < hi) & (vx >= 0) & (vx < nx)
        out[vy[keep] - lo, vx[keep]] = 1
        return out


class _Label:
    """What both kinds of label share: the model's grid and reading a region of it plane by plane."""
    axes: str = "zyx"
    access: str = "file"          # the model is read whole at open (some MB); a read costs no bytes
    dtype: np.dtype = np.dtype("uint8")
    voxel_size_nm: dict[str, float] | None = None   # pixsize and zscale of a model are display settings, see README

    def __init__(self, shape: tuple[int, int, int], chosen: list[tuple[int, dict]], minx: dict | None) -> None:
        self.shape: tuple[int, ...] = shape
        self.object_names: list[str] = [o["name"] for _, o in chosen]
        self.image_transform: dict | None = minx   # MINX: scale, translation, rotation of the image it was saved on

    def _plane(self, k: int, lo: int, hi: int) -> np.ndarray:
        raise NotImplementedError

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        if not isinstance(z, int):
            planes = [self.read({"z": k, "y": y, "x": x}) for k in range(nz)[z]]
            return np.stack(planes) if planes else np.empty((0, ny, nx), self.dtype)[:, y, x]
        k, rows = range(nz)[z], range(ny)[y]
        if isinstance(rows, int):
            return self.read({"z": k, "y": slice(rows, rows + 1), "x": x})[0]
        if not rows:
            return np.empty((0, nx), self.dtype)[:, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        return self._plane(k, lo, hi)[np.asarray(rows) - lo][:, x]


class _Mask(_Label):
    """Contour objects: 1 where any of the chosen objects is drawn."""

    def __init__(self, b: bytes, shape: tuple[int, int, int], chosen: list[tuple[int, dict]], minx: dict | None,
                 url: str, draw: str, between: str, y_origin: str) -> None:
        super().__init__(shape, chosen, minx)
        # sections that carry a contour, per chosen object number: what was drawn by hand or by IMOD's interpolator
        self.drawn_sections: dict[int, list[int]] = {n: o["sections"] for n, o in chosen}
        self._args = (b, chosen, url, draw, between, y_origin)
        self._objects: list[_Object] | None = None

    def _plane(self, k: int, lo: int, hi: int) -> np.ndarray:
        if self._objects is None:
            b, chosen, url, draw, between, y_origin = self._args
            self._objects = [_Object(b, o, f"{url} object {n} {o['name']!r}", self.shape, draw, between, y_origin)
                             for n, o in chosen]
            self._args = ()
        block = self._objects[0].plane(k, lo, hi)
        for o in self._objects[1:]:
            block |= o.plane(k, lo, hi)
        return block


class _Balls(_Label):
    """Scattered-point objects: each point a ball of its radius, the point's number as the id of its voxels."""

    def __init__(self, shape: tuple[int, int, int], chosen: list[tuple[int, dict]], minx: dict | None,
                 zscale: float, y_origin: str, spheres: str) -> None:
        super().__init__(shape, chosen, minx)
        # per chosen object number, where its points' radii are stated: how many by a size of their own (SIZE), how
        # many by the object's sphere size (and that size), how many by neither (left out)
        self.radius_source: dict[int, dict[str, float]] = {
            n: {"own": int(o["own"].sum()), "object": int((~o["own"] & (o["radii"] > 0)).sum()),
                "none": int((o["radii"] <= 0).sum()), "object_radius": o["radius"]} for n, o in chosen}
        self.spheres: str = spheres
        # every point of the chosen objects in the file's order (object, contour, point); its id is its place in
        # that order from 1, so an id says the same point whether or not points without a radius are left out
        number = np.concatenate([np.full(len(o["radii"]), n) for n, o in chosen])
        xyz = np.concatenate([c for _, o in chosen for c, _, _ in o["contours"]])
        radius = np.concatenate([o["radii"] for _, o in chosen])
        ids = np.arange(1, len(radius) + 1)
        if y_origin == "bottom":
            xyz = np.column_stack([xyz[:, 0], shape[1] - xyz[:, 1], xyz[:, 2]])
        self._ids = np.dtype("uint16" if len(ids) <= 0xFFFF else "uint32")
        self.dtype = np.dtype("uint8") if spheres == "binary" else self._ids
        self.zscale: float = zscale                # pixels of x and y per section: the model's, or params.z_scale
        self.points: list[tuple[int, int, float, float, float, float]] = [     # id, object number, x, y, z, radius
            (int(i), int(n), float(p[0]), float(p[1]), float(p[2]), float(r))
            for i, n, p, r in zip(ids, number, xyz, radius)]
        keep = radius > 0
        self._id, self._c, self._r = ids[keep], xyz[keep], radius[keep]

    def _plane(self, k: int, lo: int, hi: int) -> np.ndarray:
        nx = self.shape[2]
        out = np.zeros((hi - lo, nx), self._ids)
        # the ball's disc on section k: IMOD takes a section as zscale pixels thick, a pixel's centre as (i + 0.5,
        # j + 0.5) and the section's as z = k
        r2 = self._r ** 2 - ((k - self._c[:, 2]) * self.zscale) ** 2
        reach = np.sqrt(np.maximum(r2, 0))
        cx, cy = self._c[:, 0], self._c[:, 1]
        on = np.flatnonzero((r2 >= 0) & (cy + reach > lo) & (cy - reach < hi) & (cx + reach > 0) & (cx - reach < nx))
        if not len(on):
            return out.astype(self.dtype)
        # a voxel inside several balls goes to the one it is deepest inside by power distance, d^2 - r^2 (which
        # divides two overlapping balls by the plane through the circle where their surfaces meet), then the lower id
        depth = np.zeros(out.shape)
        for i in on.tolist():
            y0, y1 = max(lo, int(np.ceil(cy[i] - reach[i] - 0.5))), min(hi, int(np.floor(cy[i] + reach[i] - 0.5)) + 1)
            x0, x1 = max(0, int(np.ceil(cx[i] - reach[i] - 0.5))), min(nx, int(np.floor(cx[i] + reach[i] - 0.5)) + 1)
            if y0 >= y1 or x0 >= x1:
                continue
            power = ((np.arange(y0, y1) + 0.5 - cy[i]) ** 2)[:, None] + (np.arange(x0, x1) + 0.5 - cx[i]) ** 2 - r2[i]
            free = out[y0 - lo:y1 - lo, x0:x1] == 0
            deepest = depth[y0 - lo:y1 - lo, x0:x1]
            take = (power <= 0) & (free | (power < deepest))
            deepest[take] = power[take]
            out[y0 - lo:y1 - lo, x0:x1][take] = self._id[i]
        return (out != 0).astype(self.dtype) if self.spheres == "binary" else out


def _read(url: str, io: IO) -> bytes:
    """The whole model: by range where the file allows it, staged whole where it does not (a deflated zip member)."""
    try:
        with io.open(url) as fh:
            return fh.read()
    except NeedsFetch:
        return io.fetch(url).read_bytes()


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one IMOD model, got {len(src.urls)} urls; several objects of one model are "
                         f"named in params.objects")
    url, params = src.urls[0], src.params
    draw, between, y_origin = params.get("draw", "fill"), params.get("between", "mesh"), params.get("y_origin", "top")
    spheres, close_open = params.get("spheres", "instance"), params.get("close_open", False)
    if draw not in DRAW or between not in BETWEEN or y_origin not in Y_ORIGIN or spheres not in SPHERES:
        raise ValueError(f"param draw must be one of {DRAW}, between one of {BETWEEN}, y_origin one of {Y_ORIGIN} "
                         f"and spheres one of {SPHERES}; got {draw!r}, {between!r}, {y_origin!r}, {spheres!r}")
    if not isinstance(close_open, bool):
        raise ValueError(f"param close_open must be true or false, got {close_open!r}")
    b = _read(url, io)
    (nx, ny, nz), zscale, minx, objects = _model(b, url)
    offered = f"the model's image is x, y, z = {nx, ny, nz} and it holds: {_offered(objects)}"
    wanted = params.get("objects")
    numbers = [wanted] if isinstance(wanted, int) else [int(v) for v in str(wanted).split(",") if v.strip().isdigit()]
    if (wanted is None or isinstance(wanted, bool) or len(numbers) != len(str(wanted).split(","))
            or len(set(numbers)) != len(numbers) or not all(1 <= n <= len(objects) for n in numbers)):
        raise ValueError(f"param objects must be the 1-based numbers of objects of {url}, comma-separated and each "
                         f"once ('3' or '13,14,15,16'), got {wanted!r}; {offered}")
    chosen = [(n, objects[n - 1]) for n in numbers]
    scattered = [o["kind"] == SCATTERED for _, o in chosen]
    if any(scattered) and not all(scattered):
        raise ValueError(f"param objects {wanted!r} of {url} names scattered-point objects, which are drawn as "
                         f"balls, together with contour objects, which are filled or outlined: bind them as "
                         f"separate labels; {offered}")
    unsized = params.get("unsized_points")
    if unsized is not None and (isinstance(unsized, bool) or not isinstance(unsized, int) or unsized < 0):
        raise ValueError(f"param unsized_points must be a count >= 0, got {unsized!r}")
    z_scale = params.get("z_scale")
    if z_scale is not None and (isinstance(z_scale, bool) or not isinstance(z_scale, (int, float))
                                or not 0 < z_scale < float("inf")):
        raise ValueError(f"param z_scale must be a number > 0 (the thickness of a section in pixels of x and y; "
                         f"the model's own z scale is {zscale:g}), got {z_scale!r}")
    for n, o in chosen:
        if not o["contours"]:
            raise ValueError(f"{url} object {n} {o['name']!r} is {o['kind']} with no points: nothing to draw; "
                             f"{offered}")
    if all(scattered):
        if "draw" in params or "between" in params or "close_open" in params:
            raise ValueError(f"params draw, between and close_open are for contour objects; {url} objects "
                             f"{wanted!r} are scattered points, drawn as balls: leave them out; {offered}")
        none = [(n, int((o["radii"] <= 0).sum())) for n, o in chosen]
        count, total = sum(c for _, c in none), sum(len(o["radii"]) for _, o in chosen)
        if count != (unsized or 0) or count == total:
            which = ", ".join(f"{c} in object {n}" for n, c in none if c)
            raise ValueError(f"{count} of the {total} points of {url} objects {wanted!r} have no radius ({which or '-'}"
                             f"): the model states no size for them, neither their own in a SIZE chunk nor an "
                             f"object sphere size above 0, so 3dmod shows no sphere for them and there is no ball "
                             f"to draw. unsized_points must be that count, {count}, for them to be left out, and "
                             f"some point must have a radius; got unsized_points {unsized!r}; {offered}")
        return _Balls((nz, ny, nx), chosen, minx, zscale if z_scale is None else float(z_scale), y_origin, spheres)
    if unsized is not None or z_scale is not None or "spheres" in params:
        raise ValueError(f"params spheres, unsized_points and z_scale are for scattered-point objects; {url} "
                         f"objects {wanted!r} are contour objects: leave them out; {offered}")
    if close_open and draw != "fill":
        raise ValueError(f"param close_open closes open contours to fill them; with draw: outline an open contour "
                         f"is drawn as the line it is: leave close_open out; {offered}")
    if close_open and not any(len(o["gaps"]) for _, o in chosen):
        raise ValueError(f"param close_open is set, but {url} objects {wanted!r} have no open contour that lies on "
                         f"one section: leave it out; {offered}")
    for n, o in chosen:
        what = f"{url} object {n} {o['name']!r}"
        is_open = o["kind"] != "closed" or any(cflags & CONT_OPEN for _, cflags, _ in o["contours"])
        if draw == "fill" and not o["planar"]:
            raise ValueError(f"{what} has contours that run through z, which have no inside to fill; draw: outline "
                             f"draws them as 3D lines; {offered}")
        if draw == "fill" and is_open and not close_open:
            raise ValueError(f"{what} has open contours, which have no inside to fill as they are. Each lies on one "
                             f"section: close_open: true joins the last point of each to its first by a straight "
                             f"line and fills the loop (right where the ends all but meet: the listing gives how "
                             f"far apart they are); draw: outline draws them as the lines they are; {offered}")
        span = o["sections"][-1] - o["sections"][0] + 1
        if draw == "fill" and o["kind"] == "open" and between == "mesh" and len(o["sections"]) != span:
            raise ValueError(f"{what} has contours on {len(o['sections'])} of the {span} sections of z "
                             f"{o['sections'][0]}..{o['sections'][-1]}, and the mesh of an open object is a sheet "
                             f"with no inside, so the "
                             f"sections between cannot be filled from it; between: none fills the sections that "
                             f"carry a contour and leaves every other section 0 (bind this object as its own "
                             f"label if others of the entry need their mesh); {offered}")
        if between == "mesh" and o["planar"] and (draw == "outline" or o["kind"] == "closed") and not o["meshes"]:
            raise ValueError(f"{what} has no mesh to take the sections between its drawn ones from; between: none "
                             f"draws the {len(o['sections'])} sections that carry a contour and leaves every other "
                             f"section 0, which then means 'not drawn', not background; {offered}")
    return _Mask(b, (nz, ny, nx), chosen, minx, url, draw, between, y_origin)
