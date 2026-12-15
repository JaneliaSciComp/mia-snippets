# png-zip-colour-contour-fill-i432

Reads objects that were stored as drawn contours: 8-bit RGB PNGs, black, on which every object is outlined by
a line one pixel wide in a colour of its own. Each file becomes one z plane of integer instance ids of the
**filled** objects (`zyx`, `uint16`), never its R, G, B samples and never the lines alone. At the image border
a contour may stop, or be drawn along the border; one file can hold both.

Why it exists: in `figshare-13102961-simulated-bcell-overlap` the ground truth of each simulated field is
`cell_gt<nnn>.png` and `nucleus_gt<nnn>.png`, one coloured contour per cell or nucleus. The objects overlap by
design (folders `0.00` to `0.56`), so the contours cross and a contour drawn later hides the pixels of an
earlier one. `png-zip-colour-instance-ids-krokicki-287` labels only the lines.
`png-zip-colour-contour-fill-i528` fills such contours where they stop at the border, and reads 598 of the 600
files; it raises on `0.14/cell_gt003.png` and `0.14/cell_gt009.png`, because some contours of these files are
instead **drawn along the border**: the part of the object outside the image is flattened onto the outermost
row or column (or the one next to it), so the line runs on past the place where the contour turns back into
the image. That stretch is a **dead branch**: it outlines nothing, and its end is no end of the contour.
`i528` takes the two pixels of a piece furthest apart as its ends, which are then the ends of dead branches,
and it asks that a contour closed as drawn has three quarters of its pixels on the area it encloses, which a
thin one with dead branches has not. This snippet reads the other 598 files to the same ids, pixel for pixel.

## What a file becomes

The ids of a plane are made from its file alone, with no colour table.

- Black `[0, 0, 0]` is 0, the background. Every other colour is one object: its contour.
- A **piece** is a set of pixels of one colour that hang together, where two pixels touch by an edge or by a
  corner. A contour that another crosses, or that the border cuts, arrives in pieces.
- A colour that **encloses an area as it stands** (with at least three quarters of its pixels on the edge of
  that area) is taken as it is.
- Otherwise each piece has **ends**: its two pixels furthest apart (walking within the piece), and every other
  pixel at which a line of the piece stops (a pixel with one neighbour in the piece, or two that touch by an
  edge) and that is not next to an end already found. A plain stretch of contour has two; one with dead
  branches has more. Ends are joined in pairs. A joint leaves from an end or from a pixel of its piece next to
  it, steps by edges and corners, and the joint that hides the fewest pixels is made first (of equal ones the
  shortest):
  1. **ends of different pieces, through pixels of other colours only**, by a path of at most `max_gap` pixels.
     Those are the pixels under which a missing stretch can lie: one pixel where a contour crosses, a longer
     run where two objects share a boundary and the later contour was drawn over the earlier. This strings the
     pieces into chains;
  2. **ends of different chains, through pixels of other colours and round the outside of the image**: a ring
     one pixel wide about the picture, whose pixels cost nothing (at most `max_gap` pixels of a joint lie under
     other colours). These are the parts of a contour that the border cuts twice;
  3. **one closing joint**, the same way, once all pieces are one chain, so the pieces of a colour become one
     closed contour. With two ends open it joins those: a contour that the border cuts is closed outside the
     image. With more than two open (the others end dead branches) it is the joint that buries the fewest
     pixels of the colour inside the object (within 2 of the fewest) and, of those, the one with which the
     most pixels of the colour part what the contour encloses from what it does not, then the cheapest: a
     drawn line is the edge of its object, so the joint between two dead branches, which encloses nothing or
     a strip along the border, and the joint that would put a drawn stretch inside the object both lose to the
     joint over the hidden stretch. A single piece closes on itself through other colours only when the hidden
     stretch is under half its length.
- **No joint crosses black pixels inside the image.** A gap that no other contour and no image border explains
  is not bridged.
- The object is the contour, the pixels of its joints that lie inside the image, and everything they enclose:
  the pixels that cannot be reached from outside by steps up, down, left and right. Dead branches are part of
  the contour and so of the object: a line of up to some tens of pixels on the border row or column beside it.
  An object too thin to enclose anything (one that reaches a pixel or two into the image) is its line.
- A colour is **closed** when at least three quarters of its pixels lie on the edge of the object and either
  all its ends are joined, or the ends left open can only end dead branches: at least half of the colour's
  pixels touch the area the object encloses, so the contour is closed without them. A colour that is not
  closed raises at `read` (see `skip_unclosed_px`).
- **Where objects overlap** a pixel still holds one id: that of the smallest object covering it, by filled area
  (of two equal ones, the higher id). A small object inside or across a larger one stays whole and the larger
  loses that part, which can leave it in several components. An object that smaller ones cover completely has
  no pixel in the plane. The file does not say which object lies on top, and the simulated image adds their
  light.
- Ids run from 1 with no gaps over the colours that are kept, in the order in which a row by row reading of
  the file first meets each colour. They are unique within a plane and say nothing across planes.

The colours are compared exactly. Nothing is smoothed, thresholded or grown: outside the joints, the edge of
an object is the line that was drawn.

- **URLs.** Each url is a zip member glob `<zip url>::<pattern>`, a zip member `<zip url>::<member>`, a glob
  over an HTTP directory index `<dir url>/::<pattern>` or a plain PNG url (`fnmatch` syntax; `*` also crosses
  `/`). A glob is expanded with `io.expand` and sorted by name as strings; several urls are concatenated in
  binding order, and a file named twice raises. A zip glob that matches nothing raises with the zip's folders
  and their file counts.
- **Pairing.** Plane k is the k-th file. A raw over `*/cell[0-9][0-9][0-9].png` and this snippet over
  `*/cell_gt[0-9][0-9][0-9].png` pair plane for plane when both lists sort alike, as folders and zero-padded
  numbers do; the snippet cannot check it across arrays, so the binding's `reasons` say why the planes pair.
- **Axes.** Always `zyx`, also for one file. **Dtype.** `uint16`. **Voxel size.** `None`: a PNG's `pHYs` chunk
  is a print resolution, not the microscope's pixel size.
- **Access.** `plane`: an object's pixels depend on its whole contour, so any region of a plane costs fetching
  and decoding its file and filling its objects (about 0.05 s for 1040x1392 with 20 objects). A stored member
  or a plain url is read by range through `io.open`; a deflated member raises `NeedsFetch` and is staged with
  `io.fetch`. The last file read is kept as ids, so the patches of one plane cost one file.

`open_array` expands the urls and reads the first file's PNG header, nothing else. Every file must be an 8-bit
RGB PNG of the first file's height and width; one that is not raises at `read` of its plane, saying what it is.

## Params and how they are chosen

Bind without params first. Both are chosen from this snippet's own error, which a file that needs them raises
at `read`; nothing has to be known about the files beforehand.

```
...: 1 of the 2 colours do not close to a contour, the largest of 4 px, the smallest first: [255, 0, 0]: 4 px
in 1 piece, open ends (y, x) (8, 11), (8, 8). params.skip_unclosed_px (now 0) leaves out, as background, the
colours of at most that many pixels that do not close ...; params.max_gap (now 32) is the longest stretch of a
contour that may lie hidden under other colours. ...
```

- **`max_gap`** (int, default 32, at most 512). The most pixels of one joint that may lie under other colours.
  Raise it when the error shows a colour of contour size whose open ends lie further apart than `max_gap`
  along another object's contour (two objects sharing a long boundary). Joints run over pixels of other
  colours and outside the image only, so a larger value never bridges black; it does allow longer detours
  through a tangle of contours.
- **`skip_unclosed_px`** (int, default 0). The error lists the colours that do not close, the smallest first,
  with their pixel counts, pieces and open ends. Where they are strokes of a few pixels inside the image that
  outline nothing, set the param to the largest of them: those colours become background and get no id. Do not
  raise it to get past a colour of contour size: that one is an object whose contour this snippet could not
  close, and leaving it out removes an object.

`smoke` reads plane 0 only. Read every plane before a binding is settled: `harness describe --binding ...
--planes N` with N the number of files reads all of them through the snippet and reports this snippet's error
for each plane that raises.

## Known limits

- A gap over black pixels inside the image is never bridged, however small: a contour drawn dotted, or one
  with a pixel missing where nothing crosses it, raises.
- A dead branch stays in its object as a line. Where a contour is drawn along the border, the object so has a
  one-pixel line on the border row or column that reaches past it on one or both sides (17 and 19 pixels in
  the example looked at below), which the object itself does not cover.
- What lies outside the image is not known. A line on the outermost row or column that encloses nothing is
  read as the object's whole visible part.
- Which end ends a dead branch is not written in the file. It is decided by which joint leaves the drawn lines
  on the edge of the object, and checked by the share of the colour's pixels that touch the enclosed area (a
  half). A colour that is mostly dead branch, or one with a dead branch whose own closing joint is missing,
  raises as not closed; it is never filled by a guess.
- One colour is one object. A file that reuses a colour for a second object has a colour of two closed loops;
  it reads as one object of two parts when each loop is closed as drawn, and usually raises otherwise.
- Where a stretch is hidden, the joint follows the path that hides the fewest pixels, which is the hidden
  stretch itself for a crossing and for a shared boundary, and can cut a corner by a pixel where several
  contours meet.
- Overlap is settled by size, not by which object lies on top; the file does not say that. A large object
  under several small ones can be left in several components.
- A file of which more than a quarter of the pixels are not black raises: it is an image or a filled mask, not
  thin lines on black (the lines of the example cover at most 0.5% of a file).
- Only black is background, and the lines must be flat colours. Anti-aliased lines give a rim of many colours,
  each a colour that does not close, and the read raises.
- Only the first file is looked at when the array is opened. A later file of another size or kind, or with a
  colour that does not close, shows at `read` of its plane.
- 8-bit RGB only. RGB with alpha, 16 bit, grey and palette PNGs raise, and so does an RGB file with a `tRNS`
  chunk, for which the decoder makes an alpha sample.
- Each file is fetched and decoded whole (`imagecodecs`), and the ends and joints are found in Python, a
  contour at a time: this is for fields of view with tens to hundreds of objects, not for whole slides.

## Example

`examples/figshare-13102961-simulated-bcell-overlap.yaml`: 300 simulated fields of B cells (1040x1392), 30
for each of 10 degrees of overlap, each as an F-actin image `cell<nnn>.png` and a DAPI image
`nucleus<nnn>.png` (grey stored as RGB, read by `png-zip-grey-glob-krokicki-92`) with the contours
`cell_gt<nnn>.png` and `nucleus_gt<nnn>.png`, all members of one zip. Two raw and two label arrays, all
`(300, 1040, 1392)`; no params.

While the snippet was written all 600 contour files were fetched (8 MB) and read:

- they hold 12393 colours, 9 to 23 a file. 7775 enclose an area as drawn; 4617 are closed by joints (10765
  joints, 2021 of them outside the image only); 1 is closed as drawn apart from two dead ends (`0.14/
  cell_gt003.png`, `[255, 0, 199]`, a contour drawn on the column next to the outermost one); none is left
  open, and every colour has pixels in its plane;
- 29 colours keep an end open as the end of a dead branch; of their pixels 63 to 100% touch the enclosed area
  (the half that is asked for is not approached);
- the most pixels of one joint under other colours is 30 (3 joints hide more than 16, 2 more than 24), so the
  default `max_gap` of 32 stays;
- cell planes are 4.2 to 15.8% labelled (the lines alone were 0.2 to 0.5%), nucleus planes 1.3 to 3.6% (lines
  0.1 to 0.2%); 41 objects have at most 10 pixels;
- on the 598 files that `png-zip-colour-contour-fill-i528` reads, every plane is identical to its ids;
- the two files it does not read were looked at pixel by pixel: in `0.14/cell_gt009.png` the contour
  `[110, 255, 0]` (175 pixels in 3 pieces, drawn along row 1039 from x 446 to 550 while its sides meet that row
  at x 463 and 531) is filled between its sides, 1196 pixels, and the triangle between its left side, its dead
  branch and the neighbouring contour stays background; `[0, 88, 255]` of the same file, drawn along row 1038
  with one hidden pixel on its left side, is closed over that pixel and not through the other colours on row
  1039.

Synthetic drawings (discs outlined on a larger canvas, later ones drawn over earlier) checked the rules, each
read compared with the discs themselves: a disc whose part below the image is flattened onto the last row
(dead branches on both sides), alone, crossed by one later disc and by two (its contour in 1, 2 and 4 pieces);
a disc cut by the border, alone and crossed. All read with no pixel differing from the discs and their lines.
A circle with a gap over black raises with its colour and open ends; a stroke of 4 pixels raises without
`skip_unclosed_px: 4` and is background with it.

`harness smoke` on the binding is `ok` (it reads the first image and the first contour file of each pair, 3.6
MB when they are not cached; it warns that the label dtype `uint16` is not the record's `uint8`, which
describes the stored RGB samples). `harness describe --binding --planes 300` reads all 300 planes of both
label arrays without an error, `0.56/cell_gt000.png` (plane 270) after `0.00/cell_gt000.png` (plane 0) among
them.

The binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
