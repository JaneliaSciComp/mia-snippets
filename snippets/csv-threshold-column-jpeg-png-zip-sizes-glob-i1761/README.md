# csv-threshold-column-jpeg-png-zip-sizes-glob-i1761

A label only. Presents **one real-valued column of a per-picture table, thresholded,** as a binary label over
JPEG or PNG pictures that are members of a zip, on the planes of `jpeg-png-zip-sizes-glob-i565` (`zyx`,
`uint8`): plane k is 1 on the pixels picture k occupies where `float(cell of column) > threshold` in the row of
picture k, and 0 everywhere else.

It is for a **multi-label table of scores**: one row per picture, a column with the picture's path and one
column of reals per class, several of them above the threshold in one row. Each column is one binary array,
and a binding lists this snippet once per column it presents, each with its own `label_key`.

It differs from `csv-binary-column-png-zip-sizes-glob-i1161` in two things, and is that snippet otherwise:

- the cells are **numbers compared with a threshold** (`0.0`, `0.3953`, `1.0`, `2.0`, `3.4807692307692313`),
  where that one reads `0` and `1` only and refuses the rest;
- a row belongs to the picture whose **member name is `prefix` + the row's cell of `path_column`**, folders
  included, where that one takes an id from a regular expression over the file name without folders.

## Params and urls

- **URLs.** The zips that hold the pictures, exactly as the paired raw is bound with them (a plain `<zip url>`,
  `<outer zip url>::<inner zip member>`, or an outer member glob), and the tables: every url whose path ends
  `.csv` or `.tsv` is a table, a plain url or a zip member (`<zip url>::<member>.csv`, the pictures' own zip
  included). At least one of each. Several zips are concatenated in url order, as the raw does it; several
  tables are read as one (each must have the two columns). Where they stand among the urls does not matter.
- **`glob`**, **`size`**, **`canvas`**, **`staged`**: the values the paired raw has. They choose, order and
  place the pictures as `jpeg-png-zip-sizes-glob-i565` does:
  - the members `glob` matches (`fnmatch`, `*` also crosses `/`), sorted by name as strings within a zip, the
    zips in url order. Without `glob`, or with one that matches nothing, open raises and lists the zip's
    folders with their files by extension;
  - **`canvas: [height, width]`**: every matched picture is a plane. A picture of `h x w` occupies rows
    `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to `+ w`; the label is the picture's value there
    and 0 on the fill around it. **Open reads the zips' directories and the tables and no picture.** `read`
    reads the header of the picture of each plane it touches whose value is 1 (a PNG's IHDR, a JPEG's frame
    header: the first bytes of the member, in the 1 MiB block the raw's read of that picture starts with),
    because where the picture lies decides which pixels are 1. A plane whose value is 0 is 0 throughout and
    costs nothing. A picture larger than the canvas raises when `read` reaches it, naming the file;
  - **`size: [height, width]`**: the array is the matched pictures of exactly that size, in name order, and a
    plane is 0 or 1 throughout. Open reads the header of every matched picture, as the raw's snippet does. With
    neither param the pictures must all have one size; where they differ, or no picture has `size`, the error
    lists every size with its number of files and the canvas that would hold them all;
  - **`staged: true`** takes each zip whole with `io.fetch`, once per job and shared with the raw.
- **`column`** is the name of the column that holds a number for each picture. A cell must be a plain decimal
  number, with an exponent or not (`0.0`, `2`, `3.4807692307692313`, `1e-3`; blanks around it dropped). Any
  other cell (empty, `nan`, `inf`, `yes`, `0,5`) is refused, naming the cells with their lines: an empty cell is
  not read as 0. **Left out, or not a column, the error lists what the table offers**: the columns whose cells
  are all numbers, each with its number of distinct values, its range, its cells above 0 and, where `threshold`
  is given, its cells above the threshold (`'cored' (120 values from 0 to 3, 204 cells > 0, 98 cells > 0.99)`);
  the text columns whose cells all differ (the paths); and the others.
- **`threshold`** is a number. A picture has the class where `float(cell) > threshold`, **strictly**: with 0.99,
  `1.0`, `2.0` and `3.48` are 1 and `0.0`, `0.3953` and `0.99` are 0. The table does not state it. It comes from
  the record, the paper or the authors' code, and the binding's reason says from where. Left out, the error
  says so and lists each numeric column's range and cells above 0.
- **`path_column`** is the name of the column that holds each picture's path; the same error lists the
  candidates (`'imagename' (e.g. 'NA4053-02_AB/NA4053-02_AB_18_18.jpg_0.jpg', ...)`).
- **`prefix`** is the text a cell of `path_column` lacks to be its picture's member name, usually the folder the
  cells are relative to, with its `/`: `tiles/validation/` for the member `tiles/validation/slide/a.jpg` and the
  cell `slide/a.jpg`; `''` where the cell is the whole member name. Paths are compared as text, whole: nothing
  is cut off a file name, so `a.jpg_0.jpg` joins as it is. **Left out, the error shows the first member names
  beside the first cells and, where a member ends on a cell, the prefix that makes one the other.** Every
  member the glob matches must start with it.
- **The join is checked whole at open.** The pictures the glob matches (all of them, before `size` chooses) and
  the rows of the tables must name each other one to one. Refused, with what the files hold:
  - a member that does not start with `prefix`;
  - a path in two rows (even where the rows agree), and one path below the prefix in two zips;
  - a picture without a row and a row without a picture: the error gives both counts and names the first
    eight of each with the row's line.

  Nothing is left out or guessed: a plane is never 0 because its row was not found.
- **Tables.** UTF-8 (a BOM accepted) with a header line, separated by commas, semicolons or tabs (the one that
  cuts the header into the most fields); `\n` or `\r\n`. Empty lines are passed over; a row with another number
  of fields than the header raises with its line.
- **Array.** `zyx`, `uint8`, values 0 and 1; `z` is there for one picture too and is the order of the member
  names, not depth. **Voxel size:** `None`. **Access:** `plane` with `canvas` (a read of any box of a plane
  whose value is 1 costs that picture's header, once), `chunk` with `size` (a read touches no file). The opened
  array also carries `members` (the picture of each plane), `values` (0 or 1 of each plane), `column` and
  `threshold`.
- **Files.** A picture is a PNG or a JPEG by its first bytes, as for the raw; only its height and width are
  read. Which pictures can be decoded is the raw's snippet's to judge.

## Choosing params

Nothing here needs `harness describe`: the snippet's own errors say what the files offer.

1. Bind the raw first (`jpeg-png-zip-sizes-glob-i565`) and copy its urls, `glob` and `size` or `canvas` (and
   `staged`) to the label. Add the table's url.
2. Run `harness smoke` without `column`: the error lists the columns. `path_column` is among the text columns
   whose cells all differ; the numeric columns are the classes and whatever else the table counts.
3. With `column` and `path_column` and without `prefix`, the error shows member names beside cells and the
   prefix that fits. A wrong prefix or column cannot give a wrong label: it gives the error that names the
   pictures without a row and the rows without a picture.
4. `threshold` and which columns are classes are **not in the table**. Take them from the record's documents or
   the authors' code and state the source in `reasons`. With a threshold given, the column list shows how many
   cells of each column lie above it, to compare with what the documents report.
5. One label array per column the record wants presented, the same urls and params but `column`.

## What the label means

- The annotation is per picture: the label says **whether** a picture has the class, not where in it. Every
  pixel of a picture has the picture's value.
- 0 is a picture at or below the threshold, or the fill around a picture on a canvas; the array cannot tell
  them apart.
- The score itself is not presented: a label array is of an integer type, and 1.0 and 3.48 are both 1.
- Several columns can be 1 on the same pixels; that is what multi-label means, and why each column is its own
  array.

## Known limits

- One column and one threshold per array, and only `>`. A rule over several columns (a class where one column
  is high and another low, an argmax) is not read.
- With `canvas`, nothing about a picture is checked at open: a picture larger than the canvas, or a file that is
  no picture, raises when `read` reaches a plane of it whose value is 1, and never for a plane whose value is 0
  (the raw raises there).
- With `size`, open reads every matched picture's header, by range one request per picture unless they lie
  within a 1 MiB block. `staged: true` costs the zip's size instead.
- The path is one column and one prefix for every picture of the array. Pictures whose rows are relative to
  different folders are bound as several arrays (one per split here).
- A table that repeats a path, or leaves a picture out, is refused whole: no param lets some planes go without
  a row or drops rows by another column's value.
- Each table is read whole into memory (at most 256 MiB). Reading a z range builds that many planes in memory.
- `size`, `staged`, a table beside the zip, semicolon and tab separators, a BOM, pictures smaller than the
  canvas and every refusal were exercised on synthetic data only (`test_snippet.py`). The example holds
  256 x 256 JPEGs and comma-separated tables in one zip, bound with `canvas`.

## Example

`examples/zenodo-1470797-plaquebox-amyloid-wsi-tiles.yaml`: plaquebox (Zenodo 1470797). `Tiles.zip` (3.27 GB)
holds `tiles/<split>/<slide>/<tile>.jpg`, 256 x 256 colour tiles, and `tiles/<split>.csv` with the columns `id`,
`imagename`, `cored`, `diffuse`, `CAA`, `negative`, `flag`, `notsure` for the splits validation, hold-out and
train. The binding has one raw per split (`jpeg-png-zip-sizes-glob-i565`, `canvas: [256, 256]`) and three labels
per split: the columns cored, diffuse and CAA at `threshold: 0.99`, `path_column: imagename`,
`prefix: tiles/<split>/`. The threshold and the three columns are the authors'
(`labels = (torch.cat([c,d,a], dim=1)>0.99)` in notebooks 2.1 and 2.2 of github.com/keiserlab/plaquebox-paper,
as the issue reports them; the notebooks were not read again here).

What was tested:

- **`harness smoke` of the example binding from zenodo.org**: ok, raws `[8630, 3, 256, 256]`,
  `[10873, 3, 256, 256]`, `[61370, 3, 256, 256]`, the nine labels `[8630, 256, 256]` x 3, `[10873, 256, 256]` x 3,
  `[61370, 256, 256]` x 3, no error, 12,435,186 bytes fetched. Nine warnings, `label N: dtype uint8 is not the
  record's ['unknown']`: the record gives the table no dtype.
- **The numbers of planes that are 1** are those the debugging round measured from the tables alone: validation
  cored 381, diffuse 7,487, CAA 126 of 8,630; hold-out cored 98, diffuse 10,480, CAA 6 of 10,873. Train, which
  that round did not read: cored 2,141, diffuse 48,123, CAA 2,227 of 61,370. `test_snippet.py` asserts the
  first two splits when it may reach zenodo.org.
- **Every plane against an independent join**: for all nine arrays, the zip's member names matching the glob,
  sorted, are the array's `members` and the files of the raw's array in the raw's order, and each plane's value
  is `float(cell) > 0.99` of the row whose `imagename` follows `tiles/<split>/` in the member name, read with
  `csv.DictReader`. The tables and the zip name each other one to one in all three splits, hold-out's
  `NA4053-02_AB/NA4053-02_AB_18_18.jpg_0.jpg` names included.
- **Where the threshold cuts**: the columns hold values on both sides close to it (validation CAA `0.962...`,
  `0.9922...`, `0.9972...`, `1.0`; hold-out cored `0.9624...`, `1.0`), so `> 0.99` is not `>= 1`: validation CAA
  has cells of 0.9922 and 0.9973 that are 1.
- **`harness crop --n 4`**, what the worker runs: 4 crops, no error, 14,577,064 bytes fetched. All four fell on
  train tiles (planes 2899, 33196, 32427, 38236) whose rows hold cored 0.0, diffuse 1.0 / 1.288 / 1.0 / 1.0 and
  CAA 0.0; the written label PNGs are 0, 1 and 0 throughout, as the rows say. `harness verify` reports one thing
  for each, `crop.json has no licence`: the record block in the issue carries no licence, which the worker's
  record does.
- **Cost**: opening the nine arrays reads the zip's directory and the three tables, about 10 MB together, once;
  a label read of a plane whose value is 1 fetched one 1 MiB block, the one the raw's read of that tile uses.
- **The errors on the real files** (hold-out): without `column`, `'cored' (120 values from 0 to 3, 204 cells >
  0, 98 cells > 0.99), 'diffuse' (7523 values from 0 to 10.4799, 10609 cells > 0, 10480 cells > 0.99), 'CAA'
  (24 values from 0 to 2, 27 cells > 0, 6 cells > 0.99), ...` and `'imagename'` as the one text column whose
  cells all differ; without `prefix`, `'tiles/hold-out/NA4053-02_AB/NA4053-02_AB_18_18.jpg_0.jpg' is the prefix
  'tiles/hold-out/' followed by the cell 'NA4053-02_AB/NA4053-02_AB_18_18.jpg_0.jpg'`; with `path_column: id`,
  `10873 pictures have no row ... 10873 rows have no picture: '14' (line 2), ...`; without `glob`, the zip's
  folders (`tiles/validation/NA_#_#_AB#-#/ (8630 .jpg in 4 folders); ... tiles/ (3 .csv)`).
- **Synthetic zips** (`test_snippet.py`, 8 tests, through the harness's loader and `IO` against a stand-in
  host, with `jpeg-png-zip-sizes-glob-i565` opened beside the label): values and order for three columns; the
  strict threshold (a cell equal to it is 0) and whole-number, zero and negative thresholds; `canvas` planes 1
  exactly where the raw's plane holds the picture and 0 on the fill, a canvas smaller than a picture; open
  with `canvas` asking for no picture and a plane of 0 asking for nothing; one size without either param,
  `size` choosing the raw's planes, the list of sizes; `staged`; a table beside the zip with a BOM, semicolons
  and `\r\n`, a `.tsv`, an empty prefix; every refusal of the join and of a cell; every missing or unfitting
  param with its list.

Not bound: the record's fourth class `negative` (not a target in the authors' code, and no rule says how its
column becomes a label) and the `.svs` slides (deflated zip members without annotation).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
