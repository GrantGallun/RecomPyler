"""Select changed tests and direct importers. Use --run for the warm fast tier."""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]


def affected_tests(changed,*,root=ROOT):
    root=Path(root)
    changed=[Path(name).as_posix() for name in changed]
    all_tests=sorted(p.relative_to(root).as_posix() for p in (root/'tests').rglob('test_*.py'))
    if any(name in ('pyproject.toml','pytest.ini','setup.cfg','tests/conftest.py') for name in changed):
        return all_tests
    selected={name for name in changed if name.startswith('tests/') and name.endswith('.py') and (root/name).is_file()}
    modules=set()
    for name in changed:
        path=Path(name)
        if name.startswith('src/recompyler/') and path.suffix in ('.py','.c','.h'):
            modules.add(path.stem)
            if path.stem.endswith('_native'):modules.add(path.stem[:-7])
    if modules:
        expression=r'\b(?:'+'|'.join(re.escape(x) for x in sorted(modules))+r')\b'
        if shutil.which('rg'):
            result=subprocess.run(['rg','-l','--glob','test_*.py','-e',expression,'tests'],cwd=root,capture_output=True,text=True)
            if result.returncode not in (0,1):raise RuntimeError(result.stderr)
            selected.update(Path(line).as_posix() for line in result.stdout.splitlines())
        else:
            pattern=re.compile(expression)
            selected.update(name for name in all_tests if pattern.search((root/name).read_text(encoding='utf-8-sig')))
    return sorted(selected)


def changed_files(base='HEAD',*,root=ROOT):
    result=subprocess.run(['git','-c','safe.directory=*','diff','--name-only','-z',base],cwd=root,capture_output=True,check=True)
    extra=subprocess.run(['git','-c','safe.directory=*','ls-files','--others','--exclude-standard','-z','--','src/recompyler','tests'],cwd=root,capture_output=True,check=True)
    return sorted(set(x.decode('utf-8','surrogateescape') for x in (result.stdout+extra.stdout).split(b'\0') if x))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths',nargs='*')
    parser.add_argument('--base',default='HEAD')
    parser.add_argument('--run',action='store_true')
    parser.add_argument('--include-slow',action='store_true')
    options=parser.parse_args()
    tests=affected_tests(options.paths or changed_files(options.base))
    if not tests:print('No affected test files.');return 0
    if not options.run:
        print('\n'.join(tests));return 0
    import psutil
    psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    env=os.environ.copy();env['PYTHONPATH']=str(ROOT/'src')
    env['RECOMPYLER_CACHE']=str(ROOT/'.cache/rc');env['NUMBA_CACHE_DIR']=str(ROOT/'.cache/numba')
    command=[sys.executable,'-m','pytest',*tests,'-q','--tb=short']
    if not options.include_slow:command+=['-m','not slow']
    return subprocess.call(command,cwd=ROOT,env=env)

if __name__=='__main__':raise SystemExit(main())
