# CPython Lib/statistics.py, _ss. Compute squared deviations around two
# centers using one captured local with a new value for the second reduction.
def deviations(n):
    center = n // 2
    a = sum((x - center) * (x - center) for x in range(n))
    center = 0
    b = sum((x - center) * (x - center) for x in range(n))
    return a, b


print(deviations(80000))
