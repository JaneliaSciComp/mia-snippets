"""Tests of this snippet (issue 1750). Not loaded by the harness: only snippet.py is.

    cd harness && pixi run python -m pytest ../snippets/png-rgba-alpha-threshold-numbered-url-series-i1750/test_snippet.py

All but the last two run without a network: the snippet is loaded through the real loader and reads through the
harness's real `IO`, whose HTTP client is answered by `Host`, a stand-in for media.githubusercontent.com (HEAD
with a length, GET with Range, 404 for a file it does not have, no folder index). The last two read the dataset
the snippet was written for and run only when the job may reach its host:

    MIA_HARNESS_ALLOWED_HOSTS=media.githubusercontent.com pixi run python -m pytest -s <this file>
"""
import json
import os
from pathlib import Path
from types import ModuleType

import httpx
import imagecodecs
import numpy as np
import pytest

from mia_harness.api import Source, check_array
from mia_harness.cache import DatasetCache
from mia_harness.io import IO, from_env
from mia_harness.loader import load_snippet

HERE = Path(__file__).parent
HOSTNAME = "media.githubusercontent.com"
ROOT = f"https://{HOSTNAME}/media/owner/repo/main/data"
H, W = 24, 40


class Host:
    """`files`: path below ROOT -> bytes. `seen` lists (method, path below ROOT) of every request."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.seen: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        name = str(request.url).removeprefix(ROOT + "/")
        self.seen.append((request.method, name))
        if name not in self.files:
            return answer(404, {}, b"404: Not Found")
        data, wanted = self.files[name], request.headers.get("range")
        said = {"ETag": f'"{hash(data) & 0xffffffff:x}"', "Accept-Ranges": "bytes"}
        if request.method == "HEAD":
            return answer(200, {**said, "Content-Length": str(len(data))}, b"")
        if wanted is None:
            return answer(200, said, data)
        first, last = (int(v) for v in wanted.removeprefix("bytes=").split("-"))
        body = data[first:last + 1]
        return answer(206, {**said, "Content-Range": f"bytes {first}-{first + len(body) - 1}/{len(data)}"}, body)

    def gets(self) -> set[str]:
        return {name for method, name in self.seen if method == "GET"}


def answer(code: int, headers: dict[str, str], body: bytes) -> httpx.Response:
    return httpx.Response(code, headers={"Content-Length": str(len(body)), **headers}, stream=httpx.ByteStream(body))


def rgba(k: int, shape: tuple[int, int] = (H, W), graded: bool = True) -> np.ndarray:
    """A mask picture that only number k has: graded alpha (or 0/255), and a colour rendering that is NOT the
    mask (nonzero where alpha is 0 as well)."""
    rng = np.random.default_rng(k)
    a = rng.integers(0, 256, (*shape, 4), dtype=np.uint8)
    alpha = a[..., 3]
    alpha[rng.random(shape) < 0.5] = 0
    if not graded:
        alpha[alpha > 0] = 255
    return a


def rgb(k: int, shape: tuple[int, int] = (H, W)) -> np.ndarray:
    return np.random.default_rng(1000 + k).integers(0, 256, (*shape, 3), dtype=np.uint8)


def png(a: np.ndarray) -> bytes:
    return bytes(imagecodecs.png_encode(a))


@pytest.fixture
def mod() -> ModuleType:
    """The snippet as the harness loads it: through the loader, which checks snippet.yaml and the params' names."""
    return load_snippet(HERE.parent.parent, HERE.name, set(), {"last": 1, "threshold": 1})


@pytest.fixture
def host() -> Host:
    return Host()


@pytest.fixture
def io(tmp_path: Path, host: Host):
    client = httpx.Client(transport=httpx.MockTransport(host), follow_redirects=False)
    job = IO(DatasetCache(tmp_path / "shared", tmp_path / "private", True), tmp_path / "staging", 1 << 30,
             {HOSTNAME}, client=client)
    yield job
    job.close()


def masks(host: Host, stack: str, count: int, width: int = 2, first: int = 0, **how: object) -> str:
    """Put `<stack>/masks/Z<number>_<stack>_confocal_mask.png` on the host; the first file's url."""
    for k in range(first, first + count):
        host.files[f"{stack}/masks/Z{k:0{width}d}_{stack}_confocal_mask.png"] = png(rgba(k, **how))
    return f"{ROOT}/{stack}/masks/Z{first:0{width}d}_{stack}_confocal_mask.png"


def images(host: Host, stack: str, count: int, width: int = 2) -> str:
    for k in range(count):
        host.files[f"{stack}/images/Z{k:0{width}d}_{stack}_confocal.png"] = png(rgb(k))
    return f"{ROOT}/{stack}/images/Z{0:0{width}d}_{stack}_confocal.png"


def open_(mod: ModuleType, io: IO, urls: list[str], **params: object):
    a = mod.open_array(Source(tuple(urls), params), io)
    check_array(a)
    return a


def test_a_mask_is_alpha_at_the_threshold_one_file_a_plane(mod, io, host):
    url = masks(host, "925f2aa0", 5)             # the stack id holds digits: the Z number counts, not they
    a = open_(mod, io, [url], last=4, threshold=100)
    assert (a.axes, a.shape, a.dtype, a.access, a.voxel_size_nm) == ("zyx", (5, H, W), np.uint8, "plane", None)
    # open reads the first file's header and asks the host for the last file and the one after: no other file
    assert {n for n in host.gets() if n in host.files} == {"925f2aa0/masks/Z00_925f2aa0_confocal_mask.png"}
    assert {n for _, n in host.seen} == {f"925f2aa0/masks/Z{k:02d}_925f2aa0_confocal_mask.png" for k in (0, 4, 5)}
    whole = a.read({})
    assert whole.shape == (5, H, W) and set(np.unique(whole)) == {0, 1}
    for k in range(5):
        want = (rgba(k)[..., 3] >= 100).astype(np.uint8)
        assert np.array_equal(whole[k], want)
        assert np.array_equal(a.read({"z": k, "y": slice(3, 11), "x": slice(5, 30)}), want[3:11, 5:30])
        assert not np.array_equal(want, rgba(k)[..., 0] > 0)         # the colour samples are not the mask
    assert a.read({"z": slice(1, 4), "y": slice(0, 4), "x": slice(2, 9)}).shape == (3, 4, 7)
    assert a.read({"z": slice(2, 2)}).shape == (0, H, W)
    assert np.array_equal(a.read({"z": -1}), whole[4])
    with pytest.raises(IndexError):
        a.read({"z": 5})


@pytest.mark.parametrize("threshold", [1, 2, 128, 255])
def test_the_threshold_is_inclusive_on_the_0_to_255_scale(mod, io, host, threshold):
    a = open_(mod, io, [masks(host, "s", 2)], last=1, threshold=threshold)
    assert np.array_equal(a.read({"z": 1}), rgba(1)[..., 3] >= threshold)


def test_a_two_valued_alpha_gives_one_mask_at_any_threshold(mod, io, host):
    url = masks(host, "rat", 2, graded=False)
    low, high = (open_(mod, io, [url], last=1, threshold=t).read({}) for t in (1, 255))
    assert np.array_equal(low, high) and low.any()


def test_a_read_fetches_only_its_planes(mod, io, host):
    a = open_(mod, io, [masks(host, "s", 6)], last=5, threshold=1)
    host.seen.clear()
    a.read({"z": 4, "y": slice(0, 8), "x": slice(0, 8)})
    a.read({"z": 4, "y": slice(8, 16), "x": slice(0, 8)})
    assert [n for m, n in host.seen if m == "GET"] == ["s/masks/Z04_s_confocal_mask.png"]


def test_three_digit_padding_and_a_first_number_above_zero(mod, io, host):
    url = masks(host, "dd6d1651", 12, width=3, first=95)             # Z095 .. Z106
    a = open_(mod, io, [url], last=106, threshold=1)
    assert a.shape[0] == 12
    assert [a.url(k).rsplit("/", 1)[1][:4] for k in (0, 4, 5, 11)] == ["Z095", "Z099", "Z100", "Z106"]
    assert np.array_equal(a.read({"z": 11}), rgba(106)[..., 3] >= 1)


def test_rgb_files_are_the_picture(mod, io, host):
    a = open_(mod, io, [images(host, "s", 3)], last=2)
    assert (a.axes, a.shape, a.dtype) == ("zcyx", (3, 3, H, W), np.uint8)
    assert np.array_equal(a.read({"z": 2}), np.moveaxis(rgb(2), 2, 0))
    assert np.array_equal(a.read({"z": slice(0, 2), "c": 1, "y": slice(2, 9), "x": slice(1, 5)}),
                          np.stack([rgb(k)[2:9, 1:5, 1] for k in (0, 1)]))
    with pytest.raises(ValueError, match="takes no params.threshold"):
        open_(mod, io, [images(host, "s", 3)], last=2, threshold=1)


def test_every_url_given_is_ordered_by_its_number(mod, io, host):
    masks(host, "s", 12, width=1)                                    # Z0 .. Z11: as text Z10 sorts before Z2
    names = sorted(n for n in host.files)
    assert names[1].startswith("s/masks/Z10_")                       # sorted as text, as urls come
    a = open_(mod, io, [f"{ROOT}/{n}" for n in names], threshold=1)
    assert a.shape[0] == 12
    assert np.array_equal(a.read({"z": 2}), rgba(2)[..., 3] >= 1)
    assert np.array_equal(a.read({"z": 10}), rgba(10)[..., 3] >= 1)
    with pytest.raises(ValueError, match="same slice number"):
        open_(mod, io, [f"{ROOT}/{names[0]}"] * 2, threshold=1)
    with pytest.raises(ValueError, match="counts up from one url"):
        open_(mod, io, [f"{ROOT}/{n}" for n in names], last=11, threshold=1)


def test_without_threshold_the_error_states_what_the_alpha_holds(mod, io, host):
    url = masks(host, "s", 2)
    alpha = rgba(0)[..., 3]
    with pytest.raises(ValueError) as e:
        open_(mod, io, [url], last=1)
    said = str(e.value)
    assert "params.threshold is needed" in said
    assert f"{len(np.unique(alpha))} distinct values from 0 to {alpha.max()}" in said
    assert f"1: {(alpha >= 1).mean():.6f}" in said and f"255: {(alpha >= 255).mean():.6f}" in said
    assert "not where alpha > 0" in said
    for bad in (0, 256, 1.5, True, "1"):
        with pytest.raises(ValueError, match="whole number from 1 to 255"):
            open_(mod, io, [url], last=1, threshold=bad)
    with pytest.raises(ValueError, match=r"holds 0, 255;"):
        open_(mod, io, [masks(host, "rat", 2, graded=False)], last=1)


@pytest.mark.parametrize("last, what", [(7, "Z07_s_confocal_mask.png is not there"),
                                        (3, "Z04_s_confocal_mask.png is there as well"),
                                        (0, "does not fit"), (100, "does not fit")])
def test_a_last_that_does_not_fit_states_the_last_number_found(mod, io, host, last, what):
    url = masks(host, "s", 6)
    with pytest.raises(ValueError) as e:
        open_(mod, io, [url], last=last, threshold=1)
    assert what in str(e.value) and "gives last: 5 (6 files" in str(e.value)


def test_one_url_without_last(mod, io, host):
    with pytest.raises(ValueError, match=r"set params.last .* gives last: 5 \(6 files"):
        open_(mod, io, [masks(host, "s", 6)], threshold=1)
    assert open_(mod, io, [masks(host, "one", 1)], threshold=1).shape == (1, H, W)       # a stack of one plane
    with pytest.raises(ValueError, match="whole number"):
        open_(mod, io, [masks(host, "s", 6)], last="5", threshold=1)


def test_urls_that_are_no_slice_file(mod, io, host):
    with pytest.raises(ValueError, match="no url"):
        open_(mod, io, [], threshold=1)
    with pytest.raises(ValueError, match="holds no number"):
        open_(mod, io, [f"{ROOT}/s/masks/mask.png"], threshold=1)
    with pytest.raises(ValueError, match="zip members and globs are not read"):
        open_(mod, io, [f"{ROOT}/s/masks/::Z*.png"], threshold=1)
    with pytest.raises(ValueError, match="is not there"):
        open_(mod, io, [f"{ROOT}/s/masks/Z00_s.png", f"{ROOT}/s/masks/Z01_s.png"], threshold=1)
    host.files["s/masks/Z00_grey.png"] = png(np.ascontiguousarray(rgb(0)[..., 0]))
    with pytest.raises(ValueError, match="8-bit grey PNG of 24x40"):
        open_(mod, io, [f"{ROOT}/s/masks/Z00_grey.png"], threshold=1)
    host.files["s/masks/Z00_text.png"] = b"version https://git-lfs.github.com/spec/v1\n"
    with pytest.raises(ValueError, match="is not a PNG file"):
        open_(mod, io, [f"{ROOT}/s/masks/Z00_text.png"], threshold=1)


def test_a_file_of_another_kind_or_size_or_a_gap_raises_at_read_by_name(mod, io, host):
    url = masks(host, "s", 5)
    host.files["s/masks/Z01_s_confocal_mask.png"] = png(rgb(1))                  # no alpha sample
    host.files["s/masks/Z02_s_confocal_mask.png"] = png(rgba(2, (H, W + 1)))     # another width
    del host.files["s/masks/Z03_s_confocal_mask.png"]                            # a gap
    a = open_(mod, io, [url], last=4, threshold=1)                               # open reads none of them
    with pytest.raises(ValueError, match=r"Z01_s_confocal_mask.png \(plane 1\) is a 8-bit RGB PNG.*alpha"):
        a.read({"z": 1})
    with pytest.raises(ValueError, match=r"Z02_s_confocal_mask.png \(plane 2\) is 24x41"):
        a.read({"z": 2})
    with pytest.raises(ValueError, match=r"Z03_s_confocal_mask.png \(plane 3\) is not there"):
        a.read({"z": slice(3, 5)})
    assert np.array_equal(a.read({"z": 4}), rgba(4)[..., 3] >= 1)


def test_a_job_that_cannot_ask_the_host_opens_on_the_last_it_was_given(mod, io, host, tmp_path):
    url = masks(host, "s", 3)
    a = open_(mod, io, [url], last=2, threshold=1)
    whole = a.read({})
    io.close()
    offline = IO(DatasetCache(tmp_path / "shared", tmp_path / "private", True), tmp_path / "staging2", 1 << 30,
                 set(), client=httpx.Client(transport=httpx.MockTransport(Host())))
    try:
        again = open_(mod, offline, [url], last=2, threshold=1)
        assert np.array_equal(again.read({}), whole)
    finally:
        offline.close()


def test_a_harness_without_read_many_or_fetch_all(mod, io, host):
    class Old:
        def __init__(self, io: IO) -> None:
            self.open, self.fetch = io.open, io.fetch

    url = masks(host, "s", 3)
    a = open_(mod, Old(io), [url], last=2, threshold=1)
    assert np.array_equal(a.read({})[2], rgba(2)[..., 3] >= 1)
    with pytest.raises(ValueError, match="gives last: 2"):
        open_(mod, Old(io), [url], last=3, threshold=1)


# ------------------------------------------------------------------------------------------- the real dataset

REAL = "https://media.githubusercontent.com/media/mdi-bbm/FMAGJ/main/data"
needs_host = pytest.mark.skipif(HOSTNAME not in os.environ.get("MIA_HARNESS_ALLOWED_HOSTS", ""),
                                reason="needs the real host")


@pytest.fixture
def job(tmp_path, monkeypatch):
    monkeypatch.setenv("MIA_HARNESS_JOB_BYTES", str(1 << 30))
    job = from_env(tmp_path)
    yield job
    job.close()


@needs_host
def test_the_dataset_it_was_written_for(mod, job):
    """One rat stack (alpha 0 or 255) and one human stack (graded alpha): ids {1}, the pixel count the record
    gives, and the raw beside it."""
    rat = f"{REAL}/rat_healthy/925f2aa0/masks/Z00_925f2aa0_confocal_brain_cortex_healthy_rat_mask.png"
    a = open_(mod, job, [rat], last=21, threshold=1)
    assert (a.axes, a.shape, a.dtype) == ("zyx", (22, 1258, 1224), np.uint8)
    plane = a.read({"z": 10})
    assert set(np.unique(plane)) == {0, 1}
    assert int(plane.sum()) == 8643                      # the record: "0/255, 8,643 px in the sample" (Z10)
    assert np.array_equal(plane, open_(mod, job, [rat], last=21, threshold=255).read({"z": 10}))
    print(f"\n925f2aa0 Z10: {plane.sum()} px, fraction {plane.mean():.6f}")

    human = f"{REAL}/human_glioblastoma/3cdab81e/masks/Z00_3cdab81e_confocal_glioblastoma_cancer_mask.png"
    b = open_(mod, job, [human], last=23, threshold=1)
    assert (b.axes, b.shape, b.dtype) == ("zyx", (24, 1711, 2066), np.uint8)
    one, opaque = b.read({"z": 12}), open_(mod, job, [human], last=23, threshold=255).read({"z": 12})
    assert set(np.unique(one)) == {0, 1}
    assert 0 < opaque.sum() < one.sum() and not (opaque & ~one).any()        # graded: the threshold matters
    print(f"3cdab81e Z12: {one.sum()} px at 1 ({one.mean():.6f}), {opaque.sum()} at 255 ({opaque.mean():.6f})")

    raw = open_(mod, job, [f"{REAL}/rat_healthy/925f2aa0/images/Z00_925f2aa0_confocal_brain_cortex_healthy_rat.png"],
                last=21)
    assert (raw.axes, raw.shape, raw.dtype) == ("zcyx", (22, 3, 1258, 1224), np.uint8)
    picture = raw.read({"z": 10})
    assert picture.max() == 239                           # the record's value_range of the sample
    with pytest.raises(ValueError, match="gives last: 21 "):
        open_(mod, job, [rat], last=22, threshold=1)


@needs_host
def test_which_threshold_reproduces_the_authors_boxes(mod, job):
    """The deposit states no threshold. Its boxes (annotations_3cdab81e.json, bbox [x, y, w, h] of the file a
    box's image names) are compared with the mask of the same Z at several thresholds: a box is `tight` when the
    mask touches all four of its sides and no mask pixel lies on the ring around it. Threshold 1 gives the most
    tight boxes and leaves no box empty; every higher one gives fewer."""
    human = f"{REAL}/human_glioblastoma/3cdab81e/masks/Z00_3cdab81e_confocal_glioblastoma_cancer_mask.png"
    coco = json.loads(job.fetch(f"{REAL}/human_glioblastoma/3cdab81e/coco_video_detection/"
                                "annotations_3cdab81e.json").read_text())
    for z in (19, 12):
        image = next(i for i in coco["images"] if i["file_name"].startswith(f"Z{z}_"))
        boxes = [[int(round(v)) for v in a["bbox"]] for a in coco["annotations"] if a["image_id"] == image["id"]]
        if z == 19:
            assert [1100, 1695, 11, 16] in boxes
        tight: dict[int, int] = {}
        empty: dict[int, int] = {}
        for t in (1, 16, 128, 255):
            m = open_(mod, job, [human], last=23, threshold=t).read({"z": z}).astype(bool)
            tight[t] = empty[t] = 0
            for x, y, w, h in boxes:
                c = m[y:y + h, x:x + w]
                ring = m[max(y - 1, 0):y + h + 1, max(x - 1, 0):x + w + 1].sum() - c.sum()
                tight[t] += bool(c[0].any() and c[-1].any() and c[:, 0].any() and c[:, -1].any() and ring == 0)
                empty[t] += not c.any()
        print(f"\n3cdab81e Z{z}: {len(boxes)} boxes; tight by threshold {tight}; empty {empty}")
        assert tight[1] > tight[16] > tight[128] > tight[255] and tight[1] > 0.9 * len(boxes)
        assert empty[1] == 0 and empty[255] > 0
