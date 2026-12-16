# mrc-micrographs-anylabeling-json-i420

Reads a set of cryo-EM micrographs, one single-section MRC file each, and the outlines that were drawn on a
binned copy of each micrograph in [AnyLabeling](https://github.com/vietanhdev/anylabeling) (JSON in the LabelMe
layout, one `<stem>.json` per micrograph). One snippet reads both sides, so the two arrays of a binding order
their files alike and the label is painted on the micrograph's own grid:

- urls that are **MRC files** open as the raw: `zyx` (files, ny, nx) in the file's dtype, one file per z plane;
- urls that are **JSON files** open as the label: `zyx` (files, grid y, grid x) `uint16`, each file's shapes
  multiplied by `scale` and filled on `grid`.

What the first file is decides which: a file that starts with `{` is an annotation file, anything else is read
as an MRC header. No param chooses it.

Written for EMPIAR-12287 (ice contamination outlined on 678 micrographs), where the existing readers stop:
`labelme-json-polygons` raises on a polygon of fewer than 3 points, which 50 of the 678 files hold;
`mrc-http-3` reads one file per array; and no label reader puts outlines drawn on a 928 x 960 image onto a
3710 x 3838 micrograph.

## URLs

Each URL is a plain file or a glob over an HTTP directory index, `<dir url>/::<pattern>` (`fnmatch` syntax). A
glob is expanded with `io.expand` and its files are sorted **by stem** (the url without its extension, then the
extension); several URLs are concatenated in binding order. `ice_images/::*.mrc` and `ice_images/::*.json`
therefore give the same stems in the same order when every micrograph has its JSON. The snippet cannot see the
other array, so the binding's `reasons` say that the two globs match the same stems (`harness list` shows it).
Only the first file is opened by `open_array`; every other file is checked when its plane is read.

## Micrographs (MRC)

- **Header.** The 1024-byte header is parsed by the snippet: `nx, ny, nz`, `mode`, `mx, my`, the cell,
  `mapc/mapr/maps`, `nsymbt`, and `MACHST` for the byte order (`0x11` big-endian, else little). Pixels start at
  `1024 + nsymbt`. The header's `dmin/dmax/dmean` are not read (the EMPIAR-12287 files leave them 0).
- **One section per file.** `nz` must be 1; a file with more sections raises and names `mrc-http-3`. Every file
  must have the first file's `ny`, `nx` and stored dtype; one that differs raises when its plane is read and
  names itself.
- **Modes.** 1 → int16, 2 → float32, 6 → uint16, 12 → float16. Mode 0 raises (its signedness needs
  `mrc-http-3`'s handling), as does any other mode.
- **Axes and access.** `zyx`, z counting the files; `access: chunk`. `read({"z": k, "y": slice, "x": slice})`
  fetches rows `y0..y1` of file `k` as one byte range and slices `x` locally; a 256-row patch of a 3838-wide
  float32 micrograph is 3.9 MB of its 57 MB. One file is open at a time.
- **Voxel size.** cell (Å) / `m` (`n` when `m` is 0) in nm on `y` and `x`; `None` when the cell is 0, as in
  EMPIAR-12287. z is a stack of separate images and has none.
- **Params.** None. A label param on MRC urls raises.

## Annotations (JSON)

- **Image and grid.** A file states the size of the image it was drawn on, `imageHeight` x `imageWidth`. The
  label is painted on `grid`, the micrograph's `[ny, nx]`, with every x and y multiplied by `scale`, the whole
  factor the micrograph was binned by to make that image: image pixel (r, c) is taken to cover micrograph rows
  `[scale * r, scale * (r + 1))` and columns `[scale * c, scale * (c + 1))`, binning that starts at the first
  row and column, with no flip. The image must be the grid binned by the scale, each size divided by `scale`
  and rounded down or up (928 x 960 for 3710 x 3838 at 4: 927.5 and 959.5 rounded up); otherwise `open_array`
  raises and lists the scales that do fit. Parts of an outline beyond the grid are clipped (at scale 4 the
  image's last row and column are half outside the micrograph). All files of one array must state the first
  file's image size; one that differs raises when its plane is read.
- **Shapes.** `shape_type: polygon` (also a shape without `shape_type`) and `linestrip`.
  - A polygon of 3 or more `points` is filled.
  - A shape of **fewer than 3 points paints nothing** and keeps its number. AnyLabeling 0.3.3 saves a
    "polygon" of two clicks; two points enclose no pixel centre, which is the rule every other shape is filled
    by. In EMPIAR-12287 these are 65 shapes in 50 files, each two points 2.4 to 15.5 image pixels apart, 0.4 %
    of the 15,358 shapes. labelme's own rasteriser refuses them too.
  - A `linestrip` of 3 or more points is **filled as a polygon**, its last point joined to its first: an
    outline the annotator did not close. EMPIAR-12287 has two, of 4 and 5 points, each drawn around a speck and
    ending 2 to 3 pixels from where it starts.
  - Any other type (`rectangle`, `circle`, `line`, `point`, ...) raises and names the file, the shape and the
    types the file holds. So do `points` that are not finite x, y pairs.
- **Pixels.** `points` are x, y in image pixel coordinates, pixel (row r, column c) covering
  `[c, c+1) x [r, r+1)`. After scaling, a grid pixel belongs to a shape when its centre `(c + 0.5, r + 0.5)` is
  inside the closed outline by the even-odd rule (a centre exactly on an edge belongs to the shape on its right
  or below). A shape too thin to hold a pixel centre paints nothing.
- **Ids.** Background is 0. Shapes are painted largest first (by outline area; file order breaks ties), so
  where two overlap the smaller is on top. A file with an empty `shapes` list is a plane of 0.
- **Axes and access.** `zyx`, `uint16`, `access: plane`: any read costs its whole file (at most 91 KB here),
  parsed once and kept while reads stay on that plane; `read` paints only the y/x region asked for. No voxel
  size.

### Params (annotation files only)

| param | value | how it is chosen |
|---|---|---|
| `grid` | `[height, width]` of the micrographs | the paired raw's ny and nx: the record's shape for the MRC array, or what `harness smoke` reports for the raw. Default: the image size times `scale` |
| `scale` | whole number ≥ 1, default 1 | the record's alignment notes ("about 4x smaller per axis"); or leave it out with `grid` set: the error lists the scales that fit the grid, e.g. `[4]` |
| `ids` | `instance` (default) or `semantic` | what the record says the shapes are. `instance`: each shape its 1-based number in its file (ids restart per plane; a shape with a `group_id` raises). `semantic`: the 1-based position of its `label` in `classes` |
| `classes` | list of labels in class id order | the record's classes; or from the error: `ids: semantic` without it raises with the first file's labels, and a file holding a label that is not listed raises with that file's labels |

None of them needs a look into a file beforehand, and none needs `harness describe`'s format parsers.

`scale` and the binning convention (from the first row and column, no flip) are the binding's claim: the
JSON names the image it was drawn on but not how that image was made from the micrograph. The fit check
catches a wrong scale or a grid of another raw, not an offset or a flip; the binding's `reasons` give the
evidence (for EMPIAR-12287, below).

## Known limits

- An annotation's `imagePath` and the raw's file name are not compared; planes pair by the order of the two
  globs.
- Checks beyond the first file (image size, shape types, labels; MRC size and mode) happen at `read`, not at
  `open`: opening every file would fetch all of them.
- Two-point shapes are dropped, not drawn as a line or a dot: a speck marked that way is missing from the label.
- A `linestrip` is always read as an unclosed outline. Files in which linestrips are lines (cracks, filaments)
  need another reader.
- Self-intersecting outlines follow the even-odd rule: a loop the outline makes over itself is a hole.
- No zip members and no deflated files (`io.open` only); a server without Range support raises `NeedsFetch`.
- MRC: `mapc/mapr/maps = 1 2 3` only, no mode 0, no extended-header parsing.
- Only AnyLabeling 0.3.3 files and mode 2 micrographs were read on real data. The other MRC modes and byte
  order, the pixel size, clipping, `ids: instance` on several classes and the refusals were tested on synthetic
  files.
- More than 65,535 shapes in one file raise.

## Example

`examples/empiar-12287-cryoem-ice-contamination-labels.yaml`: EMPIAR-12287, micrographs of vitrified buffer
with ice contamination outlined by hand. `data/ice_images/` holds 678 `<stem>.mrc` (3710 x 3838 float32, mode
2, 57 MB each) and 678 `<stem>.json` with the same stems. The raw is `ice_images/::*.mrc`, `zyx`
(678, 3710, 3838) float32; the label is `ice_images/::*.json` with `scale: 4`, `grid: [3710, 3838]`,
`ids: semantic`, `classes: [ice]`, on the same grid.

The outlines were drawn on the 928 x 960 JPEGs of `data/jpegs_for_labeling/`. Two micrographs were compared
with their JPEGs: the JPEG correlates with the micrograph binned by 4 from its first row and column at 0.65,
alike in the top left and bottom right corners, drops to 0.32 when the bins are moved by 2 micrograph pixels,
to 0.33 in the bottom right corner when the scale is taken as 3710 / 928 instead of 4, and to 0 when either
axis is flipped. Read through this snippet, each of the two micrographs is darker under its own label (by 1.5
and 3.1 grey levels of a standard deviation of 7.3) and not under the other's or under its own flipped.

All 678 annotation files were read through the snippet, whole planes in both `ids` modes: none raises, 676
planes hold ice (up to 0.88 of the plane, median 0.004), 2 hold none (an empty `shapes` list), and the 65
two-point shapes are the only shapes that leave no pixel. Each plane agrees with the same file painted at
`scale: 1` on its 928 x 960 image and enlarged 4 times, except at outline edges (at most 0.2 % of a plane).
