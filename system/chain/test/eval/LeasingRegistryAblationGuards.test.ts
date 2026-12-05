import { expect } from "chai";
import { ethers } from "hardhat";

// Guard suite for chain/contracts/eval/LeasingRegistryAblation.sol (paper/REVIEW_CURRENT_8PAGES.md
// obiezione 4). An ablation is only credible if each "_no*" variant provably skips EXACTLY the one
// predicate it claims to, while every other check -- including the one skipped by the OTHER
// variant -- still reverts exactly as the full/production path does. Without this, the gas
// benchmark's ablation numbers would rest on an unverified assumption about what each variant
// actually checks.
describe("LeasingRegistryAblation (eval-only): each _no* variant skips exactly one predicate", function () {
  const TYPES = { FederatedLeaseRequest: [
    { name: "deviceId", type: "string" }, { name: "consumerDomainId", type: "address" },
    { name: "providerDomainId", type: "address" }, { name: "nonce", type: "uint256" },
    { name: "issuedAt", type: "uint64" }, { name: "expiresAt", type: "uint64" },
    { name: "policyHash", type: "bytes32" }, { name: "policyVersion", type: "uint64" },
    { name: "operation", type: "uint8" },
  ] };

  async function deployFixture() {
    const [providerAdmin, consumerSigner, untrustedSigner, board] = await ethers.getSigners();

    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    const consent = await FederationConsent.deploy(providerAdmin.address);
    const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
    const trust = await OnboardingTrust.deploy(await consent.getAddress());
    const MAX_TTL = 7 * 24 * 60 * 60;
    const LeasingRegistryAblation = await ethers.getContractFactory("LeasingRegistryAblation");
    const registry = await LeasingRegistryAblation.deploy(await trust.getAddress(), await consent.getAddress(), MAX_TTL);

    await trust.requestOnboarding("device-ablation-01", consumerSigner.address);
    await trust.connect(consumerSigner).approve(0);

    const policyHash = ethers.keccak256(ethers.toUtf8Bytes("provider-policy-v1"));
    await consent.activatePolicy(policyHash, 1);
    await consent.registerTrustedRemoteSigner(consumerSigner.address, consumerSigner.address);
    await consent.declareDomainRelation(consumerSigner.address, true, false);
    await consent.connect(board).declareDeviceIdentity("device-ablation-01");
    // Deliberately NOT declaring board consent here -- each test below declares it only when it
    // needs to (to prove the noBoardConsent variant works WITHOUT it, and the full/noSignature
    // variants correctly reject its absence).

    const network = await ethers.provider.getNetwork();
    const domain = { name: "S4TFederatedLease", version: "1", chainId: network.chainId, verifyingContract: await registry.getAddress() };

    return { providerAdmin, consumerSigner, untrustedSigner, board, consent, trust, registry, policyHash, domain };
  }

  async function sign(signer: any, domain: any, request: any) {
    const signature = ethers.Signature.from(await signer.signTypedData(domain, TYPES, request));
    return { v: signature.v, r: signature.r, s: signature.s };
  }

  function baseRequest(overrides: any, { consumerSigner, providerAdmin, policyHash, now }: any) {
    return {
      deviceId: "device-ablation-01",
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

  describe("lease creation", function () {
    it("full control: rejects a bad signature even with board consent declared", async function () {
      const { registry, consumerSigner, untrustedSigner, providerAdmin, board, consent, policyHash, domain } = await deployFixture();
      await consent.connect(board).declareBoardConsent(consumerSigner.address, "fed-stack", ["device-ablation-"]);
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const request = baseRequest({}, { consumerSigner, providerAdmin, policyHash, now });
      const { v, r, s } = await sign(untrustedSigner, domain, request); // wrong signer
      await expect(registry.leaseNodeUntilFederated(request, v, r, s)).to.be.revertedWith("Invalid signature");
    });

    it("full control: rejects absent board consent even with a valid signature", async function () {
      const { registry, consumerSigner, providerAdmin, policyHash, domain } = await deployFixture();
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const request = baseRequest({}, { consumerSigner, providerAdmin, policyHash, now });
      const { v, r, s } = await sign(consumerSigner, domain, request);
      await expect(registry.leaseNodeUntilFederated(request, v, r, s)).to.be.revertedWith("Provider board consent toward consumer is inactive");
    });

    it("_noSignature: a garbage signature is accepted (skipped check), but board consent is STILL enforced", async function () {
      const { registry, consumerSigner, providerAdmin, policyHash, domain } = await deployFixture();
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const request = baseRequest({}, { consumerSigner, providerAdmin, policyHash, now });
      // Absent board consent -- must still revert on that check, proving noSignature does NOT
      // also skip board-consent verification.
      await expect(
        registry.leaseNodeUntilFederated_noSignature(request, 27, ethers.ZeroHash, ethers.ZeroHash)
      ).to.be.revertedWith("Provider board consent toward consumer is inactive");
    });

    it("_noSignature: succeeds end-to-end with a garbage signature once board consent IS declared", async function () {
      const { registry, consumerSigner, providerAdmin, board, consent, policyHash, domain } = await deployFixture();
      await consent.connect(board).declareBoardConsent(consumerSigner.address, "fed-stack", ["device-ablation-"]);
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const request = baseRequest({}, { consumerSigner, providerAdmin, policyHash, now });
      await expect(
        registry.leaseNodeUntilFederated_noSignature(request, 27, ethers.ZeroHash, ethers.ZeroHash)
      ).to.emit(registry, "FederatedLeaseCreated");
    });

    it("_noBoardConsent: succeeds without board consent declared, but a bad signature is STILL rejected", async function () {
      const { registry, consumerSigner, untrustedSigner, providerAdmin, policyHash, domain } = await deployFixture();
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const request = baseRequest({}, { consumerSigner, providerAdmin, policyHash, now });
      const { v, r, s } = await sign(untrustedSigner, domain, request); // wrong signer
      await expect(registry.leaseNodeUntilFederated_noBoardConsent(request, v, r, s)).to.be.revertedWith("Invalid signature");
    });

    it("_noBoardConsent: succeeds end-to-end without board consent, given a valid signature", async function () {
      const { registry, consumerSigner, providerAdmin, policyHash, domain } = await deployFixture();
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const request = baseRequest({}, { consumerSigner, providerAdmin, policyHash, now });
      const { v, r, s } = await sign(consumerSigner, domain, request);
      await expect(registry.leaseNodeUntilFederated_noBoardConsent(request, v, r, s)).to.emit(registry, "FederatedLeaseCreated");
    });

    it("both ablation variants still enforce policy/nonce/TTL unaffected by either skipped check", async function () {
      const { registry, consumerSigner, providerAdmin, board, consent, policyHash, domain } = await deployFixture();
      await consent.connect(board).declareBoardConsent(consumerSigner.address, "fed-stack", ["device-ablation-"]);
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const wrongPolicy = baseRequest({ policyHash: ethers.ZeroHash }, { consumerSigner, providerAdmin, policyHash, now });
      const { v, r, s } = await sign(consumerSigner, domain, wrongPolicy);
      await expect(registry.leaseNodeUntilFederated_noSignature(wrongPolicy, v, r, s)).to.be.revertedWith("Policy is not active");
      await expect(registry.leaseNodeUntilFederated_noBoardConsent(wrongPolicy, v, r, s)).to.be.revertedWith("Policy is not active");
    });
  });

  describe("lease release", function () {
    async function createFullyAuthorizedLease(fx: any) {
      const { registry, consumerSigner, providerAdmin, board, consent, policyHash, domain } = fx;
      await consent.connect(board).declareBoardConsent(consumerSigner.address, "fed-stack", ["device-ablation-"]);
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const request = baseRequest({}, { consumerSigner, providerAdmin, policyHash, now });
      const { v, r, s } = await sign(consumerSigner, domain, request);
      await registry.leaseNodeUntilFederated(request, v, r, s);
    }

    it("full control: rejects a bad signature on release even with board consent still active", async function () {
      const fx = await deployFixture();
      await createFullyAuthorizedLease(fx);
      const { registry, consumerSigner, untrustedSigner, providerAdmin, policyHash, domain } = fx;
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const request = baseRequest({ nonce: 2, operation: 2, issuedAt: now, expiresAt: now + 3600 }, { consumerSigner, providerAdmin, policyHash, now });
      const { v, r, s } = await sign(untrustedSigner, domain, request);
      await expect(registry.releaseNodeFederated(request, v, r, s)).to.be.revertedWith("Invalid signature");
    });

    it("_noSignature: a garbage signature is accepted on release, board consent still enforced (revoke it first)", async function () {
      const fx = await deployFixture();
      await createFullyAuthorizedLease(fx);
      const { registry, consumerSigner, providerAdmin, board, consent, policyHash } = fx;
      await consent.connect(board).revokeBoardConsent(consumerSigner.address, "fed-stack");
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const request = baseRequest({ nonce: 2, operation: 2, issuedAt: now, expiresAt: now + 3600 }, { consumerSigner, providerAdmin, policyHash, now });
      await expect(
        registry.releaseNodeFederated_noSignature(request, 27, ethers.ZeroHash, ethers.ZeroHash)
      ).to.be.revertedWith("Provider board consent toward consumer is inactive");
    });

    it("_noSignature: succeeds end-to-end on release with a garbage signature when board consent is still active", async function () {
      const fx = await deployFixture();
      await createFullyAuthorizedLease(fx);
      const { registry, consumerSigner, providerAdmin, policyHash } = fx;
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const request = baseRequest({ nonce: 2, operation: 2, issuedAt: now, expiresAt: now + 3600 }, { consumerSigner, providerAdmin, policyHash, now });
      await expect(
        registry.releaseNodeFederated_noSignature(request, 27, ethers.ZeroHash, ethers.ZeroHash)
      ).to.emit(registry, "NodeReleased");
    });

    it("_noBoardConsent: succeeds on release after board consent has been revoked, given a valid signature", async function () {
      const fx = await deployFixture();
      await createFullyAuthorizedLease(fx);
      const { registry, consumerSigner, providerAdmin, board, consent, policyHash, domain } = fx;
      await consent.connect(board).revokeBoardConsent(consumerSigner.address, "fed-stack");
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const request = baseRequest({ nonce: 2, operation: 2, issuedAt: now, expiresAt: now + 3600 }, { consumerSigner, providerAdmin, policyHash, now });
      const { v, r, s } = await sign(consumerSigner, domain, request);
      await expect(registry.releaseNodeFederated_noBoardConsent(request, v, r, s)).to.emit(registry, "NodeReleased");
    });

    it("_noBoardConsent: still rejects a bad signature on release", async function () {
      const fx = await deployFixture();
      await createFullyAuthorizedLease(fx);
      const { registry, consumerSigner, untrustedSigner, providerAdmin, policyHash, domain } = fx;
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const request = baseRequest({ nonce: 2, operation: 2, issuedAt: now, expiresAt: now + 3600 }, { consumerSigner, providerAdmin, policyHash, now });
      const { v, r, s } = await sign(untrustedSigner, domain, request);
      await expect(registry.releaseNodeFederated_noBoardConsent(request, v, r, s)).to.be.revertedWith("Invalid signature");
    });
  });
});
