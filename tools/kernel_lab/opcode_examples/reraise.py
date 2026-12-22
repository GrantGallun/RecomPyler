# FileInput.close always clears pending inputs, even on an I/O error.
def close_all(n):
    total = 0
    for i in range(n):
        pending = 1
        try:
            try:
                if i % 9 == 0:
                    raise OSError("close")
                total += pending
            finally:
                pending = 0
        except OSError:
            total += pending + 2
    return total


print(close_all(80000))
