"""Bounded second lowering for nested private method graphs."""
import ast

from . import _native_graphs as graph
from . import _stencil_ops as st
from ._native_graphs import _LIST, _NUMBER, _REAL, _REF
from ._native_numeric import Scalar, _B, _F, _I, _scalar
from ._native_tree import Decline, require
from ._stencil_frames import Slot


_NEGATE = {op: st._I_CMP_NEG[key] for key, op in st._I_CMP.items()}


class NestedProgram(graph.Program):
    nested_calls = True

    def __init__(self, earlier, tree):
        self.bodies = {}
        self.edges = {}
        self.recovery = None
        self.mixed = set()
        syntax = earlier.syntax or graph.records.RecordSyntax(tree, bounded=False)
        super().__init__(earlier.removals, syntax=syntax)
        self.constructors = {func.id for func in syntax.calls if isinstance(func, ast.Name)}
        self.tagged = {name: {} for name in earlier.tagged}
        self.facts = earlier.facts
        # A method may refer to fields initialized by a later constructor.
        # Seed likely kinds only. All stores still check the shared layout
        # and reads guard against absent values.
        self.kinds.update(earlier.kinds)
        lists = {cls.name for cls in tree.body if isinstance(cls, ast.ClassDef)
                 and any(isinstance(base, ast.Name) and base.id == 'list' for base in cls.bases)}
        for attr, rhs in syntax.assignments:
            if (isinstance(rhs, ast.Call) and isinstance(rhs.func, ast.Name)
                    and rhs.func.id in lists):
                self.kinds.setdefault(attr, _LIST)
            if isinstance(rhs, ast.Constant) and type(rhs.value) in (bool, int):
                self.kinds.setdefault(attr, _B if type(rhs.value) is bool else _I)
            if isinstance(rhs, ast.BinOp) and isinstance(rhs.op, ast.Div):
                self.mixed.add(attr)
        require(not self.mixed.intersection(self.tagged))

    def layout(self, tree):
        super().layout(tree)
        self.constructed = set()
        for name in self.mixed:
            self.kinds[name] = _NUMBER

    def definition(self, node):
        super().definition(node)
        cls = self.globals[node.name]
        if type(cls) is graph.records.frames.Class and node.name in self.constructors:
            self.constructed.add(cls)

    def module_scope(self):
        return NestedScope(self, self.globals)

    def alloc(self):
        # Virtual names only. Physical frame size is checked after coloring.
        require(self.words < 2048)
        self.words += 1
        return Slot(self.words - 1)

    def guard(self, op, a, b):
        if self.recovery is None:
            self.recovery = len(self.rows) + 1
            return super().guard(op, a, b)
        self.emit(_NEGATE[op], a, b, target=self.recovery)

    def finish_rows(self):
        color_rows(self)
        return super().finish_rows()


def color_rows(p):
    """Compact virtual slots and remap labels across every lowered body."""
    storage = Storage(p)
    colors = storage.assign()
    pivot = p.alloc()
    colors[pivot] = max(colors.values()) + 1
    for body in p.bodies.values():
        body.finish(p, pivot)
    p.words = max(colors.values()) + 1
    require(p.words <= st.STENCIL_MAX_SLOTS and colors[0] == 0)
    p.constants = {k: Slot(colors[v]) for k, v in p.constants.items()}
    p.buffers = [colors[s] for s in p.buffers]
    for pc, row in enumerate(p.rows):
        for i in (1, 2, 3):
            row[i] = colors[row[i] // 8] * 8 if row[i] else 0
        if row[0] == st.ST_RET_NONE:
            row[4] = tuple((v[0], Slot(colors[v[1]]), v[2]) if type(v) is tuple else v for v in row[4])
        if row[0] == st.ST_MOV and row[1] == row[3]:
            storage.drop.add(pc)
    labels = {}
    kept = []
    for i, row in enumerate(p.rows):
        labels[i] = len(kept)
        if i not in storage.drop:
            kept.append(row)
    for row in kept:
        if row[5] is not None:
            row[5] = labels[row[5]]
    p.rows = kept


class NestedScope(graph.Scope):
    def bind(self, name, value, obj=None):
        require(not isinstance(self.env.get(name), dict))
        return super().bind(name, value, obj)

    def invoke(self, fn, args):
        require(isinstance(fn, ast.FunctionDef))
        if fn in self.p.active:
            # Recursive edges cannot overwrite an active continuation.
            # If taken, replay the whole private computation in Python.
            self.p.emit(st.ST_DEOPT)
            return Scalar(_REF, self.p.slot(0))
        invoke = super().invoke
        if fn.decorator_list:
            return invoke(fn, args)
        return self.shared(fn, args, lambda vs: invoke(fn, vs))

    def extend(self, seq, item):
        extend = super().extend
        return self.shared('append', [seq, item], lambda vs: extend(*vs))

    def discard(self, seq, name, args):
        discard = super().discard
        return self.shared(name, [seq, *args], lambda vs: discard(vs[0], name, vs[1:]))

    def number(self, value):
        # Preserve exact machine integers on conversion. Mixed results
        # cannot be printed, unboxed as integers or used as references.
        if value.kind == _I:
            result = self.temp(_NUMBER)
            self.p.emit(st.ST_I64_TO_F64_EXACT, value.slot, dst=result.slot)
            return result
        return Scalar(_NUMBER, _scalar(value, _F, _REAL, _NUMBER).slot)

    def binary(self, op, left, right):
        if _NUMBER not in (left.kind, right.kind):
            return super().binary(op, left, right)
        require(isinstance(op, (ast.Add, ast.Sub, ast.Mult, ast.Div)))
        a, b = self.number(left), self.number(right)
        result = super().binary(op, Scalar(_F, a.slot), Scalar(_F, b.slot))
        # Keep every possible integer result strictly inside the range
        # where adjacent integers remain distinct. Reject NaN and infinity.
        bound = self.floating(float(1 << 53))
        absolute = self.temp(_F)
        p = self.p
        p.emit(st.ST_FABS, result.slot, dst=absolute.slot)
        p.emit(st.ST_BR_FLT, absolute.slot, bound.slot, target=len(p.rows) + 2)
        p.emit(st.ST_DEOPT)
        return Scalar(_NUMBER, result.slot)

    def field_store(self, obj, name, value):
        if name in self.p.mixed:
            value = self.number(value)
        super().field_store(obj, name, value)

    def expr(self, node, expected=None):
        p = self.p
        if (isinstance(node, ast.Attribute) and node.attr in p.offsets
                and node.attr not in p.class_fields and node.attr not in p.tagged
                and node.attr not in p.kinds):
            # A later constructor can bind this field before the dynamic
            # call. Every subsequent store must agree; absent fields replay.
            p.kinds[node.attr] = _REF
        if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)
                and isinstance(self.env.get(node.value.id), dict)):
            table = self.env[node.value.id]
            index = _scalar(self.expr(node.slice), _I)
            result = self.temp(_REF)
            exits = []
            for key, item in table.items():
                skip = p.emit(st.ST_BR_INE, index.slot, p.slot(key))
                p.emit(st.ST_MOV, item.slot, dst=result.slot)
                exits.append(p.emit(st.ST_JMP))
                p.patch(skip)
            p.emit(st.ST_DEOPT)
            for row in exits:
                p.patch(row)
            return result
        return super().expr(node, expected)

    def statement(self, stmt):
        if (self.fn and isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name) and isinstance(stmt.value, ast.Dict)):
            name = stmt.targets[0].id
            require(stmt in self.fn.body and name in self.facts.stores
                    and _scalar(self.env.get(name)).kind is None
                    and not self.exits and 1 <= len(stmt.value.keys) <= 32)
            items = {}
            for key, node in zip(stmt.value.keys, stmt.value.values):
                require(isinstance(key, ast.Constant) and type(key.value) is int)
                value = _scalar(self.expr(node), _REF)
                dst = self.p.cell(_REF, self.owned)
                self.p.emit(st.ST_MOV, value.slot, dst=dst.slot)
                items[key.value] = dst
            self.env[name] = items
            return False
        return super().statement(stmt)


def _bits(mask):
    while mask:
        low = mask & -mask
        yield low.bit_length() - 1
        mask ^= low


def _mask(values):
    bits = 0
    for value in values:
        bits |= 1 << _scalar(value).slot
    return bits


def _access(row, pc):
    """Read mask, write mask and successors for an ordinary row."""
    op, a, b, dst, bits, target = row
    a, b, dst = 1 << (a // 8), 1 << (b // 8), 1 << (dst // 8)
    step = (pc + 1,)
    if op in st._PURE_UNARY:
        return a, dst, step
    if op in st._PURE_BINARY or op == st.ST_ARR_LOAD:
        return a | b, dst, step
    if op in (st.ST_CONST_I64, st.ST_CONST_F64):
        return 0, dst, step
    if st.ST_BR_ILT <= op <= st.ST_BR_FGE:
        return a | b, 0, (*step, target)
    if op == st.ST_JMP:
        return 0, 0, (target,)
    if op == st.ST_DEOPT:
        return 0, 0, ()
    if op == st.ST_RET_NONE:
        return sum(1 << slot for slot in {item[1] for item in bits if type(item) is tuple}), 0, ()
    if op in (st.ST_INIT_FILL, st.ST_ARR_STORE):
        return a | b | dst, 0, step
    if op == st.ST_CALL_HELPER and bits == st.ST_HELPER_LOCAL_APPEND:
        return a | b, 0, step
    if op == st.ST_CALL_HELPER:
        from . import _stencil_compile as sc
        if bits in (sc.ST_NATIVE_TUPLE_INT, sc.ST_NATIVE_TUPLE_NESTED, sc.ST_NATIVE_TUPLE_FINISH):
            return a | b, dst, step
    if op in (st.ST_RANGE_NEXT, st.ST_RANGE_STEP_NEXT):
        # The cursor and item may be unchanged on the exhausted edge.
        return a | b, a | dst, (*step, target)
    raise Decline


class Storage:
    """Color private temporaries across a nonrecursive graph of shared bodies.

    Summarize calls bottom up. A value live across a call must survive
    every nested write, even if a different caller uses a different set
    of locals. Mutable module and class cells and implicit buffer words
    retain distinct locations throughout.
    """
    def __init__(self, p):
        self.p = p
        fixed = {p.fuel, *p.constants.values(), *getattr(p, 'pinned', ())}
        self.access = getattr(p, 'access', _access)
        for env in [p.globals, *(cls.fields for cls in p.tags)]:
            fixed.update(v.slot for v in env.values() if type(v) is Scalar)
        for base in p.buffers:
            fixed.update((base, base + 1))
        for op, a, b, dst, bits, target in p.rows:
            if op in (st.ST_RANGE_NEXT, st.ST_RANGE_STEP_NEXT):
                fixed.update((a // 8, dst // 8))
                if op == st.ST_RANGE_STEP_NEXT:
                    fixed.add(a // 8 + 1)
        require(len(fixed) < st.STENCIL_MAX_SLOTS)
        self.fixed = sorted(fixed)
        self.private = ~sum(1 << s for s in fixed)
        self.conflicts = [0] * p.words
        self.preferred = [0] * p.words
        self.summary = {}
        self.drop = set()
        self.index = {id(row): pc for pc, row in enumerate(p.rows)}

    def conflict(self, writes, live):
        if not writes or not live:
            return
        # The matrix is symmetric. Strip the high bit so that remaining
        # operations work on progressively smaller integers.
        conflicts = self.conflicts
        for mask, neighbors in ((writes, live), (live, writes)):
            while mask:
                slot = mask.bit_length() - 1
                conflicts[slot] |= neighbors
                mask ^= 1 << slot

    def analyze(self, body, entry=0):
        p = self.p
        entry = body.entry if body else entry
        end = self.index[id(body.exit)] if body else None
        site = 1 << body.site if body and len(body.returns) > 1 else 0
        result = _mask(graph._values(body.result)) if body else 0
        pending = [entry]
        rows = {}
        previous = {}
        clobbers = site
        while pending:
            pc = pending.pop()
            if pc in rows:
                continue
            touched = 0
            if pc == end:
                read, write, edges = result | site, 0, ()
            elif pc in p.edges:
                callee, continuation = p.edges[pc]
                require(callee in self.summary)
                read, write, touched = self.summary[callee]
                edges = (continuation,)
                if len(callee.returns) == 1:
                    self.drop.add(pc)
            else:
                read, write, edges = self.access(p.rows[pc], pc)
            for successor in edges:
                previous.setdefault(successor, []).append(pc)
                pending.append(successor)
            rows[pc] = read & self.private, write & self.private, edges, touched
            clobbers |= write | touched

        live = dict.fromkeys(rows, 0)
        pending = list(rows)
        while pending:
            pc = pending.pop()
            read, write, edges, _ = rows[pc]
            before = read
            for nxt in edges:
                before |= live[nxt] & ~write
            if before != live[pc]:
                live[pc] = before
                pending.extend(previous.get(pc, ()))
        inputs = _mask(body.inputs) if body else 0
        require(not live[entry] & ~(inputs | site))
        self.conflict(inputs | site, inputs | site)
        for pc, (_, write, edges, touched) in rows.items():
            if write or touched:
                after = 0
                for nxt in edges:
                    after |= live[nxt]
                if touched:
                    self.conflict(touched, after & ~write)
                self.conflict(write, after)
            if p.rows[pc][0] == st.ST_MOV:
                src, dst = p.rows[pc][1] // 8, p.rows[pc][3] // 8
                self.preferred[src] |= 1 << dst
                self.preferred[dst] |= 1 << src
        self.summary[body] = inputs, result, clobbers & self.private

    def assign(self):
        p = self.p
        # SharedBody records each continuation after lowering its callees.
        # The first occurrence of each body is thus in postorder.
        for body, _ in p.edges.values():
            if body not in self.summary:
                self.analyze(body)
        self.analyze(None)
        for start in getattr(p, 'frame_entries', ()):
            self.analyze(None, start)
        colors = {slot: i for i, slot in enumerate(self.fixed)}
        # A physical slot is legal iff its occupants are disjoint from
        # this value's live conflicts. Fixed locations are never candidates.
        first = len(self.fixed)
        limit = st.STENCIL_MAX_SLOTS
        occupants = [0] * limit
        for slot in sorted(range(p.words), key=lambda i: -self.conflicts[i].bit_count()):
            if slot in colors:
                continue
            conflicts = self.conflicts[slot]
            index = first
            for other in _bits(self.preferred[slot]):
                target = colors.get(other, -1)
                if target >= first and not occupants[target] & conflicts:
                    index = target
                    break
            while index < limit and occupants[index] & conflicts:
                index += 1
            require(index < limit)
            occupants[index] |= 1 << slot
            colors[slot] = index
        return colors
