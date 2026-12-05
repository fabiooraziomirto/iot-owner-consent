import { loadFixture } from "@nomicfoundation/hardhat-toolbox/network-helpers";
import { expect } from "chai";
import { ethers } from "hardhat";

// FIX 4 (DoS mitigation, chain/contracts/FederationConsent.sol): matchBoardConsent used to scan
// boardStackIds[board][externalDomainId] and, within each active stack, its declared prefixes --
// gas grew linearly with the board's own declaration history (same vector as
// FederationConsentDos.test.ts's matchCrossDomainConsent suite, but for the LOCAL, non-mirrored
// consent used directly by LeasingRegistry._authorizeGatewayChecks since FIX 2 -- every federated
// lease create/renew/release now calls this on every single request). This suite covers the O(1)
// prefix index (declareBoardConsent/revokeBoardConsent maintain it) that replaced the scan: gas
// cost with declaration history, and two disclosed semantic changes found in review that the
// first version of this fix got wrong or left undeclared:
//
// - A correctness bug in the first draft: a reference-counted index (allowing two stacks to share
//   an identical literal prefix, "for parity with the old scan") could end up reporting a REVOKED
//   stack's id as the returned stackId once the stack that happened to be the index's last writer
//   was revoked, even while `matched` correctly stayed true because another stack still owned it.
//   Fixed by enforcing exclusive prefix ownership instead: declaring a prefix another active stack
//   of the same (board, externalDomainId) already owns now reverts, so `stackId` can never be
//   stale. This is a disclosed, deliberate restriction the old linear scan never enforced.
// - An empty-string literal prefix used to match every deviceId under the old `_hasPrefix`-based
//   scan (an empty prefix is trivially a prefix of anything) -- an undeclared "wildcard consent"
//   footgun. The naive length-1..N candidate loop the fix first used would have instead silently
//   stopped matching an empty-string declaration, a second undisclosed behavior change. Both are
//   closed by rejecting an empty literal prefix outright at declare/mirror time.
describe("FederationConsent matchBoardConsent prefix index (FIX 4)", function () {
  async function deployFixture() {
    const [domainAdmin, board, externalDomain, otherBoard] = await ethers.getSigners();
    const Contract = await ethers.getContractFactory("FederationConsent");
    const contract = await Contract.deploy(domainAdmin.address);
    return { contract, domainAdmin, board, externalDomain, otherBoard };
  }

  it("Should keep matchBoardConsent's gas cost constant regardless of how many stacks/prefixes the board has declared", async function () {
    this.timeout(60_000);
    const { contract, board, externalDomain } = await loadFixture(deployFixture);

    const sizes = [1, 50, 200];
    const gasAtN: Record<number, bigint> = {};
    let already = 0;

    for (const n of sizes) {
      for (let i = already; i < n; i++) {
        const idx = i.toString().padStart(4, "0");
        await contract.connect(board).declareBoardConsent(externalDomain.address, `stack-${idx}`, [`device-${idx}-`]);
      }
      already = n;

      // Worst case under the old scan: match the LAST declared prefix.
      const lastIdx = (n - 1).toString().padStart(4, "0");
      const gas = await contract.matchBoardConsent.estimateGas(board.address, externalDomain.address, `device-${lastIdx}-01`);
      gasAtN[n] = gas;
    }

    expect(gasAtN[50]).to.equal(gasAtN[1]);
    expect(gasAtN[200]).to.equal(gasAtN[50]);
  });

  it("Should stop matching a prefix after the stack that declared it is re-declared with a different prefix", async function () {
    const { contract, board, externalDomain } = await loadFixture(deployFixture);

    await contract.connect(board).declareBoardConsent(externalDomain.address, "stack-a", ["device-old-"]);
    expect((await contract.matchBoardConsent(board.address, externalDomain.address, "device-old-01"))[0]).to.equal(true);

    // Re-declare in place with a completely different prefix.
    await contract.connect(board).declareBoardConsent(externalDomain.address, "stack-a", ["device-new-"]);

    expect((await contract.matchBoardConsent(board.address, externalDomain.address, "device-old-01"))[0]).to.equal(false);
    expect((await contract.matchBoardConsent(board.address, externalDomain.address, "device-new-01"))[0]).to.equal(true);
  });

  it("Should let a stack re-declare the same prefix it already owns without reverting", async function () {
    const { contract, board, externalDomain } = await loadFixture(deployFixture);

    await contract.connect(board).declareBoardConsent(externalDomain.address, "stack-a", ["device-x-"]);
    await expect(
      contract.connect(board).declareBoardConsent(externalDomain.address, "stack-a", ["device-x-", "device-y-"])
    ).to.not.be.reverted;

    expect((await contract.matchBoardConsent(board.address, externalDomain.address, "device-x-01"))[0]).to.equal(true);
    expect((await contract.matchBoardConsent(board.address, externalDomain.address, "device-y-01"))[0]).to.equal(true);
  });

  it("Should revert if a second active stack tries to declare a literal prefix already owned by another active stack of the same board/domain (exclusive ownership, closes the stale-stackId bug)", async function () {
    const { contract, board, externalDomain } = await loadFixture(deployFixture);

    await contract.connect(board).declareBoardConsent(externalDomain.address, "stack-a", ["device-shared-"]);

    await expect(
      contract.connect(board).declareBoardConsent(externalDomain.address, "stack-b", ["device-shared-"])
    ).to.be.revertedWith("Prefix already active under another stack");
  });

  it("Should let a different stack claim a prefix once the previous owner revokes it", async function () {
    const { contract, board, externalDomain } = await loadFixture(deployFixture);

    await contract.connect(board).declareBoardConsent(externalDomain.address, "stack-a", ["device-shared-"]);
    await contract.connect(board).revokeBoardConsent(externalDomain.address, "stack-a");

    await expect(
      contract.connect(board).declareBoardConsent(externalDomain.address, "stack-b", ["device-shared-"])
    ).to.not.be.reverted;

    const [matched, stackId] = await contract.matchBoardConsent(board.address, externalDomain.address, "device-shared-01");
    expect(matched).to.equal(true);
    expect(stackId).to.equal("stack-b");
  });

  it("Should revert on declareBoardConsent with an empty-string literal prefix instead of silently matching every deviceId", async function () {
    const { contract, board, externalDomain } = await loadFixture(deployFixture);

    await expect(
      contract.connect(board).declareBoardConsent(externalDomain.address, "stack-a", [""])
    ).to.be.revertedWith("Empty prefix not allowed");

    await expect(
      contract.connect(board).declareBoardConsent(externalDomain.address, "stack-a", ["device-x-", ""])
    ).to.be.revertedWith("Empty prefix not allowed");
  });

  it("Should not affect an unrelated board's matchBoardConsent cost (self-DoS scope)", async function () {
    this.timeout(60_000);
    const { contract, board, otherBoard, externalDomain } = await loadFixture(deployFixture);

    await contract.connect(otherBoard).declareBoardConsent(externalDomain.address, "victim-stack", ["victim-device-"]);
    const gasBefore = await contract.matchBoardConsent.estimateGas(otherBoard.address, externalDomain.address, "victim-device-01");

    for (let i = 0; i < 200; i++) {
      const idx = i.toString().padStart(4, "0");
      await contract.connect(board).declareBoardConsent(externalDomain.address, `attacker-${idx}`, [`attacker-device-${idx}-`]);
    }

    const gasAfter = await contract.matchBoardConsent.estimateGas(otherBoard.address, externalDomain.address, "victim-device-01");
    expect(gasAfter).to.equal(gasBefore);
  });
});
