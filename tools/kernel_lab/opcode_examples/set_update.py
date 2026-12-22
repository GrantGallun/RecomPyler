# CPython 3.14.4 Lib/_pyio.py, valid_seek_flags initialization.
# Repeat the construction and test both valid and invalid seek origins.
def accepted(n):
    total = 0
    for i in range(n):
        valid_seek_flags = {0, 1, 2}
        if i % 5 in valid_seek_flags:
            total += 1
    return total


print(accepted(150000))
