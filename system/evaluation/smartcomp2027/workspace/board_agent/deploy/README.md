# Deploying the owner agent on a board

The board key must be readable only by the owner agent, never by Lightning-Rod or by plugins that the hosting domain
injects. This directory gives one concrete configuration (systemd, Linux); `tests/test_isolation.py` checks it.

1. Users. `useradd --system --no-create-home --shell /usr/sbin/nologin s4t-agent`;
   `groupadd --system s4t-agent-clients`; add only the Lightning-Rod user: `usermod -aG s4t-agent-clients iotronic`.
   The Lightning-Rod user must not be in group `s4t-agent` and must not have sudo.
2. Code. Copy `agent.py` to `/opt/s4t-board-agent/` (owned by root, mode 0644; the directory 0755).
3. Owner. Put `S4T_BOARD_OWNER=0x...` (the owner's address, configured at installation) in
   `/etc/s4t-board-agent/owner.env` (root, 0644).
4. Service. Install `s4t-board-agent.service` in `/etc/systemd/system/` and `systemctl enable --now s4t-board-agent`.
   systemd creates `/var/lib/s4t-board-agent` (0700, user s4t-agent); the agent creates the key file there with mode 0600
   and refuses to start if the key or the directory is accessible to group or others.
   The socket `/run/s4t-board-agent/agent.sock` is 0660 with group `s4t-agent-clients`.
5. Plugin. Lightning-Rod calls `lr_plugin_consent_via_agent.py` with `agent_socket=/run/s4t-board-agent/agent.sock`.

What this does not cover: a host with root or physical access can read the key regardless of file permissions; then
board consent degrades to the host's decision. Protecting against that needs a secure element or a TEE.
