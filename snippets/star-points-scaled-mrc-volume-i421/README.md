# star-points-scaled-mrc-volume-i421

Reads the points of one **STAR table** and marks them on the grid of a **3D MRC tomogram**, as a `zyx` instance
label of the tomogram's shape; and reads that tomogram itself, as the raw. For a label it does what
`star-points-mrc-volume-krokicki-89` does (the parser, the painting and the three required conventions are that
snippet's) and two things it cannot:

- **the table may be in voxels of another binning of the bound tomogram** (`scale`, required), with RELION's
  refined shifts `_rlnOriginX/Y/Z` taken off the coordinates or not (`origins`);
- **the id may come from a column** (`id_column`), so that the points of one filament share the filament's id.

And it reads the files of an **EMPIAR entry bound by its page**, `https://www.ebi.ac.uk/empiar/EMPIAR-<n>/`: a
binding's urls are on the record's hosts, the record of such an entry gives that page as its `download_url`, and
the page serves no file. That is why it reads the raw as well: `mrc-http-3` takes the file's own url, which is on
another host.

Written for EMPIAR-11709, a cryo-electron tomogram of a neutrophil's nucleus, deposited once, at bin 4, with
three tables:

```
Segmentation/Neutro_tomo087/tomo_087_dose-filt_deconv.mrc   2,654,209,024 B, float32, zyx 450 x 1440 x 1024
ribo_coord/run_data.star        55,036 B, 159 rows: ribosomes, in voxels of the unbinned (3.33 Å) reconstruction
fiber_coord/087_interpo1.star  178,802 B, 1,701 rows: points along 39 filaments, in voxels of the tomogram
fiber_coord/087_interpo2.star  140,057 B, 1,332 rows: points along 22 filaments, in voxels of the tomogram
```

```
_rlnCoordinateX #1 ... _rlnMicrographName #4 ... _rlnDetectorPixelSize #6 ... _rlnOriginX #14 _rlnOriginY #15 _rlnOriginZ #16 ...
 3414.000000  2340.000000   792.000000 087.tomostar 10000.000000     3.330000 ...   -10.699222   -10.699222    -7.699222 ...

_rlnCoordinateX #1  _rlnCoordinateY #2  _rlnCoordinateZ #3  _rlnHelicalTubeID #4  _rlnAngleTiltPrior #5 ...
  227.000000   673.339798   166.359375            1    14.034545    90.000000     1.401201     0.000000
```

A table holds positions, not voxels: it says where a centre was found, not which voxels the object covers.

## Urls

One of two forms. No globs in either.

**The page of an EMPIAR entry**, one url: `https://www.ebi.ac.uk/empiar/EMPIAR-<n>/`, the record's
`download_url`. The files are named by params, as paths in the entry: `volume` (the MRC) and, for a label,
`table` (the STAR table).

- The page is the web application's shell (31,941 bytes for EMPIAR-11709) and lists no file. It names the
  archive its files are served from, `public-archive-ftp-url="https://ftp.ebi.ac.uk/empiar/world_availability"`,
  and its entry, `empiar-id="EMPIAR-11709"`. The snippet fetches the page once an open, takes those two values
  from it and reads the files at `<archive>/<n>/<path>`, each path segment percent-encoded. A page without the
  two values, or of another entry, is refused with what it does say. The archive's address is not written in
  the snippet.
- **The job needs both hosts**: `www.ebi.ac.uk` for the page and the archive's (`ftp.ebi.ac.uk`) for the files.
  Without the second, the open is a `HostNotAllowed` that names it, which the harness reports as
  `host_not_allowed`.
- With `volume` alone the array is the volume's voxels (a raw). With `table` as well it is the label of that
  table's points on the volume's grid.
- A path the entry does not hold is refused with what the folder it leaves does hold, read from the archive's
  directory index (only then: an open that succeeds lists nothing):

  ```
  params.volume 'data/Neutro_087/Segmentation/Neutro_tomo087/tomo_087.mrc' is not a file of the entry:
  https://ftp.ebi.ac.uk/empiar/world_availability/11709/data/Neutro_087/Segmentation/Neutro_tomo087/ has no file
  'tomo_087.mrc'. It holds: 053_IF1.mrc, 053_IF2.mrc, 087_NE_erased.mrc, ..., tomo_087_dose-filt_deconv.mrc
  ```

  and a page bound without `volume` with what the entry's top folder holds (`11709.xml, data/`).

**The files themselves**: two urls in either order, told apart by their first bytes, the STAR table (text) and
the MRC volume (binary: its header has NUL bytes), for a label; or the MRC volume alone, for its voxels. Plain
URLs or zip members. `volume` and `table` are refused here. For a volume alone `mrc-http-3` is the snippet to
bind; this form of it exists because the code is the same.

For a label, of the MRC only the 1024-byte header is read (one range request of `io`'s 1 MiB block; a server
without Range has the file staged whole), for `nx, ny, nz` and the voxel size, and the table is read whole at
open.

## The table

STAR in RELION's layout: `#` comment lines, `data_<name>` blocks, `loop_`, one `_name [#n]` line per column, then
one row per point, its values separated by tabs or spaces (a value in quotes may hold spaces). Blank lines, a BOM
and CRLF line ends are accepted.

- The file must have **exactly one loop with the columns `_rlnCoordinateX`, `_rlnCoordinateY` and
  `_rlnCoordinateZ`**, found by name wherever they stand; other blocks and loops are passed over.
- Beside them only the columns a param names are read: `_rlnOriginX/Y/Z` (`origins`), the `id_column`, and
  `_rlnTomoName` or `_rlnMicrographName` (`tomogram`). Not the angles, not `_rlnHelicalTrackLength`, and not
  `_rlnDetectorPixelSize` and `_rlnMagnification`: nothing in a table is trusted to state the scale.
- When the loop has `_rlnTomoName` (or, without it, `_rlnMicrographName`) and its rows name more than one
  tomogram, the table is refused unless `tomogram` says which rows to paint.

## The array

**The volume** (no table): `zyx`, shape `(nz, ny, nx)`, the stored type, the header's voxel size, access `chunk`
(`file` where the server has no Range and the file is staged whole). It is read as `mrc-http-3` reads the same
file without params: modes 0, 1, 2, 6 and 12, both byte orders, the voxels after the extended header (`nsymbt`),
axis order 1 2 3 only; mode 0 is `uint8` in a file with the IMOD stamp (stored `value - 128` when its
signed-bytes flag is set) and `int8` without it. A read is one range request: the rows it asks for of one plane.

**The label** (a table):

- **Axes** `zyx`, shape `(nz, ny, nx)` of the MRC header, the shape `mrc-http-3` gives the same file. `uint16`
  (`uint32` when an id passes 65,535). Access `plane`: a plane costs no bytes once the table is read, so the
  harness can search a whole plane for a point. `read` paints the region it is asked for and keeps nothing.
- **Values.** 0 for background. Without `id_column` a point holds its **1-based row number** in the loop (ids
  restart in every file, and stay the table's row numbers when `tomogram` leaves rows out). With `id_column` it
  holds **the whole number its row has in that column**, so every point of filament 7 is 7. Background means "no
  point here": with `radius` 0 a filament is a row of single voxels, about one every third voxel along it in
  the tested tables, and not a connected line.
- **Voxel size**: the MRC header's (cell / m, Å to nm), as `mrc-http-3` reports it for the raw; `None` when the
  header's cell is 0. `scale` does not change it: the label is on the volume's grid.

## Where a point goes

With `C` a coordinate, less the row's `_rlnOrigin` on that axis when `origins` is `subtract`:

```
column  x = floor((C_x - first_voxel) * scale + 0.5)
row     y = floor((C_y - first_voxel) * scale + 0.5)     y_origin last_row:     ny - 1 - that
section z = floor((C_z - first_voxel) * scale + 0.5)     z_origin last_section: nz - 1 - that
```

`C - first_voxel` is an index into the table's own grid; times `scale` it is a position among the volume's
voxels, whole numbers being voxel centres, and the point goes to the nearest voxel (.5 goes up). With `scale` 1
this is `star-points-mrc-volume-krokicki-89` exactly. Rows and sections are those of the MRC as stored, i.e. of
the array `mrc-http-3` returns.

## Params, and how each is chosen

None needs `harness describe`.

- `volume`, `table`: only with an entry's page as the url. The paths of the MRC volume and of the STAR table in
  the entry, folders divided by `/`, as the entry's file tree and the record's `layout` and `path_pattern` give
  them (`data/Neutro_087/ribo_coord/run_data.star`). `volume` is required there; `table` makes the array the
  label. A path that is missing or wrong gets the error above, which lists the folder.

The rest are a label's, and refused for the volume itself. Four are **required for a label**, because a STAR
table states none of them and **each wrong choice still gives a label of the right shape**, misplaced, mirrored
or a voxel off. The binding decides them on the data and says how in its `reasons`. `snippet.yaml` cannot
declare them required, since a binding of the volume has none of them: the snippet refuses a label without
them, and a value that is not one of the choices, with an error that lists the choices.

- `scale` (> 0): voxels of the bound volume per unit of the table's coordinates. `1` for a table in the volume's
  voxels, `0.25` for a table in voxels of the unbinned reconstruction on a bin 4 volume. Take the binning from
  the deposit (its paper, the pixel size in its file names) and check it on the data. A scale too large is
  refused at open, and the error gives each coordinate's range and the largest scale that holds them all:

  ```
  .../ribo_coord/run_data.star: 159 of its 159 points lie outside the 1024 x 1440 x 450 voxels (x, y, z) of
  .../tomo_087_dose-filt_deconv.mrc with scale 1 and first_voxel 0, the first row 1 on line 27: X 3414, Y 2340,
  Z 792. The table's X runs from 1500 to 4044, Y from 1362 to 5304, Z from 612 to 1182, so no scale above 0.2532
  holds them all. Either the table is in voxels of another binning of this volume (scale = the volume's voxels
  per table voxel: 0.25 for an unbinned table and a bin 4 volume), or it is of another tomogram, or first_voxel
  is wrong
  ```

  A scale too small is **not** refused: the points fall inside the volume, in the wrong places. Only the raw
  tells: average it around the marks (below); the right scale shows the structure and any other is flat.
- `first_voxel`: `0` or `1`, the coordinate of the first voxel the table counts, in the table's unit. The two
  readings are `scale` voxels apart: one voxel for a table in the volume's voxels, a quarter of one at 0.25,
  where it decides little. Measure it as below, or take it from the program that wrote the table.
- `y_origin`: `first_row` or `last_row` (`row = ny - 1 - index`); `z_origin`: `first_section` or `last_section`.
  Decide them by averaging the raw around the marks both ways: the right way shows the structure, the other is
  flat.
- `origins`: `ignore` or `subtract`. **Required when the table has `_rlnOriginX`, `_rlnOriginY` and
  `_rlnOriginZ`**, the shift RELION (up to 3.0) refined for each row, in the pixels of its coordinates; the open
  error says so and gives the columns' ranges. `subtract` marks `coordinate - origin`, RELION's refined centre;
  `ignore` the coordinate as picked. On a table without the three columns `subtract` is refused and `ignore`
  changes nothing.
- `id_column` (optional): a column of whole numbers from 1 that names the object of each row, e.g.
  `_rlnHelicalTubeID`. A name the table does not have is refused with the table's columns; a value that is not a
  whole number from 1 (0 is the background) is refused with its line.
- `radius` (optional, voxels of the volume, default 0). `r > 0`: every voxel within `r` of a point's voxel holds
  its id, a ball `2r + 1` voxels across cut at the volume's faces; a voxel in reach of several points takes the
  nearest, the lower id of two equally near. With `id_column` and a radius above half the spacing of a
  filament's points the balls join into a tube. The table gives positions and **no size**, so this is the
  binding's choice of a mark, not a segmentation.
- `tomogram` (optional): for a table with rows of several tomograms, the name whose rows are painted. The error
  of a table that needs it lists the names with their row counts.

## Refused, at open

The whole table is checked at open; each error names the file and the line.

- **A point outside the volume** after `scale` and `first_voxel` (above).
- A table with `_rlnOriginX/Y/Z` and no `origins`; `origins: subtract` without the three columns.
- An `id_column` the table does not have, or a value in it that is not a whole number from 1 to 4,294,967,295.
- No loop, or more than one, with the three coordinate columns: the error lists every loop of the file with its
  block, line, row count and columns (a table with only `_rlnCenteredCoordinateXAngst` and its like is refused
  this way). A column named twice.
- A row whose number of values is not the loop's number of columns; a coordinate or an origin that is not a
  finite number; text outside any loop; a table that is not UTF-8 text or is over 256 MiB.
- Rows of several tomograms without `tomogram`; a `tomogram` the table does not have, or one given for a table
  with no name column.
- Urls that are not an entry's page, or one MRC, or one text file and one MRC; an MRC whose mode is not 0, 1,
  2, 6 or 12 or whose axis order is not 1 2 3 (what `mrc-http-3` reads); for the volume itself, a file shorter
  than its header says.
- With an entry's page: no `volume`; a `volume` or `table` that is not a file of the entry (a folder, a name its
  folder does not list); a `table` that is not text or is over 256 MiB, refused on its first 1024 bytes and its
  length; a page that does not name the entry and its archive. Without one: `volume` or `table` given.
- A label's param on a binding without a table.

## Binding it

One label per table, `pairs_with` its tomogram's raw, `segmentation_type: instance` (the binding schema has no
points type). Two tables of one raw need two label keys, and their ids are not comparable (each table of the
tested deposit numbers its filaments from 1).

```yaml
raw:
  - snippet: star-points-scaled-mrc-volume-i421
    urls: [https://www.ebi.ac.uk/empiar/EMPIAR-11709/]
    params: {volume: data/Neutro_087/Segmentation/Neutro_tomo087/tomo_087_dose-filt_deconv.mrc}
labels:
  - snippet: star-points-scaled-mrc-volume-i421
    urls: [https://www.ebi.ac.uk/empiar/EMPIAR-11709/]
    params: {table: data/Neutro_087/ribo_coord/run_data.star, volume: <the raw's>, scale: 0.25, ...}
```

Where the record's hosts include the files' own, the urls can be the files (`urls: [<table>, <volume>]`), with
the raw on `mrc-http-3`.

## Known limits

- **The source a crop records is the page.** The harness records the validators of a binding's urls; with an
  entry's page those are the page's (its length; it sends no ETag and no Last-Modified), not the MRC's or the
  table's. A file replaced in the archive is not noticed through them. `harness fetch` likewise stages the page
  and not the files, so a job without the archive's host cannot read from the cache.
- **Only the EBI page** `https://www.ebi.ac.uk/empiar/EMPIAR-<n>/` (with or without the last `/`) is taken as an
  entry, and only as far as it states `empiar-id` and `public-archive-ftp-url`; a changed page is refused, not
  guessed around. A path is one file: no zip member inside the entry, no glob.
- **The volume's mode 0 without the IMOD stamp is `int8`**, as MRC2014 says; `mrc-http-3`'s `mode0: uint8` for a
  file of unsigned bytes is not here. No extended-header parsing, axis order 1 2 3 only.
- **About one voxel.** A mark is the voxel nearest the table's position; no param moves one axis alone. On the
  tested data the raw's density sits up to about one voxel from the marks on one axis of each table (x for the
  ribosomes, y for the filaments; "Tested on" has the figures), which no choice of `first_voxel` removes.
- **Binning is plain scaling**: index × `scale`, a table voxel's centre staying a centre. A volume binned by
  averaging blocks of `1/scale` voxels has its centres `(1 - scale) / 2` of a voxel lower (0.375 at bin 4); the
  tested raw fits plain scaling better (below), and the difference is under half a voxel.
- `scale` is one number for the three axes, and a product of floats: a position within rounding error of a
  half-voxel boundary may go either way (0.25, 0.5 and 1 are exact).
- `origins` knows only `_rlnOriginX/Y/Z` in the coordinates' pixels (RELION up to 3.0). `_rlnOriginXAngst` and
  its like (RELION 3.1 on, in Å) are not read and not asked about; a table whose particle images were binned
  against its coordinates has origins in another pixel, which no param states.
- A filament is its points: nothing is drawn between them, and a point's order along its filament is not kept.
- Two points in one voxel: the lower id keeps it. Not seen in the tested tables (159, 1,701 and 1,332 points
  mark as many voxels).
- A point just outside the volume refuses the whole file; there is no param to drop it.
- Only positions: orientations, scores and track lengths are dropped.
- STAR beyond what these programs write is not read: `;` multi-line values, `save_` frames, a quote inside a
  quoted value.
- Only an MRC gives the grid. One table and one volume per label.
- `first_voxel: 1`, `last_row`, `last_section`, `origins: ignore`, `radius`, `tomogram` and scales other than 1
  and 0.25 were tested on synthetic files and by reading the tested tables with them; the published binding
  uses none of them.
- The points are kept in memory and a read looks at each point near its region, in a Python loop: fine for the
  thousands of points a tomogram has, slow for millions.

## Tested on

`examples/empiar-11709-neutrophil-nuclear-concave-tomogram.yaml`: every array's url is the entry's page,
`https://www.ebi.ac.uk/empiar/EMPIAR-11709/`, the record's `download_url` and its only host; the files are read
from `https://ftp.ebi.ac.uk/empiar/world_availability/11709/`, which the page names. The tomogram (`volume`
alone) and three labels,

| label | table | params beside `first_voxel: 0`, `first_row`, `first_section` | points | ids | sections |
|---|---|---|---|---|---|
| `unknown-ribosome-points` | `run_data.star` | `scale: 0.25`, `origins: subtract` | 159 | 1 to 159 | 158 to 297 (85) |
| `unknown-filament_interpo1-points` | `087_interpo1.star` | `scale: 1`, `id_column: _rlnHelicalTubeID` | 1,701 | 1 to 39, 38 to 47 voxels each | 160 to 298 (139) |
| `unknown-filament_interpo2-points` | `087_interpo2.star` | `scale: 1`, `id_column: _rlnHelicalTubeID` | 1,332 | 1 to 22, 36 to 117 voxels each | 169 to 290 (122) |

The measurements below were made on the first head of this pull request, whose binding gave the files' own
urls and read the raw with `mrc-http-3`. They hold for this one: the three labels opened through the page have
the same points, ids and voxels as opened from the two urls, and that form reads as it did (see "This head").

Sections 140 to 309 of the tomogram (1,002,700,800 B, by range; every point lies in sections 158 to 298) and
the same sections of `087_ribo.mrc`, the deposit's ribosome-only density map on the same grid, were fetched
once, and each label read whole through this snippet. Density is dark in this tomogram: the slab's standard
deviation (sd) is 278.7 about a mean of -1.0.

**Ribosomes (`run_data.star`).** Figure: the raw's mean within 6 voxels of a mark minus its mean at 14 to 20
voxels, in sd, over the marks at least 22 voxels inside the slab.

- **`scale: 0.25`.** The paper's 3.33 Å tilt-series pixel and bin 4 tomogram (the record's 1.332 nm) say 1/4;
  the table's file names say `..._3.33A.mrc`; the coordinates fit 1024 x 1440 x 450 voxels only below 0.2532
  (the error above). On the raw, with `origins: subtract`:

  | scale | 0.25 | 0.2525 | 0.245 | 0.24 | 0.2 | 1/6 (the coordinates are multiples of 6) |
  |---|---|---|---|---|---|---|
  | figure | **-1.55** | -0.04 | +0.01 | +0.05 | -0.02 | +0.04 |

- **Frame: no mirror, no swap** (`y_origin: first_row`, `z_origin: first_section`), scale 0.25, origins
  subtracted, 143 marks:

  | read as | figure |
  |---|---|
  | as stored | **-1.55** |
  | y mirrored | +0.01 |
  | z mirrored | -0.18 |
  | y and z mirrored | +0.02 |
  | x mirrored | +0.01 |
  | x and y swapped | -0.01 |
  | 159 random voxels, 20 draws | -0.06 to +0.05 |

  The averaged ribosome is a dark ball about the mark: -1.83 sd within 2 voxels, -1.50 at 4 to 6, -0.57 at 8 to
  10, nothing beyond 12 voxels (16 nm; a ribosome is about 25 nm across). The raw at the 159 marked voxels
  averages -1.87 sd, below the mean at 96 % of them.
- **`origins: subtract`.** The shifts reach 27 table pixels, 7 voxels. The centre of mass of the density within
  9 voxels of each position, read three ways:

  | origins | raw: figure | raw: rms distance of the density from the position | `087_ribo.mrc`: the same | map value at the marked voxel |
  |---|---|---|---|---|
  | ignored | -1.54 | 1.61 voxels | 1.53 | median 0.82, above 0.5 at 96.9 % |
  | **subtracted** | -1.55 | **1.22** | **0.91** | median 0.90, above 0.5 at 99.4 % |
  | added | -1.12 | 2.09 | 2.71 | |

  The figure over a 6-voxel ball cannot tell the first two apart; the positions can.
- **`first_voxel: 0`, weakly.** At scale 0.25 the two readings are a quarter of a voxel apart. The raw's density
  sits at (z, y, x) = (-0.07, -0.24, +0.46) ± (0.04, 0.05, 0.06) voxels from the positions read with 0 (157
  particles), so at (+0.18, +0.01, +0.71) from those read with 1: 0 is nearer (0.52 against 0.73 voxel), and
  nearer than block-averaged binning (0.90). This does not show which the writing program meant.
- **The x residual.** That centre of mass is pulled toward the window's centre. A second measure: the deposit's
  own map sits at (-0.33, -0.36, -0.36) ± 0.03 from the positions, and the raw correlates best with the map
  shifted by (+0.39, +0.26, +1.49) ± (0.11, 0.07, 0.06) (139 particles, mean correlation 0.52), which puts the
  raw's density at about (+0.1, -0.1, +1.1) from the positions. So in x the ribosomes lie between half a voxel
  and one voxel above their marks (0.7 to 1.5 nm of a 25 nm particle), for a reason not found; z and y agree
  within a quarter of a voxel. The map is not evidence for the raw: it is offset from it by more than a voxel
  in x.
- Row 1 (`3414 2340 792`, origins `-10.699 -10.699 -7.699`) is position (856.17, 587.67, 199.92) and marks
  (z, y, x) = (200, 588, 856).

**Filaments (`087_interpo1.star`, `087_interpo2.star`).** Figure: mean within 2 voxels of a mark minus mean at 8
to 14 voxels, in sd.

| read as | interpo1 (1,624 marks) | interpo2 (1,315 marks) |
|---|---|---|
| as stored, `scale: 1` | **-1.51** | **-1.19** |
| y mirrored | -0.08 | -0.03 |
| z mirrored | -0.18 | -0.08 |
| y and z mirrored | 0.00 | -0.04 |
| x mirrored | +0.01 | -0.01 |
| x and y swapped | -0.02 | -0.02 |
| random voxels, 10 draws | -0.01 to +0.03 | -0.04 to +0.03 |

- The mean section around interpo1's marks is a dark ring about 9 voxels (12 nm) across with a lighter middle:
  a tube seen end on (its filaments run 8° to 21° from z; interpo2's 15° to 90°). The raw at the marked voxels
  averages -1.30 sd (interpo1) and -1.10 sd (interpo2), below the mean at 94 % and 93 % of them.
- **`first_voxel: 0`.** For each point the centre of mass of the density within 7 voxels of the filament's axis
  was taken, and one fixed offset fitted to their parts across the axis (a point says nothing along its
  filament). Density minus position, (z, y, x), read with 0:

  | table | offset | distance with 0 | with 1 |
  |---|---|---|---|
  | interpo1 | (-0.39, -0.73, +0.05) ± (0.10, 0.02, 0.01) | 0.83 voxel | 1.24 |
  | interpo2 | (-0.17, -0.44, -0.06) ± (0.03, 0.03, 0.02) | 0.48 | 1.37 |

  0 is nearer on both and exact in x; in y the density lies half to three quarters of a voxel below the marks,
  which neither value removes. Interpo1's z is the weakest figure: its filaments run nearly along z.
- **`id_column: _rlnHelicalTubeID`**: interpo1's rows are of tubes 1 to 39 in turn, interpo2's of tubes 1 to 22;
  the label has those ids, each on as many voxels as the tube has rows. What sets the two tables apart was not
  found (the maps `053_IF1.mrc` and `053_IF2.mrc` were not opened).

**This head** (the page as the url, the raw read here), with the job granted `www.ebi.ac.uk` and
`ftp.ebi.ac.uk`:

- **The raw against `mrc-http-3`** on the tomogram's own url: the same axes, shape `(450, 1440, 1024)`,
  `float32`, voxel size and access, and the same values on 6 regions (a 256 x 256 box of section 225, the first
  and last rows of the first and last sections, stepped and reversed slices, single rows and columns), through
  the page and from the file's url. An empty range of sections is an empty array here and an error there.
- **The labels through the page against the two urls**: for the three tables the same shape, dtype, points and
  ids (159 / 159, 1,701 / 39, 1,332 / 22) and the same voxels on 5 whole sections each.
- **The two-url label against the first head's code**, on the three real tables: 384 bindings (scale, first
  voxel, both mirrorings, origins, id column, radius 0 and 2, both url orders) open and read alike, and 722 are
  refused with the same words.
- **Errors, on the real entry** (about 50 kB in all): no `volume`; a `volume` and a `table` that the folder does
  not list, with the folder's names; a folder given as either; the volume given as the table (refused on its
  first bytes and length, nothing more read) and the table as the volume; a label's param without a table; a
  label without `scale`; `volume` with the files' own urls; a page with a file as second url; the page of an
  entry that does not exist. With `www.ebi.ac.uk` alone, `smoke` reports `host_not_allowed: ftp.ebi.ac.uk`.

**Harness.** `smoke` ok from an empty cache, 2,502,988 bytes fetched (the page, two 1 MiB blocks of the MRC, its
header and the raw's patch, and the three tables whole); its three warnings are the label dtype, which the record
gives as `unknown`. `crop --n 4` with seeds 1 and 2 made 4 crops each (7 and 6 draws rejected as unlabelled), the
same crops as the first head's. Of the 8, 4 hold marks
in `labels/*.png` (16-bit): section 257 tubes 15 and 30 of interpo1 and 1 and 2 of interpo2; section 200 tubes
3, 6, 9 of interpo2; section 248 tubes 15, 22, 31, 38 of interpo1 and 1, 5, 7, 18, 22 of interpo2; section 245
tube 18 of interpo2; one voxel each. No crop met a ribosome: 159 voxels of the volume. Each `crop.json` names the
page as its source, with the page's validators (size 31,941, no ETag). `verify` reports only `crop.json has no
licence`: the Record block of the issue has no licence field.

**Synthetic files, this head** (behind a stand-in for `io`; not part of this directory, since a snippet PR adds
nothing outside it): 28 volumes, modes 0, 1, 2, 6 and 12, both byte orders, with and without an extended header,
mode 0 with the IMOD stamp (signed and unsigned bytes) and without, each read on 9 regions with the same result
as `mrc-http-3` and as the values written; an index out of range; a server without Range (access `file`); a file
shorter than its header says; an unread mode and axis order. An entry's page with and without its last `/`, a
path with a space, the volume and a label (ids from a column, scale 0.25) with one page fetch and no listing;
every path error above; a page without the two values and one of another entry; a file its folder lists but the
server does not give, and an archive that lists nothing (the open's own error both times); the page's host and
the archive's host not granted (`HostNotAllowed`, passed on).

**Synthetic files, first head** over the harness's local range server (47 tests): the whole array and any region
(ints, slices, steps, reversed, empty) against an
independent painting, for radius 0, 1, 2, 5 and 50 and the four mirrorings; scales 0.25, 0.5, 1/6, 1.5 and 2
with `first_voxel` 0 or 1; scale 1 against the older snippet's rule; the first two rows of `run_data.star` with
origins ignored and subtracted; `id_column` with ids out of order, a tie between two tubes, an id above 65,535;
both url orders; BOM, CRLF, spaces for tabs, unnumbered columns and a missing final newline; other blocks and
quoted values; `tomogram`; a table without rows; a big-endian header with a voxel size; a volume of which one
block is fetched; stored and deflated zip members; and every error named above. They were not run again on this
head, whose table parser and painting are unchanged.

**Not bound.** The 11 per-structure maps of the deposit are float density maps without a documented threshold.
This snippet would read one as a float volume, which is not a label; it thresholds nothing.

The header of this tomogram gives a cell of 1024 x 1440 x 450 Å for as many voxels, so the raw and these labels
report 0.1 nm, a value its writer left unset; the record's 1.332 nm is the paper's.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
