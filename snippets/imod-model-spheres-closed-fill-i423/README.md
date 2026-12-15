# imod-model-spheres-closed-fill-i423

Draws objects of one IMOD binary model (`IMODV1.2`, what 3dmod saves) on the model's own image grid, as a `zyx`
label for the raw the model was drawn on. Written for EMPIAR-11445 (issue #423): five joined serial tomograms of
presynaptic terminals, `volumes-models/<name>_join.mrc`, each with a model `<name>.mod`.

It is the reader of `imod-model-zip-spheres-i433` (the code is that snippet's, and a label that snippet draws is
drawn the same here) with three additions:

- **It says where a ball's radius comes from.** A scattered point's radius is its own size where the model stores
  one and its object's sphere size otherwise. The object listing and the opened array state, per object, how many
  points have which.
- **Balls as instance ids or as one mask** (`spheres`).
- **It fills an object flagged open whose contours are loops** (`close_open`). EMPIAR-11445's `a4.mod` holds one
  mitochondrion ('Mito1') in an object left open: 200 contours traced round the body, one per section, whose ends
  all but meet. The other IMOD snippets refuse to fill it.

It reads one url, the model: with `io.open` where the file can be read by range (a plain url, a stored zip
member), staged whole with `io.fetch` where `io.open` raises `NeedsFetch` (a deflated member). The whole model is
read at open (9 to 30 MB here), so that a param that does not fit can be answered with what the file holds; reads
cost no further bytes (`access: file`). Nothing of the raw is read: the grid is the image size in the model's
header.

## What is drawn

**Scattered-point objects: balls.** Instance ids (uint16; uint32 above 65535 points) by default, or a uint8 mask
of 0 and 1 with `spheres: binary`; 0 is background.

- **Radius.** A point's radius is its entry in the `SIZE` chunk that follows its contour, where that is >= 0;
  otherwise the object's sphere size (`pdrawsize` in the `OBJT` chunk). That is how 3dmod sizes a sphere. Both
  are in pixels of the image. The listing says which was used: `radius: 830 points by the object's sphere size,
  13 voxels`, or `280 points by a size of their own (SIZE chunk), 18..31.2 voxels (median 21.6), 7 points by the
  object's sphere size, 5 voxels`, with `N points without a radius` where there are any. The opened array carries the same as
  `radius_source`: per object number `own`, `object`, `none` (counts) and `object_radius`.
- **No radius.** A point with no size of its own in an object whose sphere size is 0 has no radius: the model
  states none, 3dmod shows no sphere, and there is no ball. An object that has any is refused until the binding
  declares their number (`unsized_points`); they are then left out and their ids stay unused. An entry in which
  no point has a radius is always refused.
- **Ball.** A voxel belongs to a point's ball when its centre is within the radius of the point: pixel `i` spans
  `[i, i + 1)` in x and y, so its centre is `i + 0.5`; section `k` is z = `k`, and one section is `z_scale` pixels
  thick: `(i + 0.5 - x)² + (j + 0.5 - y)² + (z_scale · (k - z))² <= r²`. `z_scale` is the model header's z scale
  unless the param gives another, so a ball is drawn on the sections 3dmod draws its sphere on. Balls are cut at
  the faces of the image.
- **Ids** (`spheres: instance`). Every point of the chosen objects is numbered from 1 in the file's order (object,
  contour, point; a contour of a scattered object may hold many points, each its own ball). A point's voxels hold
  its number. The opened array carries `points`: `(id, object number, x, y, z, radius)` per point, and `zscale`.
- **Overlap.** A voxel inside several balls goes to the one it is deepest inside by power distance, `d² - r²`,
  which divides two overlapping balls by the plane through the circle where their surfaces meet; then to the
  lower id. `spheres: binary` is 1 wherever the instance label is not 0.

**Contour objects: a 0/1 mask** (uint8), 1 where any of the chosen objects is. Per object, on section `k`:

| object | `draw: fill` (default) | `draw: outline` |
|---|---|---|
| closed, every contour on one section | inside of the contours of `k` (even-odd), or of the mesh's cut at `k` | the contours of `k` and the mesh's cut at `k`, as lines |
| open, every contour on one section | refused; with `close_open: true` the inside of the contours of `k`, each closed from its last point to its first | the contours as the open lines they are, and the mesh's cut (a sheet's cut is a line) |
| any contour running through z | refused | every contour as a 3D line; the mesh (a tube round each line) is not drawn |

- **Closing open contours.** With `close_open: true` an open contour that lies on one section is taken as a loop:
  a straight line joins its last point to its first, and it is filled even-odd like a closed contour. This is for
  a body that was traced round in an object whose type was left open. The listing shows whether an object is one:
  `3: 'Mito1' open, 200 contours on 200 sections of z 59..258, with mesh; 200 open contours whose ends are 0.891
  voxels apart at the median and 22.5 at most, their extent 227 at the median`. Ends a small part of the extent
  apart are loops; ends as far apart as the contour is wide are lines (a membrane sheet, a filament), which
  `close_open` would turn into a meaningless region: outline those. The same closing applies to a contour flagged
  open inside a closed object.
- **An open object's mesh is not used for a fill.** imodmesh joins the open contours of an open object into a
  sheet, which has no inside. So an open object filled with `close_open` has only the sections that carry a
  contour. When those are every section of its range (as in `a4.mod`), nothing lies between and `between` stays
  at its default; when its contours skip sections, the snippet refuses until `between: none` is set.
- **The mesh's cut** (closed objects, and outlines). A triangle is cut by the plane z = `k`; a corner on the plane
  counts as above it. Only the meshes of the finest resolution the object has are used. On a section that carries
  contours the result is the union of the contours and the cut. A mesh vertex within 0.001 of a section number is
  on that section. A contour's section is its z rounded as IMOD rounds it, `floor(z + 0.5)`.
- **Fill** is even-odd: a contour nested in another is a hole. **Lines** are one voxel wide.
- The opened array carries `drawn_sections` (per object number, the sections that carry a contour).

**Both.**

- **Grid.** `shape` is the image size in the model header (`xmax, ymax, zmax` -> `(z, y, x)`). Model coordinates
  are taken as pixel indices of that image. Smoke's label-against-raw shape check is the guard: bind the model
  only to the image it was drawn on. `MINX` (the scale, translation and rotation of the image the model was saved
  on) is not applied; the opened array carries it as `image_transform` so it can be compared with the raw's header.
- **Rows (`y_origin`).** IMOD's y counts up from the first stored row of an MRC file, so for an MRC raw read in
  stored order row = y: `top`, the default. For a raw stored top-down (a TIFF stack, which 3dmod flips at load),
  row = ny - y: `bottom`. Chosen by the raw's format; the wrong one mirrors the label.
- **Voxel size.** `None`: a model's `pixsize` is typed by the modeller; the raw's header is the calibration.
- **Names.** `object_names` holds the names of the chosen objects.

## Params

Everything needed to choose them is in the snippet's own error: bind an entry without `objects` and smoke's error
lists the model's image size and every object.

- `objects` (str): the 1-based numbers of the objects to draw into one array, comma-separated. Leave it out, or
  give a number the model does not have, and the error lists every object: number, name, kind; for contour
  objects the contours, the sections they are on, whether there is a mesh and, for open contours on one section,
  how far apart their ends are; for scattered points the number of points, their sections and where their radius
  is stated. Say in `reasons` which name each number is. One binding entry per class. Scattered-point objects and
  contour objects cannot share an entry: the error says so.
- `spheres` (str), scattered points: `instance` (default) for one id per point, `binary` for one mask. Instance
  where each marked body is wanted on its own (vesicles); binary where the class is wanted as one mask.
- `draw` (str), contour objects: `fill` or `outline`. A contour drawn around a body is filled; a contour that
  traces a thin structure (a membrane) is that structure only as an outline.
- `close_open` (bool), contour objects with `draw: fill`: `true` closes open contours that lie on one section and
  fills them. Set it when fill is refused for an object with open contours and the listing shows them to be loops
  (ends close together against their extent). Refused when no chosen object has such a contour.
- `between` (str), contour objects: `mesh` (default) or `none`. `none` draws the sections that carry a contour
  and leaves the rest 0, which then means "not drawn"; needed for an object without a mesh and for an open object
  filled with `close_open` whose contours skip sections (the error names it).
- `y_origin` (str): `top` (default) for an MRC raw, `bottom` for a raw stored top-down.
- `unsized_points` (int), scattered points: the number of points without a radius, to be left out. The count
  comes from the error of an entry without it (`3 of the 284 points ... unsized_points must be that count, 3`).
- `z_scale` (float), scattered points: the thickness of a section in pixels, in place of the model's z scale.
  A ball of radius r reaches r / z_scale sections each way. Set it when the raw shows the marked bodies ending
  sooner in z than the model's spheres (below), and say what was measured.

`draw`, `close_open` and `between` are refused for scattered points; `spheres`, `unsized_points` and `z_scale`
for contour objects.

## Known limits

- **A ball is the modeller's sphere, not a traced outline.** Its radius is what the model states, right or not
  (in two of the tested models it is smaller than the vesicle, below), and there is no param to change it. Its
  extent in z is the radius divided by the z scale, whatever the tomogram shows; `z_scale` is the remedy there
  and a binding's choice.
- A voxel in two balls gets one id; the other ball is smaller by that part, and a ball that lies wholly inside
  deeper ones, or on a point stored twice, has no voxel, so its id is absent.
- Scattered-point objects with a mesh (imodmesh makes spheres of them) are drawn from their points; the mesh is
  not read.
- `close_open` closes with a straight line whatever the gap; the listing's largest gap says how much is assumed.
  A loop whose end runs past its start encloses the overlap twice, which even-odd leaves 0 (a sliver).
- The mesh of a contour object is the model's, not checked against its contours. Only triangle lists are read
  from a mesh (index commands -25 and -23); another command raises. A mesh whose cut is not closed on some row
  raises on a `fill` read of that row; `outline` still draws it. A closed object with contours flagged open is
  filled from its closed-up contours and from its mesh, whose cut may be unclosed in that way.
- Even-odd fill: two bodies of one object that overlap are 0 where they overlap.
- Models with the flipped-y/z flag, ASCII models and older binary versions are refused. A model saved on a binned
  or sub-area load of the image has other header dims and fails the shape check; it is not rescaled.
- One model per label.

## Tested on

`empiar-11445-autaptic-synapse-sset`: the five models `t1.mod`, `t2.mod`, `a2.mod`, `a4.mod`, `a5.mod` (9.9 to
29.9 MB, plain files read by range) with their tomograms read by `mrc-http-3`. Smoke of the example binding: 5
raws and 30 labels, no error.

- **The models against the raws' headers.** Each model's image dims are its tomogram's (x, y, z: t1 2350 x 3217 x
  407, t2 2722 x 2314 x 429, a2 3754 x 2716 x 616, a4 3546 x 2628 x 627, a5 2664 x 3150 x 588), its z scale is 1,
  and its `MINX` holds the tomogram header's pixel spacing (20.52 A for t1 and t2, 13.03 A for a2, a4, a5) and z
  origin (t1 1559.52, t2 1805.76, a2 3830.82, a4 4065.36, a5 5394.42 A; the MRC header stores it negated), with
  rotation 0.
- **Scattered points.** Object 1 'SVs' of each model: 830 (t1), 1654 (t2), 883 (a2), 2323 (a4), 1359 (a5) points.
  No model has a `SIZE` chunk, so every radius is the object's sphere size: 13 voxels (t1, a2, a5), 15 (t2), 20
  (a4); no point is without one. The other scattered objects: t1 6 'Endo SVs' (6 points, radius 10), a2 20 'SVs
  MVB' (1, radius 13), a5 28 'SVs MB' (20, radius 13).
- **Rows and sections, on the raw.** For the points of the three sections that hold the most, the mean raw inside
  the ball against the ring at 1.2 to 1.5 radii round it. Ball darker for 86% (t1, 101 points), 80% (t2, 96) and
  88% (a4, 184) with `top`; for 16%, 54%, 43% with `bottom`; for 52%, 52%, 47% with the points shifted by 3
  radii. In a2 (64 points) and a5 (131) the ball is the lighter one for 73% and 76% with `top` (next point), 56%
  with `bottom`, 50% and 53% shifted. On t1 also: x mirrored 47%, z mirrored (section 406 - z) 36%. So row = y and
  the sections are the stored ones.
- **The model's sphere against the vesicle.** Mean radial profile of the raw round those points: the membrane
  (darkest ring) is 18.5 nm from the point in t1 and t2, 19.5 nm in a2 and a4, 22 nm in a5, and the raw is dark
  out to about 28 nm. The model's radius is 26.7 nm (t1), 30.8 nm (t2), 26.1 nm (a4): the vesicle with its
  membrane. In a2 and a5 it is 16.9 nm (13 voxels at 1.303 nm): the lumen inside the membrane, so there each ball
  is centred on its vesicle and smaller than it. The snippet draws what the model states.
- **Balls in z** (t1, the same points on the sections dz from their own, the full disc): ball darker than its
  surround for 86% at dz 0, 84 to 88% at +-2 and +-4, 74 to 80% at +-6, 67 to 78% at +-8 and +-10, 68 to 72% at
  +-12. The centre of the disc, light on the point's section (the lumen), is as dark as the membrane ring 6 to 8
  sections off (the vesicle's cap), where a sphere of the membrane's in-plane radius (9 voxels) would put it at
  9: the vesicles are somewhat flatter in z than in plane, as a plastic section thinned by the beam makes them,
  and the model's z scale is 1. The balls, wider than the membrane in plane as well (13 voxels against 9), reach
  13 sections each way. The example binding keeps the default and says so.
- **Overlap.** Pairs of balls that overlap: 1056 (t1), 1838 (t2), 69 (a2), 1609 (a4), 79 (a5). a4 and a5 each
  store one point twice; the second has no voxel, so 2322 of 2323 and 1358 of 1359 ids are present. In t1, t2 and
  a2 every id is. Drawn whole: 7.2 (t1), 22.1 (t2), 8.1 (a2), 76.2 (a4), 12.5 (a5) million voxels.
- **The open object.** `a4.mod` object 3 'Mito1': open, 200 contours on the 200 sections of z 59..258, ends 0.89
  voxels apart at the median and 22.5 at most, extent 227. Without `close_open` fill is refused with that listing.
  With it, section 160 has 29,850 voxels, and the mask of objects 3,4,5,6,7 is the union of object 3's and that of
  4,5,6,7. Overlaid on the raw (sections 80 and 160) the edge of the fill lies on the mitochondrion's outer
  membrane; the raw inside is darker than the band round it on sections 80, 160, 240 (196 / 219, 203 / 213,
  224 / 227), and lighter or equal with `bottom` (231 / 207, 220 / 220, 227 / 222).
- **Every bound object** of the example binding was drawn on eight sections of its range without an error and
  with voxels on each: 25 contour labels (terminal outline, mitochondria, endosomes, active zone, microtubule
  lines) and the five vesicle labels on every plane.
- **Against `imod-model-zip-spheres-i433`** on synthetic models (not in the repository): the same arrays for
  balls, and for closed objects with `fill`, `outline`, `between: none` and `y_origin: bottom`. Also there: a
  ball equals the set of voxels whose centre is within r, for the object's radius, a point's own, the model's z
  scale and `z_scale`; `radius_source` and the listing's wording; `spheres: binary` equal to instance > 0; an open
  loop filled with `close_open` equal to the same contour in a closed object; a contour flagged open in a closed
  object; an open object whose contours skip sections (refused, then `between: none`); regions against the whole;
  the refusals; and the same array by `io.open` and by `NeedsFetch` then `io.fetch`.
- **Cost.** `a4.mod` from a local copy: the vesicle label, all 627 whole planes (2628 x 3546), 35 s; the five
  mitochondria, open and eight whole planes, 3.3 s, most of it the meshes of the first read.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
