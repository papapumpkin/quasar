import argparse


def main():
    parser = argparse.ArgumentParser(prog="tally", description="Count words in files.")
    parser.add_argument("files", nargs="*", help="files to count")
    args = parser.parse_args()
    total = 0
    for name in args.files:
        with open(name) as f:
            total += len(f.read().split())
    print(total)


if __name__ == "__main__":
    main()
