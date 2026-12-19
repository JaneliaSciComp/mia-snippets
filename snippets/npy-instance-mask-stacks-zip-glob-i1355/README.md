# npy-instance-mask-stacks-zip-glob-i1355

Reads **instance masks kept as NumPy `.npy` stacks**, one file per image, that are members of a zip, and presents
them as one `zyx` array of instance ids: one file per z plane, in sorted name order. A file holds one binary mask
per object:

| shape | what it is |
| --- | --- |
| `(instances, y, x)` | one mask per instance |
| `(instances, 1, y, x)` | the same with a second axis of length one, which is dropped |
| `(0, y, x)`, `(0, 1, y, x)`, or an empty array of any shape (`np.array([])` is `(0,)`) | no instance: a plane of zeros |

The two shapes may be mixed in one folder, and the number of instances differs from file to file. Values are
`0` and `1` (`False` and `True`) in a bool, integer or float dtype.

Why it exists: `npy-channel-planes-zip-glob-i705` takes one fixed index of 3-D files of one shape (so the first
instance only, and it refuses a 4-D file or another count), `npy-planes-zip-glob-krokicki-179` stacks 2-D files,
and `npz-instance-masks-zip-glob-krokicki-114` makes this merge but from `.npz` files with the keys `masks` and
`class_labels`.

A file is what `np.save` writes: a text header (shape, dtype, C or Fortran order) followed by the values. The
header is parsed with `numpy.lib.format` and the values are taken from the member's bytes. Nothing is unpickled.

- **URLs.** Each url is a zip: `urls: [<zip url>]`. The files inside it are chosen by `params.glob`, not by a
  `::<glob>` part of the url, which raises with the url and glob to write instead: the harness's `fetch` and
  `stage` fetch every binding url, so the zip is one download where a member glob is one per file. Several urls
  are concatenated in binding order; a zip named twice raises.
- **Ids.** Mask `k` of a file's stack (counted from 0) has the id `k + 1`; 0 is background. Ids are unique
  within a plane, not across planes. A mask that covers nothing has no pixel, so its id is missing from the
  plane. `uint16`; a file with more than 65535 instances raises.
- **Overlap.** Where two masks overlap, the one covering fewer pixels is on top (of two that cover as many, the
  later in the stack). A small object on a large one stays whole and the large one keeps the rest of its pixels.
  Every pixel that some mask covers is nonzero.
- **Only 0 and 1.** A mask that holds any other value (2, 0.5, 255, a NaN) raises at `read` of its plane, naming
  the file, the mask, the values and how many there are. Nothing is thresholded: such a file holds ids or
  measurements, not one mask per instance.
- **Axes.** Always `zyx`, also for one file. A mask's rows are `y` and its columns `x`. The z axis is a stack of
  independent images in name order, not depth. Names sort as strings, which is the order
  `jpeg-png-zip-rgb-glob`, `png-zip-grey-glob-krokicki-92` and the other zip glob snippets give the images.
- **Pairing with a raw.** Plane i is the i-th match of `glob`, so it is the mask of the raw's plane i when the
  two folders hold the same stems. `params.images` has that checked at open (below).
- **macOS sidecars** (`__MACOSX/...`, `._name`) are never matched, whatever the glob: they are named like the
  file they describe and are not arrays.
- **Open.** `open_array` reads the zip's directory and the header of the first file (for a deflated member its
  first few kilobytes). When that file is an empty array without a height and width, the following headers are
  read up to the first that states one. No other file is looked at.
- **Read.** `read` reads the file of each z plane it is asked for, its masks one after the other (one mask in
  memory, not the stack; a Fortran-ordered file is read whole), to the member's end, where `zipfile` checks its
  CRC. The plane is merged whole whatever the region, since which mask is on top depends on how many pixels
  each covers. The last plane merged is kept, so further patches of it cost nothing. Each file's height and
  width are checked against the array's.
- **Access.** `plane`.
- **Transport.** The zip is read by range through `io.open` (1 MiB blocks, cached). Masks deflate to almost
  nothing, so many files lie in one block. A server without Range raises `NeedsFetch` and the zip is staged
  whole with `io.fetch`.
- **Voxel size.** `None`: an `.npy` file is its values and nothing else.

## Params and how they are chosen

No param needs `harness describe`: each error lists what to choose from.

- **`glob`** (always needed): `fnmatch` pattern over the zip's member names (`*` also crosses `/`), e.g.
  `H2B-GFP/train_mask/*.npy`. A pattern without wildcards names one file. Without it, or when it matches
  nothing, open raises with what the zip holds as `<folder>/*.<extension>` patterns and counts, e.g.
  `H2B-GFP/train_image/*.png (1529), H2B-GFP/train_mask/*.npy (1529)`; `harness list <zip url>` gives the names
  themselves. It is declared `required: false` so that the snippet, not the loader, answers a binding without
  it. One array is one folder of masks; folders that pair with different raws are separate labels.
- **`images`** (optional): the pattern of the image files in the same zip that the masks pair with, as the raw's
  binding names them, e.g. `H2B-GFP/train_image/*.png`. Open raises unless both patterns match the same stems
  (file name without folder and extension) in the same sorted order, and says which stems are on one side only.
  Nothing of an image is read. Give it whenever the raw is read from the same zip: the harness compares a
  label's shape with its raw's, and equal counts do not say the files are the same ones.

`smoke` reads one plane. A later file that is not an `.npy`, has another height and width or holds a value other
than 0 and 1 shows when its plane is read: in a crop round, or with `harness describe --binding ... --planes N`.

## What is refused, with the reason in the message

- a url with a `::` part (the message gives the url and `glob` to write); a url that is not a zip;
- a member that does not start with the `.npy` magic bytes (an `.npz` is named as such);
- an object array (its values are pickled); a structured, complex, string or other dtype that is not bool,
  integer or float;
- a 2-D file (the message names `npy-planes-zip-glob-krokicki-179`), a 4-D file whose second axis is longer
  than one, any other number of axes;
- a format version other than 1.0, 2.0 or 3.0, a header that does not parse or claims more than 10,000 bytes;
- a file shorter than its header's shape needs; more than 65535 instances;
- a mask with a value other than 0 and 1;
- a file whose height and width are not the array's; a set in which no file states a height and width;
- with `images`: stems that do not pair.

At open these concern the first file; for a later file they are raised at `read` of its plane.

## Known limits

- The instance axis is the file's first. A `(y, x, instances)` file is not read here: by its shape it is taken
  for `y` masks of `x` by `instances`, so the binding's author knows the layout from the dataset.
- Overlapping masks cannot both keep all their pixels in one plane of ids; the larger loses the overlap, and a
  mask wholly under smaller ones would lose its id. No param chooses another rule.
- The files carry no class. All masks of a file are one label; a set with classes needs another snippet.
- An empty file says nothing about its size, so its plane is not checked against the array's.
- `images` looks at one zip at a time: a raw in another zip is not checked.
- Only the first file is looked at when the array is opened. A binding is safe once every plane has been read,
  as was done for the example.

## Example

`examples/mendeley-hrjn4dy6z9-micronuclei-segmentation.yaml`: MicroNucML at Mendeley Data, two zips of 224x224
tiles of H2B-labelled nuclei with one `.npy` mask stack per tile, one binary mask per micronucleus. Four raws
(read by `jpeg-png-zip-rgb-glob` and `png-zip-grey-glob-krokicki-92`, as in the issue's draft) and four labels
read by this snippet, each `zyx` uint16 with the shape of its raw.

Both zips were downloaded once (90 MB) and every `.npy` read with `np.load(allow_pickle=False)`; that settles
what the issue left open:

| | GFP `train_mask` | GFP `test_mask` | mCherry `red_mask` | mCherry `grey_mask` |
| --- | --- | --- | --- | --- |
| files | 1529 | 300 | 308 | 210 |
| `(N, 224, 224)` / `(N, 1, 224, 224)` | 1529 / 0 | 300 / 0 | 194 / 114 | 139 / 71 |
| N, least to most | 1 to 22 | 1 to 15 | 1 to 5 | 1 to 5 |
| instances | 2967 | 614 | 477 | 312 |
| files with N = 0, masks that cover nothing | 0, 0 | 0, 0 | 0, 0 | 0, 0 |
| values other than 0.0 and 1.0 | none | none | none | none |
| files whose masks overlap (pixels) | 1 (2) | 0 | 0 | 1 (4) |
| instances that are one 4-connected component | 2956 | 611 | 475 | 312 |
| stems equal to the image folder's, in order | yes | yes | yes | yes |

All files are `.npy` 1.0, C order, float32, and every member of both zips is deflated. A mask covers 2 to 226
pixels (median 18 to 23 by folder).

- **Against `np.load`.** Every plane of the four arrays (2347), read through the loader and `io` from the two
  zips on a local range server, equals a merge made independently from `np.load`'s stack (larger masks painted
  first), and its nonzero pixels are exactly the union of the file's masks. Every one of the 4370 instances keeps
  pixels of its own.
- **Overlap.** The two files with an overlap: `train_mask/10 Gy_GFP-H2B_A1_1_2023y06m24d_15h57m-27` (masks of 22
  and 35 pixels share 2) and `grey_mask/mCherry-H2B_B3_1_2022y08m08d_13h45m-7` (5 and 18 share 4). The smaller
  keeps the shared pixels.
- **Over the network.** Through the harness's `io` from the S3 host, by range, each whole and as a 128x128 box,
  equal to `np.load`'s merge: `H2B-GFP/train_mask/Plate 1_GFP-H2B_E18_1_2022y12m03d_15h30m-26.npy` `(2, 224, 224)`,
  then in the mCherry zip `grey_mask/mCherry-H2B_B3_1_2022y08m08d_13h45m-24.npy` `(1, 224, 224)`,
  `grey_mask/mCherry-H2B_B2_1_2022y08m08d_13h45m-1.npy` `(2, 1, 224, 224)`,
  `red_mask/mCherry-H2B_B3_1_2022y08m08d_13h45m-24.npy` `(2, 1, 224, 224)` and
  `red_mask/mCherry-H2B_B2_1_2022y08m08d_13h45m-1.npy` `(3, 1, 224, 224)`.
- **By eye.** Six tiles (the four mCherry files above and one of each GFP folder) drawn with their masks'
  outlines: the outlines lie on the small bodies beside the nuclei. The tiles are square, so the shapes alone
  would not show swapped rows and columns.
- **Harness.** `harness smoke` of the binding: ok, 9.4 MB fetched, the one warning per label that its dtype
  `uint16` is not the record's `float32` (a label is presented as integers, SPEC §2). `harness crop --n 8` made
  8 crops; `harness describe --binding --planes 40` found one component per id on all but one of the 160 planes
  it measured.

The snippet's reading of the format was also tested on `.npy` files written for the purpose, through the loader
and `io` over the harness's range server: deflated and stored members, a server without Range, several zips,
mixed shapes and counts, C and Fortran order, both byte orders, bool, integer and float dtypes, format versions
1.0 to 3.0, overlaps and ties, empty files first and between others, regions with steps, negative steps and
single indices against numpy's own indexing, a member with a wrong CRC, `images`, and each refusal above. Those
tests are not part of the snippet directory. The example binding's `snippets_commit` is the commit before this
snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a commit
that contains the snippet.
