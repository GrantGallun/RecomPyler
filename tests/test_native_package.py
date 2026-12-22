"""The native package executes the single public initializer compiled offline."""
import os
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]


def test_native_package_keeps_public_api_and_canonical_loader_alias_without_compiling(tmp_path):
    script=r"""
import sys
sys.path.insert(0,sys.argv[1])
blocked=('recompyler.libraries','recompyler.ir','recompyler.heap','recompyler.lift','recompyler._pycc','numpy','numba','llvmlite')
class Block:
    def find_spec(self,name,path=None,target=None):
        assert not any(name==n or name.startswith(n+'.') for n in blocked),name
sys.meta_path.insert(0,Block())
compiles=[]
def audit(event,args):
    if event=='compile':compiles.append(args[1])
sys.addaudithook(audit)
import recompyler
assert recompyler.__file__.endswith('.pyd'),recompyler.__file__
from recompyler import _rploader
assert _rploader is recompyler and sys.modules['recompyler._rploader'] is recompyler
assert recompyler.__all__==['__version__','optimize','enable','disable']
assert isinstance(recompyler.__version__,str) and recompyler.__version__
assert recompyler.__getattr__.__globals__ is vars(recompyler)
try:recompyler.__getattr__('unknown_public_attribute')
except AttributeError as error:assert str(error)=="module 'recompyler' has no attribute 'unknown_public_attribute'"
else:raise AssertionError('unknown attribute accepted')
assert _rploader.approved_modules(sys.argv[2])==()
assert compiles==[],compiles
assert not any(n==f or n.startswith(f+'.') for n in sys.modules for f in blocked)
print('native-package-public-api-exact')
"""
    result=subprocess.run([sys.executable,'-I','-S','-c',script,str(ROOT/'src'),str(tmp_path/'missing.rpi')],
        capture_output=True,text=True,timeout=20,creationflags=0x08004000 if os.name=='nt' else 0)
    assert result.returncode==0,result.stdout+result.stderr
    assert 'native-package-public-api-exact' in result.stdout


def test_native_package_embeds_incremental_initializer_and_restores_failed_aliases(tmp_path):
    import shutil
    import textwrap
    shutil.copy2(ROOT/'setup.py',tmp_path/'setup.py')
    package=tmp_path/'src/recompyler';package.mkdir(parents=True)
    for name in ('_rploader.c','native_package.c','native_artifact.h','native_fingerprint.h',
                 'native_arena.h','native_materialize.h','native_buffer_slots.h',
                 'native_index.h','native_filter.h'):
        shutil.copy2(ROOT/'src/recompyler'/name,package/name)
    initializer=package/'__init__.py'
    template="""from . import _rploader
import sys
if getattr(sys, '_native_package_fail', False):
    raise ValueError('literal initializer failure')
VALUE = {}
"""
    build=textwrap.dedent("""
        import runpy,setuptools
        from setuptools import Distribution,Extension
        captured={};setuptools.setup=lambda **kw:captured.update(kw)
        runpy.run_path('setup.py')
        extension=Extension('recompyler.__init__',['src/recompyler/native_package.c'],libraries=['bcrypt'])
        command=captured['cmdclass']['build_ext'](Distribution({'ext_modules':[extension],'package_dir':{'':'src'}}))
        command.build_temp='obj';command.build_lib='src';command.inplace=True
        command.ensure_finalized();command.run()
    """)
    read=r"""
import sys
sys.path.insert(0,'src')
def audit(event,args):assert event!='compile',args
sys.addaudithook(audit)
previous=object()
sys.modules['recompyler._rploader']=previous
sys._native_package_fail=True
try:import recompyler
except ValueError as error:assert str(error)=='literal initializer failure'
else:raise AssertionError('initializer error swallowed')
assert 'recompyler' not in sys.modules
assert sys.modules['recompyler._rploader'] is previous
sys._native_package_fail=False
import recompyler
assert recompyler._rploader is recompyler
assert sys.modules['recompyler._rploader'] is recompyler
assert recompyler.__file__.endswith('.pyd')
print(recompyler.VALUE,recompyler.build_stamp())
"""
    def python(script,*,isolated=False):
        env=dict(os.environ);env.pop('PYTHONPATH',None)
        command=[sys.executable,*(['-I','-S'] if isolated else []),'-c',script]
        result=subprocess.run(command,cwd=tmp_path,env=env,capture_output=True,text=True,timeout=45,
            creationflags=0x08004000 if os.name=='nt' else 0)
        assert result.returncode==0,result.stdout+result.stderr
        return result.stdout.strip().split()
    initializer.write_text(template.format(11),encoding='utf-8')
    python(build)
    first=python(read,isolated=True);assert first[0]=='11'
    initializer.write_text(template.format(22),encoding='utf-8')
    python(build)
    second=python(read,isolated=True);assert second[0]=='22'
    assert first[1]!=second[1],'embedded API changed without updating policy stamp'

    initializer.write_text(template.format(33),encoding='utf-8')
    native_source=package/'native_package.c'
    native_source.write_text('#error literal package rebuild failure\n'+native_source.read_text(),encoding='utf-8')
    optional_build=build.replace("libraries=['bcrypt'])","libraries=['bcrypt'],optional=True)")
    env=dict(os.environ);env.pop('PYTHONPATH',None)
    failed=subprocess.run([sys.executable,'-c',optional_build],cwd=tmp_path,env=env,
        capture_output=True,text=True,timeout=45,creationflags=0x08004000 if os.name=='nt' else 0)
    assert failed.returncode!=0,'optional rebuild reported success while an obsolete native initializer still shadows changed source'
