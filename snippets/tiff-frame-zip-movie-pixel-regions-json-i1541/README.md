# tiff-frame-zip-movie-pixel-regions-json-i1541

Reads a **movie stored as one single-page grey TIFF per frame** as one array with a `t` axis, `tyx` (SPEC §2),
and the **regions drawn on that movie, a JSON list of pixel lists**, as instance ids on the same `tyx` grid.
One snippet reads both, because the regions file has neither an image size nor a time: its grid is the movie's.

Written for Zenodo 1659149, the CaImAn benchmark: nine two-photon calcium imaging movies, each a zip of frame
files, and the neurons that four labelers and their consensus marked on each.

| file | what it holds | array |
|---|---|---|
| `images_<id>.zip::image#####.tif` | one float32 frame, uncompressed, stored in the zip (YST: 3,000 of 200 × 256) | raw, `tyx` |
| `WEBSITE_basic.zip::WEBSITE/<id>/regions/consensus_regions.json`, `L1__regions.json` … `L4__regions.json` | a list, one `{"coordinates": [[row, col], ...]}` per neuron | label, `tyx` |

`images_YST.zip::image*.tif` is `tyx [3000, 200, 256] float32`, and its consensus regions are
`tyx [3000, 200, 256] uint16` with the ids 1..409.

## Urls

**Raw**: the frame files of **one** movie: a zip member glob, `<zip url>::image*.tif` (it takes globs:
`io.expand` resolves them), member urls or plain urls; several urls are taken together.

**Label**: **one** regions `.json` (a zip member or a plain url) and the frame files of the movie it was drawn
on, written as the raw writes them. Which url is the regions file is told by its name ending in `.json`; the
order of the urls does not matter.

```yaml
raw:
- snippet: tiff-frame-zip-movie-pixel-regions-json-i1541
  urls: ["https://zenodo.org/records/1659149/files/images_YST.zip::image*.tif"]
labels:
- snippet: tiff-frame-zip-movie-pixel-regions-json-i1541
  urls:
  - "https://zenodo.org/records/1659149/files/WEBSITE_basic.zip::WEBSITE/YST/regions/consensus_regions.json"
  - "https://zenodo.org/records/1659149/files/images_YST.zip::image*.tif"
  pairs_with: 0
```

There are no params, so nothing has to be looked up in a file before binding, and nothing needs
`harness describe`. Urls that do not fit are answered by `harness smoke`'s error, which says what is there:

- a glob that matches nothing lists the series its zip holds, the numbers of the file names written `#`
  (`image#.tif (3000 files)`);
- a `.json` without frame files says to add the movie's;
- two `.json` files are named: an array is the regions of one file, and each other file (another labeler) is
  its own label.

## The order of the frames

**Frames are ordered by the one number in which the names differ**, never by name as text: `image2` comes
before `image10`. The urls are cut into digits and the text between them; the text must be the same in every
url and exactly one number may vary. That number is the frame's number, and the opened array carries them as
`numbers`. For this dataset it is the 5-digit, 0-based frame index of `image#####.tif`: the record says the
frames form the movie in that order, `info.json`'s `dimensions[0]` is their count, and the dataset's
`python_read_data.py` takes them in the order of the zip's directory, which for YST is the same order.

The movie is **not presented**, with an error that says why, when the names do not give the order:

- the urls differ in something other than numbers (two folders under one glob): the error lists the series;
- two numbers vary (a plane and a frame; two zips): one movie per array;
- two files have the same number (`image1`, `image01`);
- the numbers leave gaps of different lengths (0, 1, 2, 4): the error lists the numbers without a file. A
  constant step (1, 3, 5, …) is a series.

## The frame files

A frame file is **one grey page `[y, x]`**, stored top row first; its type is the array's type (float32 here).
The first file's first IFD gives rows, columns and type at open. Every other file is checked when it is read:
a file with more than one page, or a page of another size, type or orientation, is refused with the frame and
its name, not presented as part of the movie. Colour pages and files that say they hold several pages (ImageJ
`images=`, a tifffile `shape`) are refused at open.

`voxel_size_nm` is taken from the first file where it states a length: ImageJ's `unit` with
`XResolution`/`YResolution`, or a resolution per centimetre. A resolution without a unit or per inch is not a
voxel size. These files state none, so it is `None`; the frame interval is not in the files either
(`info.json` has `rate-hz`), and time has no entry in `voxel_size_nm` anyway.

## The regions

The file is a bare JSON list. Entry `i` (1-based) is one region, `{"coordinates": [[row, col], ...]}`: every
pixel of it, 0-based, on the movie's `yx` grid. That is the dataset's own reading (`python_read_data.py`:
`mask[coor[0], coor[1]] = 1` on `dims = movie.shape[1:]`), and neurofinder's `regions.json` is the same.

- **Ids**: the pixels of entry `i` are painted with `i`; 0 is background. The type is uint16, uint32 for a
  list of more than 65,535 entries. The opened array has `regions`, the number of entries.
- **A pixel that several entries list** (neurons that overlap in the image) can hold one id. It keeps the id
  of **the entry with the fewest pixels**, the earlier one where two are the same size: a small neuron over a
  large one stays whole, and the large one keeps the rest of its shape. Nothing else is changed: no entry is
  dropped, merged or shrunk. The opened array counts such pixels as `shared_pixels` (of `labelled_pixels`) and
  names in `hidden` the ids that kept no pixel at all, because smaller entries cover them entirely. In the
  YST consensus 5,304 of 26,003 labelled pixels are listed by more than one of the 409 entries, and no id is
  hidden. A consumer that needs every neuron's full footprint needs the list itself; a label plane cannot hold
  it.
- **An entry without pixels** keeps its position, so the ids behind it are still their positions; it is named
  in `empty`.
- **Grid and time**: the file states neither. Rows and columns are the movie's (the first frame file's page),
  and the number of frames is the number of frame files. The mask is **static**: the regions are where each
  neuron is over the whole movie, so frame `t` of the label is the same plane for every `t`, and the label has
  exactly its raw's shape, which is what lets it pair with a `tyx` raw.
- **Refused, with what the file offers**: a document that is not a list (its type and keys are named); an
  entry that is not an object with `coordinates` (its keys are named: outlines such as `{"type", "points"}`
  are `roi-json-outlines-tiff-grid`'s); coordinates that are not pairs of whole numbers; pixels beyond the
  movie's rows and columns (their span is given, and whether they would fit with rows and columns exchanged,
  which this reader never does on its own).

## What a read costs

- **Open**: the zip's directory (once per zip and job), and the first frame file's header: a 30-byte local
  header and the block of the zip that holds the file. No frame is read, so a movie of 116,043 members and
  121.7 GB (`images_K53.zip`) opens from its directory. A label also reads its JSON whole (YST consensus:
  75 KB in the zip), parses it and paints the plane, once.
- **Raw read**: one frame (`t` is an index). That frame's file alone is opened and checked. Uncompressed pages
  whose rows lie one after the other, as here, are read as the byte range of the rows under the box;
  compressed pages by the strips or tiles under it. `access` is `chunk` then. A member that is deflated in the
  zip has no index, is fetched whole, and `access` is `plane`; so is a page that is one compressed strip.
- **Label read**: nothing is fetched; any box is cut from the painted plane. `access` is `plane`.

## Tested on

`examples/zenodo-1659149-caiman-two-photon-neuron-annotations.yaml`: the YST movie and its consensus regions.

## Limits

- One page per frame file, grey. A movie in one multi-page file, a volume per time point, or colour frames
  are other readers' layouts.
- One regions file per array, and one static plane: regions that change over time (a list per frame) are not
  this format.
- An instance mask holds one id per pixel; see above for what overlapping regions lose.
- Regions are taken as written, on the movie's full grid. A movie that was cropped or binned after its regions
  were drawn would not be noticed unless the pixels then fall outside it.
- It supersedes nothing. `tiff-single-plane-glob-i540`, `tiff-zip-staged-glob-krokicki-53` and
  `tiff-series-glob` open the same members as z planes (`zyx`); for a record with time this snippet is the
  reader of this layout.
