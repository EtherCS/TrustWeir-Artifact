// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import { MockERC20 } from "../src/MockERC20.sol";
import { TrustRep } from "../src/TrustRep.sol";
import { ScriptBase } from "./ScriptBase.sol";

contract DeployLocalScript is ScriptBase {
    function run() external returns (MockERC20 assetToken, TrustRep trustRep) {
        address initialHolder = vm.envAddress("INITIAL_HOLDER");
        uint256 initialSupply = vm.envUint("MOCK_INITIAL_SUPPLY");
        uint256 feedbackTimeout = vm.envUint("T_FB");
        uint256 maxHops = vm.envUint("H_MAX");
        uint256 maxPaths = vm.envUint("K_MAX");
        uint256 maxUniqueEdges = vm.envOr("U_MAX", maxHops * maxPaths);

        vm.startBroadcast();
        assetToken = new MockERC20(initialHolder, initialSupply);
        trustRep =
            new TrustRep(address(assetToken), feedbackTimeout, maxHops, maxPaths, maxUniqueEdges);
        vm.stopBroadcast();
    }
}
