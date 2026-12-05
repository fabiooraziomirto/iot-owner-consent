import { loadFixture } from "@nomicfoundation/hardhat-toolbox/network-helpers";
import { expect } from "chai";
import { ethers } from "hardhat";

describe("FederationConsent", function () {
  async function deployContractFixture() {
    const [domainAdmin, board, externalDomain, unauthorized, otherBoard, otherExternalDomain] =
      await ethers.getSigners();
    const Contract = await ethers.getContractFactory("FederationConsent");
    const contract = await Contract.deploy(domainAdmin.address);
    return { contract, domainAdmin, board, externalDomain, unauthorized, otherBoard, otherExternalDomain };
  }

  describe("deploy", function () {
    it("Should set the domainAdmin", async function () {
      const { contract, domainAdmin } = await loadFixture(deployContractFixture);
      expect(await contract.domainAdmin()).to.equal(domainAdmin.address);
    });

    it("Should revert if domainAdmin is address(0)", async function () {
      const Contract = await ethers.getContractFactory("FederationConsent");
      await expect(Contract.deploy(ethers.ZeroAddress)).to.be.revertedWith(
        "Invalid domain admin address"
      );
    });
  });

  describe("declareDomainRelation", function () {
    it("Should declare a relation and emit event", async function () {
      const { contract, domainAdmin, externalDomain } = await loadFixture(deployContractFixture);

      await expect(
        contract.connect(domainAdmin).declareDomainRelation(externalDomain.address, true, false)
      )
        .to.emit(contract, "DomainRelationDeclared")
        .withArgs(externalDomain.address, true, false, 1);

      const rel = await contract.getDomainRelation(externalDomain.address);
      expect(rel.isProvider).to.be.true;
      expect(rel.isConsumer).to.be.false;
      expect(rel.active).to.be.true;
      expect(await contract.declaredExternalDomains(0)).to.equal(externalDomain.address);
    });

    it("Should revert if called by non-admin", async function () {
      const { contract, unauthorized, externalDomain } = await loadFixture(deployContractFixture);
      await expect(
        contract.connect(unauthorized).declareDomainRelation(externalDomain.address, true, false)
      ).to.be.revertedWith("Not the domain admin");
    });

    it("Should revert if externalDomainId is address(0)", async function () {
      const { contract, domainAdmin } = await loadFixture(deployContractFixture);
      await expect(
        contract.connect(domainAdmin).declareDomainRelation(ethers.ZeroAddress, true, false)
      ).to.be.revertedWith("Invalid external domain");
    });

    it("Should revert if isProvider and isConsumer are both false", async function () {
      const { contract, domainAdmin, externalDomain } = await loadFixture(deployContractFixture);
      await expect(
        contract.connect(domainAdmin).declareDomainRelation(externalDomain.address, false, false)
      ).to.be.revertedWith("Must be provider, consumer, or both");
    });

    it("Should keep relations per-pair without interference between different external domains", async function () {
      const { contract, domainAdmin, externalDomain, otherExternalDomain } = await loadFixture(
        deployContractFixture
      );

      await contract.connect(domainAdmin).declareDomainRelation(externalDomain.address, true, false);
      await contract
        .connect(domainAdmin)
        .declareDomainRelation(otherExternalDomain.address, true, true);

      const relA = await contract.getDomainRelation(externalDomain.address);
      const relB = await contract.getDomainRelation(otherExternalDomain.address);
      expect(relA.isProvider).to.be.true;
      expect(relA.isConsumer).to.be.false;
      expect(relB.isProvider).to.be.true;
      expect(relB.isConsumer).to.be.true;
    });

    it("Should be idempotent: re-declaring overwrites the previous values without duplicating enumeration", async function () {
      const { contract, domainAdmin, externalDomain } = await loadFixture(deployContractFixture);

      await contract.connect(domainAdmin).declareDomainRelation(externalDomain.address, true, false);
      await contract.connect(domainAdmin).declareDomainRelation(externalDomain.address, false, true);

      const rel = await contract.getDomainRelation(externalDomain.address);
      expect(rel.isProvider).to.be.false;
      expect(rel.isConsumer).to.be.true;

      await expect(contract.declaredExternalDomains(1)).to.be.reverted;
    });
  });

  describe("revokeDomainRelation", function () {
    it("Should revoke and emit event, preserving historical flags", async function () {
      const { contract, domainAdmin, externalDomain } = await loadFixture(deployContractFixture);
      await contract.connect(domainAdmin).declareDomainRelation(externalDomain.address, true, false);

      await expect(contract.connect(domainAdmin).revokeDomainRelation(externalDomain.address))
        .to.emit(contract, "DomainRelationRevoked")
        .withArgs(externalDomain.address, 2);

      const rel = await contract.getDomainRelation(externalDomain.address);
      expect(rel.active).to.be.false;
      expect(rel.isProvider).to.be.true;
    });

    it("Should revert if called by non-admin", async function () {
      const { contract, domainAdmin, unauthorized, externalDomain } = await loadFixture(
        deployContractFixture
      );
      await contract.connect(domainAdmin).declareDomainRelation(externalDomain.address, true, false);

      await expect(
        contract.connect(unauthorized).revokeDomainRelation(externalDomain.address)
      ).to.be.revertedWith("Not the domain admin");
    });

    it("Should revert if relation was never declared", async function () {
      const { contract, domainAdmin, externalDomain } = await loadFixture(deployContractFixture);
      await expect(
        contract.connect(domainAdmin).revokeDomainRelation(externalDomain.address)
      ).to.be.revertedWith("Relation never declared");
    });

    it("Should revert on double revoke", async function () {
      const { contract, domainAdmin, externalDomain } = await loadFixture(deployContractFixture);
      await contract.connect(domainAdmin).declareDomainRelation(externalDomain.address, true, false);
      await contract.connect(domainAdmin).revokeDomainRelation(externalDomain.address);

      await expect(
        contract.connect(domainAdmin).revokeDomainRelation(externalDomain.address)
      ).to.be.revertedWith("Relation already revoked");
    });
  });

  describe("declareBoardConsent", function () {
    it("Should declare a consent and emit event", async function () {
      const { contract, board, externalDomain } = await loadFixture(deployContractFixture);

      await expect(
        contract
          .connect(board)
          .declareBoardConsent(externalDomain.address, "fleet-a", ["device-a-"])
      )
        .to.emit(contract, "BoardConsentDeclared")
        .withArgs(board.address, externalDomain.address, "fleet-a", 1);

      const consent = await contract.boardConsents(board.address, externalDomain.address, "fleet-a");
      expect(consent.stackId).to.equal("fleet-a");
      expect(consent.active).to.be.true;
      expect(await contract.boardStackIds(board.address, externalDomain.address, 0)).to.equal(
        "fleet-a"
      );
    });

    it("Should revert if stackId is empty", async function () {
      const { contract, board, externalDomain } = await loadFixture(deployContractFixture);
      await expect(
        contract.connect(board).declareBoardConsent(externalDomain.address, "", ["device-a-"])
      ).to.be.revertedWith("Empty stackId");
    });

    it("Should revert if prefix list is empty", async function () {
      const { contract, board, externalDomain } = await loadFixture(deployContractFixture);
      await expect(
        contract.connect(board).declareBoardConsent(externalDomain.address, "fleet-a", [])
      ).to.be.revertedWith("Empty prefix list");
    });

    it("Should revert if externalDomainId is address(0)", async function () {
      const { contract, board } = await loadFixture(deployContractFixture);
      await expect(
        contract.connect(board).declareBoardConsent(ethers.ZeroAddress, "fleet-a", ["device-a-"])
      ).to.be.revertedWith("Invalid external domain");
    });

    it("Should isolate consents declared by different boards for the same stackId", async function () {
      const { contract, board, otherBoard, externalDomain } = await loadFixture(deployContractFixture);

      await contract
        .connect(board)
        .declareBoardConsent(externalDomain.address, "fleet-a", ["device-a-"]);
      await contract
        .connect(otherBoard)
        .declareBoardConsent(externalDomain.address, "fleet-a", ["device-b-"]);

      const [matchedA] = await contract.matchBoardConsent(
        board.address,
        externalDomain.address,
        "device-a-001"
      );
      const [matchedB] = await contract.matchBoardConsent(
        otherBoard.address,
        externalDomain.address,
        "device-b-001"
      );
      const [crossMatch] = await contract.matchBoardConsent(
        board.address,
        externalDomain.address,
        "device-b-001"
      );
      expect(matchedA).to.be.true;
      expect(matchedB).to.be.true;
      expect(crossMatch).to.be.false;
    });

    it("Should scope the same board/stackId consent per external domain", async function () {
      const { contract, board, externalDomain, otherExternalDomain } = await loadFixture(
        deployContractFixture
      );

      await contract
        .connect(board)
        .declareBoardConsent(externalDomain.address, "fleet-a", ["device-a-"]);

      const consentOther = await contract.boardConsents(
        board.address,
        otherExternalDomain.address,
        "fleet-a"
      );
      expect(consentOther.active).to.be.false;
      expect(consentOther.stackId).to.equal("");
    });
  });

  describe("revokeBoardConsent", function () {
    it("Should revoke and emit event", async function () {
      const { contract, board, externalDomain } = await loadFixture(deployContractFixture);
      await contract
        .connect(board)
        .declareBoardConsent(externalDomain.address, "fleet-a", ["device-a-"]);

      await expect(contract.connect(board).revokeBoardConsent(externalDomain.address, "fleet-a"))
        .to.emit(contract, "BoardConsentRevoked")
        .withArgs(board.address, externalDomain.address, "fleet-a", 2);

      const consent = await contract.boardConsents(board.address, externalDomain.address, "fleet-a");
      expect(consent.active).to.be.false;
    });

    it("Should revert if consent was never declared", async function () {
      const { contract, board, externalDomain } = await loadFixture(deployContractFixture);
      await expect(
        contract.connect(board).revokeBoardConsent(externalDomain.address, "fleet-a")
      ).to.be.revertedWith("Consent never declared");
    });

    it("Should revert on double revoke", async function () {
      const { contract, board, externalDomain } = await loadFixture(deployContractFixture);
      await contract
        .connect(board)
        .declareBoardConsent(externalDomain.address, "fleet-a", ["device-a-"]);
      await contract.connect(board).revokeBoardConsent(externalDomain.address, "fleet-a");

      await expect(
        contract.connect(board).revokeBoardConsent(externalDomain.address, "fleet-a")
      ).to.be.revertedWith("Consent already revoked");
    });

    it("Should not allow a different board to revoke someone else's consent", async function () {
      const { contract, board, otherBoard, externalDomain } = await loadFixture(deployContractFixture);
      await contract
        .connect(board)
        .declareBoardConsent(externalDomain.address, "fleet-a", ["device-a-"]);

      // otherBoard has never declared this stackId itself, so from its own key it looks
      // "never declared" -- there is no cross-board revocation by design.
      await expect(
        contract.connect(otherBoard).revokeBoardConsent(externalDomain.address, "fleet-a")
      ).to.be.revertedWith("Consent never declared");

      const consent = await contract.boardConsents(board.address, externalDomain.address, "fleet-a");
      expect(consent.active).to.be.true;
    });
  });

  describe("matchBoardConsent", function () {
    it("Should match a deviceId against a declared active prefix", async function () {
      const { contract, board, externalDomain } = await loadFixture(deployContractFixture);
      await contract
        .connect(board)
        .declareBoardConsent(externalDomain.address, "fleet-a", ["device-a-"]);

      const [matched, stackId] = await contract.matchBoardConsent(
        board.address,
        externalDomain.address,
        "device-a-001"
      );
      expect(matched).to.be.true;
      expect(stackId).to.equal("fleet-a");
    });

    it("Should not match a deviceId with no matching prefix", async function () {
      const { contract, board, externalDomain } = await loadFixture(deployContractFixture);
      await contract
        .connect(board)
        .declareBoardConsent(externalDomain.address, "fleet-a", ["device-a-"]);

      const [matched] = await contract.matchBoardConsent(
        board.address,
        externalDomain.address,
        "device-b-001"
      );
      expect(matched).to.be.false;
    });

    it("Should not match after the consent has been revoked", async function () {
      const { contract, board, externalDomain } = await loadFixture(deployContractFixture);
      await contract
        .connect(board)
        .declareBoardConsent(externalDomain.address, "fleet-a", ["device-a-"]);
      await contract.connect(board).revokeBoardConsent(externalDomain.address, "fleet-a");

      const [matched] = await contract.matchBoardConsent(
        board.address,
        externalDomain.address,
        "device-a-001"
      );
      expect(matched).to.be.false;
    });

    it("Should return false without reverting if the board never declared anything", async function () {
      const { contract, board, externalDomain } = await loadFixture(deployContractFixture);
      const [matched, stackId] = await contract.matchBoardConsent(
        board.address,
        externalDomain.address,
        "device-a-001"
      );
      expect(matched).to.be.false;
      expect(stackId).to.equal("");
    });
  });
});
