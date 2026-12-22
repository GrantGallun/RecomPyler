# CPython Lib/functools.py, _make_key uses hashable positional argument tuples.
# Isolate positional call expansion as in the functools cache wrapper.
def distance_squared(x, y):
    return x * x + y * y


def collect(n):
    total = 0
    for i in range(n):
        args = (i, i - 1)
        total += distance_squared(*args)
    return total


print(collect(120000))
