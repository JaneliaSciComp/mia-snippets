# tiff-rgb-png-masks-zip-canvas-i449

Reads a set of RGB TIFF images that **differ in height and width**, members of one or several zips, as one array:
one image per z plane, R, G and B as c (`zcyx`). With `masks` it reads the grey PNG mask of each of those images
on the same planes (`zyx`), so that plane k of a raw and of its label is one image and its mask.

It was written for stitched darkfield images of stained seedlings (1079x1917 to 3527x11112 pixels, no two of one
size) that lie beside their masks in six Zenodo zips as `<name>--img.tif` and `<name>--msk.png`. The canvas
snippets before it read grey images (`png-zip-canvas-mixed-masks-krokicki-324`, `tiff-png-zip-canvas-glob-i393`)
or want identical samples (`tiff-tiles-canvas-glob`); `tiff-jpeg-voc-zip-glob` keeps RGB but wants one size.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A file's pixels sit unchanged in the centre of its plane, at row
`(height - h) // 2` and column `(width - w) // 2`; the rest of the plane is `params.fill` in every channel (0
unless given; always 0 in a mask). Nothing is cropped or resampled. Size classes (`skip_larger`, `skip_fitting`)
and the glob keep the fill small: an array per group of sizes.

## What it reads

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  nested in another (an outer member glob is expanded with `io.expand`). Several URLs are concatenated in binding
  order; a zip named twice raises. The image pattern is a param and not a `::<glob>` part of the URL so that the
  URL is the zip: the harness's `fetch` and `stage` fetch every binding URL, and one zip is one download where a
  member glob is one request per image. A URL with two `::` raises with that explanation.
- **Images** (`glob`). Single-page RGB TIFFs: photometric RGB, 3 samples of 8 or 16 unsigned bits, classic or
  BigTIFF, either byte order, any compression and strip or tile layout that `tifffile` decodes, samples
  interleaved or in separate planes. Stored or deflated in the zip. Sorted by member name as strings within a
  zip. All images of one array have one bit depth. Anything else (grey, palette, an alpha sample, several pages,
  a file that is not a TIFF) raises at open, and the error counts the images of each layout.
- **macOS resource forks are never matched**: members under `__MACOSX/` and members whose file name starts with
  `._`. They carry an image's name and none of its content.
- **Raw form** (no `masks`). Plane k is the k-th chosen image. Axes `zcyx`, c = R, G, B as stored; dtype `uint8`
  or `uint16`.
- **Label form** (`masks: [old, new]`). Same urls, `glob`, `canvas`, `skip_larger`, `skip_fitting`, `count`,
  `repeats` and `voxel_size` as the raw it labels. The planes are chosen from the *images'* headers exactly as in
  the raw form; plane k is then read from that image's mask, the member whose name is the image's with `old`
  replaced by `new`, and placed where its image is. A mask is an 8 bit grey PNG (colour type 0) of its image's
  height and width; its values are returned as stored, dtype `uint8`. Every image the glob matches must have its
  mask in the zip; another layout or size raises at open, and that error counts the masks of each layout.
- **Both:** `z` is there for one image too: it is a stack of independent images in name order, not depth.
  `access` is `plane`.
- **Voxel size**: y and x from ImageJ's calibration in the TIFFs (`XResolution` and `YResolution` are pixels per
  the unit that the description's `unit=` names: nm, micron/um/µm, mm, cm, m), when every image of the array
  states the same one; `None` when none states one. A resolution in dots per inch or per centimetre without
  ImageJ's description is a print size and is not read. The label form reads it from the images, as the raw does.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them); `harness list <zip url>`
shows the member names.

- `glob`: the images of one array (`*--img.tif`), anchored at their folders where other folders hold files of the
  same ending that are not wanted (`Figure 2/* repetition/*--img.tif`; `*` crosses `/`). It is `fnmatch` syntax,
  so a `[` in a name is written `[[]`. Without it, or when it matches nothing in one of the zips, the error lists
  that zip's folders with the number of files of each ending.
- `canvas`: bind without it and the error lists the sizes with the number of images of each (of more than 24
  sizes, 24 evenly spaced from the smallest area to the largest, and the range of heights and widths), e.g. (the
  example's stained images) `the 21 images are 1784 to 3527 pixels high and 9636 to 11112 wide (height x width: 1
  is 1784x9752, 1 is 1849x10248, ...)`. A canvas smaller than the largest image gives the same list and names one
  image that does not fit.
  - Where the sizes fall into groups that the names tell apart (here `--NonStained--` and `--Stained--`), bind an
    array per group with its own glob.
  - Within a group, bind size classes so that less of a plane is fill: the smallest with `canvas: <its largest
    height and width>, skip_larger: true`, each next one with its own canvas, `skip_larger: true` and
    `skip_fitting: <the canvas of the class below>`; the largest needs no `skip_larger`. Every image is then in
    exactly one array. A class is a rectangle: an image is in it by its height and its width both.
- `skip_larger`, `skip_fitting`: as above. Give the label the same values as its raw.
- `fill` (raw form): 0 unless the images have a uniform background of another value.
- `masks`: the piece of an image's member name that differs from its mask's, and what replaces it
  (`['--img.tif', '--msk.png']`). A mask that is not in the zip raises at open, naming the image and the member
  looked for.
- `repeats`: only when open fails saying that the glob matches a file it matches already: two images whose files
  have the same CRC-32 and size in the zips' directories, as in a folder that collects the files of other
  folders. `skip` leaves out each later copy, `keep` has every copy as a plane; the error lists each repeat with
  the image it repeats. Repeats are looked for within one array (its urls and glob), before the size params.
- `voxel_size`: leave it out. When the images of an array state different pixel sizes (or only some state one),
  open fails and lists them with the number of images of each: bind the images of each pixel size as their own
  array by glob, or give `voxel_size: false` to bind them together with voxel size `None`.
- `count`: the number of planes, from a first open (smoke's `shapes`), so a changed zip fails at open instead of
  shifting z.

## What it costs

- **Open: about one request and 1 MiB per image**, once per job. A TIFF's size is in the file only, so
  `open_array` reads the first 4 KiB of every image the glob matches (inflated to at most 64 KiB, which holds the
  first directory of a TIFF that keeps it before its pixels, as ImageJ's do), and in the label form of every mask
  too. `io` reads in 1 MiB blocks and caches them for the job. Headers closer together than 1 MiB come in one
  request of at most 8 MiB, with the zip's local file headers in it: a mask and the image that follows it in the
  zip are one request. In the example the 42 images and 42 masks cost 49 blocks, 51 MB, in at most as many requests, and the arrays of
  one job share them (opening the example's eight arrays after that fetched nothing).
- A TIFF that keeps its directory after its pixels (as libtiff writes them) is inflated whole at open to find it.
- **Read: the whole file.** A file is inflated (CRC checked by `zipfile`) and decoded whole when a region meets
  it; the last one decoded is kept, so the patches and channels of one image cost one decoding. A region that
  lies on the fill reads nothing. Over the network a file costs the 1 MiB blocks it lies in, in requests of 8
  MiB: 2 to 34 MB for the example's TIFFs as the zip holds them, 6 to 107 MB in memory decoded.
- A host that limits requests makes the open slow: Zenodo answered most requests with 429 when this was written,
  and served 2 to 5 a minute (the example's open took 15 minutes, `io` waiting as the host asks). A zip in the raw cache
  (`harness fetch`) is read in place, with no request.

## What the fill means

- The fill is not data. An image may hold the fill value too, so it cannot be told from data by its value; an
  image's extent on its plane follows from its height and width only.
- The planes are independent images. z is the order of the member names, the zips in url order.

## Known limits

- RGB only: 3 samples. Grey TIFFs, palettes, alpha and multi-page TIFFs raise at open. Masks are 8 bit grey PNGs
  returned as stored; no thresholding, no other layouts, and a grey PNG with a transparent colour raises at read.
- The size classes are rectangles given by the binding; an image no class holds is in no array.
- An image without a mask raises in the label form, while the raw form reads it: choose the glob so that it
  matches images that have masks.
- Repeats are told by CRC-32 and size from the zip directory, within one array. Copies in two arrays (two globs,
  two size classes cannot hold the same image) are not looked for.
- Decoding is checked against the header when a file is read, not at open: a TIFF that `tifffile` decodes to
  another shape or dtype than its first directory says raises in the middle of a job.
- On real data: 8 bit ImageJ RGB TIFFs (big-endian, uncompressed, one strip) and 8 bit grey masks, deflated
  members of plain zip URLs. 16 bit images, BigTIFF, little-endian and compressed TIFFs, separate sample planes,
  directories after the pixels, stored members, nested zips, repeats, differing pixel sizes and the error paths
  were exercised on synthetic files only, through the harness's loader and `io` over a local range server.

## Example

`examples/zenodo-15303477-ruthenium-red-hypocotyls-darkfield.yaml`: Zenodo 15303477, ruthenium red staining of
dark-grown Arabidopsis hypocotyls, RGB darkfield images with a binary hypocotyl mask each.

From the six zips' directories (all 2,600 members; every member is deflated):

- 326 `--img.tif` outside `__MACOSX/`, each with its `--msk.png` in the same folder: 38 in `Figure 1 and Figure
  S1.zip`, 42 in `Figure 2 and Figure S3.zip`, 72 in `Figure 3 and 4 S6 S8.zip`, 36 in `Figure 5 and S8 HA.zip`,
  84 in `Figure S2.zip`, 54 in `Figure S4.zip`. 32 more members under `__MACOSX/` are named `._*--img.tif`.
- The `Combined reps/` and `combined/` folders that stand beside repetition folders hold CSV tables only. The
  folders that do hold images under such a name (`Figure S1/RR_Quantification_combined/`, the three `RR
  quant_combined/` of the Figure 3 and 4 zip) have no repetition folders beside them.
- **12 images are there twice**: 12 of the 24 in `Figure 4 and S8/RR quant_combined/` have the name, size and
  compressed size of 12 in `Figure 3 and S6/EBR/RR quant_combined/` (same zip). An array over that zip needs
  `repeats: skip`. The other 314 differ in size or compressed size.
- The `Representative/` and `Representational/` TIFFs have no masks and other names; `*--img.tif` leaves them out,
  and the RGBA `--img.png` RootPainter files too.

**The example binds one zip of the six**, `Figure 2 and Figure S3.zip`: the 42 pairs of `Figure 2/{First,Second,
Third} repetition/`. Measured on those 42 (headers of all, read at open):

- **Images**: ImageJ 1.54f TIFFs, RGB, 3 samples of 8 bit, one page, `unit=micron` with 0.158982 pixels per
  micron in x and y: 6290.02 nm, the same in all 42. 42 different sizes. The 21 `--NonStained--` images are 1079
  to 3504 pixels high and 1432 to 2344 wide, the 21 `--Stained--` ones 1784 to 3527 high and 9636 to 11112 wide.
- **Masks**: 8 bit grey PNGs, each exactly its image's size.

Bound as four raws and four labels, two size classes per staining group:

| raw / label | glob | canvas | images | sizes in it, smallest and largest area |
|---|---|---|---|---|
| 0 | `*--NonStained--*--img.tif` | 2160x2336 | 9 | 1079x1917 to 2160x1836 |
| 1 | `*--NonStained--*--img.tif` | 3504x2344 | 12 | 2352x1740 to 2896x2344 |
| 2 | `*--Stained--*--img.tif` | 2652x10788 | 12 | 1784x9752 to 2592x10596 |
| 3 | `*--Stained--*--img.tif` | 3527x11112 | 9 | 3064x10152 to 3216x11112 |

The images of a class still differ (in raw 0 from 1079x1917 to 2160x1836), so a good part of a plane is fill:
more classes would hold them more tightly, at one more raw and label each.

Two pairs were read whole through the snippet from zenodo.org and compared with a separate decoding of the same
members (`zipfile`, `tifffile.imread`, `imagecodecs.png_decode`, placed by the arithmetic above): raw 0 plane 2,
`Second repetition/mur1-2_esmd1-1--NonStained--rep_2` (1079x1917, at row 540 and column 209 of its plane; mask
values 0 and 255, 65,163 foreground pixels), and raw 2 plane 2, `First repetition/mur1-2_qua2-1--Stained--rep_1`
(1849x10248, at row 401 and column 270; 421,228 foreground pixels). All three channels of the raw, the label, a
256x256 box at the image's centre and a box on the fill were equal. Both images are true RGB: R, G and B are all
equal in 1,989 and 1,157 of their pixels.

**Not measured**: the headers and pixels of the other five zips (284 pairs) were not read, Zenodo's rate limit
being what it was; that they are ImageJ RGB TIFFs with 8 bit grey masks of equal size and one pixel size is the
record's description, not this snippet's test. They bind the same way, one zip per url or several urls in one
array, and the snippet's open says where a file differs.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
