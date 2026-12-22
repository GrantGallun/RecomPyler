# CPython yield-from close test with an offset range and observed first value.
def window(start):
    yield from range(start, start + 3)


def peek(n):
    total = 0
    for i in range(n):
        items = window(i)
        item = next(items)
        items.close()
        total += item
    return total


print(peek(42000))
