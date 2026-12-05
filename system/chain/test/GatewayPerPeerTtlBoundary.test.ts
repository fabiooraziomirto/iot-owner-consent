import { expect } from "chai";
import { ethers } from "hardhat";

// Pre-submission review, P0 #7 (paper/REVIEW_PRE_SUBMISSION.md): the provider Gateway enforces a
// PER-PEER TTL cap (gateway/app/federated_leasing.py:159, `peer["maxTtlSeconds"]`, read from
// deploy/domain-*/state/config/federated-leasing-policy.json -- 3600s/1h in the real deployed
// policy) before ever signing/forwarding a federated lease request. LeasingRegistry.sol only
// enforces a single PROTOCOL-WIDE cap (`maxLeaseTtlSeconds`, e.g. 30 days), never a per-peer one --
// there is no on-chain representation of "this consumer's cap is smaller than the global one".
// Consequence: a request with a TTL strictly between the two caps is exactly what the Gateway
// would reject as "Requested TTL exceeds provider policy", but LeasingRegistry has no way to
// reject it -- submitted directly, bypassing the Gateway, it succeeds. This is not a forgeable
// signature or a replayable nonce (those remain rejected, see TrustBoundaryFailure.test.ts's
// TTL-CAP case, which tests a TTL beyond the GLOBAL cap, a different boundary from this one): it
// is a real gap between "on-chain-checkable" and "actually checked on-chain" that
// paper/main.tex's Implementation section already discloses (per-peer cap "enforced only at this
// layer") -- this test demonstrates the gap firing, not just states it.
describe("Gateway per-peer TTL cap vs. protocol-wide on-chain cap (paper P0 #7)", function () {
  const TYPES = { FederatedLeaseRequest: [
    { name: "deviceId", type: "string" }, { name: "consumerDomainId", type: "address" },
    { name: "providerDomainId", type: "address" }, { name: "nonce", type: "uint256" },
    { name: "issuedAt", type: "uint64" }, { name: "expiresAt", type: "uint64" },
    { name: "policyHash", type: "bytes32" }, { name: "policyVersion", type: "uint64" },
    { name: "operation", type: "uint8" },
  ] };

  // Mirrors the real deployed policy's per-peer cap (deploy/domain-a/state/config/
  // federated-leasing-policy.json: "maxTtlSeconds": 3600) -- what gateway/app/federated_leasing.py
  // would enforce as `peer["maxTtlSeconds"]` before ever signing a request for this consumer.
  const GATEWAY_PER_PEER_TTL_CAP = 3600; // 1 hour
  // The protocol-wide cap LeasingRegistry.sol actually enforces on-chain (main.tex cites a
  // deployed value of 30 days for this cap elsewhere in the evaluation).
  const PROTOCOL_WIDE_TTL_CAP = 30 * 24 * 60 * 60; // 30 days

  function gatewayWouldAccept(expiresAt: number, now: number): boolean {
    // The exact condition from gateway/app/federated_leasing.py:159, re-expressed here only to
    // make the boundary explicit -- this test never imports or executes Python; it is a
    // documentation-grade mirror of that one line, kept deliberately trivial.
    return expiresAt - now <= GATEWAY_PER_PEER_TTL_CAP;
  }

  async function deployFixture() {
    const [providerAdmin, consumerSigner, board] = await ethers.getSigners();

    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    const consent = await FederationConsent.deploy(providerAdmin.address);

    const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
    const trust = await OnboardingTrust.deploy(await consent.getAddress());

    const LeasingRegistry = await ethers.getContractFactory("LeasingRegistry");
    const registry = await LeasingRegistry.deploy(await trust.getAddress(), await consent.getAddress(), PROTOCOL_WIDE_TTL_CAP);

    await trust.requestOnboarding("device-ttl-01", consumerSigner.address);
    await trust.connect(consumerSigner).approve(0);

    const policyHash = ethers.keccak256(ethers.toUtf8Bytes("provider-policy-v1"));
    await consent.activatePolicy(policyHash, 1);
    await consent.registerTrustedRemoteSigner(consumerSigner.address, consumerSigner.address);
    await consent.declareDomainRelation(consumerSigner.address, true, false);
    await consent.connect(board).declareDeviceIdentity("device-ttl-01");
    await consent.connect(board).declareBoardConsent(consumerSigner.address, "ttl-stack", ["device-ttl-"]);

    const network = await ethers.provider.getNetwork();
    const domain = { name: "S4TFederatedLease", version: "1", chainId: network.chainId, verifyingContract: await registry.getAddress() };

    return { providerAdmin, consumerSigner, registry, policyHash, domain };
  }

  async function sign(signer: any, domain: any, request: any) {
    const signature = ethers.Signature.from(await signer.signTypedData(domain, TYPES, request));
    return { v: signature.v, r: signature.r, s: signature.s };
  }

  it("a TTL between the Gateway's per-peer cap and the protocol-wide cap is rejected by the Gateway's own check but accepted directly on-chain", async function () {
    const { registry, consumerSigner, providerAdmin, policyHash, domain } = await deployFixture();
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    // 2 hours: exceeds the Gateway's 1-hour per-peer cap, well inside the 30-day protocol cap.
    const expiresAt = now + 2 * 3600;

    expect(gatewayWouldAccept(expiresAt, now)).to.equal(false);

    const request = {
      deviceId: "device-ttl-01", consumerDomainId: consumerSigner.address,
      providerDomainId: providerAdmin.address, nonce: 1, issuedAt: now, expiresAt,
      policyHash, policyVersion: 1, operation: 0,
    };
    const { v, r, s } = await sign(consumerSigner, domain, request);

    // Same request the Gateway would have refused to forward, submitted directly to the
    // contract: LeasingRegistry has no notion of a per-peer cap, so it is accepted.
    await expect(registry.leaseNodeUntilFederated(request, v, r, s))
      .to.emit(registry, "FederatedLeaseCreated");
    const lease = await registry.leases("device-ttl-01");
    expect(lease[0]).to.equal(true);
  });

  it("control: a TTL beyond the protocol-wide cap is still rejected on-chain regardless of the per-peer boundary", async function () {
    const { registry, consumerSigner, providerAdmin, policyHash, domain } = await deployFixture();
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const expiresAt = now + PROTOCOL_WIDE_TTL_CAP + 3600; // beyond the global cap too

    const request = {
      deviceId: "device-ttl-01", consumerDomainId: consumerSigner.address,
      providerDomainId: providerAdmin.address, nonce: 1, issuedAt: now, expiresAt,
      policyHash, policyVersion: 1, operation: 0,
    };
    const { v, r, s } = await sign(consumerSigner, domain, request);

    await expect(registry.leaseNodeUntilFederated(request, v, r, s)).to.be.reverted;
  });
});
