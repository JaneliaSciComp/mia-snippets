# png-colour-class-ids-not-a-copy-i1751

Reads colour-coded mask PNGs, 8-bit RGB or RGB with alpha files in which each class is painted in one colour,
and presents them as one `uint8` array of **class ids**: one integer `yx` plane per file, one file per z plane,
or no z axis for a single file. The id of a pixel is the position of its colour in the binding's `colours`
table.

It is `png-rgba-colour-class-ids-i541` with one addition, and supersedes it: it can refuse **a mask that is a
copy of another image's mask**. A dataset that keeps one mask per image under a repeated name
(`<image folder>/Cell-level Label.png`) can hold the same file in several folders. The copy opens, has the
right size and holds the table's colours, so nothing fails; its crops show contours that follow nothing in the
raw. With `siblings` the snippet compares each file it reads with the dataset's other masks and raises on a
copy. Without `siblings` and `copies` it reads exactly what `png-rgba-colour-class-ids-i541` reads, with the
same ids.

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`; `*` also crosses `/`). A glob is expanded with `io.expand` and sorted by name as strings;
  several URLs are concatenated in binding order, and a file named twice raises. A zip glob that matches
  nothing raises with the zip's folders and their file counts. A label array bound with a glob over one folder
  pairs plane for plane with a raw array bound over a sibling folder when the two sorted name lists pair. The
  snippet cannot check that across arrays, so the binding's `reasons` must say why the names pair.
- **Files.** PNG colour type 2 (RGB) or 6 (RGB with alpha) at bit depth 8, interlaced or not; the files of one
  array may be of both kinds, each read by its own header. Anything else raises at `open_array` (first file) or
  `read` (the others), and the error names the readers for palette and grey masks. Every file of one array must
  have the first file's height and width; one that differs raises at `read`.
- **Alpha.** A fourth sample is never part of a colour and never an id. It is left out when it is 255 on every
  pixel of its file. A file with a pixel that is not opaque raises at `read`, with the number of such pixels,
  their alpha range and the colours stored under them. An RGB file that names a transparent colour in a `tRNS`
  chunk reads only when no pixel has that colour.
- **Axes.** `zyx`, or `yx` with one file. **dtype** `uint8` always. **Voxel size:** `None`.
- **Values.** `uint8` ids `0 .. len(colours) - 1`. What each id means is the binding author's to state in
  `reasons`: the snippet knows colours, not class names.
- **Access.** `plane`: one file is one z plane, and any region of it costs the whole file. `open_array` reads
  the first file's header only (a deflated member is staged whole for it) and no pixels; `read` fetches and
  decodes the file it needs and keeps the last file's ids. A stored member or a Range-capable plain URL is read
  through `io.open`; a deflated member raises `NeedsFetch` and is staged whole with `io.fetch`.
- **Memory.** A file is decoded whole (3 or 4 bytes per pixel) and mapped through a 2^24-entry lookup table
  (32 MB) in strips of about 4 million pixels; the ids kept are 1 byte per pixel.

## Params, and how each is chosen

Nothing but the snippet's own errors is needed to choose them; `harness describe` is not.

### `colours`

The colour table: a list of `[r, g, b]` colours, integers 0..255, at most 256, none twice. A colour has three
samples also where the files have four. A pixel of `colours[k]` is read as id `k`. The first colour is id 0,
which the harness treats as unlabelled. The table is the binding's and not collected from each file, so a colour
has the same id in every array bound with the same table.

1. **Bind without `colours`.** `open_array` then decodes the first file and raises with every colour it holds
   and its pixel count, the most frequent first.
2. **Order them.** Which colour is the background and which class each other colour is comes from the dataset's
   documentation, or, where it has none, from what the pixels show; say in `reasons` which.
3. **Read, and append what is missing.** A pixel whose colour the table does not list raises at `read`, naming
   each such colour with its pixel count (a file with more than 16 is reported as not being a mask). Nothing is
   mapped to a nearest colour.

### `siblings`

A list of urls or glob urls: the other masks of the dataset that this array's files must not be copies of. The
natural value is one glob over every mask of the same container, e.g.
`<zip url>::LUSC_ROI_*/Cell-level Label.png`; the array's own files among the matches are left out, so every
entry of a zip can carry the same glob. Set it where the dataset stores one mask per image under a repeated
name. When a file of the array is first read, its bytes are compared (SHA-256) with each sibling's, and a file
that is the same as a sibling raises:

```
<zip>::LUSC_ROI_12/Cell-level Label.png is byte for byte the same file (530375 bytes) as 2 of its 13 siblings:
<zip>::LUSC_ROI_11/Cell-level Label.png, <zip>::LUSC_ROI_13/Cell-level Label.png. One mask stored under several
names is the annotation of at most one of the images it lies beside. ...
```

The error is the same for the original and for its copies: the files do not say which image the mask was drawn
on. The binding's author finds out by looking at the mask over each of the images named (the classes of the
mask against the picture: nuclei, background), binds that one, and leaves the others without an entry.

### `copies`

A list of urls, each one file among the siblings (no globs): the files the error above named, declared as copies
of this array's file. Set it only on the entry of the image the mask belongs to, with the evidence in `reasons`;
the copies get no entry of their own. A declared copy does not raise. A url that is not among the siblings
raises at `open_array`, listing them; a declared copy whose bytes turn out to differ raises at `read`, once
every file of the array has been compared, so the declaration cannot outlive a corrected dataset. `copies`
without `siblings` raises.

## Known limits

- **A copy is found only by its bytes.** A mask saved again (other compression, other metadata) or drawn on
  the wrong image is not the same file and is read. The check answers "is this file stored twice", not "does
  this mask fit its image": the second needs eyes or the crop judge.
- **It costs the siblings.** Each sibling is fetched whole once per job (`io.fetch` for a deflated member), at
  the array's first read. With one glob over a zip of 14 masks of 0.5 MB that is 7 MB per zip. Do not point
  `siblings` at thousands of files.
- **Only siblings are compared.** Two planes of one array (several files in `urls`) are not compared with each
  other, and a copy in a container that `siblings` does not name is not seen.
- 8-bit RGB and RGB with alpha only. A palette PNG's ids are its stored indices (`png-palette-index-glob`); a
  grey mask's are its values (`png-zip-grey-glob-krokicki-92`).
- A file with any pixel that is not opaque is not read. Exact colours only: anti-aliased or JPEG-blurred class
  borders raise. One colour per id, at most 256 colours.
- The table has to be complete for every file bound, and a missing colour, a copy, a pixel that is not opaque
  or a file of another size is found only when the file that holds it is read.
- One file gives `yx`, also when a glob matched it. Each file is read and decoded whole. No pyramid levels.

## Example

`examples/figshare-30188080-hmi-lusc-hyperspectral-he.yaml`: HMI-LUSC (figshare 30188080), 62 hyperspectral
ROIs of H&E lung sections in ten zips, each ROI folder with an ENVI cube (`Raw`, 61 bands, 2064 x 3088), a
tumour-region mask `Label.png` and a 4-colour `Cell-level Label.png`. The cubes are read by
`envi-cubes-labelme-xml-polygons-krokicki-125`, the tumour masks by `png-image` and `png-palette-glob`, and the
cell-level masks by this snippet.

What was found, on all 62 ROIs (every `rgb.png`, `Label.png` and `Cell-level Label.png` downloaded, and band 14,
520 nm, of every cube):

- `Cell-level Label.png` of **P3 `LUSC_ROI_11`, `LUSC_ROI_12` and `LUSC_ROI_13` is one file stored three times**
  (530,375 bytes, SHA-256 `db6cf05b3d8aeda3...`). Over ROI 11 its green and red classes lie on the nuclei and
  its blue class on the empty lumina; over ROI 12 and ROI 13 they follow nothing (correlation of the red and
  green pixels with the dark pixels of `rgb.png`: 0.45 for ROI 11, 0.05 and 0.15 for ROI 12 and 13; 0.20 to 0.61
  for the other 59 ROIs). The crops a reviewer rejected, with contours across stroma that match no nucleus, are
  what this copy gives. The binding keeps ROI 11's mask with `copies` naming the other two and has no cell-level
  entry for ROI 12 and ROI 13, whose cubes and tumour masks stay bound. No other mask, tumour mask, `rgb.png`
  or cube (by zip CRC) repeats anywhere in the ten zips.
- Every cube is on the grid of its `rgb.png`, unflipped (band 14 against the green sample: 0.25 to 0.94 as
  stored, and lower for each of the three flips in every ROI), and every mask has the cube's 2064 x 3088.
- The 60 masks bound hold exactly four colours. Black `[0, 0, 0]` (64% of the pixels) is tissue without a class,
  id 0; blue (21%) the bright empty background, id 1; red (5%) and green (9%) lie on nuclei, green inside the
  tumour region of `Label.png` (99.96% of its pixels) and red outside it (0.00% inside): ids 2 and 3. Neither
  the files nor the figshare description name the classes; the binding's `reasons` say that this reading is
  from the pixels.

Every one of the 60 arrays was read whole through the snippet from figshare and equals its file decoded on its
own and mapped through the table. Bound with `siblings`, ROI 12, ROI 13 and ROI 11 without `copies` each raise
the error quoted above; `harness smoke` on the binding passes.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
