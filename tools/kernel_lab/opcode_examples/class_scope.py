# CPython Lib/ctypes/__init__.py CFUNCTYPE copies enclosing values into
# a class namespace. Isolate the numeric flags of a generated descriptor.
def describe(flags):
    class Spec:
        _flags_ = flags
        mode = _flags_ & 3
    return Spec.mode + Spec._flags_


def aggregate(n):
    result = 0
    for i in range(n):
        result += describe(i)
    return result


print(aggregate(6000))
