"""MuViT sample on a buffer's axes from a level stack: img (L, C, [D,] P, P) float32 in [0, 1], bbox (L, 2, n) nm,
labels (L, [D,] P, P) int32. With the axes y, x it is muvit-2d's sample, value for value."""
import numpy as np

from mia_harness.tensor_api import Sample, Stack, TensorSpec, bbox_of

SPEC_VERSION = 1
EPS = 1e-6
SYMBOLS = {"t": "T", "z": "D", "y": "P", "x": "P"}


def _axes(params: dict) -> str:
    """The buffer's axes, t and z before y and x; "yx" when the params name none."""
    axes = "".join(params.get("axes") or "yx")
    if not axes.endswith("yx") or any(a not in SYMBOLS for a in axes) or len(set(axes)) != len(axes):
        raise ValueError(f"axes must be y and x after any of t and z, got {axes!r}")
    return "".join(a for a in "tzyx" if a in axes)


def describe(params: dict) -> TensorSpec:
    axes = _axes(params)
    space = tuple(SYMBOLS[a] for a in axes)
    return TensorSpec({
        "img": (("L", "C", *space), "float32"),
        "bbox": (("L", 2, len(axes)), "float32"),
        "label/*": (("L", *space), "int32"),
        "pixel_size": (("L", len(axes)), "float32"),
    })


def _per_channel(values: np.ndarray, like: np.ndarray) -> np.ndarray:
    """One value per channel, shaped to broadcast over `like` (C, ...)."""
    return values.reshape(-1, *([1] * (like.ndim - 1)))


def _normalise(img: np.ndarray, params: dict) -> np.ndarray:
    method = params.get("normalize", "percentile")
    x = img.astype(np.float32)
    if method == "none":
        if np.issubdtype(img.dtype, np.integer):
            x = x / np.iinfo(img.dtype).max
        return x
    if method != "percentile":
        raise ValueError(f"normalize must be percentile or none, got {method!r}")
    if stats := params.get("stats"):     # volume or dataset bounds from registration (buffers spec §3)
        lo, hi = (np.asarray(stats[key], dtype=np.float32) for key in ("lo", "hi"))
        if lo.shape != (x.shape[0],) or hi.shape != (x.shape[0],):
            raise ValueError(f"stats give {lo.size} lo / {hi.size} hi bounds for {x.shape[0]} channels")
        lo, hi = _per_channel(lo, x), _per_channel(hi, x)
    else:   # over the whole crop, every plane of it
        lo, hi = np.percentile(x, params.get("range", [1, 99]), axis=tuple(range(1, x.ndim)), keepdims=True)
    x = (x - lo) / np.maximum(hi - lo, EPS)
    return np.clip(x, 0.0, 1.0) if params.get("clip", True) else x


LUMINANCE = np.array([0.299, 0.587, 0.114], dtype=np.float32)


def apply_recipe(img: np.ndarray, recipe: dict | None) -> np.ndarray:
    """One level's normalised (C, ...) → the channels a plan's channel recipe asks for; None keeps them all."""
    if not recipe:
        return img
    op, count = recipe.get("op"), img.shape[0]
    if op == "channel":
        index = int(recipe.get("index", 0))
        if not 0 <= index < count:
            raise ValueError(f"channel {index} out of range for {count} channels")
        return img[index : index + 1]
    if op == "mean":
        return img.mean(axis=0, keepdims=True)
    if op == "replicate":
        return np.repeat(img[:1], 3, axis=0)
    if op in ("luminance", "rgb"):
        if count < 3:
            raise ValueError(f"{op} needs 3 channels, got {count}")
        return (img[:3] * _per_channel(LUMINANCE, img)).sum(axis=0, keepdims=True) if op == "luminance" else img[:3]
    if op == "additive":  # channel i lights colour i mod 3; sum and clip
        out = np.zeros((3, *img.shape[1:]), dtype=img.dtype)
        for i in range(count):
            out[i % 3] += img[i]
        return np.clip(out, 0.0, 1.0)
    raise ValueError(f"unknown channel recipe op {op!r}")


def tensorize(stack: Stack, params: dict) -> Sample:
    axes, levels = _axes(params), stack.levels
    beyond = [a for a in stack.axes if a not in axes]
    if beyond:
        raise ValueError(f"the sample is placed on {beyond}, which the buffer's axes {axes} lack")
    lacking = [axes.index(a) for a in axes if a not in stack.axes]   # where the sample is one voxel

    def spread(array: np.ndarray, lead: int) -> np.ndarray:
        """`array` with one voxel along each axis of the buffer the sample lacks, after its first `lead` axes."""
        return np.expand_dims(array, [lead + at for at in lacking]) if lacking else array

    def over(values: np.ndarray) -> np.ndarray:
        """Per-axis `values` (..., axes of the sample) on the buffer's axes, 0 along one the sample lacks."""
        out = np.zeros((*values.shape[:-1], len(axes)), dtype=np.float32)
        out[..., [axes.index(a) for a in stack.axes]] = values
        return out

    recipe = params.get("channels")
    sample: Sample = {
        "img": np.stack([spread(apply_recipe(_normalise(lv.img, params), recipe), 1) for lv in levels]).astype(np.float32),
        "bbox": over(np.stack([bbox_of(lv, stack.patch) for lv in levels])),
        "pixel_size": over(np.asarray([lv.scale_nm for lv in levels], dtype=np.float32)),
    }
    for key in levels[0].labels:
        if all(key in lv.labels for lv in levels):
            sample[f"label/{key}"] = np.stack([spread(lv.labels[key], 0) for lv in levels]).astype(np.int32)
    sample["meta"] = {**stack.meta, "levels": [lv.factor for lv in levels], "patch": stack.patch,
                      "plane": stack.plane, "centre_nm": list(stack.centre_nm), "axes": axes,
                      "sample_axes": stack.axes,
                      "normalize": params.get("normalize", "percentile"), "channels": recipe,
                      "normalize_scope": params.get("scope", "patch")}
    return sample
