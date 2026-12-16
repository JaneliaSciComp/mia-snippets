# png-antialiased-masks-i430

Reads mask PNGs that were **rendered with smooth edges** and presents them as one integer array: one `yx` plane
per file, one file per z plane, or no z axis for a single file.

Such a mask was drawn as filled shapes on black in a vector or image editor and exported anti-aliased: inside a
shape a pixel holds the shape's value, outside it holds 0, and a pixel on an edge holds a value in between, the
share of the pixel that the shape covers. The stored samples are therefore neither 0/1 nor ids. What is read
depends on the first file's PNG colour type:

| first file | read as | array |
| --- | --- | --- |
| grey (colour type 0) or grey with alpha (4) | **binary mask**: 1 where the grey sample is at least `threshold` of full scale, else 0 | `uint8` |
| RGB (2) or RGB with alpha (6) | **instance mask** of one flat colour per object: an id per object, 0 for the background | `uint32` |

The other snippets for these files return the stored values: `png-zip-grey-glob-krokicki-92` reads a grey mask
with its edge greys, `png-colour-coded-instances-i324` and `png-zip-colour-instance-ids-krokicki-287` read 8-bit
colour masks with exact colours only and would make every blend an object, and
`png-zip-canvas-mixed-masks-krokicki-324` thresholds grey masks but only inside a zip and on a canvas.

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`; `*` also crosses `/`). A glob is expanded with `io.expand` and sorted by name; several URLs are
  concatenated in binding order, and a file named twice raises. A URL needs no file extension: a file is known
  by its first bytes. A label bound over several files pairs plane for plane with a raw bound over as many
  files in the same order. The snippet cannot check that across arrays, so the binding's `reasons` must say why
  the files pair.
- **Files.** PNG colour type 0, 4, 2 or 6 at bit depth 8 or 16. Anything else (a palette PNG, a grey PNG of 1, 2
  or 4 bits) raises at `open_array` for the first file and at `read` for the others, naming the colour type and
  bit depth found. Every file of one array must have the first file's height and width and be of its kind (grey
  or colour; bit depths and alpha may differ); one that is not raises at `read` and says what it is. An alpha
  sample must be fully opaque (255 or 65535 on every pixel) and is left out; a file where it is not raises at
  `read` and the error lists the alpha values with their pixel counts.
- **Binary mask (grey files).** A pixel is 1 where its sample is at least `threshold` x full scale, i.e. at
  least 128 of 255 or 32768 of 65535 with the default, and 0 elsewhere. That is the pixel of which the shape
  covers at least half.
- **Instance mask (colour files).** Every object is filled with one flat colour on black. A pixel on an edge is
  a blend of its object's colour and black, a colour that occurs nowhere else, and it must not become an object:
  1. *Flat colours.* A pixel that is not black and equals all eight of its neighbours lies inside a flat region,
     and its colour is a flat colour. An edge pixel changes from one pixel to the next and is never such a
     pixel. No colour table is needed and the number of colours does not matter.
  2. *Edges.* From the flat pixels the regions grow one ring at a time across pixel edges. For a pixel beside
     a region, the share `s` of the region's flat colour in it is the least-squares fit of
     `pixel = s x colour` (the rest being black): at an edge to the background this is the part of the pixel
     that the object covers. A colour whose share is at least `threshold` can take the pixel. Where two
     neighbours' colours can (a seam of two objects that touch), the pixel joins the one that leaves the smaller
     remainder, the one it is more like. A pixel that no neighbour takes is background, as are the faint
     non-black pixels that resampling leaves around a shape.
  3. *Ids.* Every region of one flat colour whose pixels connect across edges gets an id, from 1 without gaps,
     in the order of the regions' first pixels (top row first, left to right within a row). The id is the
     region, not the colour: two objects apart that share a colour are two ids. **Ids are per file**: every
     plane starts again at 1.

  A file with no coloured pixel is an all-zero plane. A pixel with a sample of at least `threshold` x full
  scale that lies neither in nor beside a region is not the edge of any flat colour (a line, an object too thin
  to hold a 3x3 block of its colour, a gradient, a photograph): the read raises, with the number of such pixels,
  the first eight with their colours and the number of flat colours the file has, instead of leaving them out
  silently.
- **`threshold`** (optional, the only param): a number above 0 and at most 1, default 0.5; anything else raises
  and says so. It is the share from which a pixel belongs to the object, of full scale for a grey mask and of
  the pixel for a colour mask. How to choose it: leave it out. 0.5 is where the edge of a rendered shape lies,
  and it keeps a binary mask and a colour mask rendered from the same shapes on the same pixels (see the
  example). Set another value only when the dataset says where its edges lie (for example that any touched
  pixel counts), give the binary and the colour mask of one dataset the same value, and say where it comes from
  in `reasons`. Nothing about the file has to be looked up to choose it.
- **Axes.** `zyx`, or `yx` with one file; never a `c` axis. A single mask therefore pairs with a raw that is
  `cyx` or `yx`, several with one that is `zcyx` or `zyx`. **Voxel size:** `None`; a PNG's pHYs chunk describes
  print size.
- **Access.** `plane`: one file is one z plane. A PNG is inflated from its start and an id depends on the
  regions before it, so the whole file is decoded whatever region is asked for, and `read` returns that region
  of it. `open_array` reads the first file's header only (the first 33 bytes) and no pixels; `read` fetches the
  file it needs and keeps the last file's plane, so the crops of one plane decode it once. A stored member or a
  Range-capable plain URL is read through `io.open`; a deflated member (or a server ignoring Range) raises
  `NeedsFetch` and is staged whole with `io.fetch`.
- **Cost.** In numpy. A 1200x1600 16-bit RGBA mask with 21 objects is decoded and labelled in about 0.2 s; a
  colour plane takes about 50 bytes per pixel while it is read.

## Known limits

- The background is black and the edges blend into black. A mask on another background, or one whose
  background is marked by transparency, is not read (a transparent pixel raises).
- An object must hold a pixel that equals its eight neighbours, i.e. a 3x3 block of its flat colour. A smaller
  or thinner object standing alone raises if it is bright and is left out if all its samples are under
  `threshold` x full scale (it cannot be told from resampling noise). Where such a thing touches an object, the
  pixels of it that the object's colour explains to at least `threshold` join that object.
- A flat colour used for two objects that touch gives one id; the snippet cannot see a border that the file
  does not draw. Two objects of different colours that touch are split along their seam by likeness, without a
  gap, and on a seam of two similar colours a pixel may go to either.
- Regions connect across pixel edges only. A part of an object that hangs on it by a corner after
  thresholding is an id of its own. No region is dropped or merged by size.
- A grey file is thresholded whatever it shows: a grey photograph bound as a label gives a mask of its bright
  half without an error. A colour mask stored with equal R, G and B is read as an instance mask, not a binary
  one.
- Interlaced files are whatever `imagecodecs.png_decode` makes of them and were not tested. 8-bit files, files
  without alpha, zips and globs were tested on files written for the test, not on a real dataset.
- Ids are not stable across files and not unique along z. Each file is decoded whole in memory. No pyramid
  levels.

## Example

`examples/mendeley-gtjrgwbntc-sinus-her2-singular-nuclei.yaml`: SiNuS (Mendeley Data `gtjrgwbntc`, version 3),
39 brightfield Dual-ISH image blocks of breast cancer tissue, 1200x1600, each with masks of an exclusive (`ens`)
and an inclusive (`ins`) selection of singular nuclei, exported from Adobe Illustrator (the PNGs' text chunks
say so). The record gives URLs for Image 1 only: the JPEG, `Image 1_Binary Mask_ens.png` and
`Image 1_MultiColour Mask_ens.png`, three plain S3 URLs without file extensions. Raw by
`image-tiles-glob-krokicki-344` as `cyx` (3, 1200, 1600) uint8; the two labels by this snippet as `yx`
(1200, 1600), uint8 and uint32. The other 38 images and the inclusive set have no URL on the record and were
not read: Mendeley's download links answer with a browser challenge.

What the two files hold, counted over all 1,920,000 pixels of each:

- **Binary mask**: colour type 4, bit depth 16, alpha 65535 everywhere. 3,050 distinct grey values: 0 on
  98.92% of the pixels, 65535 on 0.85%, and 4,351 pixels in between. Read: 18,447 pixels are 1 (0.96%).
- **MultiColour mask**: colour type 6, bit depth 16, alpha 65535 everywhere. 7,971 distinct colours, of which
  21 are flat colours on 623 to 1,828 pixels each, and black; the other 7,949 are blends on 9,709 pixels, 93%
  of them colours of a single pixel. Read: 21 ids of 866 to 2,199 pixels, 30,288 pixels in all (1.58%); 3,568 non-black
  pixels are background, none of them with a sample of 32768 or more.

The two readings were checked against each other, since both files were rendered from shapes on the same grid.
13 of the 21 ids lie in the binary mask. For 12 of them the pixels of the ids are exactly the pixels of the
binary mask, edge pixels included, also along the seam where ids 4 and 5 touch (six rows, split without a gap).
The thirteenth (id 1, at y 67-108, x 1292-1337) is drawn slightly larger in the binary mask: 56 of its pixels
there, all along its outline, are black or under half in the colour mask. None of the 13 has a pixel outside
the binary mask.

**The other 8 ids are not in the binary mask at all** (ids 2, 3, 6, 8, 9, 12, 13 and 18: whole nuclei, 976 to
2,199 pixels, where the binary mask is 0). This is in the files, not in the reading: the file named
`Image 1_MultiColour Mask_ens.png` shows 21 nuclei and `Image 1_Binary Mask_ens.png` shows 13 of them. Mendeley's
file listing gives `Image 1_MultiColour Mask_ens.png` and `Image 1_MultiColour Mask_ins.png` the same size
(94,504 B, different checksums), the only one of the 39 images where the two sizes are equal, so the exclusive
folder's colour mask of Image 1 may be the inclusive selection; the `ins` file could not be read to compare. The binding says so in its `reasons`, and the two labels of this example are not the
same selection of nuclei.

Against the raw: the JPEG's mean grey is 203.1 outside every label, 178.0 inside the binary mask and 178.6
inside the ids (nuclei are darker than the background); with the ids shifted by 40 pixels in y, in x or in both
it is 198.5, 199.9 and 193.2.

`harness describe --binding` on the central 1024x1024: binary mask fraction nonzero 0.0126, one id with 11
components; instance mask fraction nonzero 0.0207, 19 ids, each with one component.

Tests written for this snippet (not in the repository: a pull request adds one snippet directory only), run
through the harness loader and `io` over its range server: ellipses rendered by 8x8 supersampling at 8 and 16
bits, with and without alpha, read back as the pixels each ellipse covers at least half of (exactly at 16 bits,
within the rounding of a count at 8); the binary and the colour mask of the same shapes on the same pixels at
thresholds 0.3, 0.5 and 0.8; one colour used for two shapes; faint noise on the background; two shapes that
overlap, split without a gap, and one cut by the image border; stacks, zip members (stored and deflated) and
globs; and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
