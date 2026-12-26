# tiff-painted-classes-rgba-8-16bit-i1748

Reads a set of one-page RGB or RGBA TIFF files, of 8 or 16 bits a sample, that are **a grey image with class
annotations painted over it in colour**, and presents it as one array of class ids: one file per z plane in
binding order (`zyx`, `uint8`), or `yx` for a single file.

Such files come from annotating in an image editor: the grey micrograph is opened as RGB and each class is
painted over it in a pure colour. The Super masks of NASA's MicroNet benchmark
(`benchmark_segmentation_data/Super*/*_annot/*_mask.tif`, painted in GIMP 2.10) are of this kind. A pixel is
then either

- **grey**, its three colour samples equal (`r = g = b`): the image showing through, **id 0**, whatever its
  value, black and white included; or
- **paint**, its samples not all equal: its id is the place `classes` gives its exact colour, the first entry
  being id 1.

A painted colour that `classes` does not list raises; its class is never guessed and it is never read as id 0.

It supersedes `tiff-zip-glob-painted-classes-krokicki-239`: the same rule, the same params and the same ids from
the files that snippet reads (8-bit RGB, one page, one series). It also reads what that one refuses:

- **a fourth sample that is alpha** (`ExtraSamples` 1 or 2). Alpha must be opaque (255, or 65535) in every pixel
  that is read; a pixel that is not raises, with the alpha values counted;
- **16-bit samples.** Colours are then the stored 16-bit values: pure red is `[65535, 0, 0]`;
- **a reduced copy of the page in a SubIFD**, the 256 x 256 thumbnail GIMP writes. tifffile lists it as a
  second series (and warns `shaped series shape does not match page shape`, because the page's
  `ImageDescription` is the raw image's `{"shape": [512, 512, 3]}`). The snippet reads the one page of the
  file's chain of IFDs and never the SubIFD or the series.

## Params

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax; `*`
  also crosses `/`). Plain URLs and members are taken in binding order; a glob's matches in name order, without
  macOS sidecars (`__MACOSX/...`, `._name`). **How to choose them:** list the files in the order of the raw
  array's files, or bind a glob. A glob that matches nothing, or a member that is not in the zip, raises with
  what the zip or directory holds: per folder the number of files and the first six names.
- **`classes`** (needed): a list whose k-th entry is the painted colour `[r, g, b]` of class id k, the first
  being id 1. The samples are integers **exactly as the file stores them**: 0..255 in an 8-bit file
  (`[[255, 0, 0], [0, 0, 255]]` reads pure red as 1 and pure blue as 2), 0..65535 in a 16-bit file
  (`[[65535, 0, 0], [0, 0, 65535]]`). A colour is never scaled from one depth to the other, which is one
  reason an array holds files of one bit depth. An entry may be a list of colours that are one class:
  `[[[255, 0, 0], [255, 128, 0]], [0, 0, 255]]`. A grey colour is refused, since grey is the image; so is a
  colour listed twice, and a sample above 255 for 8-bit files. A class that no pixel has is fine.
  **How to choose it:** bind the label without `classes`. `open_array` then raises, says the files' bit depth
  and counts the colours of five planes spread through the stack:
  `(they are of 16 bits a sample, so a sample is 0..65535) ... plane 0 ('45kx_SE_15kV-etched_0_mask.tif'):
  (0, 0, 65535) in 127441 pixels, (65535, 0, 0) in 2419 pixels, grey (r = g = b, id 0) in 132284 pixels, of
  262144 pixels; plane 1 ...`. Give every colour found a class. Which class a colour is comes from the record
  or the deposit, and the binding's `reasons` say where. A read that meets a painted colour no entry lists
  raises, counting the colours of the pixels it read, so a colour the five planes missed is added from that
  error. It is declared `required: false` only so that a binding without it reaches this snippet's error
  instead of the loader's.
- **`pair_urls`** (optional): the `urls` of the array this one pairs with, the label's raw, as that array's
  binding lists them. `open_array` resolves them as it resolves its own and raises unless both give the same
  file names, without folders and extension, plane for plane; the error lists the names found on one side only
  and the first plane that differs. No file of the other array is opened. Names are compared as the urls
  spell them (`%20` and a space are different names). Without it the pairing rests on the binding's
  `reasons`, since the harness compares shapes only.
- **`pair_suffix`** (optional, with `pair_urls`): the text that ends the name, before the extension, of every
  file of this array and is not in its pair's name: `_mask` where `a.tif` is annotated by `a_mask.tif`. It is
  removed before the names are compared, and a file of this array whose name does not end with it raises.
  **How to choose it:** bind `pair_urls` alone; the error lists the names on each side
  (`only here ['45kx_SE_15kV-etched_0_mask'], only there ['45kx_SE_15kV-etched_0']`), and the suffix is what
  the names of this side have after the other side's.

No param needs `harness describe`: each is chosen from this snippet's own errors.

## What the array is

- **Files.** Every file is a TIFF with exactly one page in its IFD chain: photometric RGB, 3 samples, or 4 with
  the fourth declared as alpha, `uint8` or `uint16`, either byte order. The first file is checked at open and
  gives the array its height, width and bit depth; each other file's header is read when its plane is first
  read, and one of another height, width or bit depth raises there, saying to bind it as an array of its own.
  Files with and without alpha may share an array. A grey page (no colours, so no paint), a palette page,
  float or 32-bit samples, a fourth sample that is not alpha, several pages and non-TIFF files are refused,
  naming the file and what it is.
- **Axes.** `zyx`, z being the files in the order above; `yx` for one file.
- **Values.** `uint8` class ids: 0 for grey pixels, `1..len(classes)` for paint.
- **Access.** `open_array` reads the first file's header and no pixels.
  - A page stored raw (no compression) in strips of whole rows, samples per pixel, is read by range through
    `io.open`: a read fetches the rows its box covers, classifies the pixels of the box and returns them. The
    array then reports `chunk`. Nothing is kept between reads but each file's layout.
  - Any other page (compressed, tiled, separate sample planes), a deflated zip member and a file on a server
    without Range (`NeedsFetch`, then `io.fetch`) is decoded whole. The plane is classified whole and the one
    classified last is kept, so the crops of one plane cost one decode. The array reports `plane` when its
    first file is of this kind.
- **Voxel size:** `None`, always. No calibration is read from the TIFF.

## Known limits

- **Paint in a grey colour is not seen.** A class painted in white, black or any grey cannot be told from the
  image by its colour, and `classes` refuses such a colour.
- **An image pixel that is not grey is not read.** Every pixel that is not grey must be paint of a listed
  colour. Paint that is blended with the image, antialiased or saved through JPEG gives many colours; the
  error then lists the twelve most frequent and sums the rest.
- **Colours and alpha are checked where they are read.** Of a page read by range that is the box of each read,
  so a colour without a class, or a transparent pixel, outside every box read is not found. (The superseded
  snippet classified each plane whole; this one does so only for pages it has to decode whole.) All planes of
  the example were read whole (below).
- 255 classes at most; 8 or 16 bits a sample; one page per file; no pyramid levels; the thumbnail is not
  offered as a scale.
- One array is one bit depth: 8-bit and 16-bit masks of one dataset are separate arrays, each with its own
  `classes`.
- Memory: the rows under a box, or one decoded page and its ids. A page too large for the job raises
  `MemoryError`.

## Example

`examples/nasa-micronet-benchmark-segmentation.yaml`: SEM micrographs of Ni-based superalloys from
`github.com/nasa/pretrained-microscopy-models`, `benchmark_segmentation_data/Super1` (18 image/mask pairs in
train, val and test) and `Super2/different_test` (5 pairs), read from `raw.githubusercontent.com`.

- A raw is a 512 x 512 x 3 RGB page with three equal samples, `uint8` (21 files) or `uint16` (2 files),
  written by tifffile; `image-tiles-glob-i403` reads them with `samples: grey`.
- A mask `<name>_mask.tif` is the same micrograph with the precipitates painted over it, saved by GIMP 2.10.12:
  one page of 512 x 512 x 4 (RGB and unassociated alpha, alpha opaque everywhere), uncompressed in 4 strips
  of 128 rows, with a 256 x 256 x 3 thumbnail in a SubIFD and an ICC profile; about 1.25 MB for each of the
  21 `uint8` masks and 2.3 MB for each of the 2 `uint16` ones.
- Labels: Super1 `zyx` (18, 512, 512), Super2 8-bit (3, 512, 512), Super2 16-bit (2, 512, 512), all `uint8`
  ids with access `chunk`. Id 1 is blue, the secondary precipitates; id 2 is red, the tertiary precipitates;
  id 0 is the matrix. The repository's `examples/multiclass_segmentation_example.ipynb` gives
  `class_values = {'matrix': [0,0,0], 'secondary': [255,0,0], 'tertiary': [0,0,255]}`, and
  `pretrained_microscopy_models/io.py` compares them with `cv2.imread(mask, 1)`, which is in B, G, R order:
  its `[255,0,0]` is the stored `(0, 0, 255)`. The matrix is every pixel of neither colour there, as here.

**16-bit colours, verified.** Bound without `classes`, the two 16-bit masks list exactly `(0, 0, 65535)` and
`(65535, 0, 0)` beside grey: 127,441 and 2,419 pixels in `45kx_SE_15kV-etched_0_mask.tif`, 123,534 and 9,361
in `SE_15kv_50kx_precip - untested-2_0_mask.tif`. The 8-bit masks hold `(0, 0, 255)` and `(255, 0, 0)`.

Tested on the real files, through the loader:

- `spot2_0d_0_mask.tif` (8-bit; ids 0, 1, 2 on 123,306, 131,030 and 7,808 pixels) and then
  `45kx_SE_15kV-etched_0_mask.tif` (16-bit, the read that failed before; 132,284, 127,441 and 2,419 pixels);
- **all 23 planes read whole**, the 18 of Super1 among them, and a random 256 x 256 box of each: every one
  equals ids computed apart from the snippet, from the files as downloaded (1 where the pixel is pure blue, 2
  where pure red, at the file's full scale; alpha opaque). No pixel has any other colour. Blue covers 40.0%
  to 55.7% of a plane and red 0.9% to 4.3%;
- in all 23 masks every grey pixel equals the raw image's pixel at the same place, so label plane k is the
  annotation of raw plane k, and the paint is the only difference between the two; `pair_urls` with
  `pair_suffix: _mask` passes for the three labels;
- `harness smoke`: `ok`, raw and label (18, 512, 512), (3, 512, 512), (2, 512, 512); one warning, `raw 2:
  dtype uint16 is not the record's ['uint8']` (the record took its dtype from one sample); 6,292,464 bytes
  fetched;
- `harness crop --n 12` at seeds 1748, 3 and 7 made 12 crops each, of Super1 and of Super2 8-bit, each with
  its label; `harness verify` reported only `crop.json has no licence` for each, the issue's record block
  having no licence; in `harness preview` the outlines follow the edges of the large precipitates and ring
  the small ones;
- `harness describe --binding`: 2 ids (1 and 2) on every plane measured, `fraction_nonzero` 0.48 to 0.58,
  tens to over a hundred components per id, which is what semantic ids look like;
- the errors: without `classes` (above); 8-bit colours on the 16-bit files (`35292 pixels of rows 0..256,
  columns 0..256 are painted in a colour that params.classes [[[0, 0, 255]], [[255, 0, 0]]] does not list:
  (0, 0, 65535), (65535, 0, 0)`); one class missing; `pair_urls` without `pair_suffix`.

Not from real data, on files written for the purpose and served by the harness's range server: 8- and 16-bit
RGBA pages with a SubIFD thumbnail; reads with steps, negative steps, single indices and empty ranges; a page
of 8 MiB read for under 3 MiB; big-endian 16-bit; alpha that is not opaque, in and out of the rows read; a
fourth sample that is not alpha; files of two bit depths in one array; grey, two-page, float and non-TIFF
files; malformed, grey, repeated and out-of-range `classes`. And against the superseded snippet, on 8-bit RGB
files raw, in 7-row strips, LZW, deflate with predictor, tiled and with separate sample planes, as plain
URLs, in a stored zip by glob (with macOS sidecars and `pair_urls`) and in a deflated zip: both snippets
return the same ids for whole stacks and boxes; a server without Range.

**What the example leaves out.** The draft binding of the issue also had the EBC1 arrays (24 image/mask pairs,
both read by `image-tiles-glob-i403`, none by this snippet). They are not in the example: two of those raws,
`EBC1/train/120718#4-B1_50cyc_14260025.tif` and `122018#3_100cyc-1426C0017.tif`, are RGBA pages among RGB
ones and that reader raises on their planes, which failed `harness crop` on the draft; and the EBC raw, being
larger, took every one of 72 crops drawn with it in the binding, so the Super labels were never read. The
binding's `reasons` give the detail.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
