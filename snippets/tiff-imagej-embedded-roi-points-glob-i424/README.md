# tiff-imagej-embedded-roi-points-glob-i424

Reads a set of single-image **TIFFs** chosen by glob, one image per `z` plane, and, as its label form, the
**ImageJ point / multi-point ROI that each of those TIFFs carries inside it**, marked on that TIFF's own pixel
grid.

When an image with an active selection is saved from ImageJ / Fiji as TIFF, the selection goes into the file: the
`roi ` entry of ImageJ's private `IJMetadata` tag (50839) holds the same bytes a `.roi` file would. A deposit whose
annotator clicked objects with the multi-point tool and saved the image therefore has its points in the images
themselves, with no `.roi` file and no table of positions. `tiff-imagej-points` reads `.roi` files and
`tiff-imagej-results-points-glob-krokicki-289` reads Results tables; neither reads this.

No ImageJ ROI library is on the harness allowlist, so `snippet.py` parses the ROI itself (`struct`), as ImageJ's
`RoiDecoder` does: the 64-byte big-endian header (`Iout`, version, type, bounding box, point count, options) and
the coordinate block after it. tifffile finds the entry in the tag.

## URLs (both forms)

`urls` name the TIFFs: zip members `<zip url>::<member>`, plain files, or globs, `<zip url>::<glob>` over a zip's
members and `<dir url>/::<glob>` over an HTTP directory index (`fnmatch` syntax, `*` crosses `/`). Each glob is
expanded with `io.expand` into its files sorted by name; the order of the urls is kept, and a file named twice
raises. One file is one `z` plane, in that order. `z` is the file, not depth.

A stored member or a plain file is read by range; a deflated member (`NeedsFetch`) is staged whole.

## Image form: no `content` (or `content: image`)

- **What is read.** The first series of each TIFF, which must be one page with axes `YX` (array `zyx`) or `YXS`
  (RGB; the samples become `c`, array `zcyx`), values as stored, in native byte order. A further series is read
  past only when it is smaller in y and x (a thumbnail); a stack, a second full-size image or samples in separate
  planes raise with what the file holds.
- **Cost.** `open_array` reads the first file's header. `read` opens the file of each plane it is asked for and
  checks it against the first (shape, dtype, voxel size; a file that differs raises, so that it is bound as
  another array). Of an uncompressed page in strips only the bytes of the rows asked for are read (the whole
  strip is not), a compressed strip is read and decoded when it holds a row asked for, and a page in tiles is
  decoded whole. `access` is `plane`.
- **Voxel size.** ImageJ's calibration: the `unit` of the ImageDescription with `X/YResolution` (pixels per
  unit), for the units `nm`, `um`/`µm`/`micron`, `mm`. `None` for a file without it, and for the units `inch`,
  `cm` and `pixel`: ImageJ takes `inch` and `cm` from a TIFF's ResolutionUnit, which states a print size
  (`unit=inch` at 1 pixel per inch is what the ECHO microscope's files have).

## Label form: `content: points`

The same urls as the image array it pairs with. The array is `zyx` `uint32` on each file's y, x grid (also for an
RGB file, whose image array is `zcyx`), with the image form's voxel size.

- **Points.** The embedded ROI must be of type 10 (point; a multi-point ROI is the same type with several
  points); a ROI of another type raises with its type. Coordinates are image pixels, x right and y down from the
  image's upper left corner: the float block when the ROI has sub-pixel resolution (option bit 128, version
  ≥ 222), otherwise the shorts added to the bounding box corner. A point marks the pixel that holds it,
  `(row, col) = (floor(y), floor(x))`, with its **1-based number in its file's ROI**; every other pixel is 0. Two
  points in one pixel: the later is kept. A point outside the image raises.
- **Every header is read at open.** Which files carry points decides whether the array is right, so
  `open_array` reads the header of every file (never a pixel), parses its ROI and checks its grid against the
  first file's. An array that opened reads on every plane, and a points plane costs no further bytes.
- **`no_roi`**, for a file that has no `roi ` entry (or a point ROI without points):
  - `error` (default): `open_array` raises, naming how many files and which (the first five) and the entries the
    first one's ImageJ metadata does have (`Info`, `Properties`, `Overlays`, ...).
  - `empty`: the file's plane is all 0. Right when an image saved without a selection is an image with nothing to
    mark.
  - `skip`: the file is left out of the array. Set it on the image array as well (the image form takes `no_roi:
    skip` and nothing else): both then hold the files that carry points, in the same order, and pair plane for
    plane. Right when the unmarked files show something that was not marked. The image form then reads every
    header at open too.

  How to choose: bind with the default first. If `harness smoke` answers with the error, compare the files it
  names with what the deposit says about them (a count table, a README). In the example dataset the count table
  gives the two unmarked glands one bud each, so `empty` would be a wrong label and `skip` is bound.
- **`radius`.** 0 (default): one pixel per point. `r` (1 to 64): every pixel whose centre is within `r` pixels
  of the point's pixel, clipped at the image edge; a pixel in reach of several points takes the nearest. A point
  ROI states no size: a disc is a drawing aid chosen in the binding, not the object's extent.

`content: image` with `radius`, or with a `no_roi` other than `skip`, raises.

## Known limits

- Only the active selection (`roi ` entry) is read. ROIs in an image's **overlay** (`over` entries) are not: a
  file with overlays and no selection is reported as without points, and the error names `Overlays` among its
  entries.
- The ROI's counter block (which counter of the multi-point tool a point was clicked with, and on which stack
  slice) is not read: every point is its own id, and the grid is one plane. In the example dataset every point
  has counter 0 and slice 0. A set whose counters stand for classes needs another snippet.
- A ROI without sub-pixel resolution stores shorts, so its coordinates stop at 32767.
- The snippet cannot know whether a selection was drawn to mark objects or left over from something else; it
  checks the type and that every point lies inside the image. The binding's `reasons` say why the ROIs are the
  annotation.
- Requests and bytes. Every byte comes through `io`: one request for a zip's directory, and per file opened a
  30-byte request for the member's local header plus the 1 MiB block that holds the TIFF header (`io` reads
  in 1 MiB blocks and caches them, so the points array of files an image array already opened fetches no block
  again). Opening a points array over N stored members therefore costs about N MiB and 2N requests the first
  time, about 0.8 s per file from figshare. A 256 x 256 crop of an uncompressed image costs the blocks that hold
  its 256 rows, not the file: measured with the open and the zip's directory, 3,267,541 bytes for a crop of an
  8.4 MB uint16 2044 x 2048 file and 6,144,191 bytes for one of a 29 MB RGB 3024 x 3226 file.
- Planes are cached one at a time (the last rows read), so reading the `c` planes of one RGB region decodes it
  once.

## Example

`examples/figshare-34440804-smg-bud-count-phase-contrast.yaml`: phase-contrast images of mouse submandibular
gland explants in which the epithelial buds were counted by hand with Fiji's multi-point tool. Two of the
deposit's six zips are named in the record and bound:

| array | zip | files | array |
|---|---|---|---|
| raw 0 / label 0 | `2021-03-25-BB94-washout` (figshare file 70034040) | 48 | `zyx` uint16 `[48, 2044, 2048]`, 650.0002 nm |
| raw 1 / label 1 | `2024-11-12-BB-94-titration-day0` (70034049) | 33 of 35 | `zcyx` uint8 `[33, 3, 3024, 3226]` / `zyx` `[33, 3024, 3226]`, no voxel size |

What was checked on the real files:

- **All 83 headers.** Big-endian ImageJ 1.54p TIFFs, one uncompressed strip, members stored. Every embedded ROI
  is type 10, version 228, sub-pixel, counter 0 and slice 0 for every point, every point inside its image, no two
  points of a file in one pixel.
- **Counts against the deposit's own tables.** Each zip has a `*-budCount.txt` (tab-separated `file_name`,
  `bud_number`). In all 48 washout files and in all 33 titration files with a ROI the number of points equals the
  file's `bud_number` (1226 points, 3 to 101 per file; 208 points, 3 to 11 per file).
- **Two titration files have no ROI** (`99df86e2...-record.tif`, `c7dc2ecf...-record.tif`; entries `Info` and
  `Properties` only) while the table gives each `bud_number` 1: a gland that has not branched is one bud, counted
  and not clicked. They are left out of raw 1 and label 1 (`no_roi: skip`); `empty` would label them as glands
  without a bud.
- **Pixels.** For the two files the issue names (`070f26a5...-record.tif` and `1074958e...-record.tif`), the
  whole plane and a 256 x 256 region read through the snippet equal `tifffile.imread` of the member staged whole
  (washout: min 4622, max 65535, median 20927, the record's values).
- **Positions.** On an overlay of each of those two images the points (4 and 5) lie inside the gland's
  epithelium; on the titration image, where the buds are plain to see, one point sits in each of five rounded
  buds.
- **Harness.** `harness smoke` passes (shapes above, 91,204,080 bytes, 81 s); `harness crop --n 4` made 4 crops
  (117,444,112 bytes), the two placed on an annotation holding 1 and 2 point ids. Smoke's two warnings are that
  the record gives the label's dtype as `unknown`.

The other four zips of the deposit have no URL in the record and are not bound; they hold the same two kinds of
file, and a binding for them finds its files without points from the error at open, as above. The example
binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that adds
it); a binding written by the worker names a commit that contains the snippet.
