# tiff-zstacks-deep-nested-zips-glob-i1461

Grey TIFF z stacks that lie in a zip inside a zip inside a zip, to any depth. Written for the OoCount training
data (Zenodo 11107007), which is four zips deep:

```
OoCount-Stardist.zip                              the url's zip (5.7 GB, read by range)
└─ OoCount-Stardist/Training Datasets.zip         deflated; the url's member, staged whole by io.fetch
   └─ Training Datasets/Vasa-Perinatal.zip        deflated; first name of params.inner
      └─ Vasa-Perinatal/Images.zip                deflated; second name of params.inner
         └─ Images/DFP3-VNr6-V_001.tif            deflated; params.member
```

## What it reads

- **The url** is `<outer zip url>::<zip member>`: the one zip `io` reaches. A stored member is read by range; a
  deflated one is staged whole with `io.fetch` (inflated and CRC-checked by the harness), which is a cache hit once
  a fetch job has staged it. A plain `<zip url>` works too.
- **`inner`** names the zips below it, one inside the other, each by its full name in the zip that holds it, joined
  by `::`. The same names may follow in the url after further `::`, but `harness fetch` and `io` take a url with
  one `::`, so a binding keeps them in `inner`.
- **`member`** is the full name of one TIFF in the innermost zip, or a glob over its TIFFs (`fnmatch`; `*` crosses
  `/`). macOS sidecars (`__MACOSX/`, `._*`, `.DS_Store`) never match and are not listed.
- A file is a grey stack with a page per plane: plain multi-page, tifffile "shaped", ImageJ (either byte order) or
  OME, pages uncompressed or compressed (deflate/zlib, LZW ...: tifffile + imagecodecs). **One file is `zyx`**,
  its pages in file order. **Several files are their planes end to end along z**, files in name order (ordered by
  the file name without folders when `partner` is set), so every plane is one whole page of one file. The dtype is
  the files' own, signed and unsigned label ids included; all files of one array have one page size and dtype.
- **`voxel_size_nm`** is what the first file says: OME `PhysicalSize*`, or ImageJ `unit` + `spacing` with
  X/YResolution; `None` for a file without calibration (a tifffile "shaped" stack).
- **`access`** is `file`, unless every level down to the TIFF is stored and the url is read by range (`plane`).

## Choosing the params without any other tool

Each param's choices come from this snippet's own errors, which `harness smoke` prints:

1. Bind the url with no params. The error lists what the url's zip holds: per folder the file counts by extension,
   their bytes and first names, and **the zips in it**. If TIFFs are listed, go to 3.
2. Put the zip to look into in `inner` (append `::<name>` for each further level) and run again, until the listing
   shows TIFFs.
3. Set `member` to a name or a glob. If the matched files differ in page size or dtype the error lists each
   `<height>x<width> <dtype>` with its file and plane counts and first names: set `size` to one of them, narrow
   the glob, or bind one file per array.
4. Images and masks kept as equally named files in two folders or two zips: give each array `partner`, the other
   side as `<zips below the url's zip>::<name or glob>`. Each side then keeps only the files whose name (folders
   dropped) the other side has too, in the same order. The harness still compares the two shapes.

Whether masks are instance ids is a question for `harness describe --binding` (it reads the arrays through this
snippet); nothing here depends on `harness describe`'s format parsers.

## How deflated levels are read

Nothing may be written beside `io`'s staging, and a deflate stream cannot be entered in the middle. Every deflated
member on the way, a zip or the TIFF, is therefore a seekable file made in memory over the level above: the pass
that is furthest keeps a copy of zlib's inflater state every 4 MiB of inflated bytes (at most 1024 per member), and
a read starts from the kept state before the bytes it needs. A plane costs its own bytes plus at most one such
step per level; neither a zip of several GB nor a TIFF is ever held in memory, packed or inflated. The first pass
to reach a member's end checks its length and CRC-32 against the zip's directory entry.

A zip's directory is at its end, so opening a deflated zip is one pass over it, and tifffile's walk over a TIFF's
IFDs is one pass over that file. What a process opened it keeps (directories, kept states, open TIFFs), so the
arrays of a binding that share zips or files pass over them once per job. Kept states take about 40 kB each.

## Limits

- Grey stacks only: a file whose series has a channel, sample or time axis is refused with its axes and shape.
- A page per plane: an ImageJ stack over 4 GiB (one IFD for all planes) is refused.
- Several files in one array are planes end to end, not one volume: z is continuous only within a file, the
  boundaries are not marked, and the voxel size is the first file's. For crops with a depth along z, bind one file
  per array.
- `partner` pairs by equal file names. Masks named differently from their images are bound one file per array.
- Zip members must be stored or deflated (no deflate64, bzip2, encryption).
- The staging of the url's member is `io.fetch`'s: a deflated member is fetched whole, whatever is read from it.
