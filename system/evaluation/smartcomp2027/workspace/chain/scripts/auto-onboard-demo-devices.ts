import { ethers } from "hardhat";
import * as fs from "fs";
import * as path from "path";

async function main() {
    console.log("Starting auto-onboarding for demo devices...");
    const [admin, owner] = await ethers.getSigners();
    
    // Read OnboardingTrust address
    const deployPath = path.join(__dirname, "..", "deployments", "localhost.json");
    if (!fs.existsSync(deployPath)) {
        throw new Error(`Deployment file not found at ${deployPath}`);
    }
    
    const deployData = JSON.parse(fs.readFileSync(deployPath, "utf8"));
    const trustAddress = deployData.address;
    
    const OnboardingTrust = await ethers.getContractAt("OnboardingTrust", trustAddress);
    
    // M14: prefix parameterizable via env so each domain (domain-a/domain-b) onboards
    // demo devices with distinct naming, instead of always sharing "device-a-*".
    const prefix = process.env.DEMO_DEVICE_PREFIX || "device-a-";
    const demoDevices = [`${prefix}01`, `${prefix}02`, `${prefix}03`];

    for (const deviceId of demoDevices) {
        console.log(`Processing ${deviceId}...`);

        try {
            // Check status first
            const status = await OnboardingTrust.getDeviceStatus(deviceId);
            if (status === 1n) {
                console.log(`- ${deviceId} is already Approved.`);
                continue;
            }
        } catch (e: any) {
            // If the transaction reverts (e.g., Device not found), we assume it's not approved.
            console.log(`- ${deviceId} not found or not approved. Proceeding to onboard.`);
        }

        // Request onboarding
        console.log(`- Requesting onboarding for ${deviceId}...`);
        const tx1 = await OnboardingTrust.connect(admin).requestOnboarding(deviceId, owner.address);
        const receipt1 = await tx1.wait();

        // Find requestId from event
        let requestId;
        for (const log of receipt1!.logs) {
            try {
                const parsedLog = OnboardingTrust.interface.parseLog(log as any);
                if (parsedLog && parsedLog.name === "OnboardingRequested") {
                    requestId = parsedLog.args[0];
                    break;
                }
            } catch (err) {
                // Ignore logs that aren't parsed by this interface
            }
        }

        if (requestId === undefined) {
            throw new Error(`Failed to find requestId for ${deviceId}`);
        }

        // Approve
        console.log(`- Approving request ${requestId} for ${deviceId}...`);
        const tx2 = await OnboardingTrust.connect(owner).approve(requestId);
        await tx2.wait();

        console.log(`- ${deviceId} successfully onboarded and approved.`);
    }
    
    console.log("Auto-onboarding completed.");
}

main().catch((error) => {
    console.error(error);
    process.exitCode = 1;
});
