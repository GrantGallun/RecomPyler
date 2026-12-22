# Missing-key sentinel in the abstract mapping, consumed by its caller.
def missing(n):
    misses = 0
    for key in range(n):
        try:
            if key % 4:
                raise KeyError
        except LookupError:
            misses += 1
    return misses


print(missing(60000))
