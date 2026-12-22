# Project interpolation values as in templatelib's type initialization.
def project(n):
    total = 0
    for i in range(n):
        total += t"row {i}: {i % 17!r:>4}".interpolations[1].value
    return total


print(project(48000))
