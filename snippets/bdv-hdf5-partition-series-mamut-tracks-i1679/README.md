# bdv-hdf5-partition-series-mamut-tracks-i1679

A raw or a label, by what its urls are:

- **raw**: a **BigDataViewer HDF5 sequence** as one array with a time axis, `tczyx` (the view setups as `c`);
- **label**: the spots of a **MaMuT / TrackMate document** (`<TrackMate>`), painted as `tzyx` instance points on the
  grid that the sequence's `dataset.xml` describes.

Written for issue 1679 (BioImage Archive S-BIAD1682: five light-sheet movies of gastrulating mouse embryos, 9.7 TB),
where `bdv-hdf5-mastodon-spots-i828` reads one time point and refuses the XML (`<Timepoints type="pattern">`). A
directory per movie on an HTTP index:

```
MovieN/dataset.xml          SpimData XML: time points, setups, registrations, which file holds which time point
MovieN/dataset.h5           the master: links only, not read
MovieN/dataset-<i>-00.h5    one partition per time point (1.6 to 2.4 GB), both setups, 5 resolution levels
MovieN/MovieN-mamut.xml     the tracks, 21 to 179 MB
```

## Urls

| entry | urls | what is read |
|---|---|---|
| raw | the HDF5 files as a glob over the directory, `<dir>/::dataset-*.h5`, and `dataset.xml` | the XML whole; of a partition file only what a read needs, by range |
| label | the `<TrackMate>` document and the `dataset.xml` of the image it was made on | both whole (fetched, not ranged); no image |

The snippet takes globs (`io.expand`). A url whose name ends in `.h5` is an HDF5 file and is not touched at open,
except the first frame's; every other url is a document, told apart by its root element (`SpimData`, `TrackMate`).
Every file the XML names for a frame must be among the urls (the error counts the missing ones and names the first),
and an HDF5 url that the XML does not name is refused; the master `dataset.h5` may be among them (`*.h5`) and is
ignored. A sequence kept in one HDF5 file (no `<partition>`) is read the same way with that file as the url; that
was tested on synthetic files only.

## The raw

- **Frames come from `dataset.xml`, never from the names.** The frames are the XML's time points in the order of
  their ids (`<Timepoints type="pattern">` with numbers, `a-b` and `a-b:step`, or `type="range"`), which is
  BigDataViewer's order and the frame number of MaMuT. Frame n is read from the file whose `<partition>` lists that
  time point, in the group `t<id, 5 digits>`. Names sorted as text are not that order (`dataset-100-00.h5` sorts
  before `dataset-99-00.h5`), and the number in a name is not the id either: Movie4's ids are 0..724 **without 52**,
  so `dataset-52-00.h5` holds `t00053` and `dataset-100-00.h5` holds `t00101`, which is frame 100. Movies 1, 2, 3
  and 5 start at id 1.
- **Axes** `tczyx`: `c` is the view setups in the order of their ids (here two, channels 0 and 1), which must share
  size and voxel size; `setup` reads one as `tzyx`. Shape from the setup's `<size>` (x y z); a file whose dataset
  has another shape is refused (the XML is not its own).
- **dtype.** BigDataViewer writes unsigned 16-bit values into `int16` datasets; they are presented as the `uint16`
  they are (the same bits). The first frame's file is opened at `open` for the type; later files must agree.
- **Voxel size** from `<voxelSize>` (unit and x y z): 347 x 347 x 2000 nm.
- **Only level 0** (`t<id>/s<NN>/0/cells`, gzip chunks of 4 x 32 x 32) is read. The files hold four coarser levels
  (2, 2, 1 to 16, 16, 4 in x y z); they are not offered as `scales`, because BigDataViewer rounds their shapes down
  (490 x 631 for 1962 x 2524 over 4) where a scale's shape is rounded up.
- **access `chunk`, and the chunks of a box are asked for at once.** EBI answers a range request after 7 to 10 s
  whatever its length (measured: 4 KiB in 6.7 and 9.7 s, 4 MiB in 8.9 s), so what a read costs is its number of
  requests. h5py finds each chunk through the dataset's chunk B-tree, a request per node not yet held. The snippet
  therefore walks that B-tree itself (version 1 object header, layout message version 3, `TREE` nodes), a level of
  the tree per `io.read_many` call, then asks for all the chunks' bytes in one call, and only then lets h5py read
  the region from what the job now holds. The walk only decides what is fetched ahead: the pixels are decoded by
  h5py, and a file laid out otherwise is read by h5py alone, slower and the same. Groups are looked up by name:
  listing a group, or `visititems`, makes HDF5 walk every chunk index of the file (over 100 requests here).

Measured through the harness's `io`: opening a movie (index page, XML, first partition) about 25 s and 2.3 MB; a
2 x 5 x 27 x 107 box about 40 s and 6 to 10 MB.

## The label

A MaMuT document is a full `<TrackMate>` file: `<AllSpots>/<SpotsInFrame frame=n>/<Spot>` with `ID`, `FRAME` and
`POSITION_X/Y/Z`, and `<AllTracks>/<Track TRACK_ID>/<Edge SPOT_SOURCE_ID SPOT_TARGET_ID>`. It is parsed as a stream
(a 179 MB file is not held as a tree).

- **Frame n of the label is `FRAME` n**, the n-th time point of `dataset.xml`, so it is frame n of the raw read
  through the same XML. The array has as many frames as the XML has time points; most hold a few dozen marked
  voxels and the rest of the volume, or a whole frame, is 0. An empty frame is not refused.
- **Where a spot goes.** Positions are in BigDataViewer's world space, not voxels (the document says `µm`; here the
  world is the x/y pixel grid with z scaled by 5.7637, the registration's `calibration`). A spot is inverted
  through the `<ViewRegistration>` of its frame's time point (the product of its `<affine>` transforms in the order
  listed) and marks `voxel = floor(inverse(position) + 0.5)`, a whole index being a voxel's centre.
- **Values** (`ids`). `cell` (default): one id per cell, a run of spots joined one to one by edges. A division (a
  spot with two successors) ends the mother's id and starts one for each daughter, so two marks of one frame never
  share an id and an id is constant through a cell's life. Ids count from 1 by each cell's first frame, then its
  first spot's `ID`. `track`: `TRACK_ID + 1` of the `<Track>` that lists the spot's edges, constant along the whole
  lineage tree, so sisters share it; a spot without edges gets an id after the tracks'. A track that
  `<FilteredTracks>` leaves out is not painted. Two spots of a frame in one voxel leave the lower id. dtype
  `uint16`, `uint32` from 65,536 ids. Access `plane`: once the documents are read a read costs no bytes and paints
  only the region asked for.

### What is refused, and why it matters here

- **A document made on another image.** `<Settings><ImageData>` states the width, height, slices and frames of the
  image the tracks were made on. Where they are not the XML's setup size and number of time points, open raises an
  error that gives both. Spots at a `FRAME` past the XML's time points, and spots outside the grid, are refused
  too (counted, the first named); nothing is clipped or dropped.
- In S-BIAD1682 this is not hypothetical. What the five documents state, against the five `dataset.xml`:

  | document | its `<ImageData>`: x y z, frames | the `dataset.xml` with that grid |
  |---|---|---|
  | Movie1-mamut.xml | 2549 2201 269, 1010 | Movie1 |
  | Movie2-mamut.xml | 2759 2176 376, 1228 | Movie2 |
  | Movie3-mamut.xml | 2680 1875 285, 950 | **Movie5** (Movie3 is 2554 2242 231, 920) |
  | Movie4-mamut.xml | 2554 2242 231, 920 | **Movie3** (Movie4 is 2524 1962 266, 724) |
  | Movie5-mamut.xml | 2680 1875 285, 950 | Movie5 |

  The deposit's `File_list_annotation.tsv` pairs each `MovieN-mamut.xml` with `MovieN/dataset.h5`. For Movie4's
  document the pixels say otherwise. TrackMate stored each spot's mean intensity per channel
  (`MEAN_INTENSITY_CH1/CH2`); the mean of the raw (through this snippet) inside the spot's sphere, for the 7 spots
  of frame 0 that carry the feature, on the two candidate movies, and with the sphere moved 40 pixels along x:

  | raw frame 0 of | setup 0 at the mark | setup 0, 40 px off | setup 1 at the mark | setup 1, 40 px off |
  |---|---|---|---|---|
  | Movie3 | 0.2 % from the document's value | 4.8 %, 3.8 % | 1.4 % | 52 %, 47 % |
  | Movie4 | 5.2 % | 3.4 %, 7.3 % | 49 % | 49 %, 49 % |

  (mean absolute relative difference; e.g. spot 2000: stored 755.8 in channel 2, Movie3 774.0 at the mark and 185
  and 163 beside it, Movie4 208.5.) So `Movie4-mamut.xml` is bound with **Movie3's** `dataset.xml` and raw. No
  document of the deposit states Movie4's grid. `Movie3-mamut.xml` opens on Movie5's XML by the same rule; that
  pair was not measured on pixels.

### `registration`

Movie3's `dataset.xml` registers every time point by the calibration alone, except **one**: time point 530 (frame
529) carries three more transforms named "Manually defined transformation (Rigid transform defined by
BigDataViewer)". Inverted through them, 20 of that frame's 36 spots fall outside the grid (z up to 281 of 231),
while in world space the spots of frame 529 continue those of frames 528 and 530 (their mean moves by 0.9 pixel a
frame, as everywhere): the tracks were made without that transform. With the default, `own`, open therefore raises
the outside-the-grid error, which says that all such spots lie at frames registered otherwise than the first one
and lists those frames. `registration: first` then reads every frame through the first time point's registration.
The pixels agree. Of the 6 spots of frame 529 measured (those whose voxel lies inside the grid either way; mean of a
3 x 13 x 13 box of the raw at the voxel), setup 1 reads 1384 through the first time point's registration and 164
through the frame's own, setup 0 256 and 131. The own-registration values are background, and they are what the
document stores as those spots' `MEAN_INTENSITY` (131 and 165 for channels 1 and 2): the features were computed with
the transform in place, and the cells are where the calibration puts them.

Choose it only on that error; where time points are truly registered apart (drift correction that the tracker
saw), the default is right and no spot falls outside.

## Params, and how each is chosen

None needs `harness describe`; each misfit raises an error that lists what the files offer.

- **`setup`** (optional): a view setup's id. Raw: that setup alone as `tzyx`; needed where the setups differ in
  size, which the error says, listing them with name, channel and size. Label: the setup whose registration is
  used; needed only where the setups are registered differently at some time point (the error lists them).
- **`ids`** (label, optional): `cell` (default) or `track`, above.
- **`registration`** (label, optional): `own` (default) or `first`, above; chosen from the error.

## Known limits

- Level 0 only; no `scales`. A time point whose setups lie in different files is read one setup at a time (`setup`).
- `<MissingViews>` with entries, a partition that renumbers its setups, an `ImageLoader` other than `bdv.hdf5`
  and a `<Timepoints>` type other than `pattern` and `range` are refused.
- A spot is one voxel: `RADIUS` (6 to 12 pixels here) is not painted. Spot names, features and
  `CELL_DIVISION_TIME` are not read.
- A document without `<ImageData>` numbers is checked only by its frames and by its spots lying inside the grid.
- The whole document is fetched and parsed at every open of a label (20 MB: 3 s to parse) and a whole label frame
  is as large as a raw frame of one setup (2.6 GB for Movie3), so read regions, as the harness does.
- Every read of a new frame opens another partition file: 4 to 6 requests before the first chunk.

## Tested on

`s-biad1682-mouse-gastrulation-lightsheet-cell-tracks`: `harness smoke` on the example binding (Movie3 with the
tracks of `Movie4-mamut.xml`, and Movie4) is ok, 27.6 MB fetched. Beyond smoke:

- Movie4, frame 100 after frame 0: the read opened `dataset-100-00.h5`, equals `t00101/s00/0/cells` of that file
  read with h5py alone, and differs from frame 0's patch.
- The label on Movie3 with `registration: first`: 23,645 marks, every spot of the document, in all 920 frames (7
  to 44 a frame), 135 cell ids, or 15 lineage ids with `ids: track`; without the param and on Movie4's XML it is refused as described.
- On a synthetic sequence (12 partitions named by index, time point ids with a gap, two setups, a registration
  that differs between frames, a lineage with a division): 60 random regions of the raw (ints, slices, steps)
  equal the array that was written; every chunk h5py needs for a box was asked for ahead by the B-tree walk; 200
  random regions of the label equal the same slices of the whole label; ids as stated above for `cell` and `track`;
  each refusal above raises its error.
