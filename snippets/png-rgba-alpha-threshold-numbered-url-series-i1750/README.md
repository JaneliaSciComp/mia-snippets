# png-rgba-alpha-threshold-numbered-url-series-i1750

A z stack of 8-bit PNG files, one file per z plane, that are separate files numbered in their names on a host
that lists no folder (written for FMAGJ on `media.githubusercontent.com`, Git LFS, issue 1750):

```
data/rat_healthy/925f2aa0/images/Z00_925f2aa0_confocal_brain_cortex_healthy_rat.png       ... Z21_...
data/rat_healthy/925f2aa0/masks/Z00_925f2aa0_confocal_brain_cortex_healthy_rat_mask.png   ... Z21_..._mask.png
data/rat_healthy/dd6d1651/masks/Z000_dd6d1651_...                                          ... Z125_...
```

## What the array is

The header of the first file decides it:

| first file | array |
| --- | --- |
| 8-bit RGB with alpha (colour type 6) | the **mask**: `zyx` uint8, 1 where the alpha sample is >= `threshold`, else 0 |
| 8-bit RGB (colour type 2) | the **picture**: `zcyx` uint8, c = R, G, B, the samples unchanged |

Any other PNG (grey, palette, 16-bit) is refused at open with what the file is.

In these masks the annotation is the alpha sample alone. R, G and B are a colour rendering and are never read as
the mask: in the rat stack 925f2aa0 (Z10) they are nonzero on 8.2% of the pixels, alpha on 0.56%. The rat masks
hold alpha 0 and 255 only; the human masks hold graded alpha (3cdab81e Z12: 239 distinct values), which is why
there is a threshold.

`access` is `plane` (a PNG is one deflate stream), `voxel_size_nm` is None (the files state none).

## Which files

- **One url and `last`.** The url is the first slice; the FIRST run of digits of its file name is the slice
  number (the `00` of `Z00_925f2aa0_...`, not the digits of the stack id behind it). It is counted up to `last`
  inclusive, in steps of 1 and with the same zero padding. z index k is the file numbered first + k.
- **Every url, no `last`.** The urls are the planes, ordered by that number as a number (urls arrive sorted as
  text, where `Z10` comes before `Z2`). Two urls with one number are refused. A single url is a stack of one
  plane, and is refused when the host holds the next number (a forgotten `last`).

Zip members and globs are not read: the host has no directory index.

## Params, and how each is chosen

- `last`: the number of the last slice file, from the record's listing (slices per stack: a stack of 22 files
  from `Z00` has `last: 21`). Open asks the host for the size of that file and of the one after it, without
  reading either. If the first is missing or the second is there, the error gives the answer found by counting
  up from the url: `... gives last: 21 (22 files, the last .../Z21_...png)`. A job that cannot reach the host
  (a re-stage from the cache) skips the question and opens on the `last` it was given.
- `threshold` (masks only): 1 to 255, on the scale of the 8-bit alpha. 1 keeps every pixel with any alpha, 255
  the opaque ones only. Bind a mask without it once and the error states what the first file's alpha holds:
  its values (or how many distinct ones), the fraction of pixels that each of the thresholds 1, 2, 16, 64,
  128, 192, 255 keeps, and whether the colour rendering covers exactly `alpha > 0`. The first file is decoded
  for that error only. An RGB picture takes no threshold and refuses one, so a label entry bound to the
  `images/` url by mistake fails instead of presenting a picture as a label.

Neither param needs `harness describe`.

For FMAGJ the threshold is 1. The deposit states none; its boxes do. On 3cdab81e the boxes of
`annotations_3cdab81e.json` were compared with the mask of the same Z number at several thresholds, counting a
box as tight when the mask touches all four of its sides and no mask pixel lies on the ring of one pixel around
it (`test_which_threshold_reproduces_the_authors_boxes`):

| slice | boxes | tight at 1 | 16 | 128 | 255 | boxes left empty at 1 / 255 |
| --- | --- | --- | --- | --- | --- | --- |
| Z19 | 358 | 327 | 322 | 317 | 311 | 0 / 2 |
| Z12 | 404 | 367 | 363 | 346 | 336 | 0 / 1 |

Every step up loses boxes, and from 128 (Z19) or 16 (Z12) on some box holds no mask at all. The boxes that are
not tight at 1 are ones that touch a neighbour. The colour rendering agrees: it covers exactly `alpha > 0`.

## What is read when

- Open: the header of the first file (one range read) and two size requests for `last`. No other file is
  touched, so a stack opens at the same cost whatever its length.
- `read`: the file of each plane asked for is fetched whole and decoded; the last decoded plane is kept, so the
  patches and channels of one plane cost one decoding. Several planes in one read are fetched side by side
  where the harness has `fetch_all`.
- Each file is checked when its plane is read, and the error names the file and its plane: a file of another
  kind than the first (an RGB file among masks has no alpha sample), one of another height or width (nothing
  is cropped or padded), or one that is not there (a gap in the numbers).

## Limits

- One stack is one array of one height and width. FMAGJ's 20 stacks differ in size, so the binding has one raw
  and one label per stack.
- 8-bit RGB and RGB-with-alpha files only. An RGB file with a `tRNS` chunk is refused when its plane is read.
- The slice number is the first run of digits of the file name. A series whose counter comes after another
  number in the name is not this snippet's.
- z order is the number in the file name. For FMAGJ that is the record's rule; the COCO `frame_id` of the same
  deposit runs otherwise and is not used.

## Tested on

`examples/github-mdi-bbm-fmagj-astrocyte-gap-junctions.yaml`: all 20 stacks, 1,058 pictures and 1,058 masks in
40 urls. `harness smoke` passes. `test_snippet.py` runs the reader against a stand-in host through the real
loader and `IO`, and against the real one when the job may reach it: 925f2aa0 Z10 gives ids {0, 1} and 8,643
mask pixels, the count the record states (a fraction of 0.0056), at threshold 1 and 255 alike; 3cdab81e Z12
gives 59,658 pixels at threshold 1 (0.0169) and 58,775 at 255.
