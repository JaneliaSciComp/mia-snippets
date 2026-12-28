# tiff-plane-files-field-montage-i1764

Reads a folder of single-page grey TIFF files, one file per field of view, z plane and channel, as one montage
array: the fields tiled side by side in y and x, each field's own planes along z and its channels along c.

Written for idr0112 (issue 1764): 30 plate folders of 5,184 to 11,520 files named
`<row 3><col 3>-<field>-001<z 3><channel 3>.tif` (`002002-10-001003002.tif`: well 002002, field 10, plane 3,
channel 2), each 1080 x 1080 uint16, uncompressed. A plate opens as `zcyx`, e.g. (4, 3, 25920, 25920) for 576
fields of 4 planes and 3 channels.

## What the array is

- **z is the depth of one field** (3 to 5 planes in idr0112), never the fields end to end. A dataset bound with
  this snippet fits no buffer that asks for more depth than a field has.
- **c is the field's channels**, all of them, in key order.
- **y and x are real inside a tile only.** Neighbouring tiles are different fields of view (the next field of a
  well, or the first of the next well). Where they lie against each other in the specimen is unknown, and the
  montage says nothing about it: a crop that crosses a tile edge shows two unrelated images side by side.
- **There is no t axis.** Nothing in the names is read as time.
- Tiles are in the order of their `tile` keys, runs of digits compared as numbers (`002002-2` before
  `002002-10`); planes and channels likewise. Tile k sits at row `k // columns`, column `k % columns`. Tiles
  after the last one are 0.
- `voxel_size_nm` is None: the snippet reads no calibration (these files carry none).
- `access` is `chunk`: a read opens only the files of the tiles, planes and channels under its box, four at
  once, and of each only the rows asked for (by byte range where the page is uncompressed strips; the strips
  under the rows where it is compressed; the whole page where it is tiled).

## URLs

`<dir url>/::<glob>` over an HTTP directory index, `<zip url>::<glob>` over a zip's members, or files named one
by one; several urls are joined. A url that is a folder, or a glob that matches nothing, raises with what the
folder holds (subfolders, files counted by suffix).

## Params

- `key` (required): a regular expression searched in each file's name, without folders. Group `(?P<tile>...)`
  is what names one field (here well and field); `(?P<z>...)` the plane, `(?P<c>...)` the channel. The axes are
  those of the groups the key has: `zcyx`, `zyx`, `cyx` or `yx`. How to choose it: bind the snippet without
  `key` and `harness smoke` raises with the forms of the names (each run of digits written N, the count of
  files, and the first and last name of each form); `harness list <dir url>/` shows the names themselves. Which
  run of digits is the field, the plane and the channel comes from the record or the deposit's own description
  (for idr0112 the companion OME files). The checks at open say when the choice is wrong:
  - a name the key does not match raises with that name (narrow the glob or widen the expression);
  - two files with one tile, plane and channel raise with both names (a part of the name that tells them apart
    has no group);
  - a tile that lacks a plane or channel the others have raises with the tile and what it lacks. Narrow the
    urls to the complete tiles: idr0112's `screenI/P29` is bound by three globs that leave out field
    `004007-5`, which has 19 of its 20 files.
- `columns` (optional): tiles per row. Default: the smallest number from ceil(sqrt(N)) to twice that which
  divides the N tiles, so that no tile is fill (576 -> 24, 575 -> 25, 480 -> 24, 420 -> 21, 400 -> 20,
  396 -> 22); ceil(sqrt(N)) when none does (431 -> 21, the last 10 tiles 0).

## Checks and limits

- `open_array` needs the listing and the first file's header only. Every other file is checked against the
  first (one grey page, height, width, dtype) when a read touches it, and raises if it differs.
- Files of one grey page only. A file that holds a whole stack is for `tiff-stack-glob-montage-i908`; an RGB or
  multi-page file raises saying what it is.
- A request that fails in transit (a dropped or refused connection, a 5xx, a body cut short) after `io`'s own
  retries is asked again after 2, 10, 30, 60 and 120 seconds, then raised as it is. What `io` already holds is
  kept, so a new try asks only for what is missing. A byte cap, a host that is not allowed and a file that is
  not there are raised at once.
- A plate of idr0112 is about 13 to 27 GB; a 256 x 256 box inside one tile costs one to three 1 MiB blocks per
  plane and channel (a file is 2.3 MB: the header block and the blocks of the rows).
- The montage's order says which well and field a tile is only through the key order; the tile names are not
  exposed. Per-well annotations (idr0112's annotation CSVs) are not read.
