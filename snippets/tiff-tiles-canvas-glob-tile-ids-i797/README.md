# tiff-tiles-canvas-glob-tile-ids-i797

Reads a set of single-page TIFF images as one array, one file per z plane, and makes the ids of a label file
unique within its plane where the file is **a row of tiles that were segmented one by one**.

It was written for the Omnipose training data of BioImage Archive S-BIAD1823. Each of its files is three or four
images of a microfluidic trench set side by side, 300 px each, and each mask was drawn per trench with ids from
1. Read as stored, id 7 is one cell in the first trench and another cell in the second: 36 to 89 ids per plane
with 2 to 4 pieces each. `tiff-tiles-canvas-glob` reads these files and returns the ids as stored; this snippet
reads them the same way and adds `tile_width`.

- **URLs.** Each URL is a zip member glob `<zip url>::<pattern>`, a glob over an HTTP directory index
  `<dir url>/::<pattern>`, a zip member or a plain file (`fnmatch` syntax). A glob is expanded with `io.expand`
  and sorted by name as strings; several URLs are concatenated in binding order, and a file named twice raises.
- **Files.** Single-series, single-page `YX` TIFF of any dtype. All files of one array have one dtype; another
  raises at `read`. A file that is not a TIFF (a 0-byte file too) raises with its length and first bytes.
- **`tile_width`** (labels only). The width in pixels of one tile. Tile `t` is columns `t * tile_width` to
  `(t + 1) * tile_width - 1` of the file, `t` from 0, left to right. Id `k` of tile `t` is returned as
  `t * tile_id_step + k`; 0 stays 0, and tile 0 keeps its ids. So with the default step, `value // 1000` is the
  tile and `value % 1000` is the id the file holds. No pixel moves, and no id is split or merged: a cell drawn in
  two pieces within a tile stays one id, and two cells of neighbouring tiles that touch at the seam stay two.
  A file whose width is not a multiple of `tile_width` raises with the widths that divide it. The ids must be
  an integer type: the files' own, or `dtype` for float masks; otherwise open raises and says so. Without
  `tile_width` the ids are returned as the file holds them.
- **`tile_id_step`**. The step between neighbouring tiles' ids, 1000 when not given. It must be above the
  largest id of any tile: a tile with an id of the step or more raises with its largest id, and an id that
  passes the dtype raises with the id (give `uint32`, or a smaller step).
- **`dtype: uint8 | uint16 | uint32`**. For files that hold whole, non-negative numbers in another dtype, e.g.
  label ids written as float64: the values are returned in the named dtype and checked to be the same numbers. A
  value that is not whole, is negative, NaN or infinite, or does not fit raises; nothing is rounded or clipped.
  The harness refuses a label array that is not an integer type, so a float mask needs this. Without the param
  the array has the first file's dtype.
- **`count`**. The number of planes. Open fails on another number, so a listing that changed is noticed instead
  of shifting z.
- **`canvas: [height, width]`**. Only for files that differ in size. Every plane is then the canvas: a file of
  `h x w` occupies rows `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to `+ w`, unchanged, and
  every other pixel is 0, in a raw and in a label array alike. A file larger than the canvas raises at `read`
  with its size; nothing is cropped. Tiles are counted in the file's own columns, before it is placed. Without
  `canvas` every plane is the first file's size and a file of another size raises with its size. A raw and its
  labels take the same canvas.
- **Axes.** Always `zyx`, also for one file. z is the order of the file names. **Voxel size:** `None`.
- **Access.** `plane`: one file is one z plane, and any region of it costs the whole file, read through
  `io.open` (a deflated zip member or a server without Range is staged with `io.fetch`). The last file read is
  kept.
- **Open reads at most the first file**: for the dtype when `dtype` is not given, and for the plane size when
  `canvas` is not given. A label array with both is opened from the listing alone. The other files are fetched
  when `read` asks for them, so their size, dtype and ids are checked there, file by file.

## Choosing params

None of these needs `harness describe` of a file.

- `tile_width`: it is not in a header; it is how the dataset was put together, so it comes from its
  documentation or from looking. Signs that a label file is a row of tiles: `harness describe --binding` of the
  labels bound without `tile_width` reports several components for nearly every id (`median_components` 2 to 4,
  few `one_component_ids`), and the number of components is the same for most ids of a plane. The tile width is
  then the file's width divided by that number (a tile may be empty, so take the largest count: 900 / 3 and
  1200 / 4 gave 300 here), and a wrong guess that does not divide the width raises with the widths that do.
  Check the choice by running `harness describe --binding` again: with the right width nearly every id has one
  component (a stray pixel of a cell is a second one). In the raw the seams between tiles show as steps in the
  background.
- `tile_id_step`: leave it out unless open or a read raises with a tile's largest id.
- `dtype`: the smallest unsigned type that holds `(tiles - 1) * tile_id_step + largest id`; `uint16` holds 65
  tiles of the default step.
- `count`: the number of files the glob stands for (`harness list <glob url>`), whenever a raw and its labels
  are bound to two globs.
- `canvas`: leave it out and open the array; where the files differ, the read that meets another size raises
  with it. Where all files of an array have one size, giving that size (with `dtype`) saves the read of the
  first file at open.

## Known limits

- Tiles are columns of one width counted from the left edge of the file. A grid of tiles with rows, tiles of
  differing width, or a margin before the first tile is not read; ids then stay shared.
- The snippet cannot tell whether `tile_width` is right, only whether it divides the width: a width that is a
  multiple of the true one leaves ids shared within its double tiles, and a wrong divisor cuts cells in two.
  Measure the result (above).
- Ids are unique within a plane, not between planes: every plane starts again at 1. The planes are independent
  images, and z is not depth.
- A raw and its label array pair by position in two sorted listings. The snippet does not compare the names;
  `count` on both guards the length, and the binding's `reasons` say why the names pair.
- With `canvas`, the 0 around a smaller file is not data: black in a raw, background in a label.
- No `c` axis: a TIFF with samples (RGB) or several pages raises. TIFF only.
- Each file is read whole into memory and costs one request (a zip member) or a HEAD and a GET; reading every
  plane of a large set is many requests. No pyramid levels.
- Stored (uncompressed) zip members, HTTP directory globs, plain urls, `canvas` with files of differing size
  and integer files were exercised on synthetic data only; the real data is deflated zip members of one size per array.

## Example

`examples/s-biad1823-ecoli-omnipose-training-phase-ribosome.yaml`: BioImage Archive S-BIAD1823,
`training_data_omnipose.zip` (2.2 GB, deflated). The binding takes the 12 wide-trench folders (8 phase contrast,
4 ribosome fluorescence), one raw and one label array each, 1,455 planes: `train_NNNNN.tif` and
`train_NNNNN_masks.tif`, float64, 750x900 to 1000x1200, one size per folder (every file's size is in the zip
directory). What was looked at:

- The pixels of 6 raw and mask pairs. Each file is 3 (width 900) or 4 (width 1200) trench images 300 px wide;
  some tiles are mirrored or repeated copies of another tile, and a tile can be empty.
- 120 masks, 12 spread through each of 10 folders (432 tiles): the ids of every non-empty tile are exactly
  1..n without a gap, the largest is 92, and within its tile every id is one 4-connected piece except five
  crumbs of 1 or 2 px. Cells of neighbouring tiles touch at seams, in one folder with the same id on both
  sides, which is why the ids are offset per tile and not relabelled by connected component.
- 7 planes read through the snippet, raw and label (the issue's pair `phase/11_TM1_5uM/train_00002`, array 2
  z 46, array 9 z 123, and one plane of four other folders), compared with the members decoded apart: the raw is
  the file's pixels, the label is 0 where the file is 0, `value % 1000` is the file's id and `value // 1000` its
  column's tile. The files hold 36 to 82 ids of median 2 to 4 pieces; the snippet returns 70 to 289 ids, each of
  one piece.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
