// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import { TrustRep } from "../src/TrustRep.sol";
import { ScriptBase } from "./ScriptBase.sol";

contract DeployTrustRepScript is ScriptBase {
    function run() external returns (TrustRep trustRep) {
        address assetToken = vm.envAddress("ASSET_TOKEN");
        uint256 feedbackTimeout = vm.envUint("T_FB");
        uint256 maxHops = vm.envUint("H_MAX");
        uint256 maxPaths = vm.envUint("K_MAX");
        uint256 maxUniqueEdges = vm.envOr("U_MAX", maxHops * maxPaths);

        vm.startBroadcast();
        trustRep = new TrustRep(assetToken, feedbackTimeout, maxHops, maxPaths, maxUniqueEdges);
        vm.stopBroadcast();
    }
}
