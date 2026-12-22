"""Read the four instruction fields used by the cold compiler.

The fork targets CPython 3.14. Its public co_code is unquickened, so we can
skip inline caches without resolving labels, formatting constants or building
source positions. Keep dis as the reference on other runtimes.
"""
import _imp
import sys

if _imp.is_frozen("_recompyler_opcodes"):
    import _recompyler_opcodes as opcode
else:
    import opcode


_FAST = sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 14)
if _FAST:
    _STEP = tuple(2 + 2 * opcode._inline_cache_entries.get(name, 0)
                  for name in opcode.opname)
    _ARG = frozenset(opcode.hasarg)
    _NAME = frozenset(opcode.hasname)
    _LOCAL = frozenset(opcode.haslocal + opcode.hasfree)
    _JUMP = frozenset(opcode.hasjump + opcode.hasexc)
    _BACK = {"JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT", "END_ASYNC_FOR"}
    _PAIR = {"LOAD_FAST_LOAD_FAST", "LOAD_FAST_BORROW_LOAD_FAST_BORROW",
             "STORE_FAST_LOAD_FAST", "STORE_FAST_STORE_FAST"}


def instructions(code):
    """Yield (byte offset, opname, argument, resolved argument)."""
    if not _FAST:
        import dis
        for ins in dis.get_instructions(code):
            yield ins.offset, ins.opname, ins.arg, ins.argval
        return

    raw = code.co_code
    local = code._varname_from_oparg
    offset = extension = 0
    while offset < len(raw):
        op = raw[offset]
        name = opcode.opname[op]
        following = offset + _STEP[op]
        arg = extension | raw[offset + 1] if op in _ARG else None
        extension = 0
        value = arg
        if name == "EXTENDED_ARG":
            extension = arg << 8
            if extension >= 1 << 31:
                extension -= 1 << 32
        elif name == "LOAD_CONST":
            value = code.co_consts[arg]
        elif op in _LOCAL:
            value = (local(arg >> 4), local(arg & 15)) if name in _PAIR else local(arg)
        elif op in _NAME:
            shift = 1 if name in ("LOAD_GLOBAL", "LOAD_ATTR") else 2 if name == "LOAD_SUPER_ATTR" else 0
            value = code.co_names[arg >> shift]
        elif op in _JUMP:
            value = following + (-2 if name in _BACK else 2) * arg
        elif name == "COMPARE_OP":
            value = opcode.cmp_op[arg >> 5]
        elif name == "CONVERT_VALUE":
            value = (None, str, repr, ascii)[arg]
        yield offset, name, arg, value
        offset = following
