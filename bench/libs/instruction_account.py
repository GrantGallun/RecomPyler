"""Offline S119/S120 instruction accounts; never compile, import or run a target.

Derived from steering's asmcheck.py. Listed loop ranges are static upper bounds.
Fall-through paths assume forward conditional branches not taken and latch
back-edges taken. This is a CFG convention, NOT measured branch hotness.
"""
import hashlib
import json
from pathlib import Path
import re

LABEL = re.compile(r'^([.\w$@?]+):(?:\s*(.*))?$')
JUMP = re.compile(r'^(?:j\w+|loop\w*)\s+(?:SHORT\s+|NEAR PTR\s+)?([.\w$@?]+)$', re.I)
TAGS = ('call', 'atomic', 'int_div', 'fp_div', 'fma')
SCOPE = ('static saved listing, not executed instructions or native time; loop ranges include cold branches; '
         'fall-through assumes forward conditionals not taken and latch back-edges taken; padding excluded')


def _function_lines(text, function):
    if not function or not isinstance(function, str):
        raise ValueError('explicit assembly function required')
    lines = text.splitlines()
    start = [i for i, line in enumerate(lines) if re.fullmatch(
        re.escape(function) + r'(?:\s*:\s*|\s+PROC(?:\s+.*)?)', line.split(';')[0].split('#')[0].strip())]
    if len(start) != 1:
        raise ValueError('assembly function missing or ambiguous: ' + function)
    externals=set(re.findall(r'^\s*\.(?:globl|global|type)\s+([.\w$@?]+)',text,re.M))
    result = []
    for raw in lines[start[0]+1:]:
        line = raw.split(';')[0].split('#')[0].strip()
        if re.match(r'^(?:\.size\s+'+re.escape(function)+r'\s*,|'+re.escape(function)+r'\s+ENDP\b|\.cfi_endproc\b)', line):
            break
        # Other externally named functions must not leak into this account.
        if re.match(r'^\S+\s+PROC\b|^\.(?:globl|global|type)\s+', line):
            break
        label=LABEL.fullmatch(line)
        if label and label[1] in externals and label[1]!=function:
            break
        result.append(line)
    return result


def _tags(mnemonic, line):
    return dict(call=int(mnemonic.startswith('call')),
        atomic=int(mnemonic=='lock' or mnemonic.startswith('xchg') and ('(' in line or '[' in line or 'ptr' in line.lower())),
        int_div=int(mnemonic in ('div', 'idiv', 'divq', 'idivq', 'divl', 'idivl', 'divw', 'idivw')),
        fp_div=int(mnemonic in ('divsd', 'divss', 'divpd', 'divps', 'vdivsd', 'vdivss', 'vdivpd', 'vdivps')),
        fma=int(any(tag in mnemonic for tag in ('fmadd', 'fmsub', 'fnmadd', 'fnmsub'))))


def analyze_assembly(text, function):
    """Analyze one named x86 function in LLVM AT&T or instruction-only MSVC asm."""
    insns = []; labels = {}
    for line in _function_lines(text, function):
        if not line:
            continue
        label = LABEL.fullmatch(line)
        if label:
            name, line = label.groups()
            if name in labels:
                raise ValueError('duplicate assembly label: ' + name)
            labels[name] = len(insns)
            if not line:
                continue
        if line.startswith('.'):
            if re.match(r'\.(?:byte|word|long|quad|inst|short)\b', line):
                raise ValueError('opaque instruction/data directive inside function')
            continue
        mnemonic = line.split()[0].lower()
        if not re.fullmatch(r'[a-z][a-z0-9]*', mnemonic):
            raise ValueError('unsupported instruction listing: ' + line)
        insns.append((mnemonic, line))
    if not insns:
        raise ValueError('assembly function has no listed instructions')
    loops = set(); unresolved=[]
    for i, (mnemonic, line) in enumerate(insns):
        jump = JUMP.fullmatch(line)
        if (mnemonic.startswith('j') or mnemonic.startswith('loop')) and (not jump or jump[1] not in labels):
            unresolved.append(i)
        if jump and jump[1] in labels and labels[jump[1]] <= i:
            loops.add((labels[jump[1]], i))
    rows = []
    for start, end in sorted(loops):
        body = insns[start:end+1]
        totals = {key: sum(_tags(*insn)[key] for insn in body) for key in TAGS}
        # Follow only the specified CFG convention; indirect exits remain unknown.
        path = []; seen = set(); i = start; closed = False
        while start <= i <= end and i not in seen:
            seen.add(i); path.append(i)
            mnemonic, line = insns[i]
            jump = JUMP.fullmatch(line)
            if mnemonic.startswith(('ret', 'ud2', 'int', 'sys')):
                break
            if mnemonic in ('jmp', 'jmpq') or i == end and jump:
                if not jump or jump[1] not in labels:
                    break
                i = labels[jump[1]]
            else:
                i += 1
            if i == start:
                closed = True
                break
        rows.append(dict(start=start, end=end, instructions=len(body),
            inner=not any(s >= start and e <= end and (s,e)!=(start,end) for s,e in loops),
            static_calls_upper_bound=totals['call'], totals=totals,
            fallthrough_calls=sum(_tags(*insns[i])['call'] for i in path) if closed else None,
            fallthrough_instructions=len(path) if closed else None))
    return dict(schema=1, symbol=function, instructions=len(insns),
        totals={key:sum(_tags(*insn)[key] for insn in insns) for key in TAGS}, loops=rows,
        dynamic_calls=None, unresolved_branches=unresolved,
        loop_detection='direct backward branch ranges; no dominance or dynamic hotness proof', scope=SCOPE)


def check_budget(account, *, max_loop_calls=None, max_inner_instructions=None):
    """Gate the stated CFG convention, never assert dynamic hotness from it."""
    for value in (max_loop_calls, max_inner_instructions):
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError('nonnegative integer instruction budgets required')
    failures = []
    if max_loop_calls is not None and account['unresolved_branches'] and not account['loops']:
        failures.append('unresolved branch targets; complete loop inventory unknown')
    if account['totals']['fma']:
        failures.append('FMA present; strict IEEE operation order required')
    for row in account['loops']:
        if not row['inner']:
            continue
        calls = row['fallthrough_calls']
        if max_loop_calls is not None and (calls is None or calls > max_loop_calls):
            failures.append('inner-loop fall-through call budget exceeded or path unresolved')
        if max_inner_instructions is not None and row['instructions'] > max_inner_instructions:
            failures.append('inner-loop static instruction upper bound exceeds budget')
    return dict(passed=not failures, failures=failures, max_loop_calls=max_loop_calls,
        max_inner_instructions=max_inner_instructions, scope=SCOPE)


def load_instruction_accounts(path, source, workloads):
    """Parent-only import of saved listings with explicit caller-supplied provenance.

    Manifest: {source_sha256, functions: [{workload, function, symbol,
    assembly_file, artifact_sha256?, body_address?}]}. Paths are relative to the
    manifest. No address/image linkage or complete function inventory is inferred.
    """
    path = Path(path)
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if data.get('source_sha256') != source:
        raise ValueError('instruction listing source differs from cohort source')
    result = {}; seen = set()
    if type(data.get('functions')) is not list or not data['functions']:
        raise ValueError('instruction functions inventory required')
    for item in data['functions']:
        if item['workload'] not in workloads:
            raise ValueError('instruction workload outside selected cohort')
        identity = (item['workload'], item['function'])
        if identity in seen:
            raise ValueError('duplicate instruction function')
        seen.add(identity)
        listing = path.parent / item['assembly_file']
        raw = listing.read_bytes()
        row = analyze_assembly(raw.decode('utf-8-sig'), item['symbol'])
        row.update(function=item['function'], source_sha256=source,
            assembly_sha256=hashlib.sha256(raw).hexdigest(),
            artifact_sha256=item.get('artifact_sha256'), body_address=item.get('body_address'),
            provenance_verified=False,
            provenance_scope='caller-declared source/artifact/address; listing bytes hashed; no live body or complete inventory proof')
        result.setdefault(item['workload'], []).append(row)
    return result
