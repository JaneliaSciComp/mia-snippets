# ilastik-pixel-labels-zip-i435

Reads the brush labels of an ilastik **Pixel Classification** project (`.ilp`, an HDF5 file) that is a member of
a zip, as one array: one plane per image file of the same zip (`zyx`, or `yx` for one file), the planes in the
order of the files' names, so that the array pairs with a raw that reads those files by glob.

It supersedes `ilastik-pixel-labels-zip-i563` (which superseded `ilastik-pixel-labels-zip-krokicki-368`) and
reads what those read, with the same result (see "Tested"). It was written for
`zenodo-19634700-sh-sy5y-phase-contrast-neurites`, whose project `ilastik\model\Ilastik1_probably_working.ilp`
(ilastik 1.4.1, 11 grey images, all painted on) both refuse:

- **Member names with `\` between folders.** The record's zip was written on Windows by a tool that kept the
  system's separator, so its members are named `ilastik\training_images_preprocessed\0.63%_Sn1.tif` and a folder
  is the entry `ilastik\model\`. To the zip such a name is one string without a folder. The older snippets take
  a member's file name after its last `/`, compare the whole name with the lanes and find no lane for any file.
  Here a member's file name is what follows its last `/` or `\`, and an entry that ends in either is a folder.
- **One label as a mask** (`label`), chosen by its name in the project, for a binding that has one `label_key`
  per class. The error for a name the project does not have lists the project's names, which nothing else
  shows.

## How ilastik stores the labels

- `Input Data/infos/laneNNNN/Raw Data` describes input image NNNN (a "lane"): `filePath` (relative to the
  project, or absolute; here `selection/bckgnd_clear/0.63%_Sn1.tif`, a folder the zip does not have),
  `nickname` (the file name without its extension, unless a user changed it; here `0.63%_Sn1`), `shape` and
  `axistags` (vigra's JSON; the keys in order are the image's axes: `y`, `x` here for `[1936, 2592]`, `y`, `x`,
  `c` for an RGB image). Each axis has a `resolution`, 0 when unknown, and `axis_units` names its unit.
- `PixelClassification/LabelSets/labelsNNN` is the label set of lane NNN. It holds datasets `block0000`,
  `block0001`, ... (uint8), each the bounding box of the painted pixels in one tile of the image, with a
  `blockSlice` attribute: the block's place in the image, one `start:stop` per axis (here
  `[1012:1182,1162:1260,0:1]` for a block of shape `[170, 98, 1]`). Labels have one channel, so a block of an
  image with a `c` axis is `0:1` along it, and a block of an image without one has that channel as an axis more,
  after the image's. A lane nobody painted on has an empty group.
- `PixelClassification/LabelNames` names the values: 0 is not labelled, k is the k-th name. Here
  `Background`, `Body`, `Neurite`, so 1 is Background, 2 Body and 3 Neurite.

## What it reads

- **URL.** Exactly one, `<zip url>::<member>.ilp`, the member written as the zip names it
  (`...zip::ilastik\model\Ilastik1_probably_working.ilp`). A deflated member is staged whole with `io.fetch`
  (`access: file`; the project here is 16.6 MB); a stored one is opened by range with `io.open` and h5py's
  file-object driver (`access: plane`). `io.list` reads the zip's directory for the image names. No image file
  is read: sizes come from the project.
- **Planes.** `params.images` is a glob over the zip's member names, written with the separator those names
  have; its matches are the planes, sorted by member name as strings (`order: name`, how `tiff-zip-glob-rgb` and
  `jpeg-png-zip-rgb-glob` stack a raw) or by file name with runs of digits compared as numbers
  (`order: natural`, how `tiff-zip-staged-glob-krokicki-53` and the canvas glob readers do). For zero-padded
  names the two are one order and `order` is not needed; where they differ, open raises until the binding says
  which. Here they differ: by name `10%_Sn5.tif` is plane 5, before `2.5%_Sn2.tif`; by number it is plane 9.
- **Which lane is a file's plane.** A lane names a file when the last part of its `filePath` is the file's name,
  or its `nickname` is the file's name with or without the extension. The file's name is what follows the last
  `/` or `\` of the member's name, and the last part of a `filePath` likewise. The order of the lanes is never
  used (here lane 9 is `10%_Sn5`, plane 5). Where pixels depend on it the naming has to be unambiguous, and
  anything else raises with the lanes concerned:
  - every matched file must be named by a lane, so a glob that matches something the project does not know
    (the `.ilp` itself, another folder's images) is refused and not read as empty planes;
  - a file may be named by one lane that holds labels at most;
  - a lane that holds labels may name one of the matched files only. A glob over two folders that hold files of
    the same names (here `ilastik\training_images_*\*.tif`: the raw and the preprocessed copy of each image)
    is refused for that reason; each folder is its own array.

  Lanes without labels paint nothing, so which file they stand for changes no pixel and they are not held to
  this.
- **A plane** is zeros of the image's height and width with the lane's blocks written at their `blockSlice`.
  A file whose lane has no labels is a plane of zeros. The size is the one the project states for the lanes of
  the matched files (`shape` read through `axistags`).
- **Values.** Without `label` they are returned as stored, in the blocks' dtype (`uint8`): 0 not labelled, k
  the k-th of `LabelNames`. With `label: <name>` the array is the `uint8` mask of that label: 1 where the stored
  value is the one of that name, 0 elsewhere, which is a pixel nobody painted or one painted as another label.
  These are scribbles, not a segmentation: most pixels of an image are 0, which means nobody said what they
  are. A stored value above the number of names raises at read.
- **Sizes.** Without `canvas` the matched images must have one size; if not, open raises with every size and its
  files, from which the globs of one array per size are written. With `canvas: [height, width]` every plane has
  that size and an image's labels lie where the canvas readers of a raw put the image: its corner at row
  `(height - h) // 2` and column `(width - w) // 2`, 0 around it. An image larger than the canvas raises at
  open; nothing is cropped or resampled.
- **Axes.** `zyx`, one z plane per file, also for one file (z of 1). `axes: yx` gives the one matched file
  without a z axis. z is the order of the files, not a depth.
- **Reads.** Only the parts of the blocks that lie under the requested region are read from the file, into
  the smallest window that holds the region; ints, slices of either direction and any step give what numpy
  gives on the whole array. A whole plane is cheap (a few small blocks), which is why the array reports
  `plane` or `file` and never `chunk`: the harness then searches a plane for its sparse strokes.
- **Checked at open** (attributes and shapes only, no label values): each block's `blockSlice` is
  `[a:b,...]` with one range per image axis, or one more for the channel; the dataset has that extent and lies
  inside the image, is the plane `0:1` of every axis but y and x, holds whole numbers, and no two blocks of a
  lane overlap.
- **Voxel size.** `{"y": ..., "x": ...}` in nm when every lane that names a matched file states the same pixel
  size: a `resolution` above 0 for y and x in its `axistags` and a unit in `axis_units` that is `nm`, `um`
  (`µm`, `micron`, `micrometer`) or `mm`. Otherwise `None`, as here: the lanes' resolution is 0, vigra's
  "unknown". There is no z entry.

## Params

- `images` (always needed; declared optional so that a binding without it gets this snippet's error, which
  lists the zip's files): the glob of the image files, e.g. `ilastik\training_images_preprocessed\*.tif`, or
  `mitofi_scribbles/fields/field_1[2-5]_*.tif` in a zip written with `/`. Use the paired raw's glob. `*` also
  crosses the separators, so anchor it at the folder; `\` in the pattern is that character and escapes nothing.
  No match raises with the zip's files; a match that no lane names raises with every lane's `filePath`,
  `nickname` and number of label blocks, which is also the way to see which images were painted on.
- `count` (optional): the number of files `images` must match, the paired raw's count. Open fails on another
  number.
- `label` (optional): one name of the project's `LabelNames`, written as it is there (`Neurite`, not
  `neurite`). The project's names are not in any listing: give any text (`label: '?'`) and the error lists every
  stored value with its name, `1 'Background', 2 'Body', 3 'Neurite'` here. Use it for one binary label per
  class, each with its own `label_key`; leave it out for one semantic label with the values as stored. A name
  that two values share raises too, and such a project is read as stored.
- `axes` (optional, `zyx` or `yx`): `yx` when the paired raw is one image that its snippet reads as `yx`
  (smoke reports the raw's shape with two entries). `images` must then match one file; with more, open raises
  and lists them.
- `order` (optional, `name` or `natural`): only when open asks for it. The error shows the first plane at which
  the two orders differ; take the order the raw's README states for its planes.
- `canvas` (optional, `[height, width]`): only for images of differing size bound as one array, with a raw read
  on the same canvas by a snippet that centres each image (`tiff-png-zip-canvas-glob-i393`,
  `tiff-grey-lut-zip-canvas-glob-i493` and the like; the raw's README says where it puts an image): y and x of
  the raw's shape as smoke reports it. The size error names the smallest canvas that holds every image.

None needs `harness describe`: the errors above list what the zip and the project offer.

## Tested

- `zenodo-19634700-sh-sy5y-phase-contrast-neurites` (the example binding; member names with `\`): with
  `images: ilastik\training_images_preprocessed\*.tif`, `count: 11`, `order: name` the array is zyx
  `[11, 1936, 2592]` uint8, `access: file`, voxel size `None`. The stored values and each of the three `label`
  masks equal an independent painting of the blocks with h5py, 600 regions equal numpy indexing, and the strokes
  lie on their own image: 99.66% of the painted pixels have the class that the classifier's output of the same
  image gives them, against 42% to 49% with the planes shifted by one or flipped, and 72.5% with the planes in
  lane order (see the binding's reasons). The glob of the raw folder (`ilastik\training_images_raw\*.tif`, the
  same file names) gives the same array, and one file with `axes: yx` its plane.
- After that, the zips written with `/` that the superseded snippets were tested on, each label of their
  example bindings read by the snippet the binding names and by this one: the same axes, shape, dtype, voxel
  size, access and values. `zenodo-4311473-ilastik-intestinal-organoid-brightfield`
  (`ilastik-pixel-labels-zip-krokicki-368`): zyx `[20, 1552, 2080]`, 21450 labelled pixels.
  `zenodo-23857687-mitofi-mitochondria-morphology-labels` (`ilastik-pixel-labels-zip-i563`): 12 arrays, 83029
  labelled pixels, the eight `yx` ones with their pixel size.
- Synthetic projects through the loader: one project and its images in a zip named with `/` and in one named
  with `\` give the same array, which `ilastik-pixel-labels-zip-i563` also gives for the first and refuses for
  the second; `order`, `axes: yx`, a stored (not deflated) project, names that mix both separators; `label`
  for every name against the stored values, and its refusals (a name the project lacks, one two values share, a
  project without names); folder entries left out of the listing in an error.

## Known limits

- Pixel Classification brush labels only. An Object Classification project labels objects, one value per object
  of a segmentation, and has no `PixelClassification/LabelSets`; it is refused with its `workflowName` and
  top-level groups. Autocontext and other workflows that keep label sets under another group are not read either.
- The project must be a member of the zip that holds the images, and not of a zip inside a zip. A project at a
  plain URL, or one whose images are in another archive, needs another snippet.
- `\` is taken as a folder separator in every zip. A zip written with `/` whose file names themselves contain a
  `\` (possible on Unix, not on Windows) has those names cut at it; the lanes' `filePath` was always cut at
  both.
- 2D images only: a lane with a z or t axis longer than one plane (a volume, a time series, or a stack loaded
  as one lane) raises when it holds labels. The one extra block axis accepted is a channel after the image's
  axes, of length 1; any other extra axis raises.
- A lane whose `Raw Data` info has no `shape` and `axistags` (projects of older ilastik versions) gives no
  image size. Such a lane that holds labels raises; without labels its file is a plane of zeros of the size the
  other files state, or of the canvas. The image files are not opened to find out.
- A file is matched by name only. A project whose images were renamed after labelling, or copied into the
  project (`location: ProjectInternal`) under a changed nickname, is refused, not guessed. Nothing but the
  names says which image a plane's labels were painted over; the example binding's reasons give what was
  checked for the tested project.
- Two labelled lanes for one file (the same image loaded twice and painted twice) raise; they are not merged.
- `label` gives one label per array. A mask of several labels together is not offered.
- The canvas places an image by the size the project states for it. A raw whose snippet pads in another way
  (image in a corner) does not pair with it.
- The classifier, feature selection and the prediction export settings in the project are not read.
