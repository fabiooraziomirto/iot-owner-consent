import { ethers } from "hardhat";
import * as fs from "fs";
import * as path from "path";

// Operational-robustness fix (post-M17 incident, see CLAUDE.md section 6): `docker compose up`
// targeting only a subset of services (e.g. just `gateway`) re-runs one-shot dependency
// containers like this one every time, even when they already exited 0 in a previous run --
// Compose's `depends_on: condition: service_completed_successfully` restarts a stopped one-off
// container as part of reconciling "up", then checks its exit code, rather than treating a past
// successful exit as already satisfying the condition. That is a Compose lifecycle quirk, not a
// protocol/security issue: no on-chain guarantee was ever violated by a redeploy, only the
// address book (deployments/*.json) pointed at fresh, unrelated contract instances afterwards,
// orphaning whatever state lived at the old addresses. Fixing that class of incident here, at the
// source of truth for what "already deployed" means, is more robust than trying to fix Compose's
// dependency semantics (which would need reproducing for every future one-shot job added).
//
// Each deploy step below is therefore idempotent: it reuses the existing deployment recorded in
// deployments/*.json when that address still has code on-chain (and, where relevant, still
// references the coherent sibling contract/identity), and only deploys fresh when the record is
// missing, stale, or genuinely does not match live chain state (e.g. a real reset chain, or a
// deliberately deleted deployments/ directory).

// DEPLOYMENTS_DIR override: lets this script be run directly from the host against a domain's
// already-running hardhat-node (via its exposed RPC port and --network docker, same mechanism
// the containerized contract-deployer service already uses), writing straight into that domain's
// own deploy/domain-x/state/deployments/ instead of chain/deployments/ -- needed when the
// contract-deployer image itself cannot be rebuilt (e.g. no container network access to fetch a
// solc binary compatible with its base image), so the host's own already-working Hardhat
// toolchain does the compiling and deploying instead. Defaults to the original path when unset,
// so every existing invocation (container-based, or `npx hardhat run scripts/deploy.ts --network
// localhost` on the host) is unaffected.
const deployDir = process.env.DEPLOYMENTS_DIR
    ? path.resolve(process.env.DEPLOYMENTS_DIR)
    : path.join(__dirname, "..", "deployments");

function loadExisting(filename: string): any | null {
    const filePath = path.join(deployDir, filename);
    if (!fs.existsSync(filePath)) {
        return null;
    }
    try {
        return JSON.parse(fs.readFileSync(filePath, "utf-8"));
    } catch {
        return null;
    }
}

async function hasCode(address: string): Promise<boolean> {
    const code = await ethers.provider.getCode(address);
    return code !== "0x";
}

async function main() {
    if (!fs.existsSync(deployDir)) {
        fs.mkdirSync(deployDir, { recursive: true });
    }

    const signers = await ethers.getSigners();
    const [deployer] = signers;
    const network = (await ethers.provider.getNetwork()).name;

    // --- FederationConsent (domainAdmin = signers[2], see M14 note below) ---
    // Deployed before OnboardingTrust (M19): OnboardingTrust now takes an immutable dependency on
    // this contract's address, mirroring the pattern LeasingRegistry already uses toward
    // OnboardingTrust -- so this address must exist before OnboardingTrust can be deployed.
    const domainAdminSigner = signers[2];
    const existingFederation = loadExisting("federation-consent-localhost.json");
    const reuseFederation = !!existingFederation
        && (await hasCode(existingFederation.address))
        && existingFederation.domainAdmin?.toLowerCase() === domainAdminSigner.address.toLowerCase();
    if (existingFederation && !reuseFederation) {
        console.log(
            `FederationConsent record at ${existingFederation.address} is stale or does not match ` +
            `this domain's domainAdmin (${domainAdminSigner.address}) -- redeploying.`
        );
    }
    let federationAddress: string;
    if (reuseFederation) {
        federationAddress = existingFederation.address;
        console.log(`FederationConsent already deployed at ${federationAddress}, reusing (skipping redeploy).`);
    } else {
        // domainAdmin = signers[2], distinct from deployer/admin (signers[0]) and owner (signers[1])
        // already used elsewhere, so that the domain identity has its own dedicated key. With a
        // different mnemonic per domain (see hardhat.config.ts, HARDHAT_MNEMONIC) this address
        // is guaranteed to be distinct between domain-a and domain-b.
        console.log("Deploying FederationConsent contract...");
        console.log(`Domain admin address: ${domainAdminSigner.address}`);

        const FederationConsent = await ethers.getContractFactory("FederationConsent");
        const federationConsent = await FederationConsent.deploy(domainAdminSigner.address);
        await federationConsent.waitForDeployment();

        federationAddress = await federationConsent.getAddress();
        const federationBlock = await ethers.provider.getBlockNumber();
        console.log(`FederationConsent deployed to: ${federationAddress} at block ${federationBlock}`);

        fs.writeFileSync(
            path.join(deployDir, "federation-consent-localhost.json"),
            JSON.stringify({
                address: federationAddress,
                domainAdmin: domainAdminSigner.address,
                blockNumber: federationBlock,
                network,
                timestamp: new Date().toISOString(),
            }, null, 2)
        );
        console.log("FederationConsent deployment info saved to deployments/federation-consent-localhost.json");
    }

    // --- OnboardingTrust (immutable dependency on FederationConsent, see OnboardingTrust.sol) ---
    let onboardingAddress: string;
    const existingOnboarding = loadExisting("localhost.json");
    let reuseOnboarding = false;
    if (existingOnboarding && (await hasCode(existingOnboarding.address))) {
        try {
            const OnboardingTrustFactory = await ethers.getContractFactory("OnboardingTrust");
            const existingOnboardingContract = OnboardingTrustFactory.attach(existingOnboarding.address);
            const linkedFederation = await (existingOnboardingContract as any).federationConsent();
            reuseOnboarding = linkedFederation.toLowerCase() === federationAddress.toLowerCase();
            if (!reuseOnboarding) {
                console.log(
                    `OnboardingTrust at ${existingOnboarding.address} points at a different FederationConsent ` +
                    `(${linkedFederation}) than the one now in use (${federationAddress}) -- redeploying.`
                );
            }
        } catch {
            // M19/M20: pre-existing deployments from before OnboardingTrust took a
            // federationConsent constructor argument have no such function at all -- calling it
            // reverts (no matching selector, no fallback). That is itself the signal that this is
            // an old, incompatible deployment, not a transient error: treat it the same as "points
            // at a different FederationConsent" and redeploy fresh, rather than letting the whole
            // script crash on what is actually an expected, well-understood case for the first
            // deploy.ts run after this milestone on a domain deployed before it existed.
            console.log(
                `OnboardingTrust at ${existingOnboarding.address} does not expose federationConsent() ` +
                `(pre-M19 deployment) -- redeploying.`
            );
            reuseOnboarding = false;
        }
    }
    if (reuseOnboarding) {
        onboardingAddress = existingOnboarding.address;
        console.log(`OnboardingTrust already deployed at ${onboardingAddress}, reusing (skipping redeploy).`);
    } else {
        console.log("Deploying OnboardingTrust contract...");
        console.log(`Deployer address: ${deployer.address}`);
        const Contract = await ethers.getContractFactory("OnboardingTrust");
        const contract = await Contract.deploy(federationAddress);
        await contract.waitForDeployment();

        onboardingAddress = await contract.getAddress();
        const deployBlock = await ethers.provider.getBlockNumber();
        console.log(`Contract deployed to: ${onboardingAddress} at block ${deployBlock}`);

        fs.writeFileSync(
            path.join(deployDir, "localhost.json"),
            JSON.stringify({
                address: onboardingAddress,
                blockNumber: deployBlock,
                network,
                timestamp: new Date().toISOString(),
            }, null, 2)
        );
        console.log("Deployment info saved to deployments/localhost.json");
    }

    // --- LeasingRegistry (immutable dependency on OnboardingTrust *and*, since the federated-lease
    // signature/policy/nonce/TTL parity fix, on FederationConsent too -- see LeasingRegistry.sol) ---
    // MAX_LEASE_TTL_SECONDS: protocol-wide ceiling on a federated lease's duration (see
    // LeasingRegistry.maxLeaseTtlSeconds). Defaults to 30 days; a provider's domainAdmin can raise
    // or lower it later via setMaxLeaseTtlSeconds without redeploying.
    const maxLeaseTtlSeconds = process.env.MAX_LEASE_TTL_SECONDS
        ? parseInt(process.env.MAX_LEASE_TTL_SECONDS, 10)
        : 30 * 24 * 60 * 60;
    const existingLeasing = loadExisting("leasing-localhost.json");
    let reuseLeasing = false;
    if (existingLeasing && (await hasCode(existingLeasing.address))) {
        try {
            const LeasingRegistryFactory = await ethers.getContractFactory("LeasingRegistry");
            const existingLeasingContract = LeasingRegistryFactory.attach(existingLeasing.address);
            const linkedOnboarding = await (existingLeasingContract as any).onboardingTrust();
            const linkedFederation = await (existingLeasingContract as any).federationConsent();
            reuseLeasing = linkedOnboarding.toLowerCase() === onboardingAddress.toLowerCase()
                && linkedFederation.toLowerCase() === federationAddress.toLowerCase();
            if (!reuseLeasing) {
                console.log(
                    `LeasingRegistry at ${existingLeasing.address} points at a different OnboardingTrust ` +
                    `(${linkedOnboarding}) or FederationConsent (${linkedFederation}) than the ones now in ` +
                    `use (${onboardingAddress} / ${federationAddress}) -- redeploying.`
                );
            }
        } catch {
            // Same class of gap as the OnboardingTrust/federationConsent() check above: hasCode()
            // only proves *some* contract lives at that address, not that it is really a
            // LeasingRegistry. On a chain that was reset and redeployed from block 0 (e.g. after
            // hardhat-node lost its in-memory state), deterministic CREATE nonces mean an old
            // deployments/*.json address can now coincide with a *different* contract deployed
            // earlier in this very run (FederationConsent/OnboardingTrust) -- calling
            // onboardingTrust() against that mismatched bytecode reverts (no matching selector,
            // no fallback), which is itself the signal that this is not a reusable LeasingRegistry.
            console.log(
                `LeasingRegistry at ${existingLeasing.address} does not expose onboardingTrust()/` +
                `federationConsent() (stale/mismatched or pre-security-parity-fix deployment) -- redeploying.`
            );
            reuseLeasing = false;
        }
    }
    if (reuseLeasing) {
        console.log(`LeasingRegistry already deployed at ${existingLeasing.address}, reusing (skipping redeploy).`);
    } else {
        console.log("Deploying LeasingRegistry contract...");
        const LeasingRegistry = await ethers.getContractFactory("LeasingRegistry");
        const leasingContract = await LeasingRegistry.deploy(onboardingAddress, federationAddress, maxLeaseTtlSeconds);
        await leasingContract.waitForDeployment();

        const leasingAddress = await leasingContract.getAddress();
        const leasingBlock = await ethers.provider.getBlockNumber();
        console.log(`LeasingRegistry deployed to: ${leasingAddress} at block ${leasingBlock}`);

        fs.writeFileSync(
            path.join(deployDir, "leasing-localhost.json"),
            JSON.stringify({
                address: leasingAddress,
                blockNumber: leasingBlock,
                network,
                timestamp: new Date().toISOString(),
            }, null, 2)
        );
        console.log("LeasingRegistry deployment info saved to deployments/leasing-localhost.json");
    }

    // Independent pre-LR discovery mailbox. It has no authority over onboarding or leasing.
    const existingBootstrap = loadExisting("s4t-bootstrap-registry-localhost.json");
    let reuseBootstrap = false;
    if (existingBootstrap && await hasCode(existingBootstrap.address)) {
        try {
            const Registry = await ethers.getContractFactory("S4TBootstrapRegistry");
            reuseBootstrap = Number(await (Registry.attach(existingBootstrap.address) as any).protocolVersion()) === 2;
        } catch { reuseBootstrap = false; }
    }
    if (reuseBootstrap) {
        console.log(`S4TBootstrapRegistry already deployed at ${existingBootstrap.address}, reusing.`);
    } else {
        const Registry = await ethers.getContractFactory("S4TBootstrapRegistry");
        const registry = await Registry.deploy();
        await registry.waitForDeployment();
        const address = await registry.getAddress();
        fs.writeFileSync(path.join(deployDir, "s4t-bootstrap-registry-localhost.json"), JSON.stringify({
            address, blockNumber: await ethers.provider.getBlockNumber(), network,
            timestamp: new Date().toISOString(),
        }, null, 2));
        console.log(`S4TBootstrapRegistry deployed to: ${address}`);
    }
}

main().catch((error) => {
    console.error(error);
    process.exitCode = 1;
});
