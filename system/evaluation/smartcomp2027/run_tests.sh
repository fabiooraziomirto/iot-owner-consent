#!/bin/bash
# Run the workspace test suites and record the counts used in the paper (results/test-counts.json).
cd "$(dirname "$0")" || exit 1
export LANG=C.UTF-8 LC_ALL=C.UTF-8
h=$(cd workspace/chain && npx hardhat test 2>&1 | tee /tmp/hh.log | grep -oP '^\s+\K[0-9]+(?= passing)'); f=$(grep -oP '^\s+\K[0-9]+(?= failing)' /tmp/hh.log || echo 0)
g=$(cd workspace/gateway && python3 -m pytest -q tests/test_dataplane_guard.py 2>&1 | grep -oP '[0-9]+(?= passed)')
a=$(cd workspace/board_agent && python3 -m pytest -q tests 2>&1 | grep -oP '[0-9]+(?= passed)')
r=$(cd workspace && python3 -m pytest -q relayer/tests 2>&1 | grep -oP '[0-9]+(?= passed)')
python3 - <<PY
import json, subprocess, datetime
json.dump({"hardhat_passing": int("${h:-0}"), "hardhat_failing": int("${f:-0}"), "guard_pytest": int("${g:-0}"), "agent_pytest": int("${a:-0}"), "relayer_pytest": int("${r:-0}"),
           "commit": subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip(), "utc": datetime.datetime.now(datetime.timezone.utc).isoformat()},
          open("results/test-counts.json", "w"), indent=1)
PY
cat results/test-counts.json
