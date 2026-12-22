import pytest

from test_native_private_protocols import example, plan


@pytest.mark.parametrize("name", ["cleanup_throw", "delegate", "async_for", "await_value"])
def test_immediate(name):
    assert plan(example(name))


@pytest.mark.parametrize("name,before,after", [
    ("cleanup_throw", "+ 3", "- 3"),
    ("cleanup_throw", "items.close()", "items.throw(ValueError)"),
    ("cleanup_throw", "items.close()", "alias = items\n        items.close()"),
    ("cleanup_throw", "next(items)", "next(items, 4)"),
    ("delegate", "yield from result", "yield from something(result)"),
    ("delegate", "select(range(n))", "select(range(n)).send(None)"),
    ("async_for", "yield i", "yield await callback(i)"),
    ("async_for", "values(n):\n        total", "other(n):\n        total"),
    ("async_for", "send(None)", "send(5)"),
    ("async_for", "done.value", "done.args"),
    ("await_value", "await score(i)", "await another(i)"),
    ("await_value", "return i", "return await score(i) + i"),
    ("await_value", "score(i):", "score(i, j):"),
])
def test_unsafe(name, before, after):
    try:
        assert not plan(example(name).replace(before, after))
    except ValueError:
        pass
