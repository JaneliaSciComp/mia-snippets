# jpeg-png-rar4-zip-member-class-canvas-i1465

The JPEG and PNG pictures of one **RAR 4 archive** (the format of RAR 1.5 to 4.x, first bytes
`Rar!\x1a\x07\x00`) that is a **member of a zip** (`<zip url>::<member>`) or lies at a plain URL, chosen by a
glob over the member names: one file per z plane on a canvas (`zcyx`, R, G, B as c), and the class that each
file's folder stands for as a label on the same planes (`zyx`). The files may be JPEG and PNG mixed, grey and
colour mixed, of differing height and width, and named anything: what a file is, is told by its first bytes.

Written for `mendeley-38jtn4nzs6-parasite-species-microscopy` (issue #1465): `Parasite Data Set.rar`, 34,298
single-cell crops of blood smears in ten folders `Parasite Data Set/<class>_<count>/`, with the folder's name as
the only label. Mendeley Data serves the archive only inside the deposit's whole-dataset zip, where it is
deflated. `png-jpeg-bmp-rar5-class-canvas-i1096` presents such folders this way but reads RAR 5 at a plain URL;
`tiff-rar4-canvas-class-table-i928` and `bmp-png-rar4-zip-member-paired-masks-i1394` read RAR 4 but no JPEG and
no class of a folder. This snippet is the RAR 4 reader of the latter two under the presentation of the first.

## What it reads

- **url**: one. `<zip url>::<member>` for an archive that is a member of a zip, or the plain url of the
  archive. The archive is staged whole, once, with `io.fetch`, which inflates a zip member and checks it
  against the zip's CRC: a deflated member cannot be read by range, and a RAR 4 archive has no directory, so
  the headers of an archive of small pictures lie in every block of it. A member the zip does not have, and a
  plain url that is a zip, raise with the zip's member names.
- **the archive**: RAR 4, read by the snippet's own reader, since no dependency on the allowlist reads RAR and
  a snippet runs no subprocess: the chain of block headers is walked from the signature (the CRC of the main and
  file headers checked; directories, comment and recovery blocks passed over; no member's data read), stored
  members (method `0x30`) are taken as they are, and compressed members (methods `0x31` to `0x35`, unpack
  version 29, what RAR 3 and 4 write) are unpacked by an implementation of that algorithm's LZ blocks (Huffman
  coded literals, matches, repeated distances; several blocks with new tables). Every member read whole is
  checked against the CRC-32 of its header. Refused, with the reason: RAR 5 archives, encrypted headers or
  members, multi-volume archives, solid members, other unpack versions, PPMd blocks, and members packed with a
  RAR filter (VM code; no member of the archive this was written for has one). Names are the header's bytes
  (UTF-8, else Latin-1) or RAR's packed UTF-16 form, with `\` written as `/`.
- **the files**: the members `members` matches, sorted by name with runs of digits as numbers (`a9_2` before
  `a10_0`); file k is plane k. macOS sidecars (`__MACOSX/`, `._x`) are never matched by a glob. By its first
  bytes a file is
  - a JPEG of 8 bits, grey or colour (3 components), as the decoder gives it (`imagecodecs.jpeg8_decode`,
    libjpeg-turbo; EXIF orientation is not applied);
  - a PNG of 8 bits: grey, grey with alpha, RGB, RGB with alpha, or palette (1, 2, 4 or 8 bits, each index read
    as its palette colour).

  Anything else matched raises at open and names the files by what they are: a 16-bit PNG, a grey PNG of 1, 2
  or 4 bits, a 12-bit or four-component JPEG, a file that is neither.
- **the raw** (no `classes`): `zcyx`, `(files, 3, canvas height, canvas width)`, `uint8`, c = R, G, B. A colour
  file gives its samples as stored (PNG) or decoded (JPEG). A grey file gives its one sample as R, G and B,
  unchanged, so that the grey and the colour files of a folder are one array. An alpha sample is left out;
  nothing is blended against a background.
- **the label** (`classes` given): `zyx`, `(files, canvas height, canvas width)`, `uint8`. Plane k holds the id
  that `classes` gives the folder file k lies in, over the height x width of file k, and 0 beyond. The size is
  from the file's header; the label decodes no pixel. It is a class of the whole picture, not an outline of
  anything in it.
- **the canvas**: every plane has one height and width. File k sits unchanged at the top left of plane k, rows
  0 to h-1 and columns 0 to w-1, and the rest of the plane is 0, which is not data. Nothing is cropped, padded
  with anything but 0, or resampled. The sizes are read from every matched file's header at open: the PNG IHDR,
  the JPEG frame header (SOF), found behind whatever segments precede it.
- **z** is the place of a file in the sorted names: independent 2D pictures, not a depth and not a time.
- `access` is `plane` (a picture is one compressed stream; the plane decoded last is kept, so the three
  channels and further boxes of one picture cost one decode); `voxel_size_nm` is None (JFIF density and PNG
  pHYs are print densities, not a pixel size).

## Params, and how each is chosen

None needs `harness describe`: each error lists what the archive offers.

- **`members`** (needed): a glob over the full member names, `fnmatch` syntax, case-sensitive, whose `*` also
  crosses `/`; or one member's full name. Bind without it once. The error lists the archive's folders as ready
  globs, each with its files by ending, what the pictures are by their first bytes, and the range and median of
  their heights and widths, then the globs that span the folders of one parent:
  `'Parasite Data Set/Leukocyte_1000X_461/*' (169 .jpg, 292 .png; 292 8-bit RGB with alpha PNG, 169 8-bit colour
  JPEG; 51 to 544 high and 48 to 529 wide, half at most 100 high and 94 wide); ... A glob that spans the folders
  of one parent: 'Parasite Data Set/*' (34298)`. A glob that matches nothing raises with the same list. Take one
  glob per class folder: an array's planes are as large as its largest picture, so a folder of 18 x 18 crops
  bound together with one of 350 x 350 crops is a corner of each plane.
- **`classes`** (the label): a mapping of folder names to ids from 1 to 255. The class of a file is the last
  folder of its member name. Bind `classes: {}` once: the error lists the folders of the matched files with
  their file counts. Every folder among the matches needs an id (the error names the ones without); names that
  no matched file lies in may be listed, so the labels of several arrays can share one mapping. Which id a
  folder gets is the binding's choice.
- **`canvas`** (optional): `[height, width]` of every plane; the array then holds the matched pictures that fit
  on it and leaves the larger ones out, on the raw and on its label alike. Leave it out to keep every matched
  picture on the smallest canvas that holds them all. Bind `canvas: sizes` to see what the choice costs: the
  error gives the range of the heights and widths, the sizes that hold half, 90% and 99% of the pictures, how
  many fit on canvases of 32, 64, 128, ..., and the largest files by name.
- **`above`** (optional): `[height, width]`; the array leaves out the matched pictures that fit on a canvas of
  that size and holds the ones that are higher or wider. With `canvas` it holds one band of sizes, so that the
  arrays of a binding hold each picture of a folder once, on planes near its own size: `canvas: [256, 256]`,
  then `canvas: [384, 384], above: [256, 256]`, then `above: [384, 384]` alone (whose plane is the largest
  height and width among the pictures it holds). It is for a folder whose pictures differ several times in
  size, as the crops of one cell type taken at several magnifications do here: on one canvas for all of them a
  small picture is a corner of a plane that is mostly 0, and a 256 x 256 box drawn on such a plane is mostly
  canvas. Choose the edges from the error of `canvas: sizes`, which counts the pictures that fit on 32, 64,
  128, ...; a band that holds no picture raises with the same list.

A raw and its label take the same `members`, `canvas` and `above`; the label adds `classes`.

## Cost

- The archive is fetched once per job (here 163,496,154 bytes for the zip's deflated member and its directory;
  the archive is 164,243,153) and kept in the job's cache; listing it walks its 34,000 block headers in 0.2 s.
- Open reads the header of every matched member: the first bytes of a stored member, the start of a compressed
  one unpacked (the first 1,024 bytes, more where a JPEG's frame header lies deeper). That is about 0.7 ms a
  compressed member in pure Python: 27 s for the 34,298 members here. The listing and the headers are kept for
  the process, so the arrays of one binding, raws and labels, read each header once. The error for a missing
  `members` reads the headers of the first 40 folders' files at the same price.
- A read of a raw plane unpacks its member whole (about 1.3 ms for a 4 kB JPEG), checks the CRC-32 and decodes
  it. A read of a label plane touches no file.

## Limits

- One archive per array; a multi-volume, solid or encrypted archive, RAR 5, and members packed with PPMd or a
  RAR filter are refused, naming the member and the reason. (RAR lays filters over uncompressed pictures and
  audio, as in `bmp-png-rar4-zip-member-paired-masks-i1394`'s BMPs; JPEG and PNG data is not such.)
- The header bytes unpacked at open are not covered by a check of their own; the member's CRC-32 is checked
  when its plane is read, and a picture that decodes to another height or width than its header stated raises.
- Pictures of 16 bits, CMYK JPEGs and other formats are refused, not converted.
- The canvas beyond a picture is 0 in the raw and in the label: a consumer tells the picture from the canvas by
  the label (the class id covers exactly the picture), not by the raw's values, since a picture may hold black
  pixels of its own (61 of the 292 PNGs here have fully transparent pixels stored as black).
- z has no meaning beyond the order of the names; neighbouring planes are unrelated pictures.
