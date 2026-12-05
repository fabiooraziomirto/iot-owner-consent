#!/bin/sh
set -eu
sed -i 's|self\.wstun_ip *= .*|self.wstun_ip = "iotronic-wstun"|' /usr/local/lib/python3*/site-packages/iotronic_lightningrod/modules/service_manager.py
# lr_configure in the pinned LR 0.4.17 image replaces the whole `code` line
# and drops its trailing JSON comma.  Repair only that known malformed shape
# before LR reads the persistent configuration on a restart.
if [ -f /etc/iotronic/settings.json ]; then
  sed -i '/"code"[[:space:]]*:[[:space:]]*"[^"]*"[[:space:]]*$/s/$/,/' /etc/iotronic/settings.json
fi
# LR starts unregistered and exposes only its loopback configuration endpoint.
# After the agent hands over the one-time envelope, keep the LR process (rather
# than the bootstrap helper) as PID 1 for the normal board lifecycle.
startLR &
lr_pid=$!
python3 /opt/s4t/bootstrap-agent.py
wait "$lr_pid"
