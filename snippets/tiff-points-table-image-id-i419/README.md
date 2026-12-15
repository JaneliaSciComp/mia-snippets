# tiff-points-table-image-id-i419

Reads a set of **single-image TIFFs**, one file per z plane, and, as its label form, **one point table shared by
the whole set**: a `.csv` (or tab-separated text) with one point per row, which says by an id which image the
point is on and gives its x and y in that image's pixels. Written for the NIH3T3 hemocytometer set (Zenodo
24809804): 53 RGB TIFFs spread over four zips, and in a fifth zip

```
marks_A1.csv      image_id,x,y,label          S01,179,481,dead        2719 points, label is live or dead
marks_O1-O4.csv   observer,image_id,x,y       O1,S01,293,656          5829 points of four observers, no class
images.csv        image_id,file,crop_x0,crop_y0,square1_x0,...        S01,live dead_90 3_ch00_SV.tif,108,174,...
```

The id (`S01`) is not a file name: `images.csv`, the **index**, has one row per id with the file's name. The
label is a points table, not a mask: it says where each marked cell is, not which pixels it covers.

Urls are zip members (`<zip url>::<member>`), plain URLs, or globs (`<zip url>::<glob>` over a zip's members,
`<dir url>/::<glob>` over an HTTP directory index; `fnmatch` syntax, `*` also crosses `/`). Each glob stands for
its matches sorted by name; the urls are kept in binding order.

## Image form: `urls: [<TIFFs or globs>]`, no params

- **What is read.** Series 0 of each TIFF, which must be one page with axes `YX` or `YXS`. A further series
  must be smaller in y and x (a thumbnail) and is not read; anything else raises with the series the file has.
- **Array.** `zcyx` for colour files (the samples of an RGB page are `c` 0..2 = R, G, B), `zyx` for grey ones;
  z is the file, also when there is only one. Values and dtype are the file's own, nothing is rescaled.
- **One shape and dtype per array.** `open_array` reads the first file's header only. A file whose shape or
  dtype differs from the first raises when it is read, naming the file; bind such files as a second array.
- **Region reads.** Of a page stored in strips with its samples together (here: uncompressed, one row per
  strip) only the strips of the rows asked for are read and decoded. A tiled page is decoded whole.
- **Access** is `plane`: a region costs its file. A stored member or a plain file is read by range; a deflated
  member (all of this dataset's TIFFs) is staged whole with `io.fetch`, once per dataset cache.
- **Voxel size** is `None`: a plain TIFF's resolution tags are a print size (72 dpi here).

## Label form: `urls: [<the point table>]`, `params.images`

- **Planes.** The images `params.images` names, in that order. Give `images` the urls of the image array
  exactly as its binding lists them, and plane k of the label is the annotation of plane k of that array,
  whatever order the tables have their ids in. Each plane is on the grid of its own TIFF, whose height and
  width are read from that TIFF's header (no pixel is decoded); all images must have the first one's.
- **The table** is the one url: text, whose header line names the columns and says by having a tab or not
  whether the fields are separated by tabs or commas. Columns are found by name (exact, or else the one column
  that differs only in case): `id_column` (default `image_id`), `x_column` and `y_column` (default `x`, `y`).
  Other columns are not read unless a param names them. Blank lines are skipped; a row without two finite
  numbers raises with its line. Both tables are read at open (they are not pixel data), so every error below is
  raised by `open_array` and shows in `harness smoke`.
- **Which rows are whose.** With `index`, the url of a second table: each of its rows gives an id (the column
  named as `id_column`) a file name (`file_column`, default `file`), and an image is the row's whose file name
  is its own, folders aside (or, failing that, its own without the extension). Without `index` the point
  table's id column holds that file name itself. Raises, with the names concerned: an image of `params.images`
  that the index does not name; an id of the point table that the index lacks; an id with two files or a file
  with two ids; a file name that several of the images have. Rows of images that are not in `params.images`
  are passed over, so a binding may bind part of the set.
- **`where`**, `{column: value}` or `{column: [values]}`: only the rows with that value are read, e.g.
  `{observer: O1}`. A value the column does not hold raises with the column's values and their row counts.
- **`no_rows`.** An image without a row (after `where`) raises at open (`error`, the default), listing those
  images and the images that do have rows. `empty` makes its plane all 0, which is right only where an image
  without rows was looked at and has no points. Where an annotator marked a part of the images, name that part
  in `images` and bind the same urls as the label's raw.
- **Placement.** A point at `(x, y)` marks pixel `(row, column) = (floor(y), floor(x))`: x runs right and y
  down from the upper left corner, and pixel `(i, j)` covers x in `[j, j + 1)` and y in `[i, i + 1)`.
- **`offset_columns`**, two column names of the index, `[x, y]`: the numbers of the image's index row are
  subtracted from each of its points before placement, for a table measured from another origin (see below).
  Points outside their image raise at open with their count, three examples and the index's columns: such a
  table is not in the images' pixels, and nothing is clipped.
- **Values.** With `classes` (the values of `class_column`, default `label`, in the order of their ids):
  `uint8`, a point's pixel is 1 for the first class, 2 for the second, and so on; a row whose value is not
  listed raises with the column's values and counts. Without `classes`: `uint32`, the pixel is the point's
  1-based number among its plane's rows, in table order; numbers start again in every plane. Every other pixel
  is 0, which is "no point here", not background. Two points in one pixel: the later row is kept.
- **`radius`** (default 0) also marks every pixel whose centre is within that many pixels of a point's pixel (a
  disc), for a consumer that needs more than one pixel per point; a pixel in reach of several points takes the
  nearest. The tables state no size, so a disc is a drawing aid, not the cell's extent.
- **Region reads.** Only the rows asked for are drawn. A label read touches its image's header to size the
  plane, which for a deflated member stages the member; in a binding that binds the image as raw it is a cache
  hit.

## Choosing the params

None needs another tool; each wrong choice raises at open with the choices.

- `images`: the image array's `urls`.
- `index`: leave it out first. If the ids are not file names the error shows ids and file names side by side;
  the index is then the table of the dataset that has both (list the zip with `harness list`), and a table
  without the columns `image_id` and `file` raises with its columns, from which `id_column` and `file_column`
  are taken. `x_column`, `y_column` and `class_column` are chosen from the same kind of error.
- `classes`: when the table has a class column and the label should say the class. Give any value; the error
  lists the column's values. The order is the binding's choice (the record's class order).
- `where`: when the table holds more than one annotation of an image (several observers). The error for a
  value the column lacks lists its values.
- `no_rows`, `offset_columns`: only after the error that names them, and for the reason it states.
- `radius` is a rendering choice.

## Zenodo 24809804: what the files hold

- **TIFFs.** 53 files of 18,890,932 bytes, deflated members of four zips, each one page of 2048 x 3072 x 3
  uint8 RGB, uncompressed, one row per strip, 72 dpi, no description. Sorted by zip and name, `live dead_90
  3_ch00_SV.tif` (id `S01`) is plane 28 and `h2 2_Image001_ch00_SV.tif` (id `S23`) plane 0.
- **`marks_A1.csv`** is in the images' pixels as written (the zip's README: "pixels of the original image,
  origin at the top-left corner"). 2719 rows (2047 live, 672 dead) on all 53 images; per image the live and
  dead counts equal `A1_live` and `A1_dead` of `counts_per_image.csv`. Whole numbers only, none outside its
  image, all inside the two counted corner squares that `images.csv` gives. 7 pixels hold two rows (in 3 of
  them one live and one dead), so the planes have 2712 marked pixels.
- **`marks_O1-O4.csv` is not in the images' pixels**, though the README says so of all coordinates: each point
  is the image's pixel **plus that image's `crop_x0`, `crop_y0`** of `images.csv`. Hence `offset_columns:
  [crop_x0, crop_y0]` for this table and none for `marks_A1.csv`. The evidence:
  - as written, 2580 of the 5829 points are outside their 3072 x 2048 image (y up to 3016); with the crop
    origin subtracted, none is, and all 5829 are inside the two counted squares of their image, as all of
    A1's are as written;
  - 87 % of the points lie within 30 px of a mark of A1 once the crop origin is subtracted (median difference
    -1, -2 px), 4 % as written, 2 % with it added, 11 % with the square's origin subtracted;
  - the standard deviation of the grey level in the 13 x 13 window around a point, which is high on a cell
    and low on the empty chamber:

    | image | random place in the squares | A1 as written | A1 mirrored, moved 60 px or by the crop origin, x and y exchanged | observers as written | observers minus crop origin |
    |---|---|---|---|---|---|
    | S01 `live dead_90 3` | 5.2 | 28.8 | 1.9 to 13.0 | O1 9.1, O2 6.7 | O1 31.8, O2 23.5 |
    | S07 `live dead_90 1` | 4.3 | 21.6 | 3.7 to 10.7 | 1 point inside the image | O1 21.9, O2 17.8 |
    | S02 `mix_Image005` | 2.6 | 19.5 | 2.4 to 5.4 | O3 3.9, O4 4.4 | O3 21.3, O4 21.1 |

- **Observers.** O1 marked 27 images (1183 points), O2 26 (1652), O3 26 (1447), O4 27 (1547); every image was
  marked by exactly two of them. An image an observer did not mark is unannotated, so the example binding
  gives each observer a raw of its own images and a label with `where: {observer: O<n>}`, not `no_rows:
  empty`. Without `where` a plane holds the points of both of its observers, each cell about twice.
- **Unannotated area.** A1 and the observers marked only the cells inside the two counted corner squares of
  each image (about a quarter of it); cells elsewhere have no point.

## Known limits

- A point number is a mark, not a cell: O2 has 19 rows and O3 4 that repeat a pixel of the same image, and
  nothing says a cell was marked once.
- The index pairs by file name only, folders aside; images of one name in two folders cannot be told apart.
- `id_column` names the id's column in both tables; an index that calls it otherwise is not read.
- The offset is one pair of numbers per image, subtracted; no scale, flip or rotation is applied.
- Shape and dtype of an image are checked against the first file when its plane is read, not at open.
- Quoted fields are honoured in comma-separated tables only. Workbooks and tables without a header line are
  not read. The tables are parsed whole in memory at open.
- Run on synthetic files over a local range server only, not on real data: grey, tiled and compressed TIFFs,
  stored members, the form without `index`, tab-separated tables, `no_rows: empty`, `radius`, and
  `id_column`, `file_column`, `x_column`, `y_column`, `class_column`.

## Tested on

`zenodo-24809804-nih3t3-hemocytometer-trypan-blue` (examples/): raw 0 is the whole set by glob with A1's marks
as classes; raws 1 to 4 are each observer's images with that observer's marks as point numbers.

- **Images.** Planes 0 and 28 of raw 0 equal tifffile's decode of page 0 of `h2 2_Image001_ch00_SV.tif` and
  `live dead_90 3_ch00_SV.tif`, whole and on a 256 x 256 region of one sample; values 0..255.
- **A1.** Plane 0 (S23) read first: 107 pixels of 1 and one of 2, the table's 107 live rows and 1 dead row.
  Then plane 28 (S01): 12 pixels of 2 and none of 1, the table's 12 dead rows, each at `(floor(y), floor(x))`.
  Both planes equal the table drawn independently, whole and on a region.
- **O1.** Plane 15 of raw 1 is S01: 11 pixels numbered 1..11 in row order at the table's points minus (108,
  174). Without `offset_columns` the open raises (467 of O1's 1183 points outside their image); with `where`
  on raw 0 it raises with the 26 images O1 did not mark and the 27 it did.
- **Harness.** `smoke` ok on the example binding: raws (53, 3, 2048, 3072), (27, ...), (26, ...), (26, ...),
  (27, ...) and their labels without `c`; 27,706,458 bytes from an empty cache; warnings only (the record gives
  the labels no dtype). `crop --n 4` made 4 crops, two placed on an annotation and holding A1's ids 1 and 2
  at the centres of the cells in the overlay `preview` drew. `verify` reported only `crop.json has no licence`
  on each: the record block of the issue carries no licence.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
