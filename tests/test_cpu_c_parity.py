"""Optional local C fixtures; no build, download, or write to the C tree."""
import subprocess
import pytest
from bench.libs.cpu_c_fixtures import PORTS,REPETITIONS,c_root,prepare
from bench.libs.cpu_scoreboard import parse_checks,checks_digest
from bench.libs.workloads import output_digest


@pytest.mark.parametrize('name',PORTS)
def test_existing_C_port_matches_python_driver_bit_for_bit(name,tmp_path,monkeypatch):
    executable=c_root()/(PORTS[name]+'.exe')
    if not executable.is_file():pytest.skip('existing local C binary unavailable')
    monkeypatch.setitem(REPETITIONS,name,1)
    expected=output_digest(prepare(name)())
    result=subprocess.run([str(executable),'1'],cwd=tmp_path,capture_output=True,text=True,timeout=30,
        creationflags=0x08004000 if __import__('os').name=='nt' else 0)
    assert result.returncode==0,result.stderr
    assert checks_digest(parse_checks(result.stdout))==expected

@pytest.mark.parametrize('name',PORTS)
def test_existing_driver_repeated_calls_restore_identical_state(name,monkeypatch):
    from bench.libs.cpu_c_fixtures import REPETITIONS,prepare
    from bench.libs.workloads import output_digest
    monkeypatch.setitem(REPETITIONS,name,1)
    work=prepare(name)
    assert output_digest(work())==output_digest(work())

@pytest.mark.parametrize('name',PORTS)
def test_existing_C_port_matches_local_warmed_pypy(name,tmp_path):
    import json,sys
    from bench.libs.cpu_programs import data_root
    from bench.libs.shared_harness import ROOT,environment
    executable=data_root()/'recompyler-codex-20261111/pypy-compare/pypy-dist/pypy3.11-v8.0.1-win64/pypy3.exe'
    if not executable.is_file():pytest.skip('existing local PyPy unavailable')
    code=('import json;from bench.libs.cpu_c_fixtures import REPETITIONS,prepare;'
          'from bench.libs.pypy_warm_worker import sample;'
          f'REPETITIONS[{name!r}]=1;result=sample(prepare({name!r}),repeats=1,warmup_seconds=0);'
          'print(json.dumps({key:result[key] for key in ("status","digest","warmup_calls")}))')
    process=subprocess.run([str(executable),'-c',code],cwd=ROOT,env=environment('pypy'),capture_output=True,text=True,timeout=30,
        creationflags=0x08004000 if __import__('os').name=='nt' else 0)
    assert process.returncode==0,process.stderr
    result=json.loads(process.stdout.splitlines()[-1]);assert result['status']=='ok' and result['warmup_calls']>=3
    native=subprocess.run([str(c_root()/(PORTS[name]+'.exe')),'1'],cwd=tmp_path,capture_output=True,text=True,timeout=30,
        creationflags=0x08004000 if __import__('os').name=='nt' else 0)
    assert native.returncode==0,native.stderr
    assert result['digest']==checks_digest(parse_checks(native.stdout))
