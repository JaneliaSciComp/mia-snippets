# tiff-grey-github-folder-text-points-i1747

Reads the single-page grey TIFFs of **one folder of a GitHub repository**, found through the folder's own page,
one file per z plane (`zyx`, the files' own type), and, as a label, the points each image has in a **headerless
two-column text table of its own** in another folder (`Training Images/<stem>.tif`,
`Training Manual Coord/<stem>_coords.csv`), given in **MATLAB coordinates** (`origin: 1`) or numpy's (`origin: 0`).
It is for a collection that the other snippets cannot bind:

- the files are served by raw.githubusercontent.com, which has **no directory index**, so no glob url can stand
  for them, and a binding would otherwise list every file (2,208 urls for the example);
- the pictures of one folder **differ in height and width** and are not all square (185x184);
- the tables hold **fractions** (`13.25,24.25`, `59.210828881722215,165.7051254315823`) counted from **1 at the
  centre of the first pixel**: a point marks pixel `floor(x - 0.5)`. `tiff-grey-hf-repo-csv-points-i1130` reads
  such files but knows only origins of 0 (`floor(x + 0.5)`, or `floor(x)` for a corner origin), which puts cones a
  pixel off; `txt-points-planes-i398` knows origin 1 but takes whole numbers on one fixed shape;
- one deposit writes its tables with commas (`x,y`) and with tabs (`x<TAB>y`): both are read.

z has no spatial meaning: plane k is the k-th file, a picture of its own.

## URL

One url per array, the **page of the folder** on github.com:

```
https://github.com/<owner>/<repo>/tree/<branch, tag or commit>/<folder, percent-encoded>
```

The page is HTML that embeds the folder's listing as JSON, in `<script type="application/json"
data-target="react-app.embeddedData">`: `payload.codeViewTreeRoute` holds `path` (the folder),
`refInfo.currentOid` (the commit the listing is of) and `tree.items`, one `{"name", "path", "contentType":
"file" | "directory"}` per entry, with `tree.totalCount`. It is staged whole with `io.fetch` (0.47 to 0.66 MB for
the example's folders of 80 to 640 files; the page states no length, so it cannot be read by range).

- **Write a commit as the ref** (`/tree/<40 hex digits>/...`): a binding then reads the files it was tested on
  whatever is pushed later. With a branch the snippet still reads the files at the commit the page states.
- **A file's url** is `https://raw.githubusercontent.com/<owner>/<repo>/<commit>/<path>`, each part of the path
  percent-encoded (a space is `%20`, a `+` is `%2B`). The job must be allowed both hosts, `github.com` and
  `raw.githubusercontent.com`.
- **The planes** are the folder's `.tif` and `.tiff` files (or those `glob` matches), sorted by name as text.
  Subfolders are not entered: a folder is an array.
- **Plain urls of TIFF files** are taken instead of a page, in the order the binding gives them (any http
  host); `glob` is refused with them, and a table's url is derived from its image's url. No page is read then
  and the job needs the files' host only.
- **Which of the two to bind.** A binding's urls must be on the record's hosts. Where the record names
  `github.com`, bind the page. Where it names `raw.githubusercontent.com` only (the example's record: its
  sample urls are raw files), a page url is refused (`host 'github.com' is not one of the record's hosts`):
  bind the plain file urls, a label with the same list as its raw. The names are the folder's page's `.tif`
  entries all the same; binding the page once under a job that may reach github.com is a way to check them
  (`count`, the sizes).

## Params and how each is chosen

No param needs `harness describe`: each is chosen from the snippet's own errors and the deposit's documentation.

- **`glob`** (optional, with a page): an `fnmatch` pattern over the names of the folder's files. Without it the
  planes are all `.tif`/`.tiff` files. A glob that matches nothing, and a folder without TIFFs, raise with what
  the folder holds: `the folder Images and Results/Split Detector at commit ab01... holds 4 files (1 .csv, 3
  .mat): ...; and 8 folders, each with a page of its own: CNN Training-Split Detector, Probability Maps,
  Training Images, ...`.
- **`size`** `[height, width]`: the array holds the files of **exactly that size**, each plane its file and
  nothing added; one array per size. **How to choose it:** bind with the url alone. Files of one size are the
  array as they are; files of several sizes raise with what is there: `the 80 files are, as height x width and
  type, the most frequent first: 200x200 uint8 x5 (e.g. ...); 218x218 uint8 x5 (e.g. ...); ... The smallest
  canvas that holds them all is canvas: [236, 236]`. Open measures: it reads the TIFF header of every file.
- **`canvas`** `[height, width]`: the array holds every file, each unchanged at the top left of a plane of that
  size (file pixel (y, x) is plane pixel (y, x)) and 0 beyond it; a label's points keep their coordinates. Open
  reads the listing and the first file's header, no other file; a larger file raises when its plane is read. Not
  together with `size`. Take it from the error above; for files of one size it is that size (smoke's shape), and
  spares every later open the headers.
- **`count`** (optional): the number of planes the array must have, from smoke's `shapes`. Open fails on another
  number, so a folder that changed is noticed instead of shifting z.
- **`points`** (makes the array the label): the place of an image's table relative to the image's folder, with
  `{name}` for the image's file name without its extension and `..` for the folder above, written as the names
  are: `../Training Manual Coord/{name}_coords.csv`. The label takes the urls, `glob`, `size`, `canvas` and
  `count` of its raw, so both have the same planes. With a page, the tables' folder is read from its own page at
  the same commit and every image must have its table there; a template that names no file raises at open with
  the images concerned, what the tables' folder holds, and its files that hold the first image's name.
- **`columns`** (required with `points`): `xy` when a line is column, row of the image, `yx` when it is row,
  column. The files do not say; the deposit's documentation does (the example's README: "(x , y) pixel
  positions").
- **`origin`** (required with `points`): what the table calls the centre of the first pixel. `1`: MATLAB
  coordinates, a point marks pixel `floor(coordinate - 0.5)`, coordinates run from 0.5 to size + 0.5. `0`:
  numpy's, pixel `floor(coordinate + 0.5)`, coordinates run from -0.5 to size - 0.5. The files do not say; the
  program the points were marked with does (the example's README: "in Matlab's default coordinate system").
  **How to check `columns` and `origin`:** bind the label without them. The error reads the first image and its
  table and says how the points lie under each of the four choices: `the table holds 275 points (whole numbers),
  its first column running 1 to 150 and its second 1 to 150; the image is 150x150 (height x width) with a mean of
  32.946; columns xy, origin 1: 275 of them lie on the image, where its mean is 60.5527; columns xy, origin 0:
  258 of them lie on the image, where its mean is 54.8411; columns yx, origin 1: 275 ..., where its mean is
  34.0364; columns yx, origin 0: 258 ..., where its mean is 33.8721` (bright cones: xy and 1). A coordinate
  below 0.5 anywhere means 0, one of size + 0.5 or more means 1.
- **`outside`** (default `raise`): a point that lies on no pixel of its image raises when its plane is read, with
  the table, the line, the range of each column and the number of points that fit under each choice, so that
  wrong `columns` or `origin` are noticed. `drop` leaves such a point out (its line number marks no pixel; the
  other points keep their numbers). Nothing is clamped onto the image. Choose `drop` only when `columns` and
  `origin` are known and the error shows a stray point just past an edge.

## What it returns

- **Images:** `zyx`, `(files, height, width)`, in the type of the files (the first file's, native byte order),
  values as stored. Each file must be a TIFF of one page with one sample per pixel, min-is-black, in any
  compression tifffile decodes; an RGB, palette or multi-page TIFF, a file of another type than the first, and a
  file that is not a TIFF raise, naming the file.
- **Label:** `zyx` uint16 on the same planes. The pixel a point lies in is the 1-based number of the point's
  line in its table (blank lines are not counted), every other pixel 0: a points table, not masks, and ids
  restart in every plane. Two points in one pixel: the later line is kept. An empty table is an image without
  points. A line that is not two numbers separated by a comma, a tab or spaces (a header, a third column, NaN)
  raises with its number; more than 65,535 points in a file raise.
- **Reading.** An image plane decodes the rows it is asked for: of an uncompressed file those rows, of a
  compressed one (packbits here) the strips that hold them; a tiled file is decoded whole. A file of at most
  8 MiB is staged whole with `io.fetch` (one request; the example's are 22 to 76 kB); a longer one is read by
  range. A label plane fetches its table; its image's size is the one open measured or, with `canvas`, read from
  the image's header (the image is not decoded). **Access** is `plane` (`chunk` for images whose first file is
  longer than 8 MiB and is read by rows or strips).
- **Voxel size.** `None`: the files state no calibration.

## Limits

- **The page is GitHub's web page, not an API**: its embedded JSON is what github.com sends a browser today.
  A page without it raises, saying what was expected and to bind plain file urls instead, which need no page. A
  listing that the page cuts short (`tree.totalCount` larger than the entries it holds) raises as well; none of
  the example's folders (up to 640 entries) is cut.
- The page differs from request to request (tokens, and often its ETag), so a job usually fetches it again
  though the dataset cache holds an earlier one: 0.5 to 0.7 MB per array, and one more page for a label (the
  tables' folder). A second `harness smoke` of the example fetched 1,524,835 bytes.
- Without `canvas`, open asks for every file (its header; a file under 1 MiB is fetched for it).
- With `canvas`, a file larger than the canvas or of another type, and with either, a table this snippet
  refuses or a point off its image, is found when its plane is read, not at open (the first plane excepted).
  With `columns` the wrong way round, square images raise nothing: the points are transposed.
- One type per array. Private repositories are not read: `io` sends no token. Files kept in Git LFS are not
  read (raw.githubusercontent.com serves their pointer).
- A binding of a page names the page, not the files: crop.json's source validators include the page's.
- A page url needs `github.com` among the record's hosts; the example's record has only
  `raw.githubusercontent.com`, so the example lists the 1,104 image urls (twice: raw and label).
- The label is points, not masks. Whether a binding may call it `instance` is a human's decision.

## Tested on

`github-cunefare-aoslo-cone-detection` (`examples/`): github.com/DavidCunefare/CNN-Cone-Detection at commit
`ab01ed7666c8ffdbfc0c12d75366dc460f7e55d2`, four folders of images, each with its folder of manual cone
coordinates: confocal training (200 images, 150x150) and validation (640), split detector training (184 images
of 25 sizes, 190x190 to 242x242) and validation (80 images of 40 sizes, 172x172 to 236x236, among them 185x184).

Checked on the real data, against a copy of the 2,208 files taken with curl:

- **Every one of the 1,104 TIFFs** read through the snippet (page url, `canvas`; the same files as the example's
  plain urls) equals tifffile's own decoding
  of the file at the top left of its plane and is 0 beyond it, whole and in a sub-region with a step. All are
  single-page YX uint8 min-is-black; 1,088 packbits in 3 to 8 strips, 16 uncompressed in one strip.
- **Every one of the 1,104 tables** (293,670 points) read through the snippet equals a second marking written
  apart from it (`floor(x - 1 + 0.5)`, `floor(y - 1 + 0.5)`, line number as id). The confocal tables are
  tab-separated whole numbers (255,933 points, 205 to 402 per image), the split-detector ones comma-separated
  with fractions (37,737 points, 47 to 834 per image; 35,677 lines hold a fraction). No two points of a table
  share a pixel.
- **Points off their image: two**, both confocal, both `x = 151` on a 150-wide image
  (`JC_0015_TL_0.46_aligned_CenterCropped_manualcoord.txt`, `151 109`; `JC_0616_BL_0.77_...`, `151 115`). The
  example binds the confocal labels with `outside: drop`, which leaves these two out; the split-detector labels
  keep the default and raise nothing.
- **`columns: xy`, `origin: 1`**: the deposit's README ("(x , y) pixel positions (in Matlab's default coordinate
  system)"). The files agree: no coordinate is below 1, the confocal tables hold 150 (and 151), the
  split-detector ones reach 240.97 on an image 240 high, and on the first confocal image the mean under the
  points is 60.6 as xy from 1, 54.8 as xy from 0 and 34 as yx, beside 32.9 overall.
- The issue's cases: the quarter-pixel table of `AD_10253_..._1.25e+03um T178um S` (174 rows) on its 194x194
  image, as plain urls: `13.25,24.25` marks row 23, column 12, `17.75,14.25` row 13, column 17; and the 185x184
  image `AD_10252_..._1.14e+03um N76.6um S` as plane 1 after a 188x188 one, by `canvas` (0 beyond its 185 rows
  and 184 columns, its 194 points marked) and by `size: [185, 184]`.
- `harness smoke` on the example (plain urls, `MIA_HARNESS_ALLOWED_HOSTS=raw.githubusercontent.com` alone): ok,
  shapes (200, 150, 150), (640, 150, 150), (184, 242, 242) and (80, 236, 236) for the raws and their labels,
  131,664 bytes with an empty cache (four first images and tables). `harness crop --n 8` under the same one
  host: eight crops with their labels, no errors. The example first bound the four folders' pages; the crop
  test refused them (github.com is not one of the record's hosts), and the urls it lists now are those pages'
  `.tif` entries, 200 / 640 / 184 / 80, sorted.

Read on the real host too: a branch url (`/tree/master/`), `glob`, files of several sizes without `size` and
`canvas`, a wrong `count`, a `points` template that names no file or no folder, a folder without TIFFs, and a
label without `columns` and `origin`. Not exercised: tiled, big-endian or float files (the code for them is that
of `tiff-grey-hf-repo-csv-points-i1130`, which was), and a page that GitHub cuts short.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
