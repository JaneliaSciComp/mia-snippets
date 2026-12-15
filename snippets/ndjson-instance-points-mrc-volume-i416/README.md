# ndjson-instance-points-mrc-volume-i416

A label only. Reads the points of one **CryoET Data Portal instance-points file** and marks them on the grid of the
**MRC tomogram** they were placed on, as a `zyx` instance label of the tomogram's shape in which each point holds
the id of the object it belongs to. Written for deposition 10330 (synaptic vesicles segmented by SynapseNet on the
70 runs of portal dataset 10443), whose files are

```
10443/<run>/Reconstructions/VoxelSpacing4.990/
  Tomograms/100/<run>.mrc                                             float32, zyx 370 x 1264 x 1264
  Annotations/101/synaptic_vesicle-1.0_segmentationmask.mrc           int8 0/1, same grid (read with mrc-http-3)
  Annotations/101/synaptic_vesicle-1.0_instancesegmentation.ndjson    this snippet
```

and whose points file is one JSON object per line:

```
{"type": "instancePoint", "location": {"x": 624.0015768763436, "y": 1182.5449536335104, "z": 82.96726073464578}, "instance_id": 0}
```

A points file holds positions, not voxels: it says where the centre of a vesicle is, not which voxels it covers.
The deposition's mask says which voxels are vesicle, but not which vesicle: it is binary, and vesicles that touch
are one blob in it. The points are what tells them apart.

`ndjson-points-mrc-volume-krokicki-35` reads the portal's other point files (`orientedPoint`, `point`), numbers
points by line and refuses this type, because an `instance_id` is not a line number.

## Urls

Two, in either order, told apart by their first bytes: the points file (text that starts a JSON object, or an
empty file) and the MRC tomogram of the same run and voxel spacing, normally the URL of the raw the label pairs
with. Plain URLs or zip members; no globs. Of the MRC only the 1024-byte header is read (one range request of
`io`'s 1 MiB block; a server without Range has the file staged whole), for `nx, ny, nz` and the voxel size. The
points file is read whole at open (5,660 B here). The raw is bound with `mrc-http-3`.

## The array

- **Axes** `zyx`, shape `(nz, ny, nx)` of the MRC header, the shape `mrc-http-3` gives the same file. `uint16`
  (`uint32` when an `instance_id` is 65,535 or more). Access `plane`: a plane costs no bytes once the file is
  open. `read` paints the region it is asked for and keeps nothing.
- **Values.** 0 for background; a point of instance `n` holds **`n + 1`**. The file's ids start at 0 (the tested
  file has 0 to 42), and 0 is what a label keeps for background, so every id is moved up by one, in every file,
  whether or not it has an id 0: value `v` is always `instance_id` `v - 1`. Ids restart in every file. Background
  means "no centre here": every voxel of a vesicle but one is background.
- **How lines map to objects.** One line is one point, and lines with the same `instance_id` are points of one
  object and hold the same value. In the tested file every line is an object of its own: 43 lines, 43 distinct
  ids 0 to 42 in file order, one centre per vesicle (the annotation's metadata gives `object_count` 43; the
  record's "5-21 per run" is not this run's count).
- **Voxel size**: the MRC header's (cell / m, Å to nm), as `mrc-http-3` reports it, because the points are placed
  in that tomogram's voxels; `None` when the header's cell is 0. The points file states none.
- **Which lines.** Objects whose `type` is `instancePoint`, with a `location` of three finite numbers and an
  `instance_id` that is a whole number from 0. Other keys are not read.

## Where a point goes

| voxel index | from | |
|---|---|---|
| plane `z` | `floor(location.z * scale + 0.5)` | the nearest voxel on every axis: a whole number is a voxel's centre |
| row `y` | `floor(location.y * scale + 0.5)` | **counted from the first row the MRC stores**, i.e. row `y` of the array `mrc-http-3` returns; no flip |
| column `x` | `floor(location.x * scale + 0.5)` | |

The file does not say this. It was measured on the tested run against the deposition's own mask (below): each
location is the centre of mass of its vesicle's mask voxels, taken over voxel indices (so a whole number is the
centre of a voxel, and the nearest voxel is the one the centre lies in), in the stored z, y, x order, times
5 / 4.99.

## Params, and how each is chosen

No param is needed to read a file, and none needs `harness describe`.

- `scale` (optional, a number > 0, default 1): voxels of the bound tomogram per unit of the file's locations.
  1 is what the portal says of a points file, locations in voxels of the tomogram. **For the vesicle files of
  deposition 10330 it is 0.998** (4.99 / 5): their locations are 0.2 % too far from the origin, as if written
  for 5 Å voxels on tomograms whose voxels are 4.99 Å, which is 2.5 voxels at the far end of x and y. Nothing in
  the file states it; it is chosen from a measurement like the one below (the centres of the objects in a mask
  or in the raw against the locations), or from a deposit's own statement of the unit, and left out otherwise:
  unscaled, a location of this deposition is still inside its vesicle, 1 to 3 voxels from the centre of an
  object that is mostly 60 to 110 voxels across. A scale that puts a point outside the volume is refused, with
  the range of the file's locations.
- `radius` (optional, voxels, default 0). 0: a point is its one voxel. `r > 0`: every voxel whose distance to a
  point's voxel is `<= r` holds that point's value, a ball `2r + 1` voxels across cut at the volume's faces; a
  voxel in reach of several points takes the nearest, the lower value of two equally near. The file gives a
  position and an id but **no size**, so a ball is the binding's choice of a mark that can be seen or trained
  on, not the object's extent (here the mask has that); it is chosen by a person or from the record, not from
  the file. In voxels, so round only where the voxels are cubic (they are here: 0.499 nm). A value that is not
  a whole number `>= 0` raises.

## Refused, at open

The whole points file is checked at open, and each error names the file and the line:

- a point outside the tomogram (`z`, `y` or `x` index outside `nz, ny, nx`): the points are not in voxels of this
  MRC, e.g. the tomogram of another run or voxel spacing was bound, or `scale` is wrong. The error gives the
  grid, the first such point and the range of the file's locations on each axis;
- a line that is not JSON; a point without finite numbers `x`, `y`, `z` in `location`; a point whose
  `instance_id` is missing or not a whole number from 0 to 4,294,967,294 (the error shows what it is);
- a line of another `type` (`orientedPoint` or `point`, which `ndjson-points-mrc-volume-krokicki-35` reads, a
  segmentation mask's metadata, ...): the error lists the types the file has with their line counts;
- urls that are not exactly one points file and one MRC (the error shows how each starts); an MRC whose mode is
  not 0, 1, 2, 6 or 12 or whose axis order is not 1 2 3 (what `mrc-http-3` reads); a points file over 64 MiB;
  a `scale` that is not a number `> 0`.

## Binding it

One label per run: `urls` the run's ndjson and the run's tomogram, `pairs_with` that tomogram's raw,
`segmentation_type: instance` (each object its own value; the binding schema has no points type), `scale: 0.998`
for this deposition. With `radius` 0 a 256 x 256 crop holds at most a few marked voxels and most hold none: this
run has 43 marked voxels, on 41 of its 370 planes.

## Known limits

- `scale` was measured on one run, 24sep24a_Position_108. The deposition's 69 other runs come from the same
  pipeline, but their files were not read (the record names this run's URLs only and the host has no directory
  index). Unscaled they are at most 3 voxels off, on the evidence of this run.
- The value is not the `instance_id` but `instance_id + 1`.
- Two points in one voxel: the lower value keeps it and the other is not in the label (with a radius, it has no
  voxel nearer to it than to the first). Not seen in the tested file.
- A point just outside the volume refuses the whole file; there is no param to drop it.
- A centre is not always inside its object: 2 of the 43 centres here lie in a gap of a segment that is not
  convex, 1 and 6 voxels from the nearest mask voxel. They are marked where the file puts them.
- Files with several points per instance (the portal also uses the type for filaments and membranes sampled by
  points) were read on synthetic files only: every point holds its instance's value, nothing joins them.
- Only an MRC gives the grid. The portal's OME-Zarr copy of the tomogram needs another snippet.
- The points are kept in memory and a read looks at each point near its region, in a Python loop: fine for the
  thousands of objects a tomogram has, slow for millions.

## Tested on

`examples/czcdp-10330-synaptosome-vesicle-synapsenet-cryoet.yaml`: run `24sep24a_Position_108`, the denoised
4.99 Å tomogram (`mrc-http-3`, 370 x 1264 x 1264 float32, 0.499 nm), its binary vesicle mask (`mrc-http-3`, int8)
and its 43 instance points with `scale: 0.998`. The mask MRC (591 MB) was downloaded once for the measurements
below; the snippet never reads it.

- **Frame.** Each location, rounded to a voxel and read in five frames, against the mask (2.1 % of the volume is
  mask):

  | frame | points on a mask voxel, of 43 |
  |---|---|
  | as read: plane z, row y from the first stored row, column x | **42** |
  | y mirrored (`row = 1263 - y`) | 2 |
  | x mirrored | 5 |
  | z mirrored (`plane = 369 - z`) | 12 |
  | x and y swapped | 2 |

- **What a location is, and `scale`.** For each point the 6-connected component of the mask around it was
  filled and its centre of mass taken over voxel indices. For 40 of the 43 points, a line fitted through
  (centre of mass, location) has, on each of z, y and x, slope 1.0020040080160 (5 / 4.99 = 1.0020040080160),
  intercept below 1e-13 and no residual above 1e-12 voxel: the location is the centre of mass times 5 / 4.99,
  exactly, with no half-voxel offset (a centre counted from a voxel's corner would leave an intercept of 0.5).
  The three others: instance 24 is a segment that is not convex, whose centre of mass lies in a gap of the mask,
  6 voxels from it; taken from the component beside it, `location * 0.998` equals the centre of mass to 0.001
  voxel as well (so does instance 12, one of the 40, whose centre is 1 voxel off its own segment). Instances 10
  and 16 are two vesicles that touch and are one component of 454,071 voxels in the binary mask, which is why
  the points are needed.
- **Through the snippet.** With `scale: 0.998`: 43 marked voxels, values 1 to 43, on 41 planes; 41 on a mask
  voxel (all but instances 12 and 24, above); each of the 39 marks of a vesicle that is a component of its own
  is within 0.87 voxel (half a voxel's diagonal) of the component's centre of mass, median 0.51. Without
  `scale`: the same 39 are 1.2 to 3.1 voxels from it, every one more than a voxel off. The first
  points land on (z, y, x) = (83, 1180, 623), (106, 818, 509), (128, 806, 654), values 1, 2, 3.
- **Harness.** `smoke` ok from an empty cache, 3,151,388 bytes fetched (three 1 MiB blocks of the two MRCs and
  the 5,660 B points file); shapes 370 x 1264 x 1264 for the raw and both labels; the one warning is this
  label's dtype, uint16, where the record gives the ndjson's as `unknown`. `crop --n 4` with seeds 1, 2 and 3
  made 4 crops each (18 to 22 MB fetched). One of the twelve holds a point: plane 116, box y 62, x 823, with
  value 32 at pixel (215, 75) of the 16-bit `labels/auto_pred-vesicle-points.png`, which is voxel
  (116, 277, 898), where the file's `instance_id` 31 goes; the eleven others hold none. `verify` reports only
  `crop.json has no licence`: the Record block of the issue has no licence field.
- **Synthetic files** over the harness's local range server (49 tests, not part of this directory since a
  snippet PR adds nothing outside it): the whole array and any region (ints, slices, steps, reversed, empty)
  against an independent painting of the volume, for radius 0, 1, 2, 5 and 50 with 66 points of 12 instances;
  `scale`; several lines of one instance; two points in one voxel; both url orders; BOM, CRLF, blank lines and
  a missing final newline; an empty points file; ids of 65,535 and more; a big-endian header; a server without
  Range; stored and deflated zip members; that only one block of the MRC is fetched; and every error named
  above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
