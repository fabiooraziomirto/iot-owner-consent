import { loadFixture } from "@nomicfoundation/hardhat-toolbox/network-helpers";
import { expect } from "chai";
import { ethers } from "hardhat";

// Paper Experiment A (2026-09-12 remediation): a matched-attack comparison between the
// single-authority baseline path (approve(), Sec. III-A of the paper) and the dual-consent
// path (approveViaFederation(), Sec. III-C) on the SAME deployed OnboardingTrust instance --
// not two different contracts, so the comparison is apples-to-apples on identical state.
//
// The attack: an attacker who controls neither a board's persisted key nor any domain's
// FederationConsent admin key names an address they DO control as the "owner" of a fresh
// onboarding request for a real device's deviceId, then approves it themselves. Under the
// baseline this succeeds unconditionally -- requestOnboarding() never verifies that `owner`
// represents the physical device (Sec. III-A: "the board never signs anything -- it is an
// opaque identifier"), and approve() only checks msg.sender == owner, a condition the attacker
// trivially satisfies by naming themselves. Under the federation path the identical attacker
// input is rejected, because approveViaFederation() requires an independent, previously
// mirrored board manifest the attacker cannot produce without the real board's key.
//
// This does not exercise a new contract or a new code path: both approve() and
// approveViaFederation() already exist in OnboardingTrust.sol (M19) and are already covered
// individually (OnboardingTrust.test.ts, OnboardingTrustFederation.test.ts). What is new here
// is running the identical attacker-controlled input through both paths side by side and
// asserting the divergent outcome explicitly, which no existing test does.
describe("Baseline vs. dual-consent matched attack (paper Experiment A)", function () {
  const DEVICE_ID = "device-baseline-attack-01";

  async function deployFixture() {
    const [admin, hostAdmin, remoteDomainAdmin, realBoard, attacker] = await ethers.getSigners();

    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    const federationConsent = await FederationConsent.deploy(hostAdmin.address);
    const federationAddress = await federationConsent.getAddress();

    const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
    const onboardingTrust = await OnboardingTrust.deploy(federationAddress);

    return { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, realBoard, attacker };
  }

  describe("Baseline path (approve()) -- device impersonation succeeds", function () {
    it("Should let an attacker who never controlled the board approve their own impersonation request", async function () {
      const { onboardingTrust, attacker } = await loadFixture(deployFixture);

      // Attacker requests onboarding for a device they do not own/represent, naming THEMSELVES
      // as owner -- requestOnboarding() has no notion of "does this owner really represent this
      // deviceId", by design of the single-authority baseline (Sec. III-A).
      await onboardingTrust.connect(attacker).requestOnboarding(DEVICE_ID, attacker.address);

      // Baseline approve() only checks msg.sender == owner -- the attacker satisfies this
      // trivially, since they named themselves as owner in the previous step. No second,
      // independent party (no real board, no domain relation) is ever consulted.
      await expect(onboardingTrust.connect(attacker).approve(0))
        .to.emit(onboardingTrust, "OnboardingApproved")
        .withArgs(0, DEVICE_ID, attacker.address);

      const req = await onboardingTrust.requests(0);
      expect(req.status).to.equal(1); // Status.Approved -- attack succeeded under the baseline.
    });
  });

  describe("Dual-consent path (approveViaFederation()) -- identical attacker input rejected", function () {
    it("Should reject the identical impersonation attempt when no board/domain consent was ever declared", async function () {
      const { onboardingTrust, remoteDomainAdmin, attacker } = await loadFixture(deployFixture);

      // Same attacker, same deviceId, same self-naming as owner -- the only difference is the
      // authorization path attempted. No declareDomainRelation, no declareBoardConsent/mirrored
      // board manifest exists anywhere: the attacker holds no board key and no domain admin key.
      await onboardingTrust.connect(attacker).requestOnboarding(DEVICE_ID, attacker.address);

      await expect(onboardingTrust.connect(attacker).approveViaFederation(0, remoteDomainAdmin.address))
        .to.be.revertedWith("Federation consent not matched");

      const req = await onboardingTrust.requests(0);
      expect(req.status).to.equal(0); // Status.Pending -- attack rejected under dual consent.
    });

    it("Should still reject the attacker even if they also hold a real (but unrelated) board's future consent for a different device", async function () {
      // Controls for the trivial objection "maybe any signed manifest passes" -- a real board's
      // consent for a DIFFERENT deviceId/prefix must not authorize the attacker's request.
      const { federationConsent, onboardingTrust, hostAdmin, remoteDomainAdmin, realBoard, attacker } =
        await loadFixture(deployFixture);

      await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, true, false);
      // The real board declares consent for its OWN device prefix, unrelated to the attacker's.
      await federationConsent
        .connect(realBoard)
        .declareBoardConsent(remoteDomainAdmin.address, "fleet-real", ["device-real-"]);

      await onboardingTrust.connect(attacker).requestOnboarding(DEVICE_ID, attacker.address);

      await expect(onboardingTrust.connect(attacker).approveViaFederation(0, remoteDomainAdmin.address))
        .to.be.revertedWith("Federation consent not matched");
    });
  });

  describe("Gas cost of the matched attack attempt, both paths (supports Table tab:overhead)", function () {
    it("Should record the gas cost of the successful baseline approval and the reverted federated attempt", async function () {
      const { onboardingTrust, remoteDomainAdmin, attacker } = await loadFixture(deployFixture);

      await onboardingTrust.connect(attacker).requestOnboarding(DEVICE_ID, attacker.address);
      const baselineTx = await onboardingTrust.connect(attacker).approve(0);
      const baselineReceipt = await baselineTx.wait();
      expect(baselineReceipt!.status).to.equal(1);

      await onboardingTrust.connect(attacker).requestOnboarding(`${DEVICE_ID}-2`, attacker.address);
      await expect(onboardingTrust.connect(attacker).approveViaFederation(1, remoteDomainAdmin.address)).to.be.reverted;
      // No further assertion on gas value here -- Hardhat's gas reporter (already wired for the
      // full suite, evaluation/gas-report-unit-suite/) captures approve()'s gas from this same
      // test file; the reverted approveViaFederation() call's gas is not chargeable to a real
      // attacker beyond estimateGas, since the transaction never included would be mined.
    });
  });
});
