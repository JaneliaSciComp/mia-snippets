# jpeg-numbered-url-series-class-i1746

Reads 8-bit JPEGs that are **separate files numbered in their names** (`a_control_001.jpg`, `a_control_002.jpg`,
...) on a host that **lists no folder**, as one array with one file per z plane; and, with `classes`, the class
of each run of files as a label on the same planes.

Written for `github-taxol-image-classification-c6-glioma` (issue #1746): 438 grey phase-contrast JPEGs of
1200x1600 in four class folders of a GitHub repository, read at `raw.githubusercontent.com`. That host serves a
file by its path and nothing else: a folder's url is a 404, so `harness list` and a glob url cannot stand for the
files, GitHub's tree page (`github.com/<owner>/<repo>/tree/...`) is an HTML page without a length that `io.fetch`
does not take, and the repository holds no list of its files. The snippets that take plain urls take one per
file, and a binding of 438 urls (twice, with the labels) was too large for the match to write. Here a binding
names the 438 files with four urls and four numbers.

## URLs

Each url is the **first file of a run**: a plain file url whose name holds a number.

```
https://raw.githubusercontent.com/<owner>/<repo>/<commit>/data/a_control/a_control_001.jpg
```

File k of the run is that url with **the last number of its file name** counted up by k, written as wide as the
url writes it: `a_control_001.jpg`, `a_control_002.jpg`, ..., and `img_8.jpg`, `img_9.jpg`, `img_10.jpg` for a
number without leading zeros. Numbers earlier in the name, and in the folders, stay as they are
(`x20_well3_01.jpg` counts `01`). A query after the name is kept and not counted in.

- A run starts at the url's own number, whatever it is, and has **no gap**: the files are those of the next
  `counts` numbers. A numbering with holes is not one run; name the first file after each hole as a url of its
  own.
- Several urls are several runs, and the planes are the runs **in the urls' order**, not sorted: plane 0 is the
  first url's file, and the second run starts where the first ends. Two urls of one run raise.
- A zip member or a glob url raises: this snippet is for files that nothing lists.
- On GitHub, write the commit in place of the branch (`.../<commit>/data/...`, not `.../main/data/...`), so the
  files stay the ones that were tested.

## Params

| param | how it is chosen |
|---|---|
| `counts` | The number of files of each url's run, one per url in the urls' order: `[109, 109, 110, 110]`. From the record's file listing. **Bind without it and the error states it**: the snippet asks the host for the numbers after each url's (size requests, no bytes: lengths 1, 2, 4, ... until one is missing, then halving) and says `counts: [109, 109, 110, 110]` with the pattern of each run. With it, open asks the host that each run's last file is there and the next number is not, and fails with the same statement when either is wrong, so a run that grew or shrank is noticed instead of shifting z. |
| `classes` | Makes the array the **label**: one class id from 1 to 255 per url, in the urls' order, e.g. `[1, 2, 3, 4]` for four class folders. Two urls may share an id. Which class an id is comes from the record (the folder names and what its documents say of them) and goes into the binding's reasons. Give the label entry the same urls and `counts` as its raw. |

A `counts` or `classes` of the wrong length or kind raises with the urls it has to fit. Nothing here needs
`harness describe`.

## What it returns

**Pictures** (no `classes`): `uint8`, the stored samples as `imagecodecs.jpeg_decode` gives them, unchanged.

- Grey JPEGs (1 component) give `zyx`, `(files, height, width)`. 3-component JPEGs give `zcyx`,
  `(files, 3, height, width)`, R, G, B as c. Other JPEGs (12 bits, 4 components) raise at open.
- Height, width and components are read from the frame header (SOFn) of each url's file, by range, at open. The
  first files of the runs must agree, or open fails and states each one's size: bind one array per size then.
- Every other file is checked when it is read: one that decodes to another size or colour raises, naming its
  url and plane, and is never cut, padded or converted. A file that is not there (a gap in the run) raises the
  same way.
- An Exif orientation is not applied and not looked at: the planes are the stored pixels.
- `voxel_size_nm` is None: a JFIF density is a print size, not a pixel size.
- `access` is `plane`: a JPEG is one entropy-coded stream, so a box of a plane costs its file. `read` fetches
  the files of the planes it is asked for with `io.fetch` (cached by `io`), side by side for a range of z, and
  keeps the last decoded one.

**Label** (`classes`): `zyx`, `(files, height, width)`, `uint8`, also for colour pictures. Every pixel of plane k
is the class id of the run that file k belongs to; there is no background. It is an image-level class painted
over the picture, `segmentation_type: semantic`. `read` reads no picture and costs no network.

z has no spatial meaning: a plane is a picture of its own.

## Limits

- A run is counted, not listed: a file missing in the middle of a run is found when its plane is read, not at
  open (open asks for the run's first file, its last, and the number after its last).
- A job that cannot ask the host (a stage from the cache with no network) opens on the `counts` it was given
  without that check.
- Only the first file of each run is measured at open; the files of one array are taken to be of one size.
- The number that counts is the last one in the file name. A name whose running number is followed by another
  number (`img_001_x20.jpg`) is not read by this snippet.

## Tested on

`examples/github-taxol-image-classification-c6-glioma.yaml`: C6 glioma cells in phase contrast, 438 grey JPEGs
of 1200x1600 in `data/a_control` (109), `data/b_20nm` (109), `data/c_40nm` (110) and `data/d_100nm` (110) of
`taxol-image-classification/dataset` at commit `73e598899d7f75edd55e192d745297846b7ff50c`. One raw of 438 planes
and its treatment class as the label (1 to 4, in folder order).

Measured on 2026-12-26: the numbers of each folder run from 001 to its count without a gap (GitHub's tree page
of each folder), and the header of every one of the 438 files is a baseline JPEG (SOF0) of 1 component, 8 bits,
1200 rows of 1600, with a JFIF header, a JFXX thumbnail and no Exif. `harness smoke` on the example: ok, shapes
`[438, 1200, 1600]` for the raw and the label, 2.6 to 4.2 MB fetched (the four first files and the patch's); `harness crop --n 4` and `harness verify` wrote and
read four crops with their label.

`test_snippet.py` holds the tests (not loaded by the harness):

```
cd harness && pixi run python -m pytest ../snippets/jpeg-numbered-url-series-class-i1746/test_snippet.py
```
