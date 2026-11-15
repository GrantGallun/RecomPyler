"""Shared warm per-clone test environment and the explicit slow tier (S76)."""
import ast
from functools import lru_cache
import os
from pathlib import Path
import re
import tempfile
import pytest

ROOT=Path(__file__).resolve().parents[1]
for variable,folder in (('RECOMPYLER_CACHE','rc'),('NUMBA_CACHE_DIR','numba')):
    os.environ.setdefault(variable,str(ROOT/'.cache'/folder))
    Path(os.environ[variable]).mkdir(parents=True,exist_ok=True)
local_temp=ROOT/'.cache'/'tmp';local_temp.mkdir(parents=True,exist_ok=True)
for variable in ('TEMP','TMP','TMPDIR'):
    current=Path(os.environ.get(variable,str(local_temp))).resolve()
    if not current.is_relative_to(ROOT):os.environ[variable]=str(local_temp)
tempfile.tempdir=None

SLOW_NAMES=re.compile(r'ahead_of_time|without_numba|disk_cache|new_process|fresh_process|fresh_child|(^|_)aot($|_)|ten_minute')
SLOW_FILES={'test_cli.py','test_dev_inspect.py','test_region_reuse.py','test_runner_startup.py','test_aot.py'}

def _name(node):
    if isinstance(node,ast.Name):return node.id
    if isinstance(node,ast.Attribute):return _name(node.value)+'.'+node.attr
    return ''

@lru_cache(maxsize=512)
def _functions(path,mtime):
    tree=ast.parse(Path(path).read_text(encoding='utf-8-sig'))
    calls={}
    for function in ast.walk(tree):
        if isinstance(function,(ast.FunctionDef,ast.AsyncFunctionDef)):
            calls.setdefault(function.name,set()).update(_name(n.func) for n in ast.walk(function) if isinstance(n,ast.Call))
    return calls


def is_slow_test(path,name,fixtures=()):
    path=Path(path)
    if path.name in SLOW_FILES or SLOW_NAMES.search(name):return True
    functions=_functions(str(path),path.stat().st_mtime_ns)
    pending=[name,*fixtures];seen=set()
    while pending:
        function=pending.pop()
        if function in seen:continue
        seen.add(function)
        for call in functions.get(function,()):
            if call.startswith('subprocess.') or call in ('os.system','os.popen'):
                return True
            if call.startswith(('compiler.','cc.')) and call.endswith(('.compile','.link_shared_object')):
                return True
            helper=call.rsplit('.',1)[-1]
            if helper in functions:pending.append(helper)
    return False


def pytest_collection_modifyitems(items):
    for item in items:
        name=getattr(item,'originalname',None) or item.name.split('[',1)[0]
        if is_slow_test(item.path,name,getattr(item,'fixturenames',())):
            item.add_marker(pytest.mark.slow)
