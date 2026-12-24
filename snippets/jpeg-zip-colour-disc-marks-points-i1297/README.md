# jpeg-zip-colour-disc-marks-points-i1297

Reads **point marks that were painted on copies of colour pictures** as a points label. Each file it is given
is a colour JPEG that is a picture saved again with a **filled disc of pure red, green or blue** painted over
every object it marks; the same picture without the paint is another member of the same zip. One marked picture
per z plane; **each disc gives one pixel, its centre**, and every other pixel is 0.

It is a label reader only. The pictures are read by a picture reader (`jpeg-zip-glob` in the example), and this
snippet orders its planes the way that reader does.

## Why it gives points and not masks

It was asked for as a reader of contours to close and fill. The files it was written for hold none:
`GroundTruth.jpg` of the Herlev Pap smear deposit is `Original.jpg` with a disc 24 to 28 pixels across stamped
on each nucleus, 514 discs in 200 pictures, all of that one size whatever the nucleus under them (a disc covers
a small dense nucleus and sits inside a large one). A disc says where a nucleus is, not which pixels it covers,
so the label is the disc's centre: a points table kept as paint. Filling the paint would give 514 equal discs
and call them nuclei.

So this snippet closes and fills nothing. Paint that is not one round filled disc raises (below), and a
deposit that does draw outlines needs another reader.

## What it reads

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  nested in another; an outer member glob is expanded with `io.expand`. Several URLs are concatenated in
  binding order. The patterns for the files are params, not a second `::` part, as in `jpeg-zip-glob`.
- **Files.** Baseline or progressive 8-bit JPEGs of three components, as `imagecodecs.jpeg_decode` returns
  them, the marked picture and its picture of one size. All planes have the size of the first marked picture.
- **Finding the paint.** Both files of a plane are decoded. A pixel is *changed* where some sample differs
  from the picture's by 40 or more of 255. The changed pixels fall into 8-connected patches, and a patch is a
  mark when it holds *paint*: changed pixels whose largest sample exceeds both others by 100 or more. The
  largest sample names the colour. The comparison is what tells paint from stain: a Pap stain is blue and pink
  itself (up to 61 and 78 on that measure in the 200 pictures, where the discs' paint has 136 to 248), and what
  the picture already holds is never a mark. JPEG blurs the rim of a disc (15% of the changed pixels of the example
  are rim, not paint), so the patch, rim included, is the disc.
- **The point.** The centroid of the patch, rounded to the nearest pixel: `(row, column) = (floor(mean row +
  0.5), floor(mean column + 0.5))`.
- **Values.** `values: number` gives the pixel the mark's 1-based number in its plane, the marks taken in the
  order of the row, then the column of their centres (`uint16`; an instance label, one id per marked object).
  `values: colour` gives it the 1-based position of the mark's colour in `colours` (`uint8`; a class label
  whose ids the list fixes for every plane). 0 is "no point here", not background. A plane without a mark is
  all 0 and is not an error.
- **Axes.** `zyx` for several marked pictures, `yx` for one (what `jpeg-zip-glob` gives the pictures, less its
  `c`). z is a stack of independent pictures in member name order, not depth.
- **Access.** `plane`: two JPEGs are decoded whole whatever the region; the last plane is kept, so the crops
  of one plane cost one comparison. The zip is read by range where `io.open` can (its directory at open, the two
  members when `read` asks); a deflated inner zip is staged whole with `io.fetch`.
- **Open** reads each zip's directory and the first marked picture's bytes, of which it parses the frame
  header. It decodes nothing, unless `colours` is missing (below).
- **Voxel size.** `None`: a JPEG's JFIF density is a print size.

## Params and how each is chosen

No param needs `harness describe`: the snippet's own errors list what the zip and the files offer. All four are
needed; none is marked required, so that the error can name the choices.

- **`glob`**: the `fnmatch` pattern of the marked pictures' member names (`*` also crosses `/`), e.g.
  `HERLEV BRYEL 2/*/*/GroundTruth.jpg`. Without it, or when it matches nothing, open fails with the zip's
  `.jpg`/`.jpeg` members by **kind of name**, the member name with each run of digits written `#`, how many
  each kind has and one name of each:

  ```
  'HERLEV BRYEL #/inter/inter#/GP.jpg' 50 (e.g. 'HERLEV BRYEL 2/inter/inter1/GP.jpg'); 'HERLEV BRYEL
  #/inter/inter#/GroundTruth.jpg' 50 (e.g. ...); ...; 'HERLEV BRYEL #/inter/inter#/Original.jpg' 50 (e.g. ...)
  ```

  (up to 60 rows). The kinds are there because a zip may keep a numbered folder per picture, as here, and tell
  the marked pictures from the others by the file name alone.
- **`images`**: the pattern of the same pictures without the marks, which is the `glob` the raw array is bound
  with. Chosen from the same error. Open checks from the zip's directory that plane k of the marked pictures
  belongs to plane k of the pictures: both lists are sorted by full member name, the order `jpeg-zip-glob` gives
  its planes, and a name's **pairing part** is what is left when its pattern's fixed start and end (the text
  before the first wildcard and after the last) are taken off: `inter/inter10` of both
  `HERLEV BRYEL 2/inter/inter10/GroundTruth.jpg` and `.../Original.jpg`. The two lists of pairing parts must be
  equal plane by plane; otherwise open raises with the files that have no partner, or the first plane where the
  orders part.
- **`colours`**: the colours of the marks, a list out of `red`, `green`, `blue`, e.g. `[blue, red]`. Without
  it open raises with what the files hold:

  ```
  Looked at all 200 planes: red: 257 marks in 88 planes; blue: 257 marks in 150 planes
  ```

  That error is the one place where open decodes files: every plane up to 256, evenly spaced beyond (it says
  how many), 17.5 MB here. List every colour the marks have: a mark of a colour the list lacks raises at `read`,
  naming it. With `values: colour` the order of the list is the order of the ids. What a colour means is not in
  the files; the binding's reason says where it is taken from.
- **`values`**: `number` or `colour` (above). Without it the error states the two.

## What raises instead of being guessed

All at `read`, for the plane it is asked for, with the file, the rows and columns of the patch and its size:

- **Paint that is not one whole filled disc**: an outline or a line (it fills far less of its box than a
  disc), two discs that touch or overlap, a filled region that is not round, a disc the picture's edge cuts. The
  test is on the patch's box: at least 5 pixels each way, the shorter side at least 0.8 of the longer, and the
  patch 0.8 to 1.15 of the ellipse the box holds (the 514 discs of the example: sides 0.89 to 1.0, fill 0.89
  to 1.08).
- **Marks of different sizes in one plane**: a disc more than 25% off the plane's median diameter. Point marks
  are one stamp; round painted regions of different sizes are masks of round objects.
- **A mark whose colour `colours` lacks**, and **a patch holding paint of two colours** (marks that touch).
- **A changed patch of 40 pixels or more with no red, green or blue paint** (marks in yellow, white or black),
  with its mean colour. Smaller ones are what saving the picture again leaves and are skipped (the example has
  29, of 1 to 4 pixels).
- **A marked picture that is not its picture**: more than 10% of the pixels changed (the example: at most 1.6%).
- A grey JPEG, one of two or four components or not 8-bit, a member that is not a JPEG (the error shows its
  first bytes), a file whose size differs from the first marked picture's, a url with two `::`, the same zip
  named twice, patterns that match the same members.

## Known limits

- A point is the centre of the paint, to the nearest pixel, not the place the annotator clicked, which the file
  does not keep. In the example every centre is paint of its mark's colour and every pixel within 9 pixels of
  it is changed.
- Marks are discs. Crosses, squares, arrows and rings are refused, not read. A roundish filled mask of a single
  object in a plane passes the tests and would be read as one point: the size rule needs two marks to compare.
- Only red, green and blue paint is told, by its largest sample. A mark painted in a colour the picture also
  has at that strength under it changes too little to be found.
- The thresholds (40, 100, the 40-pixel speck, the shape bounds) are constants measured on one deposit, whose
  marked pictures are JPEGs of quality high enough to leave the pictures within a few grey levels (median
  difference 1 to 2 of 255). A marked picture saved much more coarsely may raise as "not its picture".
- Shapes, sizes and colours are checked at `read`, plane by plane; open sees names and one header.
- Components are followed in plain Python over the changed pixels, which is quick while they are the marks (a
  few thousand pixels) and is what the 10% limit bounds.
- `images` compares names in one zip. Pictures in another zip are not read.
- Paint of green was tested on files made for the test, not on a dataset's.

## Example

`examples/zenodo-20149726-herlev-pap-smear-nuclei.yaml`: one 66 MB zip at zenodo.org with 200 folders
`HERLEV BRYEL 2/<class>/<class><n>/`, each holding `Original.jpg` (a 568 x 768 RGB Pap smear field;
`jpeg-zip-glob`, `zcyx` (200, 3, 568, 768)) and `GroundTruth.jpg`, the same field with a disc on each marked
nucleus. Bound twice through this snippet, `zyx` (200, 568, 768): the nuclei as numbered points (`values:
number`, 1 to 13 a plane, 514 in all) and their colour (`values: colour` with `colours: [blue, red]`: 1 blue,
257 marks, 2 red, 257 marks). Blue is the only colour in 112 of the 113 pictures of the three normal classes
(`inter`, `para`, `super`) and every one of the 87 pictures of the three dysplastic classes (`let`, `mod`,
`svar`) holds red, so red is read as an abnormal nucleus and blue as a normal one; the deposit does not say so
in words. The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't
name the commit that adds it); a binding written by the worker names a commit that contains the snippet.
