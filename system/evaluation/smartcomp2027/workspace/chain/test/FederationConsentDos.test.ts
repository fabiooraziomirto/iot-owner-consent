import { loadFixture } from "@nomicfoundation/hardhat-toolbox/network-helpers";
import { expect } from "chai";
import { ethers } from "hardhat";
import type { HardhatEthersSigner } from "@nomicfoundation/hardhat-ethers/signers";
import { submitBoardConsentMessage } from "./helpers/boardAuth";

// M24 vector 1 (FIXED by FIX 4, chain/contracts/FederationConsent.sol): matchCrossDomainConsent
// used to loop over remoteBoardStackIds[remoteDomainId][board] -- populated only via mirrored
// BoardConsentDeclared messages (submitCrossDomainMessage), never capped. A board that got many
// distinct stackIds mirrored for it (either because it really declares many locally on its home
// domain, all faithfully relayed by an honest relayer, or because the source domainAdmin attests
// many) made every future matchCrossDomainConsent call involving that specific board more
// expensive -- "self-DoS scope": the growth and its cost were indexed by (remoteDomainId, board),
// so an unrelated second board's match cost had to stay flat regardless. FIX 4 replaced the scan
// with an O(1) index keyed by each of deviceId's own candidate prefix lengths -- cost now depends
// only on the (fixed, caller-controlled) deviceId string length, never on how many stackIds/
// prefixes have ever been declared. This suite now demonstrates gas stays constant with the
// attacker's own declared stackId count too, inverting the assertion that used to demonstrate
// linear growth. Gas is measured on the state-changing caller of matchCrossDomainConsent
// (approveViaFederation on OnboardingTrust), since matchCrossDomainConsent itself is a free `view`
// off-chain but its cost is paid on-chain the moment something calls it inside a transaction.
//
// Fixed-width stackId/prefix naming (`attacker-0007` etc., zero-padded) is used throughout so the
// deviceId string being matched has the SAME length regardless of how many stackIds have already
// been declared -- otherwise a longer decimal index at larger n would itself cost a few extra
// gas (FIX 4's cost is proportional to deviceId length), confounding the comparison with an
// unrelated effect.

enum MsgType {
  DomainRelationDeclared = 0,
  DomainRelationRevoked = 1,
  BoardConsentDeclared = 2,
  BoardConsentRevoked = 3,
}

const EIP712_TYPES = {
  CrossDomainMessage: [
    { name: "msgType", type: "uint8" },
    { name: "sourceDomainId", type: "address" },
    { name: "destinationDomainId", type: "address" },
    { name: "board", type: "address" },
    { name: "stackId", type: "string" },
    { name: "deviceId", type: "string" },
    { name: "deviceIdPrefixesHash", type: "bytes32" },
    { name: "isProvider", type: "bool" },
    { name: "isConsumer", type: "bool" },
    { name: "sequence", type: "uint256" },
  ],
};

function hashPrefixes(prefixes: string[]): string {
  const leafHashes = prefixes.map((p) => ethers.keccak256(ethers.toUtf8Bytes(p)));
  return ethers.keccak256(ethers.concat(leafHashes));
}

async function signMessage(
  signer: HardhatEthersSigner,
  verifyingContract: string,
  msg: {
    msgType: MsgType;
    sourceDomainId: string;
    destinationDomainId: string;
    board: string;
    stackId: string;
    deviceId: string;
    deviceIdPrefixes: string[];
    isProvider: boolean;
    isConsumer: boolean;
    sequence: number | bigint;
  }
) {
  const network = await ethers.provider.getNetwork();
  const domain = {
    name: "FederationConsent",
    version: "1",
    chainId: network.chainId,
    verifyingContract,
  };
  const value = {
    msgType: msg.msgType,
    sourceDomainId: msg.sourceDomainId,
    destinationDomainId: msg.destinationDomainId,
    board: msg.board,
    stackId: msg.stackId,
    deviceId: msg.deviceId,
    deviceIdPrefixesHash: hashPrefixes(msg.deviceIdPrefixes),
    isProvider: msg.isProvider,
    isConsumer: msg.isConsumer,
    sequence: msg.sequence,
  };
  const signature = await signer.signTypedData(domain, EIP712_TYPES, value);
  const sig = ethers.Signature.from(signature);
  return { v: sig.v, r: sig.r, s: sig.s };
}

describe("FederationConsent DoS: unbounded declareBoardConsent stackId growth (M24 vector 1)", function () {
  async function deployFixture() {
    const [admin, hostAdmin, remoteDomainAdmin, attackerBoard, victimBoard] = await ethers.getSigners();

    const FederationConsent = await ethers.getContractFactory("FederationConsent");
    const federationConsent = await FederationConsent.deploy(hostAdmin.address);
    const federationAddress = await federationConsent.getAddress();

    const OnboardingTrust = await ethers.getContractFactory("OnboardingTrust");
    const onboardingTrust = await OnboardingTrust.deploy(federationAddress);

    await federationConsent.connect(hostAdmin).registerTrustedRemoteSigner(remoteDomainAdmin.address, remoteDomainAdmin.address);
    await federationConsent.connect(hostAdmin).declareDomainRelation(remoteDomainAdmin.address, true, false);

    return { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, attackerBoard, victimBoard };
  }

  let sequenceCounter = 1;

  async function mirrorNStackIds(
    federationConsent: any,
    federationAddress: string,
    hostAdmin: HardhatEthersSigner,
    remoteDomainAdmin: HardhatEthersSigner,
    board: HardhatEthersSigner,
    n: number,
    prefix: string,
    startIndex = 0
  ) {
    for (let i = 0; i < n; i++) {
      const idx = (startIndex + i).toString().padStart(4, "0"); // fixed width regardless of n
      const message = {
        msgType: MsgType.BoardConsentDeclared,
        sourceDomainId: remoteDomainAdmin.address,
        destinationDomainId: hostAdmin.address,
        board: board.address,
        stackId: `${prefix}-${idx}`,
        deviceId: "",
        deviceIdPrefixes: [`${prefix}-${idx}-device-`],
        isProvider: false,
        isConsumer: false,
        sequence: sequenceCounter++,
      };
      // Post-remediation (Experiment B, full closure): BoardConsentDeclared now requires the
      // board's own signature too -- submitted via submitCrossDomainMessageWithBoardAuth.
      await submitBoardConsentMessage(federationConsent, remoteDomainAdmin, board, message, { nonce: sequenceCounter });
    }
  }

  async function approveGas(onboardingTrust: any, deviceId: string, board: HardhatEthersSigner, remoteDomainAdmin: HardhatEthersSigner, admin: HardhatEthersSigner) {
    await onboardingTrust.connect(admin).requestOnboarding(deviceId, board.address);
    const requestId = (await onboardingTrust.nextRequestId()) - 1n;
    const tx = await onboardingTrust.approveViaFederation(requestId, remoteDomainAdmin.address);
    const receipt = await tx.wait();
    return receipt!.gasUsed;
  }

  it("Should keep matchCrossDomainConsent's on-chain cost constant regardless of the attacker board's declared stackId count (FIX 4: was linear growth)", async function () {
    this.timeout(60_000);
    const { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, attackerBoard } =
      await loadFixture(deployFixture);

    const gasAtN: Record<number, bigint> = {};
    const sizes = [1, 50, 200];
    let already = 0;

    for (const n of sizes) {
      // Mirror up to n stackIds total for the attacker board (incremental, not reset each time),
      // fixed-width indices so every deviceId matched below has the same string length.
      await mirrorNStackIds(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, attackerBoard, n - already, "attacker", already);

      // The device we approve matches the LAST declared prefix -- under the old linear scan this
      // was the worst case (had to scan through all n stackIds before finding a match); under the
      // O(1) index this position no longer matters at all.
      const lastIdx = (n - 1).toString().padStart(4, "0");
      const deviceId = `attacker-${lastIdx}-device-x`;
      const gas = await approveGas(onboardingTrust, deviceId, attackerBoard, remoteDomainAdmin, admin);
      gasAtN[n] = gas;
      already = n;
    }

    // FIX 4: an O(1) index lookup per candidate prefix length costs the same regardless of how
    // many stackIds/prefixes the board has ever had mirrored -- no growth at all. A tiny (<50 gas)
    // tolerance absorbs unrelated noise (e.g. calldata zero-byte cost of a larger requestId), not
    // a growth effect: contrast with the pre-fix numbers, which grew by tens of thousands of gas.
    expect(gasAtN[50]).to.be.closeTo(gasAtN[1], 50n);
    expect(gasAtN[200]).to.be.closeTo(gasAtN[50], 50n);
  });

  it("Should NOT affect an unrelated victim board's matchCrossDomainConsent cost (self-DoS scope)", async function () {
    this.timeout(60_000);
    const { federationConsent, federationAddress, onboardingTrust, admin, hostAdmin, remoteDomainAdmin, attackerBoard, victimBoard } =
      await loadFixture(deployFixture);

    // Victim declares just one stackId, baseline cost measured BEFORE the attacker grows theirs.
    await mirrorNStackIds(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, victimBoard, 1, "victim");
    const victimDeviceId = "victim-0000-device-x";
    await onboardingTrust.connect(admin).requestOnboarding(victimDeviceId, victimBoard.address);
    const victimRequestIdBefore = (await onboardingTrust.nextRequestId()) - 1n;
    const gasBefore = (await (await onboardingTrust.approveViaFederation(victimRequestIdBefore, remoteDomainAdmin.address)).wait())!.gasUsed;

    // Attacker grows their own stackId count massively.
    await mirrorNStackIds(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, attackerBoard, 200, "attacker-scope");

    // Victim's cost for an equivalent second request must be unaffected. Uses a FRESH victim
    // board identity (not victimBoard, which already has 1 stackId from above -- scanning 2
    // stackIds instead of 1 would itself add real cost unrelated to the attacker's growth,
    // confounding the comparison) so the "1 stackId to scan" shape is identical to gasBefore.
    // Prefix "player" is deliberately the same LENGTH as "victim" (FIX 4 note): the O(1) index's
    // cost is proportional to the deviceId string's own length (one extra cold SLOAD per extra
    // character checked), so comparing device ids of different lengths would itself introduce a
    // confound unrelated to the attacker's growth -- same shape, distinct literal.
    const [, , , , , freshVictimBoard] = await ethers.getSigners();
    const victimDeviceId2 = "player-0000-device-x";
    await mirrorNStackIds(federationConsent, federationAddress, hostAdmin, remoteDomainAdmin, freshVictimBoard, 1, "player");
    await onboardingTrust.connect(admin).requestOnboarding(victimDeviceId2, freshVictimBoard.address);
    const victimRequestIdAfter = (await onboardingTrust.nextRequestId()) - 1n;
    const gasAfter = (await (await onboardingTrust.approveViaFederation(victimRequestIdAfter, remoteDomainAdmin.address)).wait())!.gasUsed;

    // Same shape of call (1 stackId to scan in both cases) -> gas should match closely, not grow
    // with the attacker's unrelated 200-entry array.
    const delta = gasAfter > gasBefore ? gasAfter - gasBefore : gasBefore - gasAfter;
    expect(delta).to.be.lessThan(2000n);
  });
});
