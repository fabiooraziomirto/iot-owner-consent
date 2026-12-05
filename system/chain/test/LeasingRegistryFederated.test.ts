import { expect } from "chai";
import { ethers } from "hardhat";

// Security-parity fix (post-M27 review, see CLAUDE.md sezione 4): peer/policy/nonce/TTL-cap for a
// federated lease request used to be verified only off-chain, in gateway/app/federated_leasing.py,
// with no access control at all on LeasingRegistry.leaseNodeUntil/renewLeaseUntil/releaseNode.
// This suite proves the same four checks are now re-verified on-chain, authoritatively, exactly
// the way OnboardingTrustFederation.test.ts already proves for the onboarding path.
describe("LeasingRegistry federated lease signature/policy/nonce/TTL parity", function () {
  const TYPES = { FederatedLeaseRequest: [
    { name: "deviceId", type: "string" }, { name: "consumerDomainId", type: "address" },
    { name: "providerDomainId", type: "address" }, { name: "nonce", type: "uint256" },
    { name: "issuedAt", type: "uint64" }, { name: "expiresAt", type: "uint64" },
    { name: "policyHash", type: "bytes32" }, { name: "policyVersion", type: "uint64" },
    { name: "operation", type: "uint8" },
  ] };

  async function deployFixture() {
    const [providerAdmin, otherAdmin, consumerSigner, untrustedSigner, board] = await ethers.getSigners();

    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    const consent = await FederationConsent.deploy(providerAdmin.address);

    const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
    const trust = await OnboardingTrust.deploy(await consent.getAddress());

    const MAX_TTL = 7 * 24 * 60 * 60; // 7 days, deliberately short so the cap test is exercisable
    const LeasingRegistry = await ethers.getContractFactory("LeasingRegistry");
    const registry = await LeasingRegistry.deploy(await trust.getAddress(), await consent.getAddress(), MAX_TTL);

    await trust.requestOnboarding("device-fed-01", consumerSigner.address);
    await trust.connect(consumerSigner).approve(0);

    const policyHash = ethers.keccak256(ethers.toUtf8Bytes("provider-policy-v1"));
    await consent.activatePolicy(policyHash, 1);
    await consent.registerTrustedRemoteSigner(consumerSigner.address, consumerSigner.address);

    // FIX 2 preconditions: LeasingRegistry now re-verifies, on-chain, the same domain-relation/
    // device-identity/board-consent checks the provider Gateway used to be the only one enforcing
    // (see LeasingRegistry.sol's _authorizeGatewayChecks) -- these must be declared for
    // "device-fed-01" to authorize, same as a real Gateway would require before ever signing.
    await consent.declareDomainRelation(consumerSigner.address, true, false);
    await consent.connect(board).declareDeviceIdentity("device-fed-01");
    await consent.connect(board).declareBoardConsent(consumerSigner.address, "fed-stack", ["device-fed-"]);

    const network = await ethers.provider.getNetwork();
    const domain = { name: "S4TFederatedLease", version: "1", chainId: network.chainId, verifyingContract: await registry.getAddress() };

    return { providerAdmin, otherAdmin, consumerSigner, untrustedSigner, board, consent, trust, registry, policyHash, domain, MAX_TTL };
  }

  async function sign(signer: any, domain: any, request: any) {
    const signature = ethers.Signature.from(await signer.signTypedData(domain, TYPES, request));
    return { v: signature.v, r: signature.r, s: signature.s };
  }

  function baseRequest(overrides: any, { consumerSigner, providerAdmin, policyHash, now }: any) {
    return {
      deviceId: "device-fed-01",
      consumerDomainId: consumerSigner.address,
      providerDomainId: providerAdmin.address,
      nonce: 1,
      issuedAt: now,
      expiresAt: now + 3600,
      policyHash,
      policyVersion: 1,
      operation: 0,
      ...overrides,
    };
  }

  it("accepts a correctly signed, in-policy, in-cap request and re-emits it as authoritative on-chain state", async function () {
    const { registry, consumerSigner, providerAdmin, policyHash, domain } = await deployFixture();
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const request = baseRequest({}, { consumerSigner, providerAdmin, policyHash, now });
    const { v, r, s } = await sign(consumerSigner, domain, request);

    await expect(registry.leaseNodeUntilFederated(request, v, r, s))
      .to.emit(registry, "FederatedLeaseCreated");
    const lease = await registry.leases("device-fed-01");
    expect(lease[0]).to.equal(true);
    expect(lease[1]).to.equal(consumerSigner.address);
    expect(await registry.usedLeaseNonce(consumerSigner.address, 1)).to.equal(true);
  });

  it("PEER: rejects a request signed by a key that is not the registered trustedRemoteSigner for that consumer domain", async function () {
    const { registry, consumerSigner, untrustedSigner, providerAdmin, policyHash, domain } = await deployFixture();
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const request = baseRequest({}, { consumerSigner, providerAdmin, policyHash, now });
    const { v, r, s } = await sign(untrustedSigner, domain, request); // wrong signer

    await expect(registry.leaseNodeUntilFederated(request, v, r, s)).to.be.revertedWith("Invalid signature");
  });

  it("PEER: rejects a request whose consumer domain has no registered trustedRemoteSigner at all", async function () {
    const { registry, untrustedSigner, providerAdmin, policyHash, domain } = await deployFixture();
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const request = baseRequest(
      { consumerDomainId: untrustedSigner.address },
      { consumerSigner: untrustedSigner, providerAdmin, policyHash, now }
    );
    const { v, r, s } = await sign(untrustedSigner, domain, request);

    await expect(registry.leaseNodeUntilFederated(request, v, r, s)).to.be.revertedWith("Consumer domain not trusted");
  });

  it("PEER: rejects a request addressed to a different provider", async function () {
    const { registry, consumerSigner, otherAdmin, policyHash, domain } = await deployFixture();
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const request = baseRequest({ providerDomainId: otherAdmin.address }, { consumerSigner, providerAdmin: otherAdmin, policyHash, now });
    const { v, r, s } = await sign(consumerSigner, domain, request);

    await expect(registry.leaseNodeUntilFederated(request, v, r, s)).to.be.revertedWith("Not addressed to this provider");
  });

  it("POLICY: rejects a request whose policyHash/policyVersion does not match what is active on-chain", async function () {
    const { registry, consumerSigner, providerAdmin, domain } = await deployFixture();
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const staleHash = ethers.keccak256(ethers.toUtf8Bytes("stale-policy"));
    const request = baseRequest({ policyHash: staleHash }, { consumerSigner, providerAdmin, policyHash: staleHash, now });
    const { v, r, s } = await sign(consumerSigner, domain, request);

    await expect(registry.leaseNodeUntilFederated(request, v, r, s)).to.be.revertedWith("Policy is not active");
  });

  it("NONCE: rejects a replayed nonce for the same consumer domain even with an otherwise valid signature", async function () {
    const { registry, consumerSigner, providerAdmin, policyHash, domain } = await deployFixture();
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const request = baseRequest({}, { consumerSigner, providerAdmin, policyHash, now });
    const { v, r, s } = await sign(consumerSigner, domain, request);
    await registry.leaseNodeUntilFederated(request, v, r, s);

    // Different device, same (consumerDomainId, nonce) pair -- nonce dedup is keyed on the pair,
    // not on deviceId, so this must be rejected purely on replay grounds.
    const replay = { ...request, deviceId: "device-fed-02" };
    const replaySig = await sign(consumerSigner, domain, replay);
    await expect(
      registry.leaseNodeUntilFederated(replay, replaySig.v, replaySig.r, replaySig.s)
    ).to.be.revertedWith("Nonce already used");
  });

  it("TTL-CAP: rejects an expiresAt beyond the protocol-wide maxLeaseTtlSeconds even though the request is otherwise fully authorized", async function () {
    const { registry, consumerSigner, providerAdmin, policyHash, domain, MAX_TTL } = await deployFixture();
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const request = baseRequest({ expiresAt: now + MAX_TTL + 3600 }, { consumerSigner, providerAdmin, policyHash, now });
    const { v, r, s } = await sign(consumerSigner, domain, request);

    await expect(registry.leaseNodeUntilFederated(request, v, r, s)).to.be.revertedWith("TTL exceeds protocol cap");
  });

  it("TTL-CAP: only this domain's admin (FederationConsent.domainAdmin) can raise or lower the cap", async function () {
    const { registry, consumerSigner, providerAdmin } = await deployFixture();
    await expect(registry.connect(consumerSigner).setMaxLeaseTtlSeconds(1000)).to.be.revertedWith("Not the domain admin");
    await expect(registry.connect(providerAdmin).setMaxLeaseTtlSeconds(1000))
      .to.emit(registry, "MaxLeaseTtlUpdated").withArgs(1000);
    expect(await registry.maxLeaseTtlSeconds()).to.equal(1000);
  });

  it("renew and federated release require a fresh signature from the same consumer and reject a stranger's", async function () {
    const { registry, consumerSigner, untrustedSigner, providerAdmin, policyHash, domain } = await deployFixture();
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const create = baseRequest({}, { consumerSigner, providerAdmin, policyHash, now });
    const createSig = await sign(consumerSigner, domain, create);
    await registry.leaseNodeUntilFederated(create, createSig.v, createSig.r, createSig.s);

    const renew = { ...create, nonce: 2, expiresAt: now + 7200, operation: 1 };
    const badRenewSig = await sign(untrustedSigner, domain, renew);
    await expect(registry.renewLeaseUntilFederated(renew, badRenewSig.v, badRenewSig.r, badRenewSig.s))
      .to.be.revertedWith("Invalid signature");

    const renewSig = await sign(consumerSigner, domain, renew);
    await registry.renewLeaseUntilFederated(renew, renewSig.v, renewSig.r, renewSig.s);
    expect((await registry.leases("device-fed-01"))[2]).to.equal(now + 7200);

    const release = { ...create, nonce: 3, operation: 2 };
    const releaseSig = await sign(consumerSigner, domain, release);
    await expect(registry.releaseNodeFederated(release, releaseSig.v, releaseSig.r, releaseSig.s))
      .to.emit(registry, "NodeReleased").withArgs("device-fed-01", consumerSigner.address);
    expect((await registry.leases("device-fed-01"))[0]).to.equal(false);
  });

  it("rejects a signed request for the wrong operation code (e.g. a renew signature replayed against the create entry point)", async function () {
    const { registry, consumerSigner, providerAdmin, policyHash, domain } = await deployFixture();
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const request = baseRequest({ operation: 1 }, { consumerSigner, providerAdmin, policyHash, now });
    const { v, r, s } = await sign(consumerSigner, domain, request);

    await expect(registry.leaseNodeUntilFederated(request, v, r, s)).to.be.revertedWith("Wrong operation for this call");
  });

  // FIX 2 (security): before this fix, a fully signed/in-policy/in-cap request could create,
  // renew or release a federated lease directly on-chain, bypassing every check the provider's
  // own Gateway performs before it would ever sign and forward such a request (domain relation,
  // device identity, board consent -- see CLAUDE.md sez. 5, "Gateway del provider come secondo
  // attestor fidato", confirmed empirically in M27-M31 scenario 2). These tests demonstrate each
  // bypass is now closed directly on LeasingRegistry, with no Gateway involved at all.
  describe("GATEWAY BYPASS (FIX 2): on-chain re-verification of domain relation / device identity / board consent", function () {
    it("rejects a direct create when the provider has no active domain relation toward the consumer, even with an otherwise fully valid signature", async function () {
      const { registry, consent, consumerSigner, providerAdmin, policyHash, domain } = await deployFixture();
      await consent.revokeDomainRelation(consumerSigner.address);

      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const request = baseRequest({}, { consumerSigner, providerAdmin, policyHash, now });
      const { v, r, s } = await sign(consumerSigner, domain, request);

      await expect(registry.leaseNodeUntilFederated(request, v, r, s))
        .to.be.revertedWith("Provider relation toward consumer is inactive");
    });

    it("rejects a direct create for a device whose board identity was never declared in FederationConsent", async function () {
      const { registry, trust, consumerSigner, providerAdmin, policyHash, domain } = await deployFixture();
      await trust.requestOnboarding("device-fed-unbound", consumerSigner.address);
      await trust.connect(consumerSigner).approve(1);

      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const request = baseRequest(
        { deviceId: "device-fed-unbound", nonce: 42 },
        { consumerSigner, providerAdmin, policyHash, now }
      );
      const { v, r, s } = await sign(consumerSigner, domain, request);

      await expect(registry.leaseNodeUntilFederated(request, v, r, s))
        .to.be.revertedWith("Provider board-device identity is not active");
    });

    it("accepts a create via a fully authorized (Gateway-equivalent) request, then rejects a direct renew after the board revokes its consent toward the consumer -- closes M27-M31 scenario 2", async function () {
      const { registry, consent, board, consumerSigner, providerAdmin, policyHash, domain } = await deployFixture();
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const create = baseRequest({}, { consumerSigner, providerAdmin, policyHash, now });
      const createSig = await sign(consumerSigner, domain, create);

      // Gateway-equivalent path: everything a real Gateway would itself check is satisfied here,
      // so the create must still succeed exactly as before this fix.
      await expect(registry.leaseNodeUntilFederated(create, createSig.v, createSig.r, createSig.s))
        .to.emit(registry, "FederatedLeaseCreated");

      // Board revokes its consent toward the consumer -- the Gateway would now reject any further
      // request for this device with a 403 ("Provider board consent toward consumer is inactive").
      // Pre-fix, a request submitted directly to LeasingRegistry (bypassing the Gateway entirely)
      // still succeeded because none of this was ever re-verified on-chain.
      await consent.connect(board).revokeBoardConsent(consumerSigner.address, "fed-stack");

      const renew = { ...create, nonce: 2, expiresAt: now + 7200, operation: 1 };
      const renewSig = await sign(consumerSigner, domain, renew);
      await expect(registry.renewLeaseUntilFederated(renew, renewSig.v, renewSig.r, renewSig.s))
        .to.be.revertedWith("Provider board consent toward consumer is inactive");
    });
  });

  // FIX 3 (liveness): before this fix, a bounded federated lease past its expiresAt stayed
  // isLeased=true until *someone* separately called the permissionless releaseExpired -- with no
  // economic incentive to do so, an expired lease could block the device indefinitely in practice.
  // leaseNode/leaseNodeUntilFederated now auto-release a stale expired lease lazily, as their own
  // first step, so whoever wants the device simply pays for it as a side effect of taking it.
  describe("LAZY AUTO-RELEASE (FIX 3): an expired lease no longer needs a separate releaseExpired call", function () {
    it("Should still revert with 'Node already leased' while the lease has not yet expired (unchanged behavior)", async function () {
      const { registry, consumerSigner, providerAdmin, policyHash, domain } = await deployFixture();
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const create = baseRequest({ expiresAt: now + 100 }, { consumerSigner, providerAdmin, policyHash, now });
      const createSig = await sign(consumerSigner, domain, create);
      await registry.leaseNodeUntilFederated(create, createSig.v, createSig.r, createSig.s);

      await expect(registry.connect(consumerSigner).leaseNode("device-fed-01"))
        .to.be.revertedWith("Node already leased");
    });

    it("Should let a new federated create succeed directly after the previous lease's TTL expires, with no prior releaseExpired call", async function () {
      const { registry, consumerSigner, providerAdmin, policyHash, domain } = await deployFixture();
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const create = baseRequest({ expiresAt: now + 100 }, { consumerSigner, providerAdmin, policyHash, now });
      const createSig = await sign(consumerSigner, domain, create);
      await registry.leaseNodeUntilFederated(create, createSig.v, createSig.r, createSig.s);

      await ethers.provider.send("evm_increaseTime", [101]);
      await ethers.provider.send("evm_mine", []);

      // No releaseExpired call in between -- the lease is still isLeased=true in storage at this
      // point, only past its expiresAt.
      const nextNow = (await ethers.provider.getBlock("latest"))!.timestamp;
      const second = baseRequest(
        { nonce: 2, issuedAt: nextNow, expiresAt: nextNow + 3600 },
        { consumerSigner, providerAdmin, policyHash, now: nextNow }
      );
      const secondSig = await sign(consumerSigner, domain, second);

      await expect(registry.leaseNodeUntilFederated(second, secondSig.v, secondSig.r, secondSig.s))
        .to.emit(registry, "LeaseExpired").withArgs("device-fed-01", consumerSigner.address)
        .and.to.emit(registry, "FederatedLeaseCreated");

      const lease = await registry.leases("device-fed-01");
      expect(lease.isLeased).to.equal(true);
      expect(lease.expiresAt).to.equal(nextNow + 3600);
    });

    it("Should let the local leaseNode succeed for the device's owner directly after a federated lease's TTL expires, with no prior releaseExpired call", async function () {
      const { registry, consumerSigner, providerAdmin, policyHash, domain } = await deployFixture();
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const create = baseRequest({ expiresAt: now + 100 }, { consumerSigner, providerAdmin, policyHash, now });
      const createSig = await sign(consumerSigner, domain, create);
      await registry.leaseNodeUntilFederated(create, createSig.v, createSig.r, createSig.s);

      await ethers.provider.send("evm_increaseTime", [101]);
      await ethers.provider.send("evm_mine", []);

      // consumerSigner is also "device-fed-01"'s registered OnboardingTrust owner in this fixture
      // (FIX 1 authorization). No releaseExpired call in between.
      await expect(registry.connect(consumerSigner).leaseNode("device-fed-01"))
        .to.emit(registry, "LeaseExpired").withArgs("device-fed-01", consumerSigner.address)
        .and.to.emit(registry, "NodeLeased").withArgs("device-fed-01", consumerSigner.address);

      const lease = await registry.leases("device-fed-01");
      expect(lease.isLeased).to.equal(true);
      expect(lease.leasedBy).to.equal(consumerSigner.address);
      expect(lease.expiresAt).to.equal(0); // local lease form, non-expiring
    });
  });
});
