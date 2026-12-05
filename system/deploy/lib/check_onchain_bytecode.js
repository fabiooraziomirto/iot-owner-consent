// Compares the real on-chain deployed bytecode (eth_getCode) of a contract with the one produced
// by a fresh compilation of the current source -- detects a contract genuinely running
// with a different version of the source (bug discovered independently,
// 2026-09-09: the accidental redeploy of the original incident had used an image with
// chain/artifacts compiled from a FederationConsent.sol predating the M17 sequence fix,
// producing a contract that answered state reads correctly but emitted events
// with a different signature from the one expected by the current relayer -- silent, no error,
// discovered only because a scenario exercised for the first time the outbound event path
// of that contract).
//
// Comparison by LENGTH of the deployed bytecode, not byte-for-byte equality: the contracts
// involved (FederationConsent, LeasingRegistry) have `immutable` variables (domainAdmin,
// DOMAIN_SEPARATOR, _onboardingTrust) whose VALUE is written inline in the runtime bytecode in a way
// that legitimately differs for each deployed instance (different address/domain), while remaining
// exactly the same program -- a byte-for-byte comparison would always fail
// even for a perfectly up-to-date deploy. The length instead stays identical by construction
// when only the VALUE of an immutable changes (same number of bytes, different content) and changes
// when the compiled CODE changes (new instructions, new event fields, etc.) -- exactly
// the signal that revealed the real bug (40726 bytes deployed versus 41236 expected). It is the
// simplest solution that reliably tells the two cases apart without having to parse
// artifact.immutableReferences (not included in the default hardhat artifact).
const { ethers } = require('ethers');
const [, , rpcUrl, address, artifactPath] = process.argv;
const artifact = require(artifactPath);

(async () => {
  const provider = new ethers.JsonRpcProvider(rpcUrl);
  try {
    const deployedCode = await provider.getCode(address);
    const expectedLength = artifact.deployedBytecode.length;
    const actualLength = deployedCode.length;
    const hasCode = deployedCode !== '0x';
    console.log(JSON.stringify({ hasCode, actualLength, expectedLength, match: hasCode && actualLength === expectedLength }));
  } catch (e) {
    // RPC unreachable (domain shut down/removed after the render, e.g. a one-off demo such as
    // domain-d in M18 scenario 6) -- reported as a distinct state, not a crash: a
    // precondition script must not interrupt verification of the OTHER reachable domains
    // just because one was torn down without removing its deploy/ directory.
    console.log(JSON.stringify({ hasCode: false, unreachable: true, error: e.code || e.message }));
  }
})();
