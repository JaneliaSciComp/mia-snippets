# tiff-tiled-label-affine-csv-tiff-grid-i1386

Reads a tiled TIFF or OME-TIFF of label ids that lies on its own pixel grid, and presents it on the y/x grid of
an image TIFF through the 3x3 affine matrix of a small csv file. Label only: it is bound under `labels`, and
the image is read by whichever snippet reads it as a raw.

```
urls: [<label tiff>, <matrix csv>, <image tiff>]        params: {}
```

Why it exists: `zenodo-15757766-phenocycler-he-cell-masks-cutout` holds one cell mask (`mask-cutout.ome.tif`,
54418 x 51120 uint32) and two images of the same tissue, an H&E (3 x 41590 x 44853) and a 39-channel PhenoCycler
image (39 x 22553 x 21139). The three are on three different grids, rotated and scaled against each other, and
related only by `he-matrix.csv` and `if-matrix.csv`. The harness needs a label with its raw's shape, so the plain
reader fails smoke with `label 0 yx [54418, 51120] does not match raw 0 cyx [3, 41590, 44853] outside c`.
`tiff-stack-label-on-coarser-grid-i880` places a label on another grid only by a whole-number step from a common
corner.

## What the array is

The matrix M maps an image pixel to a label pixel, x being the column and y the row in both files:

```
(x', y', 1) = M * (x, y, 1)
label[y, x] = stored label[floor(y' + 0.5), floor(x' + 0.5)]      0 where that is outside the label file
```

- `axes` `yx`, `shape` the image's y/x size (level 0 of its series 0, which is what `tiff-tiled-http` presents),
  `dtype` the label file's, in native byte order.
- **One stored id per image pixel.** No id is interpolated, averaged or voted on, and nothing is computed from
  the image's pixels: of the third url only the header is read. That is why this is a reader and not a resampler
  (SPEC §2): every value it returns is a value of the label file, at the place the deposit's own matrix gives.
- **Pixel-centre convention: a pixel's index is the coordinate of its centre.** Image pixel (x, y) is the point
  (x, y), and it takes the label pixel whose centre is nearest to M (x, y, 1), which is `floor(v + 0.5)` on each
  coordinate (a point exactly between two centres goes to the higher index). The deposit states no convention.
  The other common one, centres at index + 0.5, moves the looked-up point by `M (0.5, 0.5) - (0.5, 0.5)`: 1.1
  label pixels (0.9 image pixels) for the example's H&E matrix and 2.4 label pixels (1.0 image pixel) for its
  PhenoCycler matrix. On the example's data the two could not be told apart (below).
- `voxel_size_nm` is the image file's OME `PhysicalSizeX/Y` (the array is on the image's grid), `None` where the
  image is not an OME-TIFF or does not say. The label file's own pixel size is not used: the example's states
  1.0 µm, which is a placeholder (the two matrices both put it at 212.5 nm).
- `access` is `chunk` on a server that honours Range; a file that cannot be read by range (`NeedsFetch`) is
  staged whole and the array says `file`.
- No `scales`: the label file's sub-resolutions are on the label's grid, not on the image's.

## How the urls are chosen (there are no params)

1. the label TIFF: one tiled page of integer ids;
2. the csv with the matrix: three rows of three numbers separated by commas (semicolons and tabs are taken too),
   the third row `0,0,1`; it may be left out;
3. the image TIFF whose grid the label is to lie on: the file of the raw the label `pairs_with`.

A deposit with several images has a matrix per image, and the matrix must be the one of the third url: nothing
in the files says which belongs to which, so the binding's `reasons` say it. The direction is fixed, image pixel
to label pixel. A deposit whose matrix runs the other way, or takes (row, column), needs its own snippet; whether
a matrix is of this kind shows in the scale it implies (`sqrt(|det|)` label pixels per image pixel, against the
ratio of the two pixel sizes) and in where it puts the image's corners, which the error below prints.

What is refused, each with what the files say (axes, shape, dtype, the csv's text):

- not three urls; a second url that is not such a matrix (longer than 64 KiB, other than 2 or 3 rows of 3
  numbers, a third row that is not `0,0,1`, determinant 0); a first or third url that is not a TIFF;
- a label that is not one page of integers: several planes or samples, a float dtype, strips, tiles with depth;
- **a matrix that puts no pixel of the image on the label**: the message gives the matrix, its scale
  (`sqrt(|det|)` label pixels per image pixel), both files' sizes and the label points the image's four corners
  map to. A matrix that puts part of the image on the label is taken, and the rest of the image is 0. This check
  catches a matrix of another file or another unit, not every wrong reading: the inverses of the example's two
  matrices still land inside its label, and only looking at an overlay told them apart (below).

## How pixels are read

- `open_array` reads the csv (a few hundred bytes), the image's header and the label's header with its tile
  offsets; no pixel.
- A read maps exactly the pixels it is asked for (ints, steps, reversed and empty slices as numpy does), in pieces
  of at most 1024 x 1024 image pixels. For each piece it finds the label tiles its pixels land on, asks for the
  stored bytes of those it does not hold in one `io.read_many` call (one tile after another on a harness without
  it, and for a zip member), decodes them with tifffile's page decoder (any compression and predictor it knows)
  and looks the ids up. A tile the file leaves out (byte count 0) is 0.
- Decoded tiles are kept, up to 128 MiB, for the next piece and the next read.
- Cost on the example: a 256 x 256 box of the H&E grid lands on 302 x 302 label pixels, 1 to 4 tiles; of the
  PhenoCycler grid on 611 x 611, 4 to 9 tiles. As stored, an empty tile of the label is 1,867 B and the
  fullest 76,316 B.

## Known limits

- **Nearest, not area.** Where an image pixel is wider than a label pixel (2.38 label pixels on the example's
  PhenoCycler grid) it takes one of the label pixels it covers; an object narrower than that can be missed, and
  an outline lies within half an image pixel of where an area vote would put it. Where it is narrower, label
  pixels repeat.
- **The matrix is taken as it is.** Its direction and convention are the snippet's reading, checked on the
  example by looking (below) and not stated by the deposit, and a residual misregistration in it is not corrected.
- Affine only (third row `0,0,1`); the matrix file has no header line.
- The label is one page: no z, t or channel axis, no Orientation tag, `series[0]` level 0.
- A read of a whole image decodes the whole label; ask for boxes.

## Example

`examples/zenodo-15757766-phenocycler-he-cell-masks-cutout.yaml`: both images as raws through `tiff-tiled-http`,
and the mask twice, through `he-matrix.csv` on the H&E grid and through `if-matrix.csv` on the PhenoCycler grid.
All five files are plain URLs on `zenodo.org`.

| file | what it says |
|---|---|
| `mask-cutout.ome.tif` (52,663,553 B) | big-endian BigTIFF, one page `YX` 54418 x 51120 uint32, LZW, 512 x 512 tiles (10,700), 8 sub-resolutions in SubIFDs (not read); OME `PhysicalSizeX/Y` 1.0 µm |
| `he-cutout.ome.tif` (141,417,630 B) | `CYX` 3 x 41590 x 44853 uint8, OME pixel size 2.5E-5 cm (250 nm) |
| `if-cutout.ome.tif` (198,270,242 B) | `CYX` 39 x 22553 x 21139 uint8, OME pixel size 5.065161E-5 cm (506.5 nm); its OME-XML names the channels (0 `DAPI`, 1 `CD45RA`, 2 `S100B`, ...), which the record says it does not |
| `he-matrix.csv` (126 B) | `-2.762477172427199e-05,1.1765980171969708,779.7253995576355` / `-1.1766387079294554,-0.0011016616758677776,53246.28536390479` / `0,0,1`: a quarter turn, 1.17662 label pixels per image pixel |
| `if-matrix.csv` (101 B) | `-2.3834328389781887,-0.012651490439324354,50915.` / `0.014750015743717655,-2.383997183493822,53290.` / `0,0,1`: a half turn, 2.38376 label pixels per image pixel |

Opened: label on H&E `yx` (41590, 44853) uint32, `chunk`, 250 nm; label on PhenoCycler `yx` (22553, 21139)
uint32, `chunk`, 506.5 nm. Both determinants are positive (no mirror). Divided by the scales, the two images'
pixel sizes give the same label pixel, 212.47 and 212.49 nm, which the two matrices could not do by chance and
their inverses would not (294 and 1207 nm).

What was checked on the real files, through this snippet, the harness's loader and its `io`:

- **`harness smoke` of the example binding**: ok, raws `[3, 41590, 44853]` and `[39, 22553, 21139]`, labels
  `[41590, 44853]` and `[22553, 21139]`, no warnings, no errors.
- **Where the image lands.** The H&E's corners map to label x' 778.5 .. 49713.3, y' 425.9 .. 53246.3: every
  H&E pixel has a label pixel. The PhenoCycler image's map to x' 248.7 .. 50915.0, y' -473.9 .. 53601.8: its
  last 68 rows lie wholly below the label's first row and about 130 more partly, 0.6 % of the image, and read 0.
- **The overlay nobody had made.** Boxes of 512 x 512 where the placed label is not empty, the label's outlines
  drawn on the image and looked at: on DAPI (PhenoCycler channel 0) each outline runs round one bright nucleus,
  touching nuclei are split where they meet, and the dark stroma between them holds none; on the H&E the
  outlines enclose the haematoxylin-dark nuclei, the cell bodies around them, and stop at the edge of a lumen.
  Measured as the mean inside the label minus the mean outside it, of DAPI and of the H&E's `255 - red`:

  | reading of the matrix | H&E, box y 34000 x 36000 | DAPI, box y 17800 x 4000 |
  |---|---|---|
  | M: image (x, y) -> label (x', y'), as the snippet takes it | **39.5** (label on 36 % of the box) | **32.7** (46 %) |
  | M inverted (label -> image) | no label in the box | no label in the box |
  | (y, x) put in | 5.9 (67 %: other cells) | no label in the box |
  | (y', x') taken out | no label in the box | no label in the box |
  | both swapped | no label in the box | -3.2 (59 %: other cells) |

  So the direction and the axis order are the ones the scales suggested, and every other reading puts no cells
  or the wrong cells on the box.
- **How well it fits.** The label moved against the image a pixel at a time, three boxes per image:

  | image | score at no shift | best score | best at (image pixels, dy / dx) | 5 pixels off |
  |---|---|---|---|---|
  | DAPI y 17800 x 4000 | 32.7 | 34.3 | -0.7 / +2.7 | 27.0 |
  | DAPI y 16800 x 3000 | 31.7 | 34.6 | -0.8 / +2.7 | 23.2 |
  | DAPI y 18800 x 5000 | 27.2 | 29.8 | -0.6 / +2.7 | 18.7 |
  | H&E y 34000 x 36000 | 39.5 | 40.2 | -3.5 / -1.5 | 38.4 |
  | H&E y 33200 x 34500 | 67.8 | 69.0 | -4.1 / -0.6 | 65.3 |
  | H&E y 36000 x 38000 | 73.0 | 74.9 | -5.0 / -2.4 | 71.4 |

  The label fits DAPI best 2.7 PhenoCycler pixels (1.4 µm) to one side, the same in all three boxes, and the H&E
  best about 4 H&E pixels (1 µm) off, where the measure is nearly flat (the outlines are of whole cells, the
  stain of nuclei). That is a residual of the deposit's matrices (the PhenoCycler one has whole-number shifts,
  50915 and 53290), a fifth of a nucleus, and the snippet does not correct it. With centres at index + 0.5 the
  best shifts are -1.5 / +2.1 and -3.6 / -2.3 with the same best scores: the data does not choose between the two
  conventions.
- **What part of each image the label covers** (every 8th pixel of each grid read through the snippet, 29 and
  7.5 million pixels, and the images' own level 3):

  | | H&E grid | PhenoCycler grid |
  |---|---|---|
  | image that is not 0 (the tissue cutout) | 1.56 % of the grid, rows 32096 .. 37088, columns 33248 .. 39040 | 1.95 %, rows 16288 .. 19296, columns 2560 .. 5632 |
  | label that is not 0 | 1.73 % of the grid, rows 30568 .. 37992, columns 32600 .. 39648 | 1.64 %, rows 16144 .. 19632, columns 2176 .. 5856 |
  | of the cutout, labelled | 59 % | 59 % |
  | of the label, on the cutout | 53 % | 70 % |
  | distinct ids met | 31,735, max 639854 | 31,270, max 639854 |

  Both images are a small tissue cutout on an otherwise black canvas of the whole slide, and the mask's cells
  cover a region somewhat larger than either cutout: about half (H&E) and a third (PhenoCycler) of the labelled
  pixels lie where the image is 0. Inside the cutouts 59 % of the pixels belong to a cell, which is what dense
  tissue with stroma and lumina looks like; the deposit does not say whether the rest was left unsegmented.
- **`harness crop`: the images are almost empty, and that decides it.** Each image is a tissue cutout on a
  black canvas of the whole slide (98 % of the pixels of each are 0), so a box drawn at random is black and
  unlabelled 98 times in 100, and `harness crop` gives up after 10 draws per crop asked for. With `--n 4 --seed
  0`, as the worker tests a pull request: **0 crops**, 40 draws rejected for content and 40 skipped as
  unlabelled, 33,554,432 B fetched, no warnings or errors. With `--n 48 --seed 0` (the harness's `crop` on a
  kept block cache): 5 crops of 480 draws, all on the PhenoCycler image (channels 8, 27, 0, 31 and 7, at y 16690
  .. 19186, x 2506 .. 4683), with 188 to 255 cells each, two of them placed on an annotation; `harness verify`
  finds one thing on each, `crop.json has no licence` (the issue's record block carries none), and in `harness
  preview` the outlines of the DAPI crop run round its nuclei. The label reader has no part in this: a label on
  a chunked grid of 1.9 billion pixels is searched only in the drawn box (`run.py`, `SEARCH_MAX`), and the raws
  are the files as stored. A stage rule with the `labelled` filter draws until it has its crops (2000
  rejections in a row end it), so staging is not held up by the 10 draws.
- **Refusals on the real files**: a label entry's urls as [image, csv, label] (`the first url is the label ...
  but its pages are 'YX' (41590, 44853) in a series of several planes or samples: ... axes 'CYX' (3, 41590,
  44853) uint8`), as [label, image, csv] (`the second url is the matrix csv ...: it is longer than 65536 bytes`),
  two urls, and the csv as the first url (`does not open as a TIFF (not a TIFF file: header=b'-2.7')`).

Not from real data, on files written for the purpose and served by the harness's range server (28 tests, kept
out of the repository because a snippet's pull request adds its directory only): big-endian LZW BigTIFF masks
with cut edge tiles under five matrices (the example's two, the identity, a 45 degree turn, a mirror), where every pixel of the array equals the label pixel found by plain per-pixel arithmetic and
nine regions (ints, negative ints, stepped, reversed, empty and overlong slices) equal the same cuts; pieces
smaller than the read and a tile cache of three tiles; a 256 x 256 patch of a 64 MiB label fetching at most 6
MiB in at most 4 requests and never a pixel of the image; a tile left out of the file; a csv with a byte order
mark, semicolons, tabs and two rows; a harness without `read_many`; a server that ignores Range (`file`); a
stored zip member; and each refusal above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
