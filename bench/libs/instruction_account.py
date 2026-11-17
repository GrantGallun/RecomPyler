"""Offline S119/S120 instruction accounts; never compile, import or run a target.

Derived from steering's asmcheck.py. Listed loop ranges are static upper bounds.
Fall-through paths take the edge that closes a natural loop and otherwise
follow conditional fall-through. This is a CFG convention, NOT measured hotness.
"""
import hashlib
import json
from pathlib import Path
import re

LABEL = re.compile(r'^([.\w$@?]+):(?:\s*(.*))?$')
JUMP = re.compile(r'^(?:j\w+|loop\w*)\s+(?:SHORT\s+|NEAR PTR\s+)?([.\w$@?]+)$', re.I)
UNCONDITIONAL = ('jmp', 'jmpq', 'jmpl', 'jmpw', 'ljmp', 'ljmpq', 'ljmpl', 'ljmpw')
UNMODELED_TRANSFERS = ('int', 'sys', 'xbegin', 'hlt', 'bnd', 'notrack')
TAGS = ('call', 'atomic', 'int_div', 'fp_div', 'fma')
SCOPE = ('static saved listing, not executed instructions or native time; loop ranges include cold branches; '
         'fall-through takes the closing latch edge and otherwise falls through conditionals; padding excluded')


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


def _control_flow(insns, labels):
    successors = []
    unresolved = []
    for i, (mnemonic, line) in enumerate(insns):
        following = [i + 1] if i + 1 < len(insns) else []
        edges = []
        if mnemonic.startswith(('j', 'loop')) or mnemonic in UNCONDITIONAL:
            match = JUMP.fullmatch(line)
            target = labels.get(match[1]) if match else None
            if target is None or target >= len(insns):
                unresolved.append(i)
            else:
                edges.append(target)
        if mnemonic.startswith(UNMODELED_TRANSFERS):
            # These can transfer control outside a plain direct-branch graph.
            unresolved.append(i)
        if mnemonic not in UNCONDITIONAL and not mnemonic.startswith(('ret', 'lret', 'iret', 'ud2')):
            edges.extend(following)
        successors.append(tuple(dict.fromkeys(edges)))
    return successors, unresolved


def _reachable(edges, start, exclude):
    seen = {exclude}
    pending = [start]
    while pending:
        node = pending.pop()
        if node not in seen:
            seen.add(node)
            pending.extend(edges[node])
    seen.remove(exclude)
    return seen


def _natural_loops(successors):
    # A dominating edge to a loop header must return to an ancestor in DFS.
    # Follow only known edges from the function entry.
    visited = {0}
    active = {0}
    pending = [(0, iter(successors[0]))]
    backedges = []
    while pending:
        node, edges = pending[-1]
        target = next(edges, None)
        if target is None:
            active.remove(node)
            pending.pop()
        elif target in active:
            backedges.append((target, node))
        elif target not in visited:
            visited.add(target)
            active.add(target)
            pending.append((target, iter(successors[target])))

    predecessors = [[] for _ in successors]
    for source in visited:
        for target in successors[source]:
            predecessors[target].append(source)

    loops = {}
    irreducible = []
    current_header = None
    for header, latch in sorted(backedges):
        if header != current_header:
            # A latch reachable without the header proves this is not a natural loop.
            bypass = _reachable(successors, 0, header)
            current_header = header
        if latch in bypass:
            irreducible.append(dict(source=latch, target=header))
            continue
        latches, members = loops.setdefault(header, (set(), {header}))
        latches.add(latch)
        members.update(_reachable(predecessors, latch, header))
    return loops, irreducible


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
    successors, unresolved = _control_flow(insns, labels)
    loops, irreducible = _natural_loops(successors)
    rows = []
    for header, (latches, members) in loops.items():
        # Keep an enclosing range for a conservative listed upper bound even
        # when some cold instructions are laid out between loop blocks.
        start, end = min(members), max(members)
        body = insns[start:end+1]
        totals = {key: sum(_tags(*insn)[key] for insn in body) for key in TAGS}
        path = []
        seen = set()
        i = header
        closed = False
        while i in members and i not in seen:
            seen.add(i)
            path.append(i)
            mnemonic = insns[i][0]
            if mnemonic.startswith(UNMODELED_TRANSFERS):
                break
            if i in latches:
                closed = True
                break
            edges = successors[i]
            if mnemonic in UNCONDITIONAL:
                if not edges:
                    break
                i = edges[0]
            elif i + 1 in edges:
                i += 1
            else:
                break
        rows.append(dict(start=start, end=end, header=header, latches=sorted(latches), instructions=len(body),
            inner=not any(other < members for _, other in loops.values()),
            static_calls_upper_bound=totals['call'], totals=totals,
            fallthrough_calls=sum(_tags(*insns[i])['call'] for i in path) if closed else None,
            fallthrough_instructions=len(path) if closed else None))
    rows.sort(key=lambda row: (row['start'], row['end'], row['header']))
    return dict(schema=1, symbol=function, instructions=len(insns),
        totals={key:sum(_tags(*insn)[key] for insn in insns) for key in TAGS}, loops=rows,
        dynamic_calls=None, unresolved_branches=unresolved, irreducible_branches=irreducible,
        loop_detection='natural loops from reachable direct and fall-through control flow; indirect targets unknown',
        scope=SCOPE)


def check_budget(account, *, max_loop_calls=None, max_inner_instructions=None):
    """Gate the stated CFG convention, never assert dynamic hotness from it."""
    for value in (max_loop_calls, max_inner_instructions):
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError('nonnegative integer instruction budgets required')
    failures = []
    if max_loop_calls is not None or max_inner_instructions is not None:
        if account.get('irreducible_branches'):
            failures.append('irreducible control flow; complete natural loop accounting unavailable')
        if account['unresolved_branches'] and not account['loops']:
            failures.append('unresolved branch targets; complete loop inventory unknown')
    if account['totals']['fma']:
        failures.append('FMA present; strict IEEE operation order required')
    for row in account['loops']:
        if not row['inner']:
            continue
        calls = row['fallthrough_calls']
        if max_loop_calls is not None and (calls is None or calls > max_loop_calls):
            failures.append('inner-loop fall-through call budget exceeded or path unresolved')
        if max_inner_instructions is not None:
            if any(row['start'] <= branch <= row['end'] for branch in account['unresolved_branches']):
                failures.append('unresolved branch in inner-loop instruction range')
            if row['instructions'] > max_inner_instructions:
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
