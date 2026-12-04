import threading
import time

totals = []


def load():
    time.sleep(0.2)  # the real ledger comes from a slow network share
    with open("ledger.txt") as f:
        totals.append(sum(int(x) for x in f.read().split()))


def main():
    worker = threading.Thread(target=load)
    worker.start()
    print(totals[0] if totals else 0)


if __name__ == "__main__":
    main()
