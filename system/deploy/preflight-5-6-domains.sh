#!/usr/bin/env bash
# Read-only preflight for extending the testbed to 5-6 domains (Workstream B, IEEE
# IoT-J review "small testbed"). No command in this script modifies the state of domain-a/b/c or of
# any existing container -- only read-only checks (ports, disk, docker daemon, networks/
# containers that could collide with domain-d/e/f). Run it BEFORE generating/starting the new
# domains, and report the outcome to the user before proceeding (explicit constraint: no start without
# confirmation).
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
status=0

echo "== 1. Docker daemon reachable =="
if docker info >/dev/null 2>&1; then
  echo "OK"
else
  echo "FAILED: docker not reachable"; status=1
fi

echo
echo "== 2. Persistent domains currently running (observation only, not touched) =="
docker ps --format '{{.Names}}' 2>/dev/null | grep -E '^domain-[abc]-' | sort || echo "(none found or docker not reachable)"

echo
echo "== 3. Ports required by domain-d/e/f free on the host =="
declare -A PORTS=(
  [domain-d]="11545 11000 11080 11025 4025"
  [domain-e]="12545 12000 12080 12025 5025"
  [domain-f]="13545 13000 13080 13025 6025"
)
for dom in domain-d domain-e domain-f; do
  for p in ${PORTS[$dom]}; do
    if ss -ltn 2>/dev/null | awk '{print $4}' | grep -qE ":${p}\$"; then
      echo "[$dom] CONFLICT: port ${p} already listening on the host"
      status=1
    fi
  done
  echo "[$dom] required ports: ${PORTS[$dom]} -- no conflict detected above = free"
done

echo
echo "== 4. Docker networks s4t-bridge-domain-{d,e,f} (known leftover: domain-d exists since the M18 hot-add, never removed) =="
for dom in domain-d domain-e domain-f; do
  if docker network inspect "s4t-bridge-${dom}" >/dev/null 2>&1; then
    echo "[$dom] network s4t-bridge-${dom} already present (will be reused, idempotent -- check that it is not attached to unexpected containers)"
    docker network inspect "s4t-bridge-${dom}" --format '{{range .Containers}}{{.Name}} {{end}}' 2>/dev/null | sed "s/^/  attached containers: /"
  else
    echo "[$dom] network s4t-bridge-${dom} does not exist yet (will be created at render)"
  fi
done

echo
echo "== 5. Disk space available for new volumes/images =="
df -h / 2>/dev/null | tail -1 | awk '{print "Available on /: " $4 " (" $5 " used)"}'

echo
echo "== 6. RAM/CPU available (context: OOM incident of 2026-09-13 on domain-b under M38 load) =="
free -h 2>/dev/null | awk 'NR==2{print "Free RAM: " $7 " / total " $2}'
uptime 2>/dev/null | awk -F'load average:' '{print "Load average:" $2}'
nproc 2>/dev/null | awk '{print "Available CPUs: " $1}'

echo
echo "== 7. deploy/domain-d/e/f already rendered? =="
for dom in domain-d domain-e domain-f; do
  if [ -d "$SCRIPT_DIR/$dom" ]; then
    echo "[$dom] directory already present ($SCRIPT_DIR/$dom)"
  else
    echo "[$dom] not rendered yet (expected before render-extra-domains.sh)"
  fi
done

echo
if [ "$status" -eq 0 ]; then
  echo "PREFLIGHT OK -- no conflict detected. No modifying action was performed by this script."
else
  echo "PREFLIGHT FAILED -- resolve the conflicts above before proceeding."
fi
exit $status
