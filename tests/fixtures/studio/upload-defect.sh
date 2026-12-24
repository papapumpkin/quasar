#!/bin/sh
# upload.sh <status>: pretend to upload to a server that always answers <status>.
case "$1" in
  429) attempts=$((1 + 3)) ;;
  5??) attempts=3 ;;
  *) attempts=1 ;;
esac
n=1
while [ "$n" -le "$attempts" ]; do
  echo "attempt $n $1"
  n=$((n + 1))
done
