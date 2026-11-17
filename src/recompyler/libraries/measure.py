"""Offline whole-program subset selection. No timings or compilation at import."""


def choose_set(members, measure):
    """Bisect a losing set; every returned union has its own whole-program trial.

    At most a linear number of distinct subsets is measured. This deliberately
    finds a useful winner rather than claiming an exponential optimal search.
    ``measure`` must compare fresh processes and return accepted/score evidence.
    """
    members = list(members)
    trials = {}

    def trial(indices):
        if indices not in trials:
            trials[indices] = measure([members[index] for index in indices])
        return trials[indices]

    def select(indices):
        result = trial(indices)
        if result['accepted']:
            return indices, result
        if len(indices) == 1:
            return (), None
        middle = len(indices)//2
        left, left_result = select(indices[:middle])
        right, right_result = select(indices[middle:])
        if not left:
            return right, right_result
        if not right:
            return left, left_result
        combined = left+right
        result = trial(combined)
        if result['accepted']:
            return combined, result
        return (left, left_result) if left_result['score'] >= right_result['score'] else (right, right_result)

    if not members:
        return [], None
    indices, result = select(tuple(range(len(members))))
    return [members[index] for index in indices], result
