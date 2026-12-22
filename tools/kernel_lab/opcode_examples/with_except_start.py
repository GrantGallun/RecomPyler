# ContextDecorator.inner with a non-suppressing context and inline callback.
class Borrowed:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self.value

    def __exit__(self, kind, value, tb):
        return False


def apply(n):
    total = 0
    for i in range(n):
        try:
            with Borrowed(i) as value:
                if value % 5 == 0:
                    raise ValueError
                total += value
        except ValueError:
            total -= 1
    return total


print(apply(55000))
