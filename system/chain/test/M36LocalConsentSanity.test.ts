import { expect } from "chai";
import { ethers } from "hardhat";

// M36 sanity check (task point 3, 2026-09-12 follow-up session): confirms that
// LeasingRegistry.leaseNodeUntilFederated() authorizes off the LOCAL board-consent index
// (FederationConsent.boardPrefixIndex, read via matchBoardConsent) and NOT the mirrored remote
// index (remoteBoardPrefixIndex, populated only via submitCrossDomainMessage[WithBoardAuth]) --
// the exact distinction the retired evaluation/m23-federated-rerun/ campaign got backwards
// (it varied the mirror while the real call reads the local index).
describe("M36 sanity: leaseNodeUntilFederated reads the LOCAL board consent, never the mirrored one", function () {
  const DEVICE_ID = "device-m36-sanity-01";
  const STACK_ID = "m36-sanity-stack";
  const PREFIX = "device-m36-sanity-";

  const LEASE_TYPES = { FederatedLeaseRequest: [
    { name: "deviceId", type: "string" }, { name: "consumerDomainId", type: "address" },
    { name: "providerDomainId", type: "address" }, { name: "nonce", type: "uint256" },
    { name: "issuedAt", type: "uint64" }, { name: "expiresAt", type: "uint64" },
    { name: "policyHash", type: "bytes32" }, { name: "policyVersion", type: "uint64" },
    { name: "operation", type: "uint8" },
  ] };

  async function deployFixture() {
    const [providerAdmin, consumerSigner, board] = await ethers.getSigners();
    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    const consent = await FederationConsent.deploy(providerAdmin.address);
    const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
    const trust = await OnboardingTrust.deploy(await consent.getAddress());
    const LeasingRegistry = await ethers.getContractFactory("LeasingRegistry");
    const registry = await LeasingRegistry.deploy(await trust.getAddress(), await consent.getAddress(), 30 * 24 * 60 * 60);

    await trust.requestOnboarding(DEVICE_ID, consumerSigner.address);
    await trust.connect(consumerSigner).approve(0);
    const policyHash = ethers.keccak256(ethers.toUtf8Bytes("m36-sanity-policy-v1"));
    await consent.activatePolicy(policyHash, 1);
    await consent.registerTrustedRemoteSigner(consumerSigner.address, consumerSigner.address);
    await consent.declareDomainRelation(consumerSigner.address, true, false);
    await consent.connect(board).declareDeviceIdentity(DEVICE_ID);

    const network = await ethers.provider.getNetwork();
    const domain = { name: "S4TFederatedLease", version: "1", chainId: network.chainId, verifyingContract: await registry.getAddress() };
    return { providerAdmin, consumerSigner, board, consent, trust, registry, policyHash, domain };
  }

  async function leaseRequest({ consumerSigner, providerAdmin, policyHash, domain }: any, nonce: number) {
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const request = {
      deviceId: DEVICE_ID, consumerDomainId: consumerSigner.address, providerDomainId: providerAdmin.address,
      nonce, issuedAt: now, expiresAt: now + 3600, policyHash, policyVersion: 1, operation: 0,
    };
    const sig = ethers.Signature.from(await consumerSigner.signTypedData(domain, LEASE_TYPES, request));
    return { request, sig };
  }

  it("LOCAL consent active, mirror absent: lease SUCCEEDS -- proves the read is local, not the mirror", async function () {
    const fx = await deployFixture();
    await fx.consent.connect(fx.board).declareBoardConsent(fx.consumerSigner.address, STACK_ID, [PREFIX]);

    const [localMatched] = await fx.consent.matchBoardConsent(fx.board.address, fx.consumerSigner.address, DEVICE_ID);
    expect(localMatched).to.equal(true);
    const [mirrorMatched] = await fx.consent.matchCrossDomainConsent(fx.consumerSigner.address, fx.board.address, DEVICE_ID);
    expect(mirrorMatched).to.equal(false); // never mirrored via submitCrossDomainMessage in this test

    const { request, sig } = await leaseRequest(fx, 1);
    await expect(fx.registry.leaseNodeUntilFederated(request, sig.v, sig.r, sig.s))
      .to.emit(fx.registry, "FederatedLeaseCreated");
  });

  it("Mirror active (via a self-signed CrossDomainMessage), LOCAL consent absent: lease FAILS -- proves the mirror alone is not enough", async function () {
    const fx = await deployFixture();
    // Populate ONLY the mirror, exactly as a relayer would after a real cross-domain relay --
    // never call declareBoardConsent (the LOCAL path) in this test.
    const message = {
      msgType: 2, // BoardConsentDeclared
      sourceDomainId: fx.providerAdmin.address,
      destinationDomainId: fx.providerAdmin.address, // self-mirror for test simplicity: this domain trusts itself
      board: fx.board.address, stackId: STACK_ID, deviceId: "", deviceIdPrefixes: [PREFIX],
      isProvider: false, isConsumer: false, sequence: 1n,
    };
    await fx.consent.registerTrustedRemoteSigner(fx.providerAdmin.address, fx.providerAdmin.address);
    const network = await ethers.provider.getNetwork();
    const adminDomain = { name: "FederationConsent", version: "1", chainId: network.chainId, verifyingContract: await fx.consent.getAddress() };
    const types = { CrossDomainMessage: [
      { name: "msgType", type: "uint8" }, { name: "sourceDomainId", type: "address" },
      { name: "destinationDomainId", type: "address" }, { name: "board", type: "address" },
      { name: "stackId", type: "string" }, { name: "deviceId", type: "string" },
      { name: "deviceIdPrefixesHash", type: "bytes32" }, { name: "isProvider", type: "bool" },
      { name: "isConsumer", type: "bool" }, { name: "sequence", type: "uint256" },
    ] };
    const prefixesHash = ethers.keccak256(ethers.concat([ethers.keccak256(ethers.toUtf8Bytes(PREFIX))]));
    const adminSig = ethers.Signature.from(await fx.providerAdmin.signTypedData(adminDomain, types, { ...message, deviceIdPrefixesHash: prefixesHash }));
    const nonce = ethers.toBigInt(ethers.randomBytes(16));
    const validUntil = BigInt((await ethers.provider.getBlock("latest"))!.timestamp + 3600);
    // Self-mirror (source === destination === fx.consent): both halves of the instance binding
    // point at the same contract/chain.
    const consentAddress = await fx.consent.getAddress();
    const boardAuthDomain = { name: "FederationConsent", version: "1" };
    const boardAuthTypes = { BoardConsentAuthorization: [
      { name: "sourceDomainId", type: "address" }, { name: "destinationDomainId", type: "address" },
      { name: "board", type: "address" }, { name: "stackId", type: "string" },
      { name: "deviceIdPrefixesHash", type: "bytes32" }, { name: "nonce", type: "uint256" },
      { name: "validUntil", type: "uint256" }, { name: "sourceChainId", type: "uint256" },
      { name: "sourceVerifyingContract", type: "address" }, { name: "destinationChainId", type: "uint256" },
      { name: "destinationVerifyingContract", type: "address" },
    ] };
    const boardAuthContent = {
      nonce, validUntil,
      sourceChainId: network.chainId, sourceVerifyingContract: consentAddress,
      destinationChainId: network.chainId, destinationVerifyingContract: consentAddress,
    };
    const boardAuthValue = {
      sourceDomainId: fx.providerAdmin.address, destinationDomainId: fx.providerAdmin.address,
      board: fx.board.address, stackId: STACK_ID, deviceIdPrefixesHash: prefixesHash, ...boardAuthContent,
    };
    // The board must have an ACTIVE local consent to self-check setBoardAuthorization -- declare
    // it, publish the authorization, then REVOKE the local consent so only the mirror remains.
    await fx.consent.connect(fx.board).declareBoardConsent(fx.providerAdmin.address, STACK_ID, [PREFIX]);
    const boardSig = ethers.Signature.from(await fx.board.signTypedData(boardAuthDomain, boardAuthTypes, boardAuthValue));
    const boardAuth = { v: boardSig.v, r: boardSig.r, s: boardSig.s, content: boardAuthContent };
    await fx.consent.connect(fx.board).setBoardAuthorization(fx.providerAdmin.address, STACK_ID, boardAuth);
    await fx.consent.submitCrossDomainMessageWithBoardAuth(message, adminSig.v, adminSig.r, adminSig.s, boardAuth);
    await fx.consent.connect(fx.board).revokeBoardConsent(fx.providerAdmin.address, STACK_ID);

    const [localMatched] = await fx.consent.matchBoardConsent(fx.board.address, fx.consumerSigner.address, DEVICE_ID);
    expect(localMatched).to.equal(false); // local consent was declared toward providerAdmin, not consumerSigner, and is now revoked anyway
    // boardLevelOk (4th return value) is what proves the MIRROR itself is active -- `matched`
    // also requires a domainRelation toward providerAdmin, deliberately never declared in this
    // test (irrelevant to what's being proven: that the LOCAL board consent, not the mirror, is
    // what leaseNodeUntilFederated actually reads).
    const mirrorResult = await fx.consent.matchCrossDomainConsent(fx.providerAdmin.address, fx.board.address, DEVICE_ID);
    expect(mirrorResult[3]).to.equal(true); // boardLevelOk: the mirror IS active

    const { request, sig } = await leaseRequest(fx, 1);
    await expect(fx.registry.leaseNodeUntilFederated(request, sig.v, sig.r, sig.s))
      .to.be.revertedWith("Provider board consent toward consumer is inactive");
  });
});
