"""Build immutable Windows x64 T1 stencils using the existing local LLVM 19.

Run with the target interpreter. CPython's own COFF parser is a build dependency,
not vendored runtime code. All compiler processes are serial. No tools download.
"""
import argparse
import asyncio
import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


async def build(options):
    fork = options.cpython.resolve()
    tools = fork/'externals/llvm-19.1.7.0/bin'
    compiler = tools/'clang.exe'
    for name in ('clang.exe', 'llvm-readobj.exe', 'llvm-objdump.exe'):
        if not (tools/name).is_file():
            raise SystemExit('DEVIATION: missing local LLVM 19 tool: ' + str(tools/name))
    version = subprocess.check_output([str(compiler), '--version'], text=True).splitlines()[0]
    if 'version 19.' not in version:
        raise SystemExit('LLVM 19 required')
    os.environ['EXTERNALS_DIR'] = str(fork/'externals')
    sys.path.insert(0, str(fork/'Tools/jit'))
    import _targets
    import _stencils
    target = _targets.get_target('x86_64-pc-windows-msvc')
    source = ROOT/'src/recompyler/stencils/templates.c'
    options.work.mkdir(parents=True, exist_ok=True)
    stencils = {}
    for name in ('entry', 'entry_arg', 'arg', 'const', 'small_int', 'cached_add', 'cached_sub', 'cached_mul', 'attr', 'attr_miss', 'global', 'global_miss', 'index_const', 'index', 'return', 'counted_return', 'pass', 'compare', 'is', 'truth', 'jump', 'jump_false', 'jump_true', 'jump_none', 'jump_not_none', 'copy', 'pop', 'pop_keep', 'unary_not', 'jump_false_keep', 'jump_true_keep'):
        obj = options.work/(name+'.obj')
        command = [str(compiler), '--target=x86_64-pc-windows-msvc', '-DNDEBUG',
            '-DRP_'+name.upper(), '-I'+str(options.config.resolve()),
            '-I'+str(options.include.resolve()), '-O2', '-c',
            '-fno-asynchronous-unwind-tables', '-fno-builtin', '-fno-plt',
            '-fno-stack-protector', '-fms-runtime-lib=dll', '-std=c11',
            '-o', str(obj), str(source)]
        subprocess.run(command, check=True)
        group = await target._parse(obj)
        if name in ('attr', 'global'):
            # CPython normally removes the final jump to physical $next. The
            # bundled cold bytes follow this hot piece, so retain that jump.
            group.code.body.extend(b'\x90')
        if group.code.holes:
            group.process_relocations({}, alignment=1, nop=b'')
        elif group.data.holes:
            raise ValueError('data-only relocations require explicit processing')
        holes = []
        for section in ('code', 'data'):
            stencil = getattr(group, section)
            for hole in stencil.holes:
                kind = {'IMAGE_REL_AMD64_REL32': 'rel32', 'R_X86_64_64': 'abs64'}[hole.kind]
                addend = _stencils._signed(hole.addend) + (4 if kind == 'rel32' else 0)
                source_name = {'CODE': '$code', 'DATA': '$data', 'CONTINUE': '$next',
                    'OPERAND0': 'operand0', 'OPERAND1': 'operand1', 'OPERAND2': 'operand2', 'ZERO': 'zero'}[hole.value.name]
                if hole.symbol:
                    if hole.value.name != 'ZERO':
                        raise ValueError('unsupported combined symbolic relocation')
                    source_name = 'operand2' if hole.symbol == '_JIT_OPERAND2' else 'external:'+hole.symbol
                holes.append(dict(section=section, offset=hole.offset, kind=kind,
                    source=source_name, addend=addend))
        stencils[name] = dict(code=bytes(group.code.body).hex(),
            data=bytes(group.data.body).hex(), holes=holes)
        (options.work/(name+'.asm')).write_text('\n'.join(group.code.disassembly))
    # Keep hot and cold paths in one operation. Local relocations connect them;
    # no per-function cold Operation, label, context, or extra patch pass exists.
    for operation in ('attr', 'global'):
        fast, cold = stencils[operation], stencils.pop(operation+'_miss')
        code = bytes.fromhex(fast['code']) + bytes.fromhex(cold['code'])
        data = bytearray(); data_holes = []; slots = {}; holes = []
        for part, code_offset in ((fast, 0), (cold, len(bytes.fromhex(fast['code'])))):
            old_data = bytes.fromhex(part['data']); data_map = {}
            covered = sorted(h['offset'] for h in part['holes'] if h['section'] == 'data')
            if (len(old_data) % 8 or len(set(covered)) != len(covered) or
                    any(offset not in range(0, len(old_data), 8) for offset in covered) or
                    any(any(old_data[offset:offset+8]) for offset in range(0, len(old_data), 8) if offset not in covered)):
                raise ValueError('hot/cold GOT must contain complete relocation words and zero padding')
            for hole in part['holes']:
                if hole['section'] != 'data': continue
                if hole['kind'] != 'abs64': raise ValueError('bounded GOT word required')
                item = dict(hole)
                if item['source'] == 'operand2':
                    item['source'] = '$code' if part is fast else '$next'
                    if part is fast: item['addend'] += len(bytes.fromhex(fast['code']))
                key = (old_data[item['offset']:item['offset']+8], item['source'], item['addend'])
                if key not in slots:
                    slots[key] = len(data); data.extend(key[0])
                    item['offset'] = slots[key]; data_holes.append(item)
                data_map[hole['offset']] = slots[key]
            for hole in part['holes']:
                if hole['section'] != 'code': continue
                item = dict(hole); item['offset'] += code_offset
                if item['source'] == '$data':
                    item['addend'] = data_map[item['addend']]
                elif item['source'] == '$code': item['addend'] += code_offset
                elif item['source'] == 'operand2': raise ValueError('expected indirect cold-target GOT')
                holes.append(item)
        stencils[operation] = dict(code=code.hex(), data=data.hex(), holes=holes+data_holes)
    sys.path.insert(0, str(ROOT/'src'))
    from recompyler.ir import _preload_native, _entry_native
    integers = _entry_native._cached_integer_addresses()
    document = dict(schema=1,integer_layout=(integers['stride'],integers['minimum'],integers['maximum']),global_layout=_preload_native.global_cache_layout(), runtime=sys.version, platform=sys.platform,
        pointer_bits=ctypes.sizeof(ctypes.c_void_p)*8, compiler=version,
        source_sha256=hashlib.sha256(source.read_bytes() + (source.parent.parent/'structure_cache.h').read_bytes() + (source.parent.parent/'global_cache.h').read_bytes()).hexdigest(), stencils=stencils)
    document['digest'] = hashlib.sha256(encoded(document)).hexdigest()
    name = hashlib.sha256(sys.version.encode()).hexdigest()[:16]+'.json'
    output = ROOT/'src/recompyler/stencils'/name
    output.write_text(json.dumps(document, sort_keys=True, indent=2)+'\n', encoding='utf-8')
    print(output)
    print({name: (len(bytes.fromhex(s['code'])), len(s['holes'])) for name,s in stencils.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cpython', type=Path, required=True)
    parser.add_argument('--include', type=Path, required=True)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--work', type=Path, default=ROOT/'.cache/t1-build')
    options = parser.parse_args()
    if sys.platform != 'win32' or ctypes.sizeof(ctypes.c_void_p) != 8:
        parser.error('Windows x64 interpreter required')
    ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
    asyncio.run(build(options))


if __name__ == '__main__': main()
