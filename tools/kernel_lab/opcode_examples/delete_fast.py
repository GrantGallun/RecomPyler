# CPython Lib/concurrent/futures/_base.py releases each processed item.
# Use completed numeric results to isolate the loop-local cleanup.
def complete(n):
    total = 0
    for result in range(n):
        total += result
        del result
    return total


print(complete(150000))
