# png-yolo-boxes-osf-folder-i601

Reads a YOLO **detection** set that lies in the folders of an OSF project (osf.io),
`<dir>/images/<stem>.png` with `<dir>/labels/<stem>.txt`. The files are found through the OSF API's listing of a
folder, which is a JSON:API document and not an HTML index: `harness list` finds no entry in it, so no glob url
can stand for the files. One array is either

- **the images** (no `boxes` param): one image per z plane, decoded with `imagecodecs`; an RGB PNG's samples are
  the c axis (`zcyx`, c = R, G, B), a grey PNG has none (`zyx`); `uint8`; or
- **their box tables** (`boxes: instance | semantic`): for each of the same images, the rows of its label file
  `class x_center y_center width height` (fractions of the image, separated by spaces or tabs) painted on that
  image's grid (`zyx`, `uint16`, 0 = background).

Written for `osf-fp2xe-apacc-pap-cell-classification` (issue #601): Pap smear slices of 1984x1984 RGB,
`smear-slices/<split>/images/<slide>_<x>_<y>.png`, with one box table each under `smear-slices/<split>/labels/`,
in a project of about 100,000 files. `tiff-osf-folder-canvas-krokicki-109` and `png-osf-folder-glob-i470` walk an
OSF listing too, but read grey images only and no box table; the catalog's YOLO readers take a zip, an HTML
directory or plain urls.

## What it reads, and what each step costs

- **url**: one, the OSF API's listing of a project's storage or of a folder in it,
  `https://api.osf.io/v2/nodes/<node>/files/<provider>/` or `.../<provider>/<folder id>/` (`<provider>` is
  `osfstorage`). The page of the storage in the OSF web app, `https://osf.io/<node>/files/<provider>` (a
  record's `download_url`), is taken too: it lists nothing (the web app's shell, the same for every project), so
  the snippet fetches it once, for the harness's record of the bound url, and asks the API for the listing. No
  `::`: the pattern for the files goes in `glob`.

  **Which of the two to bind:** a binding's urls must be on the record's hosts, and the worker refuses one that
  is not (`host 'api.osf.io' is not one of the record's hosts ['osf.io']`). A record that gives the storage's
  page as its `download_url` and names `api.osf.io` in no url of its data is bound with the page; both urls
  give the same arrays. Only the project's whole storage has such a page url: a folder further down is bound
  by its API listing, when the record's hosts allow it, or by the page and a longer `glob`.
- **the listing**: a folder's listing is read page by page (`links.next`), the bound url as it is given (the API
  sends 10 entries a page unasked), a subfolder through its `relationships.files` link at 100 entries a page.
  A folder is listed **only when the array needs it**:
  - a folder whose path and the glob's text before its first wildcard begin alike, i.e. the folders on the way
    to that text and those below it. `dataset_sample/smear-slices/test/images/*.png` lists the bound folder,
    `dataset_sample/`, `smear-slices/`, `test/` and `images/`: 5 pages, not the project;
  - for the boxes, the `labels` folders of the images found (one more page here).

  One open reads at most 400 pages (40,000 entries) and says so when a listing is longer.
- **the files**: each is fetched whole with `io.fetch` from the `links.upload` url of its listing entry (its
  storage url, `https://files.<region>.osf.io/v1/resources/<node>/providers/<provider>/<id>`, which is where
  `links.download`, `https://osf.io/download/<id>/`, redirects to; an entry without it is read from
  `links.download`). That host redirects to an object storage. The job needs the hosts of the listing
  (`api.osf.io`), of the storage url, of the object storage it redirects to, and `osf.io` when the url is the
  web page.
- **nothing is read before it is needed.** Every file is a request to a host that allows a few hundred in some
  minutes and then answers 429 (the harness waits and asks again), so an open that read every table of a folder
  would take minutes for a hundred files and hours for the full set:
  - `open_array` reads the listing and the first image (its PNG header is the grid of every plane; the file is
    the one plane 0 reads);
  - a raw plane fetches and decodes its image;
  - a label plane fetches its table and its image, of which it reads the header alone (33 bytes; the image is
    not decoded): the plane's shape must be the array's. The image is fetched whole and not by range, so that
    it is the file its raw plane reads and a later job finds it in the dataset cache; a range read would cost
    the host as many requests.

  The last plane made is kept, so the patches and the c planes of one image cost one decoding.
- **the array**: images `zcyx (files, 3, Y, X)` or `zyx`, `uint8`; boxes `zyx (files, Y, X)`, `uint16`. Y and X
  are the first image's. Planes are the matched images sorted by path as strings. `access` is `plane`;
  `voxel_size_nm` is None (a box table states none, and a PNG's pHYs chunk is a print density).

## Params, and how each is chosen

None needs `harness describe`: bind without a param and the error says what the folder offers.

- **`glob`** (needed by every array) picks the **images**, also for a label array: an `fnmatch` pattern over
  the paths of the files below the bound folder (`*` also crosses `/`), e.g.
  `dataset_sample/smear-slices/test/images/*.png`. Write the folder of the images out in full and keep the
  wildcards to the file name: only folders that the text before the first wildcard can match are listed, and a
  set with several split folders is one raw per folder. A label array takes its raw's glob; its tables are found
  from the images: the last `images` folder of an image's path becomes `labels` and its extension `.txt` (the
  rule Ultralytics loads a set by), so a raw and its label hold the same images in the same order.
  - Bound without it, open looks at the first page of the nearest 60 folders (of the subfolders of one folder
    at the first 6) and raises with each folder that holds files, the number of them and the first names, e.g.
    `dataset_sample/smear-slices/test/images/ (100 files: 669_15_34000_70000.png, ...)`,
    `dataset_full/smear-slices/train/images/ (17387 entries, of which the first page was read: ...)`, and names
    the folders it did not look at.
  - A glob that matches nothing raises with the folders it listed and those it did not list.
- **`count`** (optional): the number of images `glob` must match; open fails on another number and says how
  many there are. smoke's `shapes` gives it.
- **`boxes`** (label arrays): `instance` fills each box with its 1-based row number in its table (ids restart
  in every plane) and **needs no class names**; `semantic` fills it with class id + 1 and needs `classes`.
- **`classes`** (with `boxes: semantic` only, and required for it): the class names in class id order, the
  first is id 0, one for every id the tables hold (a value is its id + 1 = its position in the list, from 1).
  The tables hold ids only. `boxes: semantic` without `classes` reads the array's tables (all of them up to
  100; of a larger array 100 evenly spaced ones, and it says so) and raises with the ids they hold:
  `... the 100 tables of this array hold the class ids 0 (209 boxes), 1 (386 boxes), 2 (6 boxes), 3 (21 boxes)`.
  That costs a request or two per table (5.5 minutes for the 100 tables above), once. The names of those ids
  then come from the record or its paper, and the binding says where from. A table that holds an id past the
  list raises when its plane is read, with that table's ids. `classes` with `boxes: instance` or without `boxes`
  raises.

## How a table is painted, and what is checked

- A box covers every pixel it touches: its edges `(centre -+ size / 2) * image size` are moved outwards to
  pixel boundaries (an edge within 1e-6 px of a boundary is on it, since the fractions are rounded decimals).
- A box that reaches past its image is clipped to it.
- Boxes are painted largest first, so where two overlap the smaller one is on top (file order breaks ties). A
  box that lies wholly under smaller ones has no pixel of its own.
- An empty table is an all-background plane. Blank lines are not rows; CRLF line ends and a BOM are read.
- **At open:** the url's form; the params; that the glob matches files and `count` of them; for the boxes that
  every matched file lies under an `images` folder and has its table in the listing (a missing table raises and
  names the images: it is not taken for an empty one); that the first image is an 8-bit RGB or grey PNG.
- **When a plane is read:** its image's header against the first image's (another height or width raises and
  names both; a raw's images are all RGB or all grey; nothing is padded, cropped or resampled), and for a label
  every row of its table: five fields (a row with more is a polygon or an oriented box), a whole class id, a
  centre in 0..1 and a width and a height in 0..1 (numbers above 1 are pixels) that are not 0. A row that fails
  raises with the table, the line and its text. A raw image must decode to its header's shape.

## Known limits

- **Checked plane by plane.** Only the first image's header is read at open. A table with a row this snippet
  refuses, an image of another shape, or (semantic) a class id past `classes` is found when its plane is read,
  not when the binding is matched. This is the price of not asking the host for every file at open.
- **One shape.** Every image of an array has the first image's height and width. A set whose images differ
  needs a snippet that places them on a canvas.
- **A row without area raises** (a width or a height of 0), as do boxes in pixels, polygon, oriented-box and
  pose rows. None of the 200 tables read while testing has such a row, or a box that reaches past its image.
- **The labels are boxes, not masks**: where a box was drawn, not the object's outline, and overlapping boxes
  hide each other. Whether a binding may call that `instance` or `semantic` is a human's decision.
- **An image without a `.txt` raises** for a label array; the YOLO habit of leaving out the table of an image
  without objects is not read as background. An image that is under no `images` folder has no table.
- **Rate limits.** A file costs the storage host two requests (the HEAD and the GET of `io.fetch`; the GET is
  redirected to the object storage). Planes are fetched one after another. A job that reads a few planes takes
  seconds; reading every plane of a 100-image array is some minutes.
- **`*` crosses `/`**, so a glob such as `dataset_full/smear-slices/*/images/*.png` lists every folder below
  `dataset_full/smear-slices/`, the `labels` folders included. Name the folder in full instead.
- **A changing listing.** A listing's JSON carries each file's download count and has no ETag, so the harness
  tells a cached page from a new one by its length; a count that gains a digit between the HEAD and the GET of
  a page fails that open with a length error, and a rerun reads it. The web page's ETag and Last-Modified
  differ from one request to the next (two answers 3 s apart gave two of each, both 4,207 bytes), so the
  validators a crop records for the page say which answer that job got, not a state of the files; the page is
  fetched again when they differ, 4 kB.
- PNG only: 8-bit RGB or 8-bit grey. Alpha, palette, 16-bit and transparent (tRNS) PNGs raise, naming the kind.
  More than 65,535 boxes in a table raise. One url, one folder tree; a table is looked for in the same listing.
- Tested on real data on RGB images and CRLF tables without an empty one. Grey images, empty tables, a BOM,
  tabs, clipped boxes, listings of several pages, the page limit and every refusal were exercised on a made-up
  folder tree served by a stand-in for `io`.

## Tested on

`examples/osf-fp2xe-apacc-pap-cell-classification.yaml`: the two split folders of `dataset_sample/smear-slices/`
of OSF project `fp2xe`, 100 images and 100 tables each, bound as two raws `zcyx (100, 3, 1984, 1984) uint8` and
an `instance` label `zyx (100, 1984, 1984) uint16` for each. The url of all four arrays is the storage's page,
`https://osf.io/fp2xe/files/osfstorage`, the record's `download_url`: the record's hosts are `osf.io` alone, and
the worker refused the binding's first form, which gave the API's listing
`https://api.osf.io/v2/nodes/fp2xe/files/osfstorage/`. `harness smoke` passes on it (11.2 MB: the page, 4 kB,
the listing and the first image of each split), with the shapes it gave for the API url.

- **The tables.** All 200 were downloaded apart from the snippet and held against the sha256 their listing
  entries state: 1,319 rows of five space-separated fields with CRLF line ends, 1 to 25 rows a table, no empty
  table, no row without area, no box past its image.

  | split | tables | rows | id 0 | id 1 | id 2 | id 3 |
  |-------|-------:|-----:|-----:|-----:|-----:|-----:|
  | test  | 100 | 622 | 209 | 386 |  6 | 21 |
  | train | 100 | 697 | 166 | 503 | 23 |  5 |

  The snippet's error for `boxes: semantic` without `classes` states the same counts for test. Painted by the
  snippet as `instance` and as `semantic`, all 200 tables equal a second painting (boolean masks over the pixels
  each box touches). 716 pairs of boxes overlap; in three tables one box lies wholly under smaller ones.
- **Planes through the harness's loader and `io`**, each compared with the file downloaded apart from the
  snippet (sha256 as listed) and decoded with pypng, and with the second painting of its table: test z 0
  (`669_15_34000_70000`, the file the issue names: one box of class 1 over 99.4% of the slice), z 1, z 2 and
  z 63 (`669_15_46000_200000`, 25 boxes), train z 0 and z 24 (`19_17_22000_54000`, 24 boxes). Whole planes,
  256x256 regions and single channels are equal, for the images and for `instance` and `semantic` boxes.
- **The images.** The PNG header of each of the 200 was read apart from the snippet (a range request for its
  first 33 bytes): all are 8-bit RGB, 1984x1984, not interlaced.
- **Looked at**: the boxes of train `19_17_22000_54000` drawn on its image each frame one cell.
- **`harness crop --n 4`** on the binding as it is now (the page url) wrote four crops with their label
  (23.6 MB fetched), and each `crop.json` names the page as its source with the validators of the page.
  `harness verify` on them, run with the issue's record block, reports one error per crop, `crop.json has no
  licence` (that block carries no licence), and no other. The planes compared above were read with the API url;
  from the listing on the two urls take the same path through the snippet.
- **Class ids.** No file of the project names the ids 0 to 3, so the example binds `instance` alone. An
  observation, not a statement of the files: of the sample's cell crops
  (`cell-images/<split>/<class>/<slice>__<n>__<a>_<b>__<date>.png`) whose slice has a sample table, 46 have a row
  centred within 5 px of (y `a`, x `b`), and in all 46 the folder and the row's id agree as healthy 0,
  rubbish 1, unhealthy 2, bothcells 3; the other 409 match no row centre that way.
- **The full set** (`dataset_full/smear-slices/test` 3,984 pairs, `train` 17,387, by the entry counts of their
  listings) holds the same kind of files and was not read; it is bound the same way, one raw per split.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
