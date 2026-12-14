# ome-zarr3-split-zip-i442

Reads one level array of an OME-Zarr 0.5 image (Zarr v3) whose store is a **split (multi-part) zip**: every
`zarr.json` and every chunk or shard is a member of an archive that is several files, `name.z01`, `name.z02`,
... and last `name.zip`. Written for issue 442 (the Extremely Brilliant Brain HiP-CT volume, S-BIAD1939), whose
store is nine parts of 2.46 TB in all. `ome-zarr3-zip-i330` reads the same kind of store from a zip of one part
and fails here with `BadZipFile: zipfiles that span multiple disks are not supported`;
`jpeg-split-zip-mask-pairs-krokicki-277` reads a split zip but presents JPEG members only.

## A split zip

The `.zip` of a split archive is not a zip on its own. It holds the archive's directory and the end of the data;
the members' bytes are in all the parts. The directory gives, for each member, the number of the part its local
header is in and the offset within that part, and a member's bytes run on into the next part where a part ends.
Python's `zipfile`, and with it `io.list`, `<zip>::<member>` urls and `harness list`, refuses such an archive.

This snippet parses the directory itself: the end record at the end of the last part, the zip64 locator and end
record (here the directory starts 261.8 GB into the last part), and the entries with their zip64 fields (sizes,
offsets and part numbers that do not fit their 16- and 32-bit fields). A member is then read by range, through
`io.open` of the part its header is in: 30 bytes of local header (its signature and name are checked against the
directory, which is what notices parts that are missing or out of order), then the bytes asked for, from the
next part too where the member crosses the end of its part. A zip of one part is read the same way.

## Urls and param

- **Urls.** The parts **in order**: `.z01`, `.z02`, ..., then the `.zip` that ends them. Plain file urls; a
  `::member` part raises (the array is chosen by `array`). How many parts there are is in the `.zip`: given too
  few, open raises with the number (`… is part 9 of a zip that is split into 9 parts, and 1 url was given. Give
  all 9 in order: the files beside it named .z01 to .z08, then this one`). The parts are listed as urls, not
  worked out from the `.zip`'s name, so that every file read is a bound url. For a zip of one part the one url is
  the zip.
- **`array`** (str or int): the directory, inside the zip, of the one Zarr v3 array to read: `0` is the full
  resolution of a multiscale image, `3` a coarser level, `img/0` an array in a group below the root.
  `<dir>/zarr.json` is taken too. **Left out, or naming no array, open raises and lists the zip's arrays** with
  the axes and shape as stored and the data type:

  ```
  params.array is missing: … Arrays in this zip: '0' (xyz [18709, 18709, 21517] uint16);
  '1' (xyz [9355, 9355, 10759] uint16); '2' (xyz [4678, 4678, 5380] uint16); … '8' (xyz [74, 74, 85] uint16)
  ```

  So one `harness smoke` with the urls and no param gives the choices; nothing needs `harness describe` or
  `harness list`, which cannot read a split zip. Naming a group raises with the arrays below it. A zip that
  holds exactly one array needs no `array`. One array per binding entry: to bind several levels, list the urls
  several times, each with its own `array`.

## What the array is

- **Array metadata** (`<array>/zarr.json`): `zarr_format` 3, `node_type` `array`, a `regular` chunk grid,
  `data_type` bool, (u)int8–64 or float16–64, `chunk_key_encoding` `default` or `v2` with either separator, no
  storage transformers. `codecs` is either one `sharding_indexed` (inner `codecs` as below; `index_codecs`
  `bytes` with or without `crc32c`; `index_location` `end` or `start`) or, without shards, `bytes` (either
  endian; the array reports the native one), then at most one of `blosc`, `zstd`, `gzip`, then at most `crc32c`.
  Anything else (`transpose`, nested sharding, other compressors) raises at open, naming what was found.
- **Axes and voxel size** come from the group one directory up (`<group>/zarr.json`,
  `attributes.ome.multiscales`; the unprefixed `attributes.multiscales` is read too): the entry whose `datasets`
  list the array's directory name gives the `axes` (names from `c z y x`, case-insensitive, distinct, one per
  dimension, with `y` and `x`) and the dataset's `scale` (times the multiscale's own, if it has one), converted
  to nm by each space axis's `unit` (`picometer` … `meter`). `voxel_size_nm` is `None` when a scale or a unit is
  missing. `translation` is not read. When no group lists the array, the array's own `dimension_names` are the
  axes, if they are such names, and there is no voxel size. An array with a time axis raises.
- **Axis order.** The array is **presented in the order c, z, y, x**, whatever order the store keeps its axes in.
  The EBB store keeps them as **x, y, z** (`shape` [18709, 18709, 21517], multiscales axes `x`, `y`, `z`), so the
  array presented is `zyx` (21517, 18709, 18709) and element `[z, y, x]` of it is element `[x, y, z]` of the
  store. Only the order of the axes changes; no value does. The names are the file's own: the snippet does not
  look at the pixels to decide which stored axis is which.
- **dtype** is the stored type in native byte order.
- **Access.** `chunk`. `open_array` reads the end of the last part (the directory, 453 kB here), the array's
  `zarr.json` and the group's, each with its 30-byte local header; no chunk. `read` then asks, for each shard
  the region touches, the member's local header and the shard's index (16 bytes per inner chunk and its
  `crc32c`, which is verified; up to 64 indexes are kept), and then **only the inner chunks the region touches**,
  each fetched and decoded whole. Up to 256 MiB of decoded chunks are kept per array, most recently used.
  Without shards the unit is the chunk member.
- **Missing chunks.** A chunk or shard the zip has no member for, and an inner chunk the shard index marks
  absent, were never written and read as `fill_value` (a number, or `NaN`/`Infinity`/`-Infinity`) without a
  request. Members that are no chunk key are never read: the EBB zip holds one leftover of the upload,
  `2/c/2/1/2.5105b6807dc945d097c885d45758444a.partial`, beside the shard `2/c/2/1/2` it is a copy of.
- **Deflated members.** The EBB zip stores every member. A member the zip deflates cannot be read by range: it
  is inflated whole (checked against the directory's length and CRC; the last one is kept), up to 1 GiB.

## Known limits

- **A crop costs whole inner chunks.** In the EBB store an inner chunk is 128×128×128 uint16 (4.2 MB decoded,
  about 1.5 MB as blosc-zstd) and the store is in x, y, z order, so a z plane cuts across every row of an inner
  chunk: no part of one serves a plane region, and blosc's blocks are not read singly as `ome-zarr3-zip-i330`
  reads them. A 256×256 region of one plane touches 4 to 9 inner chunks (6 to 14 MB fetched; `io` reads in
  1 MiB blocks), each in a different place of a shard of up to 854 MB, so each is its own request.
- **The parts are far too large to stage.** They are read by range only. `harness fetch` of a binding fetches
  every bound url whole, which for this dataset is 2.46 TB against the job's byte cap; and a server that
  answers no Range makes `io` raise `NeedsFetch`, on which the part is staged whole with `io.fetch` (fine for a
  small archive, the byte cap's refusal for this one).
- The order of the parts is the binding's. A part left out at the front, repeated or out of place is found when
  a member is read, not at open: there is no local header at the place the directory names, or it is another
  member's, or a shard index fails its checksum, or a chunk does not decode. Each raises saying that the urls
  must be the archive's parts, complete and in order. Only the number of parts is checked at open.
- **Checksums.** The shard index's `crc32c` is checked, and the zip's CRC of a member read whole (the
  `zarr.json` documents, deflated members). A shard is read in part, so its zip CRC is not checked, and a
  `crc32c` codec on the chunks themselves is skipped over, not checked.
- One array per binding entry, no time axis, no channel choice (an array with a `c` axis is presented with all
  its channels), no pyramid (`array` names the level) and the group must be the array's parent directory.
- Zarr v3 only, no `transpose` or other array-to-array codecs, no variable chunk grids, no consolidated metadata
  needed or read, no structured, string or complex types. No encrypted members, no compression methods but
  stored and deflate, and a zip with bytes before its first member (a self-extracting one) is not read.

## Example

`examples/s-biad1939-ebb-human-brain-hipct.yaml`: the HiP-CT volume of a whole human brain (ESRF BM18), level 0
of `sub-01_ses-01_sample-brain_XPCT.ome.zarr` on `ftp.ebi.ac.uk`.

- The archive is 9 parts: `.z01` to `.z08` of 274,877,906,944 bytes (256 GiB) each and the `.zip` of
  261,803,369,373. The directory (453,302 bytes, behind zip64 records) has 4,944 entries: 425 folders, the root
  group's `zarr.json`, 9 arrays' `zarr.json`, 4,508 shards and the `.partial` leftover. Every member is stored.
  Part 1 holds levels 2 to 7, the root group and most of level 1, which ends in part 2; level 0 runs from part 2
  to part 9 and level 8 is at the end of part 9. Eight shards cross a part's end, one at each (`1/c/4/4/6`,
  `0/c/6/3/15`, `0/c/11/3/3`, …). The image is masked: 3,783 of the 7,942 shards of level 0's grid are in the
  zip, and the rest, outside the brain, read as the fill value 0.
- The group's multiscales lists levels `0` to `8` (the record says 0 to 7), axes x, y, z in micrometer, scale
  7.72 at level 0 and doubling. Every array is uint16 in shards of 1024³ made of 128³ inner chunks
  (`bytes`, `blosc` zstd level 8 with shuffle), index at the end with `crc32c`, fill value 0.
- Level 0 is `xyz` [18709, 18709, 21517] in the store and is presented as `zyx` (21517, 18709, 18709),
  7720 nm in z, y and x, as the record says.

What was checked on the data, from ftp.ebi.ac.uk through the harness's `io`:

- **Reads equal an independent decoding.** Inner chunks fetched with plain range requests from the offsets of a
  separately written directory parser and decoded with `blosc_decode` are identical, transposed to z, y, x, to
  what the snippet reads: a plane patch of level 3 (z 1300, y 1100, x 1200) and three inner chunks of level 0.
- **A member that crosses a part's end.** Shard `0/c/6/3/15` (721,571,810 bytes) starts at byte 274,640,566,254
  of part 2 (`.z02`) and runs 484 MB into part 3. Its inner chunk (2, 5, 2) lies across the boundary (1,512,774
  bytes from member byte 236,087,274, the part ending at member byte 237,340,622) and the shard's index is in
  part 3; that chunk, one wholly in part 3 and one wholly in part 2 all read identical to the independent
  decoding, with the index's checksum verified.
- **Levels agree.** A 512×512 patch of level 0 at z 10404, y 8800, x 9600, averaged over 8×8 blocks, correlates
  0.973 with the 64×64 patch of level 3 at z 1300, y 1100, x 1200, and −0.16 with that patch transposed.
- **Errors**: no `array`, an `array` that is not there (both list the nine arrays), the `.zip` alone and the
  parts without `.z01` (both name the nine parts).
- **`harness smoke`** of the example: ok, raw `zyx` [21517, 18709, 18709], 3.3 MB fetched (the directory and
  the two `zarr.json`; the patch at the volume's origin lies in shard `0/c/0/0/0`, which is not in the zip, and
  reads as 0 without a request).
- **`harness crop --n 4`** was run twice and neither run finished: the first made 1 crop (2 draws rejected by
  the content filter, 27 MB, 6 minutes), the second 2 crops (7 rejected, 52 MB, 10 minutes), and each then
  ended with `ProxyError: 502 Bad Gateway` once the harness's retries of one request were used up. On that day
  the proxy in front of `ftp.ebi.ac.uk` refused 4 of 6 single `curl` range requests the same way. The three
  crops made (z 18566, 6317 and 7406) show brain tissue, vessels and a sulcus, continuous across the 128-pixel
  borders of the inner chunks they are assembled from; `harness verify` found their PNGs, boxes and checksums
  in order, its one error, `crop.json has no licence`, being the record block of the issue, which carries no
  licence. A crop here is many requests (see Known limits), so a job meets a host that fails often sooner
  than with other stores; a rerun is the remedy.

Other layouts and the errors were checked against stores written by zarr-python 3.4, zipped by Info-ZIP `zip`
(`-s 64k` for 17 and more parts, stored and deflated, and one part) and served by the harness's test range
server: the x, y, z pyramid with shards, an unwritten shard and a `.partial` leftover, every region (planes,
ranges, steps, reversed and negative selections, an empty range, single elements) equal to the numpy array;
members whose bytes cross one or several parts' ends, whole and CRC-checked; that open and a read of unwritten
chunks fetch no chunk; unsharded gzip big-endian float32 chunks with a `NaN` fill in a group below the root;
`y, x, c` shards with the index at the start; an array without a group; a server that ignores Range (parts
staged whole); and each error named above (no `array`, a wrong one, a group, too few urls, the `.zip` not last,
parts out of order, a `::member` url, a url twice).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
