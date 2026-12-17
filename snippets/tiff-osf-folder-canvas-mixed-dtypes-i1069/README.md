# tiff-osf-folder-canvas-mixed-dtypes-i1069

Single-page grey TIFF files of differing height and width, and of differing integer sample types, that lie in a
folder of an OSF project (osf.io), one file per z plane (`zyx`), each on a canvas the binding gives. The files are
found through the OSF API's listing of the folder, which is a JSON:API document and not an HTML index:
`harness list` finds no entry in it, so no glob url can stand for the files.

It reads what `tiff-osf-folder-canvas-krokicki-109` reads, in the same way (listing, `glob`, `pair`, `canvas`,
`count`), and in addition files of several integer types in one array, which that snippet refuses plane by plane
("dtype int16 differs from the first file's uint16"). It does not supersede it: bound without `dtype` it reads
the same arrays.

Written for `osf-xmury-omnipose-bact-phase` (issue #1069): the Omnipose bact_phase set,
`bact_phase/{train,test}_sorted/<group>/<name>.tif` with `<name>_masks.tif`, 397 image/mask pairs in 165 sizes.
The images are all uint16. The masks are of three sample types: uint16 (162 files: all of `test_sorted/`, and
`train_sorted/A22/`), int8 (167) and int16 (68), with ids from 0 to 1412 and no negative value in any file.

## What it reads

- **url**: one, the API's listing of a folder, `https://api.osf.io/v2/nodes/<node>/files/<provider>/<folder id>/`.
  No `::`: the pattern for the files goes in `glob`.
- **the listing**: the url is fetched as given and every page of it read (`links.next`). A subfolder is listed
  through its `relationships.files` link, 100 entries a page, when a path in it can match `glob`: when its path
  begins as the glob does before its first wildcard. A file's path is its names below the bound folder,
  `bact_phase/train_sorted/5I_crop/5I_crop_ensemble_4.tif`.
- **the files**: single-page TIFFs with one sample per pixel (YX), any compression tifffile reads. A file with
  several pages or with colour samples raises.
- **the array**: `zyx`, `(files, canvas height, canvas width)`. Plane z is file z: its pixels unchanged in the
  centre of the plane, at row `(height - h) // 2` and column `(width - w) // 2`, and 0 around them. Nothing is
  cropped or resampled. `access` is `plane`, `voxel_size_nm` is None (the files carry no pixel size, or only the
  72 dpi print size of the program that wrote them).
- **the sample type**: the array's dtype is `dtype` when the binding gives it, else the first file's.
  - With `dtype` (uint8, int8, uint16, int16, uint32 or int32): a file of that type, or of a type whose every
    value it holds (uint8 in uint16; uint16, int16 and int8 in int32; a 1-bit file in any), is read as it is.
    A file of another integer type (int16 or int8 in a uint16 array, uint16 in an int16 array) is decoded and
    its smallest and largest value compared with the dtype's range: when they fit, the plane holds the file's
    values, and when they do not, the read raises with the file's name, type and value range and the type that
    would hold them. No value is clipped, wrapped, rescaled or rounded, so a plane always holds its file's
    numbers. A file that is not of an integer type (float32) raises.
  - Without `dtype`: every file must be of the first file's type (integer or float); a file of another type
    raises when its plane is read, naming both types and the narrowest type that holds every value of both.

`open_array` reads the listing and the header of the first file, whatever the params: no other header is read at
open. `read` fetches the file of each plane it is asked for, whole, and decodes it; the last plane is kept.

## Params, and how each is chosen

None needs `harness describe`: bind without a param and the error says what the folder offers.

- `glob` (needed): fnmatch pattern over the file paths below the folder; `*` also crosses `/`. Bound without it,
  open fails and lists the folders with the number of files and the first names of each. Choose a pattern that
  takes one kind of file: `bact_phase/*.tif` with `pair` for the images, `bact_phase/*_masks.tif` for their
  masks. A glob that matches nothing gets the same list.
- `pair` (optional): `[this, other]`, the name ending of this array's files and that of their partners:
  `['.tif', '_masks.tif']` on the images, `['_masks.tif', '.tif']` on the masks. A file `<stem><this>` is kept
  only when `<stem><other>` is in the same folder, and the planes are ordered by `<stem>`. Give it on both arrays
  of a raw and its labels: they then hold the same stems in the same order. Without it the planes are ordered by
  path, and the order of an image array and a mask array differs (`a_1.tif` sorts before `a_11.tif`,
  `a_1_masks.tif` after `a_11_masks.tif`). With `pair`, a plane is read only when its file and its partner have
  one height and width (the partner's header is read for it), since each is centred by its own size.
- `canvas` (needed): `[height, width]` of every plane. Bound without it, open fetches every file of the array,
  reads its header and fails with the range of the heights and widths, the tallest and the widest file,
  `canvas: [H, W]`, the smallest canvas that holds them all, and the sample types (next param). A raw and its
  labels take the same canvas. A file larger than the canvas raises when its plane is read (the first file at
  open), with the same statement.
- `count` (optional): the number of planes the array must have; open fails on another number. smoke's `shapes`
  gives it.
- `dtype` (optional): the integer type the array presents its files in, needed when they are not of one type.
  Two errors say what the files offer:
  - the statement open makes without `canvas` ends with the types of all files, most frequent first:
    `They are of 3 sample types: uint16 (N files, the first <path>), int16 (...), int8 (...); params.dtype: int32
    holds every value of each; another of uint8, int8, uint16, int16, uint32, int32 holds a file of a type it
    does not cover as far as that file's values allow ...`, or `Their sample type is uint16 (397 files, ...)`
    when there is one, and then no `dtype` is needed;
  - bound with `canvas` and without `dtype`, a plane whose file is not of the first file's type raises when it
    is read: `<path>: sample type int16 differs from the first file's uint16 (<first path>) and the binding gives
    no params.dtype ... params.dtype: int32 holds every value of each`.

  Two ways to choose. The type the error names holds every file whatever its values, and no read of it can fail
  on a value: take it when nothing is known about the values. A narrower type, that of most files or the
  record's, is right when the other files' values are known to fit it, as label ids are known not to be
  negative: then a file that breaks the expectation (a negative id in an int16 mask under uint16) raises when it
  is read instead of being presented, and the error names the file and its values. No pair of uint32 and a signed
  type has a holding type among the six; the values then decide under either.

## Known limits

- **Integer types only under `dtype`.** `dtype` is one of uint8, int8, uint16, int16, uint32, int32. Float files
  are read only as an array of one type without `dtype`; floats and integers in one array raise, as do 64-bit
  values that int32 and uint32 do not hold.
- **A value check costs a pass over the file.** A file whose type the dtype does not cover is searched for its
  smallest and largest value when its plane is read (the file is decoded whole in any case).
- **What `dtype` does not find at open.** Only the first file's header is read at open, so a file of a type or
  with values the dtype cannot hold is found when its plane is read, not before.
- **Rate limits.** A file costs files.osf.io two requests (the HEAD and the GET that `io.fetch` makes; the GET is
  redirected to the object storage). While this snippet was written, files.osf.io answered 429 after 100 to 190
  requests and went on doing so for about 5 minutes; the harness waits and asks again, so reading all 794 files
  of the two arrays took 65 minutes, and the measurement without `canvas` (every file of one array) takes about
  half of that. A job that reads a few planes does not meet it. Files are fetched one after another for this
  reason.
- **Where the files are read.** A file is read from the `links.upload` url of its listing entry (its storage
  url, `https://files.osf.io/v1/resources/<node>/providers/<provider>/<id>`), which is where `links.download`
  (`https://osf.io/download/<id>/`) redirects to; an entry without it is read from `links.download`. This spares
  osf.io a request per read. The job needs the hosts `api.osf.io`, `files.osf.io` and the storage host the
  latter redirects to.
- **Whole files.** Every file is fetched whole (`io.fetch`), so it suits files of a few MB at most. The dataset
  cache keeps them, and a job without the hosts reads the listing and the files from there.
- **A changing listing.** The listing's JSON carries each file's download count and has no ETag, so its cache
  entry is told apart by its length alone; a count that gains a digit between the HEAD and the GET of a page
  fails that open with a length error, and a rerun reads it.
- One url, one folder tree; at most 200 listing pages. Partners are told by name ending in one folder, not by
  folder (`images/` and `masks/`).
- No colour, no multi-page files, no fill value other than 0. The 0 around a file is not data.

## Tested on

`examples/osf-xmury-omnipose-bact-phase.yaml`: raw and labels `zyx (397, 2038, 2048) uint16`, the labels with
`dtype: uint16`, the raw without `dtype`. z 0..147 are `test_sorted/`, 148..396 `train_sorted/`.

- Every plane of both arrays (794) was read through the snippet, whole and as a 256x256 region, and compared with
  its file decoded by tifffile and centred on 2038x2048: all equal, each in the array's uint16. The stems of the
  two arrays are the same 397 in the same order, and every image has its mask's height and width.
- The masks: 162 uint16 files (ids 0..1412), 167 int8 (0..127) and 68 int16 (0..763), all uncompressed or
  PackBits. Among the planes read after the first mask by stem (z=0,
  `bact_phase/test_sorted/5I_crop/5I_crop_ensemble_1_masks.tif`, uint16, ids 0..652):
  z=198 `bact_phase/train_sorted/bthai/bthai_f_t010xy1_tile_1_masks.tif` (int16, 515x516, ids 0..132),
  z=330 `bact_phase/train_sorted/hpylori/Hpylori_ensemble_6_masks.tif` (int8, 597x593, ids 0..15) and
  z=150 `bact_phase/train_sorted/5I_crop/5I_crop_ensemble_4_masks.tif` (int16, 600x575, ids 0..552: the record's
  sample). `tiff-osf-folder-canvas-krokicki-109` refused z=198 and z=330.
- The images: 397 uint16 files, 0..65535 over the set.
- `harness smoke`: ok, with the warning `label 0: dtype uint16 is not the record's ['int16']` (the record's
  sample mask is one of the int16 files). `harness describe --binding --planes 3` measured the label planes z=66
  (10 ids), z=198 (132 ids) and z=330 (15 ids), each id one connected component. `harness crop --n 4` wrote four
  crops from z=22 and z=113.
- Synthetic files through the loader (not part of the repository: a pull request adds one snippet directory and
  nothing else): uint16, int16, int8, uint8, big-endian int16, uint32 and 1-bit files in one array under uint16,
  int16 and int32; a negative value and a value over 65535 raising under uint16 with the file, its range and the
  type that holds it; the errors without `dtype` and without `canvas`; float files with and without `dtype`.
