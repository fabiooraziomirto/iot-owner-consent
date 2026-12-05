import { loadFixture } from "@nomicfoundation/hardhat-toolbox/network-helpers";
import { expect } from "chai";
import { ethers } from "hardhat";

// Task point 1 (2026-09-12 follow-up session): identity binding must be closed in the Pending
// state too, not only Approved. Before this fix, requestOnboarding() only rejected a superseding
// request when the deviceId's latest request was Approved -- a Pending request from a legitimate
// registrar was left completely unguarded. An attacker could:
//   1. wait for (or race) a legitimate registrar's Pending request for a deviceId;
//   2. open a second Pending request for the SAME deviceId, naming themselves owner;
//   3. become the "latest" request that getDeviceStatus/getDeviceAuthInfo resolve to
//      (latestRequestIdPlusOneByDevice is overwritten unconditionally by requestOnboarding);
//   4. self-approve it via approve() -- which only checks req.owner == msg.sender on THAT
//      request, never who created it or whether an earlier request for the same deviceId exists.
// This is a hijack even though the legitimate registrar's original Pending request is never
// touched and still exists on-chain at its own requestId.
describe("OnboardingTrust requestOnboarding: identity binding closed in the Pending state (task point 1)", function () {
  const DEVICE_ID = "device-pending-hijack-01";

  async function deployFixture() {
    const [hostAdmin, remoteDomainAdmin, registrar, attacker, realOwner, board] = await ethers.getSigners();

    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    const federationConsent = await FederationConsent.deploy(hostAdmin.address);
    const federationAddress = await federationConsent.getAddress();

    const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
    const onboardingTrust = await OnboardingTrust.deploy(federationAddress);

    return { federationConsent, onboardingTrust, hostAdmin, remoteDomainAdmin, registrar, attacker, realOwner, board };
  }

  it("REGRESSION: a registrar opens a Pending request; an attacker's duplicate Pending request for the same deviceId is rejected, and getDeviceStatus/getDeviceAuthInfo still resolve to the registrar's original request", async function () {
    const { onboardingTrust, registrar, attacker, realOwner } = await loadFixture(deployFixture);

    // 1. Authorized registrar creates a Pending request for deviceId.
    await onboardingTrust.connect(registrar).requestOnboarding(DEVICE_ID, realOwner.address);
    expect(await onboardingTrust.getDeviceStatus(DEVICE_ID)).to.equal(0); // Pending

    // 2. Attacker creates a second request for the same deviceId, naming themselves owner.
    await expect(
      onboardingTrust.connect(attacker).requestOnboarding(DEVICE_ID, attacker.address)
    ).to.be.revertedWith("Device has a pending request from another requester");

    // 3./4. The record read by getDeviceStatus/getDeviceAuthInfo is NOT replaced, and the
    // attacker has no request of their own to approve (requestId 1 was never created).
    const authInfo = await onboardingTrust.getDeviceAuthInfo(DEVICE_ID);
    expect(authInfo[0]).to.equal(0); // still Pending
    expect(authInfo[3]).to.equal(realOwner.address); // owner still the legitimate one
    await expect(onboardingTrust.connect(attacker).approve(1)).to.be.reverted; // no such request
  });

  it("Duplicate Pending: rejected regardless of which owner address the attacker names", async function () {
    const { onboardingTrust, registrar, attacker } = await loadFixture(deployFixture);
    await onboardingTrust.connect(registrar).requestOnboarding(DEVICE_ID, registrar.address);
    await expect(
      onboardingTrust.connect(attacker).requestOnboarding(DEVICE_ID, registrar.address)
    ).to.be.revertedWith("Device has a pending request from another requester");
  });

  it("Duplicate Approved: still rejected exactly as before this fix (unconditional, no requester exception)", async function () {
    const { onboardingTrust, registrar, attacker, realOwner } = await loadFixture(deployFixture);
    await onboardingTrust.connect(registrar).requestOnboarding(DEVICE_ID, realOwner.address);
    await onboardingTrust.connect(realOwner).approve(0);

    // Even the ORIGINAL registrar cannot silently supersede their own Approved request --
    // Approved keeps the strict, unconditional guard: an explicit revoke() is required first.
    await expect(
      onboardingTrust.connect(registrar).requestOnboarding(DEVICE_ID, realOwner.address)
    ).to.be.revertedWith("Device has an active approved request; revoke it first");
    await expect(
      onboardingTrust.connect(attacker).requestOnboarding(DEVICE_ID, attacker.address)
    ).to.be.revertedWith("Device has an active approved request; revoke it first");
  });

  it("Duplicate Revoked: allowed -- legitimate re-onboarding after revoke is preserved", async function () {
    const { onboardingTrust, registrar, realOwner, attacker } = await loadFixture(deployFixture);
    await onboardingTrust.connect(registrar).requestOnboarding(DEVICE_ID, realOwner.address);
    await onboardingTrust.connect(realOwner).approve(0);
    await onboardingTrust.connect(realOwner).revoke(0);
    expect(await onboardingTrust.getDeviceStatus(DEVICE_ID)).to.equal(3); // Revoked

    // Anyone (not just the original registrar) may open a fresh request once the previous one
    // is no longer active -- Revoked was never part of the "active" set, unchanged by this fix.
    await onboardingTrust.connect(attacker).requestOnboarding(DEVICE_ID, attacker.address);
    expect(await onboardingTrust.getDeviceStatus(DEVICE_ID)).to.equal(0); // Pending, request 1
  });

  it("Duplicate Rejected: allowed -- Rejected was never part of the active set", async function () {
    const { onboardingTrust, registrar, realOwner, attacker } = await loadFixture(deployFixture);
    await onboardingTrust.connect(registrar).requestOnboarding(DEVICE_ID, realOwner.address);
    await onboardingTrust.connect(realOwner).reject(0);
    expect(await onboardingTrust.getDeviceStatus(DEVICE_ID)).to.equal(2); // Rejected

    await onboardingTrust.connect(attacker).requestOnboarding(DEVICE_ID, attacker.address);
    expect(await onboardingTrust.getDeviceStatus(DEVICE_ID)).to.equal(0); // Pending, request 1
  });

  it("Legitimate re-onboarding: the ORIGINAL requester may replace/retry their own still-Pending request (e.g. to correct the owner address)", async function () {
    const { onboardingTrust, registrar, realOwner, attacker } = await loadFixture(deployFixture);
    await onboardingTrust.connect(registrar).requestOnboarding(DEVICE_ID, attacker.address); // typo'd owner
    expect(await onboardingTrust.getDeviceStatus(DEVICE_ID)).to.equal(0);

    // Same requester corrects it -- allowed, no revoke needed for a Pending (never-approved) request.
    await onboardingTrust.connect(registrar).requestOnboarding(DEVICE_ID, realOwner.address);
    const authInfo = await onboardingTrust.getDeviceAuthInfo(DEVICE_ID);
    expect(authInfo[3]).to.equal(realOwner.address);
  });

  it("Attacker cannot revoke a request that is not their own (Pending has no revoke path at all, Approved requires owner/requester)", async function () {
    const { onboardingTrust, registrar, realOwner, attacker } = await loadFixture(deployFixture);
    await onboardingTrust.connect(registrar).requestOnboarding(DEVICE_ID, realOwner.address);

    // revoke() only accepts Approved requests -- a Pending one reverts regardless of caller.
    await expect(onboardingTrust.connect(attacker).revoke(0)).to.be.revertedWith("Not authorized");
    await expect(onboardingTrust.connect(registrar).revoke(0)).to.be.revertedWith("Request not approved");

    await onboardingTrust.connect(realOwner).approve(0);
    await expect(onboardingTrust.connect(attacker).revoke(0)).to.be.revertedWith("Not authorized");
  });

  it("approveViaFederation() compatibility: a federated request is Pending until matched, and is subject to the same Pending-duplicate guard as the local-allowlist path", async function () {
    const { onboardingTrust, federationConsent, registrar, attacker, board, remoteDomainAdmin, hostAdmin } = await loadFixture(deployFixture);

    await federationConsent.connect(board).declareBoardConsent(
      remoteDomainAdmin.address, "pending-hijack-stack", ["device-pending-hijack-"]
    );

    // Federated request: owner field is the board's own address (per M19 convention).
    await onboardingTrust.connect(registrar).requestOnboarding(DEVICE_ID, board.address);
    expect(await onboardingTrust.getDeviceStatus(DEVICE_ID)).to.equal(0); // Pending, not yet matched

    // Attacker cannot open a duplicate Pending request while it is outstanding, even though it
    // has not been approved by anyone yet -- exactly the same guard, regardless of which path
    // (local vs federation) the request is eventually meant to go through.
    await expect(
      onboardingTrust.connect(attacker).requestOnboarding(DEVICE_ID, attacker.address)
    ).to.be.revertedWith("Device has a pending request from another requester");

    // The registrar's own request is untouched by the new guard and still goes through the
    // ordinary approveViaFederation() match logic (unrelated to this fix: declareBoardConsent
    // only populates the LOCAL board-consent index used by matchBoardConsent, not the mirrored
    // remoteBoardConsents index approveViaFederation/matchCrossDomainConsent reads -- that mirror
    // is populated only via submitCrossDomainMessage[WithBoardAuth], out of scope here). What
    // matters for this guard is that the call reaches the match check at all, on the SAME request
    // (id 0) the registrar originally opened -- i.e. the Pending-duplicate guard above did not
    // consume or otherwise disturb it.
    await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, false, true);
    await expect(onboardingTrust.approveViaFederation(0, remoteDomainAdmin.address))
      .to.be.revertedWith("Federation consent not matched");
    expect(await onboardingTrust.getDeviceStatus(DEVICE_ID)).to.equal(0); // still Pending, request 0
  });
});
