# CPython Lib/email/utils.py, parsedate_to_datetime.
# Separate the timezone from ten integer date fields before conversion.
def extract(n):
    total = 0
    for i in range(n):
        parsed_date_tz = [2025, 12, 20, 9, 30, i % 60, 5, 354, 0, i % 12 * 3600]
        *dtuple, tz = parsed_date_tz
        total += dtuple[5] + tz
    return total


print(extract(75000))
