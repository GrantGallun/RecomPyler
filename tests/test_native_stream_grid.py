"""The generated corpus changes one dimension at a time."""
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

import pytest


grid = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/kernel_lab/native_stream_grid.py"))


def test_every_form_has_identical_answers_for_each_computation():
    cases = dict(grid["programs"]())
    assert len(set(cases.values())) == len(cases) == 1008
    grouped = {}
    original = sys.argv
    for key, source in cases.items():
        code = compile(source, key, "exec")
        values = tuple(grid["reference"](code, n) for n in grid["INPUTS"])
        grouped.setdefault(key.split("|", 2)[2], []).append(values)
    assert sys.argv is original
    assert len(grouped) == 144
    assert all(len(rows) == 7 and len(set(rows)) == 1 for rows in grouped.values())


@pytest.mark.parametrize("fault", ["stdout", "stderr", "returncode", None])
def test_worker_result_checked_on_every_input(tmp_path, fault):
    key, src = next(grid["programs"]())
    seen = []

    class Worker:
        def run(self, path, args, timeout):
            assert path.read_bytes() == src.encode()
            seen.append(int(args[0]))
            result = SimpleNamespace(returncode=0, stderr=b"", stdout=grid["reference"](src, seen[-1]),
                                     route="child")
            if len(seen) == 4 and fault:
                setattr(result, fault, 1 if fault == "returncode" else b"wrong")
            return result

    args = (Worker(), tmp_path / "trial.py", key, src)
    if fault:
        with pytest.raises(ValueError, match="Mismatch"):
            grid["observe"](*args)
    else:
        assert grid["observe"](*args) == ["child"] * 4
    assert tuple(seen) == grid["INPUTS"]
