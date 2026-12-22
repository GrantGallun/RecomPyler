"""Compile a closed module of annotated numeric functions to a Windows x64 exe.

Usage: python tools/build_standalone.py examples/scalar_kernel.py -o kernel.exe
The entry defaults to main or the only definition. The build uses Python and
LLVM. Only the static C driver and reachable native functions are linked.
Pass list[int] and list[float] arguments as paths to headerless little-endian
signed int64 and float64 files respectively. Writes affect private copies.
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
from recompyler._stencil_dependencies import ARRAY_KINDS, INITIALIZERS, runtime_dependencies


_TYPES = {'int': st.T_I64, 'float': st.T_F64, 'bool': st.T_BOOL}
_ARRAY_TYPES = {'int': st.T_I64_ARR_RW, 'float': st.T_F64_ARR_RW}
_ARG_KINDS = {st.T_I64: st.ST_ARG_I64, st.T_F64: st.ST_ARG_F64,
              st.T_I64_ARR_RW: st.ST_ARG_I64_SEQ_RW, st.T_F64_ARR_RW: st.ST_ARG_F64_SEQ_RW}
_RETURNS = {st.ST_RET_I64: st.T_I64, st.ST_RET_F64: st.T_F64,
            st.ST_RET_BOOL: st.T_BOOL, st.ST_RET_NONE: st.T_NONE}


def _signature(fn):
    a = fn.args
    if (fn.decorator_list or fn.type_params or a.defaults or a.vararg or a.kwarg
            or a.kwonlyargs or fn.name in ('range', 'abs', 'len', 'list', 'int', 'float', 'bool')):
        raise ValueError('expected an undecorated function with fixed positional arguments')
    kinds = []
    for arg in a.posonlyargs + a.args:
        ann = arg.annotation
        if isinstance(ann, ast.Name) and ann.id in ('int', 'float'):
            kinds.append(_TYPES[ann.id])
        elif (isinstance(ann, ast.Subscript) and isinstance(ann.value, ast.Name)
              and ann.value.id == 'list' and isinstance(ann.slice, ast.Name)
              and ann.slice.id in _ARRAY_TYPES):
            kinds.append(_ARRAY_TYPES[ann.slice.id])
        else:
            raise ValueError(f'{arg.arg} needs an int, float, list[int] or list[float] annotation')
    if not 1 <= len(kinds) <= 16:
        raise ValueError('expected 1 to 16 arguments')
    if fn.returns and not ((isinstance(fn.returns, ast.Name)
                            and fn.returns.id in ('int', 'float', 'bool'))
                           or (isinstance(fn.returns, ast.Constant) and fn.returns.value is None)):
        raise ValueError('expected a scalar return annotation')
    result = None
    if fn.returns:
        result = _TYPES[fn.returns.id] if isinstance(fn.returns, ast.Name) else st.T_NONE
    return (tuple(p.arg for p in a.posonlyargs + a.args), len(a.posonlyargs), tuple(kinds), result)


def _compile(code, signatures):
    if any(isinstance(c, CodeType) for c in code.co_consts):
        raise ValueError('nested code requires a Python runtime')
    unknown = set(code.co_names) - {'range', 'abs', 'len', 'list', 'append'} - signatures.keys()
    if unknown:
        raise ValueError('requires Python bindings for ' + ', '.join(sorted(unknown)))
    func = FunctionType(code, {'__builtins__': builtins.__dict__})
    _, _, types, expected = signatures[code.co_name]
    kinds = tuple(_ARG_KINDS[t] for t in types)
    spec = st.compile_linkable_stencil(func, kinds, signatures)
    if spec is None:
        raise ValueError('no closed numeric stencil for this bytecode')
    reasons = runtime_dependencies(spec, linked=signatures)
    if reasons:
        raise ValueError('requires runtime support for ' + ', '.join(reasons))
    args, slots, ops, *_ = spec
    if (not 1 <= slots <= st.STENCIL_MAX_SLOTS or not 1 <= len(ops) <= st.STENCIL_MAX_INSTS
            or [(p, k) for p, k, _ in args] != list(enumerate(kinds))
            or any(not 0 <= s < slots for _, _, s in args)):
        raise ValueError('unsupported numeric frame layout')
    # Never trust a declared result at a native call boundary. Check every
    # emitted return, including early exits returning an argument unchanged.
    results = {types[imm] if op == st.ST_RET_ARG else _RETURNS[op]
               for op, _, _, _, imm, _ in ops if op in _RETURNS or op == st.ST_RET_ARG}
    if expected is not None and results != {expected}:
        raise ValueError('return paths disagree with the declared type')
    if expected is None and len(results) == 1:
        signatures[code.co_name] = (*signatures[code.co_name][:3], results.pop())
    return spec


def plan_module(source, filename='<kernel>', entry=None):
    """Compile reachable definitions without importing or executing the file."""
    tree = ast.parse(source, filename)
    body = tree.body[1:] if ast.get_docstring(tree) is not None else tree.body
    if not body or any(not isinstance(fn, ast.FunctionDef) for fn in body):
        raise ValueError('expected only function definitions and no module execution')
    signatures = {fn.name: _signature(fn) for fn in body}
    if len(signatures) != len(body):
        raise ValueError('duplicate function name')
    if entry is None:
        entry = body[0].name if len(body) == 1 else 'main'
    if entry not in signatures:
        raise ValueError(f'no function {entry!r}, choose --entry from {", ".join(signatures)}')
    module = compile(tree, filename, 'exec', dont_inherit=True, optimize=0)
    codes = {c.co_name: c for c in module.co_consts if isinstance(c, CodeType)}
    linked = {}

    def visit(name):
        if name in linked:
            return
        # Reserve the symbol before following backedges. A recursive call
        # needs an explicit return type until its callee has been lowered.
        linked[name] = None
        code = codes[name]
        for callee in code.co_names:
            if callee in signatures:
                if callee in linked and linked[callee] is None and signatures[callee][-1] is None:
                    raise ValueError(f'{callee}: recursive call needs a return annotation')
                visit(callee)
        try:
            linked[name] = _compile(code, signatures)
        except ValueError as error:
            raise ValueError(f'{name}: {error}') from error

    visit(entry)
    for spec in linked.values():
        for op, _, _, _, imm, _ in spec[2]:
            if op == st.ST_DIRECT_CALL:
                # Prove that every array passed through a call retains its
                # original element type, pointer and length.
                _call_slots(spec, linked[imm[0]], imm[1])
    return linked


def _call_slots(caller, callee, sources):
    arrays = {s: k for _, k, s in caller[0] if k in ARRAY_KINDS}
    arrays.update(caller[5][3])
    slots = []
    for src, (_, kind, dest) in zip(sources, callee[0], strict=True):
        width = 2 if kind in ARRAY_KINDS else 1
        if (src in arrays or width == 2) and arrays.get(src) != kind:
            raise ValueError('unproven array argument at call')
        if not (0 <= src <= caller[1] - width and 0 <= dest <= callee[1] - width):
            raise ValueError('invalid call frame')
        slots.extend((src + j, dest + j) for j in range(width))
    return slots


def plan(source, filename='<kernel>'):
    """Return the original single-function spec for callers without a linker."""
    linked = plan_module(source, filename)
    spec = next(iter(linked.values()))
    if runtime_dependencies(spec):
        raise ValueError('direct calls require plan_module')
    return spec


# Stitch the same LLVM templates that supply copy-and-patch. AOT can afford
# to optimize across every edge, including the loop backedge. Keep all exits
# to the driver, replacing only the two continuation calls with direct edges.
_CONT = re.compile(r'%(\w+) = musttail call ghccc i64 @__(next|branch)'
                   r'\(ptr %slots, ptr %brk\)\s+ret i64 %\1\b')


def _module(program):
    return program if isinstance(program, dict) else {'main': program}


def _copy_inputs(prefix, source, destination, slots):
    for i, (src, dest) in enumerate(slots):
        var = f'%{prefix}_{i}'
        yield f'  {var}_src = getelementptr i64, ptr {source}, i64 {src}'
        yield f'  {var}_v = load i64, ptr {var}_src, align 8'
        yield f'  {var}_arg = getelementptr i64, ptr {destination}, i64 {dest}'
        yield f'  store i64 {var}_v, ptr {var}_arg, align 8'


def _project_parameter(spec):
    """Summarize a leaf that uses one array solely as array[index_arg]."""
    from recompyler._stencil_graph import reads
    args, count, rows, flags, pc, extra = spec
    arrays = [(i, k, slot) for i, k, slot in args if k in ARRAY_KINDS]
    if len(arrays) != 1 or extra[3]:
        return
    pos, kind, slot = arrays[0]
    base = slot * 8
    descriptor = {base, base + 8}
    index = None
    modified = set()
    scalar = []
    for row in rows:
        op, a, b, dst, imm, _ = row
        if op == st.ST_ARR_LOAD:
            if a != base or b in modified or (index is not None and b != index):
                return
            index = b
            scalar.append((st.ST_MOV, base, 0, dst, 0, 0))
        else:
            if op in _RETURNS or op == st.ST_RET_ARG:
                if a in descriptor:
                    return
                scalar.append(row)
                continue
            operands = () if op in (st.ST_CONST_I64, st.ST_CONST_F64) else reads(row)
            if operands is None or not descriptor.isdisjoint(operands):
                return
            scalar.append(row)
        modified.add(dst)
    index_arg = next((i for i, k, s in args if k == st.ST_ARG_I64 and s * 8 == index), None)
    if index_arg is None:
        return
    args = list(args)
    scalar_kind = (st.ST_ARG_I64 if kind in (st.ST_ARG_I64_SEQ_RO, st.ST_ARG_I64_SEQ_RW)
                   else st.ST_ARG_F64)
    args[pos] = pos, scalar_kind, slot
    return pos, index_arg, (tuple(args), count, tuple(scalar), flags, pc, extra)


def _specialize_calls(linked):
    """Pass a just-stored value to a separate scalar copy of a direct callee.

    The original checked store dominates the call. It cannot have an
    intervening write, observer, negative-index normalization or failed check.
    Keep the original function for every other call site.
    """
    summaries = {name: _project_parameter(spec) for name, spec in linked.items()}
    result = linked.copy()
    for caller, spec in linked.items():
        rows = list(spec[2])
        targets = {r[5] for r in rows}
        for pc, (op, a, b, dst, imm, target) in enumerate(rows):
            if op != st.ST_DIRECT_CALL or pc in targets or not pc:
                continue
            name, sources = imm
            summary = summaries.get(name)
            if summary is None:
                continue
            pos, index_arg, variant = summary
            prev, base, index, value, *_ = rows[pc - 1]
            if (prev != st.ST_ARR_STORE or base != 8 * sources[pos]
                    or index != 8 * sources[index_arg]):
                continue
            _call_slots(spec, linked[name], sources)
            replacement = list(sources)
            replacement[pos] = value // 8
            _call_slots(spec, variant, replacement)
            key = name + '$value'
            result[key] = variant
            rows[pc] = op, a, b, dst, (key, tuple(replacement)), target
        result[caller] = (*spec[:2], tuple(rows), *spec[3:])
    return result


def _unread_arrays(spec):
    """A private array whose data never escapes still needs bounds checks."""
    candidates = {slot * 8 for slot, _ in spec[5][3]}
    for op, a, b, d, imm, target in spec[2]:
        if op == st.ST_DIRECT_CALL:
            candidates.difference_update(slot * 8 for slot in imm[1])
        elif op in (st.ST_ARR_LOAD, st.ST_SEQ_NEXT, st.ST_INIT_RANGE, st.ST_LOCAL_APPEND):
            candidates.discard(a)
    return candidates


def kernel_ir(program):
    linked = _module(program)
    if not linked or any(runtime_dependencies(spec, linked=linked) for spec in linked.values()):
        raise ValueError('cannot link a hosted stencil as a standalone kernel')
    linked = _specialize_calls(linked)
    if __package__:
        from . import gen_stencils as gen
    else:
        import gen_stencils as gen
    raw = gen._build_ir()
    templates = dict(re.findall(r'^define ghccc i64 @(ST_\w+)\(ptr %slots, ptr %brk\) \{\n(.*?)^\}',
                                raw, re.M | re.S))
    lines = [s for s in raw.splitlines() if s.startswith('target triple')
             or (s.startswith('declare ') and '@llvm.' in s)]
    if any(spec[5][3] for spec in linked.values()):
        lines += ['declare ptr @realloc(ptr, i64)', 'declare void @free(ptr)']
    # Use numbered LLVM symbols so user names never enter generated IR.
    symbols = {name: f'@scalar_{i}' for i, name in enumerate(linked)}
    # The driver observes just the tag and one result. A private entry frame
    # lets LLVM promote scratch and drop stores even across the outermost call.
    entry = next(iter(linked.values()))
    inputs = _call_slots(entry, entry, [s for _, _, s in entry[0]])
    lines += ['define i64 @recompyler_kernel(ptr %frame) {',
              f'  %local = alloca [{entry[1]} x i64], align 16',
              *_copy_inputs('in', '%frame', '%local', inputs),
              '  %tag = call i64 @scalar_0(ptr %local, i32 256)',
              '  %value = load i64, ptr %local, align 8',
              '  store i64 %value, ptr %frame, align 8',
              '  ret i64 %tag', '}']
    for name, spec in linked.items():
        lines.extend(_function_ir(symbols[name], spec, linked, symbols, gen, templates))
    return '\n'.join(lines)


def _owning_frame(symbol, owned):
    """One cleanup path for every return tag, including guard and depth exits."""
    storage = f'[{len(owned)} x ptr]'
    yield f'define internal i64 {symbol}(ptr %slots, i32 %depth) {{'
    yield f'  %owners = alloca {storage}, align 8'
    yield f'  store {storage} zeroinitializer, ptr %owners, align 8'
    yield f'  %tag = call i64 {symbol}_body(ptr %slots, i32 %depth, ptr %owners)'
    for i in range(len(owned)):
        yield f'  %address{i} = getelementptr ptr, ptr %owners, i64 {i}'
        yield f'  %buffer{i} = load ptr, ptr %address{i}, align 8'
        yield f'  call void @free(ptr %buffer{i})'
    yield '  ret i64 %tag'
    yield '}'


def _reserve_list(pc, owner, base, length, *, append=False):
    # Capacity lives with the owner, not the two-slot view passed to helpers.
    # realloc(NULL, n) allocates. Keep the old owner on failure and never
    # pass a zero allocation size. Repeated initializers reuse spare capacity.
    p = f'%buf{pc}_'
    maximum = ((1 << 63) - 1) // 8
    lines = [
        f'  {p}lenptr = getelementptr i8, ptr %slots, i64 {length}',
        f'  {p}len = load i64, ptr {p}lenptr, align 8',
        f'  {p}capacity = load i64, ptr %cap{owner}, align 8',
        f'  {p}needed = add i64 {p}len, {int(append)}',
        f'  {p}empty = icmp slt i64 {p}needed, 1',
        f'  {p}count = select i1 {p}empty, i64 1, i64 {p}needed',
        f'  {p}fits = icmp ule i64 {p}count, {p}capacity',
        f'  br i1 {p}fits, label %initialize{pc}, label %check{pc}',
        f'check{pc}:',
        f'  {p}big = icmp ugt i64 {p}count, {maximum}',
        f'  br i1 {p}big, label %allocation_error, label %reserve{pc}',
        f'reserve{pc}:',
    ]
    size = p + 'count'
    if append:
        lines += [
            f'  {p}double = shl i64 {p}capacity, 1',
            f'  {p}large = icmp ugt i64 {p}double, {maximum}',
            f'  {p}grown = select i1 {p}large, i64 {p}count, i64 {p}double',
        ]
        size = p + 'grown'
    return lines + [
        f'  {p}bytes = shl i64 {size}, 3',
        f'  {p}owner = getelementptr ptr, ptr %owners, i64 {owner}',
        f'  {p}old = load ptr, ptr {p}owner, align 8',
        f'  {p}new = call ptr @realloc(ptr {p}old, i64 {p}bytes)',
        f'  {p}failed = icmp eq ptr {p}new, null',
        f'  br i1 {p}failed, label %allocation_error, label %savebuf{pc}',
        f'savebuf{pc}:',
        f'  store i64 {size}, ptr %cap{owner}, align 8',
        f'  store ptr {p}new, ptr {p}owner, align 8',
        f'  {p}dest = getelementptr i8, ptr %slots, i64 {base}',
        f'  store ptr {p}new, ptr {p}dest, align 8',
        f'  br label %initialize{pc}',
        f'initialize{pc}:',
    ]


def _function_ir(symbol, spec, linked, symbols, gen, templates):
    _, count, program, *_ = spec
    owned = {slot * 8: i for i, (slot, _) in enumerate(spec[5][3])}
    unread = _unread_arrays(spec)
    lines = []
    if owned:
        lines.extend(_owning_frame(symbol, owned))
        lines.append(f'define internal i64 {symbol}_body(ptr %slots, i32 %depth, ptr %owners) {{')
    else:
        lines.append(f'define internal i64 {symbol}(ptr %slots, i32 %depth) {{')
    lines.append('entry:')
    for i in owned.values():
        lines += [f'  %cap{i} = alloca i64, align 8', f'  store i64 0, ptr %cap{i}, align 8']
    callees = {imm[0] for op, _, _, _, imm, _ in program if op == st.ST_DIRECT_CALL}
    if callees:
        # Allocate once per activation, never inside a loop.
        capacity = max(linked[name][1] for name in callees)
        lines += [f'  %child = alloca [{capacity} x i64], align 16',
                  '  %limit = icmp eq i32 %depth, 0',
                  '  %remaining = sub i32 %depth, 1',
                  '  br i1 %limit, label %exhausted, label %pc0',
                  'exhausted:', '  ret i64 -2']
    else:
        lines.append('  br label %pc0')
    if owned:
        lines += ['allocation_error:', '  ret i64 -3']
    for pc, (op, a, b, dst, imm, target) in enumerate(program):
        lines.append(f'pc{pc}:')
        if op == st.ST_DIRECT_CALL:
            name, sources = imm
            slots = _call_slots(spec, linked[name], sources)
            lines.extend(_copy_inputs(f'p{pc}', '%slots', '%child', slots))
            lines += [f'  %tag{pc} = call i64 {symbols[name]}(ptr %child, i32 %remaining)',
                      f'  %ok{pc} = icmp sgt i64 %tag{pc}, 0',
                      f'  br i1 %ok{pc}, label %save{pc}, label %failed{pc}',
                      f'failed{pc}:', f'  ret i64 %tag{pc}',
                      f'save{pc}:',
                      f'  %value{pc} = load i64, ptr %child, align 8',
                      f'  %out{pc} = getelementptr i8, ptr %slots, i64 {dst}',
                      f'  store i64 %value{pc}, ptr %out{pc}, align 8',
                      f'  br label %pc{pc + 1}']
            continue
        if op == st.ST_LOCAL_APPEND:
            lines.extend(_reserve_list(pc, owned[a], a, a + 8, append=True))
            p = f'%buf{pc}_'
            lines += [f'  {p}ptr = getelementptr i8, ptr %slots, i64 {a}',
                      f'  {p}data = load ptr, ptr {p}ptr, align 8',
                      f'  {p}tail = getelementptr i64, ptr {p}data, i64 {p}len',
                      f'  {p}src = getelementptr i8, ptr %slots, i64 {b}',
                      f'  {p}value = load i64, ptr {p}src, align 8',
                      f'  store i64 {p}value, ptr {p}tail, align 8',
                      f'  store i64 {p}needed, ptr {p}lenptr, align 8',
                      f'  br label %pc{pc + 1}']
            continue
        if op == st.ST_ARR_STORE and a in unread:
            # Preserve Python negative indexing and the original failure tag.
            lines += [f'  %idxp{pc} = getelementptr i8, ptr %slots, i64 {b}',
                      f'  %idx{pc} = load i64, ptr %idxp{pc}, align 8',
                      f'  %lenp{pc} = getelementptr i8, ptr %slots, i64 {a + 8}',
                      f'  %len{pc} = load i64, ptr %lenp{pc}, align 8',
                      f'  %low{pc} = sub i64 0, %len{pc}',
                      f'  %min{pc} = icmp sge i64 %idx{pc}, %low{pc}',
                      f'  %max{pc} = icmp slt i64 %idx{pc}, %len{pc}',
                      f'  %valid{pc} = and i1 %min{pc}, %max{pc}',
                      f'  br i1 %valid{pc}, label %pc{pc + 1}, label %oob{pc}',
                      f'oob{pc}:', '  ret i64 -1']
            continue
        if op in INITIALIZERS:
            lines.extend(_reserve_list(pc, owned[a], a, b))
            if op == st.ST_INIT_FILL and a in unread:
                p = f'%buf{pc}_'
                lines += [f'  {p}logical = select i1 {p}empty, i64 0, i64 {p}len',
                          f'  {p}extent = getelementptr i8, ptr %slots, i64 {a + 8}',
                          f'  store i64 {p}logical, ptr {p}extent, align 8',
                          f'  br label %pc{pc + 1}']
                continue
            imm = ((1 << 63) - 1) // 8
        if op == st.ST_RET_ARG:
            # The native ABI has no object identity. Resolve the scalar tag
            # here instead of passing an argument index back to the driver.
            kind = spec[0][imm][1]
            op = {st.ST_ARG_I64: st.ST_RET_I64, st.ST_ARG_F64: st.ST_RET_F64}[kind]
        name = gen.STENCIL_NAMES[op]
        if getattr(st, name) != op or not 0 <= target < len(program):
            raise ValueError('incompatible stencil table or control flow')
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
        if op in INITIALIZERS:
            # AOT may vectorize the initialized buffer. The hosted template
            # disables that pass to keep patch sites stable.
            block = block.replace(', !llvm.loop !0', '')
        block = re.sub(r'%(?!slots\b|brk\b)(\w+)', rf'%s{pc}_\1', block)
        block = re.sub(r'^(\w+):', rf's{pc}_\1:', block, flags=re.M)
        block = _CONT.sub(lambda m: f'br label %pc{pc + 1 if m[2] == "next" else target}', block)
        if '%brk' in block or '@__' in block:
            raise ValueError(f'unresolved runtime dependency in {name}')
        lines.append(block)
    return lines + ['}']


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
    args, count, *_ = next(iter(_module(spec).values()))
    indices = ','.join(str(s) for _, _, s in args)
    float_kinds = (st.ST_ARG_F64, st.ST_ARG_F64_SEQ_RO, st.ST_ARG_F64_SEQ_RW)
    floating = ','.join(str(int(k in float_kinds)) for _, k, _ in args)
    arrays = ','.join(str(int(k in ARRAY_KINDS)) for _, k, _ in args)
    with TemporaryDirectory() as tmp:
        directory = Path(tmp)
        (directory / 'kernel.obj').write_bytes(emit_object(spec))
        (directory / 'signature.h').write_text(
            f'#define SLOT_COUNT {max(count, 2)}\n#define ARG_COUNT {len(args)}\n'
            f'static const int indices[] = {{{indices}}};\n'
            f'static const int floating[] = {{{floating}}};\n'
            f'static const int arrays[] = {{{arrays}}};\n', encoding='ascii')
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
    parser.add_argument('--entry', help='entry function (default main or the only definition)')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true')
    mode.add_argument('-o', '--output', type=Path)
    args = parser.parse_args()
    try:
        spec = plan_module(args.source.read_bytes(), str(args.source), args.entry)
        total = sum(len(f[2]) for f in spec.values())
        print(f'native, entry {next(iter(spec))}, {len(spec)} functions, {total} instructions')
        if args.output:
            dlls = build(spec, args.output)
            print(f'{args.output} ({args.output.stat().st_size} bytes), imports {", ".join(dlls)}')
    except (SyntaxError, OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
