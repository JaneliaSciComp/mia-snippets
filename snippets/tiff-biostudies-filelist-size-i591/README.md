# tiff-biostudies-filelist-size-i591

Reads single-page TIFF files that a BioStudies JSON file list names, **the files of one byte size**, one file per
z plane. A colour file's samples are kept as a `c` axis (`zcyx`); a file without samples gives `zyx`. Values are
returned as stored.

It is for a deposit whose images of different shapes lie mixed in the same folders, so that no folder and no
file name separates them. S-BIAD598 is 1,074 uncompressed SEM images of three kinds, mixed inside 15 of its 21
folders:

| size in bytes | files | page |
|---|---|---|
| 3934581 | 743 | 1024 x 1280 RGB |
| 15731061 | 329 | 2048 x 2560 RGB |
| 5247599 | 2 | 2048 x 2560 grey |

An uncompressed TIFF's size follows from its shape, and the deposit's file list gives every file's size. So one
binding entry per size reads each kind as its own array, from one fetch of the list (1.4 MB), without a walk of
the folders or a header read per file. `image-tiles-glob-krokicki-344` reads the same files but needs a glob that
separates the kinds; `tiff-http-tree-glob-i514` walks the tree but wants one height and width and one sample.

## The url

Exactly one url: the file list, a JSON array of objects

```json
{"path": "SEM-dataset_…/images/TaraOceans-STEFI_St122/St122_0-sur_20-180__274-275/S122--…--L0001--i1.tif",
 "size": 3934581, "attributes": […], "type": "file"}
```

Only `path`, `size` and `type` are read. An entry whose `type` is not `file` (a directory) is left out; a file
entry without a string `path` and an integer `size`, a path that is not a plain relative path (`..`, a leading
`/`) and a path named twice fail at open. A document that is not such an array fails with what it is instead.

A file's url is `<base>/<path>`, the path percent-encoded. `base` is the list's own url up to and including its
last `/Files/`, the file folder of a BioStudies deposit, which is what the paths of its lists are relative to
(`…/S-BIAD598/Files/` here; the list itself lies one folder below). `params.base` names another folder, and is
needed for a list whose url has no `/Files/`.

## Params and how to choose them

None needs `harness describe`: run `harness smoke` on a binding without `size` and read the error.

- **`size`**: the byte size of the files to keep. Without it, when the kept files are of more than one size,
  open fails and lists every size (the 12 most frequent) with its number of files and its first path:

  ```
  ValueError: params.size is needed: the list's 1075 files are of 4 sizes in bytes: 3934581 (743 files, first
  SEM-dataset_…/St122_0-sur_20-180__274-275/S122--D0--SEM20--G100010214--L0001--i1.tif); 15731061 (329 files,
  first …L0012--i1.tif); 5247599 (2 files, first …L0651--i1.tif); 2916 (1 file, first
  SEM-dataset_…/1_metadata_column_definitions.tsv). One array holds the files of one size; bind one entry per size
  ```

  A size that no file has gets the same list. Bind one raw entry per size that holds images. Without `size`
  every kept file must be of one size.
- **`glob`**: an `fnmatch` pattern over each entry's whole `path`, as the list writes it (`*` crosses `/`), e.g.
  `SEM-dataset_Tara-Oceans_STEFI-experiment/images/*/*/*.tif`. It keeps the matching entries before `size`
  chooses among them: use it to leave out what is not an image, or to keep one folder. A glob that matches
  nothing fails with the list's first paths.
- **`count`**: the number of files (z planes) the params must keep, from the size error's counts or the record.
  Open fails on another number and names how many it kept and the first and last of them, so a changed list is
  noticed instead of shifting z.
- **`base`**: see above.

## The array

- The planes are the kept files in `path` order (plain string order). z is the position in that order: a counter
  of independent images here, not a depth. One kept file alone gives an array without z (`cyx` or `yx`).
- Axes, shape and dtype come from the first file's header: `YXS` (and `SYX`, samples stored as planes) gives
  `c`, `y`, `x` with every sample kept in file order; `YX` gives `y`, `x`. No sample is dropped or averaged, and
  no palette is applied.
- `voxel_size_nm` is `None`: the resolution tags of a plain TIFF are a print size (these files say 0/3937).
- `open_array` reads the list and the first file's header. `read` opens the files it needs.

**Every file is checked when it is opened**, at open for the first and at `read` for the others:

1. its size is the size the list gives (the size is how it was chosen);
2. it starts as a TIFF and holds exactly one page, `YX`, `YXS` or `SYX`;
3. every strip or tile lies inside the file;
4. its axes, shape and dtype are the first file's. Two shapes can share a byte size (40 x 50 and 50 x 40), so a
   size does not prove a kind. The error names the file, both shapes and the size, and `glob` can then keep the
   paths of one kind.

Each failure is a `ValueError` that names the url.

**Rows come from the strips that hold them.** Where a page is plain strips with its samples together, a region
costs the strips of its rows: the rows' own bytes of an uncompressed strip (a 256-row box of a 2048 x 2560 RGB
file is 2 MB of its 15.7 MB, plus the first 1 MiB block for the header), the whole of a compressed strip.
`access` is `chunk` then, unless one compressed strip holds the whole page. Tiles, JPEG strips, samples stored
as planes and bit depths that are not whole bytes are decoded as a whole page by tifffile (`access: plane`).
The rows last read are kept, since the planes of a `c` axis are asked for one after another.

## Retries

As `tiff-series-glob-checked-i584`: on top of `io`'s own tries of each request, every step of this snippet that
makes requests (the list; one file's open, check and read) is tried again after 2, 4, 8, 16, 32, 64 and 64 s, 8
tries in all, when it fails with one of the client's transport errors (a timeout, a connection dropped or cut,
the `ProxyError` of a proxy that answers `502 Bad Gateway`), an HTTP 5xx, 429 or 408, or a body of the wrong
length. `ftp.ebi.ac.uk` answered 502 to about half the runs of earlier rounds. Anything else (a 404, the byte
cap, a host that is not allowed, a `ValueError` above) is raised at once. A step that still fails raises
`TransitFailure` with the url, the last error and the time spent.

## Limits

- Size chooses a kind only where files of one kind have one size: uncompressed files written by one program.
  Compressed files have a size each; this snippet then reads them only one file per entry or by a `glob` over
  files that happen to agree, and another snippet fits better.
- One list per array, and JSON only: the TSV form of a file list is not read.
- The list's `attributes` (here one taxon per image) are not read: they are not an array on the image grid.
- A file whose size differs from the list's is refused, not read: fix the binding when the deposit changed.
- The files of an array are not all opened at open, so a file of another shape under the same size is found
  when it is first read, with the error of point 4.

## Tested on

`s-biad598-tara-oceans-marquesas-protists-sem` (`examples/`), three raw entries on the one list url:

- `harness smoke`: ok, shapes `[743, 3, 1024, 1280]`, `[329, 3, 2048, 2560]`, `[2, 2048, 2560]`, 4.5 MB fetched.
- `harness describe --binding … --planes 4`: ok on all three arrays (`zcyx`, `zcyx`, `zyx`, uint8, access
  `chunk`); middle planes measure 0..255, 39..255 and 40..246.
- `harness crop --n 8`: 8 crops from arrays 0 and 1, no rejection, 31 MB fetched.
- Read through the snippet and compared with plain downloads, whole plane and a 256 x 256 box per channel:
  `…/St125_0-sur_5-20__031/S125--D0--SEM5--G100010625--L0713--i1.tif` is plane 645 of the 1024 x 1280 array,
  then `…L0749--i1.tif` (15731061 bytes, the file that stopped an earlier round's crop job) is plane 274 of the
  2048 x 2560 RGB array, and `…L0746--i1.tif` is plane 1 of the grey array; all equal, and the three samples of
  both colour files differ.
