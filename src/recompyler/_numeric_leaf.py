"""Compile numeric return paths of a recursive function. All other paths replay."""
from . import _stencil_ops as st
from ._scalar_region import ScalarBuilder, Decline, require, I, F

# Each binding is a field on an earlier owner, a scalar projection, or a
# guarded dependency. Negative owner indices denote positional arguments.
FIELD, DOUBLE, BOOLEAN, LENGTH, FIRST_EQUAL, GLOBAL, SQRT, LEN = range(8)


class Leaf(ScalarBuilder):
    def __init__(self, code):
        super().__init__(code)
        self.bindings = {}
        self.borrowed = set()

    def bind(self, op, owner, name=0):
        key = op, owner, name
        if key not in self.bindings:
            require(len(self.bindings) < 32)
            dest = self.slot() if DOUBLE <= op <= GLOBAL else 0
            self.bindings[key] = len(self.bindings), dest
        ref, dest = self.bindings[key]
        return ref if op == FIELD else dest

    def number(self, value):
        kind, src = value
        if kind == "owner":
            return F, self.bind(DOUBLE, src)
        if kind == "global":
            return F, self.bind(GLOBAL, 0, src)
        require(kind in (I, F))
        return value

    def lower_path(self, ops):
        stack, pending, defined = [], {}, set()
        assignments = {}
        for _, op, _, val in ops:
            if op == "BUILD_TUPLE":
                break
            if op == "STORE_FAST":
                assignments[val] = assignments.get(val, 0) + 1
        returned = None
        reachable = True
        for pc, op, arg, val in ops:
            if pc in pending:
                defined, reachable = self.join(pending.pop(pc), stack, defined, reachable)
            if not reachable or op == "NOP":
                continue
            if op == "LOAD_FAST":
                local = self.code.co_varnames.index(val)
                if local < self.code.co_argcount:
                    stack.append(("owner", -1-local))
                else:
                    require(val in defined)
                    stack.append(self.locals[val])
            elif op == "STORE_FAST":
                require(self.code.co_varnames.index(val) >= self.code.co_argcount and len(stack) == 1)
                kind, src = self.number(stack.pop())
                # A result assigned once needs no intermediate copy.
                if assignments[val] == 1 and src in self.fresh and src not in self.borrowed:
                    self.locals[val] = kind, src
                    defined.add(val)
                    continue
                if val not in self.locals:
                    self.locals[val] = kind, self.slot()
                tag, dst = self.locals[val]
                require(tag == kind)
                if src not in self.fresh:
                    self.borrowed.add(dst)
                self.emit(st.ST_MOV, sa=src, sd=dst)
                # A reassigned local is mutable storage, not a fresh result.
                defined.add(val)
            elif op == "LOAD_CONST":
                if type(val) is tuple:
                    stack.append(("literal", arg))
                else:
                    stack.append(self.constant(val))
            elif op == "LOAD_GLOBAL":
                if arg & 1:
                    require(val == "len")
                    self.bind(LEN, 0, arg >> 1)
                    stack.append(("len", None))
                else:
                    stack.append(("global", arg >> 1))
            elif op == "LOAD_ATTR":
                kind, src = stack.pop()
                require(not arg & 1)
                if kind == "global":
                    require(val == "sqrt")
                    self.bind(SQRT, src, arg >> 1)
                    stack.append(("sqrt", None))
                else:
                    require(kind == "owner")
                    stack.append(("owner", self.bind(FIELD, src, arg >> 1)))
            elif op == "PUSH_NULL":
                require(stack[-1][0] == "sqrt")
            elif op == "CALL":
                value = stack.pop()
                call, _ = stack.pop()
                require(arg == 1)
                if call == "len":
                    require(value[0] == "owner")
                    stack.append((I, self.bind(LENGTH, value[1])))
                else:
                    require(call == "sqrt")
                    dst = self.slot()
                    self.emit(st.ST_FSQRT, sa=self.convert(value), sd=dst)
                    self.fresh.add(dst)
                    stack.append((F, dst))
            elif op == "BINARY_OP":
                y, x = stack.pop(), stack.pop()
                if arg == 26:
                    require(x[0] == "owner" and y == self.constant(0))
                    stack.append(("first", x[1]))
                else:
                    item = self.binary(arg, x, y)
                    self.fresh.add(item[1])
                    stack.append(item)
            elif op == "COMPARE_OP":
                y, x = stack.pop(), stack.pop()
                require(val in st._I_CMP)
                if x[0] == "first":
                    require(y[0] == "owner" and y[1] < 0 and val == "==")
                    test = self.bind(FIRST_EQUAL, x[1], -y[1]-1)
                    stack.append(("flag", test))
                else:
                    stack.append(("compare", val, self.number(x), self.number(y)))
            elif op in ("POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE"):
                truth = op == "POP_JUMP_IF_TRUE"
                test = stack.pop()
                require(val > pc and not stack)
                if test[0] in ("owner", "flag"):
                    src = test[1] if test[0] == "flag" else self.bind(BOOLEAN, test[1])
                    jump = self.branch_zero(src, truth)
                else:
                    jump = self.branch(test, truth)
                pending.setdefault(val, []).append((jump, defined.copy()))
            elif op == "BUILD_TUPLE":
                require(arg == 2 and len(stack) == 2)
                require(all(k == F and s in self.fresh and s not in self.borrowed for k, s in stack))
                require(stack[0] != stack[1])
                stack[:] = [("pair", (stack[0][1], stack[1][1]))]
            elif op == "RETURN_VALUE":
                require(len(stack) == 1)
                kind, value = stack.pop()
                if kind == "pair":
                    self.emit(st.ST_MOV, sa=value[0], sd=2)
                    self.emit(st.ST_MOV, sa=value[1], sd=3)
                    self.emit(st.ST_RET_NONE)
                    returned = pc
                    break
                self.emit(st.ST_DEOPT)
                reachable = False
            else:
                raise Decline
        require(returned is not None and self.bindings)
        for target, incoming in pending.items():
            require(target > returned)
            for jump, _ in incoming:
                jump[5] = len(self.rows)
        self.emit(st.ST_DEOPT)
        instrs = self.finish()
        bindings = tuple((*key, slot) for key, (_, slot) in self.bindings.items())
        return self.next, instrs, bindings, returned//2


def compile_leaf(fn, plan=None):
    code = fn.__code__
    if (code.co_flags & 0x2ac or code.co_cellvars or code.co_freevars or code.co_exceptiontable
            or code.co_kwonlyargcount or code.co_argcount > 16 or len(code.co_code) > 2048):
        return
    try:
        if plan is None:
            return Leaf(code).lower_path(st._expand_bytecode(code)[0])
        if plan.leaf is None:
            # The schedule contains only opcodes, constants and slot indices.
            # Installation resolves this job's classes, fields and globals.
            plan.leaf = Leaf(code).lower_path(plan.decode(code)[0])
        return plan.leaf
    except (Decline, KeyError, IndexError, ValueError):
        return
