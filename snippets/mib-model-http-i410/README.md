# mib-model-http-i410

A label only. It reads the segmentation of one Microscopy Image Browser (MIB) `.model` file as a `zyx` volume on
the grid of the image the model was drawn on: the material id of every voxel as stored, or the mask of one
material.

Written for `figshare-31894429-anaeramoeba-symbiosome-fib-sem`: two FIB-SEM volumes of *Anaeramoeba
flamelloides* as MRC files, each with three MIB models. The record names the URL of one of the six,
`9235_1_Whole_cell_for_calculation_260129.model` (31,575,824 B), the model of `9235_1_corrected.mrc`.

## What it reads

A `.model` file is a MATLAB 7.3 MAT-file: an HDF5 file behind a 512-byte header that starts `MATLAB 7.3
MAT-file`. `h5py` finds the HDF5 part itself. The root of the file above holds:

| variable | stored as | meaning |
|---|---|---|
| `mibModel` | uint8 [1725, 1676, 1070], chunks (1, 59, 1070), gzip | the material id of every voxel, 0 = no material |
| `modelMaterialNames` | cell: object references into `#refs#`, one UTF-16 text each | the name of material 1, 2, ... (here one: `whole_cell`) |
| `modelType` | double, 63 | the largest id the model can hold (63, 255, 65535 or 4294967295) |
| `modelVariable` | text, `mibModel` | the name of the variable that holds the model |
| `BoundingBox` | double [6]: 0, 14.12025, 0, 9.01167, 0, 13.792 | xmin, xmax, ymin, ymax, zmin, zmax of the image, in the image's unit |
| `modelMaterialColors` | double [3, 96] | display colours; not read |

- **URL.** One file: a plain URL, or a zip member (`<zip url>::<member>`). It is opened by range (`io.open`); a
  deflated zip member is staged whole (`io.fetch`). No globs, one file per array.
- **Axes.** MATLAB writes an array to HDF5 with its dimensions reversed, so the model's (height, width, depth)
  = (1070, 1676, 1725) is the dataset's (z, x, y) = [1725, 1676, 1070]. The array is `zyx` [1725, 1070, 1676]:
  the last two stored axes swapped. A model saved from a single image (MATLAB drops a depth of 1) is stored as
  (x, y) and read as `yx`. A 4-D model (a time series) raises.
- **`flip_y`** (must be set). The model's row 0 is the top row of the image as MIB showed it. MIB shows an MRC
  volume with the first row stored in the file at the bottom, as IMOD does, so a model drawn on an MRC is
  upside down against the rows as an MRC reader returns them (`mrc-http-3` and the other MRC snippets read the
  rows in stored order). `flip_y: true` reverses the rows: row y of the array is the model's row
  height - 1 - y. `flip_y: false` leaves them as stored. z and x are never reversed. This was measured on the
  file above, see *How the orientation was checked*.
- **`material`** (must be set). `all`: the ids as stored, in the stored dtype (uint8 for a model of up to 63 or
  255 materials, uint16 and uint32 for the larger kinds). A material's name or id: a `uint8` mask, 1 where the
  model holds that id and 0 elsewhere. The id of a material is its position in `modelMaterialNames`, from 1.
- **Which variable.** The one `modelVariable` names, `mibModel` when the file has no `modelVariable`. A file
  with neither raises and lists its root variables with MATLAB class and shape. A file that is not HDF5 raises
  with its first bytes, and says so when it is a MATLAB 5 MAT-file.
- **Voxel size.** None. `BoundingBox` holds lengths (max = min + (n - 1) x voxel size) in the unit the image had
  in MIB, and the file does not name that unit. Read as micrometres it gives 8.43 x 8.43 x 8.0 nm here, the voxel
  size in the MRC's own header, which the raw's snippet reports.
- **`BoundingBox` and offsets.** A MIB model always has the height, width and depth of the image it was drawn
  on, so the box's minima are where that image lies in the world, not a displacement of the model on the
  image's grid. The snippet applies no offset; here the minima are 0. The harness refuses a label whose shape is
  not its raw's.
- **Access and cost.** `chunk` (`plane` for a model stored without chunks). `open_array` reads the HDF5
  metadata, the names and `modelType`: one 1 MiB block of this file, no voxel. `read` asks h5py for the
  hyperslab, which inflates only the chunks the region crosses: a 256 x 256 patch of one plane crosses 5 or 6
  chunks of 59 columns. `harness smoke` on the example (two MRC raws and this label) fetches 4.2 MB in all.

## How the params are chosen

Bind the file without params and read the error. It names both and says what the file offers:

    mib-model-http-i410 needs params.material: 'all' for the material id of every voxel as stored (0 = no
    material), or one material by its name or its id for a mask of it (1 where it is, 0 elsewhere); the model has
    1 material (id name): 1 'whole_cell'; it can hold the ids 1..63 (modelType) | mib-model-http-i410 needs
    params.flip_y, true or false: ...

- `material`: `all` for a model of several materials bound as one semantic label (the ids are the classes, in
  the order of the list). A name or an id for one material as a binary label, as here. A name is matched
  exactly and before a number, so a material that is called `all`, or two that share a name, are chosen by id.
  A name or id that the model does not have raises with the same list.
- `flip_y`: from the format of the raw the label pairs with. `true` for an MRC raw read in stored row order,
  `false` for a raw whose rows are read in the order MIB shows them (a TIFF). The model file does not say which
  image it was drawn on, so the choice is confirmed on the data: overlay the label on the raw (`harness
  preview`), or repeat the measure below. Only the y-reversal is offered because it is the only one found.

Neither needs `harness describe`.

## How the orientation was checked

Nothing in the file says how the model lies on the MRC. The mask of `whole_cell` was compared with
`9235_1_corrected.mrc` (as `mrc-http-3` reads it) on 9 planes, z = 100, 300, ..., 1700. The cell holds dark
organelles (symbionts, hydrogenosomes) and the resin around it does not, so the measure is the share of dark
pixels (raw < 100, rows 30 % to 93 % of the plane, which leaves out the platinum layer and the black strip at
the bottom) that lie inside the mask, for the dataset's axes swapped as above and each combination of reversed
axes:

| reversed | none | x | **y** | y, x | z | z, x | z, y | z, y, x |
|---|---|---|---|---|---|---|---|---|
| dark pixels inside the mask, 9 planes | 72.0 % | 64.0 % | **98.7 %** | 80.1 % | 69.2 % | 64.8 % | 91.2 % | 83.3 % |

The mask covers 12 % to 93 % of those rows, depending on the plane. `z, y` comes second because the cell is
roughly symmetric in z; the planes far from the middle separate the two: at z = 100 the mask with y reversed
holds 100 % of the dark pixels and with z and y reversed 73 %, and at z = 1700 both hold 97 % but the second
needs a mask three times as large (39 % of the rows against 12 %). Drawn on the raw, the outline of the mask
with y reversed follows the plasma membrane on every plane looked at (z = 200, 500, 862, 1500, and the two
crops of `harness preview` that held an edge), and with the rows as stored it cuts through the cell.

This is a check of one model on one MRC volume. That MIB shows every MRC bottom row first is the explanation,
not a second measurement.

## How the reading was checked

- On the published file: the whole array (3.09e9 voxels: 1,470,135,201 of 0 and 1,623,341,799 of 1, no other
  value) equals an independent `h5py` read of `mibModel` with the axes swapped and y reversed, for `material:
  whole_cell`, `material: all`, and with `flip_y: false`; 40 random 256 x 256 patches equal the same pixels of
  the whole array.
- On files written with `h5py` the way MATLAB 7.3 writes them (512-byte header, reversed dimensions, a cell of
  references to UTF-16 names), served by the harness's range server: models of 5 materials as uint8 (types 63
  and 255), uint16 and uint32, chunked and not; `all`, a material by name, by id and by id as text; 60 random
  regions each (ints, negative indices, slices with steps, reversed slices, empty slices, axes left out)
  against the same selection of the whole array; a 2-D model; a model under another `modelVariable`; a model
  without names and without `modelType`; a material named `all`, two with one name, an empty name; a stored
  and a deflated zip member; a 25 MB model of which a 256 x 256 patch costs at most 3 blocks; and the errors
  for a MATLAB 5 file, an HDF5 file that is not a model, a float variable, a 4-D model and two urls.

## Known limits

- **Only the one-material model was read from the dataset.** The record gives no URL for the other five
  models, among them the publication models of 10 (9235_1) and 7 (9235_2) materials. Several materials and
  their names were tested on files written for the purpose, not on a file MIB wrote. Check the names the error
  lists against the record's classes before binding one of them.
- **`flip_y` was measured on one volume.** Check it as above for 9235_2 and for any other dataset.
- No voxel size (see above). The label takes its raw's.
- A model whose shape is not its raw's (the model of a crop of the published volume) cannot be placed: the
  snippet applies no `BoundingBox` offset and the harness refuses the pair.
- Only MATLAB 7.3 files. MIB writes `.model` that way; a MATLAB 5 MAT-file raises.
- MIB's other label layers are not in a `.model` file: masks (`.mask`), annotations and measurements are
  separate files that this snippet does not read. Variables other than those in the table are ignored.
- A 4-D model (time series) raises; a model of a single image is `yx` and pairs only with a `yx` raw.
- 0 means "no material here". Whether a material was drawn through the whole volume is not stated in the file.

## Example

`examples/figshare-31894429-anaeramoeba-symbiosome-fib-sem.yaml`: the issue's draft binding with the label
read by this snippet (`material: whole_cell`, `flip_y: true`) in place of `hdf5-image-points-krokicki-72`, whose
param `key` is gone. The two raws are unchanged (`mrc-http-3`); raw 1 (9235_2) has no label, because the record
names no model of it.

`harness smoke` passes (`ok: true`): raws [1725, 1070, 1676] and [1300, 1504, 2374], label [1725, 1070, 1676]
`uint8`, 4,194,304 bytes fetched. Its one warning is the label's dtype, which the record gives as `unknown`.
`harness crop --n 12` made 12 crops with no error, 3 of them in raw 0 with the label; `harness describe
--binding` finds one id with one component on each of 5 planes, covering 36 % to 90 % of the central 1024 x
1024 pixels.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
