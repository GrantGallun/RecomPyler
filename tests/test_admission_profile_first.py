"""Offline candidate preparation follows actual live calls, before codegen cost."""
import importlib.util
import sys
from types import SimpleNamespace
import pytest


@pytest.fixture
def program(tmp_path,monkeypatch):
    path=tmp_path/'profile_source.py'
    path.write_text('def cold(value): return value\ndef hot(value): return value\ndef make_run():\n    step=0\n    def run():\n        nonlocal step\n        result=hot(17)+hot(17)+hot(17)+hot(17)\n        step+=1\n        if CHANGE and step==65: hot.__code__=cold.__code__\n        return result\n    return run\nCHANGE=False\n')
    name='_admission_profile_source'
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec);monkeypatch.setitem(sys.modules,name,module);spec.loader.exec_module(module)
    case=SimpleNamespace(package=name,prepare=module.make_run,repeats=64)
    from bench.libs import admit
    from recompyler.ir import frameless
    monkeypatch.setattr(admit,'manifest',lambda split:{'fixture':case})
    seen=[]
    def prepare(function):seen.append(function.__name__);return None
    monkeypatch.setattr(frameless,'prepare_frameless',prepare)
    return admit,module,seen,tmp_path/'cache'


def test_cold_definitions_are_not_prepared_before_hot_functions(program):
    admit,module,seen,cache=program
    row=admit.prepare_program('fixture','libraries',cache)
    assert 'hot' in seen
    assert 'cold' not in seen and 'make_run' not in seen
    assert row['profile']['runs']==64
    assert any(item['qualname']=='hot' and item['calls']==256 for item in row['profile']['functions'])
    assert row['status']=='no-portable-candidates'


def test_changed_code_after_profiling_does_not_reuse_the_old_hotness(program):
    admit,module,seen,cache=program
    module.CHANGE=True
    row=admit.prepare_program('fixture','libraries',cache)
    assert 'hot' not in seen and 'cold' not in seen
    assert row['status']=='no-portable-candidates'
