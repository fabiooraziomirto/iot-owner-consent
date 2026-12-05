# LR plugin `federated_onboarding`

This plugin is injected **after** the board is registered in IoTronic. It generates or reuses the
same persistent Ethereum identity as the `federation_consent_manifest` plugin, so the
`requestOnboarding(deviceId, boardAddress)` request is signed by the board.

Order of the federated flow:

1. inject/run `federation_consent_manifest` to declare the board's consent;
2. wait for the relayer to make it visible to the consumer domain;
3. run this plugin: binding, consent towards B, local onboarding on A with approval by the
   board, and federated request to B;
4. the consumer's `onboarding-controller` container approves automatically only if the local
   policy and `matchCrossDomainConsent` coincide.

The `faucet_private_key` is needed exclusively for the first transaction on a local test chain;
it must not be stored on the board or in a policy file.

Example lifecycle, from the GUI/CLI of the IoTronic domain that already hosts LR:

```bash
iotronic plugin-create federated_onboarding plugin.py --callable Worker
iotronic plugin-inject device-a-01 federated_onboarding
iotronic plugin-action device-a-01 federated_onboarding PluginCall \
  --params-file params.json
```

`provider_rpc_url` and `consumer_rpc_url` are only blockchain RPC endpoints. The board remains
registered via Lightning-rod on provider A only; it does not receive URLs, tokens or IoTronic/WAMP channels of
consumer B. In a multi-domain deployment this RPC connectivity must be set up
explicitly and in isolation: it is not implied by the relayer.
