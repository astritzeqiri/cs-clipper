import gzip
from pathlib import Path

import pytest
import zstandard

from clipper import demos
from clipper.config import Settings
from clipper.errors import CorruptDemoError, PathError

from .conftest import FAKE_DEM


@pytest.fixture(autouse=True)
def fake_header(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pretend every valid-magic file is a de_mirage demo."""
    def read_header(path: Path) -> dict[str, str]:
        if demos.sniff(path) != "dem":
            raise CorruptDemoError("bad")
        return {"map_name": "de_mirage", "server_name": "FACEIT"}
    monkeypatch.setattr(demos, "read_header", read_header)


def test_decompressed_name() -> None:
    assert demos.decompressed_name(Path("/d/a.dem.zst")).name == "a.dem"
    assert demos.decompressed_name(Path("/d/a.dem.gz")).name == "a.dem"
    assert demos.decompressed_name(Path("/d/a.zst")).name == "a.dem"


@pytest.mark.parametrize("ext,compress", [(".zst", zstandard.ZstdCompressor().compress), (".gz", gzip.compress)])
def test_decompress(tmp_path: Path, ext: str, compress) -> None:
    src = tmp_path / f"m.dem{ext}"
    src.write_bytes(compress(FAKE_DEM))
    out = demos.decompress(src)
    assert out == tmp_path / "m.dem"
    assert out.read_bytes() == FAKE_DEM
    assert not (tmp_path / "m.dem.part").exists()


def test_decompress_rejects_garbage(tmp_path: Path) -> None:
    bad = tmp_path / "bad.dem.zst"
    bad.write_bytes(b"not an archive")
    with pytest.raises(CorruptDemoError):
        demos.decompress(bad)
    truncated = tmp_path / "trunc.dem.zst"
    truncated.write_bytes(zstandard.ZstdCompressor().compress(FAKE_DEM)[:20])
    with pytest.raises(CorruptDemoError):
        demos.decompress(truncated)
    assert not (tmp_path / "trunc.dem").exists()


def test_scan_finds_decompresses_and_caches(home: Path, settings: Settings) -> None:
    root = Path(settings.demos_dir)
    (root / "nested").mkdir()
    (root / "a.dem").write_bytes(FAKE_DEM)
    (root / "nested" / "b.dem.zst").write_bytes(zstandard.ZstdCompressor().compress(FAKE_DEM))
    (root / "broken.dem.gz").write_bytes(b"\x1f\x8bnope")

    found = demos.scan(settings)
    by_name = {d.filename: d for d in found}
    assert by_name["a.dem"].map == "de_mirage"
    assert by_name["b.dem"].map == "de_mirage"
    assert (root / "nested" / "b.dem").exists()
    assert by_name["broken.dem.gz"].error

    # second scan reuses ids, and removed files drop out of the index
    (root / "a.dem").unlink()
    again = {d.filename: d for d in demos.scan(settings)}
    assert "a.dem" not in again
    assert again["b.dem"].id == by_name["b.dem"].id


def test_scan_rejects_bad_folder(home: Path, settings: Settings, tmp_path: Path) -> None:
    with pytest.raises(PathError):
        demos.scan(settings, str(tmp_path / "nope"))
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(PathError):  # exists, but isn't a configured folder
        demos.scan(settings, str(other))


def test_get_demo_by_id_name_and_path(home: Path, settings: Settings) -> None:
    root = Path(settings.demos_dir)
    (root / "a.dem").write_bytes(FAKE_DEM)
    [d] = demos.scan(settings)
    assert demos.get_demo(d.id, settings).path == d.path
    assert demos.get_demo("a.dem", settings).id == d.id
    assert demos.get_demo(str(root / "a.dem"), settings).id == d.id
    with pytest.raises(PathError):
        demos.get_demo("missing.dem", settings)
