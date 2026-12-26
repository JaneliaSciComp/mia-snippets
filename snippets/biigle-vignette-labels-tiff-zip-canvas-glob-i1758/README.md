# biigle-vignette-labels-tiff-zip-canvas-glob-i1758

Reads the **two tables of a BIIGLE vignette export**, `annotations.csv` and `labels.csv`, as a label over the
**vignettes they describe**: single-plane TIFFs of differing height and width that are members of a zip, on the
canvas planes of `tiff-grey-lut-zip-canvas-glob-i493`. Plane `k` holds the class of vignette `k`
(`label: class`) or the box of its annotation (`label: box`), and 0 around it.

An export is a folder per slide image, in a zip:

| member | what it is | read by |
|---|---|---|
| `<folder>/<slide>.anId_<id>.x_<x>.y_<y>.tif` | one vignette per annotation, cut out of the slide image; sizes differ | `tiff-grey-lut-zip-canvas-glob-i493`, `zyx`, each vignette in the centre of a canvas |
| `<folder>/annotations.csv` | one row per vignette: `AnnotationID`, `VignetteFilename`, `VignetteWidth`, `VignetteHeight`, and the annotation's box in the vignette's own pixels, `VignetteAnnotationX1/Y1/X2/Y2` | this snippet, `label: box`, `zyx` `uint32`; and to find each vignette's `AnnotationID` |
| `<folder>/labels.csv` | one row per label attached to an annotation: `AnnotationID`, `LabelName`, `LabelTreeId` | this snippet, `label: class`, `zyx` `uint8` |

`csv-image-class-tiff-zip-canvas-glob-i1071` and `csv-filename-boxes-plane-files-i891` do not read these: the
tables are semicolon separated, there is a pair of them per folder, and `labels.csv` names a vignette by
annotation id, not by file name.

## What it reads

- **URLs.** The zips, exactly as the paired raw is bound (a plain `<zip url>`, `<outer zip url>::<inner zip>`,
  an outer glob expanded with `io.expand`; several zips are one set). No table is a url: the tables are found in
  the zip, in the folder of each vignette.
- **Planes.** As the raw's snippet makes them, by the same code: the members of each zip that match `glob`
  (`fnmatch`, `*` also crosses `/`), ordered by key, digit runs comparing as numbers. The key is the base name
  without its extension, or what the capture groups of `key` hold. So plane `k` of the label is plane `k` of the
  raw bound with the same urls, `glob` and `key`. The order of the tables' rows plays no part.
- **Canvas.** `[height, width]` of every plane: `canvas`, or the largest height and the largest width among the
  matched vignettes, read from every TIFF header at open, as the raw's snippet measures it. Vignette `k` of
  `h x w` lies at rows `(H - h) // 2` to `+ h` and columns `(W - w) // 2` to `+ w`.
- **A vignette's rows.** Its row in the `annotations.csv` *of its own folder* is the one whose `VignetteFilename`
  equals the member's file name without folders, extension included. That row's `AnnotationID` finds its rows
  in the folder's `labels.csv`. The export writes the id into the file name too (`...anId_8703516.x_...`): where
  a name carries `anId_<number>` and the row's `AnnotationID` is another number, the vignette is refused, naming
  both. A name without `anId_` is found by `VignetteFilename` alone.
- **`label: class`**, `uint8`. Every pixel of the vignette's rectangle is the 1-based position in `classes` of
  the vignette's `LabelName`; the fill is 0. **An annotation may have several label rows** (a taxon and
  `pleural view`; a species and, older, its genus): the vignette then gets the one of its names that **stands
  first in `classes`**. The binding's order is the precedence, and nothing else (not `LabelID`, not the row
  order) decides. A vignette without any label row is refused, naming it: none is left 0.
- **`label: box`**, `uint32`. The pixels of columns `X1..X2` and rows `Y1..Y2` of the vignette, **both ends
  included**, hold the `AnnotationID` (BIIGLE's own id of the annotation, unique in a BIIGLE instance), moved by
  the canvas offset; everything else is 0. Corners may come in either order. **The box is cut at the vignette's
  edges**: where a valve touches the border of the slide image the export states corners outside the vignette
  (`Y1 = -4`, `X2 > VignetteWidth`). The row's `VignetteWidth`/`VignetteHeight` must be the TIFF's, or the row
  is refused (the box is in the pixels of the vignette the row describes); a box wholly outside its vignette is
  refused too.
- **Tables.** Semicolon separated, a header line, text cells in double quotes (Python's `csv`), UTF-8 with or
  without a BOM, any line ends; cells lose the blanks around them, empty lines are passed over. The columns are
  found by name and each needed one must occur once: `AnnotationID`, `VignetteFilename` (and for a box the two
  sizes and four corners) in `annotations.csv`, `AnnotationID`, `LabelName` in `labels.csv`. `LabelTreeId`, if
  there, only groups the names in the `classes` error. A missing table, a missing column (a comma separated
  table is "1 column"), a ragged row, a number that is no whole number and two rows for one file each raise
  with the table, the line and what was found. Rows of vignettes the glob does not match are not used, but
  their names count among those `classes` must name.
- **When, and how much.** At open: each zip's directory, the tables of the folders the glob reaches (inflated
  whole, CRC checked), and vignette headers. Of a vignette only ImageLength and ImageWidth of its first IFD are
  read (the member is inflated up to the end of that IFD); no pixel is decoded and `tifffile` is not used.
  - *Canvas measured:* every header at open. By the raw's rule, a zip whose matched members are half of it or
    more is first taken whole (`io.fetch`), the file the raw's snippet has staged. `read` touches no file;
    `access` is `chunk`.
  - *Canvas given:* the first vignette's header at open, vignette `k`'s when plane `k` is first read. `access`
    is `plane`.
- **Voxel size.** `None`: the tables state none, and the raw's snippet states none.

The opened array also has `annotations` (the `AnnotationID` of each plane) and `classes`.

## Params

Each is chosen from this snippet's own errors; none needs `harness describe`'s format parsers.

- `glob`: the pattern the paired raw is bound with; it matches the vignettes only. Left out, or matching
  nothing, the error lists the zip: `it holds 1925 files: 'Menne_May2020_M6_Pool/Menne_May2020_M6_Slide1_EFI60x.chunk1.tif/':
  2 .csv, 473 .tif; ...`.
- `label`: `class` or `box`. Left out, the error says what each is. Bind `class` as semantic and `box` as
  instance.
- `classes` (with `label: class`): the `LabelName` values in class id order, each once, at most 255. It must
  name **every value** the `labels.csv` of the reached folders hold. Left out, or leaving one out:

  ```
  params.classes is needed with label 'class', the LabelName values in class id order (id = position, from 1;
  each once, at most 255; got None); the labels.csv of the 3 folders that params.glob reaches hold 2078 rows for
  1919 annotations, with 74 distinct LabelName values, here with their rows, most frequent first: LabelTreeId
  478: 'Achnanthidium minutissimum' (x600), 'Amphora pediculus' (x227), ...; LabelTreeId 177: 'fragmented'
  (x442), 'pleural view' (x144), 'tilted' (x9), ... 159 annotations have rows of several names (up to 2 rows):
  such a vignette gets the one of its names that stands first in params.classes, so put the names that are to
  win first (the taxa before states such as 'pleural view')
  ```

  Every name is listed (none is cut off). The order is the binding's choice and has a consequence: it is the
  precedence among an annotation's rows. A name **no row has is allowed** and keeps its id, so several zips can
  be bound with one list and the same ids.
- `key`, `canvas` (optional): those of the paired raw, if it has them. A raw with `canvas` and a label without
  can differ in shape, which `harness smoke` reports.

## Menne River diatom valves (Zenodo 5517381)

Checked on all six zips (239 MB): 20 slide folders (M2 has five, the others three; the M1 Slide1 folder lacks
the `.tif` suffix, `chunk1`/`Chunk1` varies), 13,421 vignettes, 40 tables, every member deflated.
(The record counts 13,425 vignettes and 36 tables among the same 13,461 members; the zips hold 13,421 and 40.)

- Every vignette is a single-page uint8 palette TIFF (LZW) whose colormap is the plain grey ramp. Every one has
  exactly one row in its folder's `annotations.csv`, whose `VignetteFilename`, `VignetteWidth`, `VignetteHeight`
  are the member's, and whose `AnnotationID` is the `anId_` of the name and of the TIFF's ImageDescription.
- Boxes: 13,237 rows are `10, 10, W - 11, H - 11`, a 10 pixel margin on each side when both ends are included
  (with `X2` excluded the margins would be 10 and 11), and one point annotation is `10, 10, 10, 10` in a 21 x 21
  vignette: hence both ends included. 184 rows differ, vignettes at a border of the slide image; 132 of them
  state a corner outside the vignette and are cut.
- Labels: 15,346 rows for 13,421 annotations, 176 names in two label trees: 163 taxa (`LabelTreeId` 478) and 13
  states (177: `fragmented` 4,572, `pleural view` 1,650, `tilted`, ...). 1,901 annotations have several rows,
  up to 4; 4,612 have only states.
- Canvas per zip (height x width): M1 1137x1362, M2 1468x1836, M3 624x948, M4 700x562, M5 1628x1238, M6 425x549.
  Most vignettes are near 100 x 100, so one array over all six zips (1628x1836) would be nearly all fill: bind a
  zip per raw.

The example binds M6 (1,919 vignettes) with `classes` = the 176 names of all six zips, taxa first, then states,
each group by rows in the six zips: 1,478 planes get a taxon, 441 a state (426 `fragmented`).

## Known limits

- The class label says which taxon a vignette shows, not where the valve is: every pixel of a vignette has its
  id. The box label marks the annotated valve only; another valve in the same vignette has no box there.
- One class per vignette. A second label (the state of a valve that also has a taxon) is not presented; to get
  the states instead, bind a second label whose `classes` lists them first.
- Boxes only: the export's table states a box, not the outline drawn in BIIGLE.
- The rectangle is the vignette's place only on the planes of `tiff-grey-lut-zip-canvas-glob-i493` (or a snippet
  that centres the same way); `harness smoke` compares shapes, not placing. Whether a file is one the raw reads
  is not checked here.
- Table names are the export's, `annotations.csv` and `labels.csv`, in the vignette's folder; other names or a
  table kept elsewhere raise with the folder's files. At most 255 classes; a table over 64 MiB is refused.
- A glob that also matches members that are no vignettes (the tables, a sidecar) raises: they have no row.
- Stored members, BigTIFF and big-endian TIFFs, a BOM, `key`, `canvas` and two zips were exercised on
  synthetic exports only; a zip in a zip (`<outer zip>::<inner zip>`) was not exercised.

## Example

`examples/zenodo-5517381-menne-diatom-valve-annotations.yaml`, with
`MIA_HARNESS_JOB_BYTES=5000000000 MIA_HARNESS_ALLOWED_HOSTS=zenodo.org`:

- `harness smoke`: ok; raw `[1919, 425, 549]`, labels `[1919, 425, 549]` twice; no errors; warnings `label 0:
  dtype uint8 is not the record's ['unknown']` and `label 1: dtype uint32 is not the record's ['unknown']` (the
  record did not read the labels); 23,684,286 bytes fetched (the zip, taken whole by the raw).
- `harness describe --binding`, planes z 191, 575, 959, 1343, 1727: one id in one component on each, class ids
  1, 1, 1, 164, 164 with `fraction_nonzero` 0.052 to 0.164; box ids 8704991, 10382447, 10384633, 10571273,
  10574460 with 0.033 to 0.131 (each box smaller than its vignette). `access: chunk`, `voxel_size_nm` null.
- `harness crop --n 4 --seed 1`: 4 crops, none rejected for content or for lacking a label. `harness verify`:
  one fault per crop, `crop.json has no licence` (the issue's record block carries none). `harness preview`:
  the class outline lies on the vignette's edge and the box inside it.
- **Every plane against the files**, from copies of the six zips, a zip per array as bound here: all 13,421
  planes of both labels (whole planes, and a stepped sub-region of every 97th) equal a reference built with no
  code of this snippet (the annotation id from the `anId_` of the file name, the tables with `csv.DictReader`,
  sizes with `tifffile`, whose ImageDescription also states the id); on M4 and M6 the raw's snippet, opened
  beside, has the same shape, every 16th vignette's pixels at the reference's rectangle and 0 outside it.
- On synthetic exports (the raw's snippet opened beside): both labels equal the reference on 7 regions each
  (ints, slices, steps, backward, empty, numpy ints) and raise `IndexError` outside, for deflated and stored
  members holding classic, BigTIFF, big-endian and LZW TIFFs, with and without `canvas` and a BOM; `key`, part
  of the folders and two zips open with the planes expected; and 17 refusals raise with their message (no
  `label`, no `glob`, a glob that matches nothing or matches the tables, no `classes`, a name left out, `classes`
  with `box`, a missing table, a comma separated table, an `anId_` that is not the row's id, a vignette without
  a row or without a label row, a stated size that is not the file's, a box outside its vignette, a corner that
  is no whole number, two rows for one file, a vignette larger than `canvas`).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
