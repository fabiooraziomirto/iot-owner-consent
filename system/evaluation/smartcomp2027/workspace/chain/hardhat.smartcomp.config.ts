import base from "./hardhat.config";
// Campaign config: identical compiler settings; the ephemeral node keeps block timestamps on the
// wall clock under load (default Hardhat forces +1 s per block, which would run chain time ahead).
const config = { ...base, networks: { ...base.networks, hardhat: { ...(base.networks as any).hardhat, allowBlocksWithSameTimestamp: true } } };
export default config;
