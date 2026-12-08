# ome-zarr2-http-grid-i360

Reads one resolution level of an OME-Zarr v2 image stored as plain objects under an HTTP(S) URL (public `s3://`
included), and with `params.grid` presents it on the voxel grid of **another** OME-Zarr v2 level, at the index the
two levels' NGFF `coordinateTransformations` put it. It was written for the CellMap segmentation challenge stores,
where a label is a small crop (100×500×500) of a very large EM volume (6368×1600×12000) and its position is stated
only by the `translation` in the label group's `multiscales`. It never lists the store.

- **URL.** Exactly one: a level array's directory (`…/crop1/mito/s1`) or its `.zarray` object
  (`…/crop1/mito/s1/.zarray`). **Prefer the `.zarray` form in a binding**: it is an object with validators, the
  directory URL is not (404). The image group must be the directory directly above the array (`…/crop1/mito`),
  and its `.zattrs` `multiscales` must list the array's directory name as a dataset `path`; otherwise open
  raises and names the levels the group does list. The array itself needs no `.zattrs` (in the CellMap stores
  `<array>/.zattrs` answers 404, and it is never requested).
- **Axes.** From the multiscale's `axes` (NGFF 0.4 objects or 0.3 names), in storage order: distinct letters of
  `c z y x`, with `y` and `x`. An image with a `t` axis is not read (open raises).
- **Voxel size.** The level's `scale` (dataset transformations, then the multiscale's own), converted to nm by
  each spatial axis's `unit` (`angstrom`, `nanometer`, `micrometer`, `millimeter`, `centimeter`, `meter`).
  `None` when a scale is missing or not positive, or a spatial axis has no unit from that list.
- **`.zarray`.** `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array reports the
  native one), `order` `C` or `F`, no `filters`, `compressor` `null`, `zstd`, `blosc`, `zlib` or `gzip`,
  `dimension_separator` `/` or `.`. Anything else raises at open, naming what was found.
- **Access.** `chunk`; `plane` only without `grid` when one chunk spans the whole yx plane. `open_array` reads
  `.zarray` and the group's `.zattrs` (and the grid's two, with `grid`), no voxel data. `read` fetches the chunk
  objects its region intersects, each whole, and decodes them; up to 256 MiB of decoded chunks are kept per
  array. A chunk the server answers **404** for was never written and reads as `fill_value`; any other status
  raises.

## Params

- `grid` (optional): URL of another OME-Zarr v2 level array, in either URL form; normally the raw level a label
  pairs with. The opened array then has the **grid array's shape**. Its voxel 0 sits at index
  `(translation − grid translation) / scale` per axis, with scale and translation of the two bound levels taken
  from their groups' `multiscales` (a level without a `translation` has 0; both are compared in nm where the
  groups give known length units). Inside its own extent the array returns its stored voxels, everywhere else
  its `fill_value`; a part that sticks out of the grid is not reachable; a read wholly outside its extent costs
  no request. Give the reason in the binding.

  **How to choose it without any other tool.** Bind the label level and the raw level whose scales are equal
  and whose translations differ by whole voxels. If the scales differ (relative difference above 1e-6), open
  raises an error that lists every level of both groups with its scale and translation and names the pairs of
  equal scale; for CellMap `crop1/mito/s0` on `em/fibsem-uint8/s0` it says
  `Levels of equal stated scale: ['s1 with grid s0', 's2 with grid s1', 's3 with grid s2']`. Try a pair from
  that list, finest first. A shift that is not a whole number of voxels (more than 0.001 voxel off) raises too,
  with the shift in voxels: of the three pairs above only `s1` with grid `s0` is whole, `s2` on `s1` is
  [299, 112.5, 3233] voxels and is refused. Different axes, a level without a scale and units that cannot be
  compared also raise. Nothing is resampled or rounded to make a pair fit.

  NGFF translations are positions of voxel centres, so two levels of equal scale lie voxel on voxel exactly
  when their translations differ by whole voxels. CellMap's label s0 has half the raw's voxel size and fits no
  raw level; its s1 (translation = s0's plus half an s0 voxel) fits raw s0; its coarser levels fit a raw level
  only when the crop starts on an even raw index, which `crop1` does not in y.

## What the CellMap label values mean

The label group's `.zattrs` carries `cellmap.annotation.annotation_type`: `type` (`instance_segmentation` or
`semantic_segmentation`) and `encoding`, e.g. `{"absent": 0, "unknown": 255}`. **Value 255 marks voxels that
were not annotated ("unknown"), not an object**; 0 is "absent". The snippet returns the stored values unchanged
and does not read that attribute: the binder reads `<label group>/.zattrs` for the class name, the kind and the
encoding. For `crop1/mito` level `s1` the stored values are 0 and 1 only (no 255 in this crop).

## Known limits

- **Outside a placed crop, "not annotated" reads as background.** With `grid`, the label returns its
  `fill_value` (0, CellMap's "absent") for all of the raw grid outside its own extent, although nothing was
  annotated there. For `crop1/mito` the label covers 100×500×500 of 6368×1600×12000, about 0.02 % of the raw:
  a `harness crop --n 4` of the example drew 40 boxes without an annotation (at no cost, they lie outside the
  crop) and then made four crops where the sampler drew them, all with an empty label. Restricting samples to
  the annotated block is the plan's job (a `labelled` filter needs a nonzero label pixel), not this reader's.
  The same param also works the other way round: a raw bound with `grid` = the label level is presented as
  the window of the raw the label covers (shape 100×500×500), so every crop lies inside the annotated block;
  the label is then bound without `grid`. That binding was read and compared (below) but is not the example.
- **Only `.zarray` is in the binding's `urls`.** The groups' `.zattrs`, the chunk objects and the `grid` array
  are read through `io` (counted, host-checked, validators recorded) but are not prefetched, so an offline
  re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error.
- Each chunk object is read whole (a HEAD and a GET), even for one row.
- Zarr v2 only (no `zarr.json`, shards or consolidated metadata), no filters, no `lz4`/`bz2`/`lzma` compressors
  outside blosc, no `t` axis, no pyramid (one level per array), and the group must be the array's parent
  directory. Only `scale` and `translation` transformations are read.
- Each CellMap class of a crop (`mito`, `er`, `all`, …) is its own image group and its own binding entry.

## Example

`examples/cellmap-segmentation-challenge-efib-sem-organelles.yaml`: `jrc_hela-2` on
`janelia-cosem-datasets.s3.amazonaws.com`. Raw: `em/fibsem-uint8/s0`, `zyx` 6368×1600×12000 uint8, zstd chunks
of 128³, scale [5.24, 4, 4] nm, translation [0, 0, 0]. Label: `labels/groundtruth/crop1/mito/s1`, `zyx`
100×500×500 uint8, zstd chunks of 64³, scale [5.24, 4, 4] nm, translation [3133.52, 900, 25864] nm, bound with
`grid` = the raw: it opens as 6368×1600×12000 with its voxel 0 at index (598, 225, 6466).

Tested on that data with `harness smoke` and `harness crop --n 4`. Read through the snippet, the placed label
equals the stored label inside z 598–697, y 225–724, x 6466–6965 and is 0 around it, and its outline follows the
double membrane of the mitochondrion the raw shows there (looked at on planes z 608, 648 and 688; the raw is
darker inside the mask, mean 143–148 against 156–157 outside). The raw opened with `grid` = the label reads
that same window. Other layouts were checked against arrays written by zarr-python over a local range server:
`.` and `/` keys, `C` and `F` order, big-endian and multi-byte dtypes, zstd, blosc, zlib, gzip and uncompressed
chunks, missing chunks, a `c` axis, a label sticking out of the grid, units differing between the groups, a
multiscale-level scale, and each error above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it).
