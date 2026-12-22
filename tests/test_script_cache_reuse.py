"""Cross-entry reuse, authentication and opt-out behavior for script code."""
import os
from pathlib import Path
import subprocess
import sys

from test_typed_run_cli import invoke, pytestmark


def _script(path, value):
    definitions = "".join(f"def convert{i}(x): return (x + {i}) * 2\n" for i in range(700))
    path.write_text(definitions + f"print(convert699({value}))\n", encoding="utf-8")


def _records(root):
    return set((root / "cache" / "script-code-v1").glob("*.rbc"))


def _session(root, script):
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
               RECOMPYLER_LIBRARY_CACHE=str(root / "cache"), PYTHON_JIT="0")
    return subprocess.run([sys.executable, "-m", "recompyler", "session", "--stats",
                           "--repeat", "2", script], env=env, cwd=root,
                          capture_output=True, check=True, timeout=30)


def test_shared_between_script_and_session_and_swapped_record_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    monkeypatch.delenv("RECOMPYLER_JIT", raising=False)
    a, b = tmp_path / "a.py", tmp_path / "b.py"
    _script(a, 1)
    _script(b, 2)
    first = _session(tmp_path, a)
    assert first.stdout.splitlines() == [b"1400"] * 2
    assert b"script_cache=miss" in first.stderr
    record_a, = _records(tmp_path)
    second = invoke(tmp_path, "--stats", a)
    assert second.stdout.strip() == b"1400" and b"script_cache=hit" in second.stderr
    assert invoke(tmp_path, b).stdout.strip() == b"1402"
    record_b, = _records(tmp_path) - {record_a}
    record_a.write_bytes(record_b.read_bytes())
    repaired = invoke(tmp_path, "--stats", a)
    assert repaired.stdout.strip() == b"1400" and b"script_cache=miss" in repaired.stderr
    assert b"script_cache=hit" in _session(tmp_path, a).stderr
    assert b"script_cache=hit" in _session(tmp_path, b).stderr


def test_audit_and_cache_opt_out_keep_source_execution(tmp_path, monkeypatch):
    script = tmp_path / "a.py"
    _script(script, 1)
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "0")
    disabled = invoke(tmp_path, "--stats", script)
    assert disabled.stdout.strip() == b"1400" and b"script_cache=" not in disabled.stderr
    assert not _records(tmp_path)
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    assert invoke(tmp_path, script).returncode == 0
    assert _records(tmp_path)
    (tmp_path / "sitecustomize.py").write_text("""
import sys
def audit(event, args):
    if event == "compile" and str(args[1]).endswith("a.py"):
        print("source observed")
    if event == "open" and str(args[0]).endswith(".rbc"):
        print("unexpected script cache read")
sys.addaudithook(audit)
""")
    watched = invoke(tmp_path, "--stats", script, startup=tmp_path)
    assert watched.returncode == 0, watched.stderr
    assert watched.stdout.splitlines() == [b"source observed", b"1400"]
    assert b"script_cache=" not in watched.stderr
