# PDB completion message coordinates, including a missing-field branch.
def validate(n):
    msg = {"begidx": 1, "endidx": 11}
    total = 0
    for i in range(n):
        msg["endidx"] = i + 1
        match msg:
            case {"reply": value}:
                total -= value
            case {"begidx": start, "endidx": stop}:
                total += stop - start
            case _:
                total -= 1
    return total


print(validate(45000))
