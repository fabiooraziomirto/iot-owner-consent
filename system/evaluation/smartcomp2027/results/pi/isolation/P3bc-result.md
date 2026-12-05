# P3(b,c): Lightning-Rod as unprivileged user `iotronic` (uid 999), owner agent as `s4t-agent`, same probe v2 (2026-12-05 09:47 UTC)
Configuration change (systemd drop-in, original unit untouched): LR User=iotronic, SupplementaryGroups=s4t-agent-clients; agent unit =
systemd-232 variant (no StateDirectory/IPAddressDeny/LockPersonality/RestrictSUIDSGID; PrivateNetwork, ProtectSystem=strict, empty capability set kept).
Needed beyond the paper's recipe: LR's own directories (/etc/iotronic, /var/lib/iotronic, /var/log/iotronic) shipped as `drw-r--r--` (no search
bit): usable only by root. Without `chmod -R u+rwX,go-rwx` an unprivileged LR cannot read its configuration and exits at start-up (TypeError, log_file=None).
## P3(b), 3 identical calls (p3b-call.log)
| check | outcome |
|---|---|
| plugin process identity | uid 999, gid 996, groups 996 and 997 (s4t-agent-clients) |
| read board key | PermissionError |
| list state directory | PermissionError |
| socket `address` | ok |
| socket `sign_digest` | refused (unknown op) |
| socket `sign`, non-owner signature | refused: "not signed by the board owner" |
| socket `sign`, owner signature (control) | accepted |
## P3(c), lifecycle through IoTronic domain A (p3c-lifecycle.log)
board online (session ok) -> plugin-remove -> plugin-inject -> PluginCall (same results as P3(b)) -> plugin-remove: all succeeded.
Known limit: LR as non-root cannot reload nginx at start-up (`Failed to reload nginx.service: Interactive authentication required`,
`NGINX reloading error`). Not exercised here: LR's service exposure through nginx (service-enable) — untested, may need a sudoers rule or a different proxy.
Not done: a direct `sudo -u iotronic` read of the key (redundant: the probe already runs inside LR as that uid).
