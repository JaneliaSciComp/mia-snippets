# asap-xml-polygons-binary-tiff-grid-i1369

Reads the polygons of one **ASAP annotation XML** file (the annotation format of the ASAP slide viewer) as a
**binary mask** on the full-resolution pixel grid of the **TIFF slide** they were drawn on: 1 inside any polygon
of the file, 0 elsewhere. Written for Zenodo record 17549031 (TAB annotations of 73 CAMELYON16 tumour slides):
`xml_files/{Tissue_xml/T_,Background_Tissue_xml/B_,Artefact_xml/A_}tumor_NNN.xml` in the deposit's zip, each
drawn on `CAMELYON16/images/tumor_NNN.tif`. There the file says the class (its folder and prefix), so every
polygon of a file is filled with 1 and the binding makes one binary label of each file.

It is a label reader only. The slide's pixels are read by another snippet (`tiff-pyramid-tiles` in the tested
binding); this one never decodes a pixel of the slide. `asap-xml-class-polygons-svs-i1239` reads the same XML
format as class ids by `Name`, on an Aperio SVS only, and refuses a file with groups; this snippet takes any
TIFF, ignores names and groups, and has no `classes`.

## Binding: `urls: [<slide>.tif, <annotation>.xml]`, `params: {}`

Exactly two files, in any order, as plain urls or zip members (a glob url is expanded and must leave two files in
all). Which is which is told by the first bytes (`II`/`MM` = TIFF, `<` = XML), not by the names. Nothing in the
XML names its slide: the binding pairs them (the `tumor_NNN` stem in the tested dataset). **There are no params.**

- **The slide gives the grid.** Only the tags of its first TIFF page are read: `ImageLength` and `ImageWidth`
  are the `yx` shape. The first page must be the slide's full-resolution level, which is the page a reader of
  the slide opens by default (`tiff-pyramid-tiles` with `level` 0); a first page marked as a reduced copy
  (`NewSubfileType`) is refused. TIFF and BigTIFF both; the tested slides are BigTIFF.
- **The annotation file** is

  ```xml
  <ASAP_Annotations>
    <Annotations>
      <Annotation Name="_2" Type="Polygon" PartOfGroup="_1" Color="#F4FA58">
        <Coordinates>
          <Coordinate Order="0" X="533" Y="95983" />
          ...
    </Annotations>
    <AnnotationGroups>
      <Group Name="_1" PartOfGroup="_0" Color="#64FE2E"> ...
  ```

  Every `<Annotation>` under `<Annotations>` is read, its coordinates in the order their `Order` gives.
  `Name`, `PartOfGroup`, `Color` and `<AnnotationGroups>` are not used.
- **The array** is `yx` `uint8` with values 0 and 1, access `chunk`. A file without annotations is a valid
  all-zero label (`A_tumor_057.xml` of the tested dataset).
- **Voxel size** is `None`: an ASAP file states none, and the slide's reader reports none for these files.

### How a polygon is filled

The fill is ASAP's own (`AnnotationToMask`, which the deposit's `code/tab_xml2mask.py` calls with
`label_map {_0: 1, _1: 1, _2: 1}`), as far as the deposit's three sample masks show it: the rule below gives
their every pixel (see "Tested on").

- **Coordinate frame.** `X` is the column and `Y` the row, in pixels of the slide's first page, and **an integer
  coordinate is a pixel centre**: the pixel in row `r` and column `c` is tested at the point `(c, r)`.
- **A polygon holds a pixel** when its closed outline (the last coordinate joined to the first) winds around
  that point, in either direction and any number of times (winding number not 0). Polygons of one file are their
  union: a polygon drawn inside another makes no hole.
- **A point exactly on the outline** (common here, the coordinates being whole numbers) is inside on an edge
  whose inside lies at smaller `x` and outside on one whose inside lies at larger `x`; of a horizontal edge the
  upper one (smaller `y`) is inside and the lower one outside. One exception, which the sample masks show: a
  pixel on the bounding box of its polygon is never filled, so a horizontal edge that is the polygon's top and
  its rightmost corner stay 0.
- Outlines are clipped to the grid. A polygon wholly outside it raises at open: the annotation file was then not
  drawn on this slide's full-resolution level.
- A polygon with fewer than 3 coordinates fills nothing.

### Cost

- **Open** reads the annotation file whole and the slide's header and first-page tags by range; a file that
  cannot be read by range (`NeedsFetch`: a deflated zip member, as every XML of the tested zip) is staged whole,
  which for a short member is one request of the zip. The raw array of the same slide reads the same header, and
  the harness cache holds it once. A step that makes requests is tried up to 4 times when the transport fails (a
  timeout, a 5xx answer, a zip directory that did not arrive whole: Zenodo does this now and then), and the
  plain url is read before the zip member.
- **Access `chunk`.** A read fills only the requested rows and columns (a step is honoured without filling what
  it skips), and for each polygon only the part of them inside the polygon's bounding box, in bands of at most
  about 4 million pixels. Opening the largest file of the dataset (`B_tumor_101.xml`, 13.3 MB, 253,461
  coordinates) takes 0.6 s of parsing; a 256 x 256 read on an outline takes 0.7 ms (2 ms at most), a 2048 x 2048
  read 30 ms (65 ms at most), a whole slide at a step of 32 takes 0.04 s. No whole plane (21.6 GB) is ever built
  unless one is asked for.

### Refused, with the reason

- urls that are not exactly one TIFF and one XML file; a TIFF whose first page is a reduced copy; XML that is
  not well-formed, has a DOCTYPE or entity declaration, or whose root is not `<ASAP_Annotations>`; an
  `<Annotation>` outside `<ASAP_Annotations>/<Annotations>`.
- **A file with an annotation whose `Type` is not `Polygon`**, with the counts by type and each such annotation's
  number, name, group and number of coordinates. No annotation is left out silently, so such a file has no label
  from this snippet and is left out of the binding. See "Known limits" for the 7 files of the tested dataset.
- A coordinate without finite numeric `X` and `Y`, or whose `Order` is missing, not a whole number or repeated
  within its annotation.

## Known limits

- **`Spline` annotations are not filled: 7 of the dataset's 208 files are refused.** 13 of its 2,382 annotations
  are of Type `Spline`: `A_tumor_046.xml` (1), `B_tumor_037.xml` (4), `B_tumor_038.xml` (1), `B_tumor_041.xml`
  (2), `B_tumor_042.xml` (2, the same coordinates as those of `B_tumor_041.xml`), `B_tumor_049.xml` (2) and
  `T_tumor_038.xml` (1). A spline is 16 to 139 control points up to 10,918 pixels apart, which ASAP draws as a
  smooth curve; whether its converter fills that curve or the straight-sided polygon through the control points
  is not shown by any file of the deposit (the three sample masks are of `tumor_034`, which has polygons only),
  and ASAP's source could not be read while this was written. The two readings differ by hundreds of pixels
  where control points lie thousands apart. A reader that fills them supersedes this one; until then
  these 7 files get no label, and their 201 siblings are read.
- `Dot`, `PointSet`, `Rectangle` and measurement annotations are refused likewise; the dataset has none.
- The on-outline rule and the bounding-box exception are fitted to three masks whose coordinates are whole
  numbers. For fractional coordinates the same rule is applied (a pixel centre strictly inside the bounding
  box); no file checks it.
- The class is not in the label: every polygon is 1 whatever its `Name` and `PartOfGroup` (the dataset's files
  use `_0`, `_1` and `_2` for both without a pattern that follows the class). A dataset whose groups are its
  classes needs another reader.
- The label is as coarse as the annotation: hand-drawn regions of tissue, with a coordinate every pixel in some
  files and every few hundred pixels in others.
- `harness describe` is not needed: there is no param to choose.

## Tested on

`zenodo-17549031-camelyon16-tab-context-annotations` (examples/): slides `tumor_034.tif` and `tumor_002.tif`
(BigTIFF, first page 221184 x 97792 and 219648 x 97792) with `T_`, `B_` and
`A_tumor_034.xml` and `T_` and `B_tumor_002.xml` (the zip has no `A_tumor_002.xml`).

**Against the deposit's sample masks, every pixel.** `sample_masks/*/{T,B,A}_tumor_034_mask.tif` are the
deposit's own ASAP rasters of the three `tumor_034` files (221184 x 97792 uint8, values 0 and 1, 512-pixel LZW
tiles). Each was compared at full resolution, tile by tile over the whole plane, with the same region read
through this snippet's parser and fill:

| file | polygons | pixels of 1 in the mask | in the snippet's label | pixels that differ |
|---|---|---|---|---|
| `T_tumor_034.xml` | 10 | 1,126,342,630 | 1,126,342,630 | 0 |
| `B_tumor_034.xml` | 11 | 287,527,578 | 287,527,578 | 0 |
| `A_tumor_034.xml` | 2 | 1,722,562 | 1,722,562 | 0 |

What the masks decide: with an integer coordinate read as a pixel corner instead of a centre, about 4,500,
111,000 and 177,000 pixels differ (A, B, T); with the outline one pixel further along x or y, about 4,300 to
282,000; with X and Y exchanged nothing fits. With the centre frame and a point on an edge counted the other way round 379 pixels of
the A mask differ, and without the bounding-box exception 2 (A), 4,409 (B) and 4,336 (T), all of them on a top
horizontal edge or a rightmost corner.

**Against the slides.** Each slide's own page 6 (the slide at 1/64) was read through `tiff-pyramid-tiles` and
compared with the label read at every 64th row and column. Of the pixels of the `T_` (tissue) label, 81.2%
(`tumor_034`) and 85.5% (`tumor_002`) are stained tissue (neither glass nor unscanned black), against 0.9% and
1.0% of the pixels outside it; with the label mirrored in x, in y or in both, 8.3%, 29.7% and 0.0% (`tumor_034`)
and 12.2%, 20.2% and 28.8% (`tumor_002`). So the frame is the first page's, without mirror or transpose. (The
`B_` label marks pale background tissue, fat for the most part, which this test does not tell from glass.)

**The dataset's other annotation files.** All 208 XML files of the zip were read through the snippet's parser:
root `<ASAP_Annotations>` in each, 2,382 annotations (2,369 `Polygon`, 13 `Spline`), `PartOfGroup` `_0` (653),
`_1` (428) or `_2` (1,301), 6,704,220 coordinates, every `X` and `Y` a whole number and none negative, `Order`
`0..n-1` in file order, at least 3 coordinates per annotation and 65,986 at most. 201 files open (2,318
polygons; `A_tumor_057.xml` has none) and 7 are refused for their splines (above).

**The fill** was compared with an independent point-in-polygon test (the rule above, edge by edge over the whole
grid) on synthetic polygons: integer and fractional coordinates, both drawing directions, rectangles (edges
through pixel centres), a polygon inside another, an outline that crosses itself, a 3,000-coordinate outline
with sub-pixel edges, repeated coordinates and polygons over the grid's corners. Equal on every pixel for the
whole plane and for 200 random regions each (integer indexes, slices with steps 1, 2, 3, 5 and 32 and negative
steps) with bands of 7, 1,000 and 4 million pixels.

**Through the harness**: `harness smoke` on the example binding passes (raws `[3, 221184, 97792]` and
`[3, 219648, 97792]`, five labels of the raws' rows and columns, 9,836,144 bytes fetched; its two warnings are
that the record gives no dtype for a raw), and `harness crop --n 4` makes four crops with their labels.

**The whole dataset through the harness.** `harness smoke` also passes on a binding of the full extent, which is
not the example: all 73 slides as raws (`tumor_NNN.tif` for the 73 stems of the zip, through
`tiff-pyramid-tiles`) and the 201 XML files without a spline as labels, each with the slide of its stem. Every
label opens with its raw's rows and columns (the slides have 12 or more different shapes, 19 of them 221184 x
97792, some wider than high such as 100352 x 131072) and no file has a polygon wholly outside its slide. No error;
the 73 warnings are the raw dtype again. Zenodo throttled the member downloads: the run took about an hour, and
its first attempt was stopped at a 40-minute limit and resumed from the cache.
