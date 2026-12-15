# mat5-variables-union-mask-i394

Reads **several named 2-D variables of one MATLAB v5 MAT-file** (`.mat`) **as one binary label**: `yx` `uint8`,
1 where any of the named variables is 1 and 0 elsewhere. It exists for annotations that a MATLAB script saved one
region per variable (`BW1`, `BW2`, ... from `roipoly` and the like), all on the grid of one image. Such masks may
overlap, so they are one class and their union is the one array they make; a binding cannot give two entries the
same `label_key` on one raw, and `mat5-variable-zip-glob-i302` reads one variable per entry.

The MAT-file is parsed in the snippet with `numpy`, `struct` and `zlib`; `scipy` is not on the allowlist. A v5
file is a 128-byte header followed by one element per variable, either a `miMATRIX` or a `miCOMPRESSED` element
holding a zlib-compressed `miMATRIX`. That is what MATLAB's `save` writes with `-v6` (uncompressed) and `-v7`
(compressed, its default), and what `scipy.io.savemat` writes. A `-v7.3` file is HDF5 and is refused here.

- **URLs.** One file: a plain url, a zip member (`<zip url>::<member>`), or a glob that matches exactly one
  file. Several files are several entries of the binding; more or fewer than one file raises with the names.
- **`keys`** (the only param): the names of the variables, as a YAML list, `keys: [BW1, BW2]`. It is needed. It
  is declared `required: false` so that leaving it out is answered by the snippet and not by the loader.
- **How `keys` is chosen.** From the snippet's own error. Leave `keys` out (or name a variable the file does
  not hold) and the error lists every variable of the file in file order with its class, its size and the word
  `logical` where MATLAB flags the array as one:

  ```
  ValueError: params.keys is required: the names of the variables whose union is the mask, as a list, e.g.
  [BW1, BW2] (got None); https://zenodo.org/api/records/4064835/files/Case2Vf.mat/content holds 'BW' (logical
  uint8 [11381, 15406]), 'BW1' (logical uint8 [11381, 15406]), 'BW2' (logical uint8 [11381, 15406]),
  'maskedImage1' (uint8 [11381, 15406]), 'maskedImage2' (uint8 [11381, 15406])
  ```

  Which of them are the annotation is the dataset's to say (its record, its scripts' `save(...)` lines). A
  variable that is not flagged `logical` is rarely a mask. No other tool is needed to see the names.
- **What a named variable must be.** A real numeric array (`double`, `single`, `int8` to `uint64`, logical or
  not) with two dimensions, the same size for every name, **holding only 0 and 1**. A char, cell, struct,
  sparse, complex or N-D variable, a missing name, a name given twice and variables of different sizes raise at
  open, each with the file's listing. A value other than 0 and 1 raises from the `read` that meets it, with
  the variable, the value and its row and column: an image or a label of several ids is not turned into a mask
  by taking its nonzero pixels.
- **Axes.** Rows are `y`, columns `x`: element `(r, c)` of the MATLAB matrices is pixel `[r, c]`. The array's
  shape is the variables' `(rows, columns)`.
- **Values and dtype.** `uint8`, 0 or 1, whatever class the variables are stored in. Not instance ids: where
  two variables overlap a pixel belongs to both, and the union says only that it is annotated.
- **Open.** `open_array` reads the file's header and the start of every top-level element (its 8-byte tag and
  up to 4096 bytes after it, of which at most 4096 bytes are inflated): enough for each variable's name, class
  and size, so nothing of any variable's data is decoded. Through `io`'s 1 MiB blocks that is one block per
  variable, not the file.
- **Read.** The first `read` gets the bytes of the named variables, each in one `io` read and once: variables
  that are not named (often the larger part of the file, a copy of the image) are never fetched. A MAT-file
  stores a matrix column after column in one zlib stream, so a region costs the columns before it: `read`
  inflates every named variable up to the last column the region asks for (in steps of 16 MiB, so up to that
  much further), ORs it into the union and keeps both the union and each stream's position. A later region to
  the left costs nothing, one to the right continues the streams, and no byte is fetched or inflated twice.
  The union is one `uint8` per pixel in memory, however many variables are named; pages of columns not yet
  decoded are not touched.
- **Access:** `plane`. Any region costs part of the one plane, and what was decoded is kept.
- **Voxel size:** `None`; a MAT-file has no calibration.
- A file that cannot be read by range (a deflated zip member, a server that ignores `Range`) is staged whole
  with `io.fetch` and read from there in the same way.

## Known limits

- Little-endian files only (endian indicator `IM`). A big-endian file (`MI`) raises at open: none was at hand
  to test against.
- Top-level 2-D variables only: a mask inside a struct or cell, or a `(rows, columns, n)` stack of masks, is
  not found by name or is refused with its size.
- Masks whose values are not 0 and 1 (0/255, or a label image) are refused, not thresholded.
- The values are checked as they are decoded: a named variable with a wrong value in columns that no read
  reaches is not noticed, and neither is damage after the last named variable's data.
- An uncompressed (`-v6`) variable is read like a compressed one, from its start up to the last column asked
  for, although its columns could be taken by range.
- One file per array, so no `z`: a set of files is one entry per file (each paired with its own raw).

## Example

`examples/zenodo-4064835-glass-fibre-composite-sem-bundles.yaml`: two stitched backscatter SEM mosaics of
glass-fibre composite cross-sections (single-page `uint16` TIFFs, read by `tiff-series-glob`) and one MAT-file
per mosaic with the fibre bundles outlined by hand, one logical variable per bundle, all on the mosaic's grid.
Both files are `MATLAB 5.0 MAT-file, Platform: PCWIN64`, every variable compressed.

| file | size | variables (file order) | bound |
| --- | --- | --- | --- |
| `Case2Vf.mat` | 101,516,725 B | `BW`, `BW1`, `BW2` (logical uint8), `maskedImage1`, `maskedImage2` (uint8), all 11381x15406 | `keys: [BW1, BW2]` on the Case 2 mosaic |
| `Case1Vf.mat` | 72,790,299 B | `BW`, `BW1` .. `BW8` (logical uint8), `maskedImage1` .. `maskedImage8` (uint8), all 7559x41693 | `keys: [BW1 .. BW8]` on the Case 1 mosaic |

`BW` is an automatic binarisation of the whole image (the scripts compute `sum(BWn.*BW)/sum(BWn)`, the fibre
fraction inside bundle n) and `maskedImageN` are image pixels; neither is a bundle mask and neither is named.

What was checked on the two files, through the snippet:

- `harness smoke` on the binding: ok, labels `[11381, 15406]` and `[7559, 41693]` `uint8` on their raws' grids.
- The whole union of each file equals the OR of its named variables, each decoded separately in the plainest
  way (the whole element inflated at once). Values are 0 and 1 in every named variable.
- Case 2: `BW1` 69,530,909 and `BW2` 71,840,992 pixels, none in both; the union is 80.6% of the image (two
  large bundles, rows 320 to 10523, columns 20 to 15385).
- Case 1: eight bundles of 5.2 to 6.7 million pixels each, 9 pixels in more than one variable; the union is
  14.8% of the image and lies in rows 1342 to 6914, columns 7618 to 18693, so the central 1024x1024 holds none.
- Rows are y, on the Case 2 mosaic: in three 768x768 patches on an edge of the mask the raw's mean is 18,319,
  15,116 and 10,788 under the mask and 7,018, 6,668 and 4,210 outside it, and drawn over the raw the mask's
  edge runs along the edge of the fibre bundle. The Case 1 mosaic was not read for this (an 810 MB LZW page
  that is read whole): there the shapes agree, `[7559, 41693]`, which a transposed mask would not fit.
- Bytes: opening costs at most one 1 MiB block per variable (4 MiB and 17 MiB); the named variables' data is
  1.4 MiB (Case 2) and 9.3 MiB (Case 1) of files of 101.5 MB and 72.8 MB. A 256x256 patch at the centre
  inflated 57% and 53% of each named variable; the rest of the plane then took 1 s and 3 s.

The snippet's own reading of the format was tested with MAT-files written for the purpose (compressed and not,
plain urls, stored and deflated zip members, a server without Range, narrowed and wide storage types, a small
data element, variables of other classes between the named ones, regions in any order, and the refusals above);
those tests are not part of the snippet directory. The example binding's `snippets_commit` is the commit before
this snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a
commit that contains the snippet.
