# jpeg-coco-polygons-zip-canvas-i431

Reads the polygon segmentations that one MS COCO JSON file holds for JPEG images **of differing height and
width**, as a label array: one image per z plane, `zyx` `uint16`, 0 = background, every plane a canvas the
binding gives. The images are chosen by glob from the members of a zip, and the COCO file is a member of the same
zip, anywhere in it.

It is the label side of `jpeg-zip-canvas-glob`: an image's polygons are filled on the grid its COCO entry states,
and that grid sits in the centre of its plane, at row `(H - h) // 2` and column `(W - w) // 2`, exactly where
`jpeg-zip-canvas-glob` puts the image's pixels. With the same url, `glob` and `canvas`, plane k of both arrays is
the same image and pixel (y, x) of both is the same place.

It was written for a deposit (issue #431) whose COCO file states 1216x1824 for 1,093 images and 1824x2736 for
1,373, the two sizes mixed inside every folder, so no glob separates them. `coco-json-polygons`,
`coco-json-polygons-i480` and `coco-url-polygons-krokicki-30` need one height and width per array and raise.

## What it reads

- **URL**: one, the zip (`<zip url>`, the same url the raw array has). Not a member and not a glob: the images
  are named by `glob`, the COCO file by `annotations`.
- **Planes**: the members `glob` matches, sorted by name as strings, which is the order of `jpeg-zip-canvas-glob`.
  z is a stack of independent images, not depth; the z axis is there for one image too.
- **Matching**: a member's entry is the `images[]` entry whose `file_name` is the member's name or the end of it
  from a folder on: `P0359_1.jpg`, `P0359/P0359_1.jpg` and `images/P0359/P0359_1.jpg` all name the member
  `images/P0359/P0359_1.jpg`. Names are compared as written.
  - A member **without an entry raises** at open (with the number of such members and some names): an image
    the file does not list is not known to be free of objects. Narrow the glob to the listed images.
  - An entry no member matches is ignored: it belongs to another array.
  - Two entries for one member, two members for one entry (one bare name in two folders), an entry whose `id`
    another entry has, and an entry without a `height` and `width` in pixels raise at open.
- **Grid**: the `height` and `width` the entry states. The first time a plane is drawn, the frame header of its
  JPEG is read (the start of the member; nothing is decoded) and a size other than the entry's raises, naming
  both: the polygons would not lie where the raw reader puts the image.
- **Annotations**: the `annotations[]` whose `image_id` is the entry's `id`, in file order; of all categories, or
  of the ones `categories` names. An entry without annotations is a background plane. Annotations of an
  `image_id` that no bound entry has are not read.
- **Pixels**: `segmentation` is a list of rings `[x0, y0, x1, y1, ...]`, x right and y down. Each ring is closed
  and filled by the even-odd rule, and an annotation is the union of its rings. What a coordinate is, the binding
  says (`vertices`):
  - `corners`: a position on the image, which spans `[0, width] x [0, height]`; a whole number lies between
    pixels. Pixel (row i, column j) is filled when its centre (j + 0.5, i + 0.5) is inside a ring; a centre
    exactly on a crossing counts as right of it. This is COCO's own reading and what the other COCO snippets
    of this repository do.
  - `pixels`: a pixel index; (x, y) names the pixel of column x and row y. An outline traced through the
    boundary pixels of a mask (OpenCV `findContours`) is written this way. A pixel is filled when it is inside
    a ring **or on it** (every whole-number point of every edge), which gives back the mask the outline was
    traced from, holes aside. Every coordinate must be a whole number, or open raises.

  The part of a ring outside the image's grid is cut off; nothing is drawn on the canvas around the image.
  `ids: instance` gives each annotation its 1-based number among the read annotations of its image (ids restart
  in every plane), `ids: semantic` its `category_id`. Where annotations overlap, the one covering fewer pixels
  is on top, of two equal ones the later in the file; an annotation wholly under smaller ones has no pixel.
- **Axes** `zyx`, **dtype** `uint16`, **voxel size** `None` (a COCO file states none; a JPEG's density is a
  print size). **Access** `plane`: any region of a plane costs drawing the whole plane; the last plane drawn is
  kept.
- **I/O**: the zip is read by range where the server allows it, else staged whole. Open reads its directory and
  the COCO member whole (through the zip, CRC-checked), parses it, checks every annotation of the bound images
  (category, rings of 3 or more finite points, not wholly outside its image) and keeps their vertices. A `read`
  costs the start of the JPEG of each plane it draws for the first time, which a raw reader of the same zip has
  already paid for.

## Choosing params

No param needs `harness describe`: leave one out and the error at open names what the file offers. `glob`,
`annotations`, `vertices` and `canvas` are needed by every array; they are not marked required so that these
errors can be given. A binding with only the url gets, in two rounds, everything below.

- `glob`: the raw array's glob. Without it (or with one that matches nothing) the error lists the zip's folders
  that hold JPEGs with their number of files. Anchor it at the folder: `*` also crosses `/`.
- `annotations`: the COCO file's member name. Without it the error lists the zip's `.json` members.
- `canvas`: the raw array's canvas. Without it, or with one too small, the error states every height x width
  with its number of images and the smallest canvas that holds them all, from the COCO entries of the images
  the glob matches. Keep it tight: every pixel beyond an image is fill.
- `vertices`: without it the error states, for the annotations read, in how many every coordinate is a whole
  number, and in how many the `bbox` width and height are the outline's x and y span, or the span + 1.
  - Whole numbers in every annotation and boxes of span + 1 (a box counted in pixels): `pixels`.
  - Fractions, or boxes of the span itself: `corners`.
  - Whole numbers without a telling bbox: `corners` is the safe reading (it is COCO's); `pixels` only when the
    deposit says the polygons were traced from masks.

  Read as `corners`, traced outlines lose the last row and the last column of every object (the example: 0.8%
  of all labelled pixels, 0.6% to 3.2% of a cell); read as `pixels`, true corner coordinates gain a row and a
  column.
- `ids`: `instance` (default) for one id per annotated object; `semantic` for the file's category ids as
  classes.
- `categories`: only to bind some classes, or one label array per class (bind the url once per category). A
  name that is not a category raises with the file's (id, name) list.

## What the fill means

- The 0 around an image's grid is "no image here", not "no object here". It cannot be told from background by
  its value; the image's extent follows from its size and the canvas.
- The harness draws crops anywhere on the canvas, so a crop can lie partly or wholly on the fill of a small
  image; the raw array's fill is black there.

## Known limits

- **0 means "no polygon", which is not always "no object"**: whether every object of an image was outlined is a
  fact of the dataset.
- One zip and one COCO file per array; images outside the zip, a COCO file outside it, several COCO files (one
  per split folder) in one array are not read. Bind each as its own array.
- JPEG images only: the size check reads a JPEG frame header, and another file raises when its plane is drawn.
  The check happens at `read`, plane by plane, not at open: open would otherwise read the start of every image.
- Polygons only. An RLE mask (`segmentation` a dict, `iscrowd` 1) and an annotation without a polygon raise at
  open; boxes are not filled. Holes cannot be written as COCO polygons; a ring inside another ring of the same
  annotation is filled too (union), not cut out.
- An image's EXIF orientation is not applied, here or in `jpeg-zip-canvas-glob`: a COCO file written for the
  turned image states the turned size and the size check raises.
- The whole COCO file is parsed at every open and the vertices of every bound annotation are kept (the example:
  302 MB of JSON, 16.9 million numbers; about 7 s and 1.4 GB at the peak). A much larger file would pass the job's
  memory cap.
- More than 65,535 annotations in one image, or a category id outside 1..65535 with `ids: semantic`, raise.
- `ids: semantic`, `categories`, `vertices: corners`, a stored zip, a server without Range, file names with
  folders and the error paths other than the missing-param ones were exercised on synthetic files or on the
  example's file without being bound; the example binds `vertices: pixels`, instance ids, all categories, in a
  deflated zip read by range.

## Example

`examples/figshare-33238200-bm-cells49-bone-marrow-instances.yaml`: BM-Cells49 (figshare file 67498827,
`BMCELLS49.zip`, 586 MB): 2,466 RGB JPEG micrographs of bone marrow smears in 487 patient folders
`images/P<NNNN>/`, 1,093 of 1216x1824 and 1,373 of 1824x2736, and `annotation.json` at the zip's root (302 MB
inflated; 27,587 polygon annotations of single cells in 49 categories, one ring each, `iscrowd` 0). The raw is
`jpeg-zip-canvas-glob` `(2466, 3, 1824, 2736)`, the label this snippet `(2466, 1824, 2736)`, both with glob
`images/P*/*.jpg` and canvas `[1824, 2736]`; plane 0 is `images/P0001/P0001_1.jpg` (1216x1824, at rows
304..1519 and columns 456..2279) and plane 4 `images/P0001/P0001_5.jpg` (1824x2736, the whole plane).

What was checked on the real file is in the binding's `reasons`. The example binding's `snippets_commit` is the
commit before this snippet's own (a binding can't name the commit that adds it); a binding written by the
worker names a commit that contains the snippet.
