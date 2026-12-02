#!/usr/bin/env bash
# One foreground supervisor for two independent processes; no automatic restart.
set -euo pipefail
if [[ $# != 4 || $1 != --activate ]]; then
  echo "Usage: bash scripts/run-social-agents.sh --activate RUN_ID CASTOR_MODEL CHIMERE_MODEL" >&2
  exit 2
fi
root="$(cd "$(dirname "$0")/.." && pwd)"
run="$2"
pid1=""
pid2=""
cleanup() {
  trap - EXIT INT TERM
  if [[ -n $pid1 ]]; then kill "$pid1" 2>/dev/null || true; fi
  if [[ -n $pid2 ]]; then kill "$pid2" 2>/dev/null || true; fi
  wait || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
python3 "$root/scripts/agent-runtime.py" --identity castor --model "$3" --run-id "$run" --activate &
pid1=$!
python3 "$root/scripts/agent-runtime.py" --identity chimere --model "$4" --run-id "$run" --activate &
pid2=$!
# Stop both if either worker exits; operator reviews logs before any resumption.
wait -n "$pid1" "$pid2"
