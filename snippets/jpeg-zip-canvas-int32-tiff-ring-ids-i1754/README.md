# jpeg-zip-canvas-int32-tiff-ring-ids-i1754

Colour JPEG pictures of differing sizes in one zip, one per z plane on a canvas, and their label maps: integer
TIFFs (int32 with -1 in them) of the same stem in another folder of the zip, as instance ids on the same canvas and
planes.

Written for `github-alexander-g-inbd-miscs-shrub-tree-rings` (MiSCS): three GitHub release zips, one per shrub
species, each with `<S>/inputimages/<S>_NNNN.jpg` and `<S>/annotations/<S>_NNNN.tiff` (plus the same map as a colour
`.png`). The pictures range from 2255x2224 (EH_0050) to 9941x10206 (VM_0039), and the label maps store -1 outside the stem section, 0 on
the ring boundary lines and one id of 1 or more per ring.

## What it reads

The one url names the zip (a plain URL, or a zip that is a member of another: `<outer zip>::<inner zip>`). One
snippet binds both arrays, with the same `glob` and `canvas`:

| the binding | the array |
|---|---|
| `glob`: the pictures | `zcyx` uint8, c = R, G, B; one plane per match, ordered by member name |
| `glob` with `masks`: the label maps | `zyx` uint32; plane k is the label map of picture k |

**Pictures.** 8 bit JPEGs with three components; a grey JPEG or one of another depth raises and says what it is.

**Label maps.** A TIFF of one page with one integer sample a pixel (axes YX, MINISBLACK, signed or unsigned, at
most 32 bits, any compression tifffile reads; the files here are int32, little-endian, DEFLATE in strips of 1 to 7
rows). Any other TIFF raises and says what it holds. The values:

- an id of 1 or more is returned as stored, whatever the largest is (29 in EH; nothing is capped or renumbered);
- 0 and -1 are returned as 0;
- a value below -1 raises when it is read, with the count and the values.

**Pairing.** The label map of a picture is the file of `masks` named `.tif` or `.tiff` whose stem (the base name
without folders and extension) is the picture's: `DO/inputimages/DO_0000.jpg` and `DO/annotations/DO_0000.tiff`.
The pictures give the planes and their order, and the label maps follow them, so both arrays pair plane for plane
by construction. At open:

- a picture without a TIFF raises, with the number of such pictures and their names;
- two TIFFs with the stem of one picture, or two pictures of one stem, raise;
- matches of `masks` that are not named `.tif`/`.tiff` (the same-stem `.png`) and TIFFs whose stem no picture has
  are left out.

No list file is read (in this dataset the first line of `EH/test_annotations.txt` is misspelt).

**Canvas.** Every plane is a canvas (height, width). A file sits unchanged in the centre of its plane, at row
`(H - h) // 2` and column `(W - w) // 2`, and the rest of the plane is 0. Nothing is cropped or resampled. When a
label map is read, its height and width are checked against its picture's frame header (a 64 KiB read of the
picture's member); a map of another size raises with both sizes, since it would be centred apart from its picture.
A file larger than the canvas raises when it is read.

`voxel_size_nm` is None: the files state no pixel size. `access` is `plane`: any region of a plane costs
inflating its member, which is read in one piece, local header and data together. A JPEG is then decoded whole; of
a TIFF in strips only the strips under the rows asked for are decoded. The last file read is kept, so the regions of
one plane cost one read. Open reads the zip's directory and, with `canvas`, the first file's header; nothing is
decoded at open.

## How the params are chosen

None needs `harness describe`; each is chosen from this snippet's own errors and shapes.

- `glob`: bind without it, and the error lists the zip's file counts by folder and extension with a first name of
  each folder. Take the folder of the pictures, e.g. `DO/inputimages/*.jpg`. Both arrays get the same value.
- `masks` (label array only): the folder of the TIFFs from the same listing, e.g. `DO/annotations/*.tiff`
  (`DO/annotations/*` reads the same: other extensions are left out).
- `canvas`: bind the label array once without it. Open then reads every TIFF's header (the first 64 KiB of each
  member, the whole member only where the tags are not there) and y and x of the shape
  `harness smoke` reports are the canvas. Give both arrays those numbers. The raw array bound without `canvas`
  measures the same from the JPEG frame headers, at a 64 KiB read per picture, which costs more requests (each
  lies in another part of the zip).

## Known limits

- One zip an array. Pictures and label maps are members of the same zip.
- Colour JPEGs only for the pictures. Label maps are single-page integer TIFFs; the colour PNG version of a map is
  not read.
- A label map and its picture must have the same stem; a suffix (`x_mask.tiff`) is not taken off. The error for
  pictures without a map quotes the maps' names, which shows it.
- 0 in the label array is three things: the canvas around a picture, the stored -1 (outside the section) and the
  stored 0 (ring boundary lines). The stored values cannot be told apart afterwards.
- Ids are per picture: id 3 of one plane and id 3 of the next are different rings.
- With `canvas` given, only the first file is checked against it at open; a larger file raises when a crop
  reaches it. A label map's size is checked against its picture's when it is read, not at open.
- The whole member is inflated, and a JPEG decoded whole, for any region: up to 9941x10211 pixels (about 300 MB
  decoded for a picture, 400 MB for a label map read whole).

## Tested on

`github-alexander-g-inbd-miscs-shrub-tree-rings`, all three zips, bound as in the example:

| zip | planes | canvas (measured) | stored label values |
|---|---|---|---|
| `DO_v2.zip` | 64 | 9815 x 8786 | -1 .. 18 |
| `EH_v2.zip` | 82 | 7403 x 7867 | -1 .. 29 |
| `VM_v2.zip` | 67 | 9941 x 10211 | -1 .. 14 |

The canvas measured from the TIFF headers (label array) and from the JPEG frame headers (raw array) is the same.
Against the downloaded zips, decoded separately with `zipfile`, `tifffile` and `imagecodecs`: every one of the 213
label planes equals its TIFF with values below 1 set to 0, in the centre of its plane with 0 around it, read whole
and as crops (by strips); every picture's frame header gives its label map's height and width; every 16th picture
and the largest of each zip equal their decoded JPEG. `DO/annotations/DO_0000.tiff`, the file the earlier label
reader failed on, reads after another plane as well as first. `harness smoke` passes on the example (its warnings:
the label dtype uint32 is not the record's int32, which is what returning -1 as 0 makes it), and `harness crop
--n 6` wrote crops whose overlays show the ring borders along the rows of cells.
