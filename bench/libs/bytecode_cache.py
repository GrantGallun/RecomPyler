"""Symmetric, clone-local bytecode preparation outside measured processes.

The package is precompiled to checked-hash pycs. Fixture preparation primes the
same dependencies for stock and RecomPyler, including unimported modules in
loaded packages; no workload body runs here. The prefix confines every generated
pyc to this clone, including stdlib/dependencies.
"""
import compileall
import importlib
import json
import os
from pathlib import Path
import py_compile
import subprocess
import sys
from .runner import ROOT


def _validate_prefix():
    prefix=Path(sys.pycache_prefix or '').resolve()
    allowed=(ROOT/'.cache').resolve()
    if not sys.pycache_prefix or not prefix.is_relative_to(allowed):
        raise ValueError('clone-local bytecode prefix required')
    if sys.dont_write_bytecode:raise ValueError('bytecode writes must be enabled')


def precompile():
    _validate_prefix()
    prefix=Path(sys.pycache_prefix).resolve()
    count=0
    for folder in ('src','bench','tools'):
        directory=ROOT/folder
        if not directory.exists():continue
        count+=sum(1 for _ in directory.rglob('*.py'))
        if not compileall.compile_dir(directory,quiet=2,workers=1,invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH):
            raise ValueError('runtime precompile failed')
    return dict(label='pyc-fixed',inherited_disable_unset='PYTHONDONTWRITEBYTECODE' not in os.environ,
        invalidation='checked-hash',prefix=str(prefix),files=count,python=sys.version,executable=sys.executable)


def precompile_dependencies(modules):
    """Prime lazy sources offline without executing them or writing to origins."""
    _validate_prefix()
    roots={Path(folder).resolve() for module in tuple(modules.values())
           for folder in getattr(module,'__path__',())}
    selected=[];report=[]
    covered=[(ROOT/folder).resolve() for folder in ('src','bench','tools')]
    for directory in sorted(roots,key=lambda p:(len(p.parts),str(p))):
        if not directory.is_dir() or any(directory.is_relative_to(folder) for folder in covered):continue
        if any(directory.is_relative_to(parent) for parent in selected):continue
        selected.append(directory)
        if not compileall.compile_dir(directory,quiet=2,workers=1,invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH):
            raise ValueError('dependency precompile failed: '+str(directory))
        report.append(dict(directory=str(directory),files=sum(1 for _ in directory.rglob('*.py'))))
    return report


def prepare(executable,*,split,names,component_compiler=None):
    from .shared_harness import environment
    command=[str(executable),'-m','bench.libs.bytecode_cache','--split',split,'--only',*names]
    if component_compiler is not None:
        if split!='components' or component_compiler not in ('t1','llvm'):raise ValueError('explicit component compiler required')
        command += ['--component-compiler',component_compiler]
    result=subprocess.run(command,cwd=ROOT,env=environment('cpython_off'),capture_output=True,text=True,timeout=300,
        creationflags=0x08004000 if os.name=='nt' else 0)
    if result.returncode:raise ValueError('bytecode preparation failed: '+result.stderr[-2000:])
    report=json.loads(result.stdout.splitlines()[-1])
    if report['label']!='pyc-fixed' or not report['inherited_disable_unset']:raise ValueError('bytecode policy not applied')
    return report


def main():
    import argparse
    from .programs import manifest,SPLITS
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--split',choices=SPLITS,default='train');parser.add_argument('--only',nargs='+',required=True)
    parser.add_argument('--component-compiler',choices=('t1','llvm'))
    args=parser.parse_args()
    if args.component_compiler is not None and args.split!='components':parser.error('component compiler requires components group')
    os.environ.pop('RECOMPYLER_BENCH_LOAD_ONLY',None);report=precompile();cases=manifest(args.split);prepared={}
    if args.component_compiler is not None:
        # Import only the selected compiler OFFLINE; never compile/install a target.
        module='recompyler.copy_patch_tier' if args.component_compiler=='t1' else 'recompyler.ir.compiler'
        importlib.import_module(module)
        report.update(component_compiler=args.component_compiler,compiler_dependency_preparation='ok')
    # Imports are allowed to populate this same prefix on both sides. Local
    # external fixtures explicitly suppress writes to their read-only origins.
    for name in args.only:
        try:
            cases[name].prepare()
            for module in cases[name].bytecode_imports:importlib.import_module(module)
            prepared[name]='ok'
        except ModuleNotFoundError as error:prepared[name]=str(error)
    report['dependency_preparation']=prepared
    report['dependency_bytecode_preparation']=precompile_dependencies(sys.modules)
    print(json.dumps(report))


if __name__=='__main__':main()
