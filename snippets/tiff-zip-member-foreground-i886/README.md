# tiff-zip-member-foreground-i886

Reads one TIFF stack (multi-page or single page) with `tifffile`, from a zip member (`<zip url>::<member>`) or a
plain URL, fetching only that file. Without params the array is the file as stored. With `above` it is a uint8
mask in the file's own shape: 1 where the stored value is greater than `above`, 0 everywhere else. Exactly one
URL per array; no globs.

Why it exists: in `zenodo-7246415-deepprojection-tissue-masks` the 151 `dorsal_closure/mask/*.tif` are not masks
as stored. Each is a copy of an image stack with the voxels outside the target tissue layer set to 0, so it holds
hundreds of intensities (293 to 2368 different values a file, up to 3905), and every TIFF reader returned those
as label ids. `tiff-zip-member-background-i679` maps one value to 0, `tiff-zip-member-class` keeps one value,
`tiff-zip-member-channel-values-i762` wants every value listed. `above: 0` is the deposit's own rule ("binarize
with > 0") and also reads the zebrafish masks, which hold 0 and 255 in three different types, as the same 0/1.

## What it reads

- **Access.** A stored zip member, or a plain file on a server that honours Range, is opened with `io.open`
  (`access: plane`). A deflated member raises `NeedsFetch`, and the snippet stages that member with
  `io.fetch(<zip url>::<member>)` (`access: file`): the zip's directory and the member's own compressed bytes,
  nothing else of the zip. `open_array` reads headers only (for a deflated member that means the member is
  staged at open).
- **Axes.** tifffile's `series[0].axes`, mapped to `czyx`: `Z`/`Q`/`I` → `z` (the pages of an ImageJ stack, of a
  tifffile 'shaped' file and of a plain or MetaMorph multi-page TIFF are z), `C`/`S` → `c`, `Y`, `X`. Size-1 axes
  other than y/x are dropped and the file's order is kept. Any other axis (`T`, ...) fails at open, naming the
  file's axes and shape; there is no axes override.
- **dtype.** The file's without `above`; uint8 with it.
- **Voxel size**, as the file states it: OME `PhysicalSize{X,Y,Z}`, or the `unit` and `spacing` lines of the
  first ImageDescription with `XResolution`/`YResolution` in pixels per that unit (ImageJ's calibration). A file
  that names no length unit (`unit= `, `pixel`, no line) has `voxel_size_nm: null`.
- **Reads.** A read takes the pages its region names and, of each page, the rows the region covers: one byte
  range where the page is plain rows (uncompressed, contiguous strips), the strips that hold the rows where it
  is stored in strips (deflate, LZW, with or without predictor), the whole page otherwise (tiles, JPEG, samples
  stored apart). `above` is applied to what was cut, so no more is decoded for a mask than for the stored values.

## Params

- `above` (optional, a number): the array is `stored > above` as uint8 0/1.
  - **How to choose it.** Set it on a label file whose foreground is "every value above some number", and name
    the evidence in `reasons`. `0` when the record says the mask is the image with everything else zeroed, or
    that it is binarised with `> 0`, or that it holds 0 and one other value (0/255). `harness describe --binding`
    on the label bound without `above` shows the first case by measurement: hundreds of `ids` on a plane, each
    in many components, at a `fraction_nonzero` well below 1. Bound with `above: 0` the same planes have one id,
    1, at the same `fraction_nonzero`.
  - Leave it out for raw images, and for labels whose values are ids or classes to keep.
  - It fails at open, naming the file's axes, shape and dtype, when it is not a finite number (a bool or a string
    is refused), when the file's integer type holds no value above it or none at or below it
    (`params.above 65535 would make a mask that is all 0: uint16 holds 0 to 65535, so it must be at least 0 and
    less than 65535; ...`), when the file's values are not real numbers, or when the array has a channel axis.
  - Negative values and NaN are not above 0: they are 0 in the mask. No value is tested for being whole, so a
    float file is compared as it is.

A member the zip does not have fails at open with what the zip offers: the TIFFs of the member's folder, or,
when that folder holds none, every folder of the zip with its number of files and one name. macOS `._<name>`
members are left out. No param needs `harness describe`'s format parsers: `above` comes from the record or from
`describe --binding`'s measurement of the bound array, member names from `harness list` or this snippet's error.

## The files of zenodo-7246415 (`training_data.zip`, 1,112,528,533 B)

All 320 TIFF members were read (headers and values). **Every member is deflated in the zip** (also the small
ones), so every array is `access: file`; the members inflate to 4,208,961,729 B together, the largest
(`zebrafish/mask/6.tif`) from 915,332 B to 419,450,008 B.

| members | TIFF | tifffile axes | array |
|---|---|---|---|
| `dorsal_closure/stack/`: 128 | MetaMorph (`Software: MetaSeries`), little-endian, uint16, 86 uncompressed strips a page | `IYX` | `zyx` 8x512x672 (126), 10x512x672 (2) |
| `dorsal_closure/stack/`: 20 | tifffile 'shaped', little-endian, uint16, uncompressed | `QYX` | `zyx` 8x1160x2300 (13), 9x1040x2300 (7) |
| `dorsal_closure/stack/`: 3 | ImageJ, big-endian, uint16, uncompressed | `ZYX` | `zyx` 8x512x672 |
| `dorsal_closure/mask/`: 115 | ImageJ, big-endian, uint16, uncompressed | `ZYX` | as stored uint16; `above: 0` → uint8 0/1 |
| `dorsal_closure/mask/`: 36 | tifffile 'shaped', little-endian, uint16, uncompressed | `QYX` | the same |
| `zebrafish/stack/`: 9 | ImageJ, big-endian, uint8, uncompressed | `ZYX` | `zyx`, 34 to 100 planes of 1024x1024, one 100x723x755 |
| `zebrafish/mask/`: 7 (0, 1, 2, 3, 5, 7, 8) | tifffile 'shaped', uint32, deflate in 64 strips of 16 rows | `QYX` | 0 and 255 (3.tif also 22 voxels of 1) → 0/1 |
| `zebrafish/mask/4.tif` | ImageJ, uint8, uncompressed | `ZYX` | 0 and 255 → 0/1 |
| `zebrafish/mask/6.tif` | ImageJ, float32, uncompressed | `ZYX` | 0.0 and 255.0 → 0/1 |

Voxel size: seven zebrafish stacks state `unit=micron`, 1.65 pixels per micron and `spacing` 0.9994 (2.tif),
1.995 (0, 1, 7) or 1.9988 (3, 5, 8): x/y 606.06 nm, z 999.4, 1995 or 1998.8 nm. Zebrafish stacks 4 and 6
(`unit= `), the zebrafish masks and every dorsal_closure file state none; the record's README gives it per subset.

### The dorsal_closure pairs are not the files of one name

The record pairs `stack/<name>.tif` with `mask/<name>.tif`. For zebrafish that holds: the nine shapes match, and
for the only two of one shape (3 and 5) the stack is bright under its own mask (mean 14.9 and 19.4 against 0.9
and 0.4 outside) and not under the other's (1.6 and 2.9). For dorsal_closure it does not. Since a mask is its
stack with the outside zeroed, the stack a mask was cut from is the one whose values its nonzero voxels hold, and
by that test **only 9 of the 151 masks belong to the stack of their own name** (`ubicad_eCad_0`, `_84`, `_85`,
`ubicad_eCad_Df(2L)55_0`, `_16` to `_20`). 29 same-name pairs differ in shape (all `knockin_eCad_*`, the one the
match met among them); in the other 113 the shapes agree and under 2 % of the mask's nonzero voxels hold the
stack's value. The numbers were given to the two folders independently; the strain prefix is kept.

Every mask was compared with every stack of its shape. 150 masks have exactly one stack that fits (the second
best stack agrees in under 2.2 % of the voxels) and no stack is taken twice:

`knockin_eCad_<n>` (44 masks; mask n ← stack m):

```
0←22 1←23 2←24 3←25 4←26 5←27 6←28 7←29 8←0 9←1 10←2 11←30 12←31 13←3 14←4 15←5
16←6 17←7 18←32 19←33 20←8 21←9 22←10 23←11 24←12 25←34 26←35 27←36 28←37 29←38 30←13 31←39
32←14 33←15 34←16 35←40 36←41 37←17 38←42 39←18 40←43 41←19 42←20 43←21
```

`ubicad_eCad_<n>` (86 masks; mask n ← stack m):

```
0←0 1←31 2←32 3←33 4←35 5←36 6←1 7←40 8←2 9←46 10←3 11←48 12←none 13←5 14←6 15←52
16←7 17←8 18←9 19←10 20←11 21←12 22←13 23←14 24←15 25←58 26←59 27←16 28←17 29←61 30←18 31←63
32←64 33←19 34←65 35←66 36←20 37←72 38←74 39←21 40←22 41←77 42←23 43←79 44←24 45←25 46←82 47←83
48←26 49←27 50←28 51←29 52←30 53←34 54←37 55←38 56←39 57←41 58←42 59←43 60←44 61←45 62←47 63←49
64←50 65←51 66←53 67←54 68←55 69←56 70←57 71←60 72←62 73←67 74←68 75←69 76←70 77←71 78←73 79←75
80←76 81←78 82←80 83←81 84←84 85←85
```

`ubicad_eCad_Df(2L)55_<n>` (21 masks; mask n ← stack m):

```
0←0 1←11 2←12 3←1 4←2 5←3 6←15 7←4 8←5 9←6 10←7 11←8 12←9 13←10 14←13 15←14
16←16 17←17 18←18 19←19 20←20
```

Read through this snippet (mask with `above: 0`, its stack as stored, whole arrays), the mask's 1-voxels hold the
stack's values to 99.97 % or more in 146 of these 150 pairs. The other four, and the one mask without a stack:

- mask `ubicad_eCad_12`: no stack of the zip holds its values (best 1.4 %). The one stack no mask was cut from is
  `ubicad_eCad_4` (under 1 % equal on every plane, correlation 0.62 over the mask's nonzero voxels). Neither can be bound.
- mask `knockin_eCad_1` ← stack `knockin_eCad_23` (86.9 %): the mask's plane 3 holds the values of the stack's
  plane 2; the other seven planes are equal.
- mask `ubicad_eCad_75` ← stack `ubicad_eCad_69` (76.2 %): the mask's plane 1 holds the stack's plane 0.
- mask `ubicad_eCad_30` ← stack `ubicad_eCad_18` (80.0 %): plane 2 holds the values of no plane of the stack.
- mask `ubicad_eCad_60` ← stack `ubicad_eCad_44` (96.9 %): the stack itself holds 0 in 1,029,160 voxels, 27,619
  of them under the mask; everywhere else the two are equal.

So the full binding is the 9 zebrafish pairs by name and 150 dorsal_closure pairs by this table (`pairs_with`
the raw that holds `stack/<prefix>_<m>.tif` for the label `mask/<prefix>_<n>.tif`), without mask `ubicad_eCad_12`
and stack `ubicad_eCad_4`; whether the four pairs with a foreign plane are kept is the binding's decision. Bound
by name, 113 pairs would pass smoke with a mask of another embryo.

## Example

`examples/zenodo-7246415-deepprojection-tissue-masks.yaml`: the nine zebrafish pairs, the record's sampled
dorsal_closure pair (`ubicad_eCad_0`, 8x512x672, one of the nine that pair by name) and a large one (mask
`knockin_eCad_13` with stack `knockin_eCad_3`, 9x1040x2300), every label with `above: 0`.

`harness smoke` on it against zenodo.org (2 min 29 s; three of the 22 members were in the cache already, so an
empty cache fetches about 10 MB more):

```json
{"ok": true, "shapes": {"raw": [[34, 1024, 1024], [41, 1024, 1024], [95, 1024, 1024], [49, 1024, 1024],
 [100, 723, 755], [49, 1024, 1024], [100, 1024, 1024], [76, 1024, 1024], [42, 1024, 1024], [8, 512, 672],
 [9, 1040, 2300]], "labels": [the same eleven shapes]}, "warnings": ["label 0: dtype uint8 is not the record's
 ['uint16', 'uint32']", ... the same for labels 1 to 10], "errors": [], "bytes_fetched": 67770598}
```

The warnings are the conversion this snippet exists for: the record describes the stored files.

What else was checked on the real files, through this snippet and the harness's loader and `io`:

- `harness describe --binding --planes 5`: label 9 (mask `ubicad_eCad_0`) has `fraction_nonzero` 0.5886 at
  z = 2 and 0.5348 at z = 4, each with one id, 1, in one component, where the issue measured 539 and 804 ids at
  0.59 and 0.53; label 10 has 0.6651 at z = 4, one id. On every plane of the eleven labels that holds anything,
  `id_min` = `id_max` = 1 (`zebrafish/mask/6.tif`, the float32 one, included). Raw 9 has min 162 and p50 367 on
  its middle plane; the zebrafish raws report the voxel sizes above.
- `harness crop --n 8 --seed 1`: 8 crops made (one draw rejected for content, one for overlap, one as
  unlabelled); in `harness preview`'s overlays the mask outline follows the tissue sheet. `harness verify` finds
  one thing on each crop, `crop.json has no licence`: the issue's record block carries none.
- Against zenodo.org: mask `ubicad_eCad_0` and mask `knockin_eCad_13` with `above: 0` read whole are {0, 1},
  equal to `stored > 0` (stored: 891 values, 0 to 1502, and 720 values, 0 to 2068), fractions 0.3583 and 0.2233
  of the volume; 200 random regions of each (single planes, rows, boxes with steps, reversed runs) equal the
  same index of the whole. A member that does not exist (`dorsal_closure/mask/nope.tif`) fails with the
  folder's 151 TIFFs.
- Zenodo answered most requests of that hour with 429 (4 answers in 28 requests at one point), which `io` waits
  out; that is why the following was done on one copy of the zip, downloaded once and served by the harness's
  range server on localhost: all 320 members opened and read whole through the snippet equal `tifffile.imread`
  of the member, in axes `zyx`, shape and dtype; every one of the 160 masks with `above: 0` equals `stored > 0`,
  holds nothing but 0 and 1 and has the shape of the stored file, and 20 random regions of each equal the same
  index of the whole. The pair table above was computed on that copy too.

Not from real data, on files written for the purpose and served by the harness's range server (71 cases):
stored and deflated members and plain URLs; uint8, uint16, uint32, int16, float32 and float64 0/255 masks,
uncompressed, in zlib and LZW strips (with predictor), in several uncompressed strips, tiled and big-endian;
1-bit files; negative values, NaN and infinities; `above` as 0, as a float, at the edges of the type, out of
range, as a bool, a string, NaN and a list; RGB and planar RGB pages (as stored; `above` refused); a single page
(`yx`); an ImageJ hyperstack (`zcyx`) and a time series (refused with its axes); ImageJ and OME calibration and
`unit= `; ints, steps, reversed and empty slices; 100 rows of an 8 MiB page read with 2 MiB fetched, for an
uncompressed page and for one in zlib strips; the Orientation refusal; missing members.

## Known limits

- A deflated member is staged whole at open, however large (deflate has no way in but from its start). Here that
  is every member; a binding of all 159 pairs stages the whole 1.1 GB, member by member.
- `above` is one threshold on stored values. It does not separate ids, fill holes or drop specks: the 22 voxels
  of value 1 in `zebrafish/mask/3.tif` are foreground like the 255s, and a zero that the image itself holds
  inside the tissue is background (stack `ubicad_eCad_44` has such zeros).
- The snippet reads one file and knows nothing of pairs: that a mask belongs to the raw it is bound to is the
  binding's claim. The table above is where it comes from for this deposit.
- No axes override: a file whose axes do not map to `czyx` (`T`, ...) is refused, naming them.
- A server that cannot serve ranges of the zip cannot serve one member either.
- The TIFF Orientation tag is not applied; a file whose tag is 2 to 8 is refused at open (the MetaMorph stacks
  here carry 1).
- A stack with one IFD for all its planes (ImageJ over 4 GiB) is refused at open.
- Only `series[0]`; no choice of one channel, and `above` is refused on an array with a channel axis.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
