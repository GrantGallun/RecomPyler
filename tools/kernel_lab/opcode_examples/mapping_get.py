# Mapping.get with the mapping's missing-key path inlined.
def lookup(n):
    data = {0: 7, 1: 3, 2: 11}
    total = 0
    for i in range(n):
        key = i % 5
        try:
            if key not in data:
                raise KeyError(key)
            total += data[key]
        except KeyError:
            total -= 1
    return total


print(lookup(80000))
