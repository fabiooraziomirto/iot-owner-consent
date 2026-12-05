import { HardhatUserConfig } from "hardhat/config";
import "@nomicfoundation/hardhat-toolbox";

// Default Hardhat mnemonic (public, only for local development chains).
// M14: parameterizable via HARDHAT_MNEMONIC so that different domains (e.g. domain-a/domain-b)
// start their own `npx hardhat node` with genuinely distinct accounts/addresses, instead
// of sharing the same admin/owner/domainAdmin identities across physically separate domains.
const DEFAULT_MNEMONIC = "test test test test test test test test test test test junk";

// Testnet-gas-benchmark support (Sec. VI Discussion, replacing the illustrative Table tab:cost
// with a real public-L2-testnet measurement): three EOAs (provider admin, consumer domain
// signer, board) are required, exactly as chain/scripts/testnet-gas-benchmark.ts's on-chain roles
// need three independently-signing accounts, not one relayed through a single key. Configured from
// three separate private keys (never a shared mnemonic derivation path baked into this file) so a
// real funded testnet key is never committed here even accidentally -- it must come from the
// runner's own environment (.env, never checked in). Both networks are optional at config-load
// time: an empty accounts array is valid to Hardhat (the network entry exists, but no signer can
// be derived) for anyone who never intends to run the testnet script and never sets these vars.
function testnetAccounts(prefix: string): string[] {
  const keys = [
    process.env[`${prefix}_PROVIDER_ADMIN_PRIVATE_KEY`],
    process.env[`${prefix}_CONSUMER_PRIVATE_KEY`],
    process.env[`${prefix}_BOARD_PRIVATE_KEY`],
  ].filter((k): k is string => !!k && k.length > 0);
  return keys;
}

const config: HardhatUserConfig = {
  solidity: {
    version: "0.8.24",
    settings: { optimizer: { enabled: true, runs: 200 } }
  },
  networks: {
    hardhat: {
      accounts: {
        mnemonic: process.env.HARDHAT_MNEMONIC || DEFAULT_MNEMONIC
      }
    },
    docker: {
      url: process.env.RPC_URL || "http://hardhat-node:8545"
    },
    // Public testnets for chain/scripts/testnet-gas-benchmark.ts. Real, congestion-priced fee
    // markets (unlike the ephemeral Hardhat network) -- see that script's own header comment for
    // why evm_snapshot/evm_revert cannot be used here.
    arbitrumSepolia: {
      url: process.env.ARBITRUM_SEPOLIA_RPC_URL || "",
      chainId: 421614,
      accounts: testnetAccounts("ARBITRUM_SEPOLIA")
    },
    optimismSepolia: {
      url: process.env.OPTIMISM_SEPOLIA_RPC_URL || "",
      chainId: 11155420,
      accounts: testnetAccounts("OPTIMISM_SEPOLIA")
    }
  }
};

export default config;
