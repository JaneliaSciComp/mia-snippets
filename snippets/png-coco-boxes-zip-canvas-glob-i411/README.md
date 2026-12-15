# png-coco-boxes-zip-canvas-glob-i411

Reads a zip of PNG images that **differ in height and width** as stacks on a canvas, one image per z plane, and
paints the `bbox` annotations of an MS COCO JSON on the same planes. Written for a set that has three things per
image: an RGB PNG, a grey class mask of the same file name in a parallel folder, and boxes in one COCO file. Each
is one array, and the three hold the same file in the same plane.

Other readers each do part of it. `png-zip-canvas-glob-i323` reads the images and the masks onto a canvas and has
no boxes; `svs-coco-boxes-i308` paints the boxes of one image per array; `png-coco-boxes-zip-i547` paints boxes
on a stack, one array per image size and no canvas, which a set of 1,139 different sizes cannot use. This snippet
differs in two ways:

- **Boxes on the canvas.** A box is painted on its image's plane and moved by the offset that centres the image.
- **Sizes without a header scan.** The height and width of every file come from the COCO file's `images[]`, or
  from the headers of a folder of small files with the same names (`sizes`), so `larger_than` and `oversize` can
  divide a set into size classes at open without a request per image. That matters on a host that limits
  requests (zenodo.org answers range requests with HTTP 429 beyond a few a minute).

## URLs

1. The zip, a plain url. Its members are chosen by `glob`, not by a `::<glob>` url, which raises: the harness
   fetches every binding url, and the zip is one download where a member glob is one request per file.
2. Optional, the COCO JSON: `<zip url>::<member>` (the whole member name) for a file inside a zip, or a plain url.
   It is needed for `boxes`, and with it every array takes its files' sizes from `images[]`. Give it to the
   images, to their masks and to the boxes alike.

## Params

- **`glob`** (needed by every array): an `fnmatch` pattern over the zip's member names (`*` also crosses `/`).
  Every match is one z plane, sorted by member name. Anchor it at one folder (`set/images/*.png`). Left out or
  matching nothing, the error lists the zip's folders as patterns with their file counts.
- **`canvas`** (needed): `[height, width]` of every plane. An image sits unchanged in the centre of its plane, at
  row `(height - h) // 2` and column `(width - w) // 2`; the rest of the plane is 0. Nothing is cropped or
  resampled. Left out, the error gives the number of files, the spread of their heights and widths and the
  smallest canvas that holds them all. A file larger than the canvas raises with the same figures.
- **`larger_than`** `[height, width]`: only the files that do not fit in it are in the array.
- **`oversize: skip`**: the files that do not fit the canvas are left out instead of raising.
  Together the two divide one glob into size classes with tight canvases: one array with `canvas: A` and
  `oversize: skip`, the next with `larger_than: A` and `canvas: B`, and so on. Choose the classes from the error
  of a binding without `canvas`.
- **`count`**: the number of planes the array must have. Open fails on another number and says the one it found,
  so the arrays that divide a glob can be added up, and a changed zip is noticed.
- **`boxes`**: `instance` or `semantic` makes the array the boxes instead of the PNGs (below). It needs the COCO
  JSON as second url; without one the error lists the zip's `.json` members.
- **`sizes`** (only without a COCO JSON): a pattern for PNGs whose headers state the sizes of the array's files,
  each by its file name without folders. For large images whose masks are small files of the same names and
  sizes: `sizes: set/masks/*.png` on the array of `set/images/*.png`.

None of these needs `harness describe`: the folder patterns, the sizes and the smallest canvas come from this
snippet's errors, and `harness list <zip url>` shows the member names.

## Where the sizes come from

| the array has | sizes come from | open reads |
|---|---|---|
| a COCO JSON (second url) | `images[]` `height` and `width`, by `file_name` without folders | the JSON, the first file's header |
| `sizes` | the PNG headers of the files that pattern matches, by file name | those headers, the first file's header |
| `larger_than`, `oversize` or no `canvas` | the files' own PNG headers | every file's header |
| none of these | nothing at open | the first file's header |

In the last case a file larger than the canvas is found when its plane is read, and the error then reads every
header to say what canvas holds them all. In the first two, `read` raises on a PNG whose header is not of the
size stated for it: the planes were chosen and the boxes placed by the stated size.

Headers are read in runs: members that lie within 1 MiB of each other in the zip share one range read of up to
32 MiB, so a folder of small masks costs a few requests. The harness reads by 1 MiB blocks, so the header of a
file that lies alone costs one block: a folder of 151 images of 14 MB each is 151 requests and 151 MiB, which
is what `sizes` avoids.

With a COCO JSON, every file that `glob` matches must be the `file_name` (without folders, so `./images/a.png`
is `a.png`) of exactly one `images[]` entry with a whole-number `id`, `height` and `width`; a file that is not
listed raises and is named, as do two matched files of one name. An `images[]` entry that no matched file has
is not in the array. The masks of a parallel folder are matched the same way, by their own file names.

## The arrays

- **PNGs** (no `boxes`): 8- or 16-bit grey (`zyx`) or RGB (`zcyx`, c = R, G, B), `uint8` or `uint16`, the values
  as stored: a class mask keeps its class ids. The first file's header gives the array's bit depth and samples,
  and every other file must agree. Palette, alpha, 1-, 2- and 4-bit PNGs raise, because the decoder would
  rescale or recolour them; so does a PNG that decodes with a sample its header does not announce (`tRNS`).
- **Boxes** (`boxes`): `zyx`, `uint16`, 0 where no box is.
  - `instance` fills each box with its 1-based number among its image's annotations, in `annotations[]` order.
    Numbers restart in every plane. `semantic` fills it with its `category_id`, which must be an id of
    `categories[]` in 1..65535; another raises and the error lists the categories.
  - A `bbox` is COCO's `[x, y, width, height]` in the image's pixels, x right and y down from the top left
    corner. It covers the pixels whose centre lies in it, which for whole numbers is rows `y .. y + height - 1`
    and columns `x .. x + width - 1`. It is then moved by the image's offset in the plane.
  - A box that reaches past its image is cut to it (boxes drawn around a cell at the image's edge). A box that
    keeps no pixel (no width or height, or wholly outside) raises and is named; no box is left out silently.
  - Boxes are painted largest first, so where two overlap the smaller one is on top, and of two equal boxes
    the later one in `annotations[]`. An overlapped pixel carries one value.
  - An image without annotations is an all-background plane. `segmentation`, `area`, `iscrowd` are not read.
  - Give the boxes the urls, `glob` (of the images), `canvas`, `larger_than`, `oversize` and `count` of the
    images' array: the same params choose the same files in the same order.
- **The labels are boxes, not outlines.** A filled rectangle says where a cell was marked, not what its shape
  is. Whether a binding may call that `instance` is a human's decision.
- **Access** `plane`. An image is decoded whole whatever the region, and the last plane built is kept, so the c
  planes of one image cost one fetch and one decode. A plane of boxes costs no bytes.
- **Voxel size** `None`: COCO states none and a PNG's `pHYs` chunk is a print density.

## Transport

The zip's directory is read by range (`io.open`); each PNG and the COCO file is one `io.fetch` of
`<zip>::<member>`, for which the harness asks for the member's own bytes in one request, inflates them, checks
the zip's CRC and keeps the file in the dataset cache. Where a server gives no range (`NeedsFetch`) the zip is
staged whole once and read from there, as it is in a job that has the zip in its cache.

## Limits

- A canvas pads: planes of a class whose files differ much in size are mostly 0 around small images. Size
  classes reduce that; they do not remove it.
- An array of images and an array of masks pair plane for plane only when both folders hold the same file names
  and the same params choose among them; `count` on both shows a folder with a file more. The sizes of a mask
  and its image are compared only through the source that states them (the COCO file or `sizes`).
- Interlaced PNGs decode, but nothing here was tested on one.

## Tested on

`zenodo-6014422-tiger-wsirois-breast-rois` (`examples/`): `roi-level-annotations.zip` (2.6 GB, Zenodo) with
1,879 RGB ROIs of 64x64 to 1253x1419 pixels, their class masks and 30,524 cell boxes in `tiger-coco.json`, and
151 larger ROIs (up to 5586x5922) with masks and no COCO file.
