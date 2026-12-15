# tiff-rgb-zip-sizes-glob-i412

Reads a set of **single-page 8-bit RGB TIFFs that differ in height and width**, chosen by glob from the members
of a zip (or from an HTTP directory index, or listed one by one), as arrays of one file per z plane with red,
green and blue as the c axis (`zcyx`, `uint8`).

An array has one shape and the files have several, and a file's height and width are in its TIFF header only.
What that header costs depends on the file:

- a plain URL or a **stored** zip member is read by range: the header is the 1 MiB block that holds it;
- a **deflated** zip member cannot be read from the middle, and these TIFFs keep their directory (the IFD, where
  the height and width are) **after** their pixels. The header then costs the whole file.

The set this was written for (zenodo 15388073, 1,903 files of about 10 MB deflated in a 21.5 GB zip) is the
second kind: its sizes cannot all be read at open. So the binding says how an array gets its shape, with
**exactly one** of three params:

- **`size: [height, width]`**: every file of the array has this size, and each plane is exactly its file.
  **Nothing is added.** Open reads no file. `read` checks every file it reads and raises on one of another size:
  `<url>: the file is 699x932 (height x width), not params.size 1920x2560. ... name this file in params.skip
  (...) and bind it in an array of its own (its url, size [699, 932])`. Such files go into **`skip`** and into
  arrays of their own, so that no file is left out.
- **`measure: true`**: open reads the header of every file and states what it finds. Where the files share one
  size the array has it. Where they differ open raises with every size, its number of files and their names
  (the most frequent size first, at most 12 sizes and 12 names per size), and the canvas that would hold them
  all with the share of it that would be fill:
  `the 2 files have 2 different sizes [height, width]: [699, 932] has 1 (patho-patient168-...X2,5.tiff);
  [1920, 2560] has 1 (patho-patient130-...X2,5.tiff). The canvas that holds them all is [1920, 2560], of which
  43% would be fill`. This is how the sizes are learnt; it costs the headers as above, so on deflated members it
  is for a test binding that names a few files, not for a glob of hundreds.
- **`canvas: [height, width]`**: the array holds every file, each unchanged in the centre of a plane of that
  size (rows `(height - h) // 2` to `+ h`, columns `(width - w) // 2` to `+ w`) with 0 around it. **This adds
  pixels the files do not hold**: the harness draws crops anywhere on the canvas, so a crop of a small file
  shows black around the picture, and the fill cannot be told from a file's own 0 pixels by its value. Open
  reads no file; a file higher or wider than the canvas raises when `read` reaches it, stating its size, and
  nothing is ever cropped. For sets with too many sizes to bind one array each.

None of the three, or two together, raises at open with this explanation and the number of files.

- **URLs.** `<zip url>::<glob>` over a zip's members or `<dir url>/::<glob>` over an HTTP directory index
  (`fnmatch`; `*` also crosses `/`), expanded with `io.expand` and sorted by name as strings; or plain and member
  URLs. Several URLs are concatenated in binding order; a file named twice raises. End the glob in the files'
  extension: a bare `*` also matches `.DS_Store`, which raises `not a TIFF file` when it is read. The URLs are
  the files, so the harness's `fetch` puts exactly the bound members into the raw cache.
- **`skip`**: file names (the part after the last `/`) left out of the array, with any of the three params. Each
  must be the name of exactly one of the array's files; a name that is none raises with an example of the
  names, and one that several files have (two folders in one array) raises too.
- **Files.** One page, `uint8`, three samples per pixel, photometric RGB, chunky (`YXS`) or planar (`SYX`), in
  any compression tifffile decodes with imagecodecs (packbits here). Anything else raises, saying what the file
  holds (`a TIFF of 1 page, the first uint8 YX (40, 60), photometric MINISBLACK`): a grey, palette, 16-bit, RGBA
  or multi-page TIFF is not this snippet's. With `size` and `canvas` that is when `read` reaches the file, with
  `measure` at open.
- **Axes.** Always `zcyx`, c = 0, 1, 2 the file's R, G, B; `z` is there for one file too. z is a stack of
  independent pictures in name order, not depth. **dtype** `uint8`. **Voxel size:** `None`: the resolution tags
  of such files (72 dpi here) are a print size.
- **Access.** `plane`: one file is one plane, read whole whatever the region (`io.open`, and `io.fetch` on
  `NeedsFetch`: a deflated member, a server without Range). The last plane is kept, so the three c planes of a
  file cost one read.

## Choosing params

Nothing here needs `harness describe`: the snippet's errors say what the files offer.

1. Bind the glob with no params and run `harness smoke`: the error says how many files the urls stand for and
   names the first.
2. Learn the sizes with a **test binding whose urls name a few files** and `measure: true`: an ordinary file
   and every file suspected to differ (the record's notes, a `size` error, a file whose byte count in the zip's
   listing is far from the others': in an uncompressed or packbits TIFF the bytes follow the pixels). The
   error, or the shape smoke reports, states each one's size. On stored members or plain URLs `measure` is cheap
   enough for the whole glob.
3. **A few sizes:** bind the glob with `size` (the size of most files) and `skip` (the others' names), and
   each skipped file, or each group of one size, in an array of its own with its `size`. Say in `reasons` which
   files were measured and which were not: an unmeasured file of another size is not read wrongly, it raises
   when `read` reaches it and states its size, and then joins `skip`.
4. **Too many sizes for that:** `canvas`, the one the `measure` error names, with the share of fill in
   `reasons`.

## Known limits

- With `size` and `canvas` nothing is checked at open. A file of another size (or larger than the canvas), or
  one that is not a single-page 8-bit RGB TIFF, raises when `read` reaches it, not before; a production job can
  meet it late. `measure` is the only check at open, and on deflated members it costs every file whole
  (the same bytes `read` needs later, and nothing once the files are in the raw cache).
- Sizes are never taken from file names or from byte counts in the zip's directory, which do not state them.
- `canvas` adds fill, as above. `size` and `measure` add nothing.
- With `skip`, the planes of an array are not every file of the glob: z counts the files kept, in name order.
- Each file is decoded whole and each plane is in memory (`3 x height x width` bytes); reading a z range stacks
  that many planes. A whole-slide TIFF (tiled, pyramidal, several pages) is not for this snippet.
- An orientation tag is not applied (pixels are as stored).

## Tested on

`zenodo-15388073-vim-polyp-colon-histology` (`examples/`): H&E camera frames at five magnifications, one folder
each, in one zip of deflated members. Five arrays of `size: [1920, 2560]` (391, 396, 400, 397 and 316 files) and
three one-file arrays for the files `measure` found to be 699x932, 874x1165 and 447x596. The issue's test, an
ordinary file followed by the 699x932 one: `measure` raises with both sizes, `size: [1920, 2560]` reads the
first and raises at the second with its size, `canvas: [1920, 2560]` reads both.
