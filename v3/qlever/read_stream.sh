#!/bin/bash
# One of QLever's input streams: writes ttl.gz files, uncompressed, to its output. Runs in the index
# container, several at a time, from the index directory; copied there by qlever_service.py.
#
# The streams share the list streams/files.txt: each one takes the next file when it is done with the
# previous one. QLever doesn't read its streams at the same speed, so with a fixed list for each, some
# ended hours before the others.
#
#   streams/next      line of the next file to take
#   streams/done.txt  files read to their end, checked by qlever_service.py after the build
#   streams/failed.txt  what went wrong

fail() {
  echo "$1" >> streams/failed.txt
  echo "ERROR, input stream: $1" >&2
  # not turtle: QLever stops now, instead of indexing without the rest of the data
  printf '\n<<< input stream failed >>>\n'
  exit 1
}

exec 9> streams/lock || fail "can't open streams/lock"
while true; do
  flock 9 || fail "can't lock streams/lock"
  n=$(cat streams/next) && [[ $n =~ ^[0-9]+$ ]] || fail "can't read streams/next"
  echo $((n + 1)) > streams/next || fail "can't write streams/next"
  flock -u 9
  file=$(sed -n "${n}p" streams/files.txt) || fail "can't read streams/files.txt"
  [ -n "$file" ] || exit 0
  zcat "$file" 9>&- || fail "can't read $file"
  echo "$file" >> streams/done.txt || fail "can't write streams/done.txt"
done
