"""Tests of this snippet (issue 1761). Not loaded by the harness: only snippet.py is.

    cd harness && pixi run python -m pytest ../snippets/csv-threshold-column-jpeg-png-zip-sizes-glob-i1761/test_snippet.py

All but the last run without a network: the snippet is loaded through the real loader and reads through the
harness's real `IO`, whose HTTP client is answered by `Host`, a stand-in for zenodo.org (HEAD with a length, GET
with Range). The raw's snippet (jpeg-png-zip-sizes-glob-i565) is opened beside the label, so the planes are
compared with the pictures they belong to. The last test reads the dataset the snippet was written for and runs
only when the job may reach its host:

    MIA_HARNESS_ALLOWED_HOSTS=zenodo.org pixi run python -m pytest -s <this file>
"""
import csv
import io as stdio
import os
import zipfile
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
HOSTNAME = "zenodo.org"
ROOT = f"https://{HOSTNAME}/api/records/1/files"
RAW = "jpeg-png-zip-sizes-glob-i565"
HEADER = ["id", "imagename", "cored", "diffuse", "CAA", "negative", "flag", "notsure"]


class Host:
    """`files`: path below ROOT -> bytes. `seen` lists (method, path, Range header) of every request."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.seen: list[tuple[str, str, str | None]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        name = str(request.url).removeprefix(ROOT + "/")
        wanted = request.headers.get("range")
        self.seen.append((request.method, name, wanted))
        if name not in self.files:
            return answer(404, {}, b"404: Not Found")
        data = self.files[name]
        said = {"ETag": f'"{hash(data) & 0xffffffff:x}"', "Accept-Ranges": "bytes"}
        if request.method == "HEAD":
            return answer(200, {**said, "Content-Length": str(len(data))}, b"")
        if wanted is None:
            return answer(200, said, data)
        first, last = (int(v) for v in wanted.removeprefix("bytes=").split("-"))
        body = data[first:last + 1]
        return answer(206, {**said, "Content-Range": f"bytes {first}-{first + len(body) - 1}/{len(data)}"}, body)


def answer(code: int, headers: dict[str, str], body: bytes) -> httpx.Response:
    return httpx.Response(code, headers={"Content-Length": str(len(body)), **headers}, stream=httpx.ByteStream(body))


def picture(k: int, shape: tuple[int, int] = (16, 24)) -> np.ndarray:
    """A colour picture that has no zero in it after JPEG coding either, so that it is told from a canvas's fill."""
    return np.random.default_rng(k).integers(96, 160, (*shape, 3), dtype=np.uint8)


def table(rows: list[list[object]], header: list[str] = HEADER, separator: str = ",") -> bytes:
    out = stdio.StringIO()
    csv.writer(out, delimiter=separator, lineterminator="\n").writerows([header, *rows])
    return out.getvalue().encode()


def row(k: int, path: str, cored: object = 0.0, diffuse: object = 0.0, caa: object = 0.0) -> list[object]:
    return [k // 2, path, cored, diffuse, caa, 1.0, 0.0, 0.0]      # `id` repeats: it is not a key


def zipped(members: dict[str, bytes]) -> bytes:
    out = stdio.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return out.getvalue()


# five tiles of a split in two slide folders, as Tiles.zip holds them; the cells are those of the real tables
TILES = {"s1/neg_s1_0_10_1.jpg": ("0.0", "0.0", "0.0"),
         "s1/s1_2_20.jpg_0.jpg": ("1.0", "0.3953", "0.99"),        # 0.99 is not above 0.99
         "s1/s1_2_20.jpg_1.jpg": ("3.4807692307692313", "2.0", "0.0"),
         "s2/a_1.jpg": ("0.0063502673796791455", "1.0", "1.0"),
         "s2/a_10.jpg": ("0.9900000001", "0.0", "0"),
         }
ORDER = sorted(TILES)       # by name as strings: 'a_1.jpg' before 'a_10.jpg', '.jpg_0' before '.jpg_1'


def tiles_zip(split: str = "validation", shapes: dict[str, tuple[int, int]] | None = None,
              rows: list[list[object]] | None = None, **extra: bytes) -> bytes:
    members = {f"tiles/{split}/{name}": bytes(imagecodecs.jpeg_encode(picture(k, (shapes or {}).get(name, (16, 24)))))
               for k, name in enumerate(TILES)}
    if rows is None:        # the rows in another order than the members
        rows = [row(k, name, *TILES[name]) for k, name in reversed(list(enumerate(TILES)))]
    members[f"tiles/{split}.csv"] = table(rows)
    members["tiles/other/s9/x.jpg"] = bytes(imagecodecs.jpeg_encode(picture(99)))      # another split's tile
    members.update(extra)
    return zipped(members)


@pytest.fixture
def mod() -> ModuleType:
    """The snippet as the harness loads it: through the loader, which checks snippet.yaml and the params' names."""
    return load_snippet(HERE.parent.parent, HERE.name, set(), dict.fromkeys(
        ("glob", "column", "threshold", "path_column", "prefix", "size", "canvas", "staged")))


@pytest.fixture
def raw() -> ModuleType:
    return load_snippet(HERE.parent.parent, RAW, set(), dict.fromkeys(("glob", "size", "canvas", "staged")))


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


URL = f"{ROOT}/Tiles.zip/content"
BOUND = {"glob": "tiles/validation/*/*.jpg", "path_column": "imagename", "prefix": "tiles/validation/",
         "threshold": 0.99}


def open_(mod: ModuleType, io: IO, urls: list[str] | None = None, **params: object):
    urls = [URL, f"{URL}::tiles/validation.csv"] if urls is None else urls
    params = {k: v for k, v in {**BOUND, **params}.items() if v is not None}       # None: leave the param out
    a = mod.open_array(Source(tuple(urls), params), io)
    check_array(a)
    return a


def test_a_plane_is_1_where_its_tiles_cell_is_above_the_threshold(mod, raw, io, host):
    host.files["Tiles.zip/content"] = tiles_zip()
    pictures = raw.open_array(Source((URL,), {"glob": BOUND["glob"], "canvas": [16, 24]}), io)
    for column, at in (("cored", 0), ("diffuse", 1), ("CAA", 2)):
        a = open_(mod, io, column=column, canvas=[16, 24])
        assert (a.axes, a.shape, a.dtype, a.access, a.voxel_size_nm) == ("zyx", (5, 16, 24), np.uint8, "plane", None)
        assert a.shape == pictures.shape[:1] + pictures.shape[2:]
        assert a.members == [f"{URL}::tiles/validation/{name}" for name in ORDER]      # the raw's order
        want = [int(float(TILES[name][at]) > 0.99) for name in ORDER]
        assert a.values.tolist() == want and (a.column, a.threshold) == (column, 0.99)
        whole = a.read({})
        for k in range(5):
            assert (whole[k] == want[k]).all()
            assert np.array_equal(a.read({"z": k, "y": slice(3, 11), "x": slice(5, 20)}), whole[k, 3:11, 5:20])
        assert np.array_equal(a.read({"z": slice(1, 4), "y": 2}), whole[1:4, 2])
    assert open_(mod, io, column="cored", canvas=[16, 24]).values.tolist() == [0, 1, 1, 0, 1]
    assert open_(mod, io, column="diffuse", canvas=[16, 24]).values.tolist() == [0, 0, 1, 1, 0]
    assert open_(mod, io, column="CAA", canvas=[16, 24]).values.tolist() == [0, 0, 0, 1, 0]


def test_the_threshold_is_strict_and_the_bindings_to_choose(mod, io, host):
    host.files["Tiles.zip/content"] = tiles_zip()
    assert open_(mod, io, column="CAA", canvas=[16, 24], threshold=0.98).values.tolist() == [0, 1, 0, 1, 0]
    assert open_(mod, io, column="CAA", canvas=[16, 24], threshold=1).values.tolist() == [0, 0, 0, 0, 0]
    assert open_(mod, io, column="cored", canvas=[16, 24], threshold=0).values.tolist() == [0, 1, 1, 1, 1]
    assert open_(mod, io, column="cored", canvas=[16, 24], threshold=-1).values.tolist() == [1, 1, 1, 1, 1]
    with pytest.raises(ValueError, match=r"params.threshold is needed.*'cored' \(5 values from 0 to 3.48077, 4 cells > 0\)"):
        open_(mod, io, column="cored", canvas=[16, 24], threshold=None)
    for bad in ("0.99", True, float("nan"), [0.99]):
        with pytest.raises(ValueError, match="params.threshold must be a number"):
            open_(mod, io, column="cored", canvas=[16, 24], threshold=bad)


def test_a_canvas_puts_1_on_the_picture_and_0_on_the_fill_as_the_raw_places_it(mod, raw, io, host):
    shapes = {"s1/s1_2_20.jpg_0.jpg": (10, 13), "s2/a_10.jpg": (7, 24)}
    host.files["Tiles.zip/content"] = tiles_zip(shapes=shapes)
    pictures = raw.open_array(Source((URL,), {"glob": BOUND["glob"], "canvas": [16, 24]}), io)
    a = open_(mod, io, column="cored", canvas=[16, 24])
    for k in range(5):
        on_picture = pictures.read({"z": k}).min(axis=0) > 0
        assert np.array_equal(a.read({"z": k}), on_picture * a.values[k])
    assert a.read({"z": 1}).sum() == 10 * 13 and a.read({"z": 4}).sum() == 7 * 24
    small = open_(mod, io, column="cored", canvas=[12, 24])
    assert small.read({"z": 1}).sum() == 10 * 13
    with pytest.raises(ValueError, match="larger than params.canvas 12x24"):
        small.read({"z": 2})


def test_open_with_a_canvas_reads_the_directory_and_the_table_and_a_plane_of_0_reads_nothing(mod, io, host):
    host.files["Tiles.zip/content"] = tiles_zip()
    a = open_(mod, io, column="cored", canvas=[16, 24])
    assert a._sizes == {}                   # no picture's header was read
    before = len(host.seen)
    assert not a.read({"z": 0}).any() and not a.read({"z": 3}).any()
    assert len(host.seen) == before and a._sizes == {}
    assert a.read({"z": 1}).all() and set(a._sizes) == {1}


def test_one_size_needs_neither_param_and_size_chooses_the_raws_planes(mod, raw, io, host):
    host.files["Tiles.zip/content"] = tiles_zip()
    a = open_(mod, io, column="cored")
    assert (a.shape, a.access) == ((5, 16, 24), "chunk")
    assert a.read({}).reshape(5, -1).max(axis=1).tolist() == [0, 1, 1, 0, 1]
    shapes = {"s1/s1_2_20.jpg_0.jpg": (10, 13), "s2/a_10.jpg": (10, 13)}
    host.files["Sized.zip/content"] = tiles_zip(shapes=shapes)
    urls = [f"{ROOT}/Sized.zip/content", f"{ROOT}/Sized.zip/content::tiles/validation.csv"]
    with pytest.raises(ValueError, match=r"2 different sizes.*\[16, 24\] has 3.*\[10, 13\] has 2"):
        open_(mod, io, urls, column="cored")
    for size, planes in (([16, 24], [0, 2, 3]), ([10, 13], [1, 4])):
        a = open_(mod, io, urls, column="cored", size=size)
        pictures = raw.open_array(Source((urls[0],), {"glob": BOUND["glob"], "size": size}), io)
        assert a.shape == (len(planes), *size) == pictures.shape[:1] + pictures.shape[2:]
        assert a.members == [f"{urls[0]}::tiles/validation/{ORDER[k]}" for k in planes]
        assert a.values.tolist() == [[0, 1, 1, 0, 1][k] for k in planes]
    with pytest.raises(ValueError, match="both given"):
        open_(mod, io, urls, column="cored", size=[16, 24], canvas=[16, 24])
    assert open_(mod, io, column="cored", staged=True).values.tolist() == [0, 1, 1, 0, 1]


def test_a_table_beside_the_zip_with_semicolons_a_bom_and_an_empty_prefix(mod, io, host):
    host.files["Tiles.zip/content"] = tiles_zip()
    rows = [row(k, f"tiles/validation/{name}", *TILES[name]) for k, name in enumerate(TILES)]
    host.files["labels.csv"] = b"\xef\xbb\xbf" + table(rows, separator=";").replace(b"\n", b"\r\n")
    a = open_(mod, io, [f"{ROOT}/labels.csv", URL], column="cored", canvas=[16, 24], prefix="")
    assert a.values.tolist() == [0, 1, 1, 0, 1]
    host.files["labels.tsv"] = table(rows, separator="\t")
    assert open_(mod, io, [URL, f"{ROOT}/labels.tsv"], column="diffuse", canvas=[16, 24], prefix="").values.tolist() \
        == [0, 0, 1, 1, 0]


def test_the_pictures_and_the_rows_must_name_each_other_one_to_one(mod, io, host):
    rows = [row(k, name, *TILES[name]) for k, name in enumerate(TILES)]
    def refused(changed: list[list[object]], match: str, **params: object) -> None:
        name = f"T{len(host.files)}.zip/content"       # each case its own zip
        host.files[name] = tiles_zip(rows=changed)
        with pytest.raises(ValueError, match=match):
            open_(mod, io, [f"{ROOT}/{name}", f"{ROOT}/{name}::tiles/validation.csv"],
                  **{"column": "cored", "canvas": [16, 24], **params})

    refused(rows[:-1], r"1 pictures have no row: 's2/a_10.jpg'; 0 rows have no picture")
    refused(rows + [row(9, "s2/gone.jpg")], r"0 pictures have no row: none; 1 rows have no picture: 's2/gone.jpg' \(line 7\)")
    refused(rows + [rows[0]], r"holds 1 paths in more than one row: 's1/neg_s1_0_10_1.jpg' \(line 2 and line 7\)")
    # the file name alone is not the path, and the id is not a key
    refused([row(k, name.rpartition("/")[2], *TILES[name]) for k, name in enumerate(TILES)], "5 pictures have no row")
    refused(rows, r"column 'id' holds 2 paths in more than one row: '0' \(line 2 and line 3\)", path_column="id")
    for cell in ("", "nan", "inf", "yes", "1_0", "0,5"):
        refused(rows[:-1] + [row(4, "s2/a_10.jpg", cell)],
                rf"column 'cored' holds 1 cells that are not plain decimal numbers: {cell!r} \(line 6, path 's2/a_10.jpg'\)")
    refused(rows, "both name 'cored'", path_column="cored")


def test_a_missing_or_unfitting_param_names_the_choices(mod, io, host):
    host.files["Tiles.zip/content"] = tiles_zip()
    columns = (r"Columns whose cells are all numbers, of which params.column is one: 'id' \(3 values from 0 to 2, "
               r"3 cells > 0, 3 cells > 0.99\), 'cored' \(5 values from 0 to 3.48077, 4 cells > 0, 3 cells > 0.99\), "
               r"'diffuse' \(4 values from 0 to 2, 3 cells > 0, 2 cells > 0.99\), 'CAA' \(4 values from 0 to 1, "
               r"2 cells > 0, 1 cells > 0.99\).*Columns of text whose cells all differ, of which params.path_column "
               r"is one: 'imagename' \(e.g. 's2/a_10.jpg', 's2/a_1.jpg', 's1/s1_2_20.jpg_1.jpg' and 2 more\)")
    with pytest.raises(ValueError, match="params.column is needed.*" + columns):
        open_(mod, io, canvas=[16, 24])
    with pytest.raises(ValueError, match="params.column: 'Cored' is not a column of.*" + columns):
        open_(mod, io, column="Cored", canvas=[16, 24])
    with pytest.raises(ValueError, match="params.path_column is needed.*" + columns):
        open_(mod, io, column="cored", canvas=[16, 24], path_column=None)
    with pytest.raises(ValueError, match=r"params.prefix is needed.*'tiles/validation/s1/neg_s1_0_10_1.jpg' is the "
                                         r"prefix 'tiles/validation/' followed by the cell 's1/neg_s1_0_10_1.jpg'"):
        open_(mod, io, column="cored", canvas=[16, 24], prefix=None)
    with pytest.raises(ValueError, match=r"params.prefix 'tiles/val/' is not the start of 5 of the 5 member names"):
        open_(mod, io, column="cored", canvas=[16, 24], prefix="tiles/val/")
    with pytest.raises(ValueError, match="5 pictures have no row.*5 rows have no picture"):
        open_(mod, io, column="cored", canvas=[16, 24], prefix="tiles/")
    with pytest.raises(ValueError, match=r"params.glob is missing.*tiles/validation/s#/ \(5 .jpg in 2 folders\)"):
        open_(mod, io, column="cored", canvas=[16, 24], glob=None)
    with pytest.raises(ValueError, match=r"is not the start of 1 of the 6 member names params.glob matches: 'tiles/other/s9/x.jpg'"):
        open_(mod, io, column="cored", canvas=[16, 24], glob="tiles/*/*/*.jpg")
    with pytest.raises(ValueError, match="takes the zips that hold the pictures"):
        open_(mod, io, [URL], column="cored", canvas=[16, 24])


# ---- the dataset the snippet was written for ----

REAL = "https://zenodo.org/api/records/1470797/files/Tiles.zip/content"
# cells > 0.99 per column, measured by the debugging round of issue 1761 from the tables alone
COUNTS = {"validation": (8630, {"cored": 381, "diffuse": 7487, "CAA": 126}),
          "hold-out": (10873, {"cored": 98, "diffuse": 10480, "CAA": 6})}


@pytest.mark.skipif("zenodo.org" not in os.environ.get("MIA_HARNESS_ALLOWED_HOSTS", ""),
                    reason="needs MIA_HARNESS_ALLOWED_HOSTS=zenodo.org")
def test_plaquebox_tiles(mod, raw, tmp_path):
    os.environ.setdefault("MIA_HARNESS_JOB_BYTES", str(1 << 30))
    job = from_env(Path(os.environ.get("MIA_TEST_WORK", tmp_path)))
    try:
        for split, (tiles, counts) in COUNTS.items():
            glob, prefix = f"tiles/{split}/*/*.jpg", f"tiles/{split}/"
            pictures = raw.open_array(Source((REAL,), {"glob": glob, "canvas": [256, 256]}), job)
            for column, count in counts.items():
                a = mod.open_array(Source((REAL, f"{REAL}::tiles/{split}.csv"), {
                    "glob": glob, "canvas": [256, 256], "column": column, "threshold": 0.99,
                    "path_column": "imagename", "prefix": prefix}), job)
                check_array(a)
                assert a.shape == (tiles, 256, 256) == pictures.shape[:1] + pictures.shape[2:]
                assert int(a.values.sum()) == count
                assert all(m.startswith(f"{REAL}::{prefix}") for m in a.members) and a.members == sorted(a.members)
                print(split, column, a.shape, int(a.values.sum()), getattr(job, "bytes_fetched", ""))
            one, zero = int(np.flatnonzero(a.values)[0]), int(np.flatnonzero(a.values == 0)[0])
            assert a.read({"z": one}).all() and not a.read({"z": zero}).any()      # a 256 x 256 tile fills its plane
            assert pictures.read({"z": one}).shape == (3, 256, 256)
    finally:
        job.close()
