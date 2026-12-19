# ndjson-points-mrc-volume-outside-i634

A label only. Reads the points of one **CryoET Data Portal points file** and marks them on the grid of the **MRC
tomogram** they were placed on, as a `zyx` instance label of the tomogram's shape. It reads what
`ndjson-points-mrc-volume-krokicki-35` reads, the same way (same voxel for a point, same ids, same `radius`), and
supersedes it for one case that snippet refuses: **a file with points just outside the tomogram**. Written for
deposition 10337 (portal dataset 10456), whose one annotated run has

```
10456/25jul29a_Position_3/Reconstructions/VoxelSpacing14.985/
  Tomograms/101/25jul29a_Position_3.mrc                        float32, zyx 394 x 1011 x 1011, 1.4985 nm
  Annotations/103/cytosolic_ribosome-1.0_orientedpoint.ndjson  2300 points, all inside
  Annotations/104/microtubule-1.0_orientedpoint.ndjson         2366 points, 2 outside
```

A points file is one JSON object per line:

```
{"type": "orientedPoint", "location": {"x": -3.2358162033759443, "y": 858.7679024517322, "z": 159.55840518659312}, "xyz_rotation_matrix": [[-0.3158, 0.8120, 0.4908], [1.1e-16, 0.5173, -0.8558], [-0.9488, -0.2703, -0.1634]]}
```

The microtubule file is filaments sampled every 4.4 voxels along their length, and the first filament starts past
the face `x = 0` of the volume: line 1 is at `x = -3.24` and line 2 at `x = -1.08`, line 3 at `x = 1.08` is the
first inside. A points file holds positions, not voxels: where something was picked, not which voxels it covers.

## Urls

Two, in either order, told apart by their first bytes: the points file (text that starts a JSON object, or an
empty file) and the MRC tomogram of the same run and voxel spacing, normally the URL of the raw the label pairs
with. Plain URLs or zip members; no globs. Of the MRC only the 1024-byte header is read (one range request of
`io`'s 1 MiB block; a server without Range has the file staged whole), for `nx, ny, nz` and the voxel size. The
points file is read whole at open (0.8 MB each here). The raw is bound with `mrc-http-3`.

## The array

- **Axes** `zyx`, shape `(nz, ny, nx)` of the MRC header, the shape `mrc-http-3` gives the same file. `uint16`
  (`uint32` from 65,536 points). Access `plane`: a plane costs no bytes once the file is open, so the harness
  can search a whole plane for a point. `read` paints the region it is asked for and keeps nothing.
- **Values.** 0 for background; point `k` holds `k`, its 1-based number among the file's lines (blank lines are
  not counted; the tested files have none, so `k` is the line number). Ids restart in every file. A point left
  out by `drop_outside` uses up its number: the others are numbered as if it were marked, so an id means the same
  line whatever the param, and the ids of the points left out do not occur in the label (1 and 2 in the
  microtubule file, whose ids are 3 to 2366). Background means "no picked centre here".
- **Voxel size**: the MRC header's (cell / m, Å to nm), as `mrc-http-3` reports it, because the points are in
  that tomogram's voxels; `None` when the header's cell is 0. The points file states none.
- **Which lines.** Objects whose `type` is `orientedPoint` or `point`. `xyz_rotation_matrix` is not read.

## Where a point goes

| voxel index | from | |
|---|---|---|
| plane `z` | `floor(location.z + 0.5)` | the nearest section |
| row `y` | `floor(location.y)` | **counted from the first row the MRC stores**, i.e. row `y` of the array `mrc-http-3` returns; no flip |
| column `x` | `floor(location.x)` | |

This is the placement of `ndjson-points-mrc-volume-krokicki-35`, kept so that the two agree on every file both
read; its README gives the reasons (x and y: the voxel the location lies in; z: a point picked on section `k` is
written with `z = k`). The files do not state a frame. It was checked again on this run, against the run's own
organelle masks (below): read this way no microtubule point and 26 of 2300 cytosolic ribosomes lie inside a
mitochondrion or a lysosome, and in every mirrored or swapped frame hundreds do.

## Params, and how each is chosen

No param is needed to read a file whose points are all inside the tomogram, and none needs `harness describe`.

- `drop_outside` (optional, voxels, default 0). A point is **outside** when its voxel, placed as above, is not in
  the grid, and it is `n` voxels out when its voxel index is `n` past the first or last index on the axis where
  that is most (`x = -3.24` is column -4: 4 out; `z = nz - 0.5` is plane `nz`: 1 out).
  - Default: a file with a point outside is refused. The error is where the value comes from. It gives the number
    of points outside, each one's line, location and distance (the first 20), the span of the file's locations,
    and the value to set:

    ```
    …microtubule-1.0_orientedpoint.ndjson: 2 of its 2366 points lie outside the 1011 x 1011 x 394 voxels (x, y, z)
    of …/Tomograms/101/25jul29a_Position_3.mrc, the farthest 4 voxels past a face of the grid: line 1: x -3.23582,
    y 858.768, z 159.558 (4 voxels out); line 2: x -1.07848, y 855.006, z 158.84 (2 voxels out). The file's
    locations span x -3.23582 to 1002.94, y 1.46652 to 1009.21, z 85.2067 to 311.324. Where the points are in
    voxels of this tomogram and a few of them lie past its edge, params.drop_outside: 4 leaves these 2 unmarked and
    the others keep their numbers. Where most of them are outside or they are far out, the points are not in voxels
    of this tomogram: bind the tomogram of the same run and voxel spacing
    ```

  - `drop_outside: n`: every point at most `n` voxels out is left unmarked, at any `radius` (no part of its ball
    is drawn either), and the rest are marked under their own numbers. A point farther out than `n` still refuses
    the file with the same error, and so does a file of which no point is inside, whatever `n`.
  - Choosing it: set the distance the error names, when the error shows a few points a few voxels past one face
    and the span of the locations fits the grid otherwise (here 2 of 2366, both at the start of one trace at
    `x < 0`, everything else within 0 to 1011 and 85 to 311). Do not set it when many points are outside or the
    span is a multiple of the grid: then the points are in voxels of another tomogram (another voxel spacing or
    run), and dropping them would leave a label that is wrong where it is not empty. The value is a bound, not a
    switch, so that a binding reused on a file whose points are farther out is refused, not silently thinned.
  - The harness has no place for a reader's note, so the number of points left out is said in the error above
    (before the param is set) and belongs in the binding's `reasons`. The opened array also carries it
    (`left_out`, the ids; `n_points`, the points of the file).
- `radius` (optional, voxels, default 0). 0: a point is its one voxel. `r > 0`: every voxel whose distance to a
  point's voxel is `<= r` holds that point's id, a ball `2r + 1` voxels across cut at the volume's faces; a voxel
  in reach of several points takes the nearest, the lower id of two equally near. The file gives a position and
  an orientation but **no size**, so a ball is the binding's choice of a mark that can be seen or trained on,
  not the extent of what was annotated; it is chosen by a person or from the record, not from the file. It is
  measured in voxels, so it is round only where the voxels are cubic (they are here). A value that is not a
  whole number `>= 0` raises, for either param.

## Refused, at open

The whole points file is checked at open, and each error names the file and the line:

- a point outside the tomogram, unless `drop_outside` covers it (above);
- a line that is not JSON, or a point without finite numbers `x`, `y`, `z` in `location`;
- a line of another `type` (the portal's `instancePoint`, read by `ndjson-instance-points-mrc-volume-i416`, a
  segmentation mask's metadata, ...): the error lists the types the file has with their line counts;
- urls that are not exactly one points file and one MRC (the error shows how each starts); an MRC whose mode is
  not 0, 1, 2, 6 or 12 or whose axis order is not 1 2 3 (what `mrc-http-3` reads); a points file over 256 MiB.

## Binding it

One label per points file: `urls` the run's ndjson and the run's tomogram, `pairs_with` that tomogram's raw,
`segmentation_type: instance` (each point its own id; the binding schema has no points type). With `radius` 0 a
256 x 256 crop holds at most a few marked voxels: here a plane with points has 10 of them on average, and 164 of
the 394 planes have no ribosome and 168 no microtubule point.

## Known limits

- A point left out is gone from the label, with its ball. A filament that crosses a face loses the samples past
  it; the first sample inside (here 1.08 voxels from the face) still marks where it enters.
- The microtubule points are samples of filaments, but the file does not say which filament a point belongs to,
  so each sample is its own instance; a filament is not one id.
- One voxel of uncertainty. Whether a location is counted from a voxel's corner or its centre is not stated by
  the file or the portal; the mask check below cannot tell one voxel from the next. In these two files `z` is
  not near whole numbers (the fractions of x, y and z are all spread evenly), unlike the manual picks the
  placement was first measured on, so `z` may be half a section off as well.
- Two points in one voxel: the lower id keeps it. Not seen in the tested files (2300 and 2364 distinct voxels).
- Only positions: the orientation matrices are dropped. Only an MRC gives the grid; the portal's OME-Zarr copy of
  the tomogram, or a tomogram at another voxel spacing than the points', needs another snippet.
- `point` lines were read on synthetic files only.
- The points are kept in memory and a read looks at each point near its region, in a Python loop: fine for the
  thousands of points a tomogram has (the whole 394 x 1011 x 1011 label paints in 1.4 s), slow for millions.

## Tested on

`examples/czcdp-10337-npc1-hek293t-cryoet-annotations.yaml`: run `25jul29a_Position_3`, both tomograms and the
three masks with `mrc-http-3`, the ribosome points with no params, then the microtubule points with
`drop_outside: 4`.

- **Smoke** ok, every array 394 x 1011 x 1011, 6,788,880 bytes fetched; the two warnings are the points labels'
  dtype (`uint16`, where the record gives the table's `float64`). With `params: {}` on the microtubule label
  smoke fails with the error quoted above.
- **The labels, read whole through the snippet** and compared with a painting made separately from the downloaded
  files: equal for both. Ribosomes: 2300 voxels, ids 1 to 2300, on 230 planes, and the array is identical to
  `ndjson-points-mrc-volume-krokicki-35`'s of the same file. Microtubules: 2364 voxels, ids 3 to 2366 on 226
  planes, ids 1 and 2 nowhere, id 3 at (z, y, x) = (158, 851, 1) and id 2366 at (206, 1000, 350), `left_out` (1, 2);
  with `radius: 8` the plane next to the dropped points holds ids from 3 up and neither 1 nor 2. `drop_outside: 3`
  is refused (line 1 is 4 out).
- **Frame**, against the run's `mitochondrion` and `lysosome` masks (9.4 % and 5.9 % of the volume). Cytosolic
  ribosomes and microtubules are outside both organelles, so points read in the right frame avoid the masks:

  | frame | ribosomes in mitochondrion | in lysosome | microtubule points in mitochondrion | in lysosome |
  |---|---|---|---|---|
  | as read (z, y, x) | **25** / 2300 | **1** | **0** / 2364 | **0** |
  | y mirrored | 291 | 252 | 482 | 29 |
  | x mirrored | 318 | 63 | 434 | 0 |
  | z mirrored | 410 | 89 | 265 | 157 |
  | x and y swapped | 367 | 117 | 420 | 3 |

- **Crops.** `harness crop --n 4` on the example binding (six seeds) made 4 crops each, and `verify` reports only
  `crop.json has no licence` (the issue's Record block has no licence field). **All 24 crops are of raw 1**, the
  filtered tomogram, which has no labels: every candidate of raw 0, the denoised tomogram the labels pair with, is
  rejected by the crop job's content filter. That is not this snippet's: the filter tests
  `std <= 1e-6 * (max - min + 1)`, and the denoised tomogram's values are of the order of 1e-6 (a 256 x 256 patch:
  min -2.8e-06, max 1.5e-06, std 5.5e-07, 65,509 distinct values), so the test is against an absolute 1e-6 and no
  patch passes; the filtered tomogram's std is 1.1e-06 to 1.2e-06 and passes narrowly. It is reported with
  this pull request as a harness finding and the binding is not bent around it. To see this snippet's labels through the crop
  path all the same, a test-only binding (not in this directory) paired the two points labels with the filtered
  tomogram, which is on the same grid: `crop --n 4` then aimed 2 of 4 crops at a point, each label PNG (16-bit)
  holds exactly the ids expected in its box (one microtubule point, id 1946 and id 1918), and `preview` with
  `radius: 8` draws the microtubule points of a crop as a row of balls along a line.
- **Synthetic files** over the harness's local range server (39 tests, not part of this directory since a
  snippet PR adds nothing outside it): the whole array and any region (ints, slices, steps, reversed, empty,
  negative) against an independent painting, for radius 0 to 50, and against the superseded snippet's array of
  the same file; both url orders; BOM, CRLF, blank lines and a missing final newline; `point` lines; an empty
  points file; more than 65,535 points; a big-endian header; a server without Range; stored and deflated zip
  members; points past each of the six faces and at the corner voxels: refused by default with the count, lines
  and distances, refused with a smaller `drop_outside`, left unmarked with one that covers them (at radius 0, 2
  and 6, the other ids at their voxels), blank lines not shifting the reported lines, a file with no point
  inside refused whatever the value, more than 20 points outside listed up to 20; and every other error above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
