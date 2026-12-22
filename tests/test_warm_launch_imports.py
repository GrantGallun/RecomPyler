"""The first run needs discovery, a validated native-only pack does not."""
from test_typed_run_cli import invoke, pytestmark, wait_for_publication


def test_warm_native_pack_skips_discovery_until_dependency_changes(tmp_path, monkeypatch):
    monkeypatch.setenv("RECOMPYLER_ARRAY_LOOPS", "0")
    dependency = tmp_path / "adjustment.py"
    dependency.write_text("def add(x, y):\n    return x + y\n")
    script = tmp_path / "app.py"
    script.write_text(
        "import sys\n"
        "from adjustment import add\n"
        "print(sum(map(add, range(800), range(800))))\n"
        "print('recompyler._native_discovery' in sys.modules)\n"
        "print('recompyler._run_training' in sys.modules)\n"
    )
    cold = invoke(tmp_path, script)
    assert cold.returncode == 0, cold.stderr
    assert cold.stdout.splitlines() == [b"639200", b"True", b"True"]
    published = wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", script)
    assert warm.returncode == 0, warm.stderr
    assert b"mode=warm-cache modules=[adjustment] hits=800 " in warm.stderr
    assert warm.stdout.splitlines() == [b"639200", b"False", b"False"]

    dependency.write_text("def add(x, y):\n    return x + y + 1\n")
    changed = invoke(tmp_path, script)
    assert changed.returncode == 0, changed.stderr
    assert changed.stdout.splitlines() == [b"640000", b"True", b"True"]
    wait_for_publication(tmp_path, published)
