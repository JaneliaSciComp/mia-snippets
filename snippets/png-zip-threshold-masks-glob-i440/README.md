# png-zip-threshold-masks-glob-i440

Reads the PNG images of one folder of a zip as one array, one image per z plane, and the mask file of each of
those images as a binary mask on the same planes. It is for sets whose masks are black and white pictures with
smoothed edges, stored as grey or as RGB, on a host that limits the number of requests.

Why it exists: in `kaggle-user164919-hutu-80-scratch-assay` the masks are 8-bit RGB PNGs, white and black with
anti-aliased edges (0.28 % of the pixels hold a value between), and one of them holds a strip of coloured
pixels. The readers that return stored values leave the grey edge pixels nonzero, which the harness's binary
rule (`value != 0`) marks as foreground; the reader that thresholds takes grey images only and needs R = G = B
in a mask. The readers that read a PNG header per file at open made about 180 requests to the Kaggle archive,
which answers a job's requests with `404 Not Found` once there are too many in a minute.

## What it returns

| form | chosen by | array |
|---|---|---|
| image | no `masks` | the stored samples: a grey file is one plane (`zyx`), an RGB file's R, G and B are the c axis (`zcyx`); `uint8` or `uint16` |
| mask | `masks` and `threshold` | `zyx`, `uint8`: 255 where the mask's pixel is at least `threshold`, 0 elsewhere |

- **URLs.** Each url is a zip (a plain url). `glob` chooses the images among its members; every match is one z
  plane, sorted by name as strings, the zips in binding order.
- **Pairing.** The label takes the raw's urls, `glob`, `skip` and `count`, and `masks: [old, new]`: the mask of
  an image is the member whose name is the image's with `old` replaced by `new`. Plane k of the label is
  therefore the mask of plane k of the raw. An image without a mask fails at open, which names it.
- **A mask pixel.** A grey file's pixel is its value. An RGB file's pixel is foreground when its three samples
  are all at least the threshold and background when all are below it; they need not be equal (247, 249, 248
  is foreground at 128). A pixel whose samples fall on both sides is not decided by the file: `read` raises,
  unless `rgb` says how such pixels are read. Grey and RGB masks may be mixed in one array.
- **Checks.** `open_array` reads the zip's directory and the first file (the first mask, in the mask form):
  its header gives the height, width and bit depth, and for images the colour type. Every other file is checked
  against it when its plane is read; one that differs raises there, naming the file, what it holds and the
  `skip` that leaves it out.
- **Access.** `plane`: one file is one z plane, inflated and decoded whole (`zipfile` checks its CRC). The last
  decoded plane is kept, so the patches and channels of one plane cost one decoding.
- **Requests.** A file is asked for with one read over the 1 MiB blocks of the zip it lies in, which `io` gets in
  one request and keeps for the job. An image larger than a block is one request; small masks that lie together
  in the zip share their blocks (the example's 180 masks lie in 5 blocks: 5 requests, 4.1 MB).
- **Voxel size.** `None`. A PNG's `pHYs` chunk is a print resolution, not the microscope's pixel size.

## Params and how they are chosen

Nothing here needs `harness describe`: each param answers an error of this snippet, which lists the choices.

- **`glob`** (needed): bind without it and the error lists the zip's folders with the number of files in each,
  e.g. `... has HuTu 80 cell populations Dataset/images/ (180 files), HuTu 80 cell populations Dataset/masks/
  (180 files)`. Take the images' folder, `<folder>/*.png`. A glob that matches nothing gives the same list.
- **`masks`** (label): the piece of an image's member name that differs from its mask's and what replaces it,
  `['/images/', '/masks/']`. `old` must occur exactly once in every image name. A mask that is not in the zip
  fails at open with the image, the name looked for and the folders.
- **`threshold`** (label, needed with `masks`): 128 for masks that are black and white with smoothed edges, the
  nearer of the two; 1 where the publisher says every nonzero pixel belongs to the object. It is compared with
  the stored values (1 to 255 for 8 bit masks, to 65535 for 16 bit). It is not a way to read class ids.
- **`rgb`** (label): leave it out first. A mask with pixels whose samples are on both sides of the threshold
  raises at `read`, e.g. (the example) `...masks/0(control)_1_4(low)_040619_0h.png: 33 of the 1443520 pixels have
  R, G and B on both sides of params.threshold 128 (in rows 1038..1039, columns 1337..1384; first at y 1038, x
  1378: 116, 155, 146), ... 'mean' (R + G + B >= 3 x threshold) makes 16 of them foreground, 'red' 0, 'green' 33,
  'blue' 20. R, G and B differ on 123 pixels of the file in all; ...`. Judge from the numbers: a few pixels in
  one place are a flaw of the file, and `mean` reads them without preferring a sample; many pixels all over the
  file mean a coloured mask, where the colour that carries it is the choice, or a file that is no mask (`skip`).
  The choice changes nothing where the samples agree.
- **`skip`**: patterns over image member names, for an image that is, or whose mask is, of another size, bit
  depth or colour type than the first, or that has no mask. Give the raw and the label the same list.
- **`count`**: the number of planes, from a first open (smoke's `shapes`) or the folder's file count.

## Known limits

- Only the first file is looked at when the array is opened. A later file that does not fit, and a mask with
  undecided pixels, show at `read` of their plane, so a binding is safe only once every plane has been read,
  or the files are known to be alike. `smoke` reads plane 0 only.
- That a mask has its image's height and width is not checked file by file: each mask is checked against the
  first mask, each image against the first image, and the harness compares the two arrays' shapes.
- An array has one height and width; files of other sizes are left out with `skip`, not padded or cropped.
- Palette PNGs, PNGs with an alpha sample or a transparent colour (`tRNS`), and 1, 2 and 4 bit PNGs raise.
- A mask is taken to be black and white. The snippet does not look for masks that are something else (ids, a
  greyscale picture): thresholding gives a binary mask from any of them.
- The request limit of a host is not known to the snippet. It asks for a file once per job, but a job that
  reads many images makes a request for each.
- On real data: 8-bit RGB images and 8-bit RGB masks, deflated members of one zip behind a redirect. Grey
  files, 16-bit files, stored members, several zips and the error paths other than the undecided pixels were
  exercised on synthetic files only; a server that ignores Range (the zip is then fetched whole) on none.

## Example

`examples/kaggle-user164919-hutu-80-scratch-assay.yaml`: HuTu 80 scratch assay, one 617.6 MB zip from the
anonymous Kaggle download url (a 302 to `storage.googleapis.com` per request), 180 RGB images of 1040x1388
under `images/` and 180 masks of the same names under `masks/`, all deflated. Raw `zcyx` [180, 3, 1040, 1388],
label `zyx` [180, 1040, 1388], both `uint8`.

Measured on all 180 masks, extracted independently of the snippet with one range read of the zip (CRCs
checked):

- every mask is an 8-bit RGB PNG of 1040x1388 without interlace, with `IHDR`, `IDAT` and `IEND` chunks only;
- 0.28 % of the pixels are neither 0 nor 255 (0.22 to 0.39 % per file), 254 to 256 distinct values per file;
- 179 masks have R = G = B on every pixel. `masks/0(control)_1_4(low)_040619_0h.png` has 123 coloured pixels in
  its last two rows (y 1038..1039, x 1305..1387, values 44..253), 33 of them with samples on both sides of 128.
  They are not mask values; the mask around them is white. The binding reads them with `rgb: mean`;
- thresholded at 128 the white fraction is 0.55 (median) at 0 h, 0.77 at 24 h, 0.86 at 48 h and 0.92 at 72 h,
  and larger at 72 h than at 0 h in each of the 45 fields: white is the cell-covered area.

Read through the snippet and compared with that extraction: all 180 mask planes as bound are equal to
`R + G + B >= 384`; without `rgb`, 179 planes read and plane 12 raises the error quoted above, after plane 11
(`0(control)_1_3_070619_72h.png`) read. Image plane 12 is equal to the member as `io.fetch` extracts it.

The host: one job that asked for the 180 masks as 180 zip members got 120 answers within a minute and then
`404 Not Found` (2.8 MB read by then), so the limit counts requests. As bound, `smoke` makes 4 requests for data
(5,192,460 bytes) and all 180 masks cost 5. A job that reads every image still makes 180 requests.

The binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
