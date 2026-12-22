"""Standalone startup across manifest sizes and layout fan-out."""
import marshal
import os
import sys
from types import SimpleNamespace

import pytest

import _recompyler_run as run


@pytest.mark.skipif(sys.version_info < (3, 13), reason="requires marshal allow_code")
@pytest.mark.parametrize("size", [4095, 4096, 4097, 32768])
def test_manifest_reads_complete_record(tmp_path, size):
    def record(n):
        return ((1, 2, 3), "47", ("m" * n,), (), 0)

    header = len(marshal.dumps(record(256))) - 256
    manifest = record(size - header)
    data = marshal.dumps(manifest)
    assert len(data) == size
    ready = tmp_path / "ready"
    ready.write_bytes(data)
    assert run._read_manifest(tmp_path) == manifest
    ready.write_bytes(data[:-1])
    assert run._read_manifest(tmp_path) is None


@pytest.mark.skipif(sys.version_info < (3, 13), reason="requires marshal allow_code")
def test_manifest_never_decodes_code(tmp_path):
    (tmp_path / "ready").write_bytes(marshal.dumps((b"x" * 5000, (lambda: None).__code__)))
    assert run._read_manifest(tmp_path) is None


@pytest.mark.parametrize("edit", ["dependency", "artifact"])
def test_absolute_dependency_and_relative_artifact_both_invalidate(tmp_path, edit):
    pack = tmp_path / "12"
    pack.mkdir()
    script = tmp_path / "main.py"
    dependency = tmp_path / "lib.py"
    artifact = pack / "lib.typed-module"
    for path in (script, dependency, artifact):
        path.write_bytes(b"original")
    source = run.file_stamp(script)
    inputs = ((str(script), source), (str(dependency), run.file_stamp(dependency)),
              (artifact.name, run.file_stamp(artifact)))
    names = ("__main__", "lib")
    manifest = source, pack.name, names, inputs, 0
    assert run._validate_manifest(tmp_path, manifest, source, script=str(script)) == (names, str(pack))
    changed = dependency if edit == "dependency" else artifact
    changed.write_bytes(b"edited")
    retrain = set()
    assert run._validate_manifest(tmp_path, manifest, source, script=str(script), retrain=retrain) is None
    assert retrain == set(names)


def test_run_directory_normalizes_relative_cache_once(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    adapter = SimpleNamespace(run_cache_build=lambda: 1, python_image=lambda: ("exe",), COMPILER_DIGEST="build")
    script = str(tmp_path / "app.py")
    absolute = run._run_directory(adapter, script, str(tmp_path / "cache"), "auto")
    assert os.path.dirname(absolute) == str(tmp_path / "cache" / "run")
    assert run._run_directory(adapter, script, os.path.join("sub", "..", "cache"), "auto") == absolute


def test_layout_edges_grouped_in_one_pass():
    # A target may be shared between callers and a wrapper can dispatch
    # multiple distinct targets, even when some edges repeat.
    edges = iter([("a", "x"), ("b", "x"), ("a", "x"), ("a", "y")])
    callers, targets = run._layout_index(edges)
    assert callers == {"a": {"x", "y"}, "b": {"x"}}
    assert targets == {"x", "y"}
    targets.remove("x")
    assert callers["b"] == {"x"}


def test_layout_paths_share_terminal_targets():
    callers, targets = run._layout_index([("script", "wrapper", "x"), ("script", "y"),
                                          ("script", "wrapper", "z")])
    assert callers == {"script": {"x", "y", "z"}, "wrapper": {"x", "z"}}
    assert targets == {"x", "y", "z"}
