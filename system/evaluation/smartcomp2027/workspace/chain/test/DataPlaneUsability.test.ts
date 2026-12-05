import { expect } from "chai";
import { ethers } from "hardhat";
import { readFileSync } from "fs";
import { join } from "path";
import { time } from "@nomicfoundation/hardhat-network-helpers";

const LEASE_TYPES = {FederatedLeaseRequest:[{name:"deviceId",type:"string"},{name:"consumerDomainId",type:"address"},{name:"providerDomainId",type:"address"},{name:"nonce",type:"uint256"},{name:"issuedAt",type:"uint64"},{name:"expiresAt",type:"uint64"},{name:"policyHash",type:"bytes32"},{name:"policyVersion",type:"uint64"},{name:"operation",type:"uint8"}]};
const GRANT_TYPES = {LeaseConsentGrant:[{name:"board",type:"address"},{name:"provider",type:"address"},{name:"consumer",type:"address"},{name:"deviceIdPrefix",type:"string"},{name:"version",type:"uint64"},{name:"active",type:"bool"},{name:"validUntil",type:"uint64"},{name:"srcChainId",type:"uint256"},{name:"srcContract",type:"address"},{name:"dstChainId",type:"uint256"},{name:"dstContract",type:"address"}]};
const GRANT_DOMAIN = {name:"S4TLeaseConsentGrant",version:"1"};
const DEV = "sensor-1";

async function build(kind: "local" | "replicated") {
  const [provider, board, consumer, other, stranger] = await ethers.getSigners();
  const fed = await (await ethers.getContractFactory("FederationConsent")).deploy(provider.address);
  await fed.registerTrustedRemoteSigner(consumer.address, consumer.address);
  await fed.registerTrustedRemoteSigner(other.address, other.address);
  await fed.declareDomainRelation(consumer.address, true, false);
  await fed.declareDomainRelation(other.address, true, false);
  await fed.connect(board).declareDeviceIdentity(DEV);
  const policy = ethers.id("p"); await fed.activatePolicy(policy, 1);
  const trust = await (await ethers.getContractFactory("OnboardingTrust")).deploy(await fed.getAddress());
  await trust.requestOnboarding(DEV, consumer.address); await trust.connect(consumer).approve(0);
  const chainId = (await ethers.provider.getNetwork()).chainId;
  const publisher = await (await ethers.getContractFactory("ConsentPublisher")).deploy();
  const store = await (await ethers.getContractFactory("ReplicatedConsentStore")).deploy(provider.address);
  let registry: any;
  if (kind === "local") registry = await (await ethers.getContractFactory("LeasingRegistry")).deploy(await trust.getAddress(), await fed.getAddress(), 3600);
  else registry = await (await ethers.getContractFactory("LeasingRegistryReplicatedConsent")).deploy(await trust.getAddress(), await fed.getAddress(), 3600, await store.getAddress());
  const grant = async (version: number, active = true, o: any = {}) => {
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const g = { board: board.address, provider: provider.address, consumer: consumer.address, deviceIdPrefix: "sensor-", version, active,
      validUntil: now + 3600, srcChainId: chainId, srcContract: await publisher.getAddress(), dstChainId: chainId, dstContract: await store.getAddress(), ...o };
    const signerWallet = o.signer ?? board; delete (g as any).signer;
    const sig = ethers.Signature.from(await signerWallet.signTypedData(GRANT_DOMAIN, GRANT_TYPES, g));
    return { g, sig };
  };
  const importGrant = async (version: number, active = true, o: any = {}) => {
    const { g, sig } = await grant(version, active, o);
    await publisher.publish(g, sig.v, sig.r, sig.s);
    return store.importGrant(g, sig.v, sig.r, sig.s);
  };
  const consent = async (on: boolean) => {
    if (kind === "local") {
      if (on) await fed.connect(board).declareBoardConsent(consumer.address, "stack", ["sensor-"]);
      else await fed.connect(board).revokeBoardConsent(consumer.address, "stack");
    } else { await importGrant(on ? 1 : 2, on); }
  };
  const req = async (o: any = {}) => {
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const r = { deviceId: DEV, consumerDomainId: consumer.address, providerDomainId: provider.address, nonce: Math.floor(Math.random()*1e9)+1,
      issuedAt: now, expiresAt: now + 600, policyHash: policy, policyVersion: 1, operation: 0, ...o };
    const dom = { name: "S4TFederatedLease", version: "1", chainId, verifyingContract: await registry.getAddress() };
    const sig = ethers.Signature.from(await (o.signer ?? consumer).signTypedData(dom, LEASE_TYPES, r));
    return { r, sig };
  };
  const call = async (fn: string, o: any = {}) => { const { r, sig } = await req(o); return registry[fn](r, sig.v, sig.r, sig.s); };
  return { provider, board, consumer, other, stranger, fed, publisher, store, registry, grant, importGrant, consent, call, req, chainId };
}


describe("WS2 data-plane: LeaseUsabilityView re-evaluates the lease predicate at use time", function () {
  async function withView(kind: "local" | "replicated") {
    const t = await build(kind);
    const view = await (await ethers.getContractFactory("LeaseUsabilityView")).deploy();
    const store = kind === "local" ? ethers.ZeroAddress : await t.store.getAddress();
    const usable = async (who?: string) => view.usable(await t.registry.getAddress(), store, DEV, who ?? t.consumer.address);
    await t.consent(true);
    await t.call("leaseNodeUntilFederated");
    return { ...t, view, usable };
  }
  it("local placement: a board withdrawal makes an ACTIVE lease unusable in the same block, although the lease record stays", async function () {
    const t = await withView("local");
    expect((await t.usable())[0]).to.equal(true);
    await t.consent(false);
    const [ok, reason] = await t.usable();
    expect(ok).to.equal(false); expect(reason).to.equal(5); // CONSENT_INACTIVE
    expect((await t.registry.leases(DEV))[0]).to.equal(true); // the lease itself is not cleared by the withdrawal
  });
  it("replicated placement: the active lease stays usable until the withdrawal is imported at the provider", async function () {
    const t = await withView("replicated");
    const rev = await t.grant(2, false);
    await t.publisher.publish(rev.g, rev.sig.v, rev.sig.r, rev.sig.s);
    expect((await t.usable())[0]).to.equal(true); // published at the source only: stale
    await t.store.importGrant(rev.g, rev.sig.v, rev.sig.r, rev.sig.s);
    const [ok, reason] = await t.usable();
    expect(ok).to.equal(false); expect(reason).to.equal(5);
  });
  it("expiry: the lease becomes unusable at its TTL even without any withdrawal", async function () {
    const t = await withView("local");
    await time.increase(601);
    const [ok, reason] = await t.usable();
    expect(ok).to.equal(false); expect(reason).to.equal(2); // EXPIRED
  });
  it("provider withdrawal: revoking the domain relation makes the active lease unusable", async function () {
    const t = await withView("local");
    await t.fed.connect(t.provider).revokeDomainRelation(t.consumer.address);
    const [ok, reason] = await t.usable();
    expect(ok).to.equal(false); expect(reason).to.equal(3); // RELATION_INACTIVE
  });
  it("another consumer, or the holder after release, cannot use the device", async function () {
    const t = await withView("local");
    expect((await t.usable(t.other.address))[1]).to.equal(1); // NOT_HOLDER
    await t.call("releaseNodeFederated", { operation: 2 });
    expect((await t.usable())[1]).to.equal(1);
  });
});
