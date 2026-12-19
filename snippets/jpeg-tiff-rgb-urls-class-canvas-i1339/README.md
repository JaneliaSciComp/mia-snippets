# jpeg-tiff-rgb-urls-class-canvas-i1339

Reads loose RGB pictures that **each have a url of their own** as one `zcyx` array with one file per z plane;
and, with `class_id`, the **class of those pictures** as a label on the same planes. It is for a collection that
the other picture snippets cannot bind:

- the files are separate files with **no archive and no directory index** on their host, each at a url that does
  not hold its name (the files of a Figshare article, `https://ndownloader.figshare.com/files/<file id>`), so no
  glob url can stand for them and the binding names every file;
- the pictures **differ in size**, so they are not one stack without a canvas;
- the annotation is an image-level class, not a mask; and
- **not every file is what its name says**: of the 790 files named `.jpg` in the article this was written for,
  91 are TIFFs.

z has no spatial meaning: plane k is the k-th url, a picture of its own.

## URLs

One url per plane, the files themselves, in the order the binding lists them: **plane k is `urls[k]`**.

```
https://ndownloader.figshare.com/files/3392513
https://ndownloader.figshare.com/files/3392630
...
```

- Plain urls of one file each. No `::` (no zip member, no glob), no directory, and no url twice: the
  error says how many urls were not such urls and names them.
- **Where the urls come from** is the binding author's work, not the reader's. For a Figshare article they are
  the `download_url` of each file in the article's listing, `https://api.figshare.com/v2/articles/<id>` (a JSON
  object whose `files` are `{"id", "name", "size", "download_url", "computed_md5", "mimetype", ...}`, one per
  file, in one answer; `harness describe <that url> --text FILE` writes it out). The reader never asks that
  host: a binding's urls are on the record's hosts, and for such a record that is the download host alone. An
  earlier head of this snippet took the listing as its one url and was refused for the listing's host.
- The download host redirects each url to the storage host of the day, so the job must be allowed both
  (`ndownloader.figshare.com` and an `r2.cloudflarestorage.com` host for the example).
- A label takes its raw's urls, in the same order, so that plane k of both is the same file.

## What a file is

Each file is fetched whole when its plane is read (these are files of 1.6 kB to 753 kB, under one block of a
range read) and is read as what its **first bytes** say, whatever it is called:

- `FF D8`: a **JPEG**. Its frame header must state 8 bits and 3 components; the samples are R, G, B as the
  decoder (`imagecodecs.jpeg_decode`) gives them. An Exif orientation is not applied (the one file of the example
  that has one, `qualea_13.jpg`, states the normal one).
- `II*\0` or `MM\0*`: a **TIFF**. It must be one page of 8-bit RGB (photometric 2, 3 samples a pixel, planar
  configuration 1); the samples are the page's.
- anything else, and a JPEG or TIFF of another kind (grey, CMYK, 16 bits, several pages), raises when it is read,
  naming the plane, the url and what the file is, to be left out of the binding's urls.

In the example, 699 files are baseline JFIF JPEGs and 91 are uncompressed big-endian TIFFs that ImageJ 1.45s
wrote (`cecropia` 29, `myrcia` 31, `urochloa` 26, `syagrus` 4, `serjania` 1), all named `.jpg`; the listing gives
those 91 the `mimetype` `image/tiff`. All 790 were read and compared (see Tested on).

The files state no pixel size (`voxel_size_nm` is None): the JPEGs' JFIF densities are print densities (100 dpi
in 529 files, 300 dpi in 70, an aspect ratio without a unit in 100) and the TIFFs have no resolution tags.

## Params

- `canvas` (needed): `[height, width]` of every plane, at least the largest height and width among the array's
  files. A file sits unchanged at the top left of its plane and the rest is 0; nothing is cropped or resampled.
  **How to choose it:** bind without it once. Open then fetches every file of the array, reads its header and
  fails with what they are:
  `params.canvas is required: [height, width] of every plane; the 35 files of the array (35 jpeg, by their first
  bytes) are 65 to 216 pixels high and 63 to 213 wide, in 30 different sizes (height x width: 166x157 x2, ...);
  the tallest is plane 6 (https://ndownloader.figshare.com/files/3393032), 216x213, the widest plane 6
  (https://ndownloader.figshare.com/files/3393032), 216x213; the smallest canvas that holds them all is
  canvas: [216, 213]`.
  That costs a download of every file of the array, four at a time: about five minutes for the example's 790
  files (34 MB), which a later job finds in the cache. With `canvas`, open reads the first file's header only,
  and a file larger than the canvas raises when its plane is read, naming its plane, url and size.
  **Padding is what a crop sees**, so choose the arrays with the canvas: one canvas for all 790 files of the
  example is `[778, 819]`, of which the pictures fill 15% on average, and a crop of 256 there is mostly 0. One
  array per pollen type, each with its own canvas, is filled 61% on average (26% to 78% by type).
- `class_id` (optional): makes the array the **label**: one class id from 1 to 255, the class of every file of
  the array. Plane k is that id over the height x width of file k, read from its header, and 0 on the rest of
  the canvas. **How to choose it:** the urls do not say what a picture shows, so the snippet cannot offer the
  classes; they come from where the dataset states them. For a Figshare article that is the `name` beside each
  `download_url` in the listing (`anadenanthera_17.jpg`, `urochloa (4).jpg`: the class is the name without its
  ending and closing number). Bind **one raw and one label per class**: the raw with the urls of that class's
  files, the label with the same urls in the same order, the same `canvas`, and the class's id. A value that is
  not a whole number from 1 to 255 raises and says so.

## The arrays

| | axes | dtype | shape | values |
|---|---|---|---|---|
| without `class_id` | `zcyx` | uint8 | (urls, 3, canvas height, canvas width) | R, G, B of file k at the top left of plane k, 0 beyond |
| with `class_id` | `zyx` | uint8 | (urls, canvas height, canvas width) | the class id over file k's height x width, 0 beyond |

`access` is `plane`: a file per plane, decoded whole. The last plane read is kept, so the three channels and the
boxes of one picture cost one decoding. A label reads the file's header only, from the same cached file.

## Known limits

- The class is the picture's, painted over the whole picture: the background around a grain carries the id too,
  and the 0 beyond says where the plane holds no picture. It is not an outline.
- One class an array, stated by the binding. The snippet reads no file name, folder or table, and cannot check
  that a url is the file its binding takes it for: a binding's reasons say where each url and its class come
  from. An array of mixed classes is not a label this snippet gives; split it by class.
- Planes follow the urls as listed. The pictures are independent, so no order is claimed; this is no reader for
  a series.
- JPEGs of 3 components and 8 bits and one-page 8-bit RGB TIFFs only; nothing is converted.
- Every job asks the download host for each file's validators before it uses a cached file (`io`'s rule), so
  the first read of a plane costs a small request even when the file is cached.

## Tested on

`figshare-1525086-polen23e-savannah-pollen` (POLEN23E, Figshare article 1525086): 790 files, 34,447,734 B, 23
pollen types. `examples/figshare-1525086-polen23e-savannah-pollen.yaml` binds one raw and one label per type,
each with the urls of the type's files (all on `ndownloader.figshare.com`, the record's one host).

- `harness smoke` on the example, with the job allowed `ndownloader.figshare.com` and the storage host only
  (not `api.figshare.com`): ok, 23 raws and 23 labels, 901,823 bytes from an empty cache in 15 s.
- Every plane of every array was read through the loader and compared. Each url's bytes have the size and the
  md5 that the article's listing gives for it, and the listing's name for it has the type of the array it is
  bound in (so each label's `class_id` is its files' class); the 699 JPEGs equal `imagecodecs.jpeg_decode` of the
  same bytes, the 91 TIFFs their one strip read by hand from the offsets in their tags (no TIFF library); the
  padding is 0; each label plane is its class id over the picture's height x width and 0 beyond; boxes, a
  channel index and z ranges return what the whole plane holds there; each canvas is the largest height and
  width of its files, and is what the error without `canvas` states. The 790 urls of the listing are all bound,
  each in one raw.
- `harness crop --n 4`, then `harness verify` and `harness preview`: 4 crops made (3 draws rejected for
  overlap), 4 of 4 verified against a record that states its licence (the issue's record block states none,
  and `verify` then says so). They are 256 boxes of the two types with the largest canvases (faramea, croton):
  parts of grains, with 0 where a file is smaller than its canvas and the label's edge on the picture's edge.
- Synthetic files through the loader (19 tests, not part of this directory): JPEG and TIFF planes, the label,
  the urls' order, boxes and z ranges, and every error: no `canvas`, a canvas too small at open and at read, a
  `class_id` out of range, a param the snippet does not declare, no urls, a url twice, a zip member, a
  directory, and files that are grey, 16-bit, of two pages, not pictures or empty.
