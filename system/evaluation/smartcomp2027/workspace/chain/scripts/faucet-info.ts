import { ethers } from "ethers";

// M16: extends the index convention already used by deploy.ts/federation-cli.ts
// (0=admin, 1=owner, 2=domainAdmin) with a fourth dedicated role: 4="faucet".
// The faucet account only serves to fund in ETH the address generated at runtime by the real
// board (which is not among the accounts pre-funded by the Hardhat node), before the board can
// sign/submit its own consent declaration. No interaction with the chain:
// the derivation is purely deterministic from the same HARDHAT_MNEMONIC of the domain, the same
// used by `npx hardhat node`, so no reachable node is needed to print the address.
//
// Usage: HARDHAT_MNEMONIC="..." npx ts-node scripts/faucet-info.ts
// Output: JSON { "address": "0x...", "privateKey": "0x..." } on stdout.
const FAUCET_SIGNER_INDEX = 4;
const DEFAULT_MNEMONIC = "test test test test test test test test test test test junk";
const DERIVATION_PATH = `m/44'/60'/0'/0/${FAUCET_SIGNER_INDEX}`;

function main() {
  const mnemonic = process.env.HARDHAT_MNEMONIC || DEFAULT_MNEMONIC;
  const wallet = ethers.HDNodeWallet.fromPhrase(mnemonic, undefined, DERIVATION_PATH);
  process.stdout.write(
    JSON.stringify({ address: wallet.address, privateKey: wallet.privateKey }) + "\n"
  );
}

main();
