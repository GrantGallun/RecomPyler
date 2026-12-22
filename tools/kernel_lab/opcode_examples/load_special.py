# CPython Lib/ensurepip/__init__.py _get_pip_version. Isolate the
# nullcontext branch for a borrowed value with no resource cleanup.
class Borrowed:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self.value

    def __exit__(self, kind, value, tb):
        pass


def checksum(n):
    total = 0
    for i in range(n):
        with Borrowed(i) as item:
            total += item
    return total


print(checksum(80000))
