"""Native guard equivalence tests require an audit-free interpreter."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import pytest


@pytest.mark.parametrize('guard_file',['test_native_guards.py','test_native_guard_shapes.py','test_ir_frameless_entry.py','test_flat_members.py'])
def test_full_gate_runs_audit_sensitive_guards_in_a_fresh_process(tmp_path,monkeypatch,guard_file):
    source=Path.cwd()/'tools/full_suite.py'
    monkeypatch.syspath_prepend(str(source.parent))
    spec=importlib.util.spec_from_file_location('isolated_fast_gate',source)
    gate=importlib.util.module_from_spec(spec);spec.loader.exec_module(gate)
    root=tmp_path/'checkout';(root/'tests').mkdir(parents=True)
    for name in (guard_file,'test_cpu_scoreboard.py'):
        (root/'tests'/name).write_text('')
    monkeypatch.setattr(gate,'__file__',str(root/'tools/full_suite.py'))
    launches=[]
    def launch(command,**options):
        launches.append(tuple(Path(arg).name for arg in command if arg.endswith('.py')))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(gate.subprocess,'run',launch)
    assert gate.main(['isolation','--chunks','1','--workers','1'])==0
    assert sorted(name for group in launches for name in group)==sorted(['test_cpu_scoreboard.py',guard_file])
    assert all(group==(guard_file,) for group in launches if guard_file in group)
