# tiff-grey-rgb-zip-glob-i400

Reads a set of **single-page TIFFs**, chosen by glob from the members of a zip (or from an HTTP directory index,
or listed one by one), as one array: **one file per z plane, in plain name order** (`zyx`). It is for a folder
that holds the same kind of grey image in **more than one layout**, with no name pattern between them:

| the page | what `read` returns |
|---|---|
| grey: one sample a pixel, photometric MINISBLACK | the page as stored |
| RGB: three samples a pixel | the one value the three samples share; a pixel whose samples differ raises |
| RGBA: three colour samples and one alpha (ExtraSamples 1 or 2) | the same, where the alpha is opaque; a pixel that is not opaque raises |

The layout is **each file's own**, read from its tags when `read` reaches it. The readers before this one take it
from the first file and refuse a file of the other kind (`tiff-zip-glob-rgb`: `uint8 (482, 645, 3) differs from
the first file's uint8 (482, 645)`; `tiff-zip-staged-glob-krokicki-53`: `the chosen members do not have one
shape, dtype and photometric interpretation`).

## The files it was written for

Zenodo 22039777 (materials-microscopy segmentation benchmark), every file looked at:

- `UHCS.zip::UHCS/*/images/*.tif`: 516 micrographs, `uint8` 482x645, LZW with horizontal predictor. **434 are
  grey** (strips of 12 rows) and **82 are RGB** (interleaved, strips of 4 rows), e.g. grey
  `UHCS/train/images/A_micrograph6.tif` and RGB `UHCS/train/images/A_micrograph76.tif`. In all 82 RGB files
  R = G = B at every pixel.
- `EBC.zip::EBC/*/images/*.tif`: 24 micrographs, `uint8` 1024x1024, uncompressed, photometric RGB. **22 have
  three samples and 2 have four** (`EBC/train/images/120718#4-B1_50cyc_14260025.tif`,
  `EBC/val/images/122018#3_100cyc-1426C0017.tif`): R, G, B and an unassociated alpha that is 255 at every pixel.
  R = G = B at every pixel of all 24.

## Params

None. Nothing has to be chosen: what a file holds decides how it is read, and a file the snippet does not read
raises saying what it holds.

## What it reads

- **URLs.** `<zip url>::<glob>` over a zip's members or `<dir url>/::<glob>` over an HTTP directory index
  (`fnmatch`; `*` also crosses `/`), expanded with `io.expand` and **sorted by name as strings**; or plain and
  member URLs. Several URLs are concatenated in binding order; a file named twice raises. A raw bound as
  `<zip>::UHCS/*/images/*.tif` and labels bound as `<zip>::UHCS/*/masks/*.tif` pair plane for plane where the
  two folders hold the same file names; the snippet cannot check that across arrays, so the binding's `reasons`
  say why the names pair. Anchor the glob at the folder and end it in the extension: a bare `*.tif` also matches
  macOS sidecars (`__MACOSX/UHCS/train/images/._a.tif`), which raise as not a TIFF. A glob that matches nothing
  raises with the container's files counted by folder and extension (`UHCS/train/images/*.png (26),
  UHCS/train/images/*.tif (385), ...`).
- **Files.** One page; 8, 16, 32 or 64 bits a sample (unsigned, signed or float); one of the three layouts of
  the table, samples interleaved or one plane per sample; strips or tiles; any compression tifffile decodes
  with imagecodecs (LZW and none here). Anything else raises, saying what the file holds (`a TIFF of 2 pages,
  the first uint8 482x645 (height x width), 8 bits a sample, 1 sample a pixel, photometric MINISBLACK, ...`):
  a stack of pages (`tiff-zip-member`), a 1-bit mask (`tiff-zip-member-bilevel-i335`), a palette or MINISWHITE
  page, a fourth sample that is not declared an alpha.
- **An RGB page is one grey value a pixel, or an error.** The value returned is the one the three colour
  samples share. Where they differ the pixel is a colour and `read` raises, stating how many of the pixels it
  was asked for differ, the first such row and column with its three values, and each sample's range:

  ```
  <zip>::b.tif: the three colour samples of this RGB page differ at 200 of the 310890 pixels of rows 0..481,
  columns 0..644, first at row 400, column 600 with samples 244, 11, 244 (sample 0 holds 0..255; sample 1
  holds 0..255; sample 2 holds 0..255). tiff-grey-rgb-zip-glob-i400 returns an RGB page as the one value its
  three colour samples share, ... Narrow the glob to leave this file out, or read the colour files in an array
  of their own: tiff-rgb-zip-sizes-glob-i412 gives the samples as a c axis, tiff-zip-glob-rgb with
  `sample: <k>` one of them
  ```

  Nothing is averaged, weighted or picked. An alpha sample is read only to see that it is opaque (the largest
  value of an integer type, 1 of a float type); a pixel that is not raises the same way, with the alpha's range.
- **One height, width and type per array.** They are the first file's, whose tags `open_array` reads. Every
  other file is checked when `read` reaches it; one that differs raises, stating what it holds and what the
  first file is. Files of two sizes or two types (the uint8 and uint16 files of this record's `Super` set) go
  into arrays of their own, by narrower globs.
- **Axes.** Always `zyx`; z is there for one file too, so a raw and its labels have the same axes for any number
  of files. z is a stack of separate images, not depth. **dtype:** the files', in native byte order.
  **Voxel size:** `None`: the resolution tags of such files, where they have any, are a print size (EBC states
  1 with no unit).
- **Access.** `plane`. A stored member or a plain URL on a server with Range is read by range (`io.open`); a
  deflated member (all of this record's) raises `NeedsFetch` and is staged whole with `io.fetch`, once per job.
  Of the file, `read` decodes only the strips or tiles that hold the rows and columns asked for: 22 or 23 of the 41
  strips of a grey UHCS file for a 256-row box. `open_array` reads the first file's tags and no pixels.

## Known limits

- Files after the first are not looked at until `read` reaches them: a file of another size or type, or one
  whose colours differ, raises then, in a production job possibly late. Looking at all of them at open would
  cost every deflated member whole.
- The samples are compared on the pixels `read` is asked for, not on the whole page. A page that is grey except
  for a coloured scale bar therefore reads where a box misses the bar and raises where it meets it. To know that
  no file of a set raises, read every plane whole once (as was done for the two sets above).
- What the grey value means (which detector, which contrast) is not in anything the snippet reads. A colour
  picture is not turned grey; it is another reader's.
- No voxel size. An orientation tag is not applied and MINISWHITE files are refused, not inverted.
- Over HTTP each deflated member costs two requests (local header, compressed bytes), made when a plane of it
  is first read.

## Tested on

`zenodo-22039777-materials-microscopy-seg-benchmark` (`examples/`): raw 6 (EBC, 22 RGB and 2 RGBA files) and
raw 7 (UHCS, 434 grey and 82 RGB files), each beside the masks the draft's `tiff-zip-glob-rgb` reads, and the
draft's other arrays unchanged. `harness smoke` opens all 26 arrays, and `harness describe --binding`, where the
draft failed, measures raw 7 on its middle plane 258, the RGB `A_micrograph76.tif`. With the two zips taken
whole, all 516 + 24 planes were read whole and as a 256x256 box: each equals the file as tifffile decodes it
(its sample 0 where it has several), and none raises. The issue's test, the RGB `UHCS/train/images/A_micrograph76.tif` read after the
grey `UHCS/train/images/A_micrograph6.tif`: as an array of those two files `zyx (2, 482, 645) uint8`, and as
planes 232 and 258 of raw 7. On the same folders `tiff-zip-glob-rgb` with `samples: grey` raises on 82 of the
516 UHCS planes and on 2 of the 24 EBC planes. The example binding's `snippets_commit` is the commit before this
snippet's own.
