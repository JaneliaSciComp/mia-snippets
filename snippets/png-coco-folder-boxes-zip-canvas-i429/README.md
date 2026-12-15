# png-coco-folder-boxes-zip-canvas-i429

Reads a zip in which PNG images lie in **several folders, each with an MS COCO JSON of its own** (a Label Studio
export per class folder: `<set>/<taxon>/result.json` beside `<set>/<taxon>/images/*.png`), as arrays over all
folders at once: one image per z plane, and the COCO `bbox` entries of each image painted on the same plane,
**of every category or of the categories a binding names** (`classes`). No `segmentation` is needed: the boxes
are the label.

Other readers do not fit such a set:

- `png-coco-boxes-zip-i547`, `jpeg-coco-category-boxes-zip-canvas-i542` and `jpeg-coco-boxes-zip-sizes-i486`
  take one COCO file per array, so 32 folders are 32 raws (times the image sizes, for the two that make one array
  per size), and none reads a PNG with an alpha sample.
- `svs-coco-boxes-i308` reads one image per array, and its `semantic` refuses a category of id 0.
- `coco-json-polygons` needs polygons; `png-zip-json-boxes-krokicki-281` needs one JSON per image.

**This snippet adds pixels the files do not hold.** Every plane is a canvas: the largest `height` and the
largest `width` that the COCO files state for the array's images. A file sits at the **top left** of its plane
(file pixel (y, x) is plane pixel (y, x), so a box's coordinates are plane coordinates) and the rest of the
plane is 0, in every channel of the images and in the boxes. Nothing is cropped or resampled. See *What the
fill means*.

- **URL.** One url: the zip, a plain URL. The files inside it are chosen by params, not by a `::<member>` or
  `::<glob>` url, which raises: the harness's `fetch` fetches every binding url, and the zip is one download in
  large pieces where a member glob is one request per file.
- **`images`** (needed by every array): an `fnmatch` pattern over the zip's member names (`*` also crosses `/`)
  for the PNGs of all folders, e.g. `bacteria/*/images/*.png`.
- **`annotations`** (needed by every array): the path from an image's folder to the COCO JSON that lists it,
  `/`-separated, with `..` for the folder above: `../result.json` reads
  `bacteria/Escherichia coli/images/67d3979d-01.png` with `bacteria/Escherichia coli/result.json`. Each image
  is read with the file found from **its own folder**, so one param serves every folder. A path that leads to
  no member of the zip for some image raises.
- **Which image is which entry.** A member is the `images[]` entry of its folder's COCO file whose `file_name`
  has its base name (the name without folders, `/` or `\`: Label Studio writes
  `..\..\label-studio\label-studio\media\upload\15\67d3979d-01.png`). A matched member that its file does not
  list raises and is named, as do two entries of one file with that name, two `images[]` entries of one file
  with one `id`, and an entry without a `file_name` or without a whole-number `id`, `height` and `width`. An
  `images[]` entry that no matched member has is not in the array (that is how a pattern selects part of a
  set).
- **Planes.** The matched members in the natural order of their member names, so folder by folder; digit runs
  compare as numbers (`2.png` before `10.png`, and so `1b690fe9-02.png` before `02433eae-51.png`). Arrays that
  are given the same `images` and `annotations` hold the same file in the same plane and have the same canvas,
  whatever their `boxes` and `classes`.
- **Images** (no `boxes`): 8- or 16-bit PNG, grey or RGB, with or without an alpha sample, decoded by libpng
  (`imagecodecs`). **The colour samples are the c axis**: RGB and RGBA are `zcyx` with c = R, G, B; grey, with
  or without alpha, is `zyx`. `uint8` or `uint16`, the colour samples as stored; no gamma or background colour
  is applied.
  - **An alpha sample is not a channel of the array.** The harness takes every c plane for a picture and
    crops it as raw, and an alpha plane is none. It is read as what it is, the file's statement of where its
    picture is: **a pixel of alpha 0 is 0 in every colour sample**, as the plane beyond the image is, whatever
    colour the file stores under it; a pixel of any other alpha has the colour samples the file stores (PNG
    stores them not multiplied by alpha, and they are not multiplied here). The alpha itself is not in the
    array and is not turned into a label. See *The alpha sample* for what it holds in the example.
  - The array's bit depth and channels are the first image's, read from its header at open. At `read`, an image
    of another bit depth or colour type raises (an RGB file among RGBA files too), as does one whose height
    and width are not what its `images[]` entry says (the canvas and the boxes are placed by that entry).
  - A palette PNG, 1-, 2- or 4-bit samples, and a `tRNS` chunk (which decodes to a sample the header does not
    announce) raise, saying what the file is.
- **Boxes** (`boxes`): `zyx`, `uint16`, 0 where no box is.
  - **`classes`**: a list of category names, e.g. `[Gram-negative, Gram-positive]`. Only the annotations whose
    category is one of them are read; the others are neither painted nor counted. Each name must be the `name`
    of exactly one entry of `categories[]` in **every** COCO file of the array (matched exactly, case
    included); the files may give it different ids. Without `classes` the boxes of all categories are read. It
    is a param of the boxes only: on an array without `boxes` it raises.
  - `boxes: semantic` fills each box with its class. With `classes` that is the **1-based position of its
    category's name in the list**: one value in every folder, and never 0, so a category that the files number
    0 (here `Bacillus`) is not the background. Without `classes` it is the `category_id`, which must then be in
    1..65535, and all COCO files of the array must give the same ids to the same names; otherwise it raises
    with the `classes` list to give.
  - `boxes: instance` fills each box with its 1-based number among its image's **read** boxes, in
    `annotations[]` order (ids restart in every plane, and depend on `classes`).
  - With `classes`, or with `semantic`, an annotation of the array's images whose `category_id` is not an id of
    its file's `categories[]` raises: it cannot be said which class the box has.
  - A `bbox` is read as COCO defines it, `[x, y, width, height]` in the image's pixels, x right and y down from
    the top left corner. It covers **the pixels whose centre lies in it**: rows
    `[ceil(y - 0.5), ceil(y + height - 0.5))`, columns `[ceil(x - 0.5), ceil(x + width - 0.5))`, which moves
    each edge to the nearest pixel edge.
  - A box that reaches past its image is cut to it. A read box that then covers no pixel (no width or height,
    wholly outside the image, between pixel centres) raises, and the error names every such box; so do a `bbox`
    that is not four finite numbers and a negative width or height. Nothing is left out silently.
  - Boxes are painted largest first (by `width * height` of the `bbox`), so where two overlap the smaller one
    is on top; of two equal boxes the later one in `annotations[]`. An overlapped pixel carries one value and
    the other box's claim to it is lost. Boxes of categories that are bound as separate arrays do not hide
    one another.
  - An image without a read box is an all-background plane. `segmentation`, `area`, `iscrowd`, `ignore` and
    every other key are ignored.
- **The labels are boxes, not masks.** The array says where a box was drawn, not where an object's outline is.
  Whether a binding may call that `instance` or `semantic` is a human's decision.
- **Open.** `open_array` reads the zip's directory and every COCO file that an image of the array has (32 in
  the example, one request each). An array of images also fetches its first image's file for the header; an
  array of boxes fetches no PNG.
- **Access.** `plane`, for both. A PNG is one deflate stream, so an image is decoded whole whatever the
  region; the last plane built is kept, so the c planes of one image cost one fetch and one decode. A plane of
  boxes costs no bytes (the JSONs were read at open); it is `plane` so that the harness may take it whole and
  look for an annotation on it.
- **Transport.** `io.list` for the zip's directory, `io.fetch` for each COCO file and each PNG as
  `<zip>::<member>`: the harness asks for the member's own bytes in one request, inflates it and checks its
  CRC, and keeps it in the dataset cache. Stored and deflated members read alike. Where a server gives no
  range (`NeedsFetch`), the zip is staged whole once and read from there.
- **Voxel size:** `None`. COCO states none, and the example's PNGs carry no `pHYs` and no calibration (their
  only chunks are `IHDR`, `sRGB`, `eXIf`, `IDAT` and `IEND`; the `eXIf` of the two files read holds the colour
  space and the pixel dimensions only).

## Choosing params

Nothing has to be measured, and no other tool has to look into the files. Each error lists the choices:

- `images`: leave it out and the error lists what the zip holds as ready patterns with file counts, first the
  patterns that take several folders at once, e.g.
  `'bacteria/*/*.json' (32 in 32 folders), 'bacteria/*/images/*.png' (1972 in 32 folders)`, then folder by
  folder. A pattern that matches nothing gives the same list.
- `annotations`: leave it out and the error says what the zip offers from the folder of the first image, e.g.
  `'../result.json'` (the `.json` members in that folder or above it, the nearest first). A path that does not
  lead to a member for every image names the first images it fails for and where it led.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is; an array without it is the
  images. Any other value raises with the two.
- `classes`: bind `boxes: semantic` without it first. If the files number a category 0, or disagree on their
  ids, the error gives the category names as a ready list in id order. Any wrong name (`classes: ['?']`) raises
  with the categories and the number of boxes each has on the array's images, e.g.
  `0: 'Bacillus' (6677), ..., 5: 'Gram-negative' (835), 6: 'Gram-positive' (1899)`. Where the categories are
  two kinds of statement about one image (the shape of the cells, the Gram stain of the smear), bind one label
  array per kind, each with the names of its kind in the order of the values 1, 2, ...
- The canvas is not a param. The array's shape, which `harness smoke` prints, shows it.

## What the fill means

- The 0 beyond an image is not data, and neither is the 0 of a pixel whose alpha is 0: both are places where
  the file has no picture. The array does not say which zeros are which, nor tell them from a black pixel of
  the picture. A plane's image extent is its `images[]` height and width; the array does not carry it.
- The harness draws crops anywhere on the canvas. A crop can therefore show the right or bottom edge of an
  image with 0 beyond it, and its intensity stretch includes the fill. A crop that lies wholly in the fill is
  constant and the harness's content filter drops it; a crop aimed at an annotation always holds image.
- One large image sets the canvas for all. To bind outsized images apart, give an `images` pattern that
  matches only them (there is no `exclude`).

## The alpha sample

The example's PNGs are RGBA, and the record could not say whether the alpha means anything. It does: a file
holds a round picture (the microscope's field of view) on a transparent surround. Alpha is 255 inside the
circle and 0 outside it, with a thin antialiased rim of values between (2,932 to 6,092 pixels a file, a ring
a little over one pixel wide; in the three files looked at for it, the colour stored in the rim is the
picture's at full strength, not darkened by its alpha). Over all 1,972 files, every one decoded: alpha is 0
on 21.2 % to 21.3 % of a file's pixels, which is the corners of a square outside its inscribed circle
(1 - pi/4 = 21.5 %) and the "21 % zeros" the record measured; and R, G and B are 0 wherever alpha is 0 (no
file holds colour under a transparent pixel).

So the alpha is a mask of the field of view and not a fourth colour. A first version of this snippet handed
it on as c = 3. The harness draws a crop's c plane at random and wrote such crops as raw: flat 255 inside the
field, 0 outside it, no cell in sight and a box on top (in a rerun of 12 crops, the 3 drawn at c = 3). No
picture is overexposed: in the file with the most of them, 0.007 % of the field's pixels are 255 in R, G and
B, and at most 1.3 % of a field is 255 in any one of them. Now c is R, G, B. The rule for alpha 0 changes no
value of the example (the files store 0 there already); it is there so that the surround of a picture and
the canvas beyond it read alike in a set whose files do store colour under transparent pixels. The black
corners of a field of view stay in the planes: they are in the files.

## Known limits

- The fill, above. A set whose images share one shape needs no canvas and loses nothing here.
- One zip, and each image's COCO file at one relative path from its folder. An image is found in its file by
  its base name only.
- A category is chosen by its name, which must be the name of one category in every file; there is no choice by
  id or by `supercategory`. A named category without a box on the array's images gives no error (the error for
  a wrong name shows the counts): in the example `Diplobacilli`, `Diplococci` and `Palisading` are categories
  of every file and have no box.
- Instance numbers restart in every plane and depend on `classes`; they are not the file's annotation ids.
- A box that covers no pixel always raises; there is no param to leave boxes out.
- Sizes and kind of the PNGs are checked at `read`, image by image (the first image's header at open).
- Each image is decoded whole and each plane is a full canvas in memory; reading a z range stacks that many.
- Every COCO file is parsed at open, for the images as for the boxes, by every array of the binding; the
  harness's cache makes the second array's fetches free, the parsing is repeated. On a host that paces
  requests (Zenodo) the first open takes a request per COCO file: 2.5 minutes for the example's 32 when the
  host answered in 4 to 5 s, and more than nine when it answered in 12 to 30 s after a large download.
- More than 65,535 read boxes on one image (instance), a `category_id` above 65,535 (semantic without
  `classes`) or more than 65,535 `classes` raise. No polygons, RLE or keypoints. No palette PNG.
- The alpha sample is not in the array, so where a file's picture is cannot be read from it (in the example:
  inside the circle inscribed in the image's square). Partly transparent pixels keep their stored colour and
  are not blended with anything.
- Interlaced PNGs were not exercised. Grey, grey with alpha, RGB and 16-bit PNGs, colour stored under alpha 0,
  stored members, a COCO file beside its images or two folders up, files that give different ids to one name,
  `semantic` without `classes`, boxes outside the image or without pixels, and a server without Range were
  exercised on synthetic zips only. The example is deflated members of 8-bit RGBA PNGs with fractional boxes,
  on a host that answers Range.

## Example

`examples/zenodo-18420874-bacteria-gram-morphology-boxes.yaml`: brightfield smears of 32 bacterial taxa,
`bacteria.zip` (3,394,557,834 bytes) with one folder per taxon, each holding `result.json` (a Label Studio COCO
export) and `images/` with 57 to 69 PNGs, 1,972 in all.

- **Files.** All 2,004 members are deflated. All 1,972 PNGs are 8-bit RGBA, not interlaced, square, in 95
  sizes from 739 to 1532 px (541 are 1225 x 1225, the record's shape; 17 are 1532 x 1532), and each has the
  size its `images[]` entry states (every file decoded). The canvas is 1532 x 1532.
- **COCO files.** 32, with 57 to 69 `images[]` entries each: every PNG is listed by the file of its folder, by
  the base name of a `file_name` such as `..\..\label-studio\label-studio\media\upload\15\67d3979d-01.png`,
  and no file lists an image that is not there. No base name occurs in two folders. Image ids restart at 0 in
  every file, which is why an image is read with its own folder's file.
- **Categories.** The same 11 in every file, ids 0..10: `Bacillus` (6,677 boxes), `Coccobacillus` (540),
  `Coccus` (3,618), `Diplobacilli` (0), `Diplococci` (0), `Gram-negative` (835), `Gram-positive` (1,899),
  `Palisading` (0), `Staphylococci` (393), `Streptobacilli` (377), `Streptococci` (276): 14,615 boxes, every
  `segmentation` empty.
- **Boxes.** All fractional (Label Studio's percentages times the image size). 72 reach past their image or
  start before it, by at most 7e-13 px, and are cut; none covers no pixel (the smallest side is 1.9 px). Every
  image has at least one box. Most Gram boxes are region boxes (median 74 % of their image's area); 1,748 images have
  one, 214 have 2 to 14 and 10 have none. 2,065 pairs of morphology boxes and 53 pairs of Gram boxes overlap.
- **Binding.** One raw `zcyx` `(1972, 3, 1532, 1532)` `uint8` and two `semantic` labels `(1972, 1532, 1532)`:
  morphology (`classes` the nine shape names: 1 Bacillus, 2 Coccobacillus, 3 Coccus, 7 Staphylococci, 8
  Streptobacilli and 9 Streptococci occur) and Gram stain (1 Gram-negative, 2 Gram-positive).
- **Checked.** From a downloaded copy of the zip, all 1,972 image planes were read through the snippet, whole
  and as one c plane's 256 x 256 region, and compared with a separate reading (plain `zipfile` and
  `imagecodecs`: R, G and B at the top left, 0 where alpha is 0 and beyond the image): every plane agrees. For
  one file of each folder a second decoder (`pypng`) gave the same four samples in the same order, so c 0..2
  are the file's R, G and B and the sample left out is its alpha. The boxes are untouched by the alpha: when
  the snippet was written, every plane of boxes (the two labels of the binding and `instance` without
  `classes`) equalled a per-pixel test of every box against pixel centres. The issue's test image
  `bacteria/Escherichia coli/images/67d3979d-01.png` (1225 x 1225) is plane 460, read with
  `bacteria/Escherichia coli/result.json`: five `Bacillus` boxes (value 1 in the first label) and one
  `Gram-negative` box (value 1 in the second); the record's sample `00d4b8f8-25.png` (1025 x 1025) is plane
  436. `harness smoke` and `harness crop --n 12` ran against zenodo.org (3.1 MB and 9.7 MB fetched): 12 crops,
  each of c 0, 1 or 2.
- The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
  commit that adds it); a binding written by the worker names a commit that contains the snippet.

See the binding's `reasons` for each choice.
