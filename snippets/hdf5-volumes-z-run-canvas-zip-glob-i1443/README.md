# hdf5-volumes-z-run-canvas-zip-glob-i1443

Reads a **set of independent 3-D HDF5 volumes, one file per volume, that differ in depth, height, width and
dtype**, chosen by a glob over the members of one zip, as **one `zyx` array**. Written for Zenodo 14330011
(SynapseNet training data): `synapse-net.zip`, 5.5 GB, 351 deflated `.h5` members of 10 to 30 MB, each a TEM
tomogram `raw` with `labels/vesicles` or `labels/AZ` next to it.

**This snippet adds voxels the files do not hold.** An array has one shape, so:

- **z-run.** The files follow each other along z in the order of the urls, a glob's matches sorted by member
  path as text (`io.expand`). File k is the planes `start_k = depth_0 + ... + depth_(k-1)` onwards, `depth_k` of
  them. Every plane of the array is one plane of one file; a plane never joins two files.
- **canvas.** The array is as high and as wide as the largest file. A file's voxel `(p, y, x)` is array voxel
  `(start_k + p, y, x)`: its planes lie unchanged at the canvas origin, and the array is **0** beyond the file's
  own height and width. The fill is 0 for a raw and for a label alike.
- The array is `(sum of depths, largest height, largest width)`; one file bound alone is that file, without fill.

## Params

| param | |
|---|---|
| `key` | the HDF5 path of the 3-D `(z, y, x)` dataset read from every file: `raw`, `labels/vesicles`, `labels/AZ` |
| `layout_key` | the dataset whose shapes lay the files out, when `key`'s own header cannot be read at open (below): `raw` |
| `dtype` | the array's dtype. Needed with `layout_key`; otherwise it is taken from the files |

How each is chosen, with no tool but `harness smoke` (nothing here needs `harness describe`):

- `key`: open without it (or with a wrong one). The error lists the first file's datasets of numbers with
  dtype, shape and the byte at which each header lies:
  `the file's datasets of numbers (dtype, shape, where its header lies): labels/vesicles (uint32 [84, 446, 290],
  header at byte 9111564), raw (int8 [84, 446, 290], header at byte 800) of 9889258 bytes`.
- `layout_key` and `dtype`: bind `key` alone first. Where the dataset's header lies at the file's start, that is
  all: shapes and dtypes come from the files. Where it does not, the open raises an error that says to set
  `layout_key` to the dataset of the same shape with the lowest `header at byte` and to set `dtype`; with
  `layout_key` but no `dtype`, the error names the first file's dtype. `dtype` is the type that holds every
  file's values: the widest the files are known to have (`int16` where `labels/AZ` is int8 in most files and
  int16 in some).
- A glob that matches nothing raises with the zip's folders and their file counts. The pattern is matched
  against the whole member path, and `*` also crosses `/`.

## Why `layout_key`: where an HDF5 header lies

An array needs every file's shape before it is opened, and a deflated zip member starts only at its first byte.
HDF5 writes a dataset's header where the file ended when the dataset was created. In these files `raw` was
written first: its header is at byte 800 and everything h5py reads to state its shape and dtype lies in the first
4.5 kB. `labels/...` was created after `raw`'s chunks were written: its group and header lie behind them, at 92%
of the file (byte 9111564 of 9889258 in `vesicles/test/chemical_fixation/tomogram-004.h5`). Reading the label
headers of 351 files would fetch the zip nearly whole (5.5 GB at 0.2 to 0.75 MB/s).

So an array of `labels/...` is laid out by the shapes of `raw` (`layout_key: raw`) and takes its dtype from the
binding, and **nothing is assumed**: at open the first file is fetched whole and its `key` checked (it exists,
is 3-D, has the layout's shape); every other file is checked the same way when a read first reaches it, and a
label that is not on its raw's grid raises, naming the file and both shapes.

## How a label lines up with its raw

A raw (`key: raw`) and its label (`key: labels/..., layout_key: raw`) bound to **the same urls** have the same
files in the same order and the same layout, computed once in a job from the same headers: file k's label voxel
`(p, y, x)` and raw voxel `(p, y, x)` are the same array voxel. The harness pairs them by `pairs_with`; nothing
else ties them, so the two entries must name the same glob.

## dtype: files of unlike type in one array

Values are never changed. Without `dtype` the array has numpy's promotion of the files' own types, which holds
every file's values as they are: int8 where all are int8, **int16 where int8 and int16 files share a folder**
(an int8 file's -128..127 stay -128..127). Integer files that only a float would hold together (int64 with
uint64) are refused. With `dtype`, a file's block is converted only where its type always fits or every value
read fits; a value that does not fit raises at the read, naming the file and the type that would hold it.

The int8 and int16 raws are on unlike scales (the int8 files read fill -128..127; the int16 file
`20190524_09204_F4_SC_07_SP.h5` holds -825 to 1880). The snippet does not rescale: that is not a reader's work
(SPEC §2).

## What a read costs

- **Open.** The zip's directory, then for each deflated member its local header and the start of its data: the
  member is inflated from its first byte only as far as h5py asks while it reads the layout dataset's header
  (16 kB of the zip, 4.5 kB inflated), through range reads of the zip. `io` reads in 1 MiB blocks, so that is
  **one 1 MiB block per member**, all asked for at once (`io.read_many`, four requests in flight). No member is
  fetched whole for the layout; with `layout_key`, the first file is (once, shared with the reads). The arrays of
  one job that share urls and layout dataset (a raw and its label) share one measurement. A header that is not
  within the first 1 MiB of the inflated file is not chased: that is the `layout_key` error.
- **Read.** The members the box's planes lie in, each fetched whole once with `io.fetch` (CRC-checked, kept in
  the dataset cache; the raw and the label of a file are one member), and h5py reads the box from the staged
  file, decoding only the chunks under it. A member is taken whole because a deflated stream cannot be entered
  in the middle and a chunked dataset's index lies all over the file (the B-tree nodes of `raw` in tomogram-004
  are at bytes 1400, 2406720, 3083762, ... 8075426), so even plane 0 needs most of the stream.
- **Access** is `plane`: a box costs its plane's file, and crops drawn on one plane share it. It is reported the
  same for members `io` reads by range, so that every job draws alike.
- A stored member, a plain url and a member that an offline job finds in the dataset cache are read through
  `io.open` (h5py by range, header and boxes alike), with no zip range reads of this snippet's own.

## Must not get wrong

- **z is not depth across files**, and the array's z says nothing about which tomogram a plane is from except
  through the order of `harness list <url>` and the depths. A box one plane deep never joins files; a deeper one
  can.
- **The fill is not data.** 0 is inside the range of an int8 raw (mid grey) and below that of the int16 files; in
  a label it reads as background. Which part of a plane is the file is not in the array.
- **Instance ids start again in every file.** `labels/vesicles` ids are per tomogram: the same id on planes of
  two files is two vesicles. The snippet returns the stored ids and does not renumber them.
- **`labels/AZ` is binary with an unlike foreground value** (2 in some files, 8 in others): nonzero is active
  zone; the values are not classes. Returned as stored.
- **File names repeat across folders** (`tomogram-004.h5` under `vesicles/test/chemical_fixation` and
  `vesicles/train/single_axis_tem`): files are told apart by their whole member path, and a file named by two
  urls of one array raises.
- No voxel size: the files carry no attributes, and files of one array need not share one. `voxel_size_nm` is
  `None`.

## Known limits

- Every job pays the open: 1 MiB per deflated member (368 MB for the example binding, most of what a small job
  fetches), because the layout is measured, not bound. A variant that pins the shapes in the binding, as
  `tiff-zstacks-canvas-glob-i918` does, would open for the cost of the directory; it would be a new snippet.
- With a canvas wider than a file, a crop can hold fill beside the file (a file 290 wide on a canvas 446 wide
  under a 256 crop). The harness's content filter drops a crop that is nearly all one value.
- A wrong `dtype`, or a label off its raw's grid, is noticed when the file is read, the first file at open.
- 3-D datasets of numbers only (no 2-D planes, channels or time; `hdf5-dataset-zip-glob-i436` reads a 2-D
  dataset per file). Stored and deflated members; no other zip method, no encryption.
- The files of a glob are those the zip lists when the array is opened; planes move if the zip changes.

## Example

`examples/zenodo-14330011-synapsenet-training-tem-tomograms.yaml`: two raws and their labels, one glob per top
folder. Tested on the data (2026-12-18):

- **Layout.** The zip's directory has 351 `.h5` members, all deflated. `vesicles/*/*/*.h5` (175 files) opens as
  `zyx [17220, 446, 446]` and `active_zones/*/*/*.h5` (176 files) as `[17826, 446, 446]`, both raws int16 (int8
  and int16 files in each folder), each label with its raw's shape.
- **Against the files read apart.** The three files the issue names were staged whole by the harness
  (`io.fetch`, CRC-checked) and read with h5py alone, then compared with the arrays, a raw and its label each:
  `vesicles/test/chemical_fixation/tomogram-004.h5` (int8 `[84, 446, 290]`, raw -128..127, labels uint32 with
  239 values) in an array of that folder's three files (`[274, 446, 390]`, the others 95 planes of 446 x 390 and
  446 x 354); `active_zones/test/chemical_fixation/20171006_05_MS.h5` (int8 `[84, 446, 446]`, `labels/AZ` int8
  with values 0 and 2) and `active_zones/test/single_axis_tem/20190524_09204_F4_SC_07_SP.h5` (int16
  `[93, 446, 446]`, raw -825..1880, `labels/AZ` int16 with values 0 and 8) in one int16 array of seven files.
  In every case the file's whole volume equals its run of planes at the canvas origin, the array is 0 beyond
  the file's height and width, a 256 box and a stepped, reversed region are equal, and a box over the joint of
  files 0 and 1 holds the last planes of one and the first of the other.
- **`harness smoke`** on the example binding: `ok: true`, shapes as above, 399,211,202 bytes in 17 min 15 s (one
  1 MiB block per member at about 0.36 MB/s, then the first vesicle file whole for the patch and the first file
  of each label array). Warnings, all three about the record's dtypes: `raw 0: dtype int16 is not the record's
  ['int8']`, the same for raw 1, and `label 1: dtype int16 is not the record's ['int8', 'uint32']`.
- **`harness crop --n 4`**: 4 of 4 made, 483,715,202 bytes in 27 min; 9 draws rejected for overlap and 3 as
  unlabelled, none by the content filter; one vesicle crop (plane 1449) and three active-zone crops, two of the
  four placed on an annotation. The overlays of two were looked at: vesicle outlines lie on the vesicles, and
  the active-zone outline lies along a membrane. `harness verify` reports one error, the same for each crop:
  `crop.json has no licence`; the record block of the issue carries no licence.

Synthetic files over the harness's range server (not committed: a PR adds one directory) covered: deflated and
stored zips, a plain url, files of unlike shape and dtype against a canvas built with numpy (boxes, single
planes, stepped and reversed regions, a region over a file joint, empty and out-of-range regions), an offline
job reading from the dataset cache with no request, a read fetching only its member, every error above, a label
off its raw's grid, values that do not fit `dtype`, and a byte cap that stays `BudgetExceeded` through h5py.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
