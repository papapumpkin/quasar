import csv


def total(path):
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    amount = 0
    for i in range(1, len(rows)):
        amount += int(rows[i]["amount"])
    return amount


if __name__ == "__main__":
    print(total("sales.csv"))
