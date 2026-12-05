# Chain - Smart Contracts

This module contains the project's blockchain infrastructure, developed using the **Hardhat** framework and **TypeScript**.

## Smart Contracts

The smart contracts are located in the `contracts/` folder:
- **`OnboardingTrust.sol`**: Manages the lifecycle of IoT device onboarding (request, approval, rejection, revocation). It is the foundation of the entire trust system.
- **`LeasingRegistry.sol`**: Manages the on-chain leasing of worker nodes for distributed computing (HPC). It is subordinate to the `Approved` state of the `OnboardingTrust.sol` contract.

## Architecture and Execution

In test and development environments, the local blockchain network is provided by the containerized Hardhat node (see `Dockerfile` and the `deploy/` directory). Geth or Besu are not used in this phase.

### Deployments
The compilation output (Artifacts) and the addresses of the deployed contracts are written to `deployments/`. These files (`localhost.json` for OnboardingTrust, `leasing-localhost.json` for LeasingRegistry) are read by the Gateway to connect to the correct smart contracts on restart.

## Local Development and Testing

To test and compile the contracts logically outside the Docker environment:

1. Install Node.js v22 (as per `.nvmrc`) and the dependencies:
   ```bash
   nvm use
   npm install
   ```

2. Compile the contracts and generate the typechain:
   ```bash
   npx hardhat compile
   ```

3. Run the full test suite (Onboarding and Leasing):
   ```bash
   npx hardhat test
   ```

*Note: do not modify `OnboardingTrust.sol` or the base logic established in phase M1, since other modules depend on its events in a backward-compatible way.*
