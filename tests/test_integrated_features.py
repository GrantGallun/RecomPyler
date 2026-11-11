"""Regression checks for interactions between the merged coverage tracks."""
import types
import pytest
from recompyler.heap import lift_region


def keyword_helper(value, *, offset=2):
    return value + offset


module = types.ModuleType("integration_helpers")
module.keyword_helper = keyword_helper


def module_keyword_call(value):
    return module.keyword_helper(value, offset=7)


def conditional_values(flag):
    if flag:
        value = 5
    yield value


def consume_conditional(flags):
    result = []
    for flag in flags:
        for value in conditional_values(flag):
            result.append(value)
    return result


def variadic_values(first, *rest):
    yield rest


def consume_variadic():
    result = []
    for item in variadic_values(1, 2):
        result.append(item)
    return result


def recursive_values(n):
    if n:
        yield n
        yield from recursive_values(n - 1)


def consume_recursive(n):
    return sum(recursive_values(n))


def test_module_call_preserves_keywords():
    assert lift_region(module_keyword_call).attempt((3,)) == (True, 10)


def test_generator_unbound_read_preserves_exception():
    for flags in ([False], [True, False]):
        region = lift_region(consume_conditional)
        assert region.attempt((flags,))[0] is False
        with pytest.raises(UnboundLocalError):
            region(flags)


def test_generator_variadic_binding_preserves_tuple():
    region = lift_region(consume_variadic)
    assert region() == [(2,)]


def test_recursive_generator_collecting_call():
    assert lift_region(recursive_values).attempt((4,)) == (True, [4, 3, 2, 1])
    assert lift_region(consume_recursive)(4) == 10


def test_generator_entry_preserves_keyword_interface():
    assert lift_region(conditional_values).attempt((), {"flag": True}) == (True, [5])


_PICKLE_EFFECTS = []


class ReduceHook:
    def __init__(self):
        self.value = 3

    def __reduce__(self):
        _PICKLE_EFFECTS.append("reduce")
        return ReduceHook, ()


class ReduceExHook:
    def __init__(self):
        self.value = 3

    def __reduce_ex__(self, protocol):
        _PICKLE_EFFECTS.append("reduce_ex")
        return ReduceExHook, ()


class StateHook:
    def __init__(self):
        self.value = 3

    def __getstate__(self):
        _PICKLE_EFFECTS.append("getstate")
        return self.__dict__

    def __setstate__(self, state):
        _PICKLE_EFFECTS.append("setstate")
        self.__dict__.update(state)


class SetStateHook:
    def __init__(self):
        self.value = 3

    def __setstate__(self, state):
        _PICKLE_EFFECTS.append("setstate")
        self.__dict__.update(state)


class PlainCopy:
    def __init__(self, value):
        self.value = value


@pytest.mark.parametrize("kind", [ReduceHook, ReduceExHook, StateHook, SetStateHook])
def test_copy_optimization_does_not_run_nested_pickle_hooks(kind):
    from recompyler.profiler import _Copies
    _PICKLE_EFFECTS.clear()
    original = (PlainCopy({"nested": [kind()]}),)
    copier = _Copies(original)
    assert _PICKLE_EFFECTS == []
    assert copier.blob is None
    copied = copier(original)
    assert _PICKLE_EFFECTS == []
    assert copied[0].value["nested"][0].value == 3
    assert copied[0] is not original[0]


def test_plain_copy_optimization_preserves_cycles_and_aliases():
    from recompyler.profiler import _Copies
    obj = PlainCopy([])
    obj.value.extend([obj, obj])
    arguments = (obj,)
    copier = _Copies(arguments)
    assert copier.blob is not None
    copied = copier(arguments)[0]
    assert copied is not obj
    assert copied.value[0] is copied
    assert copied.value[1] is copied
