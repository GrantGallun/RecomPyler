# CPython Lib/email/header.py _Accumulator.part_count.
# Count header fragments via list.__len__ on the base class.
class Parts(list):
    def part_count(self):
        return super().__len__()


def checksum(n):
    parts = Parts()
    total = 0
    for i in range(n):
        parts.append(i)
        total += parts.part_count()
    return total


print(checksum(90000))
