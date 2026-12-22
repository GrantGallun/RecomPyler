import dis
from types import CodeType

from recompyler._instruction_stream import instructions


def check(code):
    expected = [(i.offset, i.opname, i.arg, i.argval) for i in dis.get_instructions(code)]
    assert list(instructions(code)) == expected
    for constant in code.co_consts:
        if type(constant) is CodeType:
            check(constant)


def test_resolved_operands_and_jumps():
    check(compile("""
class Example:
    def method(self, x, y):
        super().method(x, y)
        while x < y:
            x, y = y, x
        return [f'{i!r}' for i in range(x) if i != self.n]

async def collect(stream):
    async for item in stream:
        yield item

def outer(a):
    def inner(b):
        return sum(i + a + b for i in range(100))
    return inner
""", "<cases>", "exec"))


def test_extended_indices_and_large_jump():
    body = "".join(f"        v{i} = name{i} + {i + 1000}\n" for i in range(350))
    check(compile("def f(x):\n    if x:\n" + body + "        return v349\n", "<large>", "exec"))
