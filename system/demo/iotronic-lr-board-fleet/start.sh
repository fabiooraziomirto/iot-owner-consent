#!/usr/bin/env bash
# Start two additional, isolated Lightning-rod demo boards on IoTronic domain A.
# They are intentionally provider-local: no B endpoint, credentials or WAMP channel is configured.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE_FILE="$ROOT_DIR/demo/iotronic-lr-board-fleet/docker-compose.yml"
UI_CONTAINER="${IOTRONIC_UI_CONTAINER:-iotronic-ui}"

credentials=(
  -e OS_USERNAME=admin -e OS_PASSWORD=s4t -e OS_PROJECT_NAME=admin
  -e OS_AUTH_URL=http://keystone:5000/v3 -e OS_USER_DOMAIN_NAME=Default
  -e OS_PROJECT_DOMAIN_NAME=Default -e OS_IDENTITY_API_VERSION=3
)

docker compose -f "$COMPOSE_FILE" up -d

register_board() {
  local service="$1"
  local device_id="$2"
  local registration_code="$3"

  if ! docker exec "${credentials[@]}" "$UI_CONTAINER" iotronic board-list | grep -Fq "$device_id"; then
    docker exec "${credentials[@]}" "$UI_CONTAINER" \
      iotronic board-create "$device_id" "$registration_code" device 0.0 0.0 0.0
  fi

  # The LR configuration endpoint is reached through its own container.  No
  # host port is published, and the board receives only its provider A URL.
  docker compose -f "$COMPOSE_FILE" exec -T "$service" sh -lc \
    "cookie=/tmp/lr-dashboard.cookie; rm -f \$cookie; \
     wget -qO/dev/null --save-cookies \$cookie --keep-session-cookies \
       --post-data='username=me&password=arancino' 'http://127.0.0.1:1474/login?next=config'; \
     wget -qO/dev/null --load-cookies \$cookie \
       --post-data='reg_btn=CONFIGURE&urlwagent=wss://crossbar:8181&code=$registration_code&hostname=$device_id' \
       http://127.0.0.1:1474/config"
}

register_board lr-demo-02 device-a-demo-02 demo-a-02-4d80cf
register_board lr-demo-03 device-a-demo-03 demo-a-03-14b52a

echo "Waiting for the Lightning-rod WAMP registrations..."
sleep 8
docker exec "${credentials[@]}" "$UI_CONTAINER" iotronic board-list
