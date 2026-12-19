# tiff-json-center-dots-zip-pair-i1510

Reads the **JSON dot annotations** of a set of 2D single-page TIFF images, one file per image and **kept in
another folder (or another zip) than the images**, as one label array, one file per z plane. Written for Zenodo
19222986 (`cell-foci/labels/dots/<name>.json` with `cell-foci/images/<name>.TIF`):

```json
{"count": 7, "center": [[113, 121], [122, 103], [112, 106], [110, 101], [140, 122], [118, 118], [100, 126]]}
```

`center` is a list of `[x, y]` pairs, one per annotated object, in pixels of the image: **x is the column, y the
row**, counted from the top-left pixel, 0-based. `count` is their number. The label is a points table, not a
mask: a marked pixel says where an object's centre is, not which pixels the object covers.

It reads **no image as an array**: the images are bound with a reader of single-page TIFFs, e.g.
`tiff-yolo-boxes-zip-pair-i536` (whose order of planes this snippet follows), and given to this one as `images`.

It differs from `tiff-json-labels-points-zip-glob-i437` (keys `img_name` and `labels`, grey images only),
`tiff-json-cell-cores-zip-glob-krokicki-313` (keys `scaling` and `cell_cores`, the JSON beside its image) and
`tiff-json-class-points-glob-i311` (every key a class of `{x, y}` fractions).

## Planes and pairing

- **URLs** are plain files, zip members `<zip url>::<member>`, zip member globs `<zip url>::<pattern>` or globs
  over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax; `*` also crosses `/`), expanded with
  `io.expand`. `urls` are the dot files; **`images` are the urls of the images they were written for**,
  normally copied from the raw the label pairs with.
- **Order.** The planes are the images of `images`, all of them together sorted by the url without its last
  extension (then the extension), as strings, whatever the order of the urls. That is the order
  `tiff-yolo-boxes-zip-pair-i536` and `tiff-yolo-boxes-stems` give an image array, so plane k of this label is
  the dot file of plane k of a raw bound with one of them over the same urls. z is a stack of independent
  images, not depth.
- **Pairing.** A dot file belongs to the image with the same file name without folders (or the zip) and without
  its last extension: `labels/dots/011060.11-11.RB.json` with `images/011060.11-11.RB.TIF`. A name may hold
  dots; only the last one ends it. Names are compared exactly.
- **One to one.** Every image must have exactly one dot file and every dot file an image. Otherwise open raises
  and names the files of each kind (images without a dot file, dot files without an image, files that share a
  name), so a missing file cannot shift z. What does not belong has to be left out by the globs.

## The array

- **`zyx`, `uint16`**, each plane on the grid of its own image, whose height and width are read from that
  image's TIFF header (single-page `YX` or `YXS`; no pixel is decoded). All images must have the first one's
  height and width; another raises when its plane is read.
- **The file.** One JSON object with exactly the keys `count` and `center`. `center` is a list of pairs of
  numbers; an empty list is an image without annotated objects, an all-zero plane. Anything else raises and says
  what the file holds.
- **`count` is a check**, not a class and not a value of the array: a file whose `count` is not the length of
  its `center` raises.
- **Placement.** A centre `[x, y]` marks pixel `(row floor(y), column floor(x))`: pixel `(i, j)` covers rows
  `[i, i + 1)` and columns `[j, j + 1)`. The files this was written for hold whole numbers, which are pixel
  indices as they stand.
- **Values.** 0 is "no centre here", not "background". `points: instance` (default): the pixel of a centre
  holds its 1-based position in its file's `center` list, so every centre of a plane has its own id; ids
  restart in every plane. `points: semantic`: the pixel of every centre holds 1.
- **A centre outside its image raises**, with the file, the centre, how many of the file's centres are outside
  and the extent of its x and y values. Nothing is moved onto the edge or dropped.
- **Voxel size** `None`: a dot file has none. **Access** `plane`.

## Choosing params

No param needs a look into the files with another tool: the record, the listing (`harness list`) and this
snippet's errors give them.

- **`images`** (needed): the `urls` of the raw array the label pairs with, as a list (one url may be given as a
  string). Left out, the error says what it takes; when dot files and images do not pair, the error names the
  unpaired files, which is what the globs then have to leave out. A url that is no TIFF raises and says so, and
  so does a TIFF given as a dot file.
- **`points`** (optional): `instance` (default) or `semantic`, from what the label is to say; a value that is
  neither raises with the two. One raw can have a label of each. With `instance`, bind
  `segmentation_type: instance`; with `semantic`, `semantic` (one class, id 1).

x as the column is not a param: it is what `[x, y]` means and what the files of Zenodo 19222986 hold (Tested
on). On an image that is not square a file written as `[row, column]` puts centres outside and raises; on a
square image it would not, and the pixels have to decide (draw the points on a crop).

## Cost

- `open_array`: the listings its urls and `images` need (one tail read per zip), the first image's header and
  the first dot file.
- `read` of a plane: its dot file (some hundred bytes) and its image's header. A stored member or a plain file
  is read by range (the block of `io` that holds the header, not the pixels beyond it); a deflated member is
  staged whole with `io.fetch`, the same file its raw reads, so in a crop of raw and label it is a cache hit.
  The whole plane is made and the last one kept.
- On the example, `harness smoke` (raw, box label and dot label) from an empty cache fetched 301 kB, nearly
  all of it the tail of the zip with its directory of 1,338 members (158 kB); the first image is 3 kB as the
  zip holds it and a dot file some 75 bytes. A plane of raw and both labels is three requests.
- Waiting on a host's request limit (Zenodo answers 429 freely) is left to `io`.

## Known limits

- One pixel per centre, no disc around it. Two centres in one pixel leave one mark: with `instance` the later
  one of the list keeps the pixel and the earlier id is not in the plane. (No file of the example has two
  centres in one pixel.)
- Only the first image and dot file are looked at when the array is opened. An image of another shape, a file
  that is not such a JSON, a wrong `count` or a centre outside is found when its plane is read, so a binding is
  sure only after every plane was read (as was done for Tested on).
- Pairing is by file name only. Two images (or two dot files) with one name in different folders raise; they
  need narrower globs, one array per folder. `a.tif` and `A.json` do not pair, nor do names that differ by a
  blank.
- A missing dot file is an error, not an empty plane.
- Images: single-series, single-page `YX` or `YXS` TIFF; no multi-page or planar TIFF, no JPEG or PNG. More than
  65,535 centres in one file raise.
- Stored zip members, plain urls, grey images, a second zip for the dot files, fractional coordinates, a UTF-8
  byte order mark and every error were exercised on hand-made files over a local range server only; the example
  is deflated members of one zip, RGB `uint8` images and whole-number coordinates. An HTTP directory glob was
  not run.

## Tested on

`examples/zenodo-19222986-irradiated-cell-foci.yaml`: Zenodo 19222986, γ-H2AX foci in irradiated human
lymphocyte nuclei. `cell-foci.zip` (1,342,980 bytes, md5 as Zenodo states it) holds 446 deflated TIFFs in
`cell-foci/images/`, 446 YOLO tables in `cell-foci/labels/xywh/` and 446 dot files in `cell-foci/labels/dots/`,
all of the same names but for the extension. The raw and the box label are read by
`tiff-yolo-boxes-zip-pair-i536`, as the match agent bound them; the dot label by this snippet. Every file of
the zip was read.

- **Images.** All 446 are single-page `YXS` `uint8`, 220 x 220 x 3, uncompressed, one strip, 145,340 bytes.
- **Dot files.** All 446 are an object with the keys `count` and `center`; `count` equals the length of
  `center` in every one. 1,987 centres, 0 to 13 a file, all pairs of whole numbers; x spans 81..140 and y
  85..131, so none is outside its image and none near its edge. **43 files hold `count: 0` and an empty
  `center`**: all-zero planes. No file has two centres in one pixel.
- **`[x, y]` = [column, row].** The images are square, so the extents do not decide. The red (γ-H2AX) sample
  at `(row y, column x)` has a mean of 190 over the 1,987 centres; at `(row x, column y)` 39. The red centroid
  in the 7 x 7 pixels around a marked pixel lies 0.2 px from that pixel's index in x and in y.
- **Against the YOLO tables.** Every dot file has as many centres as its table has rows, in the same order (so
  with `points: instance` a focus has the same id as with `boxes: instance` of
  `tiff-yolo-boxes-zip-pair-i536`). The Zenodo text says the dots are derived from the box centres: each centre
  lies 0 to 1.5 px left of and above its box's centre times 220 (mean 0.74 px in x, 0.77 in y; never right of
  or below it). 1,986 of the 1,987 marked pixels lie in the painted box of their row; the one that does not
  (`011227.39-39.RB`, centre `[105, 95]`) has a box of 1.4 x 1.1 px next to it. The snippet marks what the dot
  file says and moves nothing.
- **Every plane was compared.** All 446 planes of the `instance` and of the `semantic` label, read through this
  snippet (the harness loader and its `IO` class, the example's member globs), equal a rasteriser written apart
  from the zip's files: 1,987 marked pixels. A random 64 x 70 region of each plane equals the same cut of the
  whole plane, and plane k of the raw as `tiff-yolo-boxes-zip-pair-i536` reads it is the image of plane k's dot
  file, for all 446. This ran over a local range server that served the zip downloaded from Zenodo (446 x 3
  member requests are more than Zenodo's request limit lets a test make); the checks below ran on Zenodo.
- **Harness.** `smoke` on zenodo.org is ok: raw `[446, 3, 220, 220]`, labels `[446, 220, 220]` and
  `[446, 220, 220]`; warnings only that the labels' dtype `uint16` is not the record's `unknown`. `crop --n 8`
  did not end on zenodo.org within the test: the host answered 429 to all but 2 to 7 requests a minute, and
  `io` waited as it asked. Over the local server the same command made **1 crop of the 8 asked for**, with 76
  draws rejected by the content filter (below), and `verify` found nothing on it but `crop.json has no
  licence` (the issue's Record block has no licence field). That crop is plane 136, `014558.30-30.RB`, channel
  2 (blue): its points PNG holds 6 marked pixels with the ids 1 to 6 at the six `[x, y]` of the dot file, in
  the list's order, and the box label has the same id under each of them. `describe --binding` gives every id
  of the dot label one component on the planes it measured (44, 133, 223, 312, 401; plane 44 has no centre).
- **The content filter rejects most of this dataset, whatever reads it.** The images are a nucleus on black,
  and the harness refuses a crop in which one value fills more than 95%. A crop is one channel of one image
  (the images are smaller than a crop). 0 fills 97.2% to 100% of a red plane (median 99.0%) and 92.5% to 98.2%
  of a blue one (median 96.9%): of the 1,338 channel planes **22 pass, all of them blue (DAPI) planes**, 18 of
  which have a centre; no red (γ-H2AX) plane
  passes and the green sample is 0 in every image. `crop --n 4`, which is what tests a pull request, made **no
  crop** with any of the seeds 0, 1, 2 and 3 over the local server (40 draws rejected for content each time,
  exit 1), and the same with the dot label taken out of the binding, so with `tiff-yolo-boxes-zip-pair-i536`
  alone. That is the raw's content and the harness's rule, not this reader's doing, and nothing here works
  around it: a crop job of this dataset makes few crops or none, and none of the channel the foci are in.
  Whether the dataset rests is a person's decision.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
