from pathlib import Path
import runpy
import pytest

from test_native_opcode_worker import worker

ROOT = Path(__file__).resolve().parents[1]
plan = runpy.run_path(str(ROOT / "tools/_native_run.py"))["plan"]


def example(name):
    return (ROOT / "tools/kernel_lab/opcode_examples" / (name + ".py")).read_text()


@pytest.mark.parametrize("name", ["load_super_attr", "load_special", "delete_attr"])
def test_protocols(name):
    assert plan(example(name))


@pytest.mark.parametrize("name,old,new", [
    ("load_super_attr", "super()", "other()"),
    ("load_super_attr", "parts.append(i)", "alias = parts"),
    ("load_super_attr", "return super()", "print(self)\n        return super()"),
    ("load_super_attr", "Parts(list)", "Parts(Custom)"),
    ("load_special", "pass", "return True"),
    ("load_special", "pass", "print('exit')"),
    ("load_special", "self.value = value", "self.value = side_effect()"),
    ("load_special", "return self.value", "return self.value * 2"),
    ("load_special", "Borrowed(i)", "Borrowed(i, i)"),
])
def test_unknown_protocol(name, old, new):
    try:
        assert not plan(example(name).replace(old, new))
    except ValueError:
        pass


@pytest.mark.parametrize("post", ["total += opt.defaults", "opt.destroy()",
                                  "opt.defaults = i\n        total += opt.defaults"])
def test_deletion_visibility(worker, tmp_path, post):
    import subprocess
    import sys
    engine, env = worker
    source = example("delete_attr").replace("opt.destroy()", "alias = opt\n        alias.destroy()\n        " + post)
    path = tmp_path / "input.py"
    path.write_text(source.replace("65000", "5"))
    stock = subprocess.run([sys.executable, "-I", "-B", path], capture_output=True, env=env)
    for _ in range(3):
        r = engine.run(path, [], timeout=30)
        assert r.returncode == stock.returncode and r.stdout == stock.stdout
        if stock.returncode:
            assert r.stderr.splitlines()[-1] == stock.stderr.splitlines()[-1]
    assert r.route == ("child" if stock.returncode else "reused")
