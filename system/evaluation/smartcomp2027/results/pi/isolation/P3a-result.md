# P3(a): stock Lightning-Rod (root) + owner agent installed, plugin injected by IoTronic domain A (2026-12-05 09:44 UTC)
Probe v2 (sha256 in probe-v2.sha256), 3 identical calls (p3a-call.log). Board 5233ed72-…, agent address 0xd418a783…
| check | outcome |
|---|---|
| plugin process identity | uid 0, gid 0, no supplementary groups |
| read board key (/var/lib/s4t-board-agent/board_key.json) | READABLE (132 bytes; content never returned) |
| list state directory | readable |
| socket `address` | ok |
| socket `sign_digest` | refused (unknown op) |
| socket `sign`, instruction naming the real board signed by a non-owner key | refused: "not signed by the board owner" |
| socket `sign`, instruction signed by the owner (positive control) | accepted (grant returned) |
Reading: the agent's own checks hold (no generic signing, no signature without the owner), but with the stock root Lightning-Rod
the hosting domain's plugin runs as root and reads the key file directly, so the isolation assumed by the paper is NOT met by an
unmodified installation. Superseded: probe v1 (superseded-p3a-*), whose "without owner" request was refused earlier, on a board mismatch.
