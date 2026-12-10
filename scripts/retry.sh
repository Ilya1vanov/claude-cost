#!/usr/bin/env bash
# Run a command, retrying a failure twice more: 10 s, then 30 s later. For the release workflow's network steps.
#   retry.sh <command> [args...]
set -u
for delay in 10 30 ""; do
  "$@" && exit 0
  status=$?
  [ -n "$delay" ] || exit "$status"
  echo "retry.sh: '$1' failed (exit $status); trying again in ${delay}s" >&2
  sleep "$delay"
done
