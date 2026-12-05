import { loadFixture } from "@nomicfoundation/hardhat-toolbox/network-helpers";
import { expect } from "chai";
import { ethers } from "hardhat";

// ACE-OAuth-style (RFC 9200) baseline for the paper's external-comparison table. See
// contracts/eval/BaselineTokenCapability.sol for the design rationale: a self-contained,
// admin-signed bearer token with expiry and early revocation, verified on-chain with no
// board/device counter-signature and no cross-domain consent.
describe("BaselineTokenCapability", function () {
  const TOKEN_TYPES = {
    AccessToken: [
      { name: "deviceId", type: "string" },
      { name: "consumer", type: "address" },
      { name: "jti", type: "uint256" },
      { name: "issuedAt", type: "uint64" },
      { name: "expiresAt", type: "uint64" },
    ],
  };

  async function deployFixture() {
    const [admin, consumer, other] = await ethers.getSigners();
    const BaselineTokenCapability = await ethers.getContractFactory("BaselineTokenCapability");
    const token = await BaselineTokenCapability.deploy(admin.address);
    const network = await ethers.provider.getNetwork();
    const domain = {
      name: "S4TBaselineToken",
      version: "1",
      chainId: network.chainId,
      verifyingContract: await token.getAddress(),
    };
    return { token, admin, consumer, other, domain };
  }

  async function signToken(admin: any, domain: any, value: any) {
    const sig = ethers.Signature.from(await admin.signTypedData(domain, TOKEN_TYPES, value));
    return { v: sig.v, r: sig.r, s: sig.s };
  }

  it("leases a device given a validly signed, unexpired, unrevoked token", async function () {
    const { token, admin, consumer, domain } = await loadFixture(deployFixture);
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const value = { deviceId: "device-1", consumer: consumer.address, jti: 1, issuedAt: now, expiresAt: now + 3600 };
    const sig = await signToken(admin, domain, value);

    await expect(token.connect(consumer).leaseNode(value, sig.v, sig.r, sig.s))
      .to.emit(token, "Leased")
      .withArgs("device-1", consumer.address, 1);
  });

  it("rejects a token signed by a non-admin key", async function () {
    const { token, consumer, other, domain } = await loadFixture(deployFixture);
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const value = { deviceId: "device-1", consumer: consumer.address, jti: 1, issuedAt: now, expiresAt: now + 3600 };
    const sig = await signToken(other, domain, value);
    await expect(token.connect(consumer).leaseNode(value, sig.v, sig.r, sig.s)).to.be.revertedWithCustomError(
      token,
      "InvalidSigner"
    );
  });

  it("rejects an expired token", async function () {
    const { token, admin, consumer, domain } = await loadFixture(deployFixture);
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const value = { deviceId: "device-1", consumer: consumer.address, jti: 1, issuedAt: now - 7200, expiresAt: now - 3600 };
    const sig = await signToken(admin, domain, value);
    await expect(token.connect(consumer).leaseNode(value, sig.v, sig.r, sig.s)).to.be.revertedWithCustomError(
      token,
      "TokenExpired"
    );
  });

  it("rejects a token bound to a different consumer than the caller", async function () {
    const { token, admin, consumer, other, domain } = await loadFixture(deployFixture);
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const value = { deviceId: "device-1", consumer: consumer.address, jti: 1, issuedAt: now, expiresAt: now + 3600 };
    const sig = await signToken(admin, domain, value);
    await expect(token.connect(other).leaseNode(value, sig.v, sig.r, sig.s)).to.be.revertedWithCustomError(
      token,
      "ConsumerMismatch"
    );
  });

  it("honors early revocation of an otherwise-valid, unexpired token (ACE-OAuth introspection analogue)", async function () {
    const { token, admin, consumer, domain } = await loadFixture(deployFixture);
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const value = { deviceId: "device-1", consumer: consumer.address, jti: 1, issuedAt: now, expiresAt: now + 3600 };
    const sig = await signToken(admin, domain, value);

    await expect(token.connect(admin).revokeToken(1)).to.emit(token, "TokenRevoked").withArgs(1);
    await expect(token.connect(consumer).leaseNode(value, sig.v, sig.r, sig.s)).to.be.revertedWithCustomError(
      token,
      "TokenRevokedError"
    );
  });

  it("rejects revokeToken from a non-admin caller", async function () {
    const { token, other } = await loadFixture(deployFixture);
    await expect(token.connect(other).revokeToken(1)).to.be.revertedWithCustomError(token, "NotAdmin");
  });

  it("rejects a double lease and enforces release by the lease holder only", async function () {
    const { token, admin, consumer, other, domain } = await loadFixture(deployFixture);
    const now = (await ethers.provider.getBlock("latest"))!.timestamp;
    const value = { deviceId: "device-1", consumer: consumer.address, jti: 1, issuedAt: now, expiresAt: now + 3600 };
    const sig = await signToken(admin, domain, value);
    await token.connect(consumer).leaseNode(value, sig.v, sig.r, sig.s);

    const value2 = { ...value, jti: 2 };
    const sig2 = await signToken(admin, domain, value2);
    await expect(token.connect(consumer).leaseNode(value2, sig2.v, sig2.r, sig2.s)).to.be.revertedWithCustomError(
      token,
      "AlreadyLeased"
    );
    await expect(token.connect(other).releaseNode("device-1")).to.be.revertedWithCustomError(token, "NotLeaseHolder");
    await expect(token.connect(consumer).releaseNode("device-1")).to.emit(token, "Released").withArgs("device-1");
  });
});
