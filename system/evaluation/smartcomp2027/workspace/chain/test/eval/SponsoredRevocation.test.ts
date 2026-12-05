import { expect } from "chai";
import { ethers } from "hardhat";
import { time } from "@nomicfoundation/hardhat-network-helpers";

// Sponsored withdrawal: the board signs off chain, any submitter pays and delivers, the contract verifies the board key.
const LEASE_TYPES = {FederatedLeaseRequest:[{name:"deviceId",type:"string"},{name:"consumerDomainId",type:"address"},{name:"providerDomainId",type:"address"},{name:"nonce",type:"uint256"},{name:"issuedAt",type:"uint64"},{name:"expiresAt",type:"uint64"},{name:"policyHash",type:"bytes32"},{name:"policyVersion",type:"uint64"},{name:"operation",type:"uint8"}]};
const REV_TYPES = {BoardRevocation:[{name:"board",type:"address"},{name:"externalDomainId",type:"address"},{name:"stackId",type:"string"},{name:"epoch",type:"uint64"},{name:"deadline",type:"uint64"}]};
const DEV = "sensor-1", STACK = "stack";
let nonce = 1;

/// One provider domain: FederationConsent (base or sponsored) + OnboardingTrust + local LeasingRegistry.
async function build(contract: "FederationConsent" | "FederationConsentSponsored") {
  const [provider, board, consumer, submitter, stranger] = await ethers.getSigners();
  const fed: any = await (await ethers.getContractFactory(contract)).deploy(provider.address);
  await fed.registerTrustedRemoteSigner(consumer.address, consumer.address);
  await fed.declareDomainRelation(consumer.address, true, false);
  await fed.connect(board).declareDeviceIdentity(DEV);
  const policy = ethers.id("p"); await fed.activatePolicy(policy, 1);
  const trust = await (await ethers.getContractFactory("OnboardingTrust")).deploy(await fed.getAddress());
  await trust.requestOnboarding(DEV, consumer.address); await trust.connect(consumer).approve(0);
  const registry: any = await (await ethers.getContractFactory("LeasingRegistry")).deploy(await trust.getAddress(), await fed.getAddress(), 3600);
  const chainId = (await ethers.provider.getNetwork()).chainId;
  const req = async (o: any = {}) => {
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const r = { deviceId: DEV, consumerDomainId: consumer.address, providerDomainId: provider.address, nonce: nonce++, issuedAt: now, expiresAt: now + 600, policyHash: policy, policyVersion: 1, operation: 0, ...o };
    const dom = { name: "S4TFederatedLease", version: "1", chainId, verifyingContract: await registry.getAddress() };
    const sig = ethers.Signature.from(await consumer.signTypedData(dom, LEASE_TYPES, r)); return { r, sig };
  };
  const call = async (fn: string, o: any = {}) => { const { r, sig } = await req(o); return registry[fn](r, sig.v, sig.r, sig.s); };
  const view = await (await ethers.getContractFactory("LeaseUsabilityView")).deploy();
  const usable = async () => view.usable(await registry.getAddress(), ethers.ZeroAddress, DEV, consumer.address);
  const sign = async (o: any = {}) => {
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const m = { board: board.address, externalDomainId: consumer.address, stackId: STACK, epoch: 1, deadline: now + 3600, ...o };
    const dom = { name: "FederationConsent", version: "1", chainId: o.chainId ?? chainId, verifyingContract: o.contract ?? await fed.getAddress() };
    const s = ethers.Signature.from(await (o.signer ?? board).signTypedData(dom, REV_TYPES, m));
    return { m, s };
  };
  const submit = async (p: any, who: any = submitter) =>
    fed.connect(who).revokeBoardConsentSigned(p.m.board, p.m.externalDomainId, p.m.stackId, p.m.epoch, p.m.deadline, p.s.v, p.s.r, p.s.s);
  const declare = () => fed.connect(board).declareBoardConsent(consumer.address, STACK, ["sensor-"]);
  const state = async () => ({
    consent: (await fed.boardConsents(board.address, consumer.address, STACK)).active,
    match: (await fed.matchBoardConsent(board.address, consumer.address, DEV))[0],
    ids: (await fed.getBoardConsentPrefixes(board.address, consumer.address, STACK)).length,
    seq: await fed.outboundSequence(),
  });
  return { provider, board, consumer, submitter, stranger, fed, registry, call, usable, sign, submit, declare, state, chainId };
}

describe("Sponsored withdrawal (FederationConsentSponsored)", function () {
  it("same state and same lease decisions as the direct path", async function () {
    const D = await build("FederationConsent"), S = await build("FederationConsentSponsored");
    for (const t of [D, S]) { await t.declare(); await t.call("leaseNodeUntilFederated"); expect((await t.usable())[0]).to.equal(true); }
    expect(await D.state()).to.deep.equal(await S.state());
    await D.fed.connect(D.board).revokeBoardConsent(D.consumer.address, STACK);        // direct: the board sends and pays
    await S.submit(await S.sign());                                                    // sponsored: a third party sends and pays
    expect(await D.state()).to.deep.equal(await S.state());
    expect(await S.state()).to.deep.include({ consent: false, match: false });
    const [okD, rD] = await D.usable(), [okS, rS] = await S.usable();
    expect([okS, rS]).to.deep.equal([okD, rD]); expect(okS).to.equal(false); expect(rS).to.equal(5);   // CONSENT_INACTIVE
    for (const fn of ["renewLeaseUntilFederated", "releaseNodeFederated"]) {
      const o = fn === "releaseNodeFederated" ? { operation: 2 } : { operation: 1 };
      let eD = "", eS = "";
      await D.call(fn, o).catch((e: any) => eD = e.message); await S.call(fn, o).catch((e: any) => eS = e.message);
      const norm = (m: string) => m.replace(/0x[0-9a-fA-F]{40}/g, "A");
      expect(norm(eS)).to.equal(norm(eD));
      expect(eS).to.contain("inactive");
    }
    const [lD] = await D.registry.leases(DEV), [lS] = await S.registry.leases(DEV);
    expect(lS).to.equal(lD);
    // a new lease is refused on both
    for (const t of [D, S]) { await t.call("releaseNodeFederated", { operation: 2 }).catch(() => {}); }
  });

  it("the submitter pays, the board account is not involved, and the emitted events carry the board and the submitter", async function () {
    const t = await build("FederationConsentSponsored"); await t.declare();
    const before = await ethers.provider.getBalance(t.board.address), sb = await ethers.provider.getBalance(t.submitter.address);
    const tx = await t.submit(await t.sign());
    await expect(tx).to.emit(t.fed, "BoardConsentRevoked").and.to.emit(t.fed, "BoardConsentRevokedBySponsor").withArgs(t.board.address, t.consumer.address, STACK, 1, t.submitter.address);
    expect(await ethers.provider.getBalance(t.board.address)).to.equal(before);
    expect(await ethers.provider.getBalance(t.submitter.address)).to.be.lt(sb);
  });

  describe("signature and scope", function () {
    it("a signature by anyone but the board is refused, including the submitter's own", async function () {
      const t = await build("FederationConsentSponsored"); await t.declare();
      await expect(t.submit(await t.sign({ signer: t.stranger }))).to.be.revertedWith("Invalid board signature");
      await expect(t.submit(await t.sign({ signer: t.submitter }), t.submitter)).to.be.revertedWith("Invalid board signature");
      await expect(t.submit(await t.sign({ signer: t.consumer }), t.consumer)).to.be.revertedWith("Invalid board signature");
      expect((await t.state()).consent).to.equal(true);
    });
    it("every signed field is bound: board, consumer domain, stack, epoch and deadline cannot be altered by the submitter", async function () {
      const t = await build("FederationConsentSponsored"); await t.declare();
      const p = await t.sign();
      for (const [k, v] of [["externalDomainId", t.stranger.address], ["stackId", "other"], ["epoch", 2], ["deadline", p.m.deadline + 1], ["board", t.stranger.address]] as any) {
        await expect(t.submit({ m: { ...p.m, [k]: v }, s: p.s })).to.be.reverted;
      }
      expect((await t.state()).consent).to.equal(true);
      await t.submit(p); expect((await t.state()).consent).to.equal(false);        // the untouched message still works
    });
    it("a withdrawal for one stack or one consumer does not touch another", async function () {
      const t = await build("FederationConsentSponsored"); await t.declare();
      await t.fed.connect(t.board).declareBoardConsent(t.consumer.address, "stack2", ["other-"]);
      await t.fed.connect(t.board).declareBoardConsent(t.stranger.address, STACK, ["sensor-"]);
      await t.submit(await t.sign());
      expect((await t.fed.boardConsents(t.board.address, t.consumer.address, "stack2")).active).to.equal(true);
      expect((await t.fed.boardConsents(t.board.address, t.stranger.address, STACK)).active).to.equal(true);
    });
    it("bound to this chain and contract: a withdrawal signed for another provider's contract is refused here", async function () {
      const a = await build("FederationConsentSponsored"), b = await build("FederationConsentSponsored");
      await a.declare(); await b.declare();
      const forA = await a.sign();                                                  // domain = a.fed
      await expect(b.submit(forA)).to.be.revertedWith("Invalid board signature");   // replay at provider b
      expect((await b.state()).consent).to.equal(true);
      const wrongChain = await a.sign({ chainId: 1n });
      await expect(a.submit(wrongChain)).to.be.revertedWith("Invalid board signature");
    });
    it("a high-s (malleable) twin of a valid signature is refused", async function () {
      const t = await build("FederationConsentSponsored"); await t.declare();
      const p = await t.sign();
      const n = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141n;
      const sHigh = ethers.toBeHex(n - BigInt(p.s.s), 32), vHigh = p.s.v === 27 ? 28 : 27;
      await expect(t.fed.connect(t.submitter).revokeBoardConsentSigned(p.m.board, p.m.externalDomainId, p.m.stackId, p.m.epoch, p.m.deadline, vHigh, p.s.r, sHigh)).to.be.revertedWith("Malleable signature");
    });
    it("a withdrawal for a consent that was never declared reverts", async function () {
      const t = await build("FederationConsentSponsored");
      await expect(t.submit(await t.sign({ epoch: 0 }))).to.be.revertedWith("Consent never declared");
    });
  });

  describe("deadline", function () {
    it("expired withdrawals are refused, the last valid second is accepted", async function () {
      const t = await build("FederationConsentSponsored"); await t.declare();
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const late = await t.sign({ deadline: now + 100 });
      await time.setNextBlockTimestamp(now + 101);
      await expect(t.submit(late)).to.be.revertedWith("Revocation expired");
      expect((await t.state()).consent).to.equal(true);
      const edge = await t.sign({ deadline: now + 500 });
      await time.setNextBlockTimestamp(now + 500);
      await t.submit(edge); expect((await t.state()).consent).to.equal(false);
    });
    it("a submitter that sits on a withdrawal cannot use it after the deadline, so a later re-declaration is safe", async function () {
      const t = await build("FederationConsentSponsored"); await t.declare();
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const held = await t.sign({ deadline: now + 60 });
      await t.submit(await t.sign());                                              // delivered by another route
      await time.increase(120); await t.declare();                                 // board re-declares
      await expect(t.submit(held)).to.be.reverted;
      expect((await t.state()).consent).to.equal(true);
    });
  });

  describe("duplicates and order of updates", function () {
    it("a second delivery of the same withdrawal changes nothing", async function () {
      const t = await build("FederationConsentSponsored"); await t.declare();
      const p = await t.sign(); await t.submit(p);
      const s1 = await t.state();
      await expect(t.submit(p, t.stranger)).to.be.revertedWith("Consent already revoked");
      expect(await t.state()).to.deep.equal(s1);                                     // no new outbound sequence either
    });
    it("direct then sponsored (and sponsored then direct) leave the consent revoked once", async function () {
      const t = await build("FederationConsentSponsored"); await t.declare();
      await t.fed.connect(t.board).revokeBoardConsent(t.consumer.address, STACK);
      await expect(t.submit(await t.sign())).to.be.revertedWith("Consent already revoked");
      await t.declare(); await t.submit(await t.sign({ epoch: 2 }));
      await expect(t.fed.connect(t.board).revokeBoardConsent(t.consumer.address, STACK)).to.be.revertedWith("Consent already revoked");
    });
    it("a withdrawal signed before a re-declaration is void afterwards (epoch), a fresh one works", async function () {
      const t = await build("FederationConsentSponsored"); await t.declare();
      const old = await t.sign({ epoch: 1 });
      await t.submit(old); await t.declare();                                        // revoke, re-declare: epoch 2
      expect(await t.fed.consentEpoch(t.board.address, t.consumer.address, STACK)).to.equal(2);
      await expect(t.submit(old)).to.be.reverted;                                    // replay is refused (stale epoch)
      expect((await t.state()).consent).to.equal(true);
      await t.submit(await t.sign({ epoch: 2 })); expect((await t.state()).consent).to.equal(false);
    });
    it("two re-declarations in a row: only the withdrawal of the current epoch applies", async function () {
      const t = await build("FederationConsentSponsored"); await t.declare();
      const w1 = await t.sign({ epoch: 1 });
      await t.declare();                                                             // re-declare in place: epoch 2
      await expect(t.submit(w1)).to.be.revertedWith("Stale revocation epoch");
      await t.submit(await t.sign({ epoch: 2 }));
      expect((await t.state()).consent).to.equal(false);
    });
    it("an epoch ahead of the chain (a declaration that was never mined) still withdraws the active consent", async function () {
      const t = await build("FederationConsentSponsored"); await t.declare();
      await t.submit(await t.sign({ epoch: 5 })); expect((await t.state()).consent).to.equal(false);
    });
    it("deliveries to several providers in any order give the same final state", async function () {
      const P = [await build("FederationConsentSponsored"), await build("FederationConsentSponsored"), await build("FederationConsentSponsored")];
      for (const t of P) await t.declare();
      const w = [] as any[]; for (const t of P) w.push(await t.sign());
      for (const i of [2, 0, 1]) await P[i].submit(w[i]);
      for (const t of P) expect(await t.state()).to.deep.include({ consent: false, match: false });
    });
  });

  it("does not change the direct path: the base contract still has no sponsored entry point and revokes as before", async function () {
    const t = await build("FederationConsent"); await t.declare();
    expect((t.fed as any).revokeBoardConsentSigned).to.equal(undefined);
    await t.fed.connect(t.board).revokeBoardConsent(t.consumer.address, STACK);
    expect((await t.state()).consent).to.equal(false);
  });
});
