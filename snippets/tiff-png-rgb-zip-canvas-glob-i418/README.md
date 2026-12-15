# tiff-png-rgb-zip-canvas-glob-i418

Reads a set of colour pictures that **differ in height and width**, members of a zip, as one array: one picture
per z plane, R, G, B as the c axis (`zcyx`, `uint8`). It is `tiff-png-zip-canvas-glob-i393` for colour: the
planes are ordered by the same key and each picture is placed on its plane in the same way, so a folder of
pictures read by this snippet and the folder of their grey masks read by that one pair plane for plane and pixel
for pixel. It is for sets that the other readers refuse:

- **Colour TIFFs of differing size.** `tiff-zip-glob-rgb` has no c axis and no canvas; `tiff-tiles-canvas-glob`
  and `tiff-png-zip-canvas-glob-i393` read grey only; `tiff-zip-staged-glob-krokicki-53` needs one shape and
  stages the whole zip.
- **3 and 4 samples a pixel in one array.** A file's fourth sample (alpha) is never returned, so the array has
  3 channels whatever the files hold. See *The fourth sample*.
- **TIFF or PNG by the first bytes, not by the name**, mixed in one array.
- **Ordered by a key** that may match case-insensitively (`_case7.tif`, `_Case212.tif`, `Mask_case7.tif`).

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas (height,
width). A picture's pixels sit unchanged in the centre of its plane; the rest of the plane is 0 in all three
channels. See *What the fill means*.

- **URLs.** Each URL names one zip that holds pictures: a plain `<zip url>`, or `<outer zip url>::<inner zip
  member>` for a zip nested in another. An outer member glob (`<outer zip url>::*/images.zip`) is expanded with
  `io.expand` and stands for every inner zip it matches. The pictures of all the zips are one set, ordered by
  key; a zip named twice raises. The pattern for the pictures is a param and not a `::<glob>` part of the URL,
  so that the URL is the zip, the same URL as the masks' reader takes: `harness fetch` and `stage` fetch every
  binding URL, once. A URL whose `::` part is a picture or a pattern over pictures raises (`... is not a zip`),
  and so does one with two `::`.
- **`glob`** picks the pictures inside each zip: an `fnmatch` pattern over member names (`*` also crosses `/`).
  Without it, or with a pattern that matches nothing, the snippet raises and lists the zip's file counts by
  folder and extension.
- **`key`** (optional) orders the planes. It is a regular expression matched against the whole base name (the
  member name after its last `/`, extension included); a file's key is what its capture groups hold. Planes are
  ordered by key, digit runs comparing as numbers (case 9 before case 10). Without it the key is the base name
  without its extension. A name the expression does not match raises with the base names the glob matches, and
  two files with one key raise. The key and the order are those of `tiff-png-zip-canvas-glob-i393`: give a raw
  and its labels the same expression, one that holds what identifies a picture and leaves out what differs
  between the folders, and their planes are in the same order. `(?i)` at its start matches letters of either
  case.
- **`canvas: [height, width]`** gives the canvas. With it `open_array` reads the zip's directory and no picture;
  each picture is checked when `read` decodes it. A picture of `h x w` occupies rows `(height - h) // 2` to
  `+ h` and columns `(width - w) // 2` to `+ w`; every other pixel is 0. A picture taller or wider than the
  canvas raises at `read`, naming the file and its size: nothing is ever cropped.
- **Without `canvas`**, `open_array` reads the header of every matched picture, in the order the pictures lie in
  the zip, and the canvas is the largest height and the largest width among them (not always those of one
  picture). A PNG's header is its first 29 bytes. A TIFF's tags may follow its pixels (they do in the example's
  pictures), so a TIFF member is read and inflated whole: measuring a set of TIFFs costs the set's bytes in the
  zip, once per job, and nothing when the zip is in the raw cache. See *Choosing params* for a cheaper way where
  the pictures have masks.
- **Files.** One colour picture each, 8 bits a sample, any height and width:
  - TIFF: classic or BigTIFF, either byte order, any compression `tifffile` and `imagecodecs` decode, strips or
    tiles, one page in one series, PhotometricInterpretation RGB, 3 samples a pixel or 4, the samples together
    (`YXS`) or in separate planes (`SYX`). Grey, palette, YCbCr and CMYK TIFFs, stacks, files of more than 4
    samples and of 16-bit or float samples raise.
  - PNG: colour type 2 (RGB) or 6 (RGB with alpha), 8 bits. Grey, palette and 16-bit PNGs raise. An RGB PNG that
    names a transparent colour (tRNS) is decoded with an alpha sample, treated as any other.
  - Anything else (a macOS `._` sidecar, a text file) raises with its first bytes.

  Every refusal names the file and says what it is: at open when the canvas is measured, at `read` when it is
  given. A grey file's error names `tiff-png-zip-canvas-glob-i393`, which reads it.
- **Axes.** `zcyx`; `z` is there for one picture too, and `c` is R, G, B, always 3. The z axis is a stack of
  independent pictures in key order, not depth.
- **dtype.** `uint8`. The samples are returned as stored: no colour profile is applied (one of the example's
  files carries an ICC profile), nothing is rescaled.
- **Access.** `plane`. A member is read from the zip in one read (its local header and its data; `io` asks for
  a long read in pieces, several at once), inflated, and its length and CRC are checked against the zip's
  directory; the picture is then decoded whole whatever the region, and `read` returns the region asked for.
  It is decoded whole because the fourth sample is checked on every pixel, so that a file reads or raises the
  same whatever region is asked, and because a deflated member has to be inflated to its end before a TIFF's
  tags are known. The last picture decoded is kept (its three channels are usually read one after another). A
  zip that `io.open` can read by range (a plain URL, a stored member of an outer zip) is read that way; a
  deflated inner zip, or a server that ignores Range, raises `NeedsFetch` and the whole zip is staged with
  `io.fetch` at open. No pixel is decoded at open.
- **Voxel size.** `None`, always. The files of one array need not share a pixel size and a plane has one grid,
  so the snippet states none rather than the first file's. (The example's TIFFs state 96 to 1200 pixels per inch, differing from file to file:
  print resolutions, not a calibration of the microscope; its PNG states none.)

## The fourth sample

A picture of 4 samples a pixel holds R, G, B and one more, which a TIFF's `ExtraSamples` tag calls unassociated
alpha, associated (premultiplied) alpha or unspecified, and a PNG alpha. The array has three channels and no way
to say which pixels a file does not show, so:

- Where the fourth sample is **255 on every pixel** of a picture, it says nothing and is left out. This is the
  case of every 4-sample picture of the example that was read (see *Example*).
- A picture with **other values** raises at `read`, whatever region is asked, with the number of such pixels,
  the alpha values, how many are 0, the rows and columns they lie in and the range of the colour samples under
  them.
- **`alpha: ignore`** reads the stored R, G, B of every pixel as they are and leaves the fourth sample out
  whatever it holds. Choose it from that error: where the colour samples under the transparent pixels are
  picture content (an alpha that only marks a region), the picture is whole without it; where they are a
  constant (0 or 255 behind a cut-out) the transparent part becomes a flat area of that colour; where the alpha
  is associated, the stored colours of partly transparent pixels are darkened by it. Give the reason in the
  binding.

Pictures of 3 samples are read the same either way.

## What the fill means

- The 0 around a picture is not data. A picture may hold real 0 samples too (the example's do: their darkest
  samples are 0), so the fill cannot be told from data by its value; a picture's extent can be recomputed from
  its height and width only.
- The harness draws crops anywhere on the canvas. A crop therefore shows a picture, or a part of it, with black
  around it, and its intensity stretch includes the fill. A crop that holds no picture pixel is constant and the
  harness's content filter drops it.
- One large picture makes every other plane of the array mostly fill, and `harness crop` gives up after
  `10 * n` draws. The glob is the only way to split a set, so bind pictures of very different sizes as several
  arrays where the member names tell them apart.
- A label is placed by its own height and width. A mask that is not of its picture's size is centred all the
  same and is then off its picture; a reader opens one array at a time and cannot see that. Compare the sizes
  of the pairs before binding a folder of masks to a folder of pictures (see *Example* for what was compared).
- The planes are independent pictures. z is the order of the keys, not depth, and position on the canvas says
  nothing about where a picture lay on its slide.

## Choosing params

No param needs `harness describe`: the snippet says what the zip offers.

- `glob`: the record's path pattern for the pictures, anchored at their folder. Open the array without it and
  the error lists the zip's file counts by folder and extension (up to 40 folders), to choose from; so does a
  pattern that matches nothing.
- `key`: needed when a raw's and a label's folder name one picture differently in a way that changes the order
  (a prefix, a capital letter in some names), or to make the pairing explicit: an expression whose groups hold
  the parts that identify a picture. An expression that does not fit raises with the base name it fails on and
  the base names the glob matches; one that leaves out too much raises with the two files that share a key.
- `canvas`: either leave it out, and `harness smoke` reports the array's shape `[n, 3, height, width]` as the
  snippet measured it (the cost is every TIFF's bytes, which may pass the job's byte cap: `BudgetExceeded`);
  or, where each picture has a grey mask of its own size, open the masks with `tiff-png-zip-canvas-glob-i393`
  without `canvas` and take y and x of the shape it reports (masks deflate to little: the example's 772 are
  23.8 MB in the zip, its pictures 17.5 GB). Put the height and width in the binding of the raw and of its
  labels, with a reason. A canvas that is too small cannot give a wrong plane, only an error that names the
  first picture that does not fit; a canvas larger than measured only adds fill.
- `alpha`: leave it out. Give `ignore` only after a read raised for a picture that is not opaque, from what the
  error says about it.

## Known limits

- The fill, above. A set whose pictures share one shape belongs to a reader that adds nothing
  (`tiff-zip-staged-glob-krokicki-53`).
- With a given `canvas`, the size and kind of every picture are checked at `read`, picture by picture, not at
  open. Measuring the canvas reads every TIFF member whole.
- Each picture is read and decoded whole for any region of its plane; a TIFF whose strips could be decoded row
  by row is too. A z range decodes its pictures one after another; the output holds only the region asked for.
- The fourth sample is all or nothing per picture: opaque everywhere, or the binding ignores it for the whole
  array. The snippet does not blend a picture onto a background.
- 8-bit RGB only: no grey pictures (`tiff-png-zip-canvas-glob-i393`), no 16-bit colour, no JPEG, no stacks.
- No voxel size (above). Where every file of a folder has one pixel size, this snippet still states none.
- A deflated inner zip is fetched whole at open even when one picture is wanted, since its directory is at its
  end.
- The example is deflated members of a zip at a plain URL: little-endian TIFFs, LZW with a horizontal predictor in
  strips of one row, of several or of the whole picture (one file uncompressed), and one RGBA PNG. Stored members, big-endian and BigTIFF,
  samples in separate planes, RGB PNGs, pictures that are not opaque, the refused kinds of file, nested zips,
  several URLs and local headers with long extra fields were exercised on synthetic zips over a local range
  server only.

## Example

`examples/zenodo-18624029-oscc-primary-ln-he-masks.yaml`: Zenodo record 18624029,
`OSCC_Primary_and_LN_Segmentation_Dataset.zip` (17.5 GB, every member deflated). H&E (and some cytokeratin)
sections of oral squamous cell carcinoma, `SCCA_images/_case<N>.tif` (605 files, one of them `_Case212.tif`),
and of cervical lymph nodes, `LN_HE_images/_case<N>.tif` (166 files) and `_case583.png`; each with a binary
tumour mask `SCCA_masks/Mask_case<N>.tif`, `LN_HE_masks/Mask_case<N>.tif` (grey uint8 ImageJ TIFFs, 0 and 255).

Bound as two raws with their labels (read by `tiff-png-zip-canvas-glob-i393`): the primary tumours
`(605, 3, 3520, 4500)` and the lymph nodes `(167, 3, 6004, 8400)`.

The pictures are single-page 8-bit RGB TIFFs, their tags after their pixels in all but one of those read: 350x466 to 3520x4500
(primary tumours) and 600x900 to 6004x8400 (lymph nodes), 34 sizes in each folder. Most have 4 samples a pixel
(`ExtraSamples`: unassociated alpha, 255 on every pixel); `_Case212.tif`, `_case684.tif`, `_case685.tif` and
`_case687.tif` have 3. `_case583.png` is RGB with alpha (255 everywhere).

The canvases are the largest height and width among each folder's masks, read from all 772 masks (25 MB). The
pictures themselves cannot be measured within a job's byte cap of 5 GB: measuring reads every TIFF whole, 10.8 GB
and 6.7 GB for the two folders. By the masks' sizes 51.2% of the first array and 66.4% of the second is fill.

Tested from zenodo.org by range requests:

- `harness smoke`: `ok`, raws `[605, 3, 3520, 4500]` and `[167, 3, 6004, 8400]`, labels `[605, 3520, 4500]` and
  `[167, 6004, 8400]`, 26,398,057 bytes, 45 s. Its two warnings are the masks' reader's: it returns `uint16`
  where the record says `uint8`.
- `harness crop --n 4`: 4 crops of 4 (1 box rejected for content), 154,140,672 bytes; the crops show tissue
  and, where a crop was aimed at an annotation, the mask on it.
- Planes read through the snippet in this order, each compared with the member fetched on its own
  (`io.fetch`) and decoded outside the snippet: `_case1.tif` (4 samples) then `_Case212.tif` (3 samples) of the
  first array, `_case551.tif` then `_case583.png` of the second. Each plane holds its file's R, G, B at the
  stated place and 0 elsewhere, and the label planes of cases 1, 551 and 583 hold their masks at the same place.
- Sizes of the pairs: 71 of the 772 pictures were downloaded whole and decoded (one for every distinct mask
  size of each folder, the largest among them, and the three samples above). Every one has its mask's height
  and width, is single-page 8-bit RGB, and its fourth sample, where it has one, is 255 everywhere. The other
  701 pictures were not read: one larger than the canvas would raise at `read`; one of another size than its
  mask would be read with its mask off it.

The decoding was also compared, on synthetic files, with one that uses neither `tifffile` nor `imagecodecs`
(an uncompressed TIFF's strip read from its IFD by hand; a PNG inflated with `zlib`), and the regions `read`
returns (steps, reversed and empty slices, single indices) with numpy indexing of the whole canvas.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
