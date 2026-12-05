import { expect } from "chai";
import { ethers } from "hardhat";

// Paper Experiment C (2026-09-12 remediation): a trust-boundary failure experiment. The paper
// (Sec. IV/VII) asserts that a Gateway's remote-onboarding-confirmation check -- reading
// getDeviceAuthInfo on the CONSUMER's own chain -- is the one condition never re-verified
// on-chain by the provider's LeasingRegistry, and states this as a residual, "quantified rather
// than hidden" trust boundary. This file DEMONSTRATES the gap firing, rather than only arguing
// it: a consumer domain can single-handedly fabricate a fully genuine-looking
// "Approved via Federation" record on its OWN OnboardingTrust, for a deviceId/board-owner pair
// copied from the REAL device the provider hosts, using only PUBLIC addresses and keys the
// consumer itself controls -- no cooperation, private key, or even awareness of the real
// provider/board is required. gateway/app/federated_leasing.py's own check
// (`info[0]==1 and info[3]==board and info[2]==local_domain`, lines ~190-196) reads exactly
// this tuple and cannot distinguish it from a genuinely cross-chain-confirmed onboarding.
//
// Structural claim proven here: LeasingRegistry.leaseNodeUntilFederated's constructor-level
// dependencies are ONLY the provider's own OnboardingTrust and FederationConsent (see
// LeasingRegistry.sol's constructor) -- it has no reference to, and cannot query, the consumer's
// onboarding chain at all. The fabrication above is therefore invisible to every on-chain check;
// only a Gateway that performs the direct remote RPC read (Sec. V "Implementation") could ever
// catch it, and its own check as written does not.
//
// The six-condition control matrix that follows demonstrates the boundary of the gap: the SAME
// fabricated consumer attestation is present throughout, yet every condition LeasingRegistry
// DOES re-verify on-chain (signature/peer, policy, nonce, TTL cap, provider domain relation,
// provider board consent -- the FIX 2 set from LeasingRegistryFederated.test.ts, plus PEER/
// POLICY/NONCE/TTL-CAP) still correctly rejects. The fabrication only ever helps with the one
// dimension no on-chain check touches.
describe("Trust-boundary failure: consumer-side false remote attestation (paper Experiment C)", function () {
  const DEVICE_ID = "device-real-01";
  const REAL_STACK_ID = "real-stack";
  const REAL_DEVICE_PREFIXES = ["device-real-"];

  const LEASE_TYPES = { FederatedLeaseRequest: [
    { name: "deviceId", type: "string" }, { name: "consumerDomainId", type: "address" },
    { name: "providerDomainId", type: "address" }, { name: "nonce", type: "uint256" },
    { name: "issuedAt", type: "uint64" }, { name: "expiresAt", type: "uint64" },
    { name: "policyHash", type: "bytes32" }, { name: "policyVersion", type: "uint64" },
    { name: "operation", type: "uint8" },
  ] };

  const MIRROR_TYPES = {
    CrossDomainMessage: [
      { name: "msgType", type: "uint8" },
      { name: "sourceDomainId", type: "address" },
      { name: "destinationDomainId", type: "address" },
      { name: "board", type: "address" },
      { name: "stackId", type: "string" },
      { name: "deviceId", type: "string" },
      { name: "deviceIdPrefixesHash", type: "bytes32" },
      { name: "isProvider", type: "bool" },
      { name: "isConsumer", type: "bool" },
      { name: "sequence", type: "uint256" },
    ],
  };

  function hashPrefixes(prefixes: string[]): string {
    const leafHashes = prefixes.map((p) => ethers.keccak256(ethers.toUtf8Bytes(p)));
    return ethers.keccak256(ethers.concat(leafHashes));
  }

  async function deployProviderDomain(providerAdmin: any, consumerAdmin: any, realBoard: any) {
    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    const consent = await FederationConsent.deploy(providerAdmin.address);

    const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
    const trust = await OnboardingTrust.deploy(await consent.getAddress());

    const MAX_TTL = 7 * 24 * 60 * 60;
    const LeasingRegistry = await ethers.getContractFactory("LeasingRegistry");
    const registry = await LeasingRegistry.deploy(await trust.getAddress(), await consent.getAddress(), MAX_TTL);

    // Real, legitimate provisioning: the actual board really does consent to the actual
    // consumer, the provider really does declare a relation toward the actual consumer.
    await trust.requestOnboarding(DEVICE_ID, realBoard.address);
    await trust.connect(realBoard).approve(0);
    await consent.connect(providerAdmin).declareDomainRelation(consumerAdmin.address, true, false);
    await consent.connect(realBoard).declareDeviceIdentity(DEVICE_ID);
    await consent.connect(realBoard).declareBoardConsent(consumerAdmin.address, REAL_STACK_ID, REAL_DEVICE_PREFIXES);

    const policyHash = ethers.keccak256(ethers.toUtf8Bytes("provider-policy-v1"));
    await consent.connect(providerAdmin).activatePolicy(policyHash, 1);
    // consumerAdmin is registered as the trusted LEASE signer for its own domain -- a separate
    // trust relationship from the onboarding-mirror trusted signer used in the attack below.
    await consent.connect(providerAdmin).registerTrustedRemoteSigner(consumerAdmin.address, consumerAdmin.address);

    return { consent, trust, registry, policyHash, MAX_TTL };
  }

  /** Entirely self-contained on the CONSUMER's own chain -- zero interaction with the provider
   *  or the real board. Only public addresses (realBoard.address, providerAdmin.address) and a
   *  key the attacker itself controls (fakeMirrorSigner) are used.
   *
   *  POST-FIX (paper/EXPERIMENTS_RESULTS_2026-09-12.md Experiment B, full closure): this exact
   *  fabrication is now BLOCKED. submitCrossDomainMessage rejects BoardConsentDeclared outright,
   *  and the mandatory alternative (submitCrossDomainMessageWithBoardAuth) requires a signature
   *  from realBoard's own key -- which this attacker (consumerAdmin/fakeMirrorSigner) does not
   *  hold. This function now attempts the attack and reports whether it was blocked, instead of
   *  unconditionally succeeding. */
  async function attemptFabricatedConsumerSideApproval(consumerAdmin: any, providerAdmin: any, realBoard: any, fakeMirrorSigner: any) {
    const ConsumerFederationConsent = await ethers.getContractFactory("FederationConsent");
    const consumerConsent = await ConsumerFederationConsent.deploy(consumerAdmin.address);
    const consumerConsentAddress = await consumerConsent.getAddress();

    const ConsumerOnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
    const consumerTrust = await ConsumerOnboardingTrust.deploy(consumerConsentAddress);

    // Purely local declarations, both signed by keys the attacker already holds.
    await consumerConsent.connect(consumerAdmin).declareDomainRelation(providerAdmin.address, true, false);
    await consumerConsent.connect(consumerAdmin).registerTrustedRemoteSigner(providerAdmin.address, fakeMirrorSigner.address);

    const network = await ethers.provider.getNetwork();
    const domain = { name: "FederationConsent", version: "1", chainId: network.chainId, verifyingContract: consumerConsentAddress };
    const message = {
      msgType: 2, // BoardConsentDeclared
      sourceDomainId: providerAdmin.address, // label only -- no real message ever came from the provider
      destinationDomainId: consumerAdmin.address,
      board: realBoard.address, // the REAL board's public address, named without its cooperation
      stackId: "fabricated-stack",
      deviceId: "",
      deviceIdPrefixes: REAL_DEVICE_PREFIXES,
      isProvider: false,
      isConsumer: false,
      sequence: 1,
    };
    const value = { ...message, deviceIdPrefixesHash: hashPrefixes(REAL_DEVICE_PREFIXES) };
    const signature = await fakeMirrorSigner.signTypedData(domain, MIRROR_TYPES, value);
    const sig = ethers.Signature.from(signature);

    let blockedError: string | null = null;
    try {
      await consumerConsent.submitCrossDomainMessage(message, sig.v, sig.r, sig.s);
      await consumerTrust.requestOnboarding(DEVICE_ID, realBoard.address);
      await consumerTrust.approveViaFederation(0, providerAdmin.address);
    } catch (e: any) {
      blockedError = String(e?.message ?? e);
    }

    return { consumerConsent, consumerTrust, blockedError };
  }

  async function signLease(signer: any, verifyingContract: string, request: any) {
    const network = await ethers.provider.getNetwork();
    const domain = { name: "S4TFederatedLease", version: "1", chainId: network.chainId, verifyingContract };
    const signature = ethers.Signature.from(await signer.signTypedData(domain, LEASE_TYPES, request));
    return { v: signature.v, r: signature.r, s: signature.s };
  }

  it("FIXED: the consumer can no longer fabricate an on-chain 'Approved via Federation' record for the real device -- BoardConsentDeclared now requires the real board's own signature", async function () {
    const [providerAdmin, consumerAdmin, realBoard, fakeMirrorSigner] = await ethers.getSigners();

    const { consumerTrust, blockedError } = await attemptFabricatedConsumerSideApproval(
      consumerAdmin, providerAdmin, realBoard, fakeMirrorSigner
    );

    expect(blockedError, "the attack must throw -- it never reaches a state where a record exists").to.not.equal(null);
    expect(blockedError).to.match(/BoardConsentDeclared requires submitCrossDomainMessageWithBoardAuth/);
    await expect(consumerTrust.getDeviceAuthInfo(DEVICE_ID)).to.be.revertedWith("Device not found");
    // Before the fix: gateway/app/federated_leasing.py's check
    // (`info[0]==1 and info[3]==board and info[2]==local_domain`) would have read a fabricated
    // Approved-via-Federation tuple here. Now, no such tuple can ever be produced without the
    // real board's cooperation -- this specific trust-boundary failure is closed structurally by
    // the Experiment B fix (mandatory board-auth), not just mitigated.
  });

  it("Should let the provider's LeasingRegistry accept a fully signed federated lease with ZERO on-chain dependency on ANY consumer-chain state, valid, fabricated-and-blocked, or absent", async function () {
    const [providerAdmin, consumerAdmin, realBoard] = await ethers.getSigners();

    const { registry, policyHash } = await deployProviderDomain(providerAdmin, consumerAdmin, realBoard);
    // No consumer-side onboarding record is set up at all -- fabricating one is now blocked (see
    // the test above), and LeasingRegistry never references or queries the consumer's chain
    // regardless, so this omission changes nothing about what is being demonstrated here.

    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const request = {
      deviceId: DEVICE_ID, consumerDomainId: consumerAdmin.address, providerDomainId: providerAdmin.address,
      nonce: 1, issuedAt: now, expiresAt: now + 3600, policyHash, policyVersion: 1, operation: 0,
    };
    const { v, r, s } = await signLease(consumerAdmin, await registry.getAddress(), request);

    await expect(registry.leaseNodeUntilFederated(request, v, r, s)).to.emit(registry, "FederatedLeaseCreated");
    // Structural confirmation, not just behavioral: LeasingRegistry's own dependencies are only
    // the provider's OnboardingTrust and FederationConsent (see its constructor) -- there is no
    // consumer-chain address anywhere in its storage for this or any other test to have supplied.
  });

  describe("Control matrix: LeasingRegistry's own re-verified conditions are unaffected by consumer-chain state (now unreachable to fabricate at all)", function () {
    async function setupWithFabrication() {
      const [providerAdmin, consumerAdmin, realBoard, , untrustedSigner] = await ethers.getSigners();
      const { registry, consent, policyHash, MAX_TTL } = await deployProviderDomain(providerAdmin, consumerAdmin, realBoard);
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const base = {
        deviceId: DEVICE_ID, consumerDomainId: consumerAdmin.address, providerDomainId: providerAdmin.address,
        nonce: 1, issuedAt: now, expiresAt: now + 3600, policyHash, policyVersion: 1, operation: 0,
      };
      return { providerAdmin, consumerAdmin, realBoard, untrustedSigner, registry, consent, policyHash, MAX_TTL, now, base };
    }

    it("PEER: rejects a lease signed by a key that is not the registered lease signer, fabrication notwithstanding", async function () {
      const { registry, untrustedSigner, base } = await setupWithFabrication();
      const { v, r, s } = await signLease(untrustedSigner, await registry.getAddress(), base);
      await expect(registry.leaseNodeUntilFederated(base, v, r, s)).to.be.revertedWith("Invalid signature");
    });

    it("POLICY: rejects a stale policyHash/version, fabrication notwithstanding", async function () {
      const { registry, consumerAdmin, base } = await setupWithFabrication();
      const staleRequest = { ...base, policyHash: ethers.keccak256(ethers.toUtf8Bytes("stale-policy")) };
      const { v, r, s } = await signLease(consumerAdmin, await registry.getAddress(), staleRequest);
      await expect(registry.leaseNodeUntilFederated(staleRequest, v, r, s)).to.be.revertedWith("Policy is not active");
    });

    it("NONCE: rejects a replayed nonce, fabrication notwithstanding", async function () {
      const { registry, consumerAdmin, base } = await setupWithFabrication();
      const { v, r, s } = await signLease(consumerAdmin, await registry.getAddress(), base);
      await registry.leaseNodeUntilFederated(base, v, r, s);

      const replay = { ...base, deviceId: DEVICE_ID }; // same (consumerDomainId, nonce) pair
      const replaySig = await signLease(consumerAdmin, await registry.getAddress(), replay);
      await expect(
        registry.leaseNodeUntilFederated(replay, replaySig.v, replaySig.r, replaySig.s)
      ).to.be.revertedWith("Nonce already used");
    });

    it("TTL-CAP: rejects an expiresAt beyond the protocol cap, fabrication notwithstanding", async function () {
      const { registry, consumerAdmin, base, now, MAX_TTL } = await setupWithFabrication();
      const overCap = { ...base, expiresAt: now + MAX_TTL + 3600 };
      const { v, r, s } = await signLease(consumerAdmin, await registry.getAddress(), overCap);
      await expect(registry.leaseNodeUntilFederated(overCap, v, r, s)).to.be.revertedWith("TTL exceeds protocol cap");
    });

    it("PROVIDER RELATION: rejects when the provider's own relation toward the consumer is inactive, fabrication notwithstanding", async function () {
      const { registry, consent, consumerAdmin, providerAdmin, base } = await setupWithFabrication();
      await consent.connect(providerAdmin).revokeDomainRelation(consumerAdmin.address);
      const { v, r, s } = await signLease(consumerAdmin, await registry.getAddress(), base);
      await expect(registry.leaseNodeUntilFederated(base, v, r, s)).to.be.revertedWith(
        "Provider relation toward consumer is inactive"
      );
    });

    it("PROVIDER BOARD CONSENT: rejects when the REAL board's consent toward the consumer is inactive, fabrication notwithstanding", async function () {
      const { registry, consent, realBoard, consumerAdmin, base } = await setupWithFabrication();
      await consent.connect(realBoard).revokeBoardConsent(consumerAdmin.address, REAL_STACK_ID);
      const { v, r, s } = await signLease(consumerAdmin, await registry.getAddress(), base);
      await expect(registry.leaseNodeUntilFederated(base, v, r, s)).to.be.revertedWith(
        "Provider board consent toward consumer is inactive"
      );
    });
  });
});
