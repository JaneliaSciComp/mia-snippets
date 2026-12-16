# tiff-eman-particle-box-points-i404

Reads **EMAN particle `.box` files** as a points label on the grid of the **single-page grey TIFF micrograph** each
was boxed on, and, as its image form, those micrographs. Written for EMPIAR-10010 (brome mosaic virus), where
every micrograph is a folder and the box files lie in a folder beside them:

```
non_gain_corrected/
  20130109_10497/FinalImage.tif     4096 rows x 3072 columns, uint16, uncompressed (+ 37 RawImage_<n>.tif frames)
  20130109_10499/FinalImage.tif
  ...                               424 folders
  box_files/20130109_10497.box      425 files
```

A particle `.box` file is a headerless text table, one row per particle, four whole numbers separated by tabs or
spaces:

```
1934	1883	420	420        x y w h: the corner and the size of the particle's box, in pixels
1963	2175	420	420
```

It names no image, states no image size and does not say how x and y lie on the stored image. So the binding
gives three things: where a box file's image is (`image`), and the directions of x and y (`x_runs`, `y_runs`).

## Urls, the same for both forms

The `.box` files: plain urls, or `<dir url>/::<glob>` over an HTTP directory index (`box_files/::*.box`). Each
glob stands for its matches sorted by name; the urls are kept in binding order. **One box file is one z plane**,
in that order, in the label and in the image form alike: bind the raw and its label with the same `urls`,
`image`, `no_image` and `count`, and plane k of both is one box file and its micrograph.

`image` says where the micrograph of a box file is: a path from the box file's own folder with `{stem}` once,
standing for the box file's name without its extension. `../{stem}/FinalImage.tif` turns
`box_files/20130109_10497.box` into `20130109_10497/FinalImage.tif` beside `box_files/`; `{stem}.tif` is an image
beside its box file. The snippet lists the folder in which `{stem}` makes a name (one listing, whatever the
number of box files) and a box file **has an image** when that index lists the name: the folder `<stem>/`, or
the file when `{stem}` is in the file name. A box file without one raises at open with the names concerned
(`no_image: error`, the default) or is no plane of either array (`leave_out`). Image folders that no box file
names are not part of the arrays: a micrograph without a box file is not known to be without particles.

## Label form (default, `read: points`)

- **Array.** `zyx` uint16, `(box files with an image, rows, columns)`, the grid being the first image's, read
  from its TIFF header (no pixel is decoded). 0 is "no box centre here"; a particle's value is its **1-based row
  number** in its own box file (blank lines not counted). Numbers start again in every plane.
- **Placement.** The centre of a box is the pixel `(x + w // 2, y + h // 2)` in the box's own coordinates (for
  the 420 x 420 boxes here, `x + 210, y + 210`). `x_runs` and `y_runs` say in which direction each coordinate
  grows on the image as the TIFF stores it, row 0 at the top:

  | `x_runs` | `y_runs` | column | row |
  |---|---|---|---|
  | `right` | `down` | cx | cy |
  | `right` | `up` | cx | rows - 1 - cy |
  | `left` | `down` | columns - 1 - cx | cy |
  | `left` | `up` | columns - 1 - cx | rows - 1 - cy |
  | `down` | `right` | cy | cx |
  | `down` | `left` | columns - 1 - cy | cx |
  | `up` | `right` | cy | rows - 1 - cx |
  | `up` | `left` | columns - 1 - cy | rows - 1 - cx |

  One of the two runs along the columns and the other along the rows. There is no default.
- **A centre outside the image** raises when its plane is read, with the count, the first such row, the file's
  extents and which layouts fit: either x and y lie the other way or the boxes were made on another image. A box
  that only reaches over the edge with its centre inside is kept (two files of EMPIAR-10010 have such boxes).
- **`radius`** (default 0) also marks every pixel whose centre is within that many pixels of a centre's pixel (a
  disc, clipped at the image edge); a pixel in reach of several particles takes the nearest, the later row on a
  tie. Two centres in one pixel: the later row is kept.
- **What is read.** At open: the listings and the header of the first image (one 1 MiB block). A box file is read
  when its plane is first read, together with the header of that plane's image, which must have the first
  image's rows and columns.
- **The text.** Every non-blank line is four whole numbers; anything else raises with the file and the line
  number: another column count (5 columns with flags `-1`, `-2` are helix boxes, which `eman-helix-box-mrc-grid`
  reads), fractions, a header line, a box of no width or height. An empty file is a plane without particles.

## Image form (`read: image`)

- **Array.** `zyx`, `(box files with an image, rows, columns)` in the TIFFs' dtype, values as stored. Each file
  must be one page with axes `YX`; several pages or samples raise with what the file has. Shape and dtype are the
  first file's; a file of another shape or dtype raises when its plane is read, naming both files.
- **Region reads.** Of an uncompressed page stored in strips (these files: one row per strip) only the bytes of
  the rows asked for are read, by range. A compressed or tiled page is decoded whole.
- `x_runs`, `y_runs` and `radius` are refused here: the image is never flipped, the points are placed on it.

`access` is `plane` and `voxel_size_nm` is `None` in both forms: a `.box` states no pixel size, and the TIFFs'
resolution tags here are a 72 dpi print size.

## Choosing the params

None needs another tool: bind without them and the error says what the files offer.

- **`image`.** Without it, open fails and lists what lies around the box files: `the first of the 425 box files
  is 20130109_10497.box (stem '20130109_10497'); .../box_files/ holds 0 folders () and 425 files (...);
  .../non_gain_corrected/ holds 426 folders (20130109_10497/, ...) and 0 files (); .../20130109_10497/ holds 0
  folders () and 41 files (FinalImage.tif, FinalImage.tif.json, RawImage_0.tif, ...), so its files are
  '../{stem}/<file name>'`. A path under which no box file has an image gets the listing of the folder it was
  looked for in.
- **`no_image`.** Leave out first. The error names the box files without an image (`1 of 425 box files have no
  image ... (20130113_11264.box)`); set `leave_out` on both arrays when they are to be left out.
- **`count`.** The number of planes; smoke's `shapes` gives it, and so does the error of a wrong one. Set it so
  that a listing that changes or arrives cut short fails at open instead of shifting z.
- **`x_runs`, `y_runs`.** Without them, open fails with the image's rows and columns, the first box file's
  extents and which layouts keep every box inside the image: `The image is 4096 rows by 3072 columns; ... has 73
  boxes, corners x 28..2649 and y 10..3640, far edges x + w up to 3069 and y + h up to 4060, sizes w x h 420 x
  420: with x along the columns (x_runs right or left, y_runs down or up) every box lies inside the image; with
  x along the rows (...) boxes reach outside the image`. That settles the exchange of x and y where the image is
  not square. The flips are decided **on pixels**: bind each remaining choice with a `radius` near the
  particle's and look at the crops (`harness crop`, `harness preview`), or measure the image at the marked
  pixels; the marks lie on the particles for one choice only. EMAN counts x to the right and y from the bottom
  row, which is `right` / `up` where the TIFF stores the micrograph as EMAN showed it, but a file written by
  other software, or a micrograph rotated since, need not keep that, so it is not a default.
- **`radius`.** A rendering choice; leave out for a points label.

## Known limits

- **Pairing is by file name only**, and nothing in a `.box` says which image it was made on. The snippet checks
  that the centres lie inside the image, not that they lie on particles: see `20130109_10499` below.
- **A box file has an image when its folder is listed.** With `{stem}` as a folder name the snippet does not ask
  whether the file is in that folder; a folder without it fails when its plane is read (404).
- **The label is the picker's box centre**, one pixel per particle, not the particle's outline. Only the
  particles the authors boxed carry a number; other particles and everything else are 0.
- Numbers are a particle's row in its own file; they are not unique across planes.
- HTTP directory indexes only (`io.list`): box files in a zip or on a host without an index are not read.
- The provenance the harness records is that of the bound urls, the box files, in the image form too; the TIFFs
  read through them are named by `image`. `harness fetch` caches the bound urls alone.
- An array of several files checks shape and dtype against the first file when a plane is read, not at open.
- Compressed, tiled, big-endian and multi-row-strip TIFFs, the layouts with x along the rows, `{stem}.tif`
  beside the box file and the refusals were run on synthetic files through a stand-in for `io`, not on real data.

## Tested on

`empiar-10010-brome-mosaic-virus-particle-coordinates` (examples/): `box_files/::*.box` with
`../{stem}/FinalImage.tif`, 424 planes of 4096 x 3072.

- **Listing.** `box_files/` lists 425 `.box` files and `non_gain_corrected/` 424 micrograph folders (plus
  `box_files/` and `gain_correction/`). Every folder has a box file of its name; `20130113_11264.box` (51 rows)
  has no folder and is left out.
- **All 425 box files** were read: 35,142 rows, 43 to 99 per file, none empty; every row four tab-separated
  whole numbers, LF line ends; every box 420 x 420; corners x -43 to 2652, y -17 to 3696. Every centre lies
  inside 3072 columns by 4096 rows; in two files (`20130110_10668`, `20130110_10860`) boxes reach over the edge
  with their centre inside. No two centres of a file share a pixel.
- **Images.** `FinalImage.tif` of `20130109_10497` and `20130113_11348`, downloaded whole and decoded with
  tifffile, equal planes 0 and 423 of the image array; on plane 0 also a 256 x 256 region, a stepped and a
  reversed slice. One page, uint16, uncompressed, one row per strip, written by Matrox Imaging Library. All
  46 planes read whole are 4096 x 3072 uint16.
- **Points.** Plane 0 of the label has 73 marked pixels, exactly `(4096 - 1 - (y + 210), x + 210)` of the 73 rows
  of `20130109_10497.box` with their row numbers; a region read equals the same part of the whole plane, with
  `radius: 100` too.
- **Direction of x and y, on pixels.** Measure: on the micrograph binned 8x and flattened (a 648 px box mean
  subtracted), the mean within 96 px of a centre minus the mean of the ring 192 to 240 px from it; the virus is
  darker than the ice, so a centre on a particle is negative. On planes 0, 150, 300 and 423 all four flips were
  measured: `right` / `up` is negative for 73 of 73, 78 of 78, 88 of 88 and 80 of 80 boxes (means -16 to -20
  counts); the other three are negative for 19 to 49 of them (means -3.3 to +2.7), as random positions are. With
  x along the rows the boxes do not fit the image. The mean of the 498 patches around the `right` / `up` centres
  of planes 0, 2, 50, 150, 300 and 423 shows one particle, its shells concentric, about 230 px across its dark
  part and centred within 16 px of the box centre.
- **`right` / `up` over the set.** The same measure on 46 planes (0 to 5, 422, 423 and 38 spread
  between): on 44 of them every box centre is darker than its ring (3,675 boxes, plane means -9 to -24 counts);
  on `20130110_10654` 83 of 84.
- **One micrograph whose boxes are not on its particles.** On plane 1, `20130109_10499`, no direction fits: 43
  of 85 centres are darker with `right` / `up` and 34 to 46 with the other three, the mean of the patches around
  the centres shows no particle within 320 px for any flip, and the particles are visible in the
  micrograph, beside the marks. Its boxes do not fit the micrographs before and after it either, nor theirs it.
  Most likely `20130109_10499.box` or that folder's `FinalImage.tif` is of another exposure; the files do not
  say, and the snippet cannot tell (the centres lie inside the image). One of 46 planes looked at, so a few
  more among the other 378 are to be expected. The plane is bound like the others.
- **Harness.** `smoke` ok (2,281,815 bytes; one warning: the record gives the label no dtype). `crop --n 4` made
  4 crops (27,298,793 bytes), two placed on an annotation, and `preview` drew them. `verify` passed all checks
  but "crop.json has no licence": the record block of the issue, which is all the test had, carries none. A
  256 x 256 crop is smaller than one particle (about 280 px), so a crop shows at most a part of one and a point
  is one pixel in it.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
