"""Lower straight-line NumPy loop bodies to reusable buffer operations.

Each assignment is an expression tree. A named result must survive the last
iteration, even when its final use inside the loop was much earlier. Reserve
those slots and recycle only anonymous temporaries after their last read.
"""
from collections import namedtuple

_UNARY = frozenset(("sin", "cos", "tanh", "sqrt", "square", "exp", "log",
                    "log1p", "expm1", "negative", "absolute", "abs", "fabs",
                    "rint", "floor", "ceil", "trunc", "reciprocal"))
_BINARY = frozenset(("add", "subtract", "multiply", "divide", "true_divide", "maximum", "minimum"))
ALIASES = {"abs": "absolute", "true_divide": "divide"}
_FUNCTIONS = _UNARY | _BINARY
_OPERATORS = {"+": "add", "-": "subtract", "*": "multiply", "/": "divide"}
_LOADS = {"LOAD_FAST", "LOAD_FAST_BORROW", "LOAD_FAST_CHECK", "LOAD_NAME"}
_PAIRS = {"LOAD_FAST_LOAD_FAST", "LOAD_FAST_BORROW_LOAD_FAST_BORROW"}

# Slots start with all named outputs, followed by immutable inputs, then
# temporary buffers. Operations are (ufunc name, input slot tuple, output).
Program = namedtuple("Program", "outputs bindings calls operations buffers")


def _schedule(statements, calls):
    outputs = tuple(dict.fromkeys(target for target, _ in statements))
    slots = {("local", key): i for i, key in enumerate(outputs)}
    # None marks a local initialized before its first read on every iteration.
    bindings = [None] * len(outputs)
    assigned = set()
    for target, tree in statements:
        for _, args in tree:
            for ref in args:
                if ref[0] == "temp":
                    continue
                if ref not in slots:
                    slots[ref] = len(bindings)
                    bindings.append(ref)
                elif ref[0] == "local" and ref[1] not in assigned:
                    bindings[slots[ref]] = ref
        assigned.add(target)
    if not any(bindings[:len(outputs)]):
        return None  # No loop-carried array.

    operations = []
    free = []
    count = len(bindings)
    for target, tree in statements:
        out = slots["local", target]
        # Once the incoming target is dead it can hold an intermediate for
        # this same assignment. A tree never duplicates anonymous operands.
        last = max((i for i, (_, args) in enumerate(tree) if ("local", target) in args),
                   default=-1)
        for i, (fn, args) in enumerate(tree):
            src = tuple(slots[ref] for ref in args)
            for ref, slot in zip(args, src):
                if ref[0] == "temp" and slot != out:
                    free.append(slot)
            if i == len(tree) - 1 or i == last:
                dest = out
            elif free:
                dest = free.pop()
            else:
                dest = count
                count += 1
            slots["temp", i] = dest
            operations.append((fn, src, dest))
    return Program(outputs, tuple(bindings), tuple(calls), tuple(operations), count - len(bindings))


def lower(body, index):
    """Accept only direct loads, pure numeric operators and positional ufuncs."""
    stack, tree, statements = [], [], []
    calls = set()
    written = set()

    def emit(name, arity):
        args = tuple(stack[-arity:])
        if len(args) != arity or any(a[0] == "call" for a in args):
            raise ValueError("invalid expression")
        del stack[-arity:]
        stack.append(("temp", len(tree)))
        tree.append((name, args))

    for pos, op in enumerate(body):
        kind, value = op.opname, op.argval
        if kind in _LOADS:
            stack.append(("local", value))
        elif kind in _PAIRS:
            stack.extend(("local", key) for key in value)
        elif kind == "LOAD_GLOBAL" and not op.arg & 1:
            stack.append(("global", value))
        elif kind in ("LOAD_CONST", "LOAD_SMALL_INT") and type(value) in (float, int):
            # Keep different occurrences of 0.0 and -0.0 distinct.
            stack.append(("constant", value, pos))
        elif kind == "LOAD_ATTR":
            base = stack.pop()
            if (base[0] not in ("global", "local") or value not in _FUNCTIONS
                    or (not op.arg & 1 and body[pos + 1].opname != "PUSH_NULL")):
                return
            calls.add((base, value))
            stack.append(("call", value))
        elif kind == "PUSH_NULL" and body[pos - 1].opname == "LOAD_ATTR":
            continue
        elif kind == "CALL" and op.arg in (1, 2):
            tag, name = stack.pop(-op.arg - 1)
            if tag != "call" or name not in (_UNARY if op.arg == 1 else _BINARY):
                return
            emit(ALIASES.get(name, name), op.arg)
        elif kind == "BINARY_OP" and op.argrepr in _OPERATORS:
            emit(_OPERATORS[op.argrepr], 2)
        elif kind == "BINARY_OP" and op.argrepr == "**":
            exponent = stack.pop()
            if exponent[0] != "constant" or type(exponent[1]) is not int or exponent[1] != 2:
                return
            emit("square", 1)
        elif kind == "UNARY_NEGATIVE":
            emit("negative", 1)
        elif kind in ("STORE_FAST", "STORE_NAME"):
            if (not tree or stack != [("temp", len(tree) - 1)]
                    or value in ("range", index)):
                return
            written.add(value)
            statements.append((value, tree))
            stack.clear()
            tree = []
        else:
            return
    if (stack or not statements or len(written) > 8
            or sum(len(t) for _, t in statements) > 32
            or any(ref[1] in written or ref[1] == index for ref, _ in calls)):
        return
    program = _schedule(statements, calls)
    if program and ("local", index) not in program.bindings:
        return program
