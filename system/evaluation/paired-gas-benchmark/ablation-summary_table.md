# Ablation gas benchmark -- results

Repetitions per variant: 20. Metric: real transaction gas (tx.wait().gasUsed),
never estimateGas -- same convention as paired-gas-benchmark.ts. Every trial of every variant
uses identical setup/state/request content (deployed fresh, EVM snapshot/revert per trial);
only the contract FUNCTION called differs (full vs. one predicate skipped). v/r/s remain
calldata parameters even in the noSignature variant, so calldata cost is held constant.
See LeasingRegistryAblationGuards.test.ts for proof each variant skips exactly one predicate.

| Operation | Variant | n | mean gas | stdev | min | max |
|---|---|---|---|---|---|---|
| Lease creation | full (all checks) | 20 | 162119.0 | 0.0 | 162119 | 162119 |
| Lease creation | no signature check | 20 | 155285.8 | 5.7 | 155278 | 155290 |
| Lease creation | no board-consent check | 20 | 114911.6 | 5.5 | 114908 | 114920 |
| Lease creation | marginal cost: signature (ecrecover) | -- | +6833.2 gas | -- | -- | -- |
| Lease creation | marginal cost: board-consent match | -- | +47207.4 gas | -- | -- | -- |
| Lease release | full (all checks) | 20 | 135613.0 | 0.0 | 135613 | 135613 |
| Lease release | no signature check | 20 | 128918.0 | 0.0 | 128918 | 128918 |
| Lease release | no board-consent check | 20 | 88546.0 | 0.0 | 88546 | 88546 |
| Lease release | marginal cost: signature (ecrecover) | -- | +6695.0 gas | -- | -- | -- |
| Lease release | marginal cost: board-consent match | -- | +47067.0 gas | -- | -- | -- |
