# txt-points-planes-i398

Reads **headerless point tables in text files, one file per image**, as a points label on the grid of the
images: one file is one z plane. Written for the `lmk_centers_NN.txt` cell centres of Zenodo 344888 (HeLa cells
in phase contrast), which lie at plain URLs beside the masks and annotate images that are members of a tar.gz
on another host:

```
59 174          one point per line: two whole numbers separated by spaces or tabs
62 134          no header line, no image size, no word on which number is x or what they count from
77 170
```

The label is a points table, not a mask: it says where each cell's centre is, not which pixels the cell covers.
`tiff-pages-glob-txt-points` reads such lines only when they are comma-separated, the text is a member of the
image's zip and its name is made from the image's; `jpeg-zip-glob-centroid-txt-points-i466` wants tabs and the
table in the image's zip folder. This snippet takes the tables alone and does not open the images.

## What it reads

- **URLs.** One per table, each a plain URL or a zip member `<zip url>::<member>`; a glob (`<zip url>::<glob>`,
  `<dir url>/::<glob>`) stands for its matches in name order. The planes are the urls in the binding's order
  (globs expanded in place), so list them in the order of the raw's images. A url named twice raises.
- **Table.** UTF-8 text (a byte order mark is skipped), LF or CRLF lines. Every line that is not blank is one
  point: two whole numbers separated by spaces or tabs, with nothing else on the line. A header line, a comma
  or semicolon, a third column or a fractional number raises with the line and its number. Blank lines are
  skipped. A file without points is an image without points. At most 4 MiB and 65,535 points per file.
- **Array.** `zyx` `uint16`, shape `params.shape`; z is the image, a stack of independent images and not
  depth. With `shape: [height, width]` and one url it is `yx`, for a raw that has no z.
- **Placement.** With `columns: xy` a line `a b` is the pixel in column `a - origin` and row `b - origin`; with
  `yx` it is row `a - origin` and column `b - origin`. Rows count down from the top row, columns right from the
  left one, as the images are stored.
- **Values.** The pixel of a point holds the point's 1-based number among its file's points (its line number
  when the file has no blank lines); every other pixel is 0. Numbers start again in every plane. 0 is "no point
  here", not background. Of several points in one pixel the first is kept.
- **Access** is `plane`. `open_array` makes no request (but lists a glob's container): it checks the params
  and the number of urls. A table is read whole, once, when a region of its plane is first asked for, by
  `io.open`, or `io.fetch` for a deflated zip member; `read` then places only the points inside the region.
- **Voxel size** is `None`: the tables state none.

## Choosing the params

The files hold two numbers per point and nothing about them, so all three params are required and each needs a
reason in the binding. They are declared optional in `snippet.yaml` only so that the snippet's own error can
answer instead of the loader's: with one missing or wrong, `open_array` raises naming each, and says what the
first file holds, e.g. `The first of the 11 files, lmk_centers_01.txt, has 108 points and starts with the lines
'59 174', '62 134', '77 170'. The file's first numbers run from 59 to 283 and its second numbers from 19 to
276`. No other tool is needed.

- **`shape`**: the shape of the raw the label pairs with, without its channels: `[images, height, width]`, or
  `[height, width]` for one table and a raw without z. Take it from the raw: the record's shape, or the shape
  `harness smoke` reports for the raw. The number of images must be the number of urls (the error gives both).
  The harness checks the label's shape against the raw's, so a wrong height or width fails there.
- **`columns`**: `xy` or `yx`. Take it from the documentation of the program that wrote the files; without one,
  lay the points over the images or their masks both ways.
- **`origin`**: `0` when the numbers are pixel indices from 0, `1` when the first row and column are 1 (MATLAB).
  A 0 anywhere in the files means 0, a number equal to the height or width means 1; otherwise the program
  that wrote them decides.

A point that is not on the grid raises when its plane is read, with the number of such points, the first one's
line, the file's range of each number, and which of the four choices of `columns` and `origin` put every point
of the file on the grid: `Every point of this file is on the grid with columns 'yx' with origin 0, or columns
'yx' with origin 1`, or that none does (then `shape` is not the image's, or the points belong to another image).

## Known limits

- **A wrong `columns` or `origin` is silent where the points still fit.** On square images, with points away
  from the border, all four choices fit: `origin` then moves every point by one pixel and `columns` mirrors
  them across the diagonal, and nothing in the files or in this snippet can tell. The binding's reasons carry
  the evidence.
- **Tables are checked when their plane is read, not at open.** `harness smoke` reads plane 0 only, so a
  malformed line or a point off the grid in a later file is met by `crop` or `stage`. Reading every table at
  open would be one request per file before anything is known to be needed.
- Whole numbers only. A table of fractional positions (centroids) raises: which pixel `12.5` is in depends on
  where the writer put the centre of a pixel, which is one more thing these files do not say.
- One table per image and one size for all images. Tables with a header, with more columns (a class, a
  radius) or with other separators are other snippets' (see the top).
- Zip members, globs, `yx`, `origin: 0`, the `[height, width]` form and the errors were run on synthetic files
  only (through the harness's `IO` over a local range server); the example uses plain URLs, `xy` and origin 1.

## Tested on

`zenodo-344888-hela-phase-contrast-gt` (examples/): the 11 tables `lmk_centers_01.txt` .. `lmk_centers_11.txt`
(325 to 1,467 bytes, CRLF lines, 38 to 166 points, 1,073 in all) as one `zyx` `(11, 400, 400)` label beside the
binary masks `DS06_NN_gt.tif`, both paired with the raw `trainPhasecontrast/imNN.pgm` of
`CellDetect_v1.0.tar.gz`.

- **What the tables are.** Each `lmk_centers_NN.txt` is, number for number and in the same order, the `gt`
  matrix of `trainPhasecontrast/imNN.mat` in the raw's tarball (all 11 compared): the dot annotations of the
  CellDetect demo (Arteta et al., MICCAI 2012), one dot per cell. That gives the pairing (`imNN`), and with it
  CellDetect's own word on the two params the files leave open.
- **`columns: xy`.** CellDetect's `README.txt`: "a Nx2 matrix, with (:,1) being the X coordinates and (:,2) the
  Y coordinates of the annotation dots". On the data, with origin 1: as (x, y) 1,049 of the 1,073 points lie on
  the same-numbered `DS06` mask (which covers 8 to 33 % of an image), as (y, x) 507; the mean of the raw under
  the points is 67 as (x, y), the dark cell bodies, and 95 as (y, x). Drawn over `im07.pgm`, each point is in
  the middle of a cell.
- **`origin: 1`.** The numbers run from 10 to 398 on 400x400 images, so the files fit either origin, and the
  masks cannot tell one pixel apart (1,049 against 1,048 points on them). CellDetect uses the numbers as MATLAB
  subscripts, which count from 1: `encodeImage.m` marks the dots with `annot(sub2ind(size(img), jGT(:,2),
  jGT(:,1))) = 1`, and takes 1 and `size(img)` as the limits of a dot's position when it moves one.
- **Every plane was read** from the downloaded files (the snippet over a file-backed `io`): each plane equals
  the plane painted from `imNN.mat` (`plane[y - 1, x - 1] = row number`), whole and on a region; no two points
  share a pixel, so all 1,073 are in the label with the ids 1..N of their file.
- **Harness, on the real hosts.** `smoke` ok, 3,086,567 bytes (the tarball, `DS06_01_gt.tif` and
  `lmk_centers_01.txt`), no warnings. `crop --n 8` made 5 crops (the 11 images of 400x400 hold no more
  256x256 crops that overlap little enough), three placed on an annotation, of planes 4, 5, 6, 8 and 9: each
  crop's `labels/unknown-cell-points.png` equals its table placed by hand. `verify` on the issue's record
  block reports only `crop.json has no licence` for each crop: that block has no `license`. `preview` drew
  them.
- Zenodo answers this job slowly (its rate limit, which `io` waits for): `smoke` took 3.5 minutes and the
  crop run 8, nearly all of it waiting. A table is under 2 kB.
- The synthetic runs (see *Known limits*) covered: tabs and spaces, LF and CRLF, a byte order mark, blank
  lines, two points in one pixel, an empty file, regions by slice, step and single index against a
  brute-force plane, stored and deflated zip members, a glob, and each error.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
