# CPython 3.14.4 Lib/traceback.py, StackSummary.format_frame_summary.
# Count distinct boundary lines across varying single- and multi-line spans.
def boundary_count(n):
    total = 0
    for i in range(n):
        all_lines = range(1 + i % 32)
        significant_lines = {0, len(all_lines) - 1}
        total += len(significant_lines)
    return total


print(boundary_count(120000))
