# CPython Lib/ctypes/__init__.py CFUNCTYPE creates a class on a cache miss.
# Isolate creating a descriptor and reading one constant numeric field.
def descriptor():
    class Flags:
        mode = 4
        mask = mode - 1
    return Flags.mask


def count(n):
    result = 0
    for i in range(n):
        result += descriptor()
    return result


print(count(6000))
