# jpeg-tiff-figshare-article-class-canvas-i1339

Reads the loose RGB pictures of a **Figshare article**, found through the article's own JSON document, as one
`zcyx` array with one file per z plane; and, with `classes`, the **class that each file's name starts with** as a
label on the same planes. It is for a collection that the other picture snippets cannot bind:

- the files are separate files of an article, with **no archive and no directory index**, each at a url that does
  not hold its name (`https://ndownloader.figshare.com/files/<file id>`), so no glob url can stand for them;
- the pictures **differ in size**, so they are not one stack without a canvas;
- the annotation is an image-level class given by the file name, not a mask; and
- **not every file is what its name says**: of the 790 files named `.jpg` in the article this was written for,
  91 are TIFFs.

z has no spatial meaning: plane k is the k-th file of the sorted names, a picture of its own.

## URL

One url per array, the **article document** of the Figshare API:

```
https://api.figshare.com/v2/articles/<article id>
https://api.figshare.com/v2/articles/<article id>/versions/<version>
```

It is a JSON object whose `files` are `{"id", "name", "size", "download_url", "computed_md5", "mimetype", ...}`,
one per file of the article, all in one answer (223 kB for the example's 790 files). The API host answers a
request that carries Range with the whole document, so it is staged whole with `io.fetch` and cached by `io`:
the other arrays of a binding cost no more network for it.

- Only `name` and `download_url` are read. A file's bytes come from its `download_url`, which redirects to the
  storage host of the day; the job must be allowed the API host, the download host and that storage host
  (`api.figshare.com`, `ndownloader.figshare.com` and an `r2.cloudflarestorage.com` host for the example).
- `/versions/<version>` reads that version of the article, so a later version cannot change the files a binding
  was tested on. Without it the API answers for the latest version. Both were read for the example (version 1 is
  the only one) and list the same 790 files.
- The document is the listing, and nothing is paged: an article whose document should list fewer files than the
  article holds is noticed by `count`. The API's other listing, `/v2/articles/<id>/files`, is a JSON list of 10
  files a page unless `page_size` says otherwise, and is not read: a page looks like a whole article and is not.
- An article's `folder_structure` is not read: a file is known by its `name` alone (the example has no folders).
  Two files of one name are both planes, in the order of their urls.

## What a file is

Each file is fetched whole when its plane is read (these are files of 1.6 kB to 753 kB, under one block of a
range read) and is read as what its **first bytes** say, whatever its name and the listing's `mimetype`:

- `FF D8`: a **JPEG**. Its frame header must state 8 bits and 3 components; the samples are R, G, B as the
  decoder (`imagecodecs.jpeg_decode`) gives them. An Exif orientation is not applied (the one file of the example
  that has one, `qualea_13.jpg`, states the normal one).
- `II*\0` or `MM\0*`: a **TIFF**. It must be one page of 8-bit RGB (photometric 2, 3 samples a pixel, planar
  configuration 1); the samples are the page's.
- anything else, and a JPEG or TIFF of another kind (grey, CMYK, 16 bits, several pages), raises when it is read,
  naming the file and what it is, to be left out with a narrower `glob`.

In the example, 699 files are baseline JFIF JPEGs and 91 are uncompressed big-endian TIFFs that ImageJ 1.45s
wrote (`cecropia` 29, `myrcia` 31, `urochloa` 26, `syagrus` 4, `serjania` 1), all named `.jpg`; the listing gives
those 91 the `mimetype` `image/tiff`. All 790 were read and compared (see Tested on).

The files state no pixel size (`voxel_size_nm` is None): the JPEGs' JFIF densities are print densities (100 dpi
in 529 files, 300 dpi in 70, an aspect ratio without a unit in 100) and the TIFFs have no resolution tags.

## Params

- `glob` (needed): an `fnmatch` pattern over the **whole name** of a file, case-sensitive. `*.jpg` takes every
  file so named, `urochloa (*).jpg` those of one prefix (a space and round brackets stand for themselves). The
  matching files, sorted by name, are the planes. **How to choose it:** bind without it once. The error lists the
  article's name endings and its name prefixes (the first 60), each with its number of files:
  `the article lists 790 files, e.g. anadenanthera_16.jpg, ...; their name endings: jpg x790; their name prefixes
  (...), each with its number of files: anadenanthera x20, arecaceae x35, ..., urochloa x35`. A glob that matches
  nothing and a wrong `count` give the same list.
- `canvas` (needed): `[height, width]` of every plane, at least the largest height and width among the array's
  files. A file sits unchanged at the top left of its plane and the rest is 0; nothing is cropped or resampled.
  **How to choose it:** bind without it once. Open then fetches every file the glob matches, reads its header
  and fails with what they are:
  `the 35 files of the array (35 jpeg, by their first bytes) are 65 to 216 pixels high and 63 to 213 wide, in 30
  different sizes (height x width: 166x157 x2, ...); the tallest is mimosa_07.jpg (216x213), the widest
  mimosa_07.jpg (216x213); the smallest canvas that holds them all is canvas: [216, 213]`.
  That costs a download of every matched file, four at a time: about five minutes for the example's 790 files
  (34 MB), which a later job finds in the cache. With `canvas`, open reads the first file's header only, and a
  file larger than the canvas raises when its plane is read, naming the file and its size.
  **Padding is what a crop sees**, so choose the glob with the canvas: one canvas for all 790 files of the
  example is `[778, 819]`, of which the pictures fill 15% on average, and a crop of 256 there is mostly 0. One
  array per name prefix, each with its own canvas, is filled 61% on average (26% to 78% by prefix).
- `count` (optional): the number of planes the array must have, i.e. the files the glob matches. Open fails on
  another number, so an article whose listing changed is noticed instead of shifting z. Smoke's `shapes` and the
  errors above give the number.
- `classes` (optional): makes the array the **label**. A mapping of name prefixes to class ids from 1 to 255,
  e.g. `{anadenanthera: 1, arecaceae: 2}`. The prefix of a file is its name without the ending and without the
  number that closes it, written `_<digits>` or ` (<digits>)`: `anadenanthera` for `anadenanthera_17.jpg`,
  `urochloa` for `urochloa (4).jpg`. A name that closes with no such number is its own prefix. Plane k is the id
  of file k's prefix over the height x width of file k, read from its header, and 0 on the rest of the canvas.
  **How to choose it:** bind with an empty mapping (`classes: {}`) or with the classes you know. Every prefix
  among the array's files needs an id, and every name in the mapping must be a prefix of some file of the
  article, so one mapping can be given on every label of a dataset and a misspelt name (`eucalyptus` for the
  files' `eucalipto`) is noticed. Otherwise open fails with the prefixes of the array's files, each with its
  number of files, and with those of the whole article where they differ. Give the label its raw's `urls`,
  `glob`, `canvas` and `count`, so that plane k of both is the same file.

## The arrays

| | axes | dtype | shape | values |
|---|---|---|---|---|
| without `classes` | `zcyx` | uint8 | (files, 3, canvas height, canvas width) | R, G, B of file k at the top left of plane k, 0 beyond |
| with `classes` | `zyx` | uint8 | (files, canvas height, canvas width) | the class id of file k over its height x width, 0 beyond |

`access` is `plane`: a file per plane, decoded whole. The last plane read is kept, so the three channels and the
boxes of one picture cost one decoding. A label reads the file's header only, from the same cached file.

## Known limits

- The class is the picture's, painted over the whole picture: the background around a grain carries the id too,
  and the 0 beyond says where the plane holds no picture. It is not an outline.
- One class a file, from its name. A name that carries its class elsewhere (a folder, a table) is not read.
- Planes follow the names sorted as text (`urochloa (1).jpg`, `urochloa (10).jpg`, `urochloa (11).jpg`, ...).
  The pictures are independent, so no order is claimed; this is no reader for a series.
- JPEGs of 3 components and 8 bits and one-page 8-bit RGB TIFFs only; nothing is converted.
- Every job asks the download host for each file's validators before it uses a cached file (`io`'s rule), so
  the first read of a plane costs a small request even when the file is cached: reading all 790 planes from
  the cache took about five minutes.

## Tested on

`figshare-1525086-polen23e-savannah-pollen` (POLEN23E, Figshare article 1525086): 790 files, 34,447,734 B, 23
pollen types. `examples/figshare-1525086-polen23e-savannah-pollen.yaml` binds one raw and one label per type.

- `harness smoke` on the example: ok, 23 raws and 23 labels, 1,356,937 bytes from an empty cache in 16 s.
- Every plane of every array was read through the loader and compared: the 699 JPEGs with
  `imagecodecs.jpeg_decode` of the same bytes, the 91 TIFFs with their one strip read by hand from the offsets in
  their tags (no TIFF library); the padding is 0; each label plane is its class id over the picture's height x
  width and 0 beyond; boxes, a channel index and z ranges return what the whole plane holds there; and each
  canvas is the largest height and width of its files.
- `harness crop --n 4`, then `harness preview`: 4 crops made (1 draw rejected for content, 2 for overlap).
  They are 256 boxes of the two types with the largest canvases (faramea, croton): parts of grains, with 0
  where a file is smaller than its canvas and the label's edge on the picture's edge. Four planes (two
  JPEGs, two TIFFs) were also written out in colour and looked at: brown grains on the blue-grey
  background of the brightfield, alike in both kinds of file.
- The errors quoted above are the snippet's, from smoke runs without `glob`, without `canvas`, with a wrong
  `count`, with a canvas too small, and with `classes` empty, incomplete and misspelt.
