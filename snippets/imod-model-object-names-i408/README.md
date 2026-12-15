# imod-model-object-names-i408

A label only. Draws the objects of one IMOD binary model (`IMODV1.2`, what 3dmod saves) that a binding chooses
**by their names**, as a `zyx` label on the model's own image grid: a uint8 mask of 0 and 1, or instance ids, one
per object. Written for EMPIAR-13028 (issue #408): 131 models of synaptosomes in which a class is many objects (a
synaptic vesicle per object, up to 784 objects in one model) and the numbers and names differ in every model.
`imod-model-mesh-lines-krokicki-242` takes objects by number and lists the first 100 of a model. This snippet
draws what that one draws, in the same way, and differs in four things:

- **Objects are chosen by name pattern** (`names: "*_SV.*; *.ves.*"`), with `exclude` and a check that no object
  was forgotten (`others`).
- **The error lists every object of the model**, however many, after a summary of its name forms.
- **Instance ids** (`ids: instance`): each object's voxels hold that object's number in the model.
- **Objects without a mesh are their contours.** In this deposit hundreds of vesicles have a contour on every
  section and no mesh; a mesh is used where an object has one.

It reads one url, the model, whole at open (0.03 to 51 MB in the tested deposit), so that a param that does not
fit can be answered with what the file holds. Reads cost no further bytes (`access: file`). The raw is bound
separately (an MRC volume read by `mrc-http-3`); smoke's shape check holds the two together.

## Params

- `names` (str): patterns for the names of the objects to draw, separated by `;`. `fnmatch` syntax with case
  kept: `*` any run of characters, `?` one character, `[..]` one of a set (`*.[wW]eird.*`). A pattern is compared
  with the whole name; blanks around the pattern and around the name are removed first (the deposit has
  `'PSD (GLU1) '`). `#7` is object 7 by its 1-based number, as 3dmod and imodinfo number them (the order of the
  `OBJT` chunks): the way to name an object that has no name, or one of two with the same name. An object is
  taken once however many patterns fit it. A pattern that fits no object is not an error, so one set of patterns
  can serve models that name a class in two ways; a label that takes no object at all is an error.
  **How it is chosen:** leave `names` out. The error lists the model's name forms, each run of digits written
  `N`, with the number of objects of that form and their numbers (`'GLU.N_SV.N' 195 (4-198)`), and then every
  object as `number: 'name'`, followed in brackets by whatever limits how it can be drawn. Nothing else is
  needed; say in `reasons` which forms are which class.
- `exclude` (str): patterns, as in `names`, for objects that `names` fits and the label leaves out: a narrower
  class inside a wide pattern (`*MVB*`, the vesicles inside multivesicular bodies, out of `*.ves.*`), or single
  objects that an error says cannot be drawn (`#103`).
- `others` (str): patterns, as in `names`, for every object the label does **not** draw: what the binding's other
  labels of the same model take, and what is left out on purpose. When it is set, an object that the label does
  not draw and that `others` does not fit is an error listing those objects. That is how a name that no label
  took is found: a snippet sees one label, so the binding states the rest. Left out, nothing is checked. It
  never changes what is drawn.
- `ids` (str): `binary` (default), 1 where any chosen object is; or `instance`, where each chosen object's voxels
  hold its 1-based number in the model (uint16, or uint32 for a model of more than 65535 objects). The numbers
  of objects not chosen stay unused, so ids are not consecutive, and an id is the same object in every label of
  the model. Where two objects overlap, the one later in the model stays. Choose `instance` where the model
  holds one object per instance (a vesicle each) and `binary` where the objects together are one region.
- `draw` (str): `fill` (default) or `outline`. A contour drawn around a body (a vesicle) is filled. A contour that
  traces a thin structure (a membrane) is that structure only as an outline; filled it is what the membrane
  encloses. Open objects, open contours and contours through z have no inside: the error for `fill` names them.
- `between` (str): `mesh` (default) or `none`, below.
- `y_origin` (str): `top` (default) for an MRC raw read in stored row order, `bottom` for a raw stored top-down.

## What is drawn

Per chosen object, on section `k`:

| object | `draw: fill` | `draw: outline` |
|---|---|---|
| closed, contours on single sections, with a mesh | inside of its contours of `k` (even-odd) or of the mesh's cut at `k` | the contours of `k` and the mesh's cut, as lines |
| closed, contours on single sections, no mesh | inside of its contours of `k`; refused if they skip sections of its range | the contours of `k` |
| a mesh and no contour (3dmod's "Saved isosurface") | inside of the mesh's cut | the cut, as lines |
| open object, or closed with open contours | refused | the same lines |
| any contour running through z | refused | every contour as a 3D line; no mesh |
| contours whose z is between sections | refused | refused |
| a contour with a coordinate that is not a finite number | refused | refused |
| scattered points | refused | refused |
| no contour and no mesh | nothing: the object is taken and its id never appears | nothing |

A refusal is an error at open that lists the objects concerned by number and name; `exclude` leaves them out.

- **Grid.** `shape` is the image size in the model header (`xmax, ymax, zmax` -> `(z, y, x)`). Model coordinates
  are taken as pixel indices of that image: x in `[i, i+1)` is column `i`, and a point drawn on section `k` has
  z = `k`. `MINX` (the model-to-image transform) is not applied. Bind the model only to the image it was drawn
  on; smoke's label-against-raw shape check is the guard.
- **A contour's section** is the one most of its points round to (IMOD's rounding, `floor(z + 0.5)`). A contour
  whose points lie on two neighbouring sections (a point dragged one section off, 4 contours in the deposit) is
  filled on the section holding most of them; one that reaches further runs through z.
- **z between sections.** A contour on one section whose z is more than 0.05 from a whole number was not drawn
  on this grid, and its object is refused. See *Known limits*: four models of the deposit are like this.
- **Rows (`y_origin`).** IMOD's y counts up from the bottom of the image as 3dmod shows it. In an MRC file that
  is the first stored row, so for an MRC raw read in stored order row = y: `top`. A TIFF's rows are stored
  top-down and 3dmod flips them, so there row = ny - y: `bottom`. Chosen by the raw's format, not by looking.
- **`between: mesh`.** A triangle of the object's mesh is cut by the plane z = `k`; a corner on the plane counts
  as above it. Only the meshes of the finest resolution the object has are used. On a section that carries
  contours the result is the union of the contours and the cut. An object without a mesh is drawn from its
  contours alone, which is complete when they are on every section of its range, as IMOD's sphere
  interpolation leaves them; when they skip sections the object is refused, because nothing says what lies
  between. **`between: none`** draws the contours alone for every object of the label: a section without one is
  0, which then means "not drawn", not background.
- **Fill** is even-odd within one object, for contours and for the cut: a pixel is set when its centre is inside
  an odd number of the object's closed lines. Contours of fewer than 3 points are not filled. Objects are
  painted one after the other, so two objects never cancel each other.
- **Lines** are sampled every half voxel of each segment's longest extent and mark the voxels they fall in.
- **Outside the image.** Points beyond the grid are kept for the geometry and what falls outside is not drawn
  (some 30 objects of the deposit reach up to 10 pixels past an edge).
- **Voxel size.** `None`: a model's `pixsize` and `zscale` are display settings; the raw's header calibrates.

The opened array carries `objects` (number -> name of what is drawn) and `not_taken` (the rest of the model).

## Known limits

- **A model that is not in pixels of its image is refused, not rescaled.** In DA/0056_15, DA/0247_16,
  GLU/0247_16 and DA-PSD/0056_4 every point is about 1/15.588 of a pixel coordinate: a plasma membrane 18 pixels
  wide, contours 0.0641 apart in z, all between z 301 and 322 of 600. Their `MINX` chunk holds a current scale of
  15.588 (the tomogram's pixel size in A) and a translation of (7.794, 3.897, 4676.4) A = (0.5, 0.25, 300)
  pixels, where a model drawn on its own image has scale 1 and no translation (DA/0056_0). It is what 3dmod
  does to a model drawn on an image with one header when it is loaded on another. The points would come back
  as `p * 15.588 - translation`, but on which image they were drawn the file does not say (DA-PSD/0056_4 would
  lie on z 39..127 of a 600-section volume), so nothing is assumed. A snippet that rounds z draws these models
  as a blob of a few pixels on six sections and reports no error.
- The mesh is the model's, not checked against its contours: a mesh made before the contours were last edited
  is drawn as it is.
- Only triangle lists are read from a mesh (index commands -25 and -23, all that `imodmesh` writes and all this
  deposit holds); another command raises. A mesh whose cut is not closed on some row raises on a `fill` read of
  that row, naming the object, rather than filling the row to the image's edge: in the deposit two objects of
  18,501: the plasma membrane of DA/0092_9, a class drawn as an outline, and 'GLU.001_POST_Saved isosurface' of
  GLU/0075_21. It is found by a read, not at open.
- Even-odd fill: two bodies of one object that overlap are 0 where they overlap.
- `ids: instance` keeps one id where objects overlap (the later object). A vesicle inside a larger chosen
  object (an intraluminal vesicle and its multivesicular body in one label) hides that part of the larger one.
- Matching is by name only. A model that names two classes alike cannot be split by pattern; `#N` can.
- Lines are one voxel wide: a traced membrane's line, not its thickness.
- Models with the flipped-y/z flag (`imod-models-mrc-grid-i532` reads those), ASCII models and older binary
  versions are refused. Scattered-point objects are not drawn (`imod-model-zip-spheres-i433` draws those).
- One model per label, read from a plain url by range requests.

## Tested on

`empiar-13028-cryo-et-da-glu-synaptosomes`. The example binds DA/0056_0 (34 objects) and, after it, GLU/0075_5
(198 objects), each to its tomogram (zyx 256 x 1024 x 1024, `mrc-http-3`).

- **Smoke, crop, describe.** `harness smoke` on the example: ok, 9.7 MB. `harness crop --n 4`: 4 crops, and
  `harness preview` shows the vesicle outlines on the vesicles and the membrane line on the membrane.
  `harness describe --binding`: the vesicle labels have one 4-connected component per id on every sampled plane
  (plane 128: 9 ids in 0056_0, 33 ids in 0075_5).
- **Rows.** The raw minus its 33 x 33 local mean, in standard deviations of that image, under the plasma
  membrane's outline and under the edge pixels of the filled vesicles:

  | tomogram, planes | membrane, `top` | membrane, `bottom` | vesicle edges, `top` | vesicle edges, `bottom` |
  |---|---|---|---|---|
  | DA/0056_0, z 100, 128, 150 | -0.50, -1.55, -0.99 | -0.02, -0.06, 0.00 | -1.09, -0.76, -0.92 | 0.10, 0.17, 0.05 |
  | GLU/0075_5, z 100, 128, 150 | -1.36, -1.57, -1.44 | -0.09, -0.18, -0.34 | -0.48, -0.78, -1.08 | 0.08, 0.00, -0.12 |
  | DHS/0195_11, z 280, 320 | -0.53, -0.67 | -0.03, -0.05 | -0.13, -0.21 | 0.02, -0.01 |

  Membranes are dark in these tomograms: with row = y the labels lie on them, mirrored they do not.
- **Every model of the deposit**, through the real loader from local copies (131 models, 795 MB, fetched
  through `io`): the listing names every one of the 18,501 objects; every
  model but the four under *Known limits* opens with `names: "*"`, `ids: instance`, `draw: outline` and reads
  on every 7th plane; and every object that can be filled was filled on every plane of its volume (18,145
  objects, 256 to 600 planes per model, 2 to 13 s per model). What the listing marks: 196 empty objects, 143
  with z between sections (the four models), 11 open objects, 3 with open contours, 2 mesh only, 1 through z
  ('Saved bounding box'), 1 without a mesh whose contours skip sections, 1 with a contour that holds a
  coordinate that is not a number ('GLU.001.AZarea' of GLU/0301_4). Two meshes did not cut into closed lines
  (*Known limits*). Objects that filled no pixel of their own were single points or lay under a later object
  of the same label (`names: "*"` puts the cytoplasm over what it holds).
- **Cost.** The largest model (GLU/0289_6, 784 objects, 26 MB): open 0.2 s, building the objects at the first
  read 0.4 s (fill) or 1.7 s (outline), then 8 ms per whole 960 x 928 plane and 0.15 s for a 32 x 256 x 256
  block of 67 vesicles.
- **The listing.** 5.4 KB for the 198 objects of GLU/0075_5, 20.9 KB for the 784 objects of GLU/0289_6, the largest model.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
