#!/usr/bin/env bash
# Structural safeguard (introduced after the incident of 2026-09-09, see CLAUDE.md section 6/7):
# compares the state of the source code on the host with what is actually present in the Docker
# image of each service that runs it in each domain -- do not trust that "the fix is in the
# source" means "the fix is running". To be run as the first step of every work session
# that touches chain/ or relayer/, and in any case before any idempotency/deploy test.
#
# Deliberately does NOT check hardhat-node: that service never runs scripts from chain/scripts/
# (its CMD is just `npx hardhat node`), so it makes no sense to include it in the comparison -- and it is
# precisely the mistake that caused the chain reset of 2026-09-09 (needless rebuild of an in-memory
# stateful container). See CLAUDE.md section 7 for the explicit constraint.
#
# Always use --no-deps on the verification `docker compose run`: without it, Compose may recreate a
# dependent service whose image turns out to differ in the meantime (same mechanism that
# caused the incident) -- a read-only check must never be able to trigger a recreation.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# service:relative-source-dir -- every service listed here builds from chain/ and actually
# EXECUTES scripts/*.ts (unlike hardhat-node, deliberately excluded above).
CHAIN_SERVICES=("contract-deployer" "owner-auto-approver" "auto-onboard")

# Auto-discovery, not a fixed list: every existing deploy/<domain>/docker-compose.yml is
# included automatically -- introduced for M18 (third domain) so that adding a domain does not
# require remembering to update this script as well (the same class of "source updated,
# runtime forgotten" documented in CLAUDE.md section 6/7).
DOMAINS=()
for f in "$ROOT_DIR"/deploy/domain-*/docker-compose.yml; do
  [ -f "$f" ] || continue
  DOMAINS+=("$(basename "$(dirname "$f")")")
done

status=0

# Emits "basename<TAB>content-md5" for every .ts/.sol under scripts/ and contracts/ of a given
# root, one line per file, sorted by basename -- used identically on host and container so
# the comparison is by content, never by path (which differs by construction: chain/scripts/...
# on the host versus /app/scripts/... in the container, even with identical content).
file_content_hashes() {
  local scripts_dir="$1" contracts_dir="$2"
  find "$scripts_dir" "$contracts_dir" -type f \( -name '*.ts' -o -name '*.sol' \) 2>/dev/null \
    | while read -r f; do printf '%s\t%s\n' "$(basename "$f")" "$(md5sum "$f" | cut -d' ' -f1)"; done \
    | sort
}

host_hash() {
  file_content_hashes "$ROOT_DIR/chain/scripts" "$ROOT_DIR/chain/contracts" | md5sum | cut -d' ' -f1
}

container_hash() {
  local domain="$1" service="$2"
  docker compose -f "$ROOT_DIR/deploy/$domain/docker-compose.yml" \
    run --rm --no-deps --entrypoint sh "$service" -c \
    'find /app/scripts /app/contracts -type f \( -name "*.ts" -o -name "*.sol" \) 2>/dev/null | while read f; do printf "%s\t%s\n" "$(basename "$f")" "$(md5sum "$f" | cut -d" " -f1)"; done | sort | md5sum | cut -d" " -f1' \
    2>/dev/null | tail -1
}

expected="$(host_hash)"
echo "Host source hash (chain/scripts + chain/contracts): $expected"
echo

for domain in "${DOMAINS[@]}"; do
  compose_file="$ROOT_DIR/deploy/$domain/docker-compose.yml"
  if [ ! -f "$compose_file" ]; then
    echo "[$domain] docker-compose.yml not found, skipping."
    continue
  fi
  for service in "${CHAIN_SERVICES[@]}"; do
    actual="$(container_hash "$domain" "$service" || echo "ERROR")"
    if [ "$actual" == "$expected" ]; then
      echo "[$domain/$service] OK -- aligned with the host source."
    else
      echo "[$domain/$service] MISALIGNED -- stale image (hash: $actual). Needed: docker compose -f $compose_file build $service"
      status=1
    fi
  done
done

echo
if [ "$status" -eq 0 ]; then
  echo "All verified services are aligned with the host source."
else
  echo "WARNING: one or more services run code different from the host one -- rebuild before proceeding with any test."
fi
exit $status
