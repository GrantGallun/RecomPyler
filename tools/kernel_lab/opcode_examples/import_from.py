# random.expovariate with deterministic uniform samples.
from math import log as _log


def exponential(n):
    total = 0.0
    for i in range(n):
        u = (i % 100) / 100.0
        total += -_log(1.0 - u)
    return total


print(exponential(50000))
