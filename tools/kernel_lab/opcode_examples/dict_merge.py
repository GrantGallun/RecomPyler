# CPython Lib/functools.py, _lru_cache_wrapper with maxsize=0.
# Isolate the argument forwarding step, including a positional argument.
def price(units, rate, fixed):
    return units * rate + fixed


def invoice(n):
    total = 0
    for i in range(n):
        args = (i,)
        kwds = {"fixed": 7, "rate": 3}
        total += price(*args, **kwds)
    return total


print(invoice(80000))
