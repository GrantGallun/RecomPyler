"""Exercise the actual lift AST on CPython, without loading a native backend.

Only the primitive operations below use ordinary Python semantics. The
production front end supplies all evaluation order, control flow, helper
calls, indexing, and selection of the guarded and general paths.
"""
import ast
from copy import deepcopy
import operator
from random import Random

import pytest

from recompyler import lift


def _python_form(fn):
    unit = lift._Unit()
    entry = unit.function(fn)
    module = ast.fix_missing_locations(ast.Module(body=unit.definitions, type_ignores=[]))

    def primitive(op):
        return lambda status, *args: op(*args)

    operations = {
        "add": operator.add, "nadd": operator.add, "mul": operator.mul,
        "mod": operator.mod, "floordiv": operator.floordiv, "len": len,
        "truth": bool, "compare_lt": operator.lt, "compare_eq": operator.eq,
        "chain_operand": lambda value: value,
        "index": operator.getitem, "getitem": operator.getitem,
        "setitem": operator.setitem, "append": list.append,
        "samelist": lambda owner, values: values,
        "int_domain": lambda x, lo, hi: type(x) is int and lo <= x <= hi,
        "arange": lambda *bounds: list(range(*bounds)),
        "copy": list.copy, "copy_fits": lambda a, b: len(a) == len(b),
        "copy_into": lambda a, b: operator.setitem(a, slice(None), b),
    }
    scope = {"_rc_" + name: primitive(op) for name, op in operations.items()}
    scope["_rc_int64"] = int
    scope.update(unit.constants.values())
    named = {("slice", "::"): list.copy,
             ("method", "append"): lambda owner, args: owner.append(*args),
             ("getattr", "field"): operator.attrgetter("field"),
             ("setattr", "field"): lambda owner, value: setattr(owner, "field", value)}
    for key, alias in unit.names.items():
        scope[alias] = primitive(named[key])
    exec(compile(module, "<lift-differential>", "exec"), scope)
    return scope[entry]


def _observe(fn, args, *, lifted):
    args = deepcopy(args)
    seen = {}

    def snapshot(x):
        # Record aliases across the return value and post-call arguments.
        if type(x) is list:
            if id(x) in seen:
                return "reference", seen[id(x)]
            seen[id(x)] = len(seen)
        if type(x) in (list, tuple):
            return type(x), tuple(map(snapshot, x))
        return type(x), x.hex() if type(x) is float else x

    status = [0]
    try:
        value = fn(status, *args) if lifted else fn(*args)
    except (IndexError, ZeroDivisionError) as exc:
        result = type(exc), str(exc)
    else:
        result = snapshot(value)
    assert not status[0]
    return result, snapshot(args)


def _choose(x, y):
    return x if x < y else -0.0


def _branches(xs, n):
    out = []
    append = out.append
    for x in xs:
        if -2 <= x <= n:
            append(_choose(x, n))
        else:
            append(x % 2 == 0)
    return out


def _edit(xs, ys, i):
    saved = xs[:]
    alias = ys
    alias[i] = xs[-1] if i % 2 else -0.0
    xs[0] += alias[i]
    return saved, xs, alias


def _walk(xs, n):
    alias = xs
    total = 0
    for x in xs:
        total += x
        if len(alias) < n:
            alias.append(total)
        xs = [x]
    return total, alias


def _copies(n, rounds):
    a = list(range(n))
    b = list(range(n))
    total = 0
    for i in range(rounds):
        b = a[:]
        b[-1] = i
        total += a[-1] + b[-1]
    return total


def _comprehension(xs, n):
    x = n
    out = [x * x if x < n else x + 0.5 for x in xs if x % 2]
    return x, out


def _late(xs, n):
    xs[0] = n
    return xs[-1] // n


def _bump(counter):
    counter[0] += 1
    return 0


def _store(a, counter):
    a[_bump(counter)] = counter[0]
    return a[0], counter[0]


def _augment(a, counter):
    a[_bump(counter)] += counter[0]
    return a[0], counter[0]


def _owner(values, counter):
    counter[0] += 1
    return values


def _index_after_rhs(a, counter):
    a[counter[0]] = _bump(counter)
    return a[0], a[1]


def _nested(a, counter):
    _owner(a, counter)[_bump(counter)] += counter[0]
    _owner(a, counter)[1:] = [counter[0]]
    return a, counter


class _Box:
    def __init__(self, field):
        self.field = field


def _attributes(box, counter):
    _owner(box, counter).field = counter[0]
    _owner(box, counter).field += counter[0]
    return box.field, counter[0]


def test_attribute_owner_evaluated_once_per_store():
    transformed = _python_form(_attributes)
    expected, actual = (_Box(9), [0]), (_Box(9), [0])
    assert transformed([0], *actual) == _attributes(*expected)
    assert (actual[0].field, actual[1]) == (expected[0].field, expected[1])


@pytest.mark.parametrize("fn", [_store, _augment, _index_after_rhs, _nested])
def test_assignment_order(fn):
    transformed = _python_form(fn)
    for values in ([9], [], [3, 4, 5]):
        args = (values, [0])
        assert _observe(transformed, args, lifted=True) == _observe(fn, args, lifted=False)


@pytest.mark.parametrize("fn", [_branches, _edit, _walk, _copies, _comprehension, _late])
@pytest.mark.parametrize("seed", [109, 4703, 85001])
def test_seeded_lift_ast(fn, seed):
    transformed = _python_form(fn)
    rng = Random(seed)
    for iteration in range(48):
        n = rng.randrange(-3, 8)
        xs = [rng.choice((True, False, -0.0, 0.25, -3.5, rng.randrange(-8, 9)))
              for _ in range(rng.randrange(9))]
        if fn is _edit:
            args = (xs, xs if iteration % 2 else xs.copy(), n)
        elif fn is _copies:
            args = (n, rng.randrange(5))
        else:
            args = (xs, n)
        expected = _observe(fn, args, lifted=False)
        assert _observe(transformed, args, lifted=True) == expected, (iteration, args)


def test_record_field_budget_precedes_type_registration(monkeypatch):
    monkeypatch.setattr(lift, "_RECORD_TOKENS", {})
    fields = tuple(f"v{i}" for i in range(lift.MAX_SEQUENCE))
    at_limit = type("AtLimit", (), {"__slots__": fields})
    over = type("Over", (at_limit,), {"__slots__": ("extra",)})
    records = lift._Records()
    info = records.register(at_limit)
    assert records.register(at_limit) is info
    assert len(info.fields) == lift.MAX_SEQUENCE
    with pytest.raises(lift.Unsupported, match="field record limit"):
        records.register(over)
    assert records.infos == {at_limit: info}
    assert lift._RECORD_TOKENS == {info.token: info}
