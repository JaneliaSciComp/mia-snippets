# png-rar5-paired-value-masks-i422

Reads PNG images that are members of one **RAR 5 archive** at a plain URL, and the **mask files that pair with
them by file name**, each as one array: one file per z plane.

It exists because the catalog's RAR 5 PNG readers (`png-rar5-glob-i525`, `png-rar5-canvas-glob-i495`) read
images only: they do not pair two folders by file name, and they give a mask stored as an RGB PNG back as three
colour samples, which is no label. No dependency on the allowlist reads RAR and a snippet may not run `unrar`,
so the snippet carries its own RAR 5 reader, headers and decompression (the one of `png-rar5-glob-i525`).

- **URL.** One url: the archive's plain URL. A `<url>::<member>` url is refused (a zip member's address).
- **`members`** (needed by every array): a glob over the full member names (`fnmatch` syntax, case-sensitive,
  `*` also crosses `/`, names may hold spaces), e.g. `DMID-ESD/original images/*.png`, or one member's full
  name. macOS sidecars (`__MACOSX/...`, `._name`) are left out. Every match must be a PNG.
- **`pair_members`**: the `members` glob of the array this one pairs with. Give the raw its label's glob and the
  label its raw's. The array then holds the members that have a **partner**: a file of the same name without
  folders and extension (`masks/007.png` and `original images/007.png`), in the order of those names with digit
  runs as numbers, so both arrays have the same planes in the same order. Open raises when
  - a member has no partner: the error names the members without one on both sides. `unpaired: N` then leaves
    this array's N out; each array states its own number, and any other number raises again;
  - two matched files share a name (two folders in one glob);
  - a member's height and width differ from its partner's (open reads both PNG headers).

  Without `pair_members` the array is every matched member in the order of the full names.
- **Raw form** (no `values`): the samples as stored. A grey PNG is `zyx`, an RGB PNG `zcyx` with c = R, G, B.
- **Label form** (`values`): the array is `zyx` of the integer **value each mask pixel stores**: a grey file's
  sample, or the one value of a pixel of an RGB file whose three samples are equal (grey stored as RGB, as in
  the example). `values` lists every value the files hold, 0 included; a file that holds another value raises at
  read, and so does an RGB pixel whose samples differ (a colour is not a value). Nothing is thresholded or
  renumbered.
- **`keep`** (with `values`): the values whose pixels stay, unchanged; pixels of the other values become 0. One
  label array per class of a multi-class mask: `keep: [1]`, `keep: [2]`.
- **`size`**: the images may differ in height and width. `[height, width]` takes the members of that size, each
  plane exactly its file. `canvas` takes all members: every plane has the largest height and the largest width
  among them, a file sits unchanged at the **top left** (file pixel (y, x) is plane pixel (y, x)) and the rest
  of the plane is 0, **pixels the files do not hold**. Left out where the members have one size, the array is
  all of them. A raw and its label take the same `size`.
- **`staged`**: `true` takes the archive whole with one `io.fetch`. Default: by range, see *Bytes*.
- **Files.** 8- or 16-bit grey or RGB PNGs, interlaced or not, decoded by libpng (`imagecodecs`); all members
  of an array of one kind. Palette PNGs, alpha, samples of 1, 2 or 4 bits and a transparent colour (tRNS) raise
  and say what the file is.
- **Values** `uint8` or `uint16` as stored. **Voxel size** `None` (a PNG's pHYs is a print density; not read).
- **Access** `plane`: a PNG is one deflate stream, decoded whole. The plane decoded last is kept.

## Choosing params

No other tool has to look into the archive (`harness list` and `harness describe` do not read RAR); each error
lists the choices.

- `members`, `pair_members`: leave `members` out and the error lists the archive's folders as ready globs with
  file counts: `'DMID-ESD/masks/*.png' (366), 'DMID-ESD/original images/*.png' (366), ...`.
- `unpaired`: give the two globs. If members lack a partner the error names them and the number to give.
- `size`: where the sizes differ and `size` is left out, the error lists every size with its file count and
  first files, the canvas and the share of it that would be fill:
  `They have 305 sizes [height, width]: [288, 384] (12 files: ...); ... 'canvas' for all 366 members on planes
  of [1324, 1805] ...: 78.5% of that array would be fill`. Few sizes: one raw (and label) per size, nothing
  padded. Nearly every file its own size (the example): `canvas`.
- `values`: give `values: []` once. Open then decodes every chosen mask and raises with what they hold:
  `The chosen members (366) are 8-bit RGB PNGs, grey stored as RGB: the three samples of every pixel are equal
  in every file. The stored values are (value: pixels that have it, files that hold it) 0: 161442628 px in 366
  files; 1: 24498688 px in 345 files; 2: 2006574 px in 288 files. Set params.values to [0, 1, 2]`. Files with
  colours, or with more values than a mask has classes, are reported as such.
- `keep`: **what a value means the files do not say.** The snippet reports the values; which class each is comes
  from the dataset's own documents (for the example: its readme and its annotation XMLs, below).
- `staged`: `true` where reading by range comes to most of the archive (see *Bytes*); the bytes
  `harness smoke` reports show it.

## Bytes

By range (`io.open`, 1 MiB blocks), open reads the archive's headers and the PNG header of every member and
partner; `read` the members of the planes asked for.

- Headers: RAR keeps copies of them in a quick open record at the archive's end, one read. Headers the record
  lacks are read where they lie, a block each at worst. The example's record lacks many: listing its 12,161
  files touches 162 of the archive's 330 blocks.
- A PNG header is 33 bytes of a stored member, but of a compressed member it costs the packed bytes. Where
  the members are compressed and fill a region of the archive, open reads that region.
- So for the example, by range, `harness smoke` fetched 332,967,395 of 345,550,307 bytes, 318 of the 330
  blocks (2 min 32 s). With `staged: true` it is one request of 345,550,307 bytes (14 s), shared by the arrays
  of a job. A host without Range raises `NeedsFetch` and the archive is staged whole as well.

## What the fill means (`size: canvas` only)

- The 0 beyond an image is not data and cannot be told from data by its value (the example's darkfield
  images are dark). A plane's image extent is its file's height and width; the plane does not carry it.
- The harness draws crops anywhere on the canvas. A crop at the right or bottom edge of an image shows the
  image's edge with 0 beyond it (as do crops of images smaller than the crop); a crop wholly in the fill is
  constant and the harness's content filter drops it. In the label the fill is 0, background.
- One large image sets the canvas for all: the example's array is 78.5% fill. A tighter reading is one array
  per size (`size: [height, width]`), 305 raws for the example.

## The RAR 5 reader

As in `png-rar5-glob-i525`: the signature and the headers with their CRC-32 (main, file, service, end; from the
quick open record's copies where it has them); stored members read where they lie; compressed members (methods
1 to 5, compression version 0) unpacked by an implementation of RAR 5's LZ77 with Huffman codes and its delta,
x86 and ARM filters, block by block (open unpacks a member as far as its PNG header); every member read to its
end is compared with the CRC-32 of its header. Refused with the reason: RAR 4, multi-volume, encrypted headers,
and for a chosen member solid packing, encryption, compression version 1, links, a missing CRC-32.

## Known limits

- The fill, above. Canvas placement is top left only.
- The key that pairs two files is the file name without folders and extension, nothing else (no suffix such as
  `_mask`), and one archive holds both folders.
- The label form reads values: no colour-coded masks, no palette indices, no thresholding of smoothed edges, no
  instance ids from connected components. A value that `values` lists but no file holds is not noticed.
- `values` is checked per plane at read, not at open (only `values: []` decodes every mask at open).
- Each image is decoded whole; a plane and its member's bytes are in memory (twice the unpacked size while a
  compressed member's filters are undone). The unpacker is pure Python, about 5 MB a second.
- Tested on real data: one archive, not solid, 8-bit RGB PNGs that are not interlaced, 731 members compressed
  with method 3 and one stored. `unpaired`, `size: [height, width]`, grey and 16-bit files, colours in a mask,
  foreign values, mixed kinds, the refusals, a host without Range and `staged` against range reading were
  exercised on synthetic RAR 5 archives of stored members.

## Example

`examples/figshare-22179311-dmid-esd-darkfield-erythrocyte-spirochaete.yaml`: DMID-ESD (figshare 22179311),
darkfield microscopy images of erythrocytes and spirochaetes. One archive `DMID-ESD.rar`, RAR 5, not solid,
345,550,307 bytes, 12,161 files: 366 `original images/NNN.png`, 366 `masks/NNN.png`, 366 `label files/NNN.xml`
(Pascal VOC boxes), `readme.docx` and 11,062 `sub-images/` (object cut-outs, not bound). The record lists 7,559
files and 274 masks, from the quick open record, which lacks headers; the archive's own headers give 366 masks,
one for every image.

- **Images**: 8-bit RGB, 365 compressed (method 3) and one stored (`061.png`), 305 different sizes, heights
  214 to 1324 and widths 309 to 1805. Bound on a canvas: `zcyx` (366, 3, 1324, 1805) `uint8`, 78.5% fill.
- **Masks**: 8-bit RGB PNGs of their image's size (all 366 checked at open), R = G = B at every pixel, values
  0 (161,442,628 pixels, 366 files), 1 (24,498,688 pixels, 345 files) and 2 (2,006,574 pixels, 288 files).
- **What 1 and 2 are**: the readme names the two object types in this order, "1. Erythrocytes 2. Spirochaete",
  and the annotation XMLs confirm it. Of their 5,840 `erythrocytes` boxes, 5,832 hold more pixels of value 1
  than of 2 (25,764,654 against 91,957 pixels over all of them); of the 1,466 `spirochaete` boxes, 1,256 hold
  more of value 2 (the others are thin spirochaetes among erythrocytes; over all of them 2,220,647 pixels of
  2 against 1,209,471 of 1). So the binding has two labels: `keep: [1]` erythrocytes, `keep: [2]` spirochaetes.

Tested from a downloaded copy of the archive, all 366 planes of four arrays (the images; the masks with all
values, with `keep: [1]` and with `keep: [2]`): each plane equals its member decoded apart from the snippet's
array code and placed at the top left of zeros, the label planes the mask's value where it is kept. Every
member unpacks to the CRC-32 of its RAR header; of all 732 PNGs every chunk CRC holds and the IDAT stream
inflates with zlib to the size the header states; 46 images and their masks (those under 130,000 pixels) were
also unfiltered in numpy without libpng: equal. The stored `061.png` was found in the archive's bytes without
parsing RAR, at the offset the listing gives. Regions (`c`, `y`, `x` slices, z ranges) equal the whole planes.

`harness smoke` on the binding, from ndownloader.figshare.com (which redirects to Cloudflare R2): ok, shapes
`[366, 3, 1324, 1805]`, `[366, 1324, 1805]` twice, 345,550,307 bytes, 14 s. `harness crop --n 8`: 8 crops (3
boxes rejected for content, 1 for overlap); in the previews the erythrocyte outlines lie on the bright discs
and the spirochaete outlines on the thin curved cells.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
