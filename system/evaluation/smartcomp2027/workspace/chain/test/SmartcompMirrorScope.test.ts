import { expect } from "chai";
import { ethers } from "hardhat";
import { submitBoardConsentMessage } from "./helpers/boardAuth";

describe("Experimental mirror authorization scope", function () {
  it("shows that a board signature for the provider is not consent to a consumer", async function () {
    const [provider, source, board, consumer] = await ethers.getSigners();
    const federation = await (await ethers.getContractFactory("FederationConsent")).deploy(provider.address);
    await federation.registerTrustedRemoteSigner(source.address, source.address);
    await federation.registerTrustedRemoteSigner(consumer.address, consumer.address);
    await federation.declareDomainRelation(consumer.address, true, false);
    await federation.connect(board).declareDeviceIdentity("sensor-1");
    const policy = ethers.id("scope-policy");
    await federation.activatePolicy(policy, 1);
    const trust = await (await ethers.getContractFactory("OnboardingTrust")).deploy(await federation.getAddress());
    await trust.requestOnboarding("sensor-1", consumer.address);
    await trust.connect(consumer).approve(0);
    const mirror = await (await ethers.getContractFactory("LeasingRegistryMirroredConsent")).deploy(await trust.getAddress(), await federation.getAddress(), 3600, source.address);
    const message = {msgType:2, sourceDomainId:source.address, destinationDomainId:provider.address,
      board:board.address, stackId:"stack", deviceId:"", deviceIdPrefixes:["sensor-"],
      isProvider:false, isConsumer:false, sequence:1};
    await submitBoardConsentMessage(federation, source, board, message);
    expect((await federation.matchBoardConsent(board.address, consumer.address, "sensor-1"))[0]).to.equal(false);
    expect((await federation.matchCrossDomainConsent(source.address, board.address, "sensor-1"))[3]).to.equal(true);
    const now=(await ethers.provider.getBlock("latest"))!.timestamp;
    const request={deviceId:"sensor-1",consumerDomainId:consumer.address,providerDomainId:provider.address,nonce:1,issuedAt:now,expiresAt:now+600,policyHash:policy,policyVersion:1,operation:0};
    const types={FederatedLeaseRequest:[{name:"deviceId",type:"string"},{name:"consumerDomainId",type:"address"},{name:"providerDomainId",type:"address"},{name:"nonce",type:"uint256"},{name:"issuedAt",type:"uint64"},{name:"expiresAt",type:"uint64"},{name:"policyHash",type:"bytes32"},{name:"policyVersion",type:"uint64"},{name:"operation",type:"uint8"}]};
    const domain={name:"S4TFederatedLease",version:"1",chainId:(await ethers.provider.getNetwork()).chainId,verifyingContract:await mirror.getAddress()};
    const sig=ethers.Signature.from(await consumer.signTypedData(domain,types,request));
    await expect(mirror.leaseNodeUntilFederated(request,sig.v,sig.r,sig.s)).to.emit(mirror,"FederatedLeaseCreated");
  });
});
