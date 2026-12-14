import gzip
import json

from app import demo_bundle
from app.services import build_demo


def test_bundle_round_trip_matches_a_fresh_build(tmp_path):
    path = demo_bundle.write(tmp_path / "demo.json.gz")
    loaded = demo_bundle.load(path)
    assert loaded is not None
    prepared, as_of = loaded
    fresh, fresh_as_of = build_demo()
    assert prepared == fresh  # same sha, quality and payload bytes: the build is deterministic
    assert as_of == fresh_as_of


def test_stale_or_corrupt_bundle_is_ignored(tmp_path):
    path = demo_bundle.write(tmp_path / "demo.json.gz")
    doc = json.loads(gzip.decompress(path.read_bytes()))
    doc["source_digest"] = "old"
    path.write_bytes(gzip.compress(json.dumps(doc).encode()))
    assert demo_bundle.load(path) is None

    path.write_bytes(b"not gzip")
    assert demo_bundle.load(path) is None
    assert demo_bundle.load(tmp_path / "missing.json.gz") is None
