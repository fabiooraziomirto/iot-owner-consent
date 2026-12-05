# Paired gas benchmark -- results

Repetitions per label: 20. Each trial redeploys fresh contracts and reverts to an
EVM snapshot taken before it, so every trial (baseline and federated alike) starts from
identical, freshly-deployed contract storage -- isolating the causal cost of the two extra
on-chain checks (domain-relation + board-consent match) and EIP-712 recovery dual consent
pays for, from any incidental state-size drift across the full unit-test suite.

| Operation | Path | n | mean gas | stdev | min | max |
|---|---|---|---|---|---|---|
| Onboarding approval | baseline | 20 | 31669.0 | 0.0 | 31669 | 31669 |
| Onboarding approval | dual-consent | 20 | 102715.0 | 0.0 | 102715 | 102715 |
| Onboarding approval | overhead | -- | +71046.0 gas | -- | -- | +224.3% |
| Lease creation | baseline | 20 | 58184.0 | 0.0 | 58184 | 58184 |
| Lease creation | dual-consent | 20 | 156837.0 | 0.0 | 156837 | 156837 |
| Lease creation | overhead | -- | +98653.0 gas | -- | -- | +169.6% |
| Lease release | baseline | 20 | 25767.0 | 0.0 | 25767 | 25767 |
| Lease release | dual-consent | 20 | 130325.6 | 6.0 | 130319 | 130331 |
| Lease release | overhead | -- | +104558.6 gas | -- | -- | +405.8% |

## External baseline comparison (Sec. VI, response to reviewer request)

ACL and Token are standalone contracts (contracts/eval/BaselineACL.sol, BaselineTokenCapability.sol),
deployed and measured alone -- unlike Local, which reuses the same three-contract federated stack
with only the federated call skipped. Token issuance itself is off-chain (0 gas on-chain).

| Operation | ACL (standalone) | Token (standalone) | Local (internal) | Federated |
|---|---:|---:|---:|---:|
| Onboarding | 47311.0 | n/a (off-chain) | 31669.0 | 102715.0 |
| Lease creation | 49219.0 | 56803.6 | 58184.0 | 156837.0 |
| Lease release | 24543.0 | 24445.0 | 25767.0 | 130325.6 |
