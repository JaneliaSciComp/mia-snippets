# png-zip-glob-painted-classes-i405

Reads a set of 8-bit RGB or RGB-with-alpha PNG files that are **a grey image with sparse class annotations
painted over it in colour**, and presents it as one array of class ids: one file per z plane in the order the
urls give (`zyx`, `uint8`), or `yx` for a single file.

Such files come from annotating on an RGB copy of a grey image: the annotator puts a small mark (a seed) or a
stroke on each object in the colour of its class. The BBBC026 ground-truth overlays are of this kind. A pixel is
then either

- **grey**, its three colour samples equal (`r = g = b`): the image showing through, unlabelled, **id 0**,
  whatever its value, black `(0, 0, 0)` and white `(255, 255, 255)` included; or
- **paint**, its samples not all equal: its id is the place `classes` gives its exact colour, the first entry
  being id 1.

A painted colour that `classes` does not list raises; its class is never guessed and it is never read as
unlabelled.

This is the rule of `tiff-zip-glob-painted-classes-krokicki-239` for PNG files, with three things the PNG files
in front of it needed: an alpha sample, shades that differ from file to file, and an edge column that saving the
file changed. The other snippets for colour PNGs each assume something these files do not have:
`png-rgba-colour-class-ids-i541` wants every pixel in one of a few listed colours, and here the image under the
paint has up to 256 greys; `png-zip-grey-glob-krokicki-92` wants the three samples equal everywhere;
`png-tint-overlay-mask-glob` reads a transparent tint over a region, not opaque marks.

## Params

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`, case-sensitive; `*` also crosses `/`), e.g. `https://.../GT_images.zip::*.png`. A glob is
  expanded with `io.expand` and its matches are taken in name order, **without macOS sidecars**
  (`__MACOSX/...`, `._name`: the BBBC026 zip holds one `__MACOSX/._<name>.png` per image, which `*.png`
  matches); several URLs are concatenated in binding order. A sidecar named in full is refused as not a PNG.
  **How to choose them:** bind a glob. When it matches nothing, or a member named in full is not in the zip,
  the error lists what the zip or directory holds, per folder the number of files and the first six names.
- **`classes`** (needed): a list whose k-th entry is the painted colour `[r, g, b]` of class id k, the first
  being id 1. The colours are the exact stored samples, integers 0..255, three also for a file with alpha:
  `[[255, 0, 0], [0, 0, 255]]` reads pure red as 1 and pure blue as 2. An entry may be a list of colours that
  are one class, which is how a class painted in another shade in another file is read:
  `[[[255, 10, 10], [255, 9, 8]], [0, 0, 255]]`. A grey colour is refused, since grey is the image; so is a
  colour listed twice. A class that no pixel has is fine. **How to choose it:** bind the label without
  `classes`. `open_array` then raises and counts the colours of five planes spread through the stack, each with
  the box its pixels lie in: `plane 0 ('A03_s1.png'): (10, 255, 10) in 1997 pixels (y 8..1025, x 10..1382);
  (255, 10, 10) in 531 pixels (...); (10, 10, 255) in 18 pixels (...); grey (r = g = b, unlabelled) in 1445134
  pixels; of 1447680 pixels | plane 1 ...`. Give every colour found a class. Which class a colour is comes from
  the record or the deposit, and the binding's `reasons` say where. A plane with a painted colour that no entry
  lists raises when it is read, counting that plane's colours, so a colour the five planes missed is added
  from that error. It is declared `required: false` only so that a binding without it reaches this snippet's
  error instead of the loader's.
- **`unlabelled_edge`** (optional): a mapping from `left`, `right`, `top`, `bottom` (any of them) to the number
  of columns or rows at that side of every file that are read as id 0 whatever their colour: `{left: 1}` is the
  first column, x 0. For files whose outermost line is not grey although nothing is painted there, because
  the program that saved them dropped a sample along the edge. **How to choose it:** the two errors that count
  colours tell such a line apart: `43 colours in 1007 pixels found only in the first column (x 0), y 1..1039,
  x 0..0: (0, 12, 12), (0, 13, 13), ... (many colours along one edge line are what saving the file did to its
  edge, not paint: params.unlabelled_edge {left: 1} reads that line as id 0)`. Two or more colours that occur
  nowhere but in the first or last column or row are told this way; a wider band shows in the boxes of its
  colours. A mark painted inside the edge is lost with it, so look at the colours named before setting it: a
  class colour among them is paint.
- **`pair_urls`** (optional): the `urls` of the array this one pairs with, the label's raw, as that array's
  binding lists them. `open_array` resolves them as it resolves its own and raises unless both give files of
  the same images plane for plane: the two file names, without folders and extension, are equal, or one is a
  whole part of the other with no letter or digit next to it (`A03_s1` pairs with
  `ADSASS092408-GHAD2-D6-20x_A03_s1_w12331389C-...`, not with `..._A03_s11_...`). The error lists the names
  that pair with none on the other side and the first plane that differs. No file of the other array is
  opened. Without it the pairing rests on the binding's `reasons`, since the harness compares shapes only.
  Both arrays must take their files in the same order; note that a glob sorts by whole name, so `x_s1_w1`
  comes after `x_s11_w1` while `s1.png` comes before `s11.png`, which this check catches.

## What the array is

- **Files.** Every file must be an 8-bit PNG of colour type 2 (RGB) or 6 (RGB with alpha), interlaced or not;
  the two may be mixed in one array. The first file's header (33 bytes) is read at open and gives the array
  its shape; each other file is checked when its plane is first read, and one of another height or width
  raises there. Grey, grey-with-alpha, palette and 16-bit PNGs and files that are not PNGs are refused, naming
  the file and what it is.
- **Alpha.** An alpha sample carries no class. It is left out where it is 255 on every pixel of its file,
  which is what a program that always writes four samples leaves. A file with a pixel that is not opaque
  raises at read (also an RGB file whose `tRNS` chunk names a transparent colour): such a pixel is not the
  colour stored under it, and no param reads it.
- **Axes.** `zyx`, z being the files in the order above; `yx` for one file.
- **Values.** `uint8` class ids: 0 for grey pixels and for the unlabelled edge, `1..len(classes)` for paint.
- **Access.** `plane`: a file is one plane. A stored zip member or a plain URL on a server that honours Range
  is read through `io.open`; a deflated member, or a server without Range, raises `NeedsFetch` and is staged
  whole with `io.fetch`. `open_array` decodes no pixels (bound without `classes` it decodes up to five files
  for its error). A PNG is one deflate stream and decodes whole: a read decodes its file, classifies the whole
  plane and returns the region asked for; the plane classified last is kept, so the crops of one plane cost
  one decode. Classifying the whole plane is deliberate: a colour without a class anywhere in a plane fails
  every read of that plane, not only the crops that touch it.
- **Voxel size:** `None`, always. A `pHYs` chunk in a painted overlay is the resolution of the program that
  saved it (the example's files say 2835 and 3780 pixels per metre, which are 72 and 96 dpi), not a pixel
  size.

## Known limits

- **Paint in a grey colour is not seen.** A class painted in white, black or any grey cannot be told from the
  image by its colour, and `classes` refuses such a colour.
- **A coloured image under the paint is not read.** Every pixel that is not grey must be paint of a listed
  colour. Paint that is blended with the image (a transparent overlay), antialiased, or saved through JPEG
  gives many colours; the error then lists the twelve most frequent and sums the rest.
- **The marks are what was painted, not the objects.** A seed of 3 x 3 pixels on a nucleus labels 9 pixels of
  it; the rest of the nucleus is id 0, unlabelled, not background.
- The colours of a plane are checked when it is read, not at open: an unlisted colour in a plane no crop
  touches is not found. All planes of the example were read (below).
- `unlabelled_edge` is one setting for every file of the array, also for a file whose edge is intact.
- 255 classes at most; 8-bit only; no pyramid levels.
- Memory: one decoded file (3 or 4 bytes a pixel), its paint mask and its ids. A file too large for the job
  raises `MemoryError`.

## Example

`examples/bbbc026-hepatocyte-fibroblast-coculture.yaml`: BBBC026, Hoechst images of human hepatocytes
co-cultured with murine fibroblasts. `BBBC026_GT_images.zip` (4,606,899 bytes) holds five overlays, all
deflated members, `A03_s1.png`, `A07_s4.png`, `C09_s2.png`, `E01_s8.png`, `M19_s6.png`, each 1040 x 1392, and
one `__MACOSX/._<name>.png` sidecar of 1,204 bytes for each. `BBBC026_v1_images.zip` holds the 864 grey images.

- Raw 0 and raw 1 are read by `png-zip-grey-glob-krokicki-92`, as the match found: the five images that have
  an overlay, `zyx` (5, 1040, 1392) `uint8`, and the other 859.
- Label: the five overlays, `zyx` (5, 1040, 1392) `uint8`, pairing with raw 0; id 1 hepatocyte (red), id 2
  fibroblast (green), id 3 other cell type (blue), id 4 yellow, id 0 unlabelled.

**What the five files are, read whole apart from the snippet.** They differ from the issue's description, which
was drawn from `A03_s1.png` alone:

| file | PNG | red, id 1 | green, id 2 | blue, id 3 | yellow, id 4 | first column | grey under the paint |
|---|---|---|---|---|---|---|---|
| A03_s1 | RGB with alpha, all 255 | (255, 10, 10): 531 px, 59 marks | (10, 255, 10): 1,997 px, 220 marks | (10, 10, 255): 18 px, 2 marks | | grey | about 2.2 x the raw value |
| A07_s4 | RGB | (255, 9, 8): 594 px, 66 marks | (0, 255, 0): 1,963 px, 217 marks | (0, 0, 255): 37 px, 5 marks | | 1,007 px in 43 colours | equals the raw image |
| C09_s2 | RGB | (255, 9, 8): 1,044 px, 116 marks | (0, 255, 0): 1,359 px, 151 marks | (0, 0, 255): 36 px, 4 marks | | 1,007 px in 71 colours | an adjusted copy, differs on 92% of pixels |
| E01_s8 | RGB | (255, 0, 0): 234 px, 26 marks | (0, 255, 0): 1,872 px, 207 marks | | (255, 255, 0): 48 px, 4 marks | 1,007 px in 52 colours | an adjusted copy, differs on 92% of pixels |
| M19_s6 | RGB | (255, 9, 8): 1,080 px, 120 marks | (0, 255, 0): 1,689 px, 185 marks | (0, 0, 255): 9 px, 1 mark | | 1,007 px in 77 colours | equals the raw image |

- **The marks** are squares of 3 x 3 pixels in one exact colour (counted above as connected groups: a few
  touch and make a group of 10 to 18 pixels; one blue mark of A07_s4 is a single pixel). No mark has two colours and no pixel is a blend, so `classes` lists exact
  colours: three reds, two greens, two blues, one yellow.
- **The first column** of the four RGB files has its red sample set to 0 on every row but each 32nd (1,007 of
  1,040 rows), leaving `(0, v, v)`; in A07_s4 and M19_s6 `v` is the raw image's value there. No class colour
  occurs in the column. `unlabelled_edge: {left: 1}` reads it as id 0; without it the four files raise.
- **Yellow is not explained by the record.** The record names red (hepatocyte), green (fibroblast) and blue
  (other cell type). E01_s8 is the only file with yellow and the only one without blue; its four yellow marks
  lie on bright, compact nuclei (the raw median under them is 111.5, as under the blue marks of the other
  files, 111 to 139.5, against 34 to 59 under red and 51 to 61 under green). That it means what blue means
  elsewhere is a guess this binding does not make: yellow is id 4, a class of its own, and the binding's
  `reasons` say that its meaning is not stated. The BBBC026 page could not be read from the job
  (`bbbc.broadinstitute.org` is not a host the job may reach). **A reviewer who knows the page should check
  this id.**
- **`pHYs`**: 3,780 pixels per metre in A03_s1, 2,835 in the other four (the record says none was reported):
  96 and 72 dpi, not a calibration.

Tested on the real files, through the loader:

- every label plane, whole and as a random 256 x 256 crop, equals ids computed apart from the snippet (one
  exact comparison per colour, column 0 set to 0), and is labelled exactly where the samples of a pixel differ
  outside column 0. Ids per plane: A03_s1 531 / 1,997 / 18; A07_s4 594 / 1,963 / 37; C09_s2 1,044 / 1,359 /
  36; E01_s8 234 / 1,872 / 0 and 48 of id 4; M19_s6 1,080 / 1,689 / 9;
- the label pairs with raw 0: the median raw value under the marks is 50 to 59 per image against an image
  median of 13 to 18, so the marks lie on nuclei of the raw image at the same plane;
- `harness smoke` on the example: `ok`, raw (5, 1040, 1392) and (859, 1040, 1392), label (5, 1040, 1392), no
  warnings, 3,525,527 bytes fetched from a clean workspace;
- `harness describe --binding`: 3 ids on each plane (1..3, on z 3 1, 2 and 4), `fraction_nonzero` 0.0015 to
  0.0019, tens to hundreds of components per id, as seeds of a few classes look;
- `harness crop --n 8` on the example with seeds 405, 1 and 2 drew every crop from raw 1, which has no label:
  the sampler weights a raw by its planes, 5 against 859, so **a test run of the example will most likely show
  no label**. The same binding without raw 1 gave eight crops of raw 0 (z 1, 2 and 3), each with its label
  holding ids 1 and 2, three also id 3 (e.g. 18, 90 and 9 pixels), and in `harness preview` the marks lie on
  the nuclei. `harness verify` reported only `crop.json has no licence` for each crop of both runs, the
  issue's record block having no licence;
- bound without `classes` (the glob `*.png`, which also leaves out the five sidecars), without
  `unlabelled_edge`, with the yellow class left out, and with a sidecar, a glob that matches nothing and a
  member that is not there, the snippet raised the errors described above: the colours of all five planes
  with the first column told apart; `1007 pixels are painted in a colour ... found only in the first column`;
  `48 pixels are painted in a colour that params.classes ... does not list: (255, 255, 0) in 48 pixels (y
  392..615, x 746..789)`; `is not a PNG file`; the zip's five files.

Not from real data, on zips and a directory index written for the purpose and served by the harness's range
server: stored and deflated members; RGB and RGB with alpha, and both in one array; one member (`yx`); members
named one by one in binding order; a plain URL with and without Range; a directory glob; black and white grey
pixels; reordered and merged `classes`; a plane without paint; an unlisted colour at read, whatever the region;
a full-colour picture; malformed, grey and repeated `classes`; a damaged first column and last row with and
without `unlabelled_edge`, and malformed or too wide ones; `pair_urls` that pair, that hold a file too many,
that differ in order (also by a glob's sort order) and that name nothing; macOS sidecars in and out of a glob;
a missing member; a file named twice; grey, 16-bit, palette, truncated and non-PNG members, an alpha that is
not opaque and a `tRNS` colour; a second file of another shape.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
