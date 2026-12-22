# Async-generator collection using the synchronous completion driver.
async def values(n):
    for i in range(n):
        yield i % 23


async def collect(n):
    total = 0
    async for value in values(n):
        total += value
    return total


try:
    collect(90000).send(None)
except StopIteration as done:
    print(done.value)
