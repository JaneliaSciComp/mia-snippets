# tiff-particleposition-txt-i409

Reads one single-page grey **TIFF** as `yx`, and, as its label form, the **`particleposition` text** written for
that image: the annotation files of the Mendeley *TEM virus dataset* (`x4dwwfwtw3`, Matuszewski & Sintorn), where
each virus particle is marked by its approximate centre, "a single point for isolated spherical particles or a
centerline in case of clustered viruses [...] or elongated virus" (the dataset's description).

```
image size
1376;1032            width;height of the image the positions were marked on
particleposition     one block per particle, in file order
801;602              x;y in pixels of that image: x is the column, y the row
particleposition
412;230              several lines in one block: the vertices of a centreline, in order
455;251
470;302
```

The first block above is the whole of the one file this snippet was tested on. The second is how the record and
the dataset's description give a centreline; **no file with one was read** (see Known limits).

The dataset's files have no names in their URLs (`https://<bucket>.s3.../<uuid>`), so the urls are told apart by
their **first bytes**: a TIFF starts with `II*\0`, `MM\0*` or the BigTIFF forms; anything else is taken as the
text. Their order in `urls` does not matter. A url may also be a zip member (`<zip url>::<member>`).

## Image form: `urls: [<the TIFF>]`, no params

- **What is read.** `series[0]` of the TIFF (tifffile), which must be one page with axes `YX` (size-1 axes
  aside). A stack, an RGB page or a channel axis raises with the axes and shape the file has. Values and dtype
  are the file's own.
- **Region reads.** A page whose rows lie in the file one after the other as they are (uncompressed, no
  predictor: these files, one strip of 1,420,032 bytes) is read by row: `read` takes the bytes of the rows it is
  asked for and cuts the columns. Any other page (PackBits, deflate, separate tiles) is decoded once, on the first
  `read`, and kept.
- **Access.** `plane` by range requests; `file` when the file had to be staged whole (`NeedsFetch`: a deflated
  zip member, a server without Range).
- **Voxel size.** `pixelsizex` / `pixelsizey` of the Olympus SIS header (TIFF tag 33560, written by analySIS /
  iTEM; metres) as nm; `None` when the file has no such header. For the test image the header says
  7.231684920690032e-10 m, which is the `Xscale;0,723168492069003` of the image's `tags/1070.tif_tags.csv`. That
  csv is not read: the TIFF says the same itself.

## Label form: `urls: [<the TIFF>, <its particleposition text>]`

The text holds coordinates only, so the TIFF's header gives the label its shape and voxel size; no pixel of the
TIFF is decoded. (`io` reads in 1 MiB blocks and these TIFFs keep their directory after the pixels, so the header
of the 1.4 MB test image costs the whole file all the same, once for the raw and its label.) The text (at most 1 MiB; the dataset's are 45 to 2,130 bytes) is read and checked at open.

- **Pair check.** `image size` must be the TIFF's width and height, else open raises with both: the two files
  are not a pair. Nothing else ties a text to its image; in the dataset `<n>.tif` goes with
  `particle_positions/<n>_particlepositions.txt` of the same folder, which the binding's `reasons` state.
- **Result.** `yx` `uint16`, 0 where nothing is marked, else the particle's **1-based block number** (the k-th
  `particleposition` line is particle k). A block with one point marks the pixel that point names. A block with
  several marks the 8-connected line of pixels through its vertices in order (between two vertices, one pixel per
  step along the longer direction). Where two particles' marks meet, the later particle is kept. A block without
  any point keeps its number and marks nothing; a text without blocks is an all-zero label.
- **This is a points table, not masks.** A mark says where a particle's centre or centreline is, not which pixels
  the particle covers; 0 means "no mark here", not "no virus here".
- **Numbers.** Whole numbers in the file read; a decimal (with a point or a comma, as the dataset's tag files
  write them) is accepted and names the nearest pixel. Line ends may be LF or CRLF, blank lines are skipped, a
  UTF-8 byte order mark is dropped, and `image size` / `particleposition` are matched without regard to case.
  Any other line raises with its line number and text.
- **`origin`** (0 or 1, default 0). What the coordinates count from. The text does not say, and one pixel is
  far below what the image can show: in the test image the point 801;602 lies about 6 px from the centroid of
  the particle's bright core, which is about 100 px across. 0 is the default as a guess, not a finding: the
  text has the semicolon-separated form of the dataset's tag files, which a program with a comma-decimal locale
  wrote (`Xscale;0,723168492069003`), and such exports usually count pixels from 0, where MATLAB counts from 1.
  How it is chosen: leave it out. A point outside the image under the origin in use raises at open, with the
  file's range of x and y, and says whether every point fits under the other origin; only then set it, with the
  error as the reason. A file that fits neither was not marked on this grid.
- **`radius`** (0 to 64, default 0). With `r`, every pixel whose centre is within `r` pixels of a marked pixel
  is marked too (a disc about a point, a band 2r + 1 wide about a centreline), clipped at the image edge. The
  text states no particle size, so this is a drawing aid chosen in the binding, not the particle's extent.
- **`particles`.** The opened array also carries `particles`, per block `{id, kind, points, pixels}` with `kind`
  `point`, `centreline` or `empty`, `points` as (x, y) from the text and `pixels` as (row, col).
- **Access.** `plane`; the label is painted on the first `read` and costs no further bytes.

Errors that name what the files offer: urls that are not exactly one TIFF (each url with what it starts with),
a text that does not start with `image size` (its first line), a size that is not the TIFF's (both sizes), a
point outside the image (the point, the image size, the file's coordinate range, the other origin), `origin` or
`radius` given with the TIFF alone.

## Known limits

- **One annotation file was read**: `1070_particlepositions.txt` (46 bytes, one particle, one point). The
  record gives object URLs for this image only, and Mendeley's own download links
  (`data.mendeley.com/public-files/...`) answered this job's client with 403 and a Cloudflare challenge page,
  which was not worked around. So the centreline form, the 2048 x 2048 images of the second microscope (LEO with
  a Morada camera) and files with many particles are read as the record and the dataset's description give
  them, untested on real files. The format is checked strictly so that a file of another shape raises with its
  line instead of being misread.
- A binding covers one image per raw and label entry: image sizes and pixel sizes differ per image (1376 x 1032
  or 2048 x 2048; 0.26 to 5.57 nm by the dataset's page), and the URLs carry no names to glob.
- The virus class is the image's folder name in the dataset; it is not in either file and not in the label.
- A TIFF without the SIS header states no voxel size; the image's `tags/<n>.tif_tags.csv` (`Xscale`, `Yscale`)
  is not read.
- Centreline vertices are joined by straight lines, as a drawn polyline; nothing in the text says a curve is
  meant. A centreline of two points (an oval particle, by the dataset's description) is drawn as its line,
  not replaced by the midpoint the dataset's own patch code uses.
- The image form holds a decoded plane in memory only for a compressed page; the label form holds its painted
  plane (2 bytes per pixel).

## Example

`examples/mendeley-x4dwwfwtw3-tem-virus-benchmark.yaml`: `context_virus_RAW/train/CCHF/1070.tif` (1032 x 1376
`uint8`, 0.7232 nm per pixel from its SIS header) and its positions text, the record's `technical.sample.urls`.
The label is one pixel, id 1, at row 602, column 801; on the image that is inside the one virus particle of the
field, near its middle, while the transposed reading (row 801, column 602) is empty background. `harness smoke`
fetches 1,424,085 bytes (the TIFF and the 46-byte text). `harness crop --n 4` then `verify` pass on it (with
a record that states its licence; the issue's record block has none), two of the four crops aimed at the point.
The example's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
