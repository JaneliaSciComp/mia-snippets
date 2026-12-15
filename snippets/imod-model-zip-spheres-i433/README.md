# imod-model-zip-spheres-i433

Draws objects of one IMOD binary model (`IMODV1.2`, what 3dmod saves) on the model's own image grid, as a `zyx`
label for the raw the model was drawn on. Written for Zenodo 4287328 (issue #433): six tomograms of C. elegans
motor neuron synapses, each with a `.mod` beside it in one zip. It does two things the other IMOD snippets do not:

- **It reads a model that is a deflated zip member.** The model is read with `io.open` where the file can be read
  by range (a plain url, a stored member) and staged whole with `io.fetch` where `io.open` raises `NeedsFetch` (a
  deflated member; the six models here are 3.7 to 13 MB). Either way the whole model is read at open, so that a
  param that does not fit can be answered with what the file holds; reads cost no further bytes (`access: file`).
- **It draws scattered-point objects**, the spheres a modeller places on vesicles: each point as a ball of the
  radius the model stores for it, with one instance id per point.

Contour objects are drawn as `imod-model-mesh-lines-krokicki-242` draws them (the code is that snippet's): a
uint8 mask of 0 and 1, planar contours filled or outlined, the sections between drawn ones taken from the model's
`MESH` chunks, contours that run through z as 3D lines.

It reads one url, the model. Nothing of the raw is read: the grid is the image size in the model's header.

## What is drawn

**Scattered-point objects: instance ids** (uint16; uint32 above 65535 points), 0 background.

- **Radius.** A point's radius is its entry in the `SIZE` chunk that follows its contour, where that is >= 0;
  otherwise the object's sphere radius (`pdrawsize` in the `OBJT` chunk). That is how 3dmod sizes a sphere. Both
  are in pixels of the image.
- **Ball.** A voxel belongs to a point's ball when its centre is within the radius of the point: pixel `i` spans
  `[i, i + 1)` in x and y, so its centre is `i + 0.5`; section `k` is z = `k`, and one section is `z_scale` pixels
  thick: `(i + 0.5 - x)² + (j + 0.5 - y)² + (z_scale · (k - z))² <= r²`. `z_scale` is the model header's z scale
  unless the param gives another, so a ball is drawn on the sections 3dmod draws its sphere on. Balls are cut at
  the faces of the image.
- **Ids.** Every point of the chosen objects is numbered from 1 in the file's order (object, contour, point; a
  contour of a scattered object may hold several points, each its own ball). A point's voxels hold its number.
  The opened array carries `points`: `(id, object number, x, y, z, radius)` per point, and `zscale`.
- **Overlap.** A voxel inside several balls goes to the one it is deepest inside by power distance, `d² - r²`,
  which divides two overlapping balls by the plane through the circle where their surfaces meet; then to the
  lower id.
- **Points without a radius** (no size of their own and an object radius of 0) show no sphere in 3dmod and have
  no ball. An object that has any is refused until the binding declares their number (`unsized_points`); they are
  then left out and their ids stay unused.

**Contour objects: a 0/1 mask** (uint8), 1 where any of the chosen objects is. Per object, on section `k`:

| object | `draw: fill` (default) | `draw: outline` |
|---|---|---|
| closed, every contour on one section | inside of the contours of `k` (even-odd), or of the mesh's cut at `k` | the contours of `k` and the mesh's cut at `k`, as lines |
| open, every contour on one section | refused | the same lines; the mesh of such an object is a sheet and its cut a line |
| any contour running through z | refused | every contour as a 3D line; the mesh (a tube round each line) is not drawn |

- **The mesh's cut.** A triangle is cut by the plane z = `k`; a corner on the plane counts as above it. Only the
  meshes of the finest resolution the object has are used. On a section that carries contours the result is the
  union of the contours and the cut. A mesh vertex within 0.001 of a section number is on that section (the
  FUS501 models store 30.99999 for 31). A contour's section is its z rounded as IMOD rounds it, `floor(z + 0.5)`.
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

- `objects` (str): the 1-based numbers of the objects to draw into one array, comma-separated. Leave it out, or
  give a number the model does not have, and the error lists every object: number, name, kind; for contour
  objects the contours, the sections they are on and whether there is a mesh; for scattered points the number of
  points, their sections, the range and median of their radii, and how many have no radius. Nothing else is
  needed to choose: say in `reasons` which name each number is. One binding entry per class. Scattered-point
  objects and contour objects cannot share an entry (ids against a 0/1 mask): the error says so.
- `draw` (str), contour objects: `fill` or `outline`. A contour drawn around a body is filled; a contour that
  traces a thin structure (a membrane) is that structure only as an outline.
- `between` (str), contour objects: `mesh` (default) or `none`. `none` draws the sections that carry a contour
  and leaves the rest 0, which then means "not drawn"; needed for an object without a mesh (the error names it).
- `y_origin` (str): `top` (default) for an MRC raw, `bottom` for a raw stored top-down.
- `unsized_points` (int), scattered points: the number of points without a radius, to be left out. The count
  comes from the error of an entry without it (`3 of the 284 points ... unsized_points must be that count, 3`).
  Such points are stray marks as far as the file says: 3dmod shows nothing for them.
- `z_scale` (float), scattered points: the thickness of a section in pixels, in place of the model's z scale.
  A ball of radius r reaches r / z_scale sections each way. Set it when the raw shows the marked bodies ending
  sooner in z than the model's spheres (below), and say what was measured.

`draw` and `between` are refused for scattered points, `unsized_points` and `z_scale` for contour objects.

## Known limits

- **A ball is the modeller's sphere, not a traced outline.** Its extent in z is the radius divided by the z
  scale, whatever the tomogram shows. In the tested tomogram the model's z scale is 1 and the vesicles end sooner
  in z than their spheres (see below), so with the default the label has discs on sections where the raw shows no
  vesicle any more. `z_scale` is the remedy and a binding's choice.
- A voxel in two balls gets one id; the other ball is smaller by that part, and a ball that lies wholly inside
  deeper ones has no voxel, so its id is absent.
- Scattered-point objects with a mesh (imodmesh makes spheres of them) are drawn from their points; the mesh is
  not read.
- The mesh of a contour object is the model's, not checked against its contours. Only triangle lists are read
  from a mesh (index commands -25 and -23); another command raises. A mesh whose cut is not closed on some row
  raises on a `fill` read of that row; `outline` still draws it.
- Even-odd fill: two bodies of one object that overlap are 0 where they overlap.
- Models with the flipped-y/z flag, ASCII models and older binary versions are refused. A model saved on a binned
  or sub-area load of the image has other header dims and fails the shape check; it is not rescaled.
- One model per label.

## Tested on

`zenodo-4287328-celegans-fus-nmj-tomograms`: `FUSwtGABAergic.mod` (3,664,038 bytes, a deflated member, staged
with `io.fetch`; image 2048 x 2048 x 150, z scale 1) with the tomogram `FUSwt_GABAergic.rec` read by
`mrc-em-zip-member-krokicki-127` (zyx 150 x 2048 x 2048, mode 0). Its objects, as the snippet's error lists them:
1 'Plasmamembrane' closed, 146 contours on 146 sections of z 0..145, with mesh; 2 'Microtubules' closed, 306
contours on 102 sections of z 19..120, with mesh; 3 'Active Zone ' closed, 69 contours on 69 sections of z 7..75,
with mesh; 4 'DCV' scattered points, 6 points on sections z 23..112, radii 28.8..38.4 (median 33) voxels; 5 'CCV'
scattered points, 287 points on sections z 17..129, radii 18..31.2 (median 21.6); 6 'Docked Vesicles' scattered
points, 3 points on sections z 17..71, radii 22.8..27 (median 25.2). No point is without a radius.

- **The model against the raw's header.** `MINX`: scale 8.942 A, translation (0, 670.65, 0), rotation (90, 0, 0).
  The raw's MRC header: cell / samples 8.942 A, origin (0, 670.65, 0), tilt angles all 0. Scale and origin are
  the raw's; the rotation is not in the raw's header, so the header does not prove the model was saved on these
  stored sections. The data does (next points).
- **Rows.** Raw minus its 33 x 33 local mean under the label, in standard deviations of the plane, on planes 10,
  40, 75, 110, 140: plasma membrane outline with `top` -0.08, -0.16, -0.22, -0.11, -0.03, with `bottom` 0.00,
  0.04, 0.01, -0.05, -0.05; microtubule outline (planes 40, 75, 110) `top` -0.62, -0.82, -0.56, `bottom` 0.09,
  -0.01, 0.05. The membrane of this stain is a weak line, the microtubule walls a strong one.
- **Balls in x and y.** On each CCV point's own section, the mean raw in the ring at 0.85 to 1.05 of its radius
  (the vesicle's membrane) against the disc inside 0.6 of it: with `top` the ring is darker for 94% of the 287
  points (ring 140.6, inside 149.0, outside at 1.2 to 1.4 r 153.3), with `bottom` for 52% (148.4, 148.7, 148.5).
  The mean radial profile of the 42 points that have no neighbour within 2.6 radii is darkest at 0.95 r.
- **Balls in z.** With z mirrored (section 149 - z) the ring is darker for 53%: the sections are the stored
  ones. The same test on the section dz from each point's own, with the ring at the radius of the ball's disc
  there: 94% at dz 0, 90% at +-4, 70 to 74% at +-8, 52 to 54% at +-12, 40 to 44% at +-16; and 46 to 51% at +-30
  and +-40, where no ball reaches. In the profiles of the 42 isolated points the dark ring is at 0.95 r on the
  point's section, 0.85 r at 0.2 r from it, 0.75 r at 0.4 r, and gone from 0.6 r on (a sphere's would be at 0.98,
  0.92 and 0.80). So the vesicles of this tomogram reach about 0.6 r in z, not r: a plastic section thins in the
  beam and the model's z scale was left at 1. The default draws the model's spheres all the same (median CCV
  ball: 21.6 sections each way); `z_scale: 1.6` would end them where the raw does. The example binding keeps the
  default and says so in its reasons.
- **Overlap.** 75 of the 41,041 pairs of CCV balls overlap, the deepest by 15.2 voxels along the line of centres;
  no two points are within 2 voxels of each other.
- **What it fills.** Planes that are nonzero, of 150: plasma membrane outline 146, microtubules 102, active zone
  69, DCV 146 (6 ids), CCV 150 (287 ids, 13.7 million voxels), docked vesicles 94 (3 ids). Every id is present.
  Every section of the three contour objects' ranges carries a contour; `between: mesh` against `none` differs
  only by the lines of the mesh's cut (intersection over union 0.92 for the membrane outline, 0.998 and 0.992
  for the two filled objects), and no cut was unclosed.
- **Synthetic models** (not in the repository): a ball equals the set of voxels whose centre is within r, for the
  object's radius, a point's own, the model's z scale and `z_scale`; ids, the split of two overlapping balls,
  `unsized_points`, `y_origin: bottom`, regions against the whole, every refusal, and the same array by
  `io.open` and by `NeedsFetch` then `io.fetch`.
- **Cost.** A whole plane (2048 x 2048): CCV balls about 25 ms, a filled contour object about 40 ms.

### The other five models

The record's other five models were staged and drawn through the snippet without their tomograms (0.65 to 2.8 GB
each, staged whole; see the binding's reasons): every object, every plane, contour objects with `fill` and with
`outline`, without an error and with no unclosed cut. Their rows and z are not checked against a raw. Each
model's image dims are its tomogram's shape in the record, its z scale is 1, and its `MINX` has the record's
voxel size for that tomogram and rotation (90, 0, 0). Objects, by number:

| model (image x, y, z) | contour objects | scattered points (points) | `unsized_points` |
|---|---|---|---|
| `wild-type_GABAergic.mod` (2048, 2048, 154) | 1 Plasmamembrane, 2 Mitochondria, 3 Microtubules, 5 ER, 6 Active Zone | 4 DCV (14), 7 CCV (393), 8 Docked Vesicle (5) | 75 for object 7, all in one contour of 76 points on sections 115..117 |
| `wild-type_cholinergic.mod` (2048, 2048, 180) | 1 Plasmamembrane, 2 Active Zone, 6 ER, 7 Microtubules | 3 DCV (12), 4 CCV (283), 5 Docked Vesicles (9) | 1 for object 4 |
| `FUS501_GABAergic.mod` (2048, 2048, 300) | 1 Plasmamembrane 1, 2 Unknown Structures, 3 Mitochondria, 4 Dense Projection, 5 ER, 9 MT | 6 Docked Vesicle (2), 7 CCV (165), 8 DCV (27) | none |
| `FUS501_cholinergic.mod` (2242, 2222, 482) | 1 Plasmamembrane, 2 Microtubules, 6 Active Zone, 7 Enlarged Structure | 3 DCV (30), 4 CCV (278), 5 Docked Vesicle (24) | none |
| `FUSwt_cholinergic.mod` (2368, 2418, 486) | 1 Plasmamembrane 1, 2 Microtubules, 3 Active Zone, 4 Mitochondria, 8 Unknown Structure | 5 DCV (24), 6 CCV (284), 7 Docked Vesicle (13) | 4 for object 6 |

Every closed object has a mesh; objects 1 to 5 of `FUS501_GABAergic.mod` have one of each of two resolutions, of
which the finer is used. The two FUS501 models store z as 30.99999 for section 31. With its points without a
radius left out, every ball has voxels of its own except one of the 280 of `FUSwt_cholinergic.mod` object 6.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
