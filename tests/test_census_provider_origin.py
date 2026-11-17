"""Census origin checks keep same-checkout native initializers in scope."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import pytest

ROOT=Path(__file__).resolve().parents[1]

def origin_tool():
 spec=importlib.util.spec_from_file_location('origin_census_tool',ROOT/'tools/self_census.py')
 module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
 return module

@pytest.mark.parametrize('case,expected',[
 ('source',True),('native-package',True),('foreign-source',False),
 ('foreign-native',False),('different-extension',False),('native-module',False),
 ('wrong-loader',False),('foreign-loader',False),('missing',False)])
def test_provider_origin_only_accepts_exact_source_or_local_native_initializer(tmp_path,case,expected):
 source=tmp_path/'src'/'recompyler'/'__init__.py'
 suffix=importlib.machinery.EXTENSION_SUFFIXES[0]
 origin=source.with_name('__init__'+suffix)
 loader=importlib.machinery.ExtensionFileLoader('recompyler',str(origin))
 if case=='source':origin=source;loader=None
 elif case=='foreign-source':origin=tmp_path/'foreign'/'__init__.py'
 elif case=='foreign-native':origin=tmp_path/'foreign'/origin.name;loader=importlib.machinery.ExtensionFileLoader('recompyler',str(origin))
 elif case=='different-extension':origin=source.with_name('_rploader'+suffix);loader=importlib.machinery.ExtensionFileLoader('recompyler',str(origin))
 elif case=='native-module':source=source.with_name('module.py');origin=source.with_name('module'+suffix);loader=importlib.machinery.ExtensionFileLoader('recompyler.module',str(origin))
 elif case=='wrong-loader':loader=None
 elif case=='foreign-loader':loader=importlib.machinery.ExtensionFileLoader('recompyler',str(tmp_path/'foreign'/origin.name))
 elif case=='missing':origin=None
 module=SimpleNamespace(__file__=str(origin) if origin else None,__loader__=loader)
 assert origin_tool().module_matches_source(module,source) is expected

def test_native_initializer_is_in_actual_selfhost_population(tmp_path):
 import recompyler
 if not isinstance(recompyler.__loader__,importlib.machinery.ExtensionFileLoader):
  pytest.skip('native package initializer not built')
 report=tmp_path/'native-initializer.json'
 result=subprocess.run([sys.executable,str(ROOT/'tools/ir_self_host.py'),'--label','s118-native-initializer','--report',str(report),'--match','recompyler:_StartupSession.selected:','--prepare-only','--timeout','60','tests/test_ir_core.py'],cwd=ROOT,env=dict(os.environ,PYTHONPATH=str(ROOT/'src'),PYTHON_JIT='1'),capture_output=True,text=True,timeout=90,creationflags=0x08004000 if os.name=='nt' else 0)
 details=json.loads(report.read_text()) if report.exists() else {}
 assert result.returncode==0,(result.stdout,result.stderr,details)
 assert not [row for row in details['import_errors'] if row['module']=='recompyler'],details['import_errors']
 assert details['ir_prepared']==1,details
