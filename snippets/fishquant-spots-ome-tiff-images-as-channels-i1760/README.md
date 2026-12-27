# fishquant-spots-ome-tiff-images-as-channels-i1760

Reads an **OME-TIFF z-stack whose channels are spread over several OME Images** and the **spots a FISH-QUANT
summary table lists for it**:

- **one url, the OME-TIFF**: the stack, its OME Images joined along c: `czyx`, never with a t axis;
- **two urls, the table and the OME-TIFF**: the table's spots for that stack as a label on the stack's grid,
  `zyx` with the stack's shape. A spot's voxel holds its id; every other voxel is 0. It is a points table drawn
  on a grid, not a mask.

Written for Zenodo 7004556 (yeast smFISH, bud annotation pipeline). Each
`<SET>_0N_CY3.5, CY3, DAPI, CY5.tif` (1.74 GB, classic TIFF, uncompressed, strips of 64 rows, 164 pages) holds
two OME Images: Image 0 `001 CY3.5 NAR, CY3, DAPI` (SizeC 3, SizeZ 41) and Image 1 `001 CY5` (SizeC 1, SizeZ 41),
both 2304 x 2304 uint16, DimensionOrder XYTZC, SizeT 1. `<SET>_CY35_FISH-QUANT__threshold_spots_<date>.txt` lists
the spots FISH-QUANT detected on the CY3.5 channel of the set's three stacks.

## URLs

Each is a plain URL or a zip member `<zip url>::<member>`. No globs.

- **Stack:** exactly one url. **Label:** exactly two, in either order, told apart by their first bytes (the
  TIFF magic), never by name.
- A file that cannot be read by range (a deflated zip member, a server without Range) is staged whole with
  `io.fetch`, and `access` is then `file`.

## The stack (one url)

- **Which Images.** `images` lists the 0-based indices of the OME Images to present, in the order of the
  OME-XML's `Image` elements; their channels follow each other along c in the order listed. Left out, every
  Image of the file is presented: for the tested files channels 0, 1, 2 are Image 0's (`CY3.5 NAR`, `CY3`,
  `DAPI`, the OME channel names) and channel 3 is Image 1's (unnamed in the OME-XML; the Image is `001 CY5`).
  `images: [1]` is the CY5 stack alone, `zyx`.
- **Images are joined only where the file states one grid for them:** the same SizeZ, SizeY, SizeX and pixel
  type, the same PhysicalSizeX/Y/Z (value and unit, where either gives one), and the same stage position
  (`Plane` PositionX, PositionY, PositionZ of channel 0) on every z plane for which both give one. Otherwise the
  open raises, lists every Image (index, name, T, C, Z, Y, X, type, channel names) and says to bind the Images
  as raws of their own. Images that state no stage positions are joined on sizes and pixel sizes alone.
- **Axes** are c, z, y, x in that order, c and z where there is more than one channel or plane. There is no t
  axis: an Image with SizeT above 1 is refused, as a time series is another reader's.
- **Which page is which plane** comes from the OME-XML alone: each Image's `TiffData` elements (IFD, FirstC,
  FirstZ, PlaneCount) and its `DimensionOrder`. In the tested files Image 0 is pages 0 to 122 (c slowest, then
  z) and Image 1 pages 123 to 163. A page is checked against the OME-XML (size, type, one sample per pixel) when
  it is read. A file whose first page holds no OME-XML, a multi-file OME-TIFF, a BinaryOnly companion and RGB
  pages are refused with what the file is.
- **A region costs its rows.** Of an uncompressed page in strips, only the rows under the box are read, by
  range; compressed strips and tiles are read and decoded singly, those the box touches; a JPEG page is decoded
  whole. `access` is `chunk`, or `plane` for a compressed page of one strip or a JPEG page, or `file` when the
  file had to be staged.
- **Reaching a page costs a request per page before it.** A TIFF's pages are a chain, each page's header before
  its pixels, so the first read of channel c, plane z walks the headers of the pages before it (164 small reads
  spread through 1.74 GB for the last page of a tested file). Opening reads the first page's header and the
  OME-XML only.
- `dtype` is the OME-XML's (checked against each page), in the machine's byte order; values are not changed.
- **Voxel size:** y and x from PhysicalSizeX/Y, z from PhysicalSizeZ. Where the file gives no PhysicalSizeZ (the
  tested files), z is the step of the planes' stage PositionZ when the steps are even to within 1%; otherwise z
  has no entry. Tested files: x, y 64.777 nm, z 200 nm (PositionZ 19043.84, 19044.04, ... µm).

## The table (two urls)

- **The format** is FISH-QUANT's summary of many files: tab-separated text, line 1 `FISH-QUANT`, a preamble
  (`FILE __SUMMARY_OF_MANY_FILES___`, the names `Pix-XY Pix-Z RI Ex Em NA Type` with their values on the next
  line, `CELL`, `SPOTS`), then the line of column names and one line per spot. Lines are padded with trailing
  tabs, which are dropped. The header is the first line that names `Pos_Y`, `Pos_X` and `Pos_Z`; it must also
  name `File`, `Y_det`, `X_det` and `Z_det`, and every later non-empty line must have as many fields as it. A
  file that does not start `FISH-QUANT`, a preamble without positive Pix-XY and Pix-Z, a header without those
  columns (a result file of one image has no `File` column and is not read) and a short or long line raise,
  with the line number and what was found. At most 64 MiB of table; the whole table is read at open.
- **`file`: which rows.** One table covers several stacks, and its `File` column says which. `file` is the
  `File` value whose rows are this stack's; it may be left out only when the column holds one value. Missing
  or not in the table, the error lists every value with its row count, which is what to choose from. A `File`
  value need not be a file of the deposit: in the tested tables `<SET>_0N_CY35.tif` stands for the CY3.5 channel
  (channel 0) of `<SET>_0N_CY3.5, CY3, DAPI, CY5.tif`, so the binding states the pairing and gives its reason;
  this reader does not derive it from names.
- **`position`: which of the table's two positions.**
  - `detected` (the default): the voxel `Z_det`, `Y_det`, `X_det`, where FISH-QUANT found the local maximum.
    They are whole numbers counted from 1 (FISH-QUANT is MATLAB), so the voxel is plane `Z_det - 1`, row
    `Y_det - 1`, column `X_det - 1`.
  - `fit`: the voxel nearest the centre of the fitted Gaussian, `Pos_Z`, `Pos_Y`, `Pos_X`. These are nm from the
    centre of the first voxel, on the table's own calibration, so the index is `Pos / Pix` rounded to the
    nearest whole number (halves up), with Pix-Z for z and Pix-XY for y and x. The table's calibration is used,
    not the stack's: FISH-QUANT made the nm from voxels with it (tested tables: Pix-XY 64.5, where the OME-XML
    says 64.777), and dividing by the stack's would shift a spot by up to 10 voxels across a tested image.
  - `Y` is the row and `X` the column of a page.
- **Checked at open, over every row of the table:** `*_det` are whole numbers of at least 1, and per axis the
  median of `Pos / Pix - (det - 1)` is within half a voxel of 0. A table that fails either is not placed: its
  columns are not what this reader takes them for. Over the rows of `file`: every detected voxel lies inside the
  stack's grid, and with `position: fit` every fitted voxel too; a row outside raises with its line number and
  asks whether this is the stack the File value stands for. A table with a `TH_fit` column must have 1 in it on
  every row of `file` (the spots that passed FISH-QUANT's thresholds, as a `threshold_spots` table holds);
  otherwise the open raises.
- **The label** has the stack's z, y, x axes and shape (the Images named by `images`, by default all; c is
  dropped), dtype uint16 (uint32 from 65536 rows), and the stack's voxel size, since it is on the stack's grid.
  **A spot's id is its 1-based number among the rows of `file`, in the table's order.** The table has no id
  column; its `Cell` column (`Cell_CP_<n>`) names the cell a spot was assigned to and is not read. Where two
  rows share a voxel the lower id stays (none do in the tested tables).
- `access` is `chunk`: the table is held after open and a read costs no bytes.
- Of the stack, the label form reads the first page's header and the OME-XML only.

## What was measured on the tested files

- EXPERIMENT_01: all 246 detected voxels lie inside a cell of `EXPERIMENT_01_MASK_cell.tif` (35 with Y and X
  exchanged); the same holds for the other five stacks (160, 213, 194, 229, 175 of as many rows), while 8 to
  32 of each stack's spots lie inside a cell of another stack's mask. That settles row/column and which stack a
  `File` value stands for.
- Counted from 1: `Z_min`..`Z_max` reach 41, the number of planes; the nucleus mask is nonzero under a spot
  exactly where `in_Nuc` is 1 for 245 of 246 rows at `det - 1`, and for 235 at `det`; on channel 0 (CY3.5) the
  mean value at `det - 1` is 8794 against 7465 one voxel further along y and x (30 spots; median of the 17 x 17
  box around them 3106), and the box's brightest pixel is the marked one for 17 of the 30.
- `detected` and `fit` name the same voxel for 155 of the 246 rows; the rest differ by one voxel along some
  axis (one row by two planes). Over all rows of both tables `Pos / Pix - (det - 1)` has means of -0.13 to
  +0.05 voxels. `detected` is the default because it is a voxel index as the table gives it, with no division
  by a calibration.
- The stack form equals `tifffile`'s own read of the pages the OME-XML names (whole planes, boxes, stepped and
  reversed slices, channels of both Images).

## Limits

- One file per stack; several files along z or c are not joined.
- A spot is one voxel. The table also gives each fit's width (`SigmaX`, `SigmaY`, `SigmaZ` in nm) and
  amplitude; they are not drawn.
- Only the summary-of-many-files variant with a `File` column is read. FISH-QUANT's per-image result files
  (cells between `CELL_START` and `SPOTS_END`) are refused.
- The table lists detected mRNA spots that passed the thresholds, not every molecule: 0 means no listed spot.
