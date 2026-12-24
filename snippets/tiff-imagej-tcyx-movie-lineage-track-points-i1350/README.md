# tiff-imagej-tcyx-movie-lineage-track-points-i1350

Reads the time-lapse movies of Zenodo 20602955 ("Fucci_mESC_timelapse_imaging": mouse ES cells with Fucci
reporters, 301 frames of 4 channels) and the lineage track tables made on them. One snippet, two kinds of array,
told apart by the urls. There are no params.

| urls | array |
|---|---|
| one TIFF | **raw**: the hyperstack as `tcyx`, every frame (`tyx` where it has one channel) |
| one or more CSVs and one TIFF (any order, told apart by their first bytes) | **label**: the tables' cells as `tyx` instance points (uint32) on the movie's grid |

## Raw: an ImageJ hyperstack of frames and channels

`Fucci_mESC_timelapse_bio_rep1.tif` is a classic big-endian TIFF of 1.68 GB written by ImageJ 1.54p: 1204
uncompressed uint16 pages of 708 x 972. Its header says `images=1204, channels=4, frames=301, hyperstack=true`,
so the array is `tcyx` (301, 4, 708, 972) and **page = frame * channels + channel**: that is what an ImageJ
hyperstack is (channels vary fastest), and the file's own slice labels say the same (`c:1/4 t:1/301 - ...czi #23`,
`c:2/4 t:1/301`, ...). The frames are in the order of the file's page index.

The TIFF is parsed here (no `tifffile`) so that open reads only what it needs:

- **Open: the file's first block and no IFD walk.** ImageJ writes the pixels of all pages in one run and the IFDs
  of pages 1.. behind it, so page `p` lies at `first page + p * page bytes`, which is how ImageJ itself reads the
  file. The first IFD gives the page's size and type and where the run starts; the header gives the counts. Open
  checks what costs nothing: `channels x slices x frames = images`, the run fits the file, and the second IFD is
  exactly behind the run (a file with `ImageJ=` in its description that other software laid out differently, an
  IFD at every page, is refused there). The 25 MB of ImageJ metadata before the pixels (an `info` text copied from
  the CZI) is never read: reading it is what made the earlier readers spend minutes on this file.
- **Before the first pixel is returned: two ranges, once per file per job, asked for together.** The IFDs behind
  the pixels (209 KB: every page's offset, size, sample type and compression must be what the arithmetic says, and
  there must be `images` of them) and the slice labels (107 KB: where they state `c:k/C` or `t:n/T`, the pages of a
  frame must be of one `t`, a later frame of a later `t`, and every frame's pages of the same rising `c`). A
  mismatch raises with the page and what it says. Labels are compared by order, not by value, so a substack that
  kept its original labels passes; labels of another kind say nothing and are not an error. A stack past 4 GB,
  which ImageJ writes with one IFD, has no IFDs to check and is read by the arithmetic alone (not met here).
- **A read**: `t` is one frame; for each channel asked for, the rows of the box in that channel's page, as one
  range each, all in one `io.read_many` call (adjacent blocks become one request). `access` is `chunk`. A 256 x 256
  box of the four channels costs about 2 MB of rows, in the 1 MiB blocks they lie in.

Refused at open, with what the header says: no ImageJ header, a hyperstack with z (`slices` > 1), a stack that
states no `frames` (a z-stack, or pages ImageJ calls slices), counts that do not multiply to `images`, BigTIFF,
compressed or multi-sample or tiled pages.

**Pixel size**: 1 / XResolution and 1 / YResolution in the header's unit (`unit=micron`: 927.9692 nm for rep1,
928.8837 nm for rep2). `None` where the header names no unit of length or states exactly one pixel per unit.

The file does not name its channels. From the tables (below) channel 0 is what the deposit's R script calls venus
(`MEAN_INTENSITY_01`) and channel 1 cherry (`MEAN_INTENSITY02`); channels 2 and 3 are the transmitted-light ones.

## Label: lineage track tables on their movie

`Fucci_mESC_timelapse_bio_rep1.csv` and `Fucci_mESC_timelapsebio_rep2.csv` are spot tables exported from TrackMate
after manual tracking: one header line `Label,POSITION_X,POSITION_Y,FRAME,RADIUS,MEAN_INTENSITY_01,MEAN_INTENSITY02`,
then one row per cell per frame. No `TRACK_ID`, no units line. Four columns are read, by name: `Label`,
`POSITION_X`, `POSITION_Y`, `FRAME`; a table without them is refused at open with the columns it has (open reads
each table's first block, which for these is the table). The tables are read whole at the first read of the label
and held, so `access` is `plane`. Of the movie the label needs only its header.

The label has the movie's frames and frame size, `tyx`. **Frame `i` holds the rows with `FRAME == i`** (0-based);
a frame without rows is an empty plane (here 297..300), not an error. A `FRAME` beyond the movie's last frame is
refused. Each row marks one pixel with its cell's id; every other pixel is 0.

### Which movie: both tables are of rep1 (measured)

The names pair `..._bio_rep1.csv` with rep1's movie and `...bio_rep2.csv` with rep2's. The pixels say otherwise.
Each row states the mean intensity of two channels in a disc of `RADIUS` about its position, which can be
recomputed from a movie:

| table rows | on movie | result |
|---|---|---|
| rep1.csv, frames 2, 100, 250 (45 rows) | rep1.tif | reproduced: median 0.1% off, every row within 1.6% |
| rep2.csv, frames 2, 100, 250 (16 rows) | rep1.tif | reproduced: median 0.1% off, every row within 0.7% |
| rep2.csv, frames 9, 150 (23 rows) | rep2.tif | 4% and 10% off; no shift of up to 150 pixels or 2 frames brings it below 3.6% |

On rep1.tif the match is best at the row's own frame: against frames 100 and 250 the rows of the frame before
and after are a median of 0.5 to 1.6% off (single rows up to 10%), those of the frame itself 0.1%. On rep2.tif the
marks do not lie on nuclei (the brighter reporter channel at the marks is 1.06 times its median; on rep1.tif 1.1
to 1.3 for either table). The tables also continue each other: lineages 1
to 6 and spot names ID13271..ID33764 in the first, lineages 7 to 9 and ID34032..ID43998 in the second, and of the
9369 rows of both no two share a cell or a pixel in a frame. So **both tables were made on the rep1 movie**, the
second holding further cells of it, and the deposit holds no table made on rep2's movie.

That is why a label takes several tables: the example binding binds both tables and rep1.tif as one label of
rep1's raw (a raw takes a label key once), and leaves rep2's raw without a label. The reader cannot check this
pairing itself: a table of another movie of the same size opens and reads. The binding's author establishes it,
from the table's intensity columns as above.

### Positions are microns, not pixels (measured)

The table states no unit, and both readings fall inside the 972 x 708 frame (x up to 646, y up to 620). By the
measurement above the positions are lengths in the unit of the movie's calibration, as TrackMate exports them:
with `pixel = position * 1.077622` (the header's XResolution, pixels per micron) the table's means are reproduced
to 0.1%; with the positions taken as pixels they are 3 to 4% off, and so is every other frame. A whole pixel index
is the pixel's centre (shifting the disc by half a pixel fits worse), so a row marks

    column = floor(POSITION_X * XResolution + 0.5),   row = floor(POSITION_Y * YResolution + 0.5)

with the resolutions of the movie's first IFD (1 where the file states none, which makes the positions pixels, as
TrackMate states them for an uncalibrated image). A row outside the frame is refused, with the spans in both
units.

### Ids from the Label

`Label` is a hand-given lineage name, not a number. Three forms occur, and any other is refused with the names
that do not fit:

- `ID<n>.<d>.<d>...` (`ID1.2`, `ID1.2.1`): a cell of lineage `n`, each `.1` or `.2` a daughter of the name before
  it. A daughter's first row is the frame after its mother's last, in all 113 cases of the tables.
- the same with `M` behind it (`ID1.2M`): that cell on a mitotic frame, its first frame after the division and its
  last ones before the next. `ID1.2` and `ID1.2M` never have a row on the same frame and together are a run of
  frames without a gap; the deposit's `live_imaging_analysis.R` groups them the same way.
- `ID<big number>` (`ID13271`): a spot left with TrackMate's default name, on one frame: the mother before a
  lineage's first division, or a daughter marked once after the last tracked one.

**A cell is a Label without its trailing `M`. The cells of the bound tables, sorted by their numbers compared one
by one (`ID1.1 < ID1.1.1 < ID1.1.2 < ID1.2 < ID2.1 < ID10.1 < ID13271`), are the ids 1, 2, 3, ...** The mapping
depends only on the set of names in the bound tables, not on the order of the rows or of the urls: 289 cells
for the two tables (186 from the first, 103 from the second; `ID1.1` is 1, `ID43998` is 289). To get a name
back from an id, sort the tables' names the same way. What an id does not carry: that a frame is mitotic, and
which cell is whose daughter; both are in the table.

Refused when the tables are read: a cell on two rows of one frame, two cells in one pixel of a frame (the error
names the tables and lines), a `FRAME` that is not a whole number, a position that is not a number. None occurs
in the tested tables.

## Limits

- Classic TIFF as ImageJ lays it out, uncompressed grey pages, frames with or without channels, no z.
- Plain URLs only (`io.read_many` takes no zip member).
- The points are positions of nuclei with a radius of 5 micron in the table; the label marks the centre pixel
  only. Only cells that were tracked are marked (the tables are sparse: at most 64 cells a frame).
- Which movie a table belongs to is the binding's to establish (above).
