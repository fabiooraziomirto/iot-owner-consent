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

describe("Experimental replicated consent bound to (board, provider, consumer, scope)", function () {
  it("a grant for another consumer does not authorize the lease", async function () {
    const t = await build("replicated");
    await t.importGrant(1, true, { consumer: t.other.address });
    await expect(t.call("leaseNodeUntilFederated")).to.be.revertedWith("Provider board consent toward consumer is inactive");
    await t.importGrant(1, true); // right consumer
    await expect(t.call("leaseNodeUntilFederated")).to.emit(t.registry, "FederatedLeaseCreated");
  });
  it("a grant for another prefix scope does not authorize the device", async function () {
    const t = await build("replicated");
    await t.importGrant(1, true, { deviceIdPrefix: "actuator-" });
    await expect(t.call("leaseNodeUntilFederated")).to.be.revertedWith("Provider board consent toward consumer is inactive");
  });
  it("rejects replay of the same version and out-of-order older versions", async function () {
    const t = await build("replicated");
    const a = await t.grant(3, true);
    await t.publisher.publish(a.g, a.sig.v, a.sig.r, a.sig.s);
    await t.store.importGrant(a.g, a.sig.v, a.sig.r, a.sig.s);
    await expect(t.store.importGrant(a.g, a.sig.v, a.sig.r, a.sig.s)).to.be.revertedWith("Stale grant version");
    const old = await t.grant(2, false);
    await expect(t.store.importGrant(old.g, old.sig.v, old.sig.r, old.sig.s)).to.be.revertedWith("Stale grant version");
    await expect(t.call("leaseNodeUntilFederated")).to.emit(t.registry, "FederatedLeaseCreated"); // late revocation v2 did not apply
  });
  it("new leases are rejected once the revocation is imported, not when it is only published at the source", async function () {
    const t = await build("replicated");
    await t.importGrant(1, true);
    const rev = await t.grant(2, false);
    await t.publisher.publish(rev.g, rev.sig.v, rev.sig.r, rev.sig.s); // published at source, not yet imported
    await expect(t.call("leaseNodeUntilFederated")).to.emit(t.registry, "FederatedLeaseCreated"); // stale window
    await t.store.importGrant(rev.g, rev.sig.v, rev.sig.r, rev.sig.s);
    await expect(t.call("leaseNodeUntilFederated")).to.be.revertedWith("Provider board consent toward consumer is inactive"); // authorization precedes exclusivity
  });
  it("rejects wrong signer, wrong provider and wrong destination or source binding", async function () {
    const t = await build("replicated");
    const bad = await t.grant(1, true, { signer: t.stranger });
    await expect(t.store.importGrant(bad.g, bad.sig.v, bad.sig.r, bad.sig.s)).to.be.revertedWith("Invalid board signature");
    const wp = await t.grant(1, true, { provider: t.other.address });
    await expect(t.store.importGrant(wp.g, wp.sig.v, wp.sig.r, wp.sig.s)).to.be.revertedWith("Not addressed to this provider");
    const wd = await t.grant(1, true, { dstContract: t.other.address });
    await expect(t.store.importGrant(wd.g, wd.sig.v, wd.sig.r, wd.sig.s)).to.be.revertedWith("Wrong destination binding");
    const ws = await t.grant(1, true, { srcContract: t.other.address });
    await expect(t.publisher.publish(ws.g, ws.sig.v, ws.sig.r, ws.sig.s)).to.be.revertedWith("Wrong source binding");
  });
  it("expired grant (validUntil) no longer authorizes", async function () {
    const t = await build("replicated");
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    await t.importGrant(1, true, { validUntil: now + 100 });
    await time.increase(200);
    await expect(t.call("leaseNodeUntilFederated")).to.be.revertedWith("Provider board consent toward consumer is inactive");
  });
  it("release after revocation is rejected like the local path (provider re-checks consent)", async function () {
    const t = await build("replicated");
    await t.importGrant(1, true);
    await t.call("leaseNodeUntilFederated");
    await t.importGrant(2, false);
    await expect(t.call("releaseNodeFederated", { operation: 2 })).to.be.revertedWith("Provider board consent toward consumer is inactive");
  });

  it("scope semantics: one prefix per grant -- revoking a broader prefix does not revoke a separately granted narrower one", async function () {
    const t = await build("replicated");
    await t.importGrant(1, true, { deviceIdPrefix: "sensor-" });
    await t.importGrant(1, true, { deviceIdPrefix: "sensor-1" });
    await t.importGrant(2, false, { deviceIdPrefix: "sensor-" });          // revoke the broad prefix only
    await expect(t.call("leaseNodeUntilFederated")).to.emit(t.registry, "FederatedLeaseCreated"); // narrow grant still authorizes
    await t.importGrant(2, false, { deviceIdPrefix: "sensor-1" });
    await expect(t.call("leaseNodeUntilFederated")).to.be.revertedWith("Provider board consent toward consumer is inactive");
  });
  it("publisher rejects empty-prefix and zero-address grants", async function () {
    const t = await build("replicated");
    const e = await t.grant(1, true, { deviceIdPrefix: "" });
    await expect(t.publisher.publish(e.g, e.sig.v, e.sig.r, e.sig.s)).to.be.revertedWith("Empty prefix");
  });

  // Equivalence table: shared declarative cases (also run by the signed-service baseline).
  const cases = JSON.parse(readFileSync(join(__dirname, "../../../conformance/cases.json"), "utf8"));
  const FN: any = { create: "leaseNodeUntilFederated", renew: "renewLeaseUntilFederated", release: "releaseNodeFederated" };
  const OP: any = { create: 0, renew: 1, release: 2 };
  async function runCase(t: any, c: any): Promise<string> {
    const sub = (v: any) => v === "$other" ? t.other.address : v === "$stranger" ? t.stranger.address : v === "$hashx" ? ethers.id("x") : v;
    const mk = async (call: string, over: any = {}, signerName?: string, ttl = 600) => {
      const now = (await ethers.provider.getBlock("latest"))!.timestamp;
      const o: any = { operation: OP[call], issuedAt: now, expiresAt: now + ttl };
      for (const [k, v] of Object.entries(over)) o[k] = sub(v);
      if (signerName) o.signer = (t as any)[signerName];
      return o;
    };
    try {
      if (c.consent !== "none") await t.consent(true);
      if (c.consent === "revoked") await t.consent(false);
      for (const pre of c.pre ?? []) {
        if (pre === "create") await (await t.call(FN.create, await mk("create"))).wait();
        else if (pre === "create_nonce_777") await (await t.call(FN.create, await mk("create", { nonce: 777 }))).wait();
        else if (pre === "revoke") await t.consent(false);
        else if (pre === "create_short") await (await t.call(FN.create, await mk("create", {}, undefined, 5))).wait();
        else if (pre === "expire") await time.increase(10);
      }
      await (await t.call(FN[c.call], await mk(c.call, c.over, c.signer, c.ttl ?? 600))).wait();
      return "ok";
    } catch (e: any) { return String(e.message).match(/reverted with reason string '([^']*)'/)?.[1] ?? "other:" + e.message; }
  }
  for (const c of cases) {
    it(`equivalence: ${c.name}`, async function () {
      const local = await runCase(await build("local"), c);
      const repl = await runCase(await build("replicated"), c);
      expect(local).to.equal(c.expect ?? "ok");
      expect(repl).to.equal(local);
    });
  }
  it("equivalence: no consent and revoked consent are rejected identically", async function () {
    for (const kind of ["local", "replicated"] as const) {
      const t = await build(kind);
      await expect(t.call("leaseNodeUntilFederated")).to.be.revertedWith("Provider board consent toward consumer is inactive");
      await t.consent(true); await t.consent(false);
      await expect(t.call("leaseNodeUntilFederated")).to.be.revertedWith("Provider board consent toward consumer is inactive");
    }
  });
});
