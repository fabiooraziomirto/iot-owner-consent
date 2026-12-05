import { ethers } from "hardhat";
import * as fs from "fs";
import * as path from "path";

interface TrustedStack {
    stackId: string;
    description?: string;
    deviceIdPrefixes: string[];
}

interface TrustedDevicesConfig {
    trustedStacks: TrustedStack[];
}

function loadConfig(): TrustedDevicesConfig {
    const configPath = process.env.TRUSTED_DEVICES_CONFIG
        || path.join(__dirname, "..", "config", "trusted-devices.json");

    if (!fs.existsSync(configPath)) {
        console.warn(
            `[auto-approve] No config file found in ${configPath}. ` +
            `Default-deny: no request will be auto-approved.`
        );
        return { trustedStacks: [] };
    }

    try {
        const raw = fs.readFileSync(configPath, "utf8");
        return JSON.parse(raw);
    } catch (err) {
        console.warn(
            `[auto-approve] Error while reading/parsing the config in ${configPath}: ${err}. ` +
            `Treated as default-deny for this cycle.`
        );
        return { trustedStacks: [] };
    }
}

function matchTrustedStack(deviceId: string, config: TrustedDevicesConfig): string | null {
    for (const stack of config.trustedStacks) {
        for (const prefix of stack.deviceIdPrefixes) {
            if (deviceId.startsWith(prefix)) {
                return stack.stackId;
            }
        }
    }
    return null;
}

async function main() {
    console.log("Auto-approve service (default-deny) starting...");
    const [admin, owner] = await ethers.getSigners();

    const deployFile = path.join(__dirname, "..", "deployments", "localhost.json");
    let contract;
    let contractAddress;

    // Same wait pattern already used in simulate-owner.ts / simulate-admin.ts
    while (true) {
        try {
            if (fs.existsSync(deployFile)) {
                const deployData = JSON.parse(fs.readFileSync(deployFile, "utf8"));
                contractAddress = deployData.address;
                contract = await ethers.getContractAt("OnboardingTrust", contractAddress);
                const code = await ethers.provider.getCode(contractAddress);
                if (code !== "0x") break;
            }
        } catch (e) {
            // Ignora, riprova
        }
        await new Promise(r => setTimeout(r, 2000));
    }

    console.log(`Contract found at ${contractAddress}. Loading trusted devices config...`);
    const initialConfig = loadConfig();
    console.log(`Initial trusted stacks (${initialConfig.trustedStacks.length}): ` +
        (initialConfig.trustedStacks.map(s => s.stackId).join(", ") || "(none)"));

    contract.on("OnboardingRequested", async (requestId, deviceId, requester, ownerAddress) => {
        // Reacts only to requests addressed to the simulated owner of this service,
        // consistent with the existing scheme (client-admin/client-owner share the same
        // Hardhat account #1 as test owner).
        if (ownerAddress !== owner.address) {
            return;
        }

        const currentConfig = loadConfig();
        const stackId = matchTrustedStack(deviceId, currentConfig);

        if (!stackId) {
            console.log(
                `[Event] OnboardingRequested: reqId=${requestId}, deviceId=${deviceId}. ` +
                `NOT present in trusted-devices.json -> stays PENDING (default-deny). ` +
                `Requires manual approval by the owner.`
            );
            return;
        }

        console.log(
            `[Event] OnboardingRequested: reqId=${requestId}, deviceId=${deviceId}. ` +
            `Match with trusted stack '${stackId}' -> automatic approval.`
        );

        try {
            const tx = await contract.connect(owner).approve(requestId);
            await tx.wait();
            console.log(`Approved request ${requestId} (stack: ${stackId})`);
        } catch (e: any) {
            // Known case: auto-onboard-demo-devices.ts may have already approved this same
            // device synchronously at stack startup. It is not a real error,
            // just a race between two mechanisms covering the same device_id.
            const msg = String(e?.message || e).toLowerCase();
            if (msg.includes("request not pending")) {
                console.log(
                    `Request ${requestId} was already no longer Pending ` +
                    `(probably approved by auto-onboard-demo-devices.ts at startup). Ignored.`
                );
            } else {
                console.error(`Error approving request ${requestId}:`, e);
            }
        }
    });

    console.log("Auto-approve service listening for OnboardingRequested events...");
    await new Promise(() => {});
}

main().catch((error) => {
    console.error(error);
    process.exitCode = 1;
});