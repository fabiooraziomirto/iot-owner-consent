// Scalability micro-benchmark for the paper's N-domain quadratic-scalability discussion
// (Sec. VII / Table tab:limits). Not a statistical campaign like evaluation/m*: a single
// deterministic Hardhat run, reported as such. Measures, on one domain's FederationConsent
// contract, the per-call gas cost of declareDomainRelation and declareBoardConsent as the
// number of previously-declared peer domains / stacks N grows from 1 to 100, to check whether
// per-operation cost is O(1) in N (per-domain mapping lookup) even though the number of stored
// records, and hence aggregate cross-domain storage over a fully-federated N-domain topology,
// grows as O(N) per domain / O(N^2) system-wide.
import { ethers } from "hardhat";
import * as fs from "fs";

async function main() {
  const [domainAdmin, board] = await ethers.getSigners();
  const Contract = await ethers.getContractFactory("FederationConsent");
  const contract = await Contract.deploy(domainAdmin.address);
  await contract.waitForDeployment();

  const N = 100;
  const rows: { n: number; declareDomainRelationGas: string; declareBoardConsentGas: string }[] = [];

  for (let i = 1; i <= N; i++) {
    const externalDomain = ethers.Wallet.createRandom();
    const txA = await contract
      .connect(domainAdmin)
      .declareDomainRelation(externalDomain.address, true, true);
    const receiptA = await txA.wait();

    const stackId = `stack-${String(i).padStart(4, "0")}`;
    const prefix = `dev-${String(i).padStart(4, "0")}-`;
    const txB = await contract
      .connect(board)
      .declareBoardConsent(externalDomain.address, stackId, [prefix]);
    const receiptB = await txB.wait();

    rows.push({
      n: i,
      declareDomainRelationGas: receiptA!.gasUsed.toString(),
      declareBoardConsentGas: receiptB!.gasUsed.toString(),
    });
  }

  const header = "n,declareDomainRelationGas,declareBoardConsentGas";
  const csv = [header, ...rows.map((r) => `${r.n},${r.declareDomainRelationGas},${r.declareBoardConsentGas}`)].join("\n");
  fs.writeFileSync("scalability-benchmark-results.csv", csv);

  const first = rows[0];
  const last = rows[rows.length - 1];
  console.log(`N=1: declareDomainRelation=${first.declareDomainRelationGas} gas, declareBoardConsent=${first.declareBoardConsentGas} gas`);
  console.log(`N=${N}: declareDomainRelation=${last.declareDomainRelationGas} gas, declareBoardConsent=${last.declareBoardConsentGas} gas`);
  console.log("Full per-N series written to scalability-benchmark-results.csv");
}

main().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
