# PDB completion message integer field validation.
def validate(n):
    total = 0
    for i in range(n):
        match i:
            case int(index):
                total += index % 19
            case _:
                total -= 1
    return total


print(validate(240000))
