#!/usr/bin/env bash
# End-to-end demo: register four runners, show per-lap stats BEFORE a judge
# correction, correct runner-c, show stats AFTER, then withdraw runner-d's
# manual measurements and show stats again.
#
# Usage:
#   ./examples/try_lap_stats.sh
#   BASE_URL=http://localhost:18080 ./examples/try_lap_stats.sh
#
# A fresh race id is generated for every run, so the script is re-runnable
# against the same server without runner-id clashes.
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8000}"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PAYLOAD_DIR="${DIR}/lap_stats"
RACE="demo-$(date +%s)"

echo "== health =="
curl -fsS "${BASE_URL}/health"
echo
echo "== using race ${RACE} =="

for file in \
  register_a_counted_both \
  register_b_endpoints_vary_same_duration \
  register_c_no_solution \
  register_d_manual
do
  echo
  echo "== register ${file} =="
  curl -fsS -X POST "${BASE_URL}/races/${RACE}/runners" \
    -H 'Content-Type: application/json' \
    --data @"${PAYLOAD_DIR}/${file}.json" \
  | python3 -c 'import json,sys; b=json.load(sys.stdin); print(b["runner_id"], b["status"], [(x["lap"], x["counted"], x["duration_ms"]) for x in b["lap_contributions"]])'
done

show_stats() {
  local title="$1"
  echo
  echo "== ${title} =="
  curl -fsS "${BASE_URL}/races/${RACE}/stats" | python3 "${DIR}/print_stats.py"
}

show_stats "STATISTICS BEFORE CORRECTION"

echo
echo "== judge corrects runner-c whole manual document =="
curl -fsS -X PUT "${BASE_URL}/races/${RACE}/runners/runner-c/manual-times" \
  -H 'Content-Type: application/json' \
  --data @"${PAYLOAD_DIR}/correct_c_manual_lap2.json" \
| python3 -c 'import json,sys; print("correction:", json.load(sys.stdin)["status"])'

show_stats "STATISTICS AFTER CORRECTING runner-c"

echo
echo "== judge withdraws runner-d manual measurements (empty document) =="
curl -fsS -X PUT "${BASE_URL}/races/${RACE}/runners/runner-d/manual-times" \
  -H 'Content-Type: application/json' \
  --data '{}' \
| python3 -c 'import json,sys; print("correction:", json.load(sys.stdin)["status"])'

show_stats "STATISTICS AFTER WITHDRAWING runner-d MANUAL TIMES"

echo
echo "Default single race aliases: POST /runners and GET ${BASE_URL}/stats"
