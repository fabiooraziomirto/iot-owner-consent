import { loadFixture } from "@nomicfoundation/hardhat-toolbox/network-helpers";
import { expect } from "chai";
import { ethers } from "hardhat";

// Baseline for the paper's external-comparison table (Sec. VI, response to the "no quantitative
// comparison with FairAccess/Zhang et al." review point). See contracts/eval/BaselineACL.sol for
// the design rationale: a standalone, single-authority grant/revoke ACL with no board/device
// counter-signature and no cross-domain consent.
describe("BaselineACL", function () {
  async function deployFixture() {
    const [admin, consumer, other] = await ethers.getSigners();
    const BaselineACL = await ethers.getContractFactory("BaselineACL");
    const acl = await BaselineACL.deploy(admin.address);
    return { acl, admin, consumer, other };
  }

  it("grants and leases access for the designated consumer", async function () {
    const { acl, admin, consumer } = await loadFixture(deployFixture);
    await expect(acl.connect(admin).grantAccess("device-1", consumer.address))
      .to.emit(acl, "AccessGranted")
      .withArgs("device-1", consumer.address);

    await expect(acl.connect(consumer).leaseNode("device-1"))
      .to.emit(acl, "Leased")
      .withArgs("device-1", consumer.address);
    expect(await acl.leasedBy(ethers.keccak256(ethers.toUtf8Bytes("device-1")))).to.equal(consumer.address);
  });

  it("rejects grant/revoke from a non-admin caller", async function () {
    const { acl, consumer, other } = await loadFixture(deployFixture);
    await expect(acl.connect(other).grantAccess("device-1", consumer.address)).to.be.revertedWithCustomError(
      acl,
      "NotAdmin"
    );
    await expect(acl.connect(other).revokeAccess("device-1")).to.be.revertedWithCustomError(acl, "NotAdmin");
  });

  it("rejects leaseNode from a non-granted consumer", async function () {
    const { acl, admin, consumer, other } = await loadFixture(deployFixture);
    await acl.connect(admin).grantAccess("device-1", consumer.address);
    await expect(acl.connect(other).leaseNode("device-1")).to.be.revertedWithCustomError(acl, "NotGranted");
  });

  it("takes effect immediately: revoked access can no longer be leased", async function () {
    const { acl, admin, consumer } = await loadFixture(deployFixture);
    await acl.connect(admin).grantAccess("device-1", consumer.address);
    await acl.connect(admin).revokeAccess("device-1");
    await expect(acl.connect(consumer).leaseNode("device-1")).to.be.revertedWithCustomError(acl, "NotGranted");
  });

  it("does not terminate an already-established lease on revocation (documented limitation, mirrors P3)", async function () {
    const { acl, admin, consumer } = await loadFixture(deployFixture);
    await acl.connect(admin).grantAccess("device-1", consumer.address);
    await acl.connect(consumer).leaseNode("device-1");
    await acl.connect(admin).revokeAccess("device-1");
    // The lease record itself is untouched by revocation -- only a *new* leaseNode call is
    // blocked. This intentionally reproduces the federated system's own documented gap between
    // registry-authorization revocation and resource-access termination (Sec. V, P3).
    expect(await acl.leasedBy(ethers.keccak256(ethers.toUtf8Bytes("device-1")))).to.equal(consumer.address);
  });

  it("rejects a double lease and enforces release by the lease holder only", async function () {
    const { acl, admin, consumer, other } = await loadFixture(deployFixture);
    await acl.connect(admin).grantAccess("device-1", consumer.address);
    await acl.connect(consumer).leaseNode("device-1");
    await expect(acl.connect(consumer).leaseNode("device-1")).to.be.revertedWithCustomError(acl, "AlreadyLeased");
    await expect(acl.connect(other).releaseNode("device-1")).to.be.revertedWithCustomError(acl, "NotLeaseHolder");
    await expect(acl.connect(consumer).releaseNode("device-1")).to.emit(acl, "Released").withArgs("device-1");
  });
});
