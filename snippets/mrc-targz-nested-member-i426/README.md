# mrc-targz-nested-member-i426

Reads one MRC volume that is a member of a tar archive inside **one or more gzip layers**, as `zyx`: an ordinary
`tomos.tar.gz`, or one that was gzipped a second time, so that the file's gzip stream inflates to a `.tar.gz`
and not to a tar. `mrc-targz-member-krokicki-161` reads the first kind and refuses the second (`the gzip stream
does not hold a tar archive this snippet can walk: invalid header`); this snippet reads both, and a float volume
of label ids as integers (`ids`). Exactly one URL per array: the archive's plain URL. The member is named by a
param, not by `<url>::<member>`, because `io` reads `::` as a zip member.

It is written for members too large to hold: the tomograms it was tested on are 2.8 GB of float32 each, in a
19 GB archive. Neither the archive, nor what a layer of it inflates to, nor the member is held in memory or
written anywhere by the snippet.

- **Layers.** How many gzip layers a file has is read from the file, at open, and needs no param: what a layer
  inflates to is a further layer when it starts with the gzip magic and method (`1f 8b 08`) and has no tar
  header's `ustar` at byte 257; otherwise it is the tar. A tar starts with its first member's name, which those
  three bytes are not. Up to 4 layers are followed; a file with more is refused. The errors of a file with more
  than one layer say so (`... (a tar inside 2 gzip layers)`), and an error of the gzip stream itself names its
  layer.
- **Reaching the rows.** A gzip stream has no index and can be inflated only from its first byte. Each layer is
  inflated with `zlib` and builds the missing index as it goes: every 8 MiB of inflated bytes it keeps the
  inflater's state (zlib's `copy()`: the 32 kB window and the bit position, about 40 kB) with the offset the
  state stands at in the bytes below. A layer takes its compressed bytes by offset from the layer below it, and
  the lowest from `io.open` (range requests in `io`'s 1 MiB blocks, which `io` caches on disk and counts against
  the job's cap). A read then starts each layer from its nearest kept state before the bytes wanted, or from
  where its last read ended when that is nearer:
  - rows behind a kept state cost no network and inflate 8 MiB a layer at most, wherever they lie;
  - rows ahead of every state extend the indexes up to them: the compressed bytes from the furthest state to
    the last row asked for, and nothing behind it. A far target is fetched in reads of up to 32 MiB (four 8 MiB
    range requests side by side), sized by the compression ratio seen so far. Where that ratio fell short (the
    empty planes at the start of a mask deflate to a thousandth of their size, the planes behind them to far
    more), the next read of the same call takes twice what the last took, so a call asks for at most about
    twice the compressed bytes it needed and not for a block a request: on a host that limits requests
    (Zenodo), the requests are what a job waits for.

  So the first read of plane `z` costs the archive up to that plane, once per job, and every later read of it or
  of a plane before it is cheap. `open_array` inflates only up to the member's MRC header (one 1 MiB block when
  the member is the archive's first).
- **`member`** (optional): the member's full name in the tar (`./a/tomo.mrc` and `a/tomo.mrc` are one name), or
  an `fnmatch` pattern for it (`*.mrc`, `*ts066*`; `*` crosses `/`): the first regular member in archive order
  that fits. Default: the first regular member whose name ends in `.mrc`, `.rec` or `.map`. `._<name>` files
  (the AppleDouble records macOS `tar` adds beside a file) are passed over by the default and by a pattern, and
  read only by their exact name. How it is chosen: leave it out for an archive that holds one MRC, or to read
  the first. For an archive that holds several, the names come from the record's layout, or from the snippet:
  open it with a name that is not there, and it fails with `... has no member '<name>'; set params.member to one
  of its N files: <name> (<bytes>), ...`, the names and sizes of what the archive holds (the first 40). A tar is
  listed only by walking it, so that error costs every compressed byte of the archive, and so does a member
  further in: every compressed byte before it, on the first read. The tar is walked header by header; the data
  of a member that is not the one wanted is inflated past in large reads and never returned.
- **`ids`** (optional, `true`): the member's values are label ids (a 0/1 mask, class or instance ids). A float
  member (mode 2, mode 12) is then returned as `int32`, each value unchanged, which a label array has to be
  (SPEC §2). A read fails on a value that is not a whole number (a fraction, NaN, infinity, beyond 2^24) and
  shows the values it met: such a member holds intensities or probabilities, and rounding it would make a label
  of it. An integer mode is returned as stored either way. How it is chosen: the header cannot say what a float
  volume holds; the record does (an array of role `label` whose `encoding` is binary, semantic or instance ids
  and whose dtype is a float). Leave it out for a raw array.
- **`mode0`** (optional, only value `uint8`): as in `mrc-http-3`. Mode 0 follows the header: a file with the IMOD
  stamp (`IMOD` at byte 152) is uint8 0..255, with the top bit flipped when imodFlags bit 0 says the bytes are
  stored signed; a file without the stamp is the MRC2014 int8. `mode0: uint8` reads an un-stamped mode 0 member
  whose bytes are unsigned as uint8. Set it only on evidence that the int8 reading wraps: the record's dtype
  `uint8` with a value range above 127. It is refused on a stamped file and on any other mode, with an error
  that says why.
- **MRC.** The 1024-byte header is parsed by the snippet: modes 0, 1, 2, 6, 12 (int8, int16, float32, uint16,
  float16), either byte order (MACHST; where it is unset, the order that gives a mode MRC knows), the extended
  header (`nsymbt` bytes) skipped. `mapc/mapr/maps` must be 1, 2, 3; the array is then `zyx` = sections, rows,
  columns as stored. Another mode or axis order fails at open with the header's values. The member must be as
  long as its header says.
- **Voxel size.** Cell lengths over `mx, my, mz` (over `nx, ny, nz` where they are unset), Å to nm; `None` when a
  cell length is 0.
- **Access.** `plane` when one plane is no more than 8 MiB of the file, since a read inflates up to that much
  whatever it asks for; `chunk` (a run of rows) for larger planes. `read` returns the region asked for: per
  plane, one run of inflated bytes from the first row wanted to the last, columns cut after. Planes of one read
  are taken in rising order, so a z-range is one pass over the stream.
- **dtype.** The file's, in native byte order; `int32` for a float member under `ids: true`.
- **Several gzip members.** A layer that is several gzip streams one after another (`cat a.gz b.gz`, `pigz -i`,
  bgzip) is read as their concatenation; zero padding behind the last one is ignored.
- **A cut archive.** A gzip stream that ends before its end mark (an upload that broke off) gives the rows
  before the cut, and a read of rows from the cut on fails with `the gzip stream is cut short`, naming the layer.
- **A server without Range.** Where `io.open` or a range read raises `NeedsFetch`, the archive is staged whole
  with `io.fetch` and inflated from the staged file.

## Known limits

- Bytes and time: the first read of a plane costs the archive up to it, so a job that draws planes across a
  tomogram fetches the compressed bytes of that tomogram and of every member before it, once. A member deep in a
  large archive may cost more than a job's byte cap, and so does the error that lists the members of such an
  archive: the 19 GB `tomos.tar.gz` below can be listed only by a job allowed 19 GB.
- `io` keeps the compressed blocks it fetched in the job's staging directory, so a job needs disk for the part
  of the archive it read.
- One state per 8 MiB is kept in every layer for as far as it was read: 5 MB per inflated GB of the tar, and as
  much per GB of each layer below it. A member 19 GB into a twice-gzipped archive would hold about 200 MB of
  states.
- The second gzip layer of a twice-gzipped file saves nothing (the outer stream of the test file is 0.99 of what
  it inflates to) and is inflated all the same: a read behind a kept state inflates up to 8 MiB in each layer.
- The gzip CRC is checked only by a read that reaches the end of a stream. Bytes damaged in the middle of the
  archive inflate to wrong values, or fail as `not a gzip stream at byte ...`.
- Refused at open, with a message naming the cause: a url with `::`, a file that is not gzip (a plain `.tar`,
  `.tar.zst`), layers that end in something that is no tar (a bare `.mrc.gz`), more than 4 gzip layers, a member
  that is a link, a sparse file or a directory, a member shorter than its header says, complex and 4-bit modes
  (3, 4, 101), an axis order other than 1 2 3.
- Extended headers are skipped, not parsed (no per-section metadata, no tilt angles). `ispg`/`nz` are not used
  to tell an image stack from a volume: sections are `z`.
- Reads are not thread-safe: one array is read by one thread.

## Example

`examples/zenodo-10521060-fascin-actin-cryoet-segmentation.yaml`: cryo-ET tomograms of fascin-crosslinked actin
bundles and their semantic segmentations (Zenodo 10521060), four archives of `.mrc` members named by tilt
series. `tomos.tar.gz` (19.1 GB) and `denoised.tar.gz` are gzip applied twice; the two label archives
(`semSeg_actin_channel_binarized.tar.gz`, 158 MB, and `semSeg_fascin_channel_binarized.tar.gz`, 93 MB) are
ordinary `.tar.gz`. The binding reads tilt series ts066 through this snippet from all three: the raw tomogram
`starFiles/ts066.st_rec.mrc` (the first file of `tomos.tar.gz`, behind the entry of its directory), and its
fascin and actin maps as binary labels with `ids: true`. All three are `zyx` 266x1920x1364, mode 2 (float32)
with cell 0 (no voxel size in the header), access `chunk` (a plane is 10.5 MB).

Tested while it was written:

- `harness smoke`: ok, 25,165,824 bytes: one 1 MiB block each for the raw and the fascin map (first files of
  their archives), the rest for the actin map, whose member lies behind four others (9.07 GB of masks that
  deflate to 20 MB). Its two warnings are the labels' `int32` against the record's `float32`, which `ids` is for.
- `harness crop --n 4`: 4 crops on planes 68, 167, 172 and 186, 601,882,624 bytes, 16 minutes at what
  zenodo.org served that day (0.6 MB/s over the job, its request limit included); `harness verify` found nothing wrong with them but the licence the
  test's record file lacked. In the overlays the actin and fascin marks lie on the bundle seen in the tomogram.
- The raw member against a reading that shares no code with the snippet: the archive's first 64 MiB inflated
  twice with `zlib` in one piece (to 67.7 MB, then to 232 MB: the outer layer is 0.99 of what it holds, the
  inner 0.29), which is the first 22 planes. 14 patches on those planes in scattered order and a three-plane
  read through the snippet equal it, voxel for voxel: float32 whole numbers, -127..127.
- The label members against `gzip` and `tarfile` of the standard library reading the same bytes forward: planes
  0, 60, 133 and 140 of both maps, read through the snippet in falling order, equal them; their values are 0.0
  and 1.0, returned as int32 0 and 1 (0.005% to 2.4% foreground a plane).
- Archives made for the purpose, served by the harness's range server and read through the loader: one to four
  layers and the refusal of five, a 70 MB member behind a 20 MB one read in scattered order with nothing fetched
  twice, a member behind masks whose ratio changes (three requests, under twice the bytes needed), a list of
  members for a name that is not there, concatenated gzip members and padding in both layers, a cut in either
  layer, `ids` on masks, probabilities and integer modes, mode 0 with and without the IMOD stamp, either byte
  order, a server that ignores Range.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
