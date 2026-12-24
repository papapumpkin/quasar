#!/bin/sh
# classify.sh <status>: whether a failed upload is worth another attempt.
case "$1" in
  429 | 5??) echo retry ;;
  *) echo stop ;;
esac
