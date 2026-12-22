# CPython Lib/asyncio/staggered.py, staggered_race. Isolate clearing
# captured state after use. Stand in for completed tasks with integer ranks.
def completed(n):
    winner = n // 2
    later = sum(i > winner for i in range(n))
    del winner
    return later


print(completed(120000))
