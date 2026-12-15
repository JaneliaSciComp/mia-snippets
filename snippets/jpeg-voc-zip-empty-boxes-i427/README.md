# jpeg-voc-zip-empty-boxes-i427

Reads a zip that keeps JPEG images in one folder and a Pascal VOC XML per image in another, paired by file
name, where **some `<object>` boxes have no area** and **the images may be of more than one size**. One array
is either

- **the images** (no `boxes` param): one image per z plane, decoded with `imagecodecs`; a colour JPEG's samples
  are the c axis (`zcyx`, c = R, G, B), a grey JPEG has none (`zyx`); `uint8`; or
- **their boxes** (`boxes: instance | semantic`): for each of the same images, the `<object>` boxes of its XML
  painted on that image's grid (`zyx`, `uint16`, 0 = background).

Everything the XMLs say is settled **at open**, which reads the zip's directory and every matched XML (they lie
together in the zip: one long read) and checks every one, so a file that cannot be read is found when a binding
is matched and not when a plane is staged:

- **`empty_boxes`**: a box whose `xmin` equals its `xmax` or whose `ymin` equals its `ymax` covers no pixel. It
  is **left out and counted**, the other objects keeping their object numbers; `empty_boxes` is how many such
  boxes the array's XMLs hold, and open raises on another number and lists each one.
- **`size`**: where the XMLs state more than one `<size>`, `size: [height, width]` picks the files of one. One
  array per size reads the whole set, each plane exactly its file; nothing is padded.
- **`classes`**: a missing or incomplete list raises with every `<name>` the XMLs use and its object count.

The catalog's other VOC readers each lack part of it. `jpeg-voc-zip-canvas-krokicki-28`,
`jpeg-voc-zip-fractional-boxes-i446`, `tiff-jpeg-voc-zip-glob` and `jpeg-xml-boxes-numbers` raise on a box
without area; `tiff-jpeg-voc-zip-glob` also needs every image to have the first one's shape and finds out at
`read`, and the canvas readers pad differing sizes with zeros. `png-voc-zip-sizes-i483` has `size` but reads
PNG and raises on an empty box.

## Params and how each is chosen

Nothing has to be measured and no other tool has to look into the files: each param left out, or wrong, raises
an error that says what the zip holds.

- **URL.** One url, the zip. The files inside it are chosen by params, not by a `::<glob>` part of the url
  (which raises): an array needs both folders, and `harness fetch` takes the one zip whole, after which nothing
  here costs a request.
- **`images`, `annotations`** (both needed by every array): `fnmatch` patterns over the zip's member names
  (`*` also crosses `/`) for the JPEGs and for the XMLs. Left out, or matching nothing, the error lists what
  the zip holds as ready patterns with file counts: `'train_val_test/images/*.JPG' (4000),
  'train_val_test/labels/*.xml' (4000)`. They must match the same file names (without folder and extension);
  an image without XML or an XML without image raises and is named, and no file is left out. Pairing is by
  member name only: an XML's `<filename>`, `<path>` and `<folder>` are not read. One folder per pattern: two
  matches of one file name raise.
- **`size`**: leave it out first. Where every XML states one `<size>` the array is all files. Where they
  differ the error lists each size as the param takes it, with its file count and first file: `The sizes:
  [1216, 1824] (3989 files, the first 220614141750_1200), [1824, 2736] (11 files, the first
  220624154723_13200)`. Bind one raw (and its labels) per size. A size that no XML states gives the same list.
- **Planes.** The chosen files in the order of their names as strings (`pic857` before `pic88`). An array of
  images and an array of boxes that are given the same `images`, `annotations` and `size` hold the same file in
  the same plane; the binding only has to repeat the three.
- **`boxes`**: `instance` or `semantic`, from what the record says the annotation is; an array without it is
  the images. `classes` and `empty_boxes` are refused without it.
  - `boxes: instance` fills each box with its 1-based `<object>` number in its file (ids restart in every
    plane); `boxes: semantic` with the 1-based position of its `<name>` in `classes`.
- **`classes`** (required with `boxes`): every `<name>` the array's XMLs use, in class id order. Give `boxes`
  without it, or with a list that lacks a name, and the error names every `<name>` with its object count, for
  the array's XMLs and, where there are several sizes, for the XMLs of every size: `... use, with their object
  counts: 'Ar' (2808), 'Do' (1336), 'Eu' (432), 'Mo' (668), 'Ne' (560); all 4000 matched XMLs, whatever their
  <size>, use: 'Ar' (2808), 'Do' (1352), 'Eu' (432), 'Mo' (669), 'Ne' (560)`. A name that no XML of the array
  uses may be listed, so the arrays of all sizes can share one list and one set of class ids. The objects
  counted include the boxes without area. What a name means is the record's to say, not the snippet's.
- **`empty_boxes`**, how it is chosen. Open the label array without it. Open counts the boxes without area in
  the array's XMLs and, when that is not the declared number (0 when the param is absent), raises and lists
  each one (100 before the list is cut) with the number to set:
  `params.empty_boxes is None, but the 3989 XMLs matched by 'train_val_test/labels/*.xml' whose <size> is
  [1216, 1824] hold 1 box(es) whose xmin equals xmax or whose ymin equals ymax, among 5804 objects:
  train_val_test/labels/230220095405.xml object 2 of 3 ('Ar', x 766..766, y 110..111). ... Set
  params.empty_boxes to 1 to say that these are left out`.
  The number is exact, not a limit: a larger one raises too, so the binding states what the files hold and a
  changed zip is noticed. It belongs to one array: with `size`, to the XMLs of that size. When `classes` and
  `empty_boxes` are both wrong, one error says both (`... ALSO: ...`).

## What a box becomes

- A box covers the pixels `[ymin, ymax) x [xmin, xmax)`: the corners are edges between pixels counted from 0,
  as in `tiff-jpeg-voc-zip-glob`, `jpeg-voc-zip-canvas-krokicki-28` and `png-voc-zip-sizes-i483` (labelImg,
  whose XML layout the example's files have, stores the corners of the drawn rectangle this way).
- **A box without area** (`xmin == xmax` or `ymin == ymax`) has no pixel under that rule. It is not painted,
  whatever its name. The objects after it **keep their object numbers**, so an instance id is always the
  object's place in its file: a file with three objects whose second is empty has the ids 1 and 3.
- Boxes are painted largest first (by area), so where two overlap the smaller one is on top; of two equal
  boxes the later one in the file. An overlapped pixel carries one value and the other box's claim to it is
  lost: a box that others cover completely is not in the plane at all.
- An XML without `<object>`, or whose only boxes have no area, is an all-background plane.

## What is checked, and when

- **At open, for every matched XML:** it parses, has no `DOCTYPE` or entity declaration, and its root is
  `<annotation>`; `<size>` has a whole `<height>` and `<width>` above 0; every `<object>` has a `<name>` and a
  `<bndbox>` of four whole numbers (`12.0` is whole; a fraction raises); `xmin <= xmax` and `ymin <= ymax`
  (swapped corners raise: only edges that meet are a box without area); **no box reaches past its image**
  (`xmin`, `ymin` below 0 or `xmax`, `ymax` beyond `<size>` raise: this snippet cuts nothing); the names are in
  `classes` and the boxes without area are the declared number (a label array). An array of images checks the
  same XMLs except for `classes` and `empty_boxes`.
- **The first image's header** is read at open for an array of images (the start of its member; nothing is
  decoded): grey or colour, and its height and width must be its XML's `<size>`.
- **At read, an array of images:** each JPEG is 8-bit, grey or three-sample like the first, has the height and
  width its XML's `<size>` states, and no Exif orientation other than 1 (its stored pixels would be turned
  against the picture a viewer shows, and the XML does not say which of the two it means). Any of these
  raises and names the file. An array of boxes reads no JPEG: a mis-sized image is found when its raw plane is
  read, which every crop does.
- **Access.** `plane`: a JPEG is decoded whole whatever the region; the last plane built is kept, so the c
  planes of one image cost one decode.
- **Requests.** The zip is read by range through `io.open`, which caches it in 1 MiB blocks. Open costs the
  zip's directory and the XMLs in one long read per run of XMLs (the example's 4,000 XMLs are 1.8 MB at the
  end of the zip), plus the first image's header for an array of images. A plane of boxes costs nothing more.
  A plane of images is its member from local header to end in one long read. A zip that `io` already holds
  whole is read in place, and a server without Range has it staged whole with `io.fetch`.
- **dtype.** `uint8` images, `uint16` boxes. **Voxel size:** `None`; a JPEG's density is a print size and VOC
  XML has none.

## Known limits

- **The labels are boxes, not masks**: where a box was drawn, not the object's outline, and overlapping boxes
  hide each other (the smaller on top). Whether a binding may call that `instance` or `semantic` is a human's
  decision.
- **The corners are taken as the file gives them.** labelImg moves an `xmin` or `ymin` of 0 to 1, so a box
  drawn to the left or top edge leaves column or row 0 outside it (the example: `xmin` is 1 in 204 boxes and
  `ymin` in 352, and never 0; `xmax` is the width in 167 and `ymax` the height in 304). The snippet does not
  guess that such a box was meant to reach the edge.
- A box without area is left out whatever it was meant to be. If its XML's other boxes are right, nothing is
  lost but a stray click; whether that holds is for the binding's reasons to say after looking.
- No box is cut: one that reaches past its image raises at open. No file is left out: an image without XML or
  an XML without image raises. Fractional corners raise (`jpeg-voc-zip-fractional-boxes-i446` reads those).
- One array per size only; there is no padded canvas. A size that only a few files have is a small array.
- Open reads and parses every matched XML, for the images as for the boxes and whatever `size` says, and
  keeps every box of a boxes array in memory. Opening one array of the example takes about 5 s on a network
  file system, most of it the 4,000 small member reads.
- Each image is decoded whole and each plane is a full grid in memory; reading a z range stacks that many.
- Instance ids are object numbers per file: ids restart in every plane, and more than 65,535 objects in one
  file raise.
- VOC fields other than `<size>` (height, width), `<object><name>` and `<bndbox>` are not read (`difficult`,
  `truncated`, `pose`, `<filename>`, `<depth>`).
- No 12-bit or four-sample JPEG, no PNG or TIFF, no polygons. A zip inside a zip is not read.
- Tested on real data on deflated colour JPEGs and deflated XMLs in a plain zip at Zenodo. Stored members,
  grey JPEGs, XMLs with a BOM, an XML without objects, a JPEG whose header is longer than 64 KiB, a turned
  JPEG, a zip held whole, a server without Range and every refusal were exercised on synthetic zips over the
  harness's local range server.

## Example

`examples/zenodo-15210103-md-as-2025-activated-sludge-microfauna.yaml`: `annotated dataset.zip` at zenodo.org
(2.01 GB, 8,003 members, all files deflated), brightfield pictures of activated sludge as
`train_val_test/images/<stem>.JPG` with one labelImg XML each as `train_val_test/labels/<stem>.xml`. Every XML
of the deposit was read while testing (4,000 XMLs, 5,821 objects, one to twelve per file, every corner a whole
number, no box past its image):

| `size` | files | objects | names (objects) | boxes without area |
|--------|------:|--------:|-----------------|-------------------:|
| [1216, 1824] | 3,989 | 5,804 | Ar 2,808, Do 1,336, Mo 668, Ne 560, Eu 432 | 1 |
| [1824, 2736] | 11 | 17 | Do 16, Mo 1 | 0 |

- **Two sizes**, which the record (one sampled image) does not know: 11 XMLs state 2736 x 1824 (width x
  height), `220624154723_{9300,9900,13200,15900,16500,16800}` and `220624160824_{0,24300,24600,24900,25200}`,
  and their JPEGs are that size. Bound as two `zcyx` raws of 3989 x 3 x 1216 x 1824 and 11 x 3 x 1824 x 2736
  with one `boxes: instance` label each.
- **The one box without area** is `230220095405.xml` object 2 of 3 (`Ar`, x 766..766, y 110..111), at the
  lower right corner of object 3 (x 697..768, y 40..113): a stray click beside a drawn box. Its plane holds the
  ids 1 and 3. The smallest box with area is 27 px wide and 29 px high.
- **Five names**, not the four the issue had seen: `Ar`, `Do`, `Mo`, `Ne`, `Eu`. The zip holds no key for them.
- 202 pairs of boxes overlap, in 135 files.

Planes read through the snippet (the harness's loader and `io`) were compared with a separate reading of a
downloaded copy of the zip (plain `zipfile`, `imagecodecs`, `ElementTree`, and a rasterisation written another
way: boxes in file order, each taking the pixels no smaller box has):

- all 4,000 label planes and all 4,000 image planes of the four arrays are equal, and every JPEG has the
  height and width its XML states;
- read as the issue asks, the plane of `220614141750_1200.xml` (z 0 of the first array, one `Do` box, id 1)
  and then that of `230220095405.xml` (z 3284, ids 1 and 3).

The boxes were looked at on three images (`230220095405`, `220614141750_1200`, `220624160824_24600`): each
frames one organism, in both sizes. `harness smoke` on the example fetched 5.0 MB of the zip's 2.01 GB (the
directory, the XMLs, two image headers and one image); `harness crop --n 4` wrote four crops, each with its
label. The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name
the commit that adds it); a binding written by the worker names a commit that contains the snippet.
