import { ethers } from "hardhat";
import * as fs from "fs";
import * as path from "path";
import { signBoardAuth, type BoardAuthBinding, type CrossDomainMessageLike } from "../test/helpers/boardAuth";

/**
 * Generic single-shot CLI to exercise FederationConsent from the command line / shell scripts,
 * for the M15 cross-domain end-to-end test (deploy/test-federation-e2e.sh) and manual
 * experimentation. Every parameter is read from the environment because `hardhat run` does not
 * forward extra positional argv cleanly. One process = one action, then it exits (unlike
 * simulate-admin.ts/simulate-owner.ts, which stay alive listening for events).
 *
 * Required: ACTION, FEDERATION_DEPLOYMENT (path to a federation-consent-*.json produced by
 * scripts/deploy.ts). SIGNER_INDEX selects which Hardhat account signs the tx (default: 2, the
 * domainAdmin account convention already used by deploy.ts); use a different index to act as a
 * board (e.g. 3).
 */

function requireEnv(name: string): string {
    const v = process.env[name];
    if (!v) {
        throw new Error(`Missing required env var: ${name}`);
    }
    return v;
}

async function main() {
    const action = requireEnv("ACTION");
    const deploymentPath = requireEnv("FEDERATION_DEPLOYMENT");

    const deployData = JSON.parse(fs.readFileSync(path.resolve(deploymentPath), "utf8"));
    const contractAddress = deployData.address;

    const signers = await ethers.getSigners();
    const signerIndex = process.env.SIGNER_INDEX ? parseInt(process.env.SIGNER_INDEX, 10) : 2;
    const signer = signers[signerIndex];

    const contract = await ethers.getContractAt("FederationConsent", contractAddress, signer);

    switch (action) {
        case "show-domain-admin": {
            console.log(await contract.domainAdmin());
            break;
        }
        case "show-signer-address": {
            console.log(signer.address);
            break;
        }
        case "register-trusted-signer": {
            const remoteDomain = requireEnv("EXTERNAL_DOMAIN");
            const trustedSigner = requireEnv("TRUSTED_SIGNER_ADDRESS");
            const tx = await contract.registerTrustedRemoteSigner(remoteDomain, trustedSigner);
            await tx.wait();
            console.log(`registerTrustedRemoteSigner(${remoteDomain}, ${trustedSigner}) OK`);
            break;
        }
        case "declare-domain-relation": {
            const remoteDomain = requireEnv("EXTERNAL_DOMAIN");
            const isProvider = process.env.IS_PROVIDER === "true";
            const isConsumer = process.env.IS_CONSUMER === "true";
            const tx = await contract.declareDomainRelation(remoteDomain, isProvider, isConsumer);
            await tx.wait();
            console.log(`declareDomainRelation(${remoteDomain}, ${isProvider}, ${isConsumer}) OK`);
            break;
        }
        case "revoke-domain-relation": {
            const remoteDomain = requireEnv("EXTERNAL_DOMAIN");
            const tx = await contract.revokeDomainRelation(remoteDomain);
            await tx.wait();
            console.log(`revokeDomainRelation(${remoteDomain}) OK`);
            break;
        }
        case "declare-board-consent": {
            const remoteDomain = requireEnv("EXTERNAL_DOMAIN");
            const stackId = requireEnv("STACK_ID");
            const prefixes = requireEnv("DEVICE_ID_PREFIXES").split(",");
            const tx = await contract.declareBoardConsent(remoteDomain, stackId, prefixes);
            await tx.wait();
            console.log(`declareBoardConsent(${remoteDomain}, ${stackId}, [${prefixes}]) as ${signer.address} OK`);
            break;
        }
        case "revoke-board-consent": {
            const remoteDomain = requireEnv("EXTERNAL_DOMAIN");
            const stackId = requireEnv("STACK_ID");
            const tx = await contract.revokeBoardConsent(remoteDomain, stackId);
            await tx.wait();
            console.log(`revokeBoardConsent(${remoteDomain}, ${stackId}) as ${signer.address} OK`);
            break;
        }
        case "match-cross-domain": {
            const remoteDomain = requireEnv("EXTERNAL_DOMAIN");
            const board = requireEnv("BOARD");
            const deviceId = requireEnv("DEVICE_ID");
            const result = await contract.matchCrossDomainConsent(remoteDomain, board, deviceId);
            console.log(JSON.stringify({
                matched: result.matched,
                stackId: result.stackId,
                domainLevelOk: result.domainLevelOk,
                boardLevelOk: result.boardLevelOk,
            }));
            break;
        }
        case "set-board-authorization": {
            // Post-remediation (obiezione 2, M38 prerequisite): the board publishes its own
            // cross-domain authorization on ITS OWN (source, = this CLI's connected) instance,
            // binding it explicitly to a specific destination instance/chain. DEST_CHAIN_ID and
            // DEST_FEDERATION_ADDRESS must be supplied by the caller (this CLI only ever connects
            // to one RPC at a time, so it cannot read the destination's own chain id/address
            // itself) -- see chain/test/helpers/boardAuth.ts's signBoardAuth for the digest.
            const remoteDomain = requireEnv("EXTERNAL_DOMAIN"); // destinationDomainId
            const stackId = requireEnv("STACK_ID");
            const destChainId = BigInt(requireEnv("DEST_CHAIN_ID"));
            const destFederationAddress = requireEnv("DEST_FEDERATION_ADDRESS");

            const prefixes = await contract.getBoardConsentPrefixes(signer.address, remoteDomain, stackId);
            const network = await ethers.provider.getNetwork();
            const binding: BoardAuthBinding = {
                sourceChainId: network.chainId,
                sourceVerifyingContract: contractAddress,
                destinationChainId: destChainId,
                destinationVerifyingContract: destFederationAddress,
            };
            const nonce = process.env.BOARD_AUTH_NONCE
                ? BigInt(process.env.BOARD_AUTH_NONCE)
                : ethers.toBigInt(ethers.randomBytes(16));
            // Same lesson as plugin.py/craft_submit.py: a caller relaying this to a REAL separate
            // destination chain must anchor validUntil to THAT chain's own clock, never this
            // one's -- BOARD_AUTH_VALID_UNTIL should be supplied explicitly in that case. The
            // default here (this chain's own latest timestamp) is only correct when source and
            // destination happen to share a clock (e.g. same ephemeral network in a unit test).
            const validUntil = process.env.BOARD_AUTH_VALID_UNTIL
                ? BigInt(process.env.BOARD_AUTH_VALID_UNTIL)
                : BigInt((await ethers.provider.getBlock("latest"))!.timestamp + 3600);

            const msg: CrossDomainMessageLike = {
                msgType: 2, // BoardConsentDeclared
                sourceDomainId: await contract.domainAdmin(),
                destinationDomainId: remoteDomain,
                board: signer.address,
                stackId,
                deviceId: "",
                deviceIdPrefixes: prefixes as unknown as string[],
                isProvider: false,
                isConsumer: false,
                sequence: 0, // unused by signBoardAuth's digest
            };
            const boardAuth = await signBoardAuth(signer, msg, nonce, validUntil, binding);
            const tx = await contract.setBoardAuthorization(remoteDomain, stackId, boardAuth);
            await tx.wait();
            console.log(`setBoardAuthorization(${remoteDomain}, ${stackId}) as ${signer.address} OK nonce=${nonce} validUntil=${validUntil}`);
            break;
        }
        case "show-board-authorization": {
            const remoteDomain = requireEnv("EXTERNAL_DOMAIN");
            const stackId = requireEnv("STACK_ID");
            const board = requireEnv("BOARD");
            const result = await contract.getBoardAuthorization(board, remoteDomain, stackId);
            console.log(JSON.stringify({
                exists: result.exists,
                v: Number(result.v), r: result.r, s: result.s,
                nonce: result.content.nonce.toString(),
                validUntil: result.content.validUntil.toString(),
                sourceChainId: result.content.sourceChainId.toString(),
                sourceVerifyingContract: result.content.sourceVerifyingContract,
                destinationChainId: result.content.destinationChainId.toString(),
                destinationVerifyingContract: result.content.destinationVerifyingContract,
            }));
            break;
        }
        case "declare-device-identity": {
            const deviceId = requireEnv("DEVICE_ID");
            const tx = await contract.declareDeviceIdentity(deviceId);
            await tx.wait();
            console.log(`declareDeviceIdentity(${deviceId}) as ${signer.address} OK`);
            break;
        }
        case "revoke-device-identity": {
            const deviceId = requireEnv("DEVICE_ID");
            const tx = await contract.revokeDeviceIdentity(deviceId);
            await tx.wait();
            console.log(`revokeDeviceIdentity(${deviceId}) as ${signer.address} OK`);
            break;
        }
        case "activate-policy": {
            const policyHash = requireEnv("POLICY_HASH");
            const policyVersion = requireEnv("POLICY_VERSION");
            const tx = await contract.activatePolicy(policyHash, policyVersion);
            await tx.wait();
            console.log(`activatePolicy(${policyHash}, ${policyVersion}) OK`);
            break;
        }
        case "show-last-applied-sequence": {
            // M16 fix: read-only view onto lastAppliedSequence, used by
            // deploy/test-federation-e2e.sh to verify the relayer's sequence reconciliation
            // (chain_relayer.py _load_sequence) actually keeps ordering monotone across a
            // simulated relayer restart, without needing new on-chain logic -- the contract
            // already exposes this mapping as a public getter, this just calls it from the CLI.
            const remoteDomain = requireEnv("EXTERNAL_DOMAIN");
            console.log((await contract.lastAppliedSequence(remoteDomain)).toString());
            break;
        }
        default:
            throw new Error(`Unknown ACTION: ${action}`);
    }
}

main().catch((error) => {
    console.error(error);
    process.exitCode = 1;
});
