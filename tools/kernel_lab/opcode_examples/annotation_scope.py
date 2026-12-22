# CPython Lib/_colorize.py Theme defines a collection of typed fields.
# Isolate the count and a type check on the lazy annotation dictionary.
def width():
    class Theme:
        foreground: int
        background: int
        enabled: bool
    if Theme.__annotations__["enabled"] is bool:
        return len(Theme.__annotations__)
    return 0


def count(n):
    total = 0
    for i in range(n):
        total += width()
    return total


print(count(5000))
