// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;
/// Test double to isolate selection of the consent source; never used for benchmarks.
contract ConsentLookupFixture {
    address public immutable domainAdmin;
    address public immutable signer;
    address public immutable board;
    bytes32 public immutable activePolicyHash;
    uint64 public constant activePolicyVersion = 1;
    bool public localConsent;
    bool public remoteConsent;
    constructor(address admin, address peer, address deviceBoard, bytes32 policy) {
        domainAdmin = admin; signer = peer; board = deviceBoard; activePolicyHash = policy;
    }
    function setConsents(bool localValue, bool remoteValue) external { localConsent = localValue; remoteConsent = remoteValue; }
    function trustedRemoteSigner(address peer) external view returns(address) { return peer == signer ? signer : address(0); }
    function getDomainRelation(address peer) external view returns(bool,bool,bool) { return (peer == signer,false,peer == signer); }
    function getDeviceIdentity(string calldata) external view returns(address,bool) { return (board,true); }
    function matchBoardConsent(address, address, string calldata) external view returns(bool,string memory) { return (localConsent, "stack"); }
    function matchCrossDomainConsent(address, address, string calldata) external view returns(bool,string memory,bool,bool) { return (remoteConsent,"stack",true,remoteConsent); }
}
contract OnboardingLookupFixture {
    function getDeviceStatus(string calldata) external pure returns(uint8) { return 1; }
}
