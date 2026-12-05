import { loadFixture } from "@nomicfoundation/hardhat-toolbox/network-helpers";
import { expect } from "chai";
import { ethers } from "hardhat";

describe("LeasingRegistry", function () {
  async function deployContractsFixture() {
    const [admin, owner, otherAccount, domainAdmin] = await ethers.getSigners();

    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    const federationConsent = await FederationConsent.deploy(domainAdmin.address);

    const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
    const trust = await OnboardingTrust.deploy(await federationConsent.getAddress());

    const LeasingRegistry = await ethers.getContractFactory("LeasingRegistry");
    const registry = await LeasingRegistry.deploy(
      await trust.getAddress(),
      await federationConsent.getAddress(),
      30 * 24 * 60 * 60
    );

    return { trust, registry, federationConsent, admin, owner, otherAccount, domainAdmin };
  }

  describe("leaseNode", function () {
    it("Should lease an approved node when called by the device's registered owner", async function () {
      const { trust, registry, admin, owner } = await loadFixture(deployContractsFixture);

      await trust.connect(admin).requestOnboarding("worker-1", owner.address);
      await trust.connect(owner).approve(0);

      await expect(registry.connect(owner).leaseNode("worker-1"))
        .to.emit(registry, "NodeLeased")
        .withArgs("worker-1", owner.address);

      const leaseInfo = await registry.leases("worker-1");
      expect(leaseInfo.isLeased).to.be.true;
      expect(leaseInfo.leasedBy).to.equal(owner.address);
    });

    // FIX 1 (security): before this fix, leaseNode had no authorization check at all -- any
    // account could take out an indefinite lease on any Approved node. This test demonstrates
    // the vulnerability is closed: an unrelated account (neither the device owner nor any other
    // privileged party) must be rejected.
    it("Should revert if called by an account that is not the device's registered owner", async function () {
      const { trust, registry, admin, owner, otherAccount } = await loadFixture(deployContractsFixture);

      await trust.connect(admin).requestOnboarding("worker-1", owner.address);
      await trust.connect(owner).approve(0);

      await expect(registry.connect(otherAccount).leaseNode("worker-1"))
        .to.be.revertedWith("Not authorized to lease this node");

      const leaseInfo = await registry.leases("worker-1");
      expect(leaseInfo.isLeased).to.be.false;
    });

    it("Should revert if node is not approved", async function () {
      const { trust, registry, admin, owner } = await loadFixture(deployContractsFixture);

      await trust.connect(admin).requestOnboarding("worker-1", owner.address);
      // Not approved

      await expect(registry.connect(owner).leaseNode("worker-1"))
        .to.be.revertedWith("Node not approved");
    });

    it("Should revert if node does not exist", async function () {
      const { registry, otherAccount } = await loadFixture(deployContractsFixture);

      await expect(registry.connect(otherAccount).leaseNode("worker-1"))
        .to.be.revertedWith("Device not found");
    });

    it("Should revert if node is already leased", async function () {
      const { trust, registry, admin, owner } = await loadFixture(deployContractsFixture);

      await trust.connect(admin).requestOnboarding("worker-1", owner.address);
      await trust.connect(owner).approve(0);

      await registry.connect(owner).leaseNode("worker-1");

      await expect(registry.connect(owner).leaseNode("worker-1"))
        .to.be.revertedWith("Node already leased");
    });
  });

  describe("releaseNode", function () {
    it("Should release a leased node", async function () {
      const { trust, registry, admin, owner } = await loadFixture(deployContractsFixture);

      await trust.connect(admin).requestOnboarding("worker-1", owner.address);
      await trust.connect(owner).approve(0);
      await registry.connect(owner).leaseNode("worker-1");

      await expect(registry.connect(owner).releaseNode("worker-1"))
        .to.emit(registry, "NodeReleased")
        .withArgs("worker-1", owner.address);

      const leaseInfo = await registry.leases("worker-1");
      expect(leaseInfo.isLeased).to.be.false;
      expect(leaseInfo.leasedBy).to.equal(ethers.ZeroAddress);
    });

    it("Should revert if called by someone else", async function () {
      const { trust, registry, admin, owner } = await loadFixture(deployContractsFixture);

      await trust.connect(admin).requestOnboarding("worker-1", owner.address);
      await trust.connect(owner).approve(0);
      await registry.connect(owner).leaseNode("worker-1");

      await expect(registry.connect(admin).releaseNode("worker-1"))
        .to.be.revertedWith("Not the current leaser");
    });

    it("Should revert if node is not leased", async function () {
      const { registry, otherAccount } = await loadFixture(deployContractsFixture);
      
      await expect(registry.connect(otherAccount).releaseNode("worker-1"))
        .to.be.revertedWith("Node not leased");
    });
  });
});
