# tiff-lsm-sample-zip-glob-i413

Reads a set of **single-page TIFFs**, chosen by glob from the members of a zip (or from an HTTP directory index,
or listed one by one), as one array: **one file per z plane, in plain name order** (`zyx`), each plane **one
sample** of its file. It reads ordinary grey TIFFs, and it reads the files it was written for: **single-page
Zeiss LSM files**, on which tifffile, and so every TIFF snippet before this one and `harness describe`, stop with
`IndexError: index out of range`.

## The files it was written for

BBBC019 `Init.zip::Init/images/*.tif`: 22 files of 3,146,442 bytes under a `.tif` name. Each is a little-endian
baseline TIFF of **one page**: 1024x1024, `uint8`, uncompressed, three samples a pixel stored one plane per
sample (PlanarConfiguration 2, three strips of 1024 rows) under photometric RGB, Make `Carl Zeiss, Oberkochen,
Germany`, Model `Laser Scan Microscope`, Software `ZIF 1.81 MAR-93`, and **tag 34412 (CZ_LSMINFO)**, 432 bytes
that start `LI 03 00`.

- **Why the readers failed.** tifffile takes tag 34412 to mean an LSM 510 file, in which every image page is
  followed by a thumbnail page, and on opening looks at the second page (`pages[1].compression`). These files
  have one page, so `TiffFile(...)` itself raises `IndexError: index out of range` before any reader's own
  code runs. The snippet opens every file with `is_lsm=False`: the page is then read as the plain TIFF it is.
  The CZ_LSMINFO block of these files is not the LSM 510's (tifffile calls it invalid) and the snippet does not
  interpret it; tifffile's log line about it is kept out of the job's log.
- **What the three samples are.** Not the red, green and blue of a picture: the channels of the scan. In every
  one of the 22 files sample 2 is 0 everywhere; sample 1 is the transmitted-light (DIC) image, the one the
  dataset is about and the manual masks were drawn on; sample 0 is a dim fluorescence channel. An array of this
  snippet is **one** of them, named by `sample`.

## Params

- **`sample`** (int): the 0-based index of the one sample of every file that the array holds. Needed when the
  files have several samples a pixel; not accepted when they have one (a grey file needs no param). It is chosen
  from the snippet's own error. Open the array without it and the error states the file's layout, the choices,
  and what each sample of the first file measures:

  ```
  <zip>::Init/images/a020.tif holds 3 samples a pixel (a TIFF of 1 page, the first uint8 1024x1024 (height x
  width), 8 bits a sample, 3 samples a pixel, one plane per sample (planar), photometric RGB, compression NONE,
  in strips of 1024 rows; a Zeiss LSM file (tag 34412, CZ_LSMINFO); Software 'ZIF 1.81 MAR-93') and an array of
  tiff-lsm-sample-zip-glob-i413 is one of them: set params.sample to one of 0, 1, 2 (it is not given). In this
  file sample 0 holds 5..255, mean 21.17; sample 1 holds 0..255, mean 44.64; sample 2 is 0 everywhere. ...
  ```

  A sample that is one value everywhere is an unused channel; one `(equal to sample 0)` is a copy. Between two
  channels that both hold an image the numbers do not say which is the transmitted-light one: bind each in a
  test binding and look at a crop (`harness crop`, `harness preview`), and say in `reasons` what was seen. A
  `sample` the files do not have raises with the same list, and `sample` on a one-sample file raises saying to
  leave it out. Nothing here needs `harness describe`, which cannot open these files.

## What it reads

- **URLs.** `<zip url>::<glob>` over a zip's members or `<dir url>/::<glob>` over an HTTP directory index
  (`fnmatch`; `*` also crosses `/`), expanded with `io.expand` and **sorted by name as strings**; or plain and
  member URLs. Several URLs are concatenated in binding order; a file named twice raises. A raw bound as
  `<zip>::Init/images/*.tif` and labels read by `png-zip-staged-glob-krokicki-20` with
  `glob: Init/manual/*_manual.png` are both in plain name order, so they pair plane for plane where
  `<name>.tif` and `<name>_manual.png` sort alike (no name is the start of another); the snippet cannot check
  that across arrays, so the binding's `reasons` say why the names pair. Anchor the glob at the folder and end
  it in the extension: a bare `*.tif` also matches macOS sidecars (`__MACOSX/Init/images/._a020.tif`), which
  raise as not a TIFF. A glob that matches nothing raises with the container's files counted by folder and
  extension (`Init/images/*.tif (22), Init/manual/*.png (22), ...`).
- **Files.** One page; 8, 16, 32 or 64 bits a sample (unsigned, signed or float); photometric MINISBLACK or RGB;
  one sample, or several stored planar or interleaved; strips or tiles; any compression tifffile decodes with
  imagecodecs (none and packbits here); with or without tag 34412. Anything else raises, saying what the file
  holds (`a TIFF of 4 pages, the first uint8 20x30 (height x width), ...`): a stack or a multi-page LSM file
  (`tiff-zip-member`), a 1-bit mask (`tiff-zip-member-bilevel-i335`), a palette image. Colour pictures whose
  samples belong together are read as a c axis by `tiff-rgb-zip-sizes-glob-i412`.
- **One layout per array.** Height, width, type and number of samples are those of the first file, whose tags
  `open_array` reads. Every other file is checked when `read` reaches it; one that differs raises, stating what
  it holds and what the first file is. An ordinary grey file and a three-sample LSM file therefore do not go
  into one array: narrow the glob and bind each kind on its own.
- **Axes.** Always `zyx`; z is there for one file too (as in `png-zip-staged-glob-krokicki-20`, so a raw and its
  labels have the same axes for any number of files). z is a stack of separate images, not depth.
  **dtype:** the files', in native byte order. **Voxel size:** `None`: resolution tags of such files (72 dpi in
  BBBC019 MDCK) are a print size, the Init files have none, and their CZ_LSMINFO block is not interpreted.
- **Access.** `plane`. A stored member or a plain URL on a server with Range is read by range (`io.open`); a
  deflated member (all of BBBC019's) raises `NeedsFetch` and is staged whole with `io.fetch`, once per job.
  Of the file, `read` decodes only the strips or tiles that hold the rows, columns and sample asked for: one of
  the three planes of an Init file, 16 or 17 of the 64 packbits strips of an MDCK file for a 256-row box.
  `open_array` reads the first file's tags and no pixels; only the error for a missing or misfitting `sample`
  decodes the first file, to state what its samples measure.

## Known limits

- Files after the first are not looked at until `read` reaches them; a file of another layout raises then, in a
  production job possibly late.
- The samples of one page are the only channels read. An LSM file with a thumbnail page, several planes or
  time points has several pages and is refused; tifffile reads those itself.
- What a sample is (which channel, which stain) is not in anything the snippet reads: the choice rests on the
  measured values and on looking at crops.
- No voxel size. An orientation tag is not applied and MINISWHITE files are refused, not inverted.
- Over HTTP each deflated member costs two requests (local header, compressed bytes), made when a plane of it
  is first read.

## Tested on

`bbbc019-collective-cell-migration-bf` (`examples/`): MDCK (14 ordinary grey packbits TIFFs, no params) and
Init (22 single-page LSM files, `sample: 1`), each with its manual masks, beside the draft's TScratch JPEG
arrays. `harness smoke` opens all ten arrays. All 22 Init planes equal plane 1 of the same file decoded by
tifffile with its LSM handling off, and all 14 MDCK planes equal what `tiff-zip-glob-rgb` returns. The issue's
test, `Init/images/a020.tif` after the ordinary `MDCK/images/DKWH7_L16_007.tif`: in one array a020.tif raises at
read as a file of another layout, stating what it holds; in arrays of their own (raw 0 and raw 4 of the
example, opened in that order) both read. The example binding's `snippets_commit` is the commit before this
snippet's own.
