"""Program routes and observed sites are distinct kinds of evidence."""
from pathlib import Path
import runpy
import sys
from unittest.mock import patch
from zipfile import ZipFile
import json

import pytest


def api():
    path = Path(__file__).resolve().parents[1] / "tools/kernel_lab/native_operation_matrix.py"
    return runpy.run_path(str(path))


@pytest.fixture(autouse=True)
def lab_path(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools/kernel_lab"))


def test_generated_contexts_match_when_the_binding_has_the_same_value(capsys):
    pairs = {}
    for mode, op, driver, source in api()["combinations"]():
        with patch.object(sys, "argv", ["test.py", "7"]):
            exec(source, {})
        pairs.setdefault((op, driver), {})[mode] = capsys.readouterr().out
    assert len(pairs) == 32
    for values in pairs.values():
        assert values["fixed"] and values["fixed"] == values["variable"]


def test_late_reuse_alone_does_not_count_as_continued_reuse():
    case = row("panel", ["child", "child", "reused"])
    group = api()["index"]({"trial": case}, {"LOAD_NAME"})["panel"]
    assert group["without_reuse"] == ["LOAD_NAME"]


def row(group, routes, bare=False):
    return dict(group=group, routes=routes, bare=bare,
                sites={"<module>": {"LOAD_NAME": 2}, "f": {"LOAD_NAME": 1, "BINARY_OP": 3}},
                operations={"f": {"BINARY_OP +": 1, "BINARY_OP -": 2}})


def test_count_programs_once_and_keep_sites_separate_from_routes():
    rows = {
        "fallback": row("panel", ["child"] * 3),
        "immediate": row("panel", ["native", "reused", "reused"], bare=True),
        "delayed": row("panel", ["child", "native", "reused"]),
        "other": row("upstream", ["child"] * 3),
    }
    result = api()["index"](rows, {"LOAD_NAME", "RAISE_VARARGS"})
    panel = result["panel"]
    assert panel["programs"] == 3
    assert panel["operations"]["LOAD_NAME"] == {
        "observed": ["delayed", "fallback", "immediate"],
        "reused": ["delayed", "immediate"], "bare": ["immediate"]}
    assert panel["operations"]["BINARY_OP +"] == panel["operations"]["BINARY_OP"]
    assert panel["unobserved"] == panel["without_bare"] == ["RAISE_VARARGS"]
    assert result["upstream"]["unobserved"] == ["RAISE_VARARGS"]
    assert result["upstream"]["without_reuse"] == ["LOAD_NAME", "RAISE_VARARGS"]


def test_closed_plan_details_do_not_create_unexecuted_sites():
    item = row("upstream", ["child", "native", "reused"])
    item["closed_plan"] = dict(sites=["MATCH_CLASS"], fields=0, arithmetic=0)
    result = api()["index"]({"x": item}, {"MATCH_CLASS", "LOAD_NAME"})["upstream"]
    assert result["unobserved"] == ["MATCH_CLASS"]
    assert result["operations"]["LOAD_NAME"]["reused"] == ["x"]
    assert result["without_bare"] == ["LOAD_NAME", "MATCH_CLASS"]


def test_reject_modified_binary_or_archive(tmp_path):
    tools = api()
    folder = tmp_path / "final"
    (folder / "dist").mkdir(parents=True)
    archive = folder / "dist.zip"
    exe = folder / "dist/recompyler.exe"
    exe.write_bytes(b"original")
    with ZipFile(archive, "w") as z:
        z.write(exe, "dist/recompyler.exe")
    sha = tools["digest"](archive.read_bytes())
    (tmp_path / "source-state.json").write_text(json.dumps({"archive": sha}))
    assert tools["check_release"](tmp_path) == (exe, sha)
    exe.write_bytes(b"instrumented")
    with pytest.raises(ValueError, match="member"):
        tools["check_release"](tmp_path)
    archive.write_bytes(b"changed")
    with pytest.raises(ValueError, match="archive"):
        tools["check_release"](tmp_path)
