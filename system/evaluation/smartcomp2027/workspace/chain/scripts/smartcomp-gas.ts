// Gas of the local and replicated authorization paths (fresh deployment per trial). Output: CSV on stdout.
import { ethers } from "hardhat";
// Device id and declared prefix are parameters: consent matching costs ~2.6k gas per candidate prefix length.
const DEV = process.env.GAS_DEVICE ?? "dev-1"; const PREFIX = process.env.GAS_PREFIX ?? "dev-";
const T = {FederatedLeaseRequest:[{name:"deviceId",type:"string"},{name:"consumerDomainId",type:"address"},{name:"providerDomainId",type:"address"},{name:"nonce",type:"uint256"},{name:"issuedAt",type:"uint64"},{name:"expiresAt",type:"uint64"},{name:"policyHash",type:"bytes32"},{name:"policyVersion",type:"uint64"},{name:"operation",type:"uint8"}]};
const G = {LeaseConsentGrant:[{name:"board",type:"address"},{name:"provider",type:"address"},{name:"consumer",type:"address"},{name:"deviceIdPrefix",type:"string"},{name:"version",type:"uint64"},{name:"active",type:"bool"},{name:"validUntil",type:"uint64"},{name:"srcChainId",type:"uint256"},{name:"srcContract",type:"address"},{name:"dstChainId",type:"uint256"},{name:"dstContract",type:"address"}]};
async function trial(n: number) {
  const [provider, board, consumer, submitter] = await ethers.getSigners();
  const f = async (name: string, ...a: any[]) => (await ethers.getContractFactory(name)).deploy(...a);
  const fed: any = await f("FederationConsent", provider.address);
  await fed.registerTrustedRemoteSigner(consumer.address, consumer.address); await fed.declareDomainRelation(consumer.address, true, false);
  const policy = ethers.id("p"); await fed.activatePolicy(policy, 1);
  const trust: any = await f("OnboardingTrust", await fed.getAddress());
  const pub: any = await f("ConsentPublisher"); const store: any = await f("ReplicatedConsentStore", provider.address);
  const local: any = await f("LeasingRegistry", await trust.getAddress(), await fed.getAddress(), 3600);
  const repl: any = await f("LeasingRegistryReplicatedConsent", await trust.getAddress(), await fed.getAddress(), 3600, await store.getAddress());
  const chainId = (await ethers.provider.getNetwork()).chainId; const out: [string, bigint][] = [];
  const g = async (tx: any, label: string) => { const r = await (await tx).wait(); out.push([label, r!.gasUsed]); };
  await fed.connect(board).declareDeviceIdentity(DEV);
  await trust.requestOnboarding(DEV, consumer.address); await trust.connect(consumer).approve(0);
  await g(fed.connect(board).declareBoardConsent(consumer.address, "stk", [PREFIX]), "local_declare_consent");
  const grant = async (version: number, active: boolean) => {
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const gr = { board: board.address, provider: provider.address, consumer: consumer.address, deviceIdPrefix: PREFIX, version, active, validUntil: now + 36000,
      srcChainId: chainId, srcContract: await pub.getAddress(), dstChainId: chainId, dstContract: await store.getAddress() };
    return { gr, s: ethers.Signature.from(await board.signTypedData({ name: "S4TLeaseConsentGrant", version: "1" }, G, gr)) };
  };
  const req = async (reg: any, op: number, nonce: number) => {
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const r = { deviceId: DEV, consumerDomainId: consumer.address, providerDomainId: provider.address, nonce, issuedAt: now, expiresAt: now + 600, policyHash: policy, policyVersion: 1, operation: op };
    const s = ethers.Signature.from(await consumer.signTypedData({ name: "S4TFederatedLease", version: "1", chainId, verifyingContract: await reg.getAddress() }, T, r));
    return [r, s.v, s.r, s.s];
  };
  await g(local.connect(submitter).leaseNodeUntilFederated(...(await req(local, 0, 1000 * n + 1))), "local_create");
  await g(local.connect(submitter).releaseNodeFederated(...(await req(local, 2, 1000 * n + 2))), "local_release");
  const v1 = await grant(1, true);
  await g(pub.publish(v1.gr, v1.s.v, v1.s.r, v1.s.s), "publish_grant"); await g(store.importGrant(v1.gr, v1.s.v, v1.s.r, v1.s.s), "import_grant");
  await g(repl.connect(submitter).leaseNodeUntilFederated(...(await req(repl, 0, 1000 * n + 3))), "repl_create");
  await g(repl.connect(submitter).releaseNodeFederated(...(await req(repl, 2, 1000 * n + 4))), "repl_release");
  const v2 = await grant(2, false);
  await g(pub.publish(v2.gr, v2.s.v, v2.s.r, v2.s.s), "publish_revoke"); await g(store.importGrant(v2.gr, v2.s.v, v2.s.r, v2.s.s), "import_revoke");
  await g(fed.connect(board).revokeBoardConsent(consumer.address, "stk"), "local_revoke_consent");
  for (const [l, v] of out) console.log(`${n},${l},${v}`);
}
async function main() { console.log("trial,label,gas"); for (let i = 1; i <= 20; i++) await trial(i); }
main().catch(e => { console.error(e); process.exit(1); });
