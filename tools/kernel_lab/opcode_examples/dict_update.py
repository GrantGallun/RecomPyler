# CPython Lib/logging/__init__.py, LoggerAdapter.process with merge_extra.
# Combine default and per-event numeric logging fields, then read the result.
def collect(n):
    extra = {"host": 6, "attempt": 0}
    total = 0
    for i in range(n):
        event = {"attempt": i % 4, "task": i}
        fields = {**extra, **event}
        total += fields["attempt"] + fields["task"] + fields["host"]
    return total


print(collect(80000))
