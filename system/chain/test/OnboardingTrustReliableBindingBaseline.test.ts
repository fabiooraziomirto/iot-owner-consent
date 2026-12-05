import { loadFixture } from "@nomicfoundation/hardhat-toolbox/network-helpers";
import { expect } from "chai";
import { ethers } from "hardhat";

// Pre-submission review, P0 #6 (paper/REVIEW_PRE_SUBMISSION.md) -- POST-FIX
// (paper/EXPERIMENTS_RESULTS_2026-09-12.md Experiment D).
//
// This suite originally demonstrated that OnboardingTrust.getDeviceStatus/getDeviceAuthInfo
// resolve "the" status of a deviceId to whichever request was created MOST RECENTLY for that
// deviceId string, with no requirement that only one request ever exist per device, nor that a
// later request come from the same or any trusted party as an earlier one. An attacker who could
// not touch a trusted registrar's genuine, Approved request could still open and self-approve a
// SECOND, later request for the identical deviceId, hijacking every downstream reader of "the"
// device's status (LeasingRegistry included).
//
// Fix (OnboardingTrust.sol, requestOnboarding): a new request for a deviceId whose current latest
// request is still Approved is now rejected -- an explicit revoke() (authorized only for that
// request's own owner or requester) is required first. This suite now verifies the fix closes
// the hijack, and that the legitimate re-onboarding flow (revoke, then re-request) still works.
describe("OnboardingTrust requestOnboarding: hijack via request succession is now closed (paper Experiment D)", function () {
  const DEVICE_ID = "device-reliable-binding-01";

  async function deployFixture() {
    const [hostAdmin, remoteDomainAdmin, trustedRegistrar, realDeviceOwner, attacker, board] = await ethers.getSigners();

    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    const federationConsent = await FederationConsent.deploy(hostAdmin.address);
    const federationAddress = await federationConsent.getAddress();

    const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
    const onboardingTrust = await OnboardingTrust.deploy(federationAddress);

    return {
      federationConsent, federationAddress, onboardingTrust,
      hostAdmin, remoteDomainAdmin, trustedRegistrar, realDeviceOwner, attacker, board,
    };
  }

  it("Baseline A: a trusted registrar's own request cannot be approved by the attacker directly", async function () {
    const { onboardingTrust, realDeviceOwner, attacker } = await loadFixture(deployFixture);

    await onboardingTrust.requestOnboarding(DEVICE_ID, realDeviceOwner.address);
    await expect(onboardingTrust.connect(attacker).approve(0)).to.be.reverted;
  });

  it("FIXED: the attacker can no longer open a second, later request for the SAME deviceId while the registrar's request is still Approved -- the hijack is rejected on-chain", async function () {
    const { onboardingTrust, realDeviceOwner, attacker } = await loadFixture(deployFixture);

    // Legitimate flow: trusted registrar opens request 0, real owner approves it.
    await onboardingTrust.requestOnboarding(DEVICE_ID, realDeviceOwner.address);
    await onboardingTrust.connect(realDeviceOwner).approve(0);
    expect(await onboardingTrust.getDeviceStatus(DEVICE_ID)).to.equal(1); // Approved

    // Attacker attempts the SAME hijack that used to succeed: open a second request for the
    // identical deviceId, naming themselves owner. It is now rejected outright.
    await expect(
      onboardingTrust.connect(attacker).requestOnboarding(DEVICE_ID, attacker.address)
    ).to.be.revertedWith("Device has an active approved request; revoke it first");

    // The registrar's genuine request remains the one and only authoritative record.
    const authInfo = await onboardingTrust.getDeviceAuthInfo(DEVICE_ID);
    expect(authInfo[0]).to.equal(1); // Approved
    expect(authInfo[3]).to.equal(realDeviceOwner.address); // owner unchanged, never hijacked
  });

  it("FIXED: the attacker still cannot revoke the registrar's request themselves (neither owner nor requester), so the hijack has no path around the new guard", async function () {
    const { onboardingTrust, realDeviceOwner, attacker } = await loadFixture(deployFixture);

    await onboardingTrust.requestOnboarding(DEVICE_ID, realDeviceOwner.address); // requester = hostAdmin (deployer/default signer)
    await onboardingTrust.connect(realDeviceOwner).approve(0);

    await expect(onboardingTrust.connect(attacker).revoke(0)).to.be.revertedWith("Not authorized");
    await expect(
      onboardingTrust.connect(attacker).requestOnboarding(DEVICE_ID, attacker.address)
    ).to.be.revertedWith("Device has an active approved request; revoke it first");
  });

  it("Legitimate re-onboarding still works: after the real owner revokes their own approved request, a new request for the same deviceId is accepted normally", async function () {
    const { onboardingTrust, realDeviceOwner, attacker } = await loadFixture(deployFixture);

    await onboardingTrust.requestOnboarding(DEVICE_ID, realDeviceOwner.address);
    await onboardingTrust.connect(realDeviceOwner).approve(0);

    // The real owner (authorized: req.owner) revokes their own request.
    await onboardingTrust.connect(realDeviceOwner).revoke(0);
    expect(await onboardingTrust.getDeviceStatus(DEVICE_ID)).to.equal(3); // Revoked

    // Now a new request for the same deviceId is accepted -- the guard only blocks superseding
    // an Approved request, not a Revoked/Rejected/Pending/FederationInvalidated one.
    await onboardingTrust.requestOnboarding(DEVICE_ID, attacker.address);
    expect(await onboardingTrust.getDeviceStatus(DEVICE_ID)).to.equal(0); // Pending, request 1

    // The attacker's new Pending request is not auto-approved by anything -- approve() still
    // requires being the named owner, which the attacker validly is for THIS legitimately-opened
    // request (there is no genuine board/registrar behind it to contest it in this scenario, by
    // construction -- this is the expected, unchanged single-authority behavior for a device with
    // no active binding, not a regression of this fix).
    await onboardingTrust.connect(attacker).approve(1);
    expect(await onboardingTrust.getDeviceStatus(DEVICE_ID)).to.equal(1); // Approved
  });

  it("FIXED: Baseline B (identity binding + board-consent requirement, still single-domain) -- the same hijack attempt via approve() is also rejected now, and approveViaFederation() independently rejects the attacker as before", async function () {
    const { onboardingTrust, federationConsent, realDeviceOwner, attacker, board } = await loadFixture(deployFixture);

    // The real board genuinely declares consent for the registrar's own (legitimate) external
    // domain/stack -- exactly the kind of "board consent requirement" Baseline B adds on top of
    // Baseline A.
    await federationConsent.connect(board).declareBoardConsent(
      realDeviceOwner.address, "reliable-binding-stack", ["device-reliable-binding-"]
    );

    await onboardingTrust.requestOnboarding(DEVICE_ID, realDeviceOwner.address);
    await onboardingTrust.connect(realDeviceOwner).approve(0);

    // The attacker still has no board key and no domain relation, and now also cannot open a
    // superseding request while the registrar's is Approved -- the hijack is closed for this
    // path too, without ever needing to check board consent inside approve() itself.
    await expect(
      onboardingTrust.connect(attacker).requestOnboarding(DEVICE_ID, attacker.address)
    ).to.be.revertedWith("Device has an active approved request; revoke it first");

    // Contrast, preserved from the original suite: approveViaFederation() (dual consent) was
    // already independently robust against this attacker input -- it requires
    // matchCrossDomainConsent(remoteDomainId, attacker.address, DEVICE_ID) to hold, and no real
    // board has ever declared consent FOR THE ATTACKER'S OWN ADDRESS. Demonstrated here on a
    // freshly opened request for a DIFFERENT deviceId (since DEVICE_ID's slot is now locked while
    // Approved), to keep this assertion independent of the fix above.
    const OTHER_DEVICE_ID = "device-reliable-binding-02";
    await onboardingTrust.connect(attacker).requestOnboarding(OTHER_DEVICE_ID, attacker.address);
    const otherRequestId = 1;
    await expect(
      onboardingTrust.connect(attacker).approveViaFederation(otherRequestId, realDeviceOwner.address)
    ).to.be.revertedWith("Federation consent not matched");
  });
});
