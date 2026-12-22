# CPython Lib/argparse.py, ArgumentParser._match_arguments_partial.
# Drop trailing empty argument groups before the next option.
def trim(n):
    total = 0
    for i in range(n):
        result = [1, i % 3, 0, 0]
        while result and not result[-1]:
            del result[-1]
        total += len(result)
    return total


print(trim(100000))
