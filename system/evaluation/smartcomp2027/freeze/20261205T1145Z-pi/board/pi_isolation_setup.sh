#!/bin/bash
# Setup isolamento owner agent / Lightning-Rod su Raspberry Pi 4 (Raspbian 9, systemd 232).
# Fase 1 (P3a, LR resta root):   sudo S4T_BOARD_OWNER=0x... bash ~/pi_isolation_setup.sh agent
# Fase 2 (P3b, LR non-root):     sudo bash ~/pi_isolation_setup.sh lr-nonroot
# Ripristino completo:           sudo bash ~/pi_isolation_setup.sh rollback
# Tutte le modifiche sono reversibili; i file originali vengono copiati in /path/to/s4t-backup-<data>.
set -euo pipefail
MODE=${1:-}
BK=/path/to/s4t-backup-$(date +%Y%m%d)
PY_DIR=/opt/s4t-python            # Python 3.12 di sistema per l'agente (ProtectHome impedisce quello in /home/me)
AG_DIR=/opt/s4t-board-agent
OWNER=${S4T_BOARD_OWNER:-}        # indirizzo dell'owner (lo genera il protocollo di test; passarlo come variabile)

agent() {
  [ -n "$OWNER" ] || { echo "manca S4T_BOARD_OWNER=0x..."; exit 1; }
  if [ -d "$BK/etc-iotronic" ]; then
    echo "backup gia' presente in $BK: non lo rifaccio (altrimenti cp -a annida le cartelle)"
  else
    mkdir -p "$BK"
    cp -a /etc/systemd/system/lightning-rod.service "$BK/"
    cp -a /etc/iotronic "$BK/etc-iotronic"; cp -a /var/lib/iotronic "$BK/var-lib-iotronic"
    [ -d /var/log/iotronic ] && cp -a /var/log/iotronic "$BK/var-log-iotronic" || true
    stat -c '%U:%G %a %n' /etc/iotronic /etc/iotronic/* /var/lib/iotronic /var/lib/iotronic/* > "$BK/perms.txt"
  fi

  # 1) utenti: LR non privilegiato (iotronic), agente (s4t-agent), gruppo dei client del socket
  getent group s4t-agent-clients >/dev/null || groupadd --system s4t-agent-clients
  id iotronic >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin iotronic
  id s4t-agent >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin s4t-agent
  usermod -aG s4t-agent-clients iotronic
  usermod -aG s4t-agent-clients s4t-agent

  # 2) Python 3.12 + dipendenze in /opt (root:root). Le dipendenze sono preparate come utente 'me' (wheel di coincurve
  #    compilato con le patch di ~/build-coincurve/patches.diff): qui si copiano soltanto, nessuna build da root.
  PYBIN=$PY_DIR/cpython-3.12-linux-armv7-gnueabihf/bin/python3.12
  STAGE=/home/me/agent-stage/venv/lib/python3.12/site-packages
  [ -x "$PYBIN" ] || { echo "manca $PYBIN"; exit 1; }
  [ -d "$STAGE" ] || { echo "manca $STAGE (preparare il venv come utente me)"; exit 1; }
  rm -rf "$AG_DIR/venv"; mkdir -p "$AG_DIR"
  "$PYBIN" -m venv --without-pip "$AG_DIR/venv"
  cp -a "$STAGE/." "$AG_DIR/venv/lib/python3.12/site-packages/"
  install -m 0644 -o root -g root /home/me/smartcomp-board/board_agent/agent.py "$AG_DIR/agent.py"
  chown -R root:root "$AG_DIR" "$PY_DIR"; chmod -R go-w "$AG_DIR" "$PY_DIR"
  "$AG_DIR/venv/bin/python" -c "import sys; sys.path.insert(0,'$AG_DIR'); import agent; from eth_keys.backends import get_backend; print('agent import ok, backend', type(get_backend()).__name__)"

  # 3) directory di stato e owner (StateDirectory non esiste in systemd 232: la creo a mano)
  install -d -m 0700 -o s4t-agent -g s4t-agent /var/lib/s4t-board-agent
  install -d -m 0755 /etc/s4t-board-agent
  echo "S4T_BOARD_OWNER=$OWNER" > /etc/s4t-board-agent/owner.env; chmod 0644 /etc/s4t-board-agent/owner.env

  # 4) unit dell'agente, versione per systemd 232 (solo direttive supportate)
  cat > /etc/systemd/system/s4t-board-agent.service <<EOF
[Unit]
Description=S4T owner-controlled board signing agent (systemd 232 variant)
After=local-fs.target
[Service]
Type=simple
User=s4t-agent
Group=s4t-agent
SupplementaryGroups=s4t-agent-clients
UMask=0077
RuntimeDirectory=s4t-board-agent
RuntimeDirectoryMode=0755
EnvironmentFile=/etc/s4t-board-agent/owner.env
ExecStart=$AG_DIR/venv/bin/python $AG_DIR/agent.py --state /var/lib/s4t-board-agent --owner \${S4T_BOARD_OWNER} --socket /run/s4t-board-agent/agent.sock --socket-group s4t-agent-clients
Restart=on-failure
NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
RestrictAddressFamilies=AF_UNIX
PrivateNetwork=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
ReadWritePaths=/var/lib/s4t-board-agent
SystemCallArchitectures=native
[Install]
WantedBy=multi-user.target
EOF

  systemctl daemon-reload
  systemctl enable --now s4t-board-agent
  sleep 3
  systemctl --no-pager status s4t-board-agent | head -12
  ls -la /var/lib/s4t-board-agent /run/s4t-board-agent
  echo "Fase 1 completata (LR invariato, ancora root). Backup in $BK"
}

lr_nonroot() {
  BK=$(ls -d /path/to/s4t-backup-* | tail -1)
  # 5) Lightning-Rod come utente iotronic (drop-in, l'unit originale resta intatta)
  chown -R iotronic:iotronic /etc/iotronic /var/lib/iotronic
  mkdir -p /var/log/iotronic && chown -R iotronic:iotronic /var/log/iotronic
  # le directory originali sono drw-r--r-- (senza x): root le attraversa lo stesso, un utente normale no -> LR non leggeva iotronic.conf
  chmod -R u+rwX,go-rwx /etc/iotronic /var/lib/iotronic /var/log/iotronic
  mkdir -p /etc/systemd/system/lightning-rod.service.d
  cat > /etc/systemd/system/lightning-rod.service.d/10-nonroot.conf <<EOF
[Service]
User=iotronic
Group=iotronic
SupplementaryGroups=s4t-agent-clients
EOF

  systemctl daemon-reload
  systemctl restart lightning-rod
  sleep 8
  systemctl --no-pager status lightning-rod | head -12
  ps -eo user,group,pid,cmd | grep -i lightning | grep -v grep
  echo "Fase 2 completata (LR come iotronic)."
}

rollback() {
  B=$(ls -d /path/to/s4t-backup-* | tail -1)
  systemctl disable --now s4t-board-agent || true
  rm -f /etc/systemd/system/s4t-board-agent.service
  rm -rf /etc/systemd/system/lightning-rod.service.d
  rm -rf /etc/iotronic /var/lib/iotronic
  cp -a "$B/etc-iotronic" /etc/iotronic; cp -a "$B/var-lib-iotronic" /var/lib/iotronic
  [ -d "$B/var-log-iotronic" ] && { rm -rf /var/log/iotronic; cp -a "$B/var-log-iotronic" /var/log/iotronic; } || true
  systemctl daemon-reload; systemctl restart lightning-rod
  echo "Ripristinato da $B. Utenti iotronic/s4t-agent, /opt/s4t-* e /var/lib/s4t-board-agent lasciati (rimuovere a mano se serve)."
}

case "$MODE" in agent) agent ;; lr-nonroot) lr_nonroot ;; rollback) rollback ;; *) echo "uso: $0 agent|lr-nonroot|rollback"; exit 1 ;; esac
