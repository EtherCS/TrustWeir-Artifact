// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

interface VmScript {
    function envAddress(string calldata name) external returns (address value);
    function envUint(string calldata name) external returns (uint256 value);
    function envOr(string calldata name, uint256 defaultValue) external returns (uint256 value);
    function startBroadcast() external;
    function stopBroadcast() external;
}

abstract contract ScriptBase {
    VmScript internal constant vm =
        VmScript(address(uint160(uint256(keccak256("hevm cheat code")))));
}
