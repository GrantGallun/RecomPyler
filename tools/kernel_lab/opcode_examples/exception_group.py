# CPython's exception-group loop, with counters for the matched subgroups.
def retries(n):
    total = 0
    for i in range(n):
        try:
            if i % 7 == 0:
                raise ExceptionGroup("batch", [BlockingIOError("io"), ValueError()])
            if i % 3 == 0:
                raise ExceptionGroup("batch", [BlockingIOError("io")])
            total += 1
        except* BlockingIOError:
            total += 2
        except* ValueError:
            total += 4
    return total


print(retries(18000))
