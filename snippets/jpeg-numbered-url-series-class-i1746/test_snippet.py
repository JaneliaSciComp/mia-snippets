"""Tests of this snippet (issue 1746). Not loaded by the harness: only snippet.py is.

    cd harness && pixi run python -m pytest ../snippets/jpeg-numbered-url-series-class-i1746/test_snippet.py

All but the last run without a network: the snippet is loaded through the real loader and reads through the
harness's real `IO`, whose HTTP client is answered by `Host`, a stand-in for raw.githubusercontent.com (HEAD with
a length, GET with Range, 404 for a file it does not have, no folder index). The last reads the dataset the
snippet was written for and runs only when the job may reach its host:

    MIA_HARNESS_ALLOWED_HOSTS=raw.githubusercontent.com pixi run python -m pytest -s <this file>
"""
import os
from pathlib import Path
from types import ModuleType

import httpx
import imagecodecs
import numpy as np
import pytest

from mia_harness.api import HostNotAllowed, Source, check_array
from mia_harness.cache import DatasetCache
from mia_harness.io import IO, from_env
from mia_harness.loader import load_snippet

HERE = Path(__file__).parent
HOSTNAME = "raw.githubusercontent.com"
ROOT = f"https://{HOSTNAME}/owner/repo/main/data"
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


def picture(k: int, shape: tuple[int, ...] = (H, W)) -> np.ndarray:
    """A picture that only number k has."""
    return np.random.default_rng(k).integers(0, 256, shape, dtype=np.uint8)


def jpeg(a: np.ndarray) -> bytes:
    return bytes(imagecodecs.jpeg_encode(a, level=90))


def decoded(data: bytes) -> np.ndarray:
    return imagecodecs.jpeg_decode(data)


@pytest.fixture
def mod() -> ModuleType:
    """The snippet as the harness loads it: through the loader, which checks snippet.yaml and the params' names."""
    return load_snippet(HERE.parent.parent, HERE.name, set(), {"counts": [1], "classes": [1]})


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


def run(host: Host, folder: str, count: int, first: int = 1, width: int = 3, seed: int = 0,
        shape: tuple[int, ...] = (H, W)) -> str:
    """Put `<folder>/<folder>_<number>.jpg` for `count` numbers from `first` on the host; the first file's url."""
    for k in range(count):
        host.files[f"{folder}/{folder}_{first + k:0{width}d}.jpg"] = jpeg(picture(seed + k, shape))
    return f"{ROOT}/{folder}/{folder}_{first:0{width}d}.jpg"


def open_(mod: ModuleType, io: IO, urls: list[str], **params: object):
    a = mod.open_array(Source(tuple(urls), params), io)
    check_array(a)
    return a


def test_runs_in_url_order_one_file_a_plane(mod, io, host):
    urls = [run(host, "b_20nm", 3, seed=10), run(host, "a_control", 2, seed=20)]     # not sorted: kept as given
    a = open_(mod, io, urls, counts=[3, 2])
    assert (a.axes, a.shape, a.dtype, a.access, a.voxel_size_nm) == ("zyx", (5, H, W), np.uint8, "plane", None)
    # open reads the two first files' headers; a file that is not there is asked for, and no other file is read
    assert {name for name in host.gets() if name in host.files} == {"b_20nm/b_20nm_001.jpg", "a_control/a_control_001.jpg"}
    names = [f"b_20nm/b_20nm_00{n}.jpg" for n in (1, 2, 3)] + [f"a_control/a_control_00{n}.jpg" for n in (1, 2)]
    whole = a.read({})
    assert whole.shape == (5, H, W)
    for k, name in enumerate(names):
        want = decoded(host.files[name])
        assert np.array_equal(whole[k], want)
        assert np.array_equal(a.read({"z": k, "y": slice(3, 11), "x": slice(5, 30)}), want[3:11, 5:30])
    assert a.read({"z": slice(1, 4), "y": slice(0, 4), "x": slice(2, 9)}).shape == (3, 4, 7)
    assert a.read({"z": slice(2, 2)}).shape == (0, H, W)
    assert np.array_equal(a.read({"z": -1}), decoded(host.files[names[-1]]))
    with pytest.raises(IndexError):
        a.read({"z": 5})


def test_a_read_fetches_only_its_planes(mod, io, host):
    a = open_(mod, io, [run(host, "a", 6)], counts=[6])
    host.seen.clear()
    a.read({"z": 4, "y": slice(0, 8), "x": slice(0, 8)})
    assert host.gets() == {"a/a_005.jpg"}


def test_numbers_count_up_from_the_urls_own_and_grow_wider(mod, io, host):
    url = run(host, "s", 4, first=8, width=1)           # s_8, s_9, s_10, s_11
    a = open_(mod, io, [url], counts=[4])
    assert [a.url(k).rsplit("/", 1)[1] for k in range(4)] == ["s_8.jpg", "s_9.jpg", "s_10.jpg", "s_11.jpg"]
    assert np.array_equal(a.read({"z": 3}), decoded(host.files["s/s_11.jpg"]))


def test_the_last_number_of_the_file_name_counts(mod, io, host):
    for n in (1, 2):
        host.files[f"day2/x20_well3_{n:02d}.jpg"] = jpeg(picture(n))
    a = open_(mod, io, [f"{ROOT}/day2/x20_well3_01.jpg"], counts=[2])       # not 20, 3 or the folder's 2
    assert np.array_equal(a.read({"z": 1}), decoded(host.files["day2/x20_well3_02.jpg"]))
    with pytest.raises(ValueError, match=r"x20_well3_NN\.jpg"):              # the error shows which number counts
        open_(mod, io, [f"{ROOT}/day2/x20_well3_01.jpg"], counts=[3])


def test_colour_files_are_zcyx(mod, io, host):
    a = open_(mod, io, [run(host, "rgb", 2, shape=(H, W, 3))], counts=[2])
    assert (a.axes, a.shape) == ("zcyx", (2, 3, H, W))
    want = np.moveaxis(decoded(host.files["rgb/rgb_002.jpg"]), -1, 0)
    assert np.array_equal(a.read({"z": 1}), want)
    assert np.array_equal(a.read({"z": 1, "c": 2, "y": slice(1, 5), "x": slice(0, 3)}), want[2, 1:5, 0:3])
    assert a.read({"c": slice(0, 2)}).shape == (2, 2, H, W)


def test_classes_make_the_label_and_read_no_picture(mod, io, host):
    urls = [run(host, "a_control", 2), run(host, "b_20nm", 3, seed=5)]
    label = open_(mod, io, urls, counts=[2, 3], classes=[1, 4])
    assert (label.axes, label.shape, label.dtype) == ("zyx", (5, H, W), np.uint8)
    host.seen.clear()
    whole = label.read({})
    assert [int(v) for v in whole[:, 0, 0]] == [1, 1, 4, 4, 4]
    assert all((whole[k] == whole[k, 0, 0]).all() for k in range(5))
    assert label.read({"z": 2, "y": slice(0, 7), "x": slice(1, 4)}).tolist() == np.full((7, 3), 4).tolist()
    assert host.seen == []
    colour = open_(mod, io, [run(host, "rgb", 2, shape=(H, W, 3))], counts=[2], classes=[7])
    assert (colour.axes, colour.shape) == ("zyx", (2, H, W))        # a label has no c, whatever its pictures are


def test_without_counts_the_error_states_them(mod, io, host):
    urls = [run(host, "a_control", 109), run(host, "b_20nm", 1), run(host, "c_40nm", 16)]
    with pytest.raises(ValueError, match=r"counts is needed.*counts: \[109, 1, 16\]"):
        open_(mod, io, urls)


@pytest.mark.parametrize("counts, what", [([5, 7], r"b_007\.jpg is not there"), ([5, 5], r"b_006\.jpg is there"),
                                          ([4, 6], r"a_005\.jpg is there"), ([9, 6], r"a_009\.jpg is not there")])
def test_counts_that_do_not_fit_are_refused_with_the_counts_found(mod, io, host, counts, what):
    urls = [run(host, "a", 5), run(host, "b", 6)]
    with pytest.raises(ValueError, match=what + r".*counts: \[5, 6\]"):
        open_(mod, io, urls, counts=counts)


@pytest.mark.parametrize("params, said", [
    ({"counts": [2]}, "one whole number of files"), ({"counts": [2, 0]}, "one whole number of files"),
    ({"counts": [2, "3"]}, "one whole number of files"), ({"counts": [2, 3], "classes": [1]}, "one class id"),
    ({"counts": [2, 3], "classes": [1, 256]}, "one class id"), ({"counts": [2, 3], "classes": [0, 1]}, "one class id"),
    ({"counts": [2, 3], "classes": [True, 1]}, "one class id")])
def test_params_that_do_not_fit_name_the_urls(mod, io, host, params, said):
    urls = [run(host, "a", 2), run(host, "b", 3)]
    with pytest.raises(ValueError, match=said) as e:
        open_(mod, io, urls, **params)
    assert all(url in str(e.value) for url in urls)


def test_urls_that_are_no_first_file(mod, io, host):
    url = run(host, "a", 2)
    host.files["a/readme.jpg"] = jpeg(picture(0))
    host.files["a/notes_1.jpg"] = b"<html>not a picture</html>"
    with pytest.raises(ValueError, match="holds no number"):
        open_(mod, io, [f"{ROOT}/a/readme.jpg"], counts=[1])
    with pytest.raises(ValueError, match=r"a_000\.jpg is not there \(HTTP 404\)"):
        open_(mod, io, [f"{ROOT}/a/a_000.jpg"], counts=[2])
    with pytest.raises(ValueError, match="not a JPEG"):
        open_(mod, io, [f"{ROOT}/a/notes_1.jpg"], counts=[1])
    with pytest.raises(ValueError, match="zip members and globs"):
        open_(mod, io, [f"{ROOT}/a.zip::a_001.jpg"], counts=[1])
    with pytest.raises(ValueError, match="same run"):
        open_(mod, io, [url, f"{ROOT}/a/a_002.jpg"], counts=[2, 1])
    with pytest.raises(ValueError, match="no url"):
        open_(mod, io, [], counts=[])


def test_runs_of_different_sizes_are_not_one_array(mod, io, host):
    urls = [run(host, "a", 2), run(host, "b", 2, shape=(H, W + 8)), run(host, "c", 2, shape=(H, W, 3))]
    with pytest.raises(ValueError, match="differ in the size or colour") as e:
        open_(mod, io, urls, counts=[2, 2, 2])
    assert f"{H}x{W}, 1 component" in str(e.value) and f"{H}x{W + 8}, 1 component" in str(e.value)
    assert f"{H}x{W}, 3 components" in str(e.value)


def test_a_file_of_another_size_or_a_gap_raises_at_read_by_name(mod, io, host):
    url = run(host, "a", 4)
    host.files["a/a_002.jpg"] = jpeg(picture(1, (H + 2, W)))
    del host.files["a/a_003.jpg"]
    a = open_(mod, io, [url], counts=[4])                # the run's ends are there; what lies between is read later
    assert a.read({"z": 0}).shape == (H, W)
    with pytest.raises(ValueError, match=r"a_002\.jpg \(plane 1\) decodes to \(26, 40\)"):
        a.read({"z": 1})
    with pytest.raises(ValueError, match=r"a_003\.jpg \(plane 2\) is not there \(HTTP 404\)"):
        a.read({"z": 2})
    with pytest.raises(ValueError, match=r"a_003\.jpg \(plane 2\) is not there"):
        a.read({"z": slice(2, 4)})


def test_a_long_header_is_read_as_far_as_its_frame(mod, io, host):
    data = jpeg(picture(3))
    padded = data[:2] + b"".join(b"\xff\xe1" + (65533).to_bytes(2, "big") + bytes(65531) for _ in range(3)) + data[2:]
    host.files["p/p_1.jpg"] = padded
    a = open_(mod, io, [f"{ROOT}/p/p_1.jpg"], counts=[1])
    assert a.shape == (1, H, W) and np.array_equal(a.read({"z": 0}), decoded(data))


def test_a_job_that_cannot_ask_the_host_opens_on_the_counts_it_was_given(mod, io, host):
    """A stage job that reads from the cache alone resolves the files it holds and no others: asking for the file
    after a run's last raises HostNotAllowed there, and is no reason to fail."""
    url = run(host, "a", 3)

    class Offline:
        def __init__(self, inner: IO) -> None:
            self.open, self.fetch = inner.open, inner.fetch

        def read_many(self, reads: list) -> list:
            raise HostNotAllowed(HOSTNAME, [])

    a = open_(mod, Offline(io), [url], counts=[3])
    assert a.shape == (3, H, W) and np.array_equal(a.read({"z": 2}), decoded(host.files["a/a_003.jpg"]))
    with pytest.raises(ValueError, match="cannot ask the host"):
        open_(mod, Offline(io), [url])


def test_a_harness_without_read_many_or_fetch_all(mod, io, host):
    urls = [run(host, "a", 3), run(host, "b", 2, seed=7)]

    class Older:
        def __init__(self, inner: IO) -> None:
            self.open, self.fetch = inner.open, inner.fetch

    a = open_(mod, Older(io), urls, counts=[3, 2])
    assert np.array_equal(a.read({})[4], decoded(host.files["b/b_002.jpg"]))
    with pytest.raises(ValueError, match=r"counts: \[3, 2\]"):
        open_(mod, Older(io), urls, counts=[3, 3])


@pytest.mark.skipif(HOSTNAME not in os.environ.get("MIA_HARNESS_ALLOWED_HOSTS", ""), reason="needs the real host")
def test_the_dataset_it_was_written_for(mod, tmp_path, monkeypatch):
    monkeypatch.setenv("MIA_HARNESS_JOB_BYTES", os.environ.get("MIA_HARNESS_JOB_BYTES", "100000000"))
    base = ("https://raw.githubusercontent.com/taxol-image-classification/dataset/"
            "73e598899d7f75edd55e192d745297846b7ff50c/data")
    urls = [f"{base}/{c}/{c}_001.jpg" for c in ("a_control", "b_20nm", "c_40nm", "d_100nm")]
    job = from_env(tmp_path)
    try:
        with pytest.raises(ValueError, match=r"counts: \[109, 109, 110, 110\]"):
            open_(mod, job, urls)
        a = open_(mod, job, urls, counts=[109, 109, 110, 110])
        assert (a.axes, a.shape, a.dtype) == ("zyx", (438, 1200, 1600), np.uint8)
        assert a.url(437).endswith("/d_100nm/d_100nm_110.jpg") and a.url(109).endswith("/b_20nm/b_20nm_001.jpg")
        box = a.read({"z": 328, "y": slice(0, 256), "x": slice(0, 256)})
        assert box.shape == (256, 256) and box.std() > 1
        label = open_(mod, job, urls, counts=[109, 109, 110, 110], classes=[1, 2, 3, 4])
        assert [int(label.read({"z": k, "y": slice(0, 1), "x": slice(0, 1)})[0, 0]) for k in (0, 108, 109, 218, 437)] \
            == [1, 1, 2, 3, 4]
    finally:
        job.close()
