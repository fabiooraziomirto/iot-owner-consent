import { loadFixture } from "@nomicfoundation/hardhat-toolbox/network-helpers";
import { expect } from "chai";
import { ethers } from "hardhat";

// M24 vector 2 (FIXED by FIX 4, chain/contracts/OnboardingTrust.sol): requestOnboarding is fully
// permissionless and uncapped. getDeviceStatus/getDeviceAuthInfo used to scan ALL historical
// requests backward (already flagged as a known scalability limit in their own NatSpec) -- this
// was the "cross-victim" DoS vector: an attacker's cheap flood of requestOnboarding calls grew the
// read cost paid by EVERY future getDeviceStatus/getDeviceAuthInfo call, including for a
// completely unrelated victim device the attacker never touched. FIX 4 replaced the backward scan
// with an O(1) mapping lookup (latestRequestIdPlusOneByDevice, maintained in requestOnboarding) --
// this suite now demonstrates gas stays constant regardless of unrelated history size, inverting
// the assertions that used to demonstrate linear growth. See evaluation/m24/scenarios/
// 02_onboarding_request_flood.sh for the pre-fix real-infra measurement this test used to mirror.

describe("OnboardingTrust DoS mitigation (FIX 4): getDeviceStatus cost stays constant regardless of unrelated prior requests (was M24 vector 2)", function () {
  async function deployFixture() {
    const [admin, hostAdmin, attacker, victimOwner] = await ethers.getSigners();

    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    const federationConsent = await FederationConsent.deploy(hostAdmin.address);

    const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
    const onboardingTrust = await OnboardingTrust.deploy(await federationConsent.getAddress());

    return { onboardingTrust, admin, attacker, victimOwner };
  }

  it("Should keep getDeviceStatus gas constant regardless of the number of unrelated prior requests, for a victim device the flood never touched (FIX 4: was linear growth)", async function () {
    this.timeout(120_000);
    const { onboardingTrust, admin, attacker, victimOwner } = await loadFixture(deployFixture);

    // Victim onboards ONCE, at the very start, before any flooding -- getDeviceStatus for this
    // device now does a single O(1) mapping lookup regardless of what the attacker floods after.
    await onboardingTrust.connect(admin).requestOnboarding("victim-device", victimOwner.address);

    const sizes = [10, 100, 1000];
    const gasAtN: Record<number, bigint> = {};
    let alreadyFlooded = 0;

    for (const n of sizes) {
      const toAdd = n - alreadyFlooded;
      for (let i = 0; i < toAdd; i++) {
        await onboardingTrust.connect(attacker).requestOnboarding(`flood-${n}-${i}`, attacker.address);
      }
      alreadyFlooded = n;

      const gas = await onboardingTrust.getDeviceStatus.estimateGas("victim-device");
      gasAtN[n] = gas;
    }

    // FIX 4: an O(1) mapping lookup costs exactly the same regardless of how much unrelated
    // history has accumulated -- no growth at all, not just "less growth" or "bounded growth".
    expect(gasAtN[100]).to.equal(gasAtN[10]);
    expect(gasAtN[1000]).to.equal(gasAtN[100]);
  });

  it("Should confirm the attacker's own cost per flood request stays flat and cheap regardless of prior flood size (the asymmetry that makes this a DoS vector)", async function () {
    this.timeout(60_000);
    const { onboardingTrust, attacker } = await loadFixture(deployFixture);

    for (let i = 0; i < 50; i++) {
      await onboardingTrust.connect(attacker).requestOnboarding(`warm-up-${i}`, attacker.address);
    }
    const gasEarly = await onboardingTrust.connect(attacker).requestOnboarding.estimateGas("probe-early", attacker.address);

    for (let i = 0; i < 200; i++) {
      await onboardingTrust.connect(attacker).requestOnboarding(`fill-${i}`, attacker.address);
    }
    const gasLate = await onboardingTrust.connect(attacker).requestOnboarding.estimateGas("probe-late", attacker.address);

    // requestOnboarding itself is O(1) (append-only), unlike getDeviceStatus's O(n) read -- the
    // attacker's own per-call cost must stay essentially flat even as the backlog they've built
    // grows into the hundreds.
    const delta = gasLate > gasEarly ? gasLate - gasEarly : gasEarly - gasLate;
    expect(delta).to.be.lessThan(500n);
  });
});
