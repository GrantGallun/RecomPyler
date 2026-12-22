import pytest

from test_native_private_protocols import example, plan


@pytest.mark.parametrize("name", "exception_group mapping_get raise_varargs reraise with_except_start".split())
def test_caught_paths(name):
    assert plan(example(name))


@pytest.mark.parametrize("name,before,after", [
    ("exception_group", "except* BlockingIOError:", "except* TypeError:"),
    ("exception_group", "except* ValueError:", "except* ExceptionGroup:"),
    ("exception_group", "ValueError()", "ValueError(print(i))"),
    ("mapping_get", "except KeyError:", "except KeyError as error:"),
    ("mapping_get", "raise KeyError(key)", "raise KeyError(key) from None"),
    ("mapping_get", "key = i", "KeyError = LookupError\n        key = i"),
    ("mapping_get", "raise KeyError(key)", "raise ValueError"),
    ("mapping_get", "raise KeyError(key)", "raise KeyError(undefined)"),
    ("reraise", "pending = 0", "raise TypeError"),
    ("with_except_start", "return False", "return True"),
])
def test_unsupported_exceptions(name, before, after):
    try:
        assert not plan(example(name).replace(before, after))
    except ValueError:
        pass
