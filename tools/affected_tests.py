"""S76 affected tests and fast-tier helpers. No compiler imports or execution."""
import argparse
import ast
import os
from pathlib import Path
import re
import subprocess
import sys

SLOW_FILE = re.compile(r'(?:^test_cli$|^test_aot$|_aot$|^test_pycc_platform$|^test_region_reuse$)')
SLOW_NAME = re.compile(r'ahead_of_time|without_numba|disk_cache|new_process|fresh_process|subprocess|ten_minute|10_minute')
BUILD_CALLS = {'compile_ahead_of_time','compile_objects','link_shared','build_extensions','build_aot','export_native'}
PROCESS_CALLS = {'run','Popen','check_call','check_output','call'}

def imports(source):
    result=set()
    for node in ast.walk(ast.parse(source.removeprefix("\ufeff"))):
        if isinstance(node,ast.Import):
            result.update(alias.name for alias in node.names)
        elif isinstance(node,ast.ImportFrom) and node.module:
            if node.module!='recompyler':
                result.add(node.module)
            result.update(node.module+'.'+alias.name for alias in node.names)
            if node.module=='recompyler' and any(alias.name=='*' for alias in node.names):
                result.add('recompyler')
    return result

def affected_tests(root_or_changed,changed=None,*,root=None):
    # Both accepted per-run callers use this helper: (root, changed) and
    # (changed, root=...). Keep one implementation for their shared contract.
    if root is not None:
        if changed is not None:raise TypeError('changed paths supplied twice')
        changed=root_or_changed
    else:
        root=root_or_changed
    root=Path(root)
    tests={path.relative_to(root).as_posix():path for path in (root/'tests').glob('test_*.py')}
    dependencies={key:imports(path.read_text(encoding='utf-8-sig')) for key,path in tests.items()}
    changed={Path(path).as_posix().replace('\\','/') for path in changed}
    if changed.intersection({'tests/conftest.py','pyproject.toml','setup.py'}):
        return sorted(tests)
    modules=set()
    selected=changed.intersection(tests)
    for path in changed:
        if path.startswith('src/') and Path(path).suffix in ('.py','.c'):
            module=path[4:].rsplit('.',1)[0].replace('/','.')
            modules.add(module.removesuffix('.__init__'))
            if module.endswith('_native'):modules.add(module[:-7])
    for name,used in dependencies.items():
        if any(item==module or item.startswith(module+'.') for item in used for module in modules):
            selected.add(name)
    while True:
        before=len(selected)
        local={Path(path).stem for path in selected}
        for name,used in dependencies.items():
            if any(item.split('.')[0] in local or item.removeprefix('tests.').split('.')[0] in local for item in used):
                selected.add(name)
        if len(selected)==before:
            return sorted(selected)

def slow_test_names(source):
    """Follow local helper/fixture calls; never infer slowness from comments."""
    tree=ast.parse(source.removeprefix("\ufeff"))
    functions={node.name:node for node in ast.walk(tree) if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef))}
    aliases={'subprocess'}
    for node in ast.walk(tree):
        if isinstance(node,ast.Import):
            aliases.update(alias.asname or alias.name for alias in node.names if alias.name=='subprocess')
    slow=set();calls={}
    for name,node in functions.items():
        dependencies={arg.arg for arg in (*node.args.posonlyargs,*node.args.args,*node.args.kwonlyargs)}
        direct=bool(SLOW_NAME.search(name))
        for call in ast.walk(node):
            if not isinstance(call,ast.Call):
                continue
            target=call.func
            if isinstance(target,ast.Name):
                dependencies.add(target.id)
            elif isinstance(target,ast.Attribute):
                dependencies.add(target.attr)
                if target.attr in BUILD_CALLS:
                    direct=True
                if isinstance(target.value,ast.Name):
                    if target.value.id in aliases and target.attr in PROCESS_CALLS:
                        direct=True
                    if target.attr=='compile' and target.value.id.lower() in {'cc','compiler','toolchain','aot','builder'}:
                        direct=True
        calls[name]=dependencies
        if direct:
            slow.add(name)
    while True:
        old=len(slow)
        slow.update(name for name,used in calls.items() if used.intersection(slow))
        if len(slow)==old:
            break
    # unittest setup methods apply to every method in their class/module.
    if slow.intersection({'setUp','setUpClass','setup_module','setup_function'}):
        return {name for name in functions if name.startswith('test_')}
    return {name for name in slow if name.startswith('test_')}

def cache_environment(root,base=None,*,force=False):
    root=Path(root).resolve()
    env=dict(os.environ if base is None else base)
    for name,folder in [('RECOMPYLER_CACHE','rc'),('NUMBA_CACHE_DIR','numba')]:
        path=root/'.cache'/folder
        path.mkdir(parents=True,exist_ok=True)
        if force:
            env[name]=str(path)
        else:
            env.setdefault(name,str(path))
    return env

def changed_paths(root,base='HEAD'):
    commands=[['git','-c','safe.directory=*','diff','--name-only',base,'--','src','tests','tools','pyproject.toml','setup.py'],
              ['git','-c','safe.directory=*','ls-files','--others','--exclude-standard','--','src','tests','tools']]
    result=set()
    for command in commands:
        result.update(subprocess.check_output(command,cwd=root,text=True).splitlines())
    return sorted(result)

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths',nargs='*')
    parser.add_argument('--base',default='HEAD')
    parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument('--run',action='store_true')
    args=parser.parse_args(argv)
    selected=affected_tests(args.root,args.paths or changed_paths(args.root,args.base))
    if not args.run:
        print('\n'.join(selected))
        return 0
    if not selected:
        print('No affected test files.')
        return 0
    flags=0x4000|0x08000000 if os.name=='nt' else 0
    return subprocess.call([sys.executable,'-m','pytest','-q','-m','not slow',*selected],
                           cwd=args.root,env=cache_environment(args.root,force=True),creationflags=flags,
                           stdout=sys.stdout,stderr=sys.stderr)
if __name__=='__main__':
    raise SystemExit(main())

