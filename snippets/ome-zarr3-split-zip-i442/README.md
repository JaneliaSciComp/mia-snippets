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
  each decoded whole. Up to 256 MiB of decoded chunks are kept per array, most recently used. Without shards
  the unit is the chunk member.
- **Inner chunks that lie together come in one read.** The inner chunks a read needs from one shard are sorted
  by their place in the member, and one that starts within 2 MiB of the end of the one before joins its read
  (up to 32 MiB a read; `io` then asks for the 1 MiB blocks of that span it lacks, in pieces of 8 MiB). What
  lies between two such chunks is fetched and not decoded: at most one inner chunk of the EBB store (1.2 to
  1.6 MB each). The EBB shards keep their inner chunks in Morton order with x fastest, so the four inner chunks
  of an even-aligned 2×2 block in x and y at one z are consecutive and come as one request of 5 to 6 MB.
- **Failures in transit.** `io` asks a request that a host or proxy drops four times, 1, 4 and 16 s apart, and
  then raises. A read of this store is many small requests through a proxy that refuses a varying share of them
  (see the example), so the snippet tries a request that ends that way again after 5, 15, 30, 60, 120 and
  120 s: seven tries of four attempts each, at most 350 s of the snippet's waiting per request, and the seventh
  try's failure is raised. Tried again are the HTTP client's transport errors (a proxy's `502` to the CONNECT,
  a timeout, a connection dropped or cut inside a body) and 5xx and 429 answers; anything else (the byte cap,
  a host that is not allowed, a 404 or another 4xx, `NeedsFetch`) is raised at once. This applies to the
  opening of a part (its HEAD) and to every range read. `io` keeps the 1 MiB blocks a read got before it
  failed, so a read tried again asks only for the blocks it lacks, and no byte is counted twice.
- **Missing chunks.** A chunk or shard the zip has no member for, and an inner chunk the shard index marks
  absent, were never written and read as `fill_value` (a number, or `NaN`/`Infinity`/`-Infinity`) without a
  request. Members that are no chunk key are never read: the EBB zip holds one leftover of the upload,
  `2/c/2/1/2.5105b6807dc945d097c885d45758444a.partial`, beside the shard `2/c/2/1/2` it is a copy of.
- **Deflated members.** The EBB zip stores every member. A member the zip deflates cannot be read by range: it
  is inflated whole (checked against the directory's length and CRC; the last one is kept), up to 1 GiB.

## Known limits

- **A crop costs whole inner chunks.** In the EBB store an inner chunk is 128×128×128 uint16 (4.2 MB decoded,
  about 1.3 MB as blosc-zstd) and the store is in x, y, z order, so a z plane cuts across every row of an inner
  chunk: no part of one serves a plane region, and blosc's blocks are not read singly as `ome-zarr3-zip-i330`
  reads them. A 256×256 region of one plane touches 4 to 9 inner chunks in 1 to 4 shards of up to 854 MB:
  7 to 19 MB fetched (`io` reads in 1 MiB blocks) in 1 to 4 requests for the chunks (4 where it touches 9,
  which were 9 requests when each inner chunk was its own read), and for each shard not met before one request
  for its local header and one for its index. The host served about 1 MB/s when this
  was tested, so a crop takes 10 to 30 s when no request fails.
- **It cannot make a host reliable.** Seven tries per request (see Failures in transit); a host that is away
  for longer than the 350 s of waiting ends the job with the last failure, and a rerun is then the remedy.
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
  One such smoke met a minute in which the proxy refused the same request 12 times in a row, three times all
  four of `io`'s attempts: the snippet's waits of 5, 15 and 30 s got it through, and the smoke was ok.
- **`harness crop --n 16`**, twice, with different seeds, both complete and without an error: 16 crops and
  26 draws rejected by the content filter (377 MB, 8 min 45 s, 181 requests), and 16 crops and 22 rejected
  (352 MB, 10 min 58 s, 174 requests). The proxy in front of `ftp.ebi.ac.uk` refused 23 requests of the first
  run and 34 of the second (`502` to the CONNECT, within 0.1 s), and 5 more were cut or timed out. In the first
  run `io`'s own four attempts got every request through. In the second, all four attempts of a request were
  refused, twice (8 refusals that `io`'s meter counts as final), which is what ended the jobs below with
  `ProxyError: 502 Bad Gateway`; the snippet asked again and the run went on.
- **The crops.** All 32 show brain tissue: areas of different texture, vessels, sulci and the brain's surface,
  continuous across the 128-pixel borders of the inner chunks they are assembled from; values lie between 14,298
  and 14,584 in tissue. Two crops lie on the edge of the mask and are half 0: the edge runs on a grid of 16
  voxels (x 9056; a staircase with steps at x 14256, 14288, … and y 2528, 2544, …), not on the borders of inner
  chunks or shards, so it is the image's own mask (made at 123 µm, 16 voxels), not chunks that were left out.
  Five regions read identical through this version and the one before it, which asked for every inner chunk on
  its own and is the one the checks above were made with: three of shard `0/c/9/9/10` (2×2 aligned inner chunks,
  3×3, and a y-z patch across two chunks in z) and two of shard `0/c/6/3/15`, the inner chunk that lies across
  the end of `.z02` among them. `harness verify` of each run: PNGs, boxes and checksums in order, its one error
  on every crop being `crop.json has no licence`, which is the record block of the issue: it carries no licence.
  With a licence written into a copy of the 16 `crop.json` of the first run, 16 of 16 verify.
- **Before the tries and the runs** (the first version of this snippet): `harness crop --n 4` was run twice
  and neither run finished. The first made 1 crop (2 draws rejected, 27 MB, 6 minutes), the second 2 crops
  (7 rejected, 52 MB, 10 minutes), and each then ended with `ProxyError: 502 Bad Gateway` once `io`'s attempts
  of one request were used up; the proxy refused 4 of 6 single `curl` range requests that day. The worker's
  crop job of that version ended the same way after 20 MB, and the next day a `harness smoke` did at its
  first request, the HEAD of the `.zip`. Single `curl` range requests that hour: 5 of 12 refused, then 24 of
  125, alone or up to four in a row, among them one `403` from the host itself.

Other layouts and the errors were checked against stores written by zarr-python 3.4, zipped by Info-ZIP `zip`
(`-s 64k` for 17 and more parts, stored and deflated, and one part) and served by the harness's test range
server: the x, y, z pyramid with shards, an unwritten shard and a `.partial` leftover, every region (planes,
ranges, steps, reversed and negative selections, an empty range, single elements) equal to the numpy array;
members whose bytes cross one or several parts' ends, whole and CRC-checked; that open and a read of unwritten
chunks fetch no chunk; unsharded gzip big-endian float32 chunks with a `NaN` fill in a group below the root;
`y, x, c` shards with the index at the start; an array without a group; a server that ignores Range (parts
staged whole); and each error named above (no `array`, a wrong one, a group, too few urls, the `.zip` not last,
parts out of order, a `::member` url, a url twice).

The reads in runs and the tries were checked the same way on a 200×180×150 x, y, z store of 64³ shards and 16³
inner chunks in a zip of 159 parts: 32 regions equal to the numpy array with the limits as they are, with every
inner chunk its own read and with runs cut at 300 bytes' distance and 2,000 bytes' length; an open whose first
request is answered 503 nine times opens after waits of 5 and 15 s; a read through eleven 503s and cut bodies
in a row returns the right pixels; a 503 that never ends is raised after the six waits; a 404 is raised at
once, with no wait.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
