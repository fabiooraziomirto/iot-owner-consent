# `cross_domain_retrieve` plugin (M34)

IoTronic plugin (same schema as `s4t-plugin/federated_onboarding/plugin.py`) that generates a
synthetic datum on the board (timestamp + random value + device id) when invoked via
`iotronic plugin-action ... PluginCall`, and returns it as a JSON string readable by the
caller. It signs no transaction and uses no board key: it only serves to
measure the cost of a cross-domain data retrieve after a federated lease (M34).

The caller must pass a unique `nonce` per invocation: it is included verbatim in the
response, so that it can be verified -- from the `PluginCall` response alone, without trusting the
HTTP outcome -- that the observed datum really comes from this board for this specific
call, and not from a stub or from a cached value.

## Injection and execution

```bash
iotronic plugin-create cross_domain_retrieve plugin.py --callable Worker
iotronic plugin-inject <board_name> cross_domain_retrieve
iotronic plugin-action <board_name> cross_domain_retrieve PluginCall --params-file params.json
```

`params.json` (see `params.example.json`): `{"nonce": "<unique>", "device_id": "<optional>"}`.
