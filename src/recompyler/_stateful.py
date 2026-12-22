"""Inline a numeric instance method at function entry or a counted loop backedge."""
from _weakref import ref

from . import _stencil_ops as st
from ._scalar_region import ScalarBuilder, Decline, require, I, F

KIND = {I: st.ST_ARG_I64, F: st.ST_ARG_F64, "bool": 3, "array": 4}


class Region(ScalarBuilder):
    def __init__(self, code, cls, method, receiver, index):
        super().__init__(code)
        self.method = method
        self.receiver = receiver
        self.index = index
        self.fields = {}
        self.written = set()
        self.small_only = set()
        self.edges = []
        self.cast = False
        self.hints = {}
        self.inputs = set()
        # Hints never establish a type. Live values must match at each entry.
        for name, value in vars(cls).items():
            if type(name) is str and (type(value) is float or type(value) is bool):
                self.hints[name] = F if type(value) is float else "bool"
        for fn in vars(cls).values():
            if type(fn) is not st.FunctionType or len(fn.__code__.co_code) > 1024:
                continue
            if st.opcode.opmap["STORE_ATTR"] not in fn.__code__.co_code[::2]:
                continue
            ops = st._expand_bytecode(fn.__code__)[0]
            for j, (_, op, _, name) in enumerate(ops):
                if op == "STORE_ATTR" and j >= 2 and ops[j-2][1] == "LOAD_CONST":
                    value = ops[j-2][3]
                    if type(value) is float or type(value) is bool:
                        self.hints[name] = F if type(value) is float else "bool"

    def field(self, name, kind=None):
        if name not in self.fields:
            kind = kind or self.hints.get(name, I)
            self.fields[name] = kind, self.slot(2 if kind == "array" else 1)
        value = self.fields[name]
        require(kind is None or value[0] == kind)
        return value

    def number(self, item):
        if item[0] == "field":
            item = self.field(item[1])
        require(item[0] in (I, F))
        return item

    def binary(self, op, x, y):
        if op == 26:
            require(x[0] == "field" and self.number(y)[0] == I)
            _, base = self.field(x[1], "array")
            dst = self.slot()
            self.emit(st.ST_ARR_LOAD, base, self.number(y)[1], dst)
            return F, dst
        return super().binary(op, x, y)

    def branch(self, cond, truth):
        if cond[0] == "field":
            kind, src = self.field(cond[1])
            require(kind in (I, "bool"))
            return self.branch_zero(src, truth)
        return super().branch(cond, truth)

    def lower(self, ops, header=None):
        # Forward edges join only at an empty stack. Every local has one
        # typed slot. A method local must be defined along every incoming path.
        inner = header is None
        env = {} if inner else self.locals
        receiver = self.method.__code__.co_varnames[0] if inner else self.receiver
        stack, targets, returns = [], {}, []
        defined = set()
        reachable = True
        result = None
        aliases = {}
        for pc, op, arg, val in ops:
            if pc in targets:
                defined, reachable = self.join(targets.pop(pc), stack, defined, reachable)
            if not reachable or op == "NOP":
                continue
            if op == "LOAD_CONST":
                stack.append(self.constant(val))
            elif op == "LOAD_FAST":
                if val == receiver:
                    stack.append(("self", None))
                elif not inner and val == self.index:
                    stack.append((I, 2))
                elif val in aliases:
                    require(val in defined)
                    stack.append(aliases[val])
                else:
                    if inner:
                        require(val in defined)
                    elif val not in defined:
                        self.inputs.add(val)
                    if val not in env:
                        require(not inner)
                        env[val] = self.hints.get(("local", val), I), self.slot()
                    stack.append(env[val])
            elif op == "STORE_FAST":
                require(val != receiver and (inner or val != self.index))
                value = stack.pop()
                if inner and value[0] == "field":
                    # Freeze a scalar read. Only a buffer reference can be
                    # kept as an alias across later mutations of that buffer.
                    if value[1] not in self.mutations:
                        require(val not in env and val not in aliases)
                        aliases[val] = value
                        defined.add(val)
                        continue
                kind, src = self.number(value)
                require(val not in aliases)
                if val not in env:
                    env[val] = kind, self.slot()
                require(env[val][0] == kind)
                self.emit(st.ST_MOV, sa=src, sd=env[val][1])
                defined.add(val)
                if not inner:
                    # Copying a borrowed object into two locals and reboxing
                    # them independently would change Python identity.
                    require(src in self.fresh)
                    if val not in self.outputs:
                        self.outputs[val] = self.slot()
                    self.emit(st.ST_MOV, sa=self.constant(1)[1], sd=self.outputs[val])
            elif op == "LOAD_ATTR":
                require(stack.pop()[0] == "self")
                if inner:
                    require(not arg & 1)
                    stack.append(("field", val))
                else:
                    require(arg & 1 and val == self.name)
                    stack.append(("method", val))
            elif op == "STORE_ATTR":
                require(inner and stack.pop()[0] == "self")
                source = stack.pop()
                require(source[0] != "field")
                kind, src = self.number(source)
                require(kind == I and not stack)
                self.emit(st.ST_MOV, sa=src, sd=self.field(val, kind)[1])
                if src not in self.fresh:
                    self.small_only.add(val)
                self.written.add(val)
                defined.add(("field", val))
            elif op == "STORE_SUBSCR":
                index, array, value = stack.pop(), stack.pop(), stack.pop()
                require(inner and array[0] == "field")
                kind, pos = self.number(index)
                require(kind == I)
                self.emit(st.ST_ARR_STORE, self.field(array[1], "array")[1], pos, self.convert(value))
            elif op == "LOAD_GLOBAL":
                require(inner and val == "float" and arg & 1)
                stack.append(("float", None))
                self.cast = True
            elif op == "CALL":
                if inner:
                    require(arg == 1)
                    value = stack.pop()
                    require(stack.pop()[0] == "float")
                    stack.append((F, self.convert(value)))
                else:
                    require(arg == 0 and stack.pop()[0] == "method")
                    self.calls += 1
                    require(self.calls <= 4)
                    calculated = self.lower(self.body)
                    self.fresh.add(calculated[1])
                    stack.append(calculated)
            elif op == "BINARY_OP":
                y, x = stack.pop(), stack.pop()
                calculated = self.binary(arg, x, y)
                if calculated[0] == F or arg in (0, 5, 10, 13, 18, 23):
                    self.fresh.add(calculated[1])
                stack.append(calculated)
            elif op == "COMPARE_OP":
                y, x = stack.pop(), stack.pop()
                require(val in st._I_CMP)
                stack.append(("compare", val, self.number(x), self.number(y)))
            elif op in ("JUMP_FORWARD", "POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE"):
                require(val > pc)
                if op == "JUMP_FORWARD":
                    row = self.emit(st.ST_JMP)
                    reachable = False
                else:
                    row = self.branch(stack.pop(), op == "POP_JUMP_IF_TRUE")
                require(not stack)
                targets.setdefault(val, []).append((row, defined.copy()))
            elif op == "JUMP_BACKWARD":
                require(not inner and val == header and not stack)
                self.edges.append((pc, self.emit(st.ST_JMP)))
                reachable = False
            elif op == "RETURN_VALUE":
                require(inner and len(stack) == 1 and stack[-1][0] != "field")
                require(all(("field", field) in defined for field in self.mutations))
                kind, src = self.number(stack.pop())
                require(src in self.fresh)
                if result is None:
                    result = kind, self.slot()
                require(kind == result[0])
                self.emit(st.ST_MOV, sa=src, sd=result[1])
                returns.append(self.emit(st.ST_JMP))
                reachable = False
            else:
                raise Decline
        require(not targets and not reachable and not stack)
        for row in returns:
            row[5] = len(self.rows)
        require(not inner or result is not None)
        return result

    def entry(self, ops, fi, end, loc):
        """Prove the first iteration has all inputs and the return is scalar."""
        # Constructor effects are real. On a late miss resume after its call.
        prefix = [ins for ins in ops[:fi] if ins[1] != "NOP"]
        if [op for _, op, _, _ in prefix] != [
                "LOAD_GLOBAL", "LOAD_CONST", "CALL", "STORE_FAST",
                "LOAD_CONST", "STORE_FAST", "LOAD_GLOBAL", "LOAD_FAST", "CALL", "GET_ITER"]:
            return
        factory, arg, call, dest, seed, acc, rng, bound, count, _ = prefix
        names = self.code.co_varnames
        args = names[:self.code.co_argcount+self.code.co_kwonlyargcount]
        total, n = acc[3], bound[3]
        if (not factory[2] & 1 or not rng[2] & 1 or rng[3] != "range" or
                call[2] != 1 or count[2] != 1 or dest[3] != self.receiver or
                type(arg[3]) not in (int, float) or type(seed[3]) not in (int, float) or
                n not in args or len({total, self.receiver, self.index, n}) != 4 or
                any(v in args for v in (total, self.receiver, self.index)) or
                self.inputs != {total} or total not in self.outputs or n in self.outputs):
            return
        # A cast and left-associated arithmetic over the result and bound.
        tail = ops[end+2:]
        cast = tail[0][1] == "LOAD_GLOBAL"
        if cast:
            if (len(tail) < 4 or tail[0][3] != "float" or not tail[0][2] & 1 or
                    tail[2][1:3] != ("CALL", 1)):
                return
            tail = [tail[1], *tail[3:]]
        if (tail[0][1] != "LOAD_FAST" or tail[0][3] != total or
                tail[-1][1] != "RETURN_VALUE" or len(tail) % 2):
            return
        arithmetic = []
        for j in range(1, len(tail)-1, 2):
            rhs, op = tail[j:j+2]
            if op[1] != "BINARY_OP" or op[2] not in (0, 5, 10, 11):
                return
            if rhs[1] == "LOAD_FAST" and rhs[3] == n:
                arithmetic.append((op[2], None))
            elif rhs[1] == "LOAD_CONST" and type(rhs[3]) in (int, float):
                arithmetic.append((op[2], rhs[3]))
            else:
                return
        return (factory[3], arg[3], call[0], dest[0], loc(self.receiver), seed[3], loc(total),
                loc(n), rng[0], ops[fi][0], int(cast), tuple(arithmetic))

    def build(self, ops, fi, end, name):
        method = self.method
        code = method.__code__
        require(code.co_argcount == 1 and not code.co_kwonlyargcount and
                not code.co_flags & 0x2ac and not code.co_freevars and not code.co_cellvars
                and not code.co_exceptiontable and len(code.co_code) <= 1024)
        self.name = name
        self.body = st._expand_bytecode(code)[0]
        self.mutations = {v for _, op, _, v in self.body if op == "STORE_ATTR"}
        self.outputs = {}
        self.calls = 0
        for j in range(1, fi):
            if ops[j][1] == "STORE_FAST" and ops[j-1][1] == "LOAD_CONST" and type(ops[j-1][3]) is float:
                self.hints["local", ops[j][3]] = F
        done = self.emit(st.ST_BR_IGE, 4, 1)
        self.emit(st.ST_POLL_BREAKER)
        self.lower(ops[fi+2:end], ops[fi][0])
        require(1 <= len(self.edges) <= 2 and self.calls and self.outputs and self.fields)
        require(len(self.fields) <= 16 and len(self.locals) <= 16 and
                sum(kind == "array" for kind, _ in self.fields.values()) <= 1)
        for _, row in self.edges:
            row[5] = len(self.rows)
        self.emit(st.ST_IADD, 2, 3, 2)
        self.emit(st.ST_IADD, 4, self.constant(1)[1], 4)
        self.emit(st.ST_JMP, tgt=0)
        done[5] = len(self.rows)
        self.emit(st.ST_RET_NONE)
        instrs = self.finish()
        loc = self.code.co_varnames.index
        extra = tuple((loc(n), KIND[k], slot) for n, (k, slot) in self.locals.items())
        outputs = tuple((loc(n), dirty) for n, dirty in self.outputs.items())
        fields = tuple((n, KIND[k], slot, 2 if n in self.small_only else int(n in self.written))
                       for n, (k, slot) in self.fields.items())
        state = (self.edges[-1][0], loc(self.receiver), name, ref(method), ref(code),
                 fields, outputs, int(self.cast))
        target = next(n for n in self.locals if n in self.outputs)
        kind, slot = self.locals[target]
        region = (self.edges[0][0], ops[fi][3], int(kind == F), self.next, extra, instrs,
                  loc(self.index), loc(target), slot, None, state)
        entry = self.entry(ops, fi, end, loc)
        return region + (entry,) if entry else region


def compile_stateful(fn, plan=None):
    """Use the constructor as a hint only. Guard the live receiver at entry."""
    code = fn.__code__
    if (code.co_flags & 0x2ac or code.co_cellvars or code.co_freevars or code.co_exceptiontable
            or code.co_nlocals > 255 or len(code.co_code) > 2048 or type(fn.__globals__) is not dict):
        return
    ops, offsets, _ = plan.decode(code) if plan is not None else st._expand_bytecode(code)
    if any(type(k) is not str for k in fn.__globals__):
        return
    for fi, (_, op, _, end_pc) in enumerate(ops):
        if op != "FOR_ITER" or not st._direct_range(ops, fi):
            continue
        try:
            end = offsets[end_pc]
            require(ops[fi+1][1] == "STORE_FAST" and ops[end-1][1] == "JUMP_BACKWARD"
                    and ops[end+1][1] == "POP_ITER")
            index = ops[fi+1][3]
            j = next(i for i in range(fi+3, end) if ops[i][1] == "LOAD_ATTR" and ops[i][2] & 1)
            require(ops[j-1][1] == "LOAD_FAST")
            receiver, name = ops[j-1][3], ops[j][3]
            require(receiver != index)
            # Only direct, module-local constructor candidates are inspected.
            classes = [fn.__globals__.get(v) for _, op, _, v in ops[:fi] if op == "LOAD_GLOBAL"]
            for cls in classes:
                if (type(cls) is not type or not cls.__flags__ & (1 << 9)
                        or any(type(k) is not str for k in vars(cls))):
                    continue
                method = vars(cls).get(name)
                if type(method) is st.FunctionType:
                    return Region(code, cls, method, receiver, index).build(ops, fi, end, name)
        except (Decline, IndexError, KeyError, StopIteration, ValueError):
            continue
