# mrc-em-motl-tomogram-rows-i407

Reads cryo-electron tomograms stored as **MRC** (or as **EM**, the TOM toolbox format) from a plain URL or a zip
member, and **the rows that an EM motive list holds for one tomogram** as a label on that tomogram. Written for
`empiar-12795-psd95-synapse-cryoet`, whose one motive list holds the membrane points of 34 tomograms together:
`mrc-em-zip-member-krokicki-127`, from which the volume reader and the marks are taken, paints a list whole on
one volume and so refuses it.

| urls | what comes back |
|---|---|
| one: an MRC or EM volume | the volume, `zyx`, in the file's dtype |
| two, in either order: an EM motive list and ONE MRC or EM volume its positions are in | that volume's label: `zyx` instance ids on its grid (uint16; uint32 for a list of more than 65,535 rows), 0 background |

Which format a file is, and which of two urls is the list, is read from the headers, never from the names.

## Volumes

As in `mrc-em-zip-member-krokicki-127`, unchanged:

- **Access.** `io.open` first: a plain file on a server with Range, or a stored zip member, is read by range
  (`access: chunk`), rows `y0..y1` of one plane per read, columns cut in memory. A deflated member raises
  `NeedsFetch` and is staged whole once with `io.fetch` (`access: file`). Only the header is read at open.
- **MRC.** `nx, ny, nz`, `mode`, `mx, my, mz`, cell, `mapc/mapr/maps` (1 2 3, or 0 0 0 for an unset one),
  `nsymbt`, `MACHST` for the byte order, the IMOD stamp. Modes 1 → int16, 2 → float32, 6 → uint16, 12 → float16;
  mode 0 → uint8 with the IMOD stamp (stored + 128 when its signed-bytes flag is set), int8 without. Data starts
  at `1024 + nsymbt`. Voxel size is cell / `m` in nm, `None` when a cell dimension is 0.
- **EM.** A 512-byte header: byte 0 the machine (6 PC little-endian; 0, 3, 5 big-endian), byte 3 the data type
  (2 int16, 4 int32, 5 float32, 9 float64), three int32 sizes at byte 4, then the values, x fastest.
  `voxel_size_nm` is `None`.

## Motive lists

A motive list is an EM file with `nx = 20`, `nz = 1` and a float type: `ny` rows of 20 values. The columns, as
TOM/AV3 count them from 1 and as the deposit's `12795.xml` names them: 2 dataset number, 3 tomogram number,
6 index of the feature in its tomogram, 8-10 x, y, z in the full tomogram, 11-13 shift found by subvolume
alignment, 20 class number.

- **Rows of the volume.** Kept are the rows whose column 2 equals `dataset` and whose column 3 equals `tomogram`.
  Each comes from its param, or else from the volume's file name: the numbers of `D<dataset>_TS_<tomogram>` in it
  (`D01_TS_06_aligned.rec` is dataset 1, tomogram 6). A list whose rows all have the same value in a column needs
  no number for it, so a list of one tomogram is read whole on any file name. `feature` and `class_number` keep
  one value of column 6 and of column 20 among those rows.
- **Position → voxel.** `voxel = floor(position + 0.5) - 1` on each axis: positions count from 1 (a motive list
  is a MATLAB table), in the stored order of the volume, nothing mirrored. With `shifts: true` the position is
  columns 8-10 plus columns 11-13. Columns 14-16 and the angles (17-19) are not read.
- **Mark.** A kept row marks its voxel with its id, **the row's number in the whole list, from 1** (not its
  number among the kept rows), so the labels of two tomograms never share an id and an id leads back to the row.
  With `radius` r every voxel within r voxels is marked too; a voxel in reach of several rows takes the nearest,
  the lower id of two equally near. Each voxel is decided alone: any region reads as the same voxels of the
  whole array.
- **Grid.** Shape and voxel size are the volume's, from its header; no voxel of it is read. The list is read
  once at open (80 bytes a row; 23 MB here, cached by `io` after the first label). `access: plane`.
- A kept row outside the volume is refused at open, never dropped: the error gives the count, the first row and
  the span of the positions.

## Params

All are for the label (two urls); a volume (one url) takes none and says so.

- `dataset`, `tomogram` (optional ints): the volume's numbers in columns 2 and 3. **How to choose:** leave them
  out when the file is named `D<dataset>_TS_<tomogram>…`. Otherwise bind without them once: the error lists the
  dataset and tomogram numbers the list holds, and the dataset's documents say which file is which.
- `feature` (optional int): one value of column 6. **How to choose:** bind with a value the list cannot have
  (`feature: 0`); the error lists the values the tomogram's rows have, with the number of rows of each. What a
  feature is comes from the dataset (here feature 1 and 2 are the two membranes of a synapse, see below).
- `class_number` (optional int): one value of column 20, chosen the same way (`class_number: 0` lists them).
- `shifts` (optional bool, default false): add columns 11-13 to the position. **How to choose:** measure it. The
  mean of the tomogram at the positions (in standard deviations of the tomogram; the marked structures are dark)
  with and without the shifts; the darker reading is the one on the density. It differs between lists: the
  ArtiaX lists of zenodo 7116187 lie on their particles unshifted (-0.69 → -0.13 with the shifts added), this
  dataset's list lies on its membranes shifted (below).
- `radius` (optional int ≥ 0, default 0): the list states a position and no size, so the ball is the binding's
  choice, from the size of what a row marks divided by the voxel size.

What the errors list (`harness smoke` shows them; no other tool is needed):

- a volume the list has no row of: `… holds no row of dataset 0 tomogram 1 (columns 2 and 3 of the list;
  dataset from the volume's file name, tomogram from the volume's file name), so it gives no label for
  …/D00_TS_01_aligned.rec. It holds the rows of 34 tomograms, dataset 1: tomograms 2, 3, 4, 5, 6, 7, 9; dataset 2: tomograms 1, 3, 4, 6, 7, 10, 15, 16, 17;
  dataset 3: tomograms 2, 4, 5, 8, 10, 12, 13, 14; dataset 4: tomograms 2, 3, 4, 5, 8, 9, 10, 11, 12, 14: bind a
  label for those volumes only, …`;
- a file name without the numbers, on a list of several tomograms: the same list, and `set params.dataset and
  params.tomogram`;
- a feature or class the rows do not have: `no row of dataset 1 tomogram 2 has params.class_number = 2 in column
  20 (the class number); the 4831 rows of dataset 1 tomogram 2 have there: 1 (4831 rows)`;
- rows outside the volume: `2 of the 17376 rows of dataset 3 tomogram 14 lie outside the 960 x 928 x 357 voxels
  (x, y, z) of …, the first row 151872 at x 700.355, y 649.02, z 0.0546923 (columns 8-10 plus the shifts of
  columns 11-13; positions count from 1); the positions of these rows span … Without params.shifts the positions
  are read unshifted. …`;
- one url that is a motive list, two urls that are not one list and one volume, a file that is neither format:
  what each file is (sizes, type, the header codes read, its first 16 bytes).

Lists are cut at 60 values, with the number left out.

## What was measured on EMPIAR-12795

`ultrafresh_synapse_segmentations_motl.em`: 20 x 292,789 float32, "coordinates of PreSM and PoSM segmentations
of ultrafresh synapses" (`12795.xml`).

- **Which tomogram.** Columns 2 and 3 take 34 pairs of values, in datasets 1-4. Each pair has its file
  `D<dataset>_TS_<tomogram>_aligned.rec` among the 93 deposited, and every unshifted position of each pair lies
  inside that file's voxels (34 headers read; x up to 932.5 of 960, z up to 346.2 of 363 in D02_TS_03). The files
  `D00_*` (14) and `D05_*` (27) and 18 others have no row. Columns 5 and 7 (running tomogram number, 1-41) say
  the same as 2 and 3 and are not read.
- **Which membrane.** Column 20 does not split the rows (292,745 of class 1, 44 of class 2). Column 6 does: every
  tomogram has features 1 and 2, two sheets facing each other 30-36 voxels apart (D01_TS_02, D01_TS_06, D03_TS_12,
  D04_TS_14). Looked at on planes that cut the cleft edge-on, with the points drawn in two colours: in D01_TS_06,
  D03_TS_02, D04_TS_03 and D04_TS_10 feature 1 lies on the membrane of the compartment that holds the synaptic
  vesicles (presynaptic) and feature 2 on the membrane across the cleft (postsynaptic). The other 30 were not
  judged; in several the membranes lie in the plane, where the missing wedge hides them.
- **Frame and shifts**, D01_TS_06 (960 x 928 x 170, 3,360 rows), mean of the tomogram at the positions in
  standard deviations:

  | as read (unshifted) | x mirrored | y mirrored | x ↔ y | moved 40 voxels (x, y) | + shifts 11-13 | - shifts |
  |---|---|---|---|---|---|---|
  | -0.78 | -0.02 | -0.12 | -0.04 | -0.18, -0.12 | **-1.08** | -0.51 |

  Along the line from each point to the facing membrane, the darkest point of the mean profile is -1.08 unshifted
  and -1.80 shifted for feature 1, -1.36 and -1.63 for feature 2, 1 to 4 voxels from the point on the cleft side:
  the shifts move the points onto the bilayer. On three planes of each of the 34 tomograms the shifted positions
  are darker than the unshifted in 29 (median -0.55 against -0.16); the other five have their membranes in the
  plane. z mirrored is -0.55 on D01_TS_06 (a synapse is roughly symmetric in z), so z rests on the edge-on views.
- **Counting from 1 or 0** cannot be told here: -0.781 at `position - 1`, -0.786 at `position`. The snippet keeps
  the convention `mrc-em-zip-member-krokicki-127` measured on particle lists.

## Known limits

- **A label is a set of marks**, balls of one radius around sample points, not a segmentation. Ids are row
  numbers; the rows of one membrane are not one object in the label. A mask is `label > 0`.
- Two rows at one voxel (D04_TS_14 lists every position twice) leave one id there, the lower.
- `shifts` trusts every row's shift: 161 rows of this list have a shift above 10 voxels (40 of them -32, an
  alignment at its limit) and are marked where the shift puts them. A shifted row that leaves the volume stops the
  open; the binding then reads that volume unshifted (D03_TS_14 here).
- Rows are chosen by equality on columns 2, 3, 6 and 20 only. Columns 1 (score), 4, 5, 7, 14-19 are not read, and
  the file-name rule is `D<digits>_TS_<digits>`; any other naming needs the two params.
- Positions are taken as counted from 1 for every list. A list written from 0 would sit one voxel high.
- **EM**: pixel size not read; types 1 (byte) and 8 (complex) and machine codes other than 0, 3, 5, 6 refused.
  **MRC**: no `mode0` param (an un-stamped mode 0 file of unsigned bytes reads as int8: use `mrc-http-3`), no
  extended-header parsing, no complex modes. A read with a step on `y` fetches every row between the first and
  the last asked for.
- Tested on real files: MRC mode 0 with the IMOD stamp, MRC mode 2, and the one motive list (machine 6, float32).
  EM volumes, the other modes and a deflated zip member are covered by synthetic files only, as is `dataset` /
  `tomogram` by param.

## Example

`examples/empiar-12795-psd95-synapse-cryoet.yaml`: all 143 tomograms as raw (93 ultra-fresh `.rec`, 50 in-tissue
`.mrc`) and, for each of the 34 tomograms the list holds, two labels: `feature: 1` as
`unknown-presynaptic_membrane-points` and `feature: 2` as `unknown-postsynaptic_membrane-points`, with
`shifts: true` and `radius: 2` (D03_TS_14 without shifts).

- `harness smoke` on the example: **ok**, no errors; 143 raw arrays and 68 labels opened, 173,370,000 bytes
  fetched (the 23 MB list once, a header and a patch of the rest). Raw `zyx` `[121..323, 927, 959]` uint8 (the 14
  `D00_*`), `[140..450, 928, 960]` float32 (the 79
  `D01_*`-`D05_*`); in-tissue float32, `[180..693, 1024, 1024]` (43 files) and `[247..507, 928, 960]` (7 files);
  each label has its raw's shape, uint32. 82 warnings, all dtype: the 14 `D00_*` raws (`uint8 is not the
  record's ['float32', 'int8']`, the IMOD signed-bytes rule) and the 68 labels (the record gives the table's
  float32). The first full run stopped on `ProxyError: 502 Bad Gateway`, the sandbox proxy's transient answer the
  issue reports; the rerun passed.
- The read that failed before: the list with `D00_TS_01_aligned.rec` is refused with the 34 tomograms the list
  holds (above), and `D01_TS_02_aligned.rec` opens with its 4,831 rows (3,376 of feature 1, 1,455 of feature 2).
- `harness crop --n 4`, `verify`, `preview` on four of the raws (D00_TS_01, D01_TS_02, D01_TS_06, an in-tissue
  tomogram) with their four labels: 4 crops, no errors from the crop; one crop lies on labelled planes
  (D01_TS_02, z 257: a row of marks along the membrane trace). `verify`'s only finding is `crop.json has no
  licence`, because the record block of the issue carries no `license`.
- Looked at: planes of D01_TS_06, D03_TS_02, D04_TS_03 and D04_TS_10 with the shifted points of the two features
  in two colours. The points follow the two dark membrane lines of the synaptic cleft, feature 1 on the side with
  the vesicles.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
