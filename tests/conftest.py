"""S76 persistent local caches and integration-only slow tier."""
import importlib.util
import os
from pathlib import Path
import pytest

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('_recompyler_test_workflow',ROOT/'tools/affected_tests.py')
workflow=importlib.util.module_from_spec(spec)
spec.loader.exec_module(workflow)
for name,value in workflow.cache_environment(ROOT).items():
    if name in ('RECOMPYLER_CACHE','NUMBA_CACHE_DIR'):
        os.environ.setdefault(name,value)

def pytest_collection_modifyitems(items):
    by_path={}
    for item in items:
        path=Path(str(item.path))
        if path not in by_path:
            by_path[path]=workflow.slow_test_names(path.read_text(encoding='utf-8-sig'))
        name=getattr(item,'originalname',None) or item.name.split('[',1)[0]
        if workflow.SLOW_FILE.search(path.stem) or name in by_path[path]:
            item.add_marker(pytest.mark.slow)

