# ome-zarr2-http-grid-i402

Reads one resolution level of an OME-Zarr v2 image or label stored as plain objects under an HTTP(S) URL
(public `s3://` included), and knows where the level lies: the NGFF `multiscales` of its group give each level a
`scale` and a `translation`. With `params.grid` an array is presented on the voxel grid of another level array,
so that a ground-truth block that covers a small part of its raw pairs with it shape for shape. It never lists
the store. Written for CellMap / OpenOrganelle stores (`janelia-cosem-datasets`), where every ground-truth crop
is such a block and its position is stated nowhere else.

It supersedes `ome-zarr2-http-grid-i365` and reads every array as that one does. It adds two params, both for
what a CellMap block says about a class: `values` reads one class from an array of class ids (a block's `all`),
and `empty` has to be set before an array that the store states to be empty is bound as a label. They were
written for `jrc_sum159-4` crop211, whose `mito` array is 0 on every voxel while its `all` array marks the
mitochondria of the block.

- **URL.** Exactly one: a level array's directory (`…/crop355/mito/s0`) or its `.zarray` object
  (`…/crop355/mito/s0/.zarray`). **Prefer the `.zarray` form in a binding**: it is an object with validators,
  the directory URL is not (404 on S3). The group is the directory directly above the array, and its `.zattrs`
  `multiscales` must list the array's directory name as a dataset `path`. A URL that is a group, or a path the
  multiscales does not list, raises an error that names the group's level arrays.
- **Axes.** From the multiscale's `axes` (NGFF 0.4 objects or 0.3 names), in storage order: distinct letters of
  `c z y x` with `y` and `x` among them. A `t` axis of length 1 is dropped; a longer one raises (use
  `ome-zarr2-http`, which reads one timepoint).
- **Voxel size and position.** The level's `coordinateTransformations` applied in the order listed (`scale`,
  `translation`), then the multiscale's own, converted to nm by each spatial axis's `unit` (`angstrom`,
  `nanometer`, `micrometer`, `millimeter`, `centimeter`, `meter`). The scale is `voxel_size_nm`; the translation
  is the position of voxel 0 (a missing translation is 0). Both are `None` when a scale is missing or not
  positive or a spatial axis has no unit from that list; such an array still opens, but cannot take or be a
  `grid`.
- **`.zarray`.** `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array reports the
  native one), `order` `C` or `F`, no `filters`, `compressor` `null`, `zstd`, `blosc`, `zlib` or `gzip`,
  `dimension_separator` `/` or `.`. Anything else raises at open, naming what was found.
- **Access.** `chunk`; `plane` only for an array without `grid` whose chunks each span a whole yx plane.
  `open_array` reads the array's `.zarray` and `.zattrs`, its group's `.zattrs`, and with `grid` the other
  array's `.zarray` and group `.zattrs`; for a CellMap class array without counts of its own, also the
  `.zattrs` and `.zarray` of the group's first level (`empty`); no chunk. `read` fetches the chunk objects under the part of its
  region that lies inside the stored array, each whole, and decodes them; up to 128 MiB of decoded chunks are
  kept per array. A region wholly outside the stored array costs no request. A 200×200 patch of a 64³-chunked
  label costs 16 chunk objects, the same patch of the 128³-chunked EM at most 9.
- **Missing chunks.** A chunk object the server answers **404** for was never written and reads as
  `fill_value` (`null` reads as 0), as in Zarr. Only 404 means that; any other status raises.

## Params

All optional. Give a reason in the binding for each one set.

### `grid`

URL of another level array, in either URL form. The opened array is **presented on that array's voxel grid**:
along z, y and x it has that array's shape (a `c` axis of its own stays), its voxel 0 sits at index

    (translation − grid translation) / scale        per spatial axis, both from the groups' multiscales

and every voxel outside its own extent reads as `fill_value` (0 with `values`). A part that sticks out of the grid is not
reachable. Nothing is resampled and nothing is rounded:

- **The two voxel sizes must be equal** (to one part in a million). An array is only placed on a level of its
  own voxel size.
- **The shift must be a whole number of voxels** (to a thousandth of a voxel). The translations are taken as
  each multiscales states them for the level bound, which in these stores is the centre of voxel 0: a level
  downsampled by 2ᵏ carries a centre shift of (2ᵏ − 1)/2 of the full-resolution voxel (EM `s2`: 32 nm voxels,
  translation 12 nm). **No half-voxel correction is applied or assumed.** Two levels that were both made this
  way and share a grid differ by whole voxels with the shifts included (crop355 `s0` on EM `s2`:
  (352012 − 12) / 32 = 11000); two that do not share a grid come out at a fraction and are refused (crop355
  `s2` on EM `s4`, both 128 nm: x 462.5).
- The two must overlap.

When the pair does not fit, the error lists **the voxel size of every level of both groups and every pair of
levels that does lie on one grid** (`s1 on s0`), so the binding is corrected from the error alone.

**How to choose it.** There are two ways to pair a ground-truth block with its raw, and both use the same
param:

1. **Raw under the block (what the example binds):** `grid` on the **raw**, with the URL of the label level.
   The raw is presented as the part of it that lies under the block, with the block's shape; the label needs
   no `grid`, and further labels of the same crop take `grid` = the first label, so that their placement is
   checked instead of assumed. Bind one raw entry per crop. Every crop the harness draws then lies inside
   the annotated block. Use this when the block is a small part of the raw and the rest of the raw was not
   annotated, as in CellMap crops: on the whole raw the label would read 0 outside the block, which the
   file's encoding defines as *absent*, where in fact nothing was looked at, and a random crop would almost
   never hold an annotation (crop355 is one voxel in 53000 of EM `s2`).
2. **Label on the whole raw:** `grid` on the **label**, with the URL of its raw level. The label takes the
   raw's shape and reads `fill_value` outside its block. Use this when the label covers most of its raw, or
   when unannotated really means background.

Either way the label level and the raw level must have the same voxel size. A crop annotated finer than the
raw's finest level (the 4 nm crops over an 8 nm EM `s0`) has no raw on its `s0` grid: bind the label's own
coarser level of the raw's voxel size (`…/crop333/mito/s1`, 8 nm, with EM `s0`). That level was downsampled by
whoever wrote the store; this snippet does not make it.

### `unknown`

A CellMap annotation states what its values mean in `.zattrs` `cellmap.annotation`: `class_name`, and
`annotation_type` with a `type` (`instance_segmentation`: values are object ids; `semantic_segmentation`:
`present` 1) and an `encoding` of reserved values, `absent` 0 and **`unknown` 255: voxels that were not
annotated. 255 is not an object id and not a class.** The level array's own `.zattrs` add `complement_counts`,
the number of voxels holding each reserved value; a level without attributes of its own (the downsampled
`s1`…) takes the `annotation_type` of its group, which has no counts.

- When the encoding has an `unknown` value and the level's `complement_counts` say **`unknown: 0`**, nothing
  has to be decided and the param is left out (crop355 `mito/s0` and `perox/s0`).
- Otherwise (the counts say there are such voxels, or do not say) **open raises until the binding sets
  `unknown`**, and the error states the class name, the annotation type, the encoding and the counts:
  - `absent`: those voxels read as the encoding's `absent` value (0), so they are not drawn as an object;
  - `keep`: they read as stored (255).
- **How to choose it:** bind without it; the error says whether it is needed. To see what an array states
  without needing it, bind `unknown: "?"`: any value other than the two raises the same description. `absent`
  is the choice for a label the harness encodes as objects or classes; give `keep` only when 255 is to be
  told from background downstream. The description's `type` is also where the binding's
  `segmentation_type` comes from (`instance_segmentation` → `instance`).
- On an array whose attributes reserve no `unknown` value (a raw, a crop's `all` array), setting it is an
  error.

Only the array's own values are mapped; voxels outside a placed block read as `fill_value` in either case.

### `values`

A list of whole numbers: the stored values that together are one class. The array then reads **1 where the
stored value is one of them and 0 everywhere else**, in its stored integer type, which is the encoding CellMap's
own semantic class arrays have (`absent` 0, `present` 1). Voxels outside a placed block read 0; a chunk that was
never written holds `fill_value`, which is mapped like any stored value. Bind the result with
`segmentation_type: binary`: class ids are not object ids, and this snippet makes no objects from them.

It is for a block's array of class ids, `cropN/all`, when a class has no array of its own in that block or its
own array is stated empty while `all` holds it (see `empty`).

- **How to choose it.** The store does not say which value of `all` is which class, and this snippet does not
  assume a table. Take the values from the dataset: in a block where the class has an array of its own, the
  voxels of `all` holding the class's values are the nonzero voxels of that array (`jrc_sum159-4`: 3 and 4 against
  `mito`, in ten blocks). Say in the binding which blocks were compared.
- **What the array offers.** Anything that is not a list of distinct whole numbers the array's type can hold
  (bind `values: "?"`) raises an error that lists the type's range, **the values the coarsest level of the group
  holds with their voxel counts** (that level is read whole, at most 16 MiB; a value on few voxels of a finer
  level may be missing from it), the class names of the block (`cropN/.zattrs`
  `cellmap.annotation.class_names`) and how the values of a class are found. This is the one case in which
  `open_array` reads voxels, and only to fail.
- A value that the level bound does not hold reads as an empty label without an error: look at the error's list,
  or at `harness describe --binding`, before trusting one.
- Not together with `unknown` or `empty` (every voxel not named reads 0, so neither has anything to decide), and
  not on a float or bool array.

### `empty`

A CellMap class array counts its voxels by reserved value in `.zattrs` `complement_counts`. When those counts
give **every voxel as absent** (or unknown), the store itself states that the label is 0 everywhere. The counts
are the level's own, or, for a level without attributes (`s1`…), those of the group's first level, which the
others were made from.

Such an array **opens only with `empty: keep`**; without it the error states the class, the counts and the
level they come from, and names the block's `all` array. It is not allowed on any other array.

- **Why it is asked.** An empty class array is right where the block was annotated for the class and holds none
  of it (`jrc_sum159-4` crop187: `all` is annotated on every voxel and holds no mitochondrion value). The store
  writes the same array for a class that the block's `all` array does hold: `crop211/mito` states 512 000 000
  absent voxels of 512 000 000, and `crop211/all` marks the mitochondria of the block with 3 and 4. Bound as it
  is, that array puts an empty mito label over every mitochondrion, and a crop reviewer cannot tell it from a
  reader that lost the label.
- **How to choose it.** Open the block's `all` array with `values: "?"` and look at the raw. If `all` holds the
  class's values, bind `all` with `values` and leave the class array out. If `all` is annotated where the class
  could be (no 0 there, or the class's region is another class) and holds none of its values, set `empty: keep`.
  Give what was compared as the reason.
- Only a wholly empty array is asked about. An array that states some voxels of its class is read as it is,
  and whether it marks all of them is not something the file says.

## Known limits

- **"Absent", "not annotated" and "outside the block" all read as 0** once `unknown` is `absent` and a label
  is placed on a larger grid. Bind the raw under the block (way 1 above) to keep crops inside what was
  annotated.
- **One raw entry per crop.** With way 1 a binding lists the same EM level once for each ground-truth crop,
  each with that crop's labels. Classes that were not annotated in a crop have no array there; which classes a
  crop has is in the crop group's `.zattrs` (`cellmap.annotation.class_names`), which this snippet does not
  read, since it cannot list a store.
- **A block smaller than 256 pixels is cropped whole** by the harness (200×200 for crop355).
- **Only `.zarray` is in the binding's `urls`.** The `.zattrs` documents, the chunk objects and the `grid`
  array are read through `io` (counted, host-checked, validators recorded) but are not prefetched, so an
  offline re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error, and a level
  without `.zattrs` too.
- Each chunk object costs a HEAD and a GET and is read whole, even for one row.
- Zarr v2 only (no `zarr.json`, shards or consolidated metadata), no filters, no `lz4`/`bz2`/`lzma`
  compressors outside blosc, one level per array, no time series, and the group must be the array's parent
  directory. Rotations, affines and axis permutations between the two groups are not read: only scale and
  translation.
- The id-to-class map of a crop's `all` array is not stated in the store, so `all` reads as plain numbers
  without `values`, and the binding takes the values of a class from the data (see `values`).
- `values` makes one class of 0 and 1 per binding entry; it does not keep several classes apart in one label
  and does not number objects.

## Example

`examples/jrc-sum159-4-cellmap-fib-sem-organelles.yaml`: FIB-SEM `jrc_sum159-4` on
`janelia-cosem-datasets.s3.amazonaws.com`, 18 ground-truth blocks. Each is one raw entry: EM level `s0` (`zyx`
5975×1062×11875 uint8, zstd chunks of 64³, 8 nm) with `grid` = the block's 8 nm label level, so the raw is the
part of the EM under the block. Seventeen blocks were annotated at 4 nm and are bound at their `s1`
(200³, `cropN/mito/s1` and `cropN/nuc/s1`, instance ids, `unknown: absent`); crop211 was annotated at 8 nm and is
bound at `s0` (800³).

What this binding corrects is crop211. Its `mito` array is empty and was bound as the mito label; the harness
draws crops in proportion to the positions a raw offers (800 planes × 545 × 545 for crop211 against 200 for each
block of 200×200), so nearly every crop of the dataset came from crop211 with an empty mito label over its
mitochondria. Now:

- **crop211 mito** is `crop211/all/s0` with `values: [3, 4]`, `manual_gt-mitochondria-semantic`, binary.
- **`empty: keep`** on the seven other empty `mito` arrays (crops 187, 188, 206, 209, 212, 213, 218) and the
  thirteen empty `nuc` arrays: in each of those blocks `all` is annotated on every voxel and holds no value of
  the class.
- The `nuc` labels take `grid` = their raw's grid level, so their placement is checked (shift 0).

Tested on that data:

- **The values.** Each block's `all/s1`, `mito/s1` and `nuc/s1` read whole. In the ten blocks with a non-empty
  `mito`, the voxels of `all` holding 3 or 4 are the nonzero voxels of `mito`: the same voxels in seven
  (crop189: 458 200 of 458 200), 5, 8 and 63 voxels apart in crops 186, 203 and 217 (of 954 544, 540 015 and
  2 268 123). The seven blocks with an empty `mito` hold neither value, and no block holds 5. The thirteen
  blocks with an empty `nuc` hold no value from 20 to 29 and no 37; none of the seventeen 4 nm blocks holds 0.
  `crop211/all/s1` holds 0, 3, 4 and 37: 3 and 4 on 1 074 501 voxels, 37 on the 32 769 151 nonzero voxels of
  `crop211/nuc/s1`, and `crop211/mito/s1` holds only 0. crop211 has no `mito_mem` or `mito_lum` array (404).
- **On the raw.** Planes z 400 and 700 of crop211 drawn over EM `s0` at index z 3438, y 220, x 3876: the
  voxels of 3 lie on the dark double membrane and the cristae of the organelles with cristae, those of 4 inside
  them; 37 fills the nucleus up to its envelope. Dense bodies with a thin single membrane and no cristae carry
  no value in `all` (0: crop211 was annotated for the nucleus and the mitochondria only), so they stay
  unlabelled.
- `harness smoke`: ok, 18 raws and 36 labels, 17 blocks 200×200×200 and crop211 800×800×800, 2.1 MB.
- `harness crop --n 12`: 12 crops from 12 draws, none rejected, all from crop211 as the weights have it; the
  mito label is 1 on the mitochondrion of the one crop that holds one (857 pixels, the outline on its membrane in
  `harness preview`) and 0 in the crops inside the nucleus; the nuc label follows the envelope. `harness verify`
  finds only that the issue's record block has no licence.
- With the rejected binding's params, the new snippet refuses at open: `crop186/nuc/s1 … the store states to be
  empty: …/crop186/nuc/s0/.zattrs complement_counts {"absent": 64000000, "unknown": 0} of 64000000 voxels`, and
  the same for `crop211/mito/s0`.
- `values: "?"` on `crop211/all/s0` lists the values of `s5` (25³) and the 14 class names of crop211.

Over a local range server, against arrays written for the purpose: `values` on a block and on a grid (0 outside
the block, a stored 0 that is named read as 1 inside it), with unwritten chunks whose `fill_value` is named,
every refusal of `values` (`?`, an empty list, a repeated value, a value outside the type, a bool, a float,
a number, a mapping, a float array, together with `unknown` or `empty`), `empty` asked for by the level's own
counts, by the first level's counts on `s1`, and by a semantic array with `present: 0`, refused on arrays that
are not stated empty, and `unknown` asked before it. Without the new params the snippet returned the same
axes, shape, dtype, access, voxel size, voxels and errors as `ome-zarr2-http-grid-i365` on a raw, a raw under a
block, a label, a label on its raw, both `unknown` choices and an `all` array.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
