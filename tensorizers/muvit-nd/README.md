# muvit-nd

The sample `weigertlab/muvit`'s `MuViTDataset` expects, on the axes of a buffer: `axes: yx` for a buffer of plane
crops, `axes: zyx` for one that holds crops with a size along z. Every sample of a buffer has all its axes.

- `img (L, C, [D,] P, P) float32`: each level's patch, scaled per level and channel to `[0, 1]` by the 1st and
  99th percentiles of the whole crop (`normalize: percentile`, the default), or divided by the dtype maximum
  (`normalize: none`). Percentiles are per crop because the pool mixes uint8 and uint16 data, unless the `stats`
  param gives per-channel bounds `{lo: [C], hi: [C]}` (registration derives them from the stage job's
  `intensity_sample` for `normalize.scope: volume|dataset`); `scope` is echoed in `meta.normalize_scope`. `C` is
  the stored channel count, or what the plan row's channel recipe makes of it (`channels` param, applied after
  scaling): `{op: channel, index: k}`, `mean` or `luminance` (Rec. 601 over the first three) give one channel;
  `replicate`, `rgb` (first three) or `additive` (channel i lights colour i mod 3, summed and clipped) give three.
- `bbox (L, 2, n) float32`: the first and the last voxel of the patch at that level along each of the buffer's
  `n` axes, in nanometres in the source volume's coordinates, from the pyramid's scale and translation.
- `label/<key> (L, [D,] P, P) int32`: every label layer of the volume, nearest-sampled at each level by the
  pyramid.
- `pixel_size (L, n) float32`: nanometres per voxel along each of the buffer's axes, per level.
- `meta`: pyramid path, record id, descriptor, levels, patch, plane, centre, the buffer's axes and the sample's
  own (`sample_axes`), normalisation, channel recipe.

A sample that is not placed on one of the buffer's axes (a plane in a buffer whose axes are z, y, x) is one voxel
along it: `img (L, C, 1, P, P)`, and its `bbox` there is 0 to 0 and its `pixel_size` 0, which tells an axis the
record does not have from a crop that is thin. Samples of different sizes do not stack into one batch.

With `axes: yx` the sample is `muvit-2d`'s, value for value.

Limits: no time axis; no resampling to a target voxel size.
