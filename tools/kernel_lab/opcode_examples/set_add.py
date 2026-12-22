# CPython 3.14.4 Lib/idlelib/multicall.py, expand_substates.
# Count distinct modifier combinations before IDLE sorts them.
def substate_count(n):
    states = range(n)
    total = 0
    for state in states:
        total += len({state & x for x in states})
    return total


print(substate_count(1024))
