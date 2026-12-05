import { expect } from "chai";
import { ethers } from "hardhat";

describe("Experimental mirrored consent lease", function () {
  const types = { FederatedLeaseRequest: [
    {name:"deviceId",type:"string"}, {name:"consumerDomainId",type:"address"},
    {name:"providerDomainId",type:"address"}, {name:"nonce",type:"uint256"},
    {name:"issuedAt",type:"uint64"}, {name:"expiresAt",type:"uint64"},
    {name:"policyHash",type:"bytes32"}, {name:"policyVersion",type:"uint64"},
    {name:"operation",type:"uint8"} ] };
  it("selects local or mirrored consent while preserving signature, nonce and policy guards", async function () {
    const [admin, consumer, board, source, attacker] = await ethers.getSigners();
    const hash = ethers.id("policy");
    const consent = await (await ethers.getContractFactory("ConsentLookupFixture")).deploy(admin.address, consumer.address, board.address, hash);
    const onboarding = await (await ethers.getContractFactory("OnboardingLookupFixture")).deploy();
    const local = await (await ethers.getContractFactory("LeasingRegistry")).deploy(await onboarding.getAddress(), await consent.getAddress(), 3600);
    const mirror = await (await ethers.getContractFactory("LeasingRegistryMirroredConsent")).deploy(await onboarding.getAddress(), await consent.getAddress(), 3600, source.address);
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const request = {deviceId:"device-1",consumerDomainId:consumer.address,providerDomainId:admin.address,nonce:1,issuedAt:now,expiresAt:now+600,policyHash:hash,policyVersion:1,operation:0};
    async function signature(registry:any, who:any, req:any) {
      const domain = {name:"S4TFederatedLease",version:"1",chainId:(await ethers.provider.getNetwork()).chainId,verifyingContract:await registry.getAddress()};
      return ethers.Signature.from(await who.signTypedData(domain, types, req));
    }
    async function send(registry:any, req:any, who:any=consumer) { const sig=await signature(registry,who,req); return registry.leaseNodeUntilFederated(req,sig.v,sig.r,sig.s); }
    await consent.setConsents(false,true);
    await expect(send(local,request)).to.be.revertedWith("Provider board consent toward consumer is inactive");
    await expect(send(mirror,request,attacker)).to.be.revertedWith("Invalid signature");
    await expect(send(mirror,{...request,policyVersion:2})).to.be.revertedWith("Policy is not active");
    await expect(send(mirror,request)).to.emit(mirror,"FederatedLeaseCreated");
    await expect(send(mirror,request)).to.be.revertedWith("Nonce already used");
    await consent.setConsents(true,false);
    await expect(send(local,{...request,nonce:2})).to.emit(local,"FederatedLeaseCreated");
    await expect(send(mirror,{...request,nonce:2})).to.be.revertedWith("Provider board consent toward consumer is inactive");
  });
});
