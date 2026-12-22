# Heap._roundup with varying input sizes.
def allocate(n, alignment):
    mask = alignment - 1
    total = 0
    for i in range(n):
        total += (i + mask) & ~mask
    return total


print(allocate(260000, 64))
