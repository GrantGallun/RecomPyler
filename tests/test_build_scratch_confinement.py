"""Build and test scratch stays in the selected clone."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import pytest

ROOT=Path.cwd()
spec=importlib.util.spec_from_file_location('scratch_cycle',ROOT/'tools/affected_tests.py')
cycle=importlib.util.module_from_spec(spec);spec.loader.exec_module(cycle)


@pytest.mark.parametrize('force',[False,True])
@pytest.mark.parametrize('inherited',['missing','foreign'])
def test_cache_environment_confines_real_child_scratch(tmp_path,force,inherited):
    root=tmp_path/'clone';root.mkdir()
    base=dict(os.environ)
    for name in ('TEMP','TMP','TMPDIR'):
        if inherited=='foreign':base[name]=str(tmp_path/'foreign')
        else:base.pop(name,None)
    env=cycle.cache_environment(root,base,force=force)
    local=(root/'.cache/tmp').resolve()
    assert all(env.get(name)==str(local) for name in ('TEMP','TMP','TMPDIR'))
    assert local.is_dir()
    code='import tempfile; from pathlib import Path\nwith tempfile.TemporaryDirectory() as p: print(str(Path(p).resolve()))'
    result=subprocess.run([sys.executable,'-c',code],cwd=root,env=env,capture_output=True,text=True,
        creationflags=0x08004000 if os.name=='nt' else 0,timeout=15)
    assert result.returncode==0,result.stderr
    created=Path(result.stdout.strip())
    assert created.parent==local and not created.exists()
