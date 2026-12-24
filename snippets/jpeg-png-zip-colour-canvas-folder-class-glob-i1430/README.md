# jpeg-png-zip-colour-canvas-folder-class-glob-i1430

Reads a set of colour pictures that **differ in height and width**, members of a zip, as **two arrays over the
same planes**:

- **the pictures** (no `classes`): one picture per z plane, red, green and blue along c (`zcyx`, `uint8`);
- **the class of each picture** (`classes` given): a label, `zyx` `uint8`, whose plane k holds the id that
  `classes` gives the folder of picture k on the rectangle picture k occupies, and 0 on the fill around it.

It was written for Kaggle `zakaurrehmanmmu/her2-sish-dataset`: one zip of 12.86 GB (12,859,793,249 bytes) with 237 PNG patches in
`Amplified Samples/` and `Non-Amplified Samples/` (187 RGB, 50 RGB with alpha) and 300 JPEGs in `ROI_Normal/`,
528x667 to 10000x10000 pixels, whose only annotation is the folder a patch lies in.

What it adds to the readers that were there:

- **The folder class for pictures of differing size, JPEG and PNG alike.** `jpeg-zip-glob-folder-class-i972` and
  `jpeg-png-zip-folder-class-glob-i945` raise on a member of another size than the first, and
  `csv-folder-class-png-zip-canvas-glob-i1095` reads PNG only (on the planes of `png-zip-canvas-glob-krokicki-73`,
  which are ordered otherwise).
- **A zip behind a host that limits requests.** A zip's directory does not hold a picture's height and width, so
  open reads one header per picture, and where pictures are megabytes apart that is one request each. Kaggle's
  download endpoint served about 120 requests in a row and then answered 404 for some seconds (measured; the
  match agent also met 429). `io` takes a 404 as final, so `jpeg-png-webp-avif-zip-colour-canvas-glob-i1085`
  failed at open. This snippet
  - **asks a read again** that the host answered with 404 or 429, after 30, 60, 120, 120 and 120 seconds (the
    first request to a zip after 30 and 60 only, where a 404 may also be a wrong url). `io` keeps the blocks it
    has read, so an attempt asks only for what is missing. A host that still refuses raises `HostRefused` with
    the answer and the waits. No other answer is waited on;
  - **reads each header once in a job.** What a header states is kept by the snippet for the process, so the
    arrays of a job, which are the size classes of the pictures and of the label, read the headers once between
    them. The second and every later array of the example opens without a request.

The pictures' array is the code of `jpeg-png-webp-avif-zip-colour-canvas-glob-i1085` with those two changes: the
same params, the same planes, the same errors. Its README describes the kinds of file (JPEG, PNG, WEBP, AVIF by
the first bytes), the R, G, B each is given as, the alpha rule and what the fill means; the summary is below.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A picture sits unchanged in the centre of its plane, at row `(H - h) // 2` and
column `(W - w) // 2`; the rest of the plane is `fill` (0 unless given) in the pictures and 0 in the label.
Nothing is cropped or resampled.

## What it reads

- **URLs.** Each names one zip: a plain `<zip url>`, or `<outer zip>::<inner zip member>`. The picture pattern
  is `params.glob`, not a `::<glob>` part of the URL. Several zips are concatenated in binding order.
- **Pictures** (`glob`, less `exclude`): stored or deflated members that are, by their first bytes, 8 bit JPEGs
  (one, three or four Adobe components), 8 bit PNGs (grey, RGB, palette of 1 to 8 bits, with alpha or without),
  WEBPs or 8 bit AVIFs. Every picture is given as R, G, B. Any other file the glob matches is named in one error
  at open.
- **Alpha** is never returned. Where it is 255 on every pixel of a picture it is left out; a picture with other
  values raises when a region meets it, with where they lie, until the binding says `alpha: ignore`. The label
  does not look at alpha: a picture's class covers its whole rectangle.
- **Order.** By the whole member name, folder by folder, digit runs as numbers. Both arrays use it.
- **The pictures' array.** `zcyx`, c = R, G, B, `uint8`, `access` `plane` (a region that meets a picture costs
  the member, inflated and decoded whole; the last one decoded is kept). Voxel size `None`.
- **The label.** `zyx`, `uint8`, `access` `chunk`: heights and widths were read at open, so a read touches no
  file and decodes nothing. The class of a picture is the name of the folder that holds it directly
  (`set/train/Dead/a.png` is of `Dead`). 0 is the fill and never a class.

## Choosing params

Every choice is made from this snippet's own errors (`harness smoke` shows them); none needs `harness describe`.

- `glob`, `exclude`: without `glob`, or when it matches nothing, the error lists the zip's folders with their
  files per extension. Match by folder; `exclude` is for files a glob cannot avoid.
- `canvas`: bind without it once. The error states the kinds, the range of heights and widths, how many pictures
  fit 64x64, 128x128, ..., the size classes and `canvas: [H, W], of which N% would be fill`. Give that canvas
  where its share of fill is small. Where it is mostly fill, bind size classes: a chain of squares
  (`canvas: [S, S], skip_fitting: [[S/2, S/2]], skip_larger: true`; the smallest class has no `skip_fitting`,
  the last takes the largest picture's canvas and no `skip_larger`), or classes by height and width
  (`skip_fitting: [[H/2, W], [H, W/2]]`). Every picture is then in exactly one array.
- `count`: the planes of the array, from a first open; a wrong count's error states the right one.
- `classes`: makes the array the label. Bind `classes: {}` once: the error lists the folders of the pictures
  the glob chooses with the number of pictures in each and a mapping to start from. It must name the folder of
  every picture the glob chooses, before the size params, so that all size classes of a glob share one mapping.
  Give the label the `urls`, `glob`, `exclude`, `canvas`, `skip_larger`, `skip_fitting`, `count` and `staged` of
  the pictures' array it pairs with: its planes are then that array's. `fill` and `alpha` are refused beside
  `classes`. Pictures in no folder raise.
- `alpha`, `fill`: the pictures' array only; see above.
- `staged: true`: takes the zip whole in one download. Only where it fits the byte cap (not the example's).

## Known limits

- **Open costs the headers.** `io` reads in 1 MiB blocks, so each header costs the block it lies in, and pictures
  smaller than that cost nearly their whole part of the zip: 472,964,961 bytes and 116 s for the example's 537
  pictures, two waits of 30 s included. Each harness command pays it once; staging is not kept between commands.
- **The waits make a wrong url slow to fail**: where a host answers its first request with 404, the error comes
  after 90 s. A staged zip is asked again as a whole download.
- **A job that reads many large pictures meets Kaggle's limit for longer.** A picture of the example is up to
  221 MB in the zip, which `io` asks for in pieces of 8 MiB, four at once. After some gigabytes Kaggle answers 429
  for minutes; `io` waits as the answer says (5 s) and asks again, up to 15 minutes a request, and this snippet
  then waits and asks again in turn. Such a job is slow, not wrong. Nothing here lowers the number of requests
  a picture costs: that is `io`'s piece size.
- The headers are kept per process, by the zip's url and each member's name, offset, lengths and CRC. A zip that
  changes at its url during a job is not noticed by the kept headers (`io` records the validators it saw).
- The class is the folder name, nothing else: no table, no file name pattern. One id per picture, on its whole
  rectangle; it is not an outline of anything in the picture.
- A picture is inflated and decoded whole for any region that meets it (a 10000x10000 picture is 300 MB of
  samples, 400 MB with alpha). Colours are the file's samples; no profile, gamma or orientation is applied.
- WEBP and AVIF, four-component JPEGs, palette and grey PNGs, nested zips, `fill`, `exclude` and stored members
  are `i1085`'s code unchanged and were not exercised on this dataset; the label, the kept headers and the waits
  were also exercised on a synthetic zip (below).

## Example

`examples/kaggle-zakaurrehmanmmu-her2-sish40x.yaml`: nine arrays of pictures and nine labels, all on the one
zip, read by range.

| glob | canvas | pictures | fill | classes |
|---|---|---|---|---|
| `*Amplified Samples/*.png` | 1024x1024 | 10 | 37% | 4 Amplified, 6 Non-Amplified |
| | 2048x2048 | 37 | 49% | 14, 23 |
| | 4096x4096 | 80 | 60% | 32, 48 |
| | 8192x8192 | 49 | 57% | 24, 25 |
| | 10000x10000 | 61 | 33% | 39, 22 |
| `ROI_Normal/*.jpg` | 2048x2048 | 30 | 47% | Normal |
| | 4096x4096 | 141 | 56% | Normal |
| | 8192x8192 | 114 | 68% | Normal |
| | 10000x10000 | 15 | 45% | Normal |

The PNGs are 528 to 10000 pixels high and 667 to 10000 wide, the JPEGs 779 to 10000 and 632 to 10000 (the
record's 859 x 755 to 5451 x 3136 is the paper's statement). Class ids: Amplified 1, Non-Amplified 2, Normal 3.

Tested on the real zip, through the harness's `IO` from `www.kaggle.com` and `storage.googleapis.com`:

- **Open.** From an empty cache the nine arrays of pictures opened in 161 s for 472,964,961 bytes, the 537
  headers, with two waits of 30 s on a 404 (116 s in another run); the nine labels then opened in
  0.0 s for 0 bytes. Before the waits were written, one read per PNG header through `io` alone met its first 404
  at the 115th request, after 17 s, and the next 120 requests later.
- **The label, every plane.** All 537 label planes were read whole. Those of the five PNG arrays were compared
  with heights, widths and folders measured apart from the snippet (each PNG's IHDR inflated from header bytes
  that `io` alone read, the members put into size classes and ordered there): plane k is its folder's id (1 or 2)
  on exactly the rectangle of picture k and 0 elsewhere, 10 + 37 + 80 + 49 + 61 = 237 planes. Each of the 300
  planes of the four JPEG arrays is 3 on one rectangle in the centre and 0 elsewhere.
- **Pictures against a separate decoding** (the member's stored bytes read with `io`, inflated with zlib and
  decoded with `imagecodecs`, placed by hand), read in this order from one job, each plane whole and one 256x256
  region of one channel, with its label plane:
  `Amplified Samples/169281946.png` (755x859, an ordinary RGB PNG, 0..255, mean 181.8, label 1), then
  `Amplified Samples/429483500.png` (9032x7226, **RGB with alpha**, alpha 255 on every pixel, mean 211.9,
  156,237,824 bytes, 9 s, label 1), `Amplified Samples/168138203.png` (872x1408), `ROI_Normal/431714316.jpg`
  (1832x1884, label 3), then a JPEG of another size and in another array, `ROI_Normal/169286198.jpg` (779x3040),
  `ROI_Normal/431749907.jpg` (1910x1574) and the first PNG again: all equal. 246 s and 630,251,361 bytes in all.
- **Alpha.** Of the 50 PNGs with an alpha sample, the 32 smallest by stored size (3045 to 10000 pixels high)
  were decoded through the snippet without `alpha`: all opaque. The other 18 (3.3 GB) were not: after about
  3.4 GB in five minutes, Kaggle answered nearly every request 429 with a wait of 5 s, `io` kept asking from four
  connections, and one picture took minutes. The run was stopped there. See the limit below.
- `harness smoke` from an empty cache: ok, the shapes of the table, the labels' as their raws', 0 errors,
  472,964,961 bytes fetched, 3 min 14 s. Its nine warnings are `label k: record has no dtype for role 'label'`:
  the record describes no label array, the class being a folder name.
- `harness crop --n 4` (seed 1) from an empty cache: 4 of 4 crops, three from the 10000x10000 PNG array (label 1
  on the whole crop) and one from the 8192x8192 JPEG array (label 3); 4 draws rejected for content and 4 as
  unlabelled, which are draws on the fill; 750,837,601 bytes, 4 min 16 s. A crop was looked at: dark in situ
  signals on a light bright-field background. `harness verify` found one fault in each crop, `crop.json has no
  licence`: the issue's record block has none.
- **Most crops come from the largest canvases**: `harness crop` draws an array in proportion to its crop
  positions, and the two 10000x10000 arrays and the two 8192x8192 ones hold most of them. A human should decide
  whether that weighting is wanted.

Tested on a synthetic zip over the harness's range server (8 pictures of 5x5 to 300x200 in three folders: RGB
PNGs, opaque and not opaque RGBA PNGs, JPEGs; megabytes of other members between them):

- as four size classes and as one canvas, every plane of the pictures' array equals the picture at its place
  and the fill elsewhere, and equals the plane `jpeg-png-webp-avif-zip-colour-canvas-glob-i1085` gives for the
  same params; every plane of the label is the folder's id on that rectangle and 0 elsewhere, whole and by
  regions with steps, single rows and single pixels; every picture is in exactly one size class;
- after a first open, five further opens (other params, errors) sent the server no request;
- a server that answers 404, or 429, from some request on and serves again during a wait: open and read succeed
  after waits of 30 s; one that never serves again: `HostRefused` after 30 + 60 s at the first request and after
  30 + 60 + 120 + 120 + 120 s at a later read; a 403 is not waited on;
- the errors: `classes: {}` and a mapping that leaves a folder out list the folders with their pictures, a
  picture in no folder, an id of 0, `fill` beside `classes`, a wrong `count`, a picture that is not opaque.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.

`supersedes` is left empty. The pictures' array reads everything `i1085` reads, by its code, and a maintainer may
decide that it replaces it; `csv-folder-class-png-zip-canvas-glob-i1095` also reads classes from a table and
orders its planes as another raw reader does, so it is not replaced.
