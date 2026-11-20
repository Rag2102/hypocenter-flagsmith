#!/usr/bin/env bash
# Wait until a URL answers 2xx (default 120 s): scripts/wait-for.sh http://localhost:8090/api/health [seconds]
url="$1"; limit="${2:-120}"
for _ in $(seq 1 $((limit / 2))); do
  curl -sf -o /dev/null "$url" && exit 0
  sleep 2
done
echo "no answer from $url after ${limit}s" >&2
exit 1
