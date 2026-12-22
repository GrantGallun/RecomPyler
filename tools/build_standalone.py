"""Compile a closed, annotated scalar function to a Windows x64 console exe.

Usage: python tools/build_standalone.py examples/scalar_kernel.py -o kernel.exe
The build uses Python and LLVM. Only the static C driver and kernel are linked.
"""
import argparse
import ast
import builtins
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import CodeType, FunctionType

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS.parent / 'src'))
from recompyler import _stencil_compile as st
from recompyler._stencil_dependencies import runtime_dependencies


def plan(source, filename='<kernel>'):
    """Compile the definition without importing the file or running module code."""
    tree = ast.parse(source, filename)
    body = tree.body[1:] if ast.get_docstring(tree) is not None else tree.body
    if len(body) != 1 or not isinstance(body[0], ast.FunctionDef):
        raise ValueError('expected one function and no module execution')
    fn = body[0]
    a = fn.args
    if (fn.decorator_list or fn.type_params or a.defaults or a.vararg or a.kwarg
            or a.kwonlyargs or fn.name in ('range', 'abs')):
        raise ValueError('expected an undecorated function with fixed positional arguments')
    kinds = []
    for arg in a.posonlyargs + a.args:
        if not isinstance(arg.annotation, ast.Name) or arg.annotation.id not in ('int', 'float'):
            raise ValueError(f'{arg.arg} needs an int or float annotation')
        kinds.append(st.ST_ARG_I64 if arg.annotation.id == 'int' else st.ST_ARG_F64)
    if not 1 <= len(kinds) <= 16:
        raise ValueError('expected 1 to 16 arguments')
    if fn.returns and not ((isinstance(fn.returns, ast.Name)
                            and fn.returns.id in ('int', 'float', 'bool'))
                           or (isinstance(fn.returns, ast.Constant) and fn.returns.value is None)):
        raise ValueError('expected a scalar return annotation')
    module = compile(tree, filename, 'exec', dont_inherit=True, optimize=0)
    # CPython 3.14 also emits a code object for deferred annotations.
    code, = (c for c in module.co_consts if isinstance(c, CodeType) and c.co_name == fn.name)
    if any(isinstance(c, CodeType) for c in code.co_consts):
        raise ValueError('nested code requires a Python runtime')
    unknown = set(code.co_names) - {'range', 'abs'}
    if unknown:
        raise ValueError('requires Python bindings for ' + ', '.join(sorted(unknown)))
    func = FunctionType(code, {'__builtins__': builtins.__dict__})
    spec = st.compile_stencil(func, arg_kinds=tuple(kinds))
    if spec is None:
        raise ValueError('no closed scalar stencil for this bytecode')
    reasons = runtime_dependencies(spec)
    if reasons:
        raise ValueError('requires runtime support for ' + ', '.join(reasons))
    args, slots, ops, *_ = spec
    if (not 1 <= slots <= st.STENCIL_MAX_SLOTS or not 1 <= len(ops) <= st.STENCIL_MAX_INSTS
            or [(p, k) for p, k, _ in args] != list(enumerate(kinds))
            or any(not 0 <= s < slots for _, _, s in args)):
        raise ValueError('unsupported scalar frame layout')
    return spec


# Stitch the same LLVM templates that supply copy-and-patch. AOT can afford
# to optimize across every edge, including the loop backedge. Keep all exits
# to the driver, replacing only the two continuation calls with direct edges.
_CONT = re.compile(r'%(\w+) = musttail call ghccc i64 @__(next|branch)'
                   r'\(ptr %slots, ptr %brk\)\s+ret i64 %\1\b')


def kernel_ir(spec):
    if runtime_dependencies(spec):
        raise ValueError('cannot link a hosted stencil as a standalone kernel')
    if __package__:
        from . import gen_stencils as gen
    else:
        import gen_stencils as gen
    _, count, program, *_ = spec
    raw = gen._build_ir()
    templates = dict(re.findall(r'^define ghccc i64 @(ST_\w+)\(ptr %slots, ptr %brk\) \{\n(.*?)^\}',
                                raw, re.M | re.S))
    lines = [s for s in raw.splitlines() if s.startswith('target triple')
             or (s.startswith('declare ') and '@llvm.' in s)]
    lines += ['define i64 @recompyler_kernel(ptr %slots) {']
    for pc, (op, a, b, dst, imm, target) in enumerate(program):
        name = gen.STENCIL_NAMES[op]
        if getattr(st, name) != op or not 0 <= target < len(program):
            raise ValueError('incompatible stencil table or control flow')
        lines.append(f'pc{pc}:')
        if op == st.ST_POLL_BREAKER:
            lines.append(f'  br label %pc{pc + 1}')
            continue
        holes = {gen.OFF_A_MAGIC: a, gen.OFF_B_MAGIC: b, gen.OFF_DST_MAGIC: dst,
                 gen.OFF_C_MAGIC: imm & 0xffffffff, gen.OFF_MASK_MAGIC: imm >> 32,
                 gen.IMM64_MAGIC: imm}

        def patch(match):
            key = int(match[0])
            val = holes.get(key, key)
            if key in holes and key != gen.IMM64_MAGIC and (val % 8 or not 0 <= val < count * 8):
                raise ValueError('invalid scalar slot')
            return str(val)

        # Namespace local SSA names and labels before adding cross-block edges.
        block = re.sub(r'\b\d+\b', patch, templates[name])
        block = re.sub(r'%(?!slots\b|brk\b)(\w+)', rf'%s{pc}_\1', block)
        block = re.sub(r'^(\w+):', rf's{pc}_\1:', block, flags=re.M)
        block = _CONT.sub(lambda m: f'br label %pc{pc + 1 if m[2] == "next" else target}', block)
        if '%brk' in block or '@__' in block:
            raise ValueError(f'unresolved runtime dependency in {name}')
        lines.append(block)
    return '\n'.join(lines + ['}'])


def emit_object(spec):
    from llvmlite import binding as llvm
    llvm.initialize_native_target()
    llvm.initialize_native_asmprinter()
    target = llvm.Target.from_triple('x86_64-pc-windows-msvc')
    tm = target.create_target_machine(cpu='x86-64', opt=3, codemodel='small')
    mod = llvm.parse_assembly(kernel_ir(spec))
    mod.data_layout = str(tm.target_data)
    mod.verify()
    with llvm.create_pass_builder(tm, llvm.PipelineTuningOptions(speed_level=3)) as passes:
        passes.getModulePassManager().run(mod, passes)
    mod.verify()
    return tm.emit_object(mod)


def build(spec, output):
    if __package__:
        from .build_release import _find_vcvars
    else:
        from build_release import _find_vcvars
    vcvars = _find_vcvars()
    if not vcvars:
        raise ValueError('MSVC x64 build tools required')
    if output.exists():
        raise FileExistsError(output)
    args, count, *_ = spec
    indices = ','.join(str(s) for _, _, s in args)
    floating = ','.join(str(int(k == st.ST_ARG_F64)) for _, k, _ in args)
    with TemporaryDirectory() as tmp:
        directory = Path(tmp)
        (directory / 'kernel.obj').write_bytes(emit_object(spec))
        (directory / 'signature.h').write_text(
            f'#define SLOT_COUNT {max(count, 2)}\n#define ARG_COUNT {len(args)}\n'
            f'static const int indices[] = {{{indices}}};\n'
            f'static const int floating[] = {{{floating}}};\n', encoding='ascii')
        shutil.copyfile(TOOLS / 'standalone_main.c', directory / 'driver.c')
        (directory / 'build.cmd').write_text(
            f'@echo off\ncall "{vcvars}" >nul || exit /b 1\n'
            'cl.exe /nologo /O2 /MT driver.c kernel.obj /Fe:kernel.exe '
            '/link /subsystem:console || exit /b 1\ndumpbin.exe /nologo /dependents kernel.exe\n',
            encoding='ascii')
        result = subprocess.run(['cmd.exe', '/d', '/c', 'build.cmd'], cwd=directory,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if result.returncode:
            raise ValueError(result.stdout)
        dlls = re.findall(r'^\s*([^\s]+\.dll)\s*$', result.stdout, re.I | re.M)
        if {d.lower() for d in dlls} != {'kernel32.dll'}:
            raise ValueError(f'unexpected executable dependencies: {dlls}')
        with output.open('xb') as dest:
            dest.write((directory / 'kernel.exe').read_bytes())
        return dlls


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true')
    mode.add_argument('-o', '--output', type=Path)
    args = parser.parse_args()
    try:
        spec = plan(args.source.read_bytes(), str(args.source))
        print(f'scalar-only, {len(spec[2])} instructions, {spec[1]} slots')
        if args.output:
            dlls = build(spec, args.output)
            print(f'{args.output} ({args.output.stat().st_size} bytes), imports {", ".join(dlls)}')
    except (SyntaxError, OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
