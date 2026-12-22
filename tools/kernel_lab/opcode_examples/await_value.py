# Immediate await wrapper with a known non-suspending coroutine.
async def score(i):
    return i % 13


async def count(n):
    total = 0
    for i in range(n):
        total += await score(i)
    return total


try:
    count(75000).send(None)
except StopIteration as done:
    print(done.value)
