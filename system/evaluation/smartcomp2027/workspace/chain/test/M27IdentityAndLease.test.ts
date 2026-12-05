import { expect } from "chai";
import { ethers } from "hardhat";
import { submitBoardConsentMessage } from "./helpers/boardAuth";

describe("M27 identity binding, active policy and expiring leases", function () {
  it("only a board can bind/revoke its device identity and an admin activates monotonic policy", async function () {
    const [admin, board, other] = await ethers.getSigners();
    const Consent = await ethers.getContractFactory("FederationConsent");
    const consent = await Consent.deploy(admin.address);
    await expect(consent.connect(board).declareDeviceIdentity("iotronic-7"))
      .to.emit(consent, "DeviceIdentityDeclared").withArgs("iotronic-7", board.address, 1);
    expect(await consent.getDeviceIdentity("iotronic-7")).to.deep.equal([board.address, true]);
    await expect(consent.connect(other).revokeDeviceIdentity("iotronic-7"))
      .to.be.revertedWith("Identity not owned by board");
    await consent.connect(board).revokeDeviceIdentity("iotronic-7");
    expect((await consent.getDeviceIdentity("iotronic-7"))[1]).to.equal(false);
    const hash = ethers.keccak256(ethers.toUtf8Bytes("canonical-policy"));
    await expect(consent.connect(other).activatePolicy(hash, 1)).to.be.revertedWith("Not the domain admin");
    await consent.activatePolicy(hash, 1);
    await expect(consent.activatePolicy(hash, 1)).to.be.revertedWith("Policy version not increasing");
  });

  it("board consent match does not depend on the relayed device-identity mirror (post-incident fix, see CLAUDE.md sez. 6); local declareDeviceIdentity binding stays exclusive", async function () {
    const [adminA, adminB, board] = await ethers.getSigners();
    const Consent = await ethers.getContractFactory("FederationConsent");
    const source = await Consent.deploy(adminA.address);
    const destination = await Consent.deploy(adminB.address);
    await destination.connect(adminB).registerTrustedRemoteSigner(adminA.address, adminA.address);
    await destination.connect(adminB).declareDomainRelation(adminA.address, true, false);
    const network = await ethers.provider.getNetwork();
    const types = { CrossDomainMessage: [
      { name: "msgType", type: "uint8" }, { name: "sourceDomainId", type: "address" },
      { name: "destinationDomainId", type: "address" }, { name: "board", type: "address" },
      { name: "stackId", type: "string" }, { name: "deviceId", type: "string" },
      { name: "deviceIdPrefixesHash", type: "bytes32" }, { name: "isProvider", type: "bool" },
      { name: "isConsumer", type: "bool" }, { name: "sequence", type: "uint256" },
    ] };
    const signAndSubmit = async (message: any) => {
      // Post-remediation (Experiment B, full closure): BoardConsentDeclared (msgType 2) now
      // requires the board's own signature too, via submitCrossDomainMessageWithBoardAuth.
      if (message.msgType === 2) {
        await submitBoardConsentMessage(destination, adminA, board, message);
        return;
      }
      const signature = ethers.Signature.from(await adminA.signTypedData(
        { name: "FederationConsent", version: "1", chainId: network.chainId, verifyingContract: await destination.getAddress() },
        types, {...message, deviceIdPrefixesHash: ethers.keccak256(ethers.concat(message.deviceIdPrefixes.map((p: string) => ethers.keccak256(ethers.toUtf8Bytes(p)))))}));
      await destination.submitCrossDomainMessage(message, signature.v, signature.r, signature.s);
    };
    const base = { sourceDomainId: adminA.address, destinationDomainId: adminB.address, board: board.address,
      stackId: "fleet", deviceId: "device-identity", deviceIdPrefixes: [], isProvider: false, isConsumer: false };
    await signAndSubmit({...base, msgType: 4, sequence: 1});
    await signAndSubmit({...base, msgType: 2, deviceId: "", deviceIdPrefixes: ["device-"], sequence: 2});
    expect((await destination.matchCrossDomainConsent(adminA.address, board.address, "device-identity"))[0]).to.equal(true);
    await signAndSubmit({...base, msgType: 5, sequence: 3});
    // Revoking the relayed device-identity mirror must NOT affect the match: matchCrossDomainConsent
    // only ever consumed domainRelations + remoteBoardConsents (M13-M25), never remoteDeviceIdentities.
    expect((await destination.matchCrossDomainConsent(adminA.address, board.address, "device-identity"))[0]).to.equal(true);
    await expect(source.connect(board).declareDeviceIdentity("duplicate")).to.not.be.reverted;
    await expect(source.connect(adminB).declareDeviceIdentity("duplicate")).to.be.revertedWith("DeviceId bound to another board");
  });

  it("keeps an already issued bounded lease until expiry, then permits permissionless cleanup", async function () {
    const [admin, leaser, cleaner, consumerSigner] = await ethers.getSigners();
    const Consent = await ethers.getContractFactory("FederationConsent");
    const consent = await Consent.deploy(admin.address);
    const Trust = await ethers.getContractFactory("OnboardingTrust");
    const trust = await Trust.deploy(await consent.getAddress());
    await trust.requestOnboarding("node-ttl", leaser.address);
    await trust.connect(leaser).approve(0);
    const Registry = await ethers.getContractFactory("LeasingRegistry");
    const registry = await Registry.deploy(await trust.getAddress(), await consent.getAddress(), 30 * 24 * 60 * 60);

    const policyHash = ethers.keccak256(ethers.toUtf8Bytes("ttl-cleanup-policy"));
    await consent.activatePolicy(policyHash, 1);
    await consent.registerTrustedRemoteSigner(consumerSigner.address, consumerSigner.address);
    // FIX 2 preconditions: LeasingRegistry now re-verifies domain relation, device identity and
    // board consent on-chain (see LeasingRegistry.sol's _authorizeGatewayChecks), mirroring the
    // provider Gateway's own pre-checks -- these must be declared for the request to authorize.
    await consent.declareDomainRelation(consumerSigner.address, true, false);
    await consent.connect(leaser).declareDeviceIdentity("node-ttl");
    await consent.connect(leaser).declareBoardConsent(consumerSigner.address, "ttl-stack", ["node-"]);

    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const request = {
      deviceId: "node-ttl", consumerDomainId: consumerSigner.address, providerDomainId: admin.address,
      nonce: 1, issuedAt: now, expiresAt: now + 100, policyHash, policyVersion: 1, operation: 0,
    };
    const network = await ethers.provider.getNetwork();
    const types = { FederatedLeaseRequest: [
      { name: "deviceId", type: "string" }, { name: "consumerDomainId", type: "address" },
      { name: "providerDomainId", type: "address" }, { name: "nonce", type: "uint256" },
      { name: "issuedAt", type: "uint64" }, { name: "expiresAt", type: "uint64" },
      { name: "policyHash", type: "bytes32" }, { name: "policyVersion", type: "uint64" },
      { name: "operation", type: "uint8" },
    ] };
    const signature = ethers.Signature.from(await consumerSigner.signTypedData(
      { name: "S4TFederatedLease", version: "1", chainId: network.chainId, verifyingContract: await registry.getAddress() },
      types, request));

    await registry.leaseNodeUntilFederated(request, signature.v, signature.r, signature.s);
    expect((await registry.leases("node-ttl"))[2]).to.equal(now + 100);
    await expect(registry.connect(cleaner).releaseExpired("node-ttl")).to.be.revertedWith("Lease not expired");
    await ethers.provider.send("evm_increaseTime", [101]); await ethers.provider.send("evm_mine", []);
    await registry.connect(cleaner).releaseExpired("node-ttl");
    expect((await registry.leases("node-ttl"))[0]).to.equal(false);
  });
});
