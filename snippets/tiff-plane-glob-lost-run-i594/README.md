# tiff-plane-glob-lost-run-i594

Reads a series of grey single-page TIFF files, one file per z plane, as one `zyx` array, where some files have
**lost a run of their pixel bytes**. It was written for a zip of 480 uncompressed uint16 1792x1792 slices of a
tomogram (edinburgh-datashare-9192, `tomo_delta_*.tif`), six of which no other reader parses
(`TiffFileError: suspicious number of tags 34816`). Dropping the six would shift z against the 480-plane label
volume. Each of the six holds its whole plane but 256 pixels, so this snippet reads the plane from the file's
own bytes and hands out the 256 lost pixels as 0.

## The damage it reads

The files are written with the pixels first (offset 8) and the directory (IFD) after them. In a damaged file

- `lost` bytes of pixel data are missing at one place, and `foreign` bytes that are not the file's stand there
  (`foreign` ≤ `lost`);
- every byte after them, the directory included, lies `lost - foreign` bytes before its place. The header still
  names the directory's old offset, where tifffile finds strip tables and refuses them;
- the file kept its length: `lost - foreign` stray bytes end it.

```
good:     header | pixels ...................................... | directory, strip tables
damaged:  header | pixels ... | foreign | ... pixels (early) | directory, strip tables (early) | stray
                              ^ at
```

`params.damaged` names each such file with `at` (file offset of the first foreign byte), `foreign` and `lost`.
The file is read as its bytes put back in place: `[0, at)` as it lies, `lost` bytes of 0, then the bytes that
follow the foreign ones. That image has the file's length and its directory where the header points, and is
parsed as an ordinary TIFF. Every pixel the lost run touches reads 0, also one it holds a single byte of. The
foreign bytes and the stray tail are never handed out. Nothing is interpolated.

For the six files of the record the run is 512 bytes (256 pixels of one row) with 314 foreign bytes, so
`lost - foreign = 198`; it starts 198 bytes into a 512-byte block of the file and the foreign bytes end with
the block.

## What it reads

- **URLs.** Each url is a zip member glob `<zip url>::<pattern>`, a glob over an HTTP directory index
  `<dir url>/::<pattern>`, a zip member or a plain file (`fnmatch` syntax). This snippet takes globs: each is
  expanded with `io.expand`, its files sorted by name, and the urls are concatenated in binding order. Plane z
  is file z of that list. A glob that matches nothing and a file named twice raise.
- **Files.** A TIFF with one page of one sample per pixel, `MINISBLACK`, of unsigned, signed or float samples,
  series `YX`. A file named in `damaged` must store its pixels raw in one run (uncompressed strips in row
  order); the other files may be compressed or tiled, and are then decoded by tifffile a page at a time. A file
  of another height, width or dtype than the first raises when it is read, naming both.
- **Array.** Always `zyx`, also for one file; values as stored, in native byte order. `voxel_size_nm` is `None`
  (the resolution tags of such files are a print size, 72 dpi here); it comes from the record.
- **Access** is `plane`. A stored member or a plain file is read by range, the rows of the region only; a
  deflated member is staged whole (`io.fetch`), which is the case for the record's zips.

## Param

`damaged` (optional): `{file name: {at: N, foreign: N, lost: N}}`, the file name being the part of the url after
the last `/` (of the member name for a zip member). Without it every file is read as an ordinary TIFF.

```yaml
params:
  damaged:
    tomo_delta_id_456_capil2_S00034_to_S01444_FBP_ram-lak_freqscl_1.00_0011.tif: {at: 6288070, foreign: 314, lost: 512}
```

What is checked, and when:

- at open: each name is exactly one file of the array (the error lists the files), each entry has the three whole
  numbers, `at` ≥ 8, `lost` ≥ 1, 0 ≤ `foreign` ≤ `lost`;
- when the file is read: with the bytes put back, a directory lies where the header points (so
  `lost - foreign` is right; a wrong one raises with the distance found), the page has the first file's height,
  width and dtype, and the lost run lies inside the pixel data.

`at` and `foreign` themselves cannot be checked from the one file: a run put at the wrong place still gives a
directory in place, and the pixels between the true and the stated place would be read 198 bytes off. They are
the binding's statement, and its `reasons` say how they were found.

### A damaged file that is not named

raises when it is read, with its name first (the harness cuts errors to 300 characters) and the one number the
file itself gives:

```
tomo_delta_..._0196.tif: its TIFF directory lies 198 bytes before the offset its header gives, so 198 pixel
bytes are missing in front of it. Name the file in params.damaged with lost - foreign = 198 (README, 'Finding
the run') [<url>: TiffFileError: suspicious number of tags 34816; header offset 6422536, 6423238 bytes]
```

The directory is found by its form in the 64 KiB before the offset the header names (classic TIFF only): 1-100
tags in rising order, of known types, with ImageWidth, ImageLength and StripOffsets. A file with no directory
there either, or one that is not a TIFF, raises with its name and is not read.

### Finding the run

No tool of the harness is needed, only the bytes of the file and of the files before and after it in the series
(z-1 and z+1), which are almost the same image. With D = `lost - foreign` from the error above, and the pixel
stream starting at the strip offset of a good file (8 here):

1. compare the damaged file's pixel stream with the mean of its two neighbours twice: as it lies, and read D
   bytes later. Before the run the first fits and the second does not; after it the reverse. The place where
   the cumulated differences change over is the run, to within a row;
2. around that place, the foreign bytes are the pixels that fit neither way; `at` is the offset of the first,
   `foreign` their number in bytes, and `lost = foreign + D`.

For the record's six files (differences are mean absolute grey levels; "neighbours" is half the difference
between z-1 and z+1 over the same pixels):

| member | `at` | lost pixels (y, x) | before `at`: file / neighbours | after, put back / as it lies / neighbours | foreign values | neighbours there |
|---|---|---|---|---|---|---|
| `_0011` | 6288070 | 1754, 863-1118 | 294 / 283 | 25 / 65 / 17 | 11187-34489 | 4868-6669 |
| `_0109` | 6288070 | 1754, 863-1118 | 223 / 233 | 19 / 55 / 12 | 19500-50846 | 4940-6488 |
| `_0196` | 6025926 | 1681, 607-862 | 219 / 240 | 61 / 144 / 40 | 37790-47355 | 4728-6764 |
| `_0263` | 6288070 | 1754, 863-1118 | 215 / 243 | 19 / 56 / 12 | 37964-48966 | 4983-6558 |
| `_0361` | 6288070 | 1754, 863-1118 | 224 / 266 | 19 / 54 / 11 | 33110-45642 | 5026-6590 |
| `_0432` | 6288070 | 1754, 863-1118 | 244 / 261 | 22 / 47 / 14 | 34500-44732 | 5048-6858 |

In each, the 157 foreign pixels start right after a pixel that fits its neighbours and end right before one that
does, the directory found 198 bytes early is byte for byte a good member's, and the 99 stray pixels at the end
of the file are as bright as the foreign ones. The six planes hold no 0 of their own (minimum 1175), so the 256
zeros of each mark the lost run.

## Limits

- One run per file. A file with two damaged places is not described by `at`, `foreign`, `lost`.
- The lost pixels are 0, not missing: the Array has no mask. A consumer that must not see them takes the rows
  from the binding's `reasons`. They are 256 of 3.2 million pixels of a plane here, near the rim of the
  reconstructed disc.
- `foreign` > `lost` (a file that grew) and a damaged BigTIFF are not read; the search for a displaced
  directory covers classic TIFF and 64 KiB.
- A damaged file is found when it is read, not at open: `open_array` reads the first file only. `harness
  describe --binding ... --planes <number of files>` on the array bound as a label reads every file.
- No canvas, no skipping, no pairing by name: files of another size raise, and every file the urls stand for is
  a plane.
