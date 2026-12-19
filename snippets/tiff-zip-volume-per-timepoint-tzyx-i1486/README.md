# tiff-zip-volume-per-timepoint-tzyx-i1486

Reads **a time-lapse of volumes kept as one multi-page TIFF per time point**, the members of a zip, as **one
array `tzyx`** in the files' own type: frame `t` is one file, plane `z` its `z`-th page.

Written for `cbia-mda231-3d-full-annotations`: the Cell Tracking Challenge training zip of `Fluo-C3DL-MDA231`
(`01/t000.tif` .. `01/t011.tif`, `02/…`) and its ISBI 2025 full annotations (`S01_FA_MV/mv_fa000.tif` ..,
`S02_FA_A1/man_seg_full000.tif` ..). Every series is 12 files of 30 pages of 512 × 512 uint16 and opens as
`tzyx [12, 30, 512, 512] uint16`.

The glob readers of TIFF stacks (`tiff-timelapse-stacks-http-glob-i938` and others) present the same files as
`zyx [360, 512, 512]`, the frames laid end to end as z planes, which a record with time may not be read as (SPEC
§2). `tiff-zip-member-dtype-i351` reads one such file as one time point of a record without time. This snippet
supersedes neither.

## Urls

A zip member glob, `<zip url>::<folder>/t*.tif` (it takes globs: `io.expand` resolves them), member urls or plain
urls; several urls are taken together, in any order. (A glob over an HTTP directory index expands to plain urls
through `io.expand` too; that was not tried on a real index.) One array is the files of **one series**. A glob's
`*` crosses `/`, so name the folder and the text before the number: `…/S01_FA_MV/mv_fa*.tif`, not
`…/S01_FA_MV/*.tif`, which also takes the annotators' folders below it.

A glob that matches nothing is answered with the series the zip holds, `#` standing for the frame number:
`'Fluo-C3DL-MDA231/01/t#.tif': 12 files, numbers 0..11, 'Fluo-C3DL-MDA231/01_ERR_SEG/mask#.tif': 12 files, numbers
0..11, …`. Files named by two numbers (the CTC's sparse `01_GT/SEG/man_seg_<t>_<z>.tif`, single planes that are no
series of this reader's) are counted on one line.

## Which file is which frame: the name alone

- **Frame number.** The last run of digits of the file name before its extension, compared as a number:
  `t007.tif`, `mv_fa007.tif` and `man_seg_full007.tif` are 7, and `frame10` comes after `frame9`, padded or not.
- **Series.** The rest of the name, folders included, with `#` where the number stood: `…/01/t#.tif`.
- **Order.** The numbers must be `first`, `first + 1`, … without a gap, once each, and frame `i` is the file
  numbered `first + i`; `first` is 0 unless `params.first` says otherwise. Neither the order of the members in
  the zip nor the order of the urls is used: the annotations zip lists `S01_FA_A2/man_seg_full001..011.tif`
  before `man_seg_full000.tif`, and frame 0 of that series is `man_seg_full000.tif`.
- **Label and raw.** A label array and its raw are each put in order by their own numbers, so frame `i` of both
  is the file numbered `first + i`: `mv_fa005.tif` lies on `t005.tif`. That the same number means the same time
  point in both is the dataset's naming (here the Cell Tracking Challenge's), which the binding's reasons state;
  the reader cannot see it in the files. The opened array carries `numbers`, the number of each frame's file.

The files are **not presented**, with an error that says what there is, when

- they are of several series (the error lists each with its number of files and its numbers);
- a number is missing (`it lacks 2`), or the run does not start at `first`; no frame is moved up to fill a gap;
- two files have the same number (`t000.tif` and `t00.tif`);
- a file has no number in its name, or is not `.tif`/`.tiff`.

## Params

- `first` (optional, default 0): the number in the name of the first time point's file. Set it only for a
  series that counts from another number (`t001.tif` is the first time point). An open without it that finds the
  numbers `1..12` fails with `set params.first: 1`; whether the series really starts there, and not with a file
  that is missing, is said by the record's documents and the listing, and the binding's reason says which. It is
  the same in every array paired with this one. Nothing about it needs `harness describe`: the numbers a series
  has are in `harness smoke`'s error and in `harness list`.

## The files

Each file is one volume of grey pages (one sample per pixel, an integer or float type, min-is-black). tifffile
must read it as one series whose axes, without those of length 1, are (pages, height, width), the page axis
being `Z`, `Q` or `I`; the pages are z, since a file per time point holds no time of its own. Two kinds were
read on real data:

- a plain multi-page TIFF, one IFD after each page, LZW strips of 8 rows, no description (tifffile axes `IYX`):
  the raws and the annotators' `man_seg_full*.tif`;
- tifffile's "shaped" TIFF, one uncompressed strip a page, description `{"shape": [30, 512, 512]}` (axes
  `QYX`): the consensus `mv_fa*.tif`.

Refused, with what the file holds: a file that names a time axis or channels of its own (an ImageJ or OME
hyperstack), a single-plane file, RGB or palette pages, pages of several sizes (several series), a stack behind
one IFD, and anything that is not a TIFF.

Only the first frame's file is read at open; it gives the array its shape and type. Every other file is checked
against it (pages, height, width, type) when a read first comes to it, and one that differs raises with both
layouts: no frame is cut, padded or converted.

## The array

- **Axes** `tzyx`, always; **dtype** the files' own (a label array must be of an integer type: these are uint16).
- **Voxel size.** `y` and `x` from the first file's `XResolution`/`YResolution`, only where the page has a
  `ResolutionUnit` tag that names a length (inch, centimetre; tifffile's millimetre and micrometre too). The
  raws state 2110660096/262144 pixels per cm, 1242.000076 nm. A page without the tag or with the unit `none`
  (both label kinds here) gives `None`; a missing tag is not read as TIFF's default of inches, because writers
  that keep the unit elsewhere (ImageJ) leave it out. **z is never stated**: it comes from the record. (The raw
  pages carry a private tag 65001 with 436906688/262144 = 1666.67, which would be 6000 nm per plane at the cm
  unit, the record's z; no TIFF specification defines that tag, so it is not read.)
- **Access** `frame`: a read costs its frame's file. A deflated zip member (all members of both zips here) is
  fetched whole and inflated; a stored member or a plain file is read by range, where the IFD of a page lies
  behind the pages before it. Of the pages under a box only the strips that hold its rows are decoded, and of
  an uncompressed strip only those rows are read. The file of the last frame read stays open, so the reads of
  one frame open it once.
- A region's `t` is an index (SPEC §2); a range of `t` is answered frame by frame.

## Limits

- One file is one time point of one channel. A series whose files hold several channels, or whose time points
  are spread over several files each, is another reader's.
- An ImageJ calibration (`unit=micron` in the description, `spacing`) is not read: such files open with
  `voxel_size_nm` None.
- The shape and type of frames after the first are known only when they are read.
- Tested on zip members that are deflated. Stored members, plain urls and a host that serves no ranges were
  read only from a local test server, with LZW, deflate, predictor, big-endian, multi-strip and float files
  compared against tifffile.

## Tested on

`cbia-mda231-3d-full-annotations` (`examples/`): two raws (CTC sequences 01 and 02) and their two label series,
each `tzyx [12, 30, 512, 512] uint16`; `harness smoke` ok. Every frame of the three label series read (the
unbound `S01_FA_A2` too, for its listing order) and frames 0, 5 and 11 of both raws were compared with
tifffile's reading of the same members, whole and on random boxes.
