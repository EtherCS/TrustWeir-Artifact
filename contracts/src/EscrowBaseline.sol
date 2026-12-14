// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

interface IERC20EscrowBaseline {
    function transferFrom(address from, address to, uint256 amount) external returns (bool);
}

/// @notice Minimal ERC-20 payment and deadline receipt used only as a GAS-0 comparison.
/// @dev It deliberately has no trust graph, path validation, reservation, or feedback logic.
contract EscrowBaseline {
    struct Receipt {
        address payer;
        address payee;
        uint256 amount;
        uint256 deadline;
        bool finalized;
    }

    IERC20EscrowBaseline public immutable assetToken;
    uint256 public nextReceiptId = 1;
    mapping(uint256 receiptId => Receipt receipt) public receipts;

    event EscrowCreated(
        uint256 indexed receiptId,
        address indexed payer,
        address indexed payee,
        uint256 amount,
        uint256 deadline
    );
    event EscrowFinalized(uint256 indexed receiptId, address indexed finalizer);

    error InvalidAssetToken();
    error InvalidParameter();
    error ReceiptMissing();
    error ReceiptStillOpen();
    error AlreadyFinalized();
    error TokenTransferFailed();

    constructor(address token) {
        if (token == address(0)) {
            revert InvalidAssetToken();
        }
        assetToken = IERC20EscrowBaseline(token);
    }

    /// @notice Transfer tokens to the payee and create a deadline-bound receipt.
    function pay(address payee, uint256 amount, uint256 timeout) external returns (uint256 receiptId) {
        if (payee == address(0) || amount == 0 || timeout == 0) {
            revert InvalidParameter();
        }
        if (!assetToken.transferFrom(msg.sender, payee, amount)) {
            revert TokenTransferFailed();
        }
        receiptId = nextReceiptId++;
        uint256 deadline = block.timestamp + timeout;
        receipts[receiptId] = Receipt({
            payer: msg.sender,
            payee: payee,
            amount: amount,
            deadline: deadline,
            finalized: false
        });
        emit EscrowCreated(receiptId, msg.sender, payee, amount, deadline);
    }

    /// @notice Permissionlessly close an expired receipt; no route state is touched.
    function finalize(uint256 receiptId) external {
        Receipt storage receipt = receipts[receiptId];
        if (receipt.payer == address(0)) {
            revert ReceiptMissing();
        }
        if (receipt.finalized) {
            revert AlreadyFinalized();
        }
        if (block.timestamp < receipt.deadline) {
            revert ReceiptStillOpen();
        }
        receipt.finalized = true;
        emit EscrowFinalized(receiptId, msg.sender);
    }
}
