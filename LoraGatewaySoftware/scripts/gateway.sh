#!/bin/sh
set -eu
task_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$task_root"
mode=${1:-}
case "$mode" in
  mock)
    shift
    exec docker compose --env-file .env -f compose.yaml "$@"
    ;;
  hardware)
    shift
    exec docker compose --env-file .env --env-file .env.hardware \
      -f compose.yaml -f compose.hardware.yaml "$@"
    ;;
  *)
    echo "Usage: sh scripts/gateway.sh mock|hardware <compose arguments>" >&2
    exit 2
    ;;
esac
