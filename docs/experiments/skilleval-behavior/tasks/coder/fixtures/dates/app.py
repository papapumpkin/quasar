import sys

from dates import parse_date_legacy


def days_between(start, end):
    return (parse_date_legacy(end) - parse_date_legacy(start)).days


if __name__ == "__main__":
    print(days_between(sys.argv[1], sys.argv[2]))
