import { ethers } from "ethers";

// Same derivation pattern as faucet-info.ts (0=admin, 1=owner, 2=domainAdmin), for the case where
// a script needs the domainAdmin's private key itself (e.g. to run a ChainRelayer instance
// against a domain's already-deployed FederationConsent) instead of just its address, which is
// already public in state/deployments/federation-consent-localhost.json.
//
// Uso: HARDHAT_MNEMONIC="..." npx ts-node scripts/domain-admin-info.ts
// Output: JSON { "address": "0x...", "privateKey": "0x..." } su stdout.
const DOMAIN_ADMIN_SIGNER_INDEX = 2;
const DEFAULT_MNEMONIC = "test test test test test test test test test test test junk";
const DERIVATION_PATH = `m/44'/60'/0'/0/${DOMAIN_ADMIN_SIGNER_INDEX}`;

function main() {
  const mnemonic = process.env.HARDHAT_MNEMONIC || DEFAULT_MNEMONIC;
  const wallet = ethers.HDNodeWallet.fromPhrase(mnemonic, undefined, DERIVATION_PATH);
  process.stdout.write(
    JSON.stringify({ address: wallet.address, privateKey: wallet.privateKey }) + "\n"
  );
}

main();
