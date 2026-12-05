# IoTronic S4T Horizon panel

Builds a derivative image of `mdslab/iotronic-ui` and adds **IoT → S4T Federation**. The panel
keeps the existing Keystone session and reads the S4T Gateway server-side; it exposes no separate
S4T browser login or blockchain key.

The Compose overrides configure the domain-local Gateway endpoint. Before publishing, build and
test locally with `docker compose build iotronic-ui` from the relevant IoTronic sibling directory.
