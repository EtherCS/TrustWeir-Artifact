// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

interface IERC20Minimal {
    function transferFrom(address from, address to, uint256 value) external returns (bool);
}

/// @notice On-chain trust-capacity state machine used by TrustWeir.
/// @dev Agent identity is managed directly by this contract. Capacity is created by successful
///      paid interactions and by fee-backed provider joins under TrustRoot-authorized budgets.
contract TrustRep {
    enum FeedbackRole {
        Sender,
        Receiver
    }

    enum FeedbackScore {
        Positive,
        Neutral,
        Negative
    }

    enum ReceiptKind {
        Routed,
        Seed
    }

    enum EdgeUpdateKind {
        TrustRootInitialized,
        SeedPaymentReserved,
        TransactionReserved,
        SenderFeedback,
        ReceiverFeedback,
        TimeoutResolution,
        ProviderJoined
    }

    struct Agent {
        address owner;
        string metadataURI;
        bool exists;
    }

    struct EdgeState {
        uint256 total;
        uint256 reserved;
        bool exists;
    }

    struct Path {
        uint256[] nodes;
        uint256 amount;
    }

    struct EdgeLoad {
        uint256 fromAgent;
        uint256 toAgent;
        uint256 amount;
    }

    /// @notice Canonical auxiliary data for linear-time route verification.
    /// @dev edgeLoads is strictly sorted by (fromAgent, toAgent). edgeIndices contains one
    ///      edgeLoads index per path-edge occurrence, in path order. nodeOrder contains, for
    ///      each path in order, a permutation of its local node positions sorted by agent ID.
    struct RouteWitness {
        EdgeLoad[] edgeLoads;
        uint256[] edgeIndices;
        uint256[] nodeOrder;
    }

    /// @notice Packed canonical witness using two-byte edge indices and node positions.
    /// @dev This additive entry point is valid when all indices fit in uint16. It preserves the
    ///      same canonical checks and state transitions as `transact` with smaller calldata.
    struct PackedRouteWitness {
        EdgeLoad[] edgeLoads;
        bytes edgeIndices;
        bytes nodeOrder;
    }

    /// @dev Receipt metadata for routed and TrustRoot-assisted payments.
    struct PackedReceipt {
        bytes32 routeCommitment;
        uint128 amount;
        uint64 senderAgent;
        uint64 receiverAgent;
        uint64 trustRootAgent;
        uint64 deadline;
        uint16 uniqueEdgeCount;
        uint8 flags;
    }

    /// @dev One-slot receipt load used only by the matched Anvil store baselines.
    struct StoredReceiptLoad {
        uint64 fromAgent;
        uint64 toAgent;
        uint128 amount;
    }

    struct GasCheckpoints {
        uint256 gasStart;
        uint256 gasAfterHeaders;
        uint256 gasAfterRouteValidation;
        uint256 gasAfterReceipt;
        uint256 gasAfterEdgeUpdates;
        uint256 gasAfterTokenTransfer;
        uint256 gasAfterAdmissionEvent;
    }

    struct CompactRouteMetadata {
        uint256 senderAgent;
        uint256 receiverAgent;
        uint256 amount;
        uint256 pathCount;
        uint256 uniqueEdgeCount;
        uint256 totalSegments;
        uint256 totalNodes;
        uint256 edgeTableOffset;
        uint256 edgeRecordsOffset;
        uint256 edgeIndicesOffset;
        uint256 nodeOrderOffset;
    }

    IERC20Minimal public immutable assetToken;
    address public immutable administrator;
    uint256 public immutable feedbackTimeout;
    uint256 public immutable maxHops;
    uint256 public immutable maxPaths;
    uint256 public immutable maxUniqueEdges;

    uint256 public constant MAX_RESOLUTION_BATCH = 8;
    uint8 private constant RECEIPT_EXISTS = 1 << 0;
    uint8 private constant RECEIPT_SENDER_RESOLVED = 1 << 1;
    uint8 private constant RECEIPT_RECEIVER_RESOLVED = 1 << 2;
    uint8 private constant RECEIPT_FINALIZED = 1 << 3;
    uint8 private constant RECEIPT_SEED = 1 << 4;
    uint8 private constant RECEIPT_STORED_LOADS = 1 << 5;
    uint8 private constant COMPACT_ROUTE_VERSION = 1;
    bytes32 public constant ROUTE_COMMITMENT_DOMAIN = keccak256("TrustWeir.TrustRep.RouteLoads.v2");
    address public constant PROVIDER_JOIN_FEE_SINK = address(0x000000000000000000000000000000000000dEaD);

    uint256 public nextAgentId = 1;
    uint256 public nextTransactionId = 1;

    mapping(uint256 agentId => Agent agent) public agents;
    mapping(uint256 agentId => bool) public trustRoots;
    mapping(uint256 agentId => uint256) public providerJoinBudget;
    mapping(uint256 fromAgent => mapping(uint256 toAgent => EdgeState edge)) internal edgeStates;
    mapping(uint256 transactionId => PackedReceipt receipt) private packedReceipts;
    mapping(uint256 transactionId => StoredReceiptLoad[] loads) private storedReceiptLoads;

    uint256 private reentrancyStatus = 1;

    event SystemConfigured(
        address indexed assetToken, uint256 feedbackTimeout, uint256 maxHops, uint256 maxPaths
    );
    event UniqueEdgeLimitConfigured(uint256 indexed maxUniqueEdges);
    event AgentRegistered(uint256 indexed agentId, address indexed owner, string metadataURI);
    event EdgeStateUpdated(
        uint256 indexed fromAgent,
        uint256 indexed toAgent,
        uint256 available,
        uint256 reserved,
        uint256 total,
        EdgeUpdateKind kind,
        uint256 indexed referenceId
    );
    event ReceiptLoadRecorded(
        uint256 indexed transactionId,
        uint256 indexed fromAgent,
        uint256 indexed toAgent,
        uint256 amount
    );
    event RouteCommitted(uint256 indexed transactionId, bytes32 indexed routeCommitment);
    event TransactionAdmitted(
        uint256 indexed transactionId,
        uint256 indexed senderAgent,
        uint256 indexed receiverAgent,
        uint256 amount,
        uint256 deadline,
        uint256 uniqueEdgeCount
    );
    /// @notice Anvil-only gas checkpoints for diagnosing route-admission costs.
    /// @dev The profile event is emitted after all checkpoints, so its own log cost is not
    ///      included in any phase below. Normal transaction entry points do not emit it.
    event TransactionGasProfile(
        uint256 indexed transactionId,
        uint256 gasStart,
        uint256 gasAfterHeaders,
        uint256 gasAfterRouteValidation,
        uint256 gasAfterReceipt,
        uint256 gasAfterEdgeUpdates,
        uint256 gasAfterTokenTransfer,
        uint256 gasAfterAdmissionEvent
    );
    event FeedbackSubmitted(
        uint256 indexed transactionId, FeedbackRole indexed role, FeedbackScore score
    );
    event ReceiptFinalized(uint256 indexed transactionId);
    event ProviderJoinBudgetAdded(
        uint256 indexed trustRootAgent, uint256 additionalBudget, uint256 remainingBudget
    );
    event ProviderJoined(
        uint256 indexed providerAgent,
        uint256 indexed trustRootAgent,
        address indexed providerOwner,
        uint256 joiningFee
    );

    error InvalidAssetToken();
    error InvalidParameter();
    error InvalidAgent();
    error Unauthorized();
    error UnauthorizedAdmin();
    error InvalidAmount();
    error InvalidEdge();
    error TrustRootRequired();
    error EdgeMissing();
    error InvalidPathCount();
    error InvalidPathLength();
    error InvalidPathEndpoints();
    error InvalidRouteValue();
    error PathNotSimple();
    error InvalidWitnessShape();
    error NonCanonicalEdgeTable();
    error InvalidEdgeIndex();
    error InvalidNodeOrder();
    error InvalidAggregateLoad();
    error InsufficientEdgeCapacity();
    error InsufficientProviderJoinBudget();
    error UniqueEdgeLimitExceeded();
    error QuadraticBaselineUnavailable();
    error StoreBaselineUnavailable();
    error GasProfilingUnavailable();
    error ReceiptMissing();
    error FeedbackClosed();
    error FeedbackStillOpen();
    error FeedbackAlreadyResolved();
    error InvalidResolutionBatch();
    error ValueOutOfRange();
    error UnexpectedReceiptWitness();
    error InvalidReceiptWitness();
    error InvalidCompactRoute();
    error ReservationInvariant();
    error TokenTransferFailed();
    error Reentrancy();

    modifier nonReentrant() {
        if (reentrancyStatus != 1) {
            revert Reentrancy();
        }
        reentrancyStatus = 2;
        _;
        reentrancyStatus = 1;
    }

    constructor(
        address assetToken_,
        uint256 feedbackTimeout_,
        uint256 maxHops_,
        uint256 maxPaths_,
        uint256 maxUniqueEdges_
    ) {
        if (assetToken_ == address(0) || assetToken_.code.length == 0) {
            revert InvalidAssetToken();
        }
        if (
            feedbackTimeout_ == 0 || maxHops_ == 0 || maxPaths_ == 0 || maxUniqueEdges_ == 0
                || maxHops_ > type(uint256).max / maxPaths_
                || maxUniqueEdges_ > maxHops_ * maxPaths_ || maxHops_ > type(uint16).max
                || maxPaths_ > type(uint16).max || maxUniqueEdges_ > type(uint16).max
                || feedbackTimeout_ > type(uint64).max
        ) {
            revert InvalidParameter();
        }

        assetToken = IERC20Minimal(assetToken_);
        administrator = msg.sender;
        feedbackTimeout = feedbackTimeout_;
        maxHops = maxHops_;
        maxPaths = maxPaths_;
        maxUniqueEdges = maxUniqueEdges_;

        emit SystemConfigured(assetToken_, feedbackTimeout_, maxHops_, maxPaths_);
        emit UniqueEdgeLimitConfigured(maxUniqueEdges_);
    }

    function register(string calldata metadataURI) external nonReentrant returns (uint256 agentId) {
        if (nextAgentId > type(uint64).max) {
            revert ValueOutOfRange();
        }
        agentId = nextAgentId++;
        agents[agentId] = Agent({ owner: msg.sender, metadataURI: metadataURI, exists: true });
        emit AgentRegistered(agentId, msg.sender, metadataURI);
    }

    /// @notice Configures assumed-honest TrustRoots and their initial outgoing capacities.
    /// @dev Setup is administrator-only and may be called repeatedly before or between runs.
    function initializeTrustRoots(
        uint256[] calldata roots,
        uint256[] calldata providers,
        uint256[] calldata capacities
    ) external {
        if (msg.sender != administrator || roots.length != providers.length || roots.length != capacities.length) {
            revert UnauthorizedAdmin();
        }
        for (uint256 i = 0; i < roots.length; ++i) {
            uint256 root = roots[i];
            uint256 provider = providers[i];
            uint256 capacity = capacities[i];
            _requireRegisteredAgent(root);
            _requireRegisteredAgent(provider);
            if (root == provider || capacity == 0) {
                revert InvalidParameter();
            }
            trustRoots[root] = true;
            EdgeState storage edge = edgeStates[root][provider];
            edge.exists = true;
            edge.total += capacity;
            _emitEdgeState(root, provider, EdgeUpdateKind.TrustRootInitialized, 0);
        }
    }

    /// @notice Adds to a TrustRoot's finite allowance for provider bootstrap.
    /// @dev The TrustRoot owner sets and replenishes this budget; individual joins need no approval.
    function addProviderJoinBudget(uint256 trustRootAgent, uint256 amount) external {
        _requireAgentOwner(trustRootAgent, msg.sender);
        if (!trustRoots[trustRootAgent]) {
            revert TrustRootRequired();
        }
        if (amount == 0) {
            revert InvalidAmount();
        }
        uint256 remainingBudget = providerJoinBudget[trustRootAgent] + amount;
        providerJoinBudget[trustRootAgent] = remainingBudget;
        emit ProviderJoinBudgetAdded(trustRootAgent, amount, remainingBudget);
    }

    /// @notice Lets a provider join under a TrustRoot's preauthorized budget by paying an irreversible fee.
    /// @dev Fee tokens go to the dead-address sink; the same amount becomes available on root->provider.
    function joinProvider(uint256 providerAgent, uint256 trustRootAgent, uint256 amount)
        external
        nonReentrant
    {
        _requireAgentOwner(providerAgent, msg.sender);
        _requireRegisteredAgent(trustRootAgent);
        if (!trustRoots[trustRootAgent]) {
            revert TrustRootRequired();
        }
        if (providerAgent == trustRootAgent || amount == 0) {
            revert InvalidParameter();
        }
        if (amount > type(uint128).max) {
            revert ValueOutOfRange();
        }
        if (providerJoinBudget[trustRootAgent] < amount) {
            revert InsufficientProviderJoinBudget();
        }
        EdgeState storage edge = edgeStates[trustRootAgent][providerAgent];
        if (edge.exists) {
            revert InvalidEdge();
        }

        providerJoinBudget[trustRootAgent] -= amount;
        edge.exists = true;
        edge.total = amount;
        _safeTransferFrom(msg.sender, PROVIDER_JOIN_FEE_SINK, amount);
        emit ProviderJoined(providerAgent, trustRootAgent, msg.sender, amount);
        _emitEdgeState(trustRootAgent, providerAgent, EdgeUpdateKind.ProviderJoined, 0);
    }

    /// @notice Pays a provider through an assumed-honest TrustRoot to bootstrap a direct edge.
    /// @dev The TrustRoot's existing outgoing capacity is reserved until sender feedback.
    function seedPay(uint256 senderAgent, uint256 trustRootAgent, uint256 receiverAgent, uint256 amount)
        external
        nonReentrant
        returns (uint256 transactionId)
    {
        _requireAgentOwner(senderAgent, msg.sender);
        _requireRegisteredAgent(trustRootAgent);
        _requireRegisteredAgent(receiverAgent);
        if (!trustRoots[trustRootAgent]) {
            revert TrustRootRequired();
        }
        if (senderAgent == trustRootAgent || senderAgent == receiverAgent || trustRootAgent == receiverAgent) {
            revert InvalidEdge();
        }
        if (amount == 0) {
            revert InvalidAmount();
        }
        if (amount > type(uint128).max) {
            revert ValueOutOfRange();
        }
        EdgeState storage rootEdge = edgeStates[trustRootAgent][receiverAgent];
        if (!rootEdge.exists || rootEdge.total - rootEdge.reserved < amount) {
            revert InsufficientEdgeCapacity();
        }

        transactionId = _nextTransactionId();
        uint256 deadline = _writeReceipt(
            transactionId,
            senderAgent,
            receiverAgent,
            amount,
            0,
            bytes32(0),
            ReceiptKind.Seed,
            false,
            trustRootAgent
        );
        rootEdge.reserved += amount;
        _emitEdgeState(
            trustRootAgent, receiverAgent, EdgeUpdateKind.SeedPaymentReserved, transactionId
        );
        _safeTransferFrom(msg.sender, agents[receiverAgent].owner, amount);
        emit TransactionAdmitted(transactionId, senderAgent, receiverAgent, amount, deadline, 0);
    }

    function transact(
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        Path[] calldata paths,
        RouteWitness calldata witness
    ) external nonReentrant returns (uint256 transactionId) {
        return _transactCanonical(senderAgent, receiverAgent, amount, paths, witness, false, false);
    }

    /// @notice Anvil-only matched baseline that persists one packed word per canonical load.
    /// @dev It shares the current edge state, typed packed receipt, events, tuple witness, and
    ///      transition semantics. Only the persistent receipt-load table differs from `transact`.
    function transactCanonicalStore(
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        Path[] calldata paths,
        RouteWitness calldata witness
    ) external nonReentrant returns (uint256 transactionId) {
        if (block.chainid != 31_337) {
            revert StoreBaselineUnavailable();
        }
        return _transactCanonical(senderAgent, receiverAgent, amount, paths, witness, false, true);
    }

    /// @notice Anvil-only route admission entry point that records phase-level gas checkpoints.
    /// @dev It has the same state-machine behavior as `transact`, with one diagnostic event added.
    function transactProfiled(
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        Path[] calldata paths,
        RouteWitness calldata witness
    ) external nonReentrant returns (uint256 transactionId) {
        if (block.chainid != 31_337) {
            revert GasProfilingUnavailable();
        }
        return _transactCanonical(senderAgent, receiverAgent, amount, paths, witness, true, false);
    }

    /// @notice Route admission using a packed canonical witness.
    function transactPacked(
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        Path[] calldata paths,
        PackedRouteWitness calldata witness
    ) external nonReentrant returns (uint256 transactionId) {
        return _transactPacked(senderAgent, receiverAgent, amount, paths, witness);
    }

    /// @notice Route admission using the complete compact byte encoding.
    /// @dev The encoding uses uint64 agent IDs, uint128 amounts, uint16 counts and indices,
    ///      and a canonical fixed-width edge-load table.
    function transactCompact(bytes calldata route)
        external
        nonReentrant
        returns (uint256 transactionId)
    {
        CompactRouteMetadata memory metadata;
        uint256[] memory pathNodeOffsets;
        uint256[] memory pathNodeCounts;
        uint256[] memory pathAmounts;
        (metadata, pathNodeOffsets, pathNodeCounts, pathAmounts) = _parseCompactRoute(route);

        _requireAgentOwner(metadata.senderAgent, msg.sender);
        _requireRegisteredAgent(metadata.receiverAgent);
        _validateCompactRoute(route, metadata, pathNodeOffsets, pathNodeCounts, pathAmounts);

        transactionId = _nextTransactionId();
        uint256 deadline = _storeReceiptCalldata(
            transactionId,
            metadata.senderAgent,
            metadata.receiverAgent,
            metadata.amount,
            metadata.uniqueEdgeCount,
            route[metadata.edgeTableOffset:metadata.edgeIndicesOffset]
        );

        for (uint256 i = 0; i < metadata.uniqueEdgeCount; ++i) {
            uint256 offset = metadata.edgeRecordsOffset + i * 32;
            uint256 fromAgent = _readUint64(route, offset);
            uint256 toAgent = _readUint64(route, offset + 8);
            uint256 loadAmount = _readUint128(route, offset + 16);
            EdgeState storage edge = edgeStates[fromAgent][toAgent];
            if (!edge.exists) {
                revert EdgeMissing();
            }
            if (edge.total - edge.reserved < loadAmount) {
                revert InsufficientEdgeCapacity();
            }
            edge.reserved += loadAmount;
            emit ReceiptLoadRecorded(transactionId, fromAgent, toAgent, loadAmount);
            _emitEdgeState(fromAgent, toAgent, EdgeUpdateKind.TransactionReserved, transactionId);
        }

        _safeTransferFrom(msg.sender, agents[metadata.receiverAgent].owner, metadata.amount);
        emit TransactionAdmitted(
            transactionId,
            metadata.senderAgent,
            metadata.receiverAgent,
            metadata.amount,
            deadline,
            metadata.uniqueEdgeCount
        );
    }

    function _transactPacked(
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        Path[] calldata paths,
        PackedRouteWitness calldata witness
    ) private returns (uint256 transactionId) {
        uint256 pathCount = paths.length;
        if (pathCount == 0 || pathCount > maxPaths) {
            revert InvalidPathCount();
        }

        _requireAgentOwner(senderAgent, msg.sender);
        _requireRegisteredAgent(receiverAgent);
        if (senderAgent == receiverAgent) {
            revert InvalidPathEndpoints();
        }
        if (amount == 0) {
            revert InvalidAmount();
        }
        if (amount > type(uint128).max) {
            revert ValueOutOfRange();
        }

        (uint256 totalSegments, uint256 totalNodes, uint256 submittedAmount) =
            _validatePathHeaders(senderAgent, receiverAgent, paths);
        if (submittedAmount != amount) {
            revert InvalidRouteValue();
        }
        _validatePackedWitness(paths, witness, totalSegments, totalNodes);

        transactionId = _nextTransactionId();
        bytes memory loadWitness = _encodeCalldataLoads(witness.edgeLoads);
        uint256 deadline = _storeReceipt(
            transactionId, senderAgent, receiverAgent, amount, witness.edgeLoads.length, loadWitness
        );

        for (uint256 i = 0; i < witness.edgeLoads.length; ++i) {
            EdgeLoad calldata load = witness.edgeLoads[i];
            EdgeState storage edge = edgeStates[load.fromAgent][load.toAgent];
            if (!edge.exists) {
                revert EdgeMissing();
            }
            if (edge.total - edge.reserved < load.amount) {
                revert InsufficientEdgeCapacity();
            }
            edge.reserved += load.amount;
            emit ReceiptLoadRecorded(transactionId, load.fromAgent, load.toAgent, load.amount);
            _emitEdgeState(
                load.fromAgent, load.toAgent, EdgeUpdateKind.TransactionReserved, transactionId
            );
        }

        _safeTransferFrom(msg.sender, agents[receiverAgent].owner, amount);
        emit TransactionAdmitted(
            transactionId, senderAgent, receiverAgent, amount, deadline, witness.edgeLoads.length
        );
    }

    function _transactCanonical(
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        Path[] calldata paths,
        RouteWitness calldata witness,
        bool profile,
        bool persistLoads
    ) private returns (uint256 transactionId) {
        GasCheckpoints memory checkpoints;
        if (profile) {
            checkpoints.gasStart = gasleft();
        }
        uint256 pathCount = paths.length;
        if (pathCount == 0 || pathCount > maxPaths) {
            revert InvalidPathCount();
        }

        _requireAgentOwner(senderAgent, msg.sender);
        _requireRegisteredAgent(receiverAgent);
        if (senderAgent == receiverAgent) {
            revert InvalidPathEndpoints();
        }
        if (amount == 0) {
            revert InvalidAmount();
        }
        if (amount > type(uint128).max) {
            revert ValueOutOfRange();
        }

        (uint256 totalSegments, uint256 totalNodes, uint256 submittedAmount) =
            _validatePathHeaders(senderAgent, receiverAgent, paths);
        if (profile) {
            checkpoints.gasAfterHeaders = gasleft();
        }
        if (submittedAmount != amount) {
            revert InvalidRouteValue();
        }

        _validateWitnessShape(witness, totalSegments, totalNodes);
        _validateCanonicalWitness(paths, witness);
        if (profile) {
            checkpoints.gasAfterRouteValidation = gasleft();
        }

        transactionId = _nextTransactionId();
        uint256 deadline;
        if (persistLoads) {
            deadline = _storeBaselineReceipt(
                transactionId, senderAgent, receiverAgent, amount, witness.edgeLoads.length
            );
        } else {
            bytes memory loadWitness = _encodeCalldataLoads(witness.edgeLoads);
            deadline = _storeReceipt(
                transactionId,
                senderAgent,
                receiverAgent,
                amount,
                witness.edgeLoads.length,
                loadWitness
            );
        }
        if (profile) {
            checkpoints.gasAfterReceipt = gasleft();
        }

        for (uint256 i = 0; i < witness.edgeLoads.length; ++i) {
            EdgeLoad calldata load = witness.edgeLoads[i];
            EdgeState storage edge = edgeStates[load.fromAgent][load.toAgent];
            if (!edge.exists) {
                revert EdgeMissing();
            }
            if (edge.total - edge.reserved < load.amount) {
                revert InsufficientEdgeCapacity();
            }
            edge.reserved += load.amount;
            if (persistLoads) {
                _persistReceiptLoad(transactionId, load.fromAgent, load.toAgent, load.amount);
            }
            emit ReceiptLoadRecorded(transactionId, load.fromAgent, load.toAgent, load.amount);
            _emitEdgeState(
                load.fromAgent, load.toAgent, EdgeUpdateKind.TransactionReserved, transactionId
            );
        }
        if (profile) {
            checkpoints.gasAfterEdgeUpdates = gasleft();
        }

        _safeTransferFrom(msg.sender, agents[receiverAgent].owner, amount);
        if (profile) {
            checkpoints.gasAfterTokenTransfer = gasleft();
        }

        emit TransactionAdmitted(
            transactionId, senderAgent, receiverAgent, amount, deadline, witness.edgeLoads.length
        );
        if (profile) {
            checkpoints.gasAfterAdmissionEvent = gasleft();
            emit TransactionGasProfile(
                transactionId,
                checkpoints.gasStart,
                checkpoints.gasAfterHeaders,
                checkpoints.gasAfterRouteValidation,
                checkpoints.gasAfterReceipt,
                checkpoints.gasAfterEdgeUpdates,
                checkpoints.gasAfterTokenTransfer,
                checkpoints.gasAfterAdmissionEvent
            );
        }
    }

    /// @notice Legacy correctness-first route verifier used only for the gas comparison.
    /// @dev It accepts paths without a canonical aggregate witness and linearly searches the
    ///      previously encountered edge list for every occurrence, yielding O(LU) aggregation
    ///      work (and O(L^2) in the disjoint-edge case). It preserves the same route checks,
    ///      reservations, receipt writes, token transfer, and events as `transact`.
    function transactQuadratic(
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        Path[] calldata paths
    ) external nonReentrant returns (uint256 transactionId) {
        if (block.chainid != 31_337) {
            revert QuadraticBaselineUnavailable();
        }
        return _transactQuadratic(senderAgent, receiverAgent, amount, paths, false, false);
    }

    /// @notice Anvil-only matched baseline with quadratic aggregation and stored packed loads.
    function transactQuadraticStore(
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        Path[] calldata paths
    ) external nonReentrant returns (uint256 transactionId) {
        if (block.chainid != 31_337) {
            revert StoreBaselineUnavailable();
        }
        return _transactQuadratic(senderAgent, receiverAgent, amount, paths, false, true);
    }

    /// @notice Anvil-only quadratic route admission entry point with gas checkpoints.
    function transactQuadraticProfiled(
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        Path[] calldata paths
    ) external nonReentrant returns (uint256 transactionId) {
        if (block.chainid != 31_337) {
            revert GasProfilingUnavailable();
        }
        return _transactQuadratic(senderAgent, receiverAgent, amount, paths, true, false);
    }

    function _transactQuadratic(
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        Path[] calldata paths,
        bool profile,
        bool persistLoads
    ) private returns (uint256 transactionId) {
        GasCheckpoints memory checkpoints;
        if (profile) {
            checkpoints.gasStart = gasleft();
        }
        uint256 pathCount = paths.length;
        if (pathCount == 0 || pathCount > maxPaths) {
            revert InvalidPathCount();
        }

        _requireAgentOwner(senderAgent, msg.sender);
        _requireRegisteredAgent(receiverAgent);
        if (senderAgent == receiverAgent) {
            revert InvalidPathEndpoints();
        }
        if (amount == 0) {
            revert InvalidAmount();
        }
        if (amount > type(uint128).max) {
            revert ValueOutOfRange();
        }

        (uint256 totalSegments,, uint256 submittedAmount) =
            _validatePathHeaders(senderAgent, receiverAgent, paths);
        if (profile) {
            checkpoints.gasAfterHeaders = gasleft();
        }
        if (submittedAmount != amount) {
            revert InvalidRouteValue();
        }

        EdgeLoad[] memory loads = _validateQuadraticPaths(paths, totalSegments);
        if (profile) {
            checkpoints.gasAfterRouteValidation = gasleft();
        }
        transactionId = _nextTransactionId();
        uint256 deadline;
        if (persistLoads) {
            deadline = _storeBaselineReceipt(
                transactionId, senderAgent, receiverAgent, amount, loads.length
            );
        } else {
            bytes memory loadWitness = _encodeMemoryLoads(loads);
            deadline = _storeReceipt(
                transactionId, senderAgent, receiverAgent, amount, loads.length, loadWitness
            );
        }
        if (profile) {
            checkpoints.gasAfterReceipt = gasleft();
        }

        for (uint256 i = 0; i < loads.length; ++i) {
            EdgeLoad memory load = loads[i];
            EdgeState storage edge = edgeStates[load.fromAgent][load.toAgent];
            if (!edge.exists) {
                revert EdgeMissing();
            }
            if (edge.total - edge.reserved < load.amount) {
                revert InsufficientEdgeCapacity();
            }
            edge.reserved += load.amount;
            if (persistLoads) {
                _persistReceiptLoad(transactionId, load.fromAgent, load.toAgent, load.amount);
            }
            emit ReceiptLoadRecorded(transactionId, load.fromAgent, load.toAgent, load.amount);
            _emitEdgeState(
                load.fromAgent, load.toAgent, EdgeUpdateKind.TransactionReserved, transactionId
            );
        }
        if (profile) {
            checkpoints.gasAfterEdgeUpdates = gasleft();
        }

        _safeTransferFrom(msg.sender, agents[receiverAgent].owner, amount);
        if (profile) {
            checkpoints.gasAfterTokenTransfer = gasleft();
        }

        emit TransactionAdmitted(
            transactionId, senderAgent, receiverAgent, amount, deadline, loads.length
        );
        if (profile) {
            checkpoints.gasAfterAdmissionEvent = gasleft();
            emit TransactionGasProfile(
                transactionId,
                checkpoints.gasStart,
                checkpoints.gasAfterHeaders,
                checkpoints.gasAfterRouteValidation,
                checkpoints.gasAfterReceipt,
                checkpoints.gasAfterEdgeUpdates,
                checkpoints.gasAfterTokenTransfer,
                checkpoints.gasAfterAdmissionEvent
            );
        }
    }

    function feedback(
        uint256 transactionId,
        FeedbackRole role,
        FeedbackScore score,
        bytes calldata loadWitness
    ) external nonReentrant {
        PackedReceipt storage receipt = _requireOpenReceipt(transactionId);
        if (block.timestamp >= uint256(receipt.deadline)) {
            revert FeedbackClosed();
        }
        if (role == FeedbackRole.Sender) {
            _requireAgentOwner(uint256(receipt.senderAgent), msg.sender);
            if (_receiptFlag(receipt, RECEIPT_SENDER_RESOLVED)) {
                revert FeedbackAlreadyResolved();
            }
            _applySenderResolution(
                transactionId, receipt, score, EdgeUpdateKind.SenderFeedback, loadWitness
            );
            receipt.flags |= RECEIPT_SENDER_RESOLVED;
        } else {
            _requireAgentOwner(uint256(receipt.receiverAgent), msg.sender);
            if (_receiptFlag(receipt, RECEIPT_RECEIVER_RESOLVED)) {
                revert FeedbackAlreadyResolved();
            }
            if (loadWitness.length != 0) {
                revert UnexpectedReceiptWitness();
            }
            _applyReceiverResolution(transactionId, receipt, score);
            receipt.flags |= RECEIPT_RECEIVER_RESOLVED;
        }

        emit FeedbackSubmitted(transactionId, role, score);
        _finalizeReceiptIfComplete(transactionId, receipt);
    }

    function resolve(uint256 transactionId, FeedbackRole role, bytes calldata loadWitness)
        external
        nonReentrant
    {
        _resolveExpired(transactionId, role, loadWitness);
    }

    function resolveBatch(
        uint256[] calldata transactionIds,
        FeedbackRole[] calldata roles,
        bytes[] calldata loadWitnesses
    ) external nonReentrant {
        uint256 count = transactionIds.length;
        if (
            count == 0 || count > MAX_RESOLUTION_BATCH || roles.length != count
                || loadWitnesses.length != count
        ) {
            revert InvalidResolutionBatch();
        }
        for (uint256 i = 0; i < count; ++i) {
            _resolveExpired(transactionIds[i], roles[i], loadWitnesses[i]);
        }
    }

    function _resolveExpired(uint256 transactionId, FeedbackRole role, bytes calldata loadWitness)
        private
    {
        PackedReceipt storage receipt = _requireOpenReceipt(transactionId);
        if (block.timestamp < uint256(receipt.deadline)) {
            revert FeedbackStillOpen();
        }

        if (role == FeedbackRole.Sender) {
            if (_receiptFlag(receipt, RECEIPT_SENDER_RESOLVED)) {
                revert FeedbackAlreadyResolved();
            }
            _applySenderResolution(
                transactionId,
                receipt,
                FeedbackScore.Neutral,
                EdgeUpdateKind.TimeoutResolution,
                loadWitness
            );
            receipt.flags |= RECEIPT_SENDER_RESOLVED;
            emit FeedbackSubmitted(transactionId, FeedbackRole.Sender, FeedbackScore.Neutral);
        } else {
            if (_receiptFlag(receipt, RECEIPT_RECEIVER_RESOLVED)) {
                revert FeedbackAlreadyResolved();
            }
            if (loadWitness.length != 0) {
                revert UnexpectedReceiptWitness();
            }
            receipt.flags |= RECEIPT_RECEIVER_RESOLVED;
            emit FeedbackSubmitted(transactionId, FeedbackRole.Receiver, FeedbackScore.Neutral);
        }

        _finalizeReceiptIfComplete(transactionId, receipt);
    }

    function getEdge(uint256 fromAgent, uint256 toAgent)
        external
        view
        returns (uint256 available, uint256 reserved, uint256 total, bool exists)
    {
        EdgeState storage edge = edgeStates[fromAgent][toAgent];
        return (edge.total - edge.reserved, edge.reserved, edge.total, edge.exists);
    }

    /// @notice Compatibility getter preserving the former public receipt ABI.
    function receipts(uint256 transactionId)
        external
        view
        returns (
            uint256 senderAgent,
            uint256 receiverAgent,
            uint256 amount,
            uint256 deadline,
            bool senderResolved,
            bool receiverResolved,
            bool finalized,
            bool exists
        )
    {
        PackedReceipt storage receipt = packedReceipts[transactionId];
        return (
            uint256(receipt.senderAgent),
            uint256(receipt.receiverAgent),
            uint256(receipt.amount),
            uint256(receipt.deadline),
            _receiptFlag(receipt, RECEIPT_SENDER_RESOLVED),
            _receiptFlag(receipt, RECEIPT_RECEIVER_RESOLVED),
            _receiptFlag(receipt, RECEIPT_FINALIZED),
            _receiptFlag(receipt, RECEIPT_EXISTS)
        );
    }

    function getReceiptLoadCount(uint256 transactionId) external view returns (uint256) {
        return uint256(packedReceipts[transactionId].uniqueEdgeCount);
    }

    function receiptStoresLoads(uint256 transactionId) external view returns (bool) {
        PackedReceipt storage receipt = packedReceipts[transactionId];
        if (!_receiptFlag(receipt, RECEIPT_EXISTS)) {
            revert ReceiptMissing();
        }
        return _receiptFlag(receipt, RECEIPT_STORED_LOADS);
    }

    function getStoredReceiptLoadCount(uint256 transactionId) external view returns (uint256) {
        return storedReceiptLoads[transactionId].length;
    }

    function getStoredReceiptLoad(uint256 transactionId, uint256 index)
        external
        view
        returns (uint256 fromAgent, uint256 toAgent, uint256 amount)
    {
        StoredReceiptLoad storage load = storedReceiptLoads[transactionId][index];
        return (uint256(load.fromAgent), uint256(load.toAgent), uint256(load.amount));
    }

    function getReceiptKind(uint256 transactionId) external view returns (ReceiptKind) {
        PackedReceipt storage receipt = packedReceipts[transactionId];
        if (!_receiptFlag(receipt, RECEIPT_EXISTS)) {
            revert ReceiptMissing();
        }
        return _receiptKind(receipt);
    }

    function getReceiptTrustRoot(uint256 transactionId) external view returns (uint256) {
        PackedReceipt storage receipt = packedReceipts[transactionId];
        if (!_receiptFlag(receipt, RECEIPT_EXISTS)) {
            revert ReceiptMissing();
        }
        return uint256(receipt.trustRootAgent);
    }

    function getReceiptRoute(uint256 transactionId)
        external
        view
        returns (bytes32 routeCommitment, uint256 uniqueEdgeCount)
    {
        PackedReceipt storage receipt = packedReceipts[transactionId];
        return (receipt.routeCommitment, uint256(receipt.uniqueEdgeCount));
    }

    function computeRouteCommitment(uint256 transactionId, bytes calldata loadWitness)
        external
        view
        returns (bytes32)
    {
        return _routeCommitmentCalldata(transactionId, loadWitness);
    }

    function verifyReceiptWitness(uint256 transactionId, bytes calldata loadWitness)
        external
        view
        returns (bool)
    {
        PackedReceipt storage receipt = packedReceipts[transactionId];
        if (
            !_receiptFlag(receipt, RECEIPT_EXISTS) || _receiptKind(receipt) != ReceiptKind.Routed
                || loadWitness.length < 2
        ) {
            return false;
        }
        uint256 count = _readUint16(loadWitness, 0);
        return count == uint256(receipt.uniqueEdgeCount) && loadWitness.length == 2 + count * 32
            && _routeCommitmentCalldata(transactionId, loadWitness) == receipt.routeCommitment;
    }

    function _parseCompactRoute(bytes calldata route)
        private
        view
        returns (
            CompactRouteMetadata memory metadata,
            uint256[] memory pathNodeOffsets,
            uint256[] memory pathNodeCounts,
            uint256[] memory pathAmounts
        )
    {
        if (route.length < 35 || uint8(route[0]) != COMPACT_ROUTE_VERSION) {
            revert InvalidCompactRoute();
        }
        metadata.senderAgent = _readUint64(route, 1);
        metadata.receiverAgent = _readUint64(route, 9);
        metadata.amount = _readUint128(route, 17);
        metadata.pathCount = _readUint16(route, 33);
        if (metadata.pathCount == 0 || metadata.pathCount > maxPaths) {
            revert InvalidPathCount();
        }
        if (metadata.senderAgent == metadata.receiverAgent || metadata.amount == 0) {
            revert InvalidRouteValue();
        }

        pathNodeOffsets = new uint256[](metadata.pathCount);
        pathNodeCounts = new uint256[](metadata.pathCount);
        pathAmounts = new uint256[](metadata.pathCount);
        uint256 cursor = 35;
        uint256 submittedAmount;
        for (uint256 i = 0; i < metadata.pathCount; ++i) {
            if (cursor > route.length || route.length - cursor < 18) {
                revert InvalidCompactRoute();
            }
            uint256 nodeCount = _readUint16(route, cursor);
            uint256 pathAmount = _readUint128(route, cursor + 2);
            if (nodeCount < 2 || nodeCount - 1 > maxHops) {
                revert InvalidPathLength();
            }
            if (pathAmount == 0) {
                revert InvalidRouteValue();
            }
            uint256 nodesOffset = cursor + 18;
            uint256 nodesLength = nodeCount * 8;
            if (nodesOffset > route.length || route.length - nodesOffset < nodesLength) {
                revert InvalidCompactRoute();
            }
            if (
                _readUint64(route, nodesOffset) != metadata.senderAgent
                    || _readUint64(route, nodesOffset + (nodeCount - 1) * 8)
                        != metadata.receiverAgent
            ) {
                revert InvalidPathEndpoints();
            }
            pathNodeOffsets[i] = nodesOffset;
            pathNodeCounts[i] = nodeCount;
            pathAmounts[i] = pathAmount;
            submittedAmount += pathAmount;
            metadata.totalSegments += nodeCount - 1;
            metadata.totalNodes += nodeCount;
            cursor = nodesOffset + nodesLength;
        }
        if (submittedAmount != metadata.amount) {
            revert InvalidRouteValue();
        }
        if (cursor > route.length || route.length - cursor < 2) {
            revert InvalidCompactRoute();
        }

        metadata.edgeTableOffset = cursor;
        metadata.uniqueEdgeCount = _readUint16(route, cursor);
        if (
            metadata.uniqueEdgeCount == 0 || metadata.uniqueEdgeCount > metadata.totalSegments
                || metadata.uniqueEdgeCount > maxUniqueEdges
        ) {
            revert InvalidWitnessShape();
        }
        metadata.edgeRecordsOffset = cursor + 2;
        uint256 edgeTableLength = metadata.uniqueEdgeCount * 32;
        if (
            metadata.edgeRecordsOffset > route.length
                || route.length - metadata.edgeRecordsOffset < edgeTableLength
        ) {
            revert InvalidCompactRoute();
        }
        metadata.edgeIndicesOffset = metadata.edgeRecordsOffset + edgeTableLength;
        uint256 edgeIndicesLength = metadata.totalSegments * 2;
        if (
            metadata.edgeIndicesOffset > route.length
                || route.length - metadata.edgeIndicesOffset < edgeIndicesLength
        ) {
            revert InvalidCompactRoute();
        }
        metadata.nodeOrderOffset = metadata.edgeIndicesOffset + edgeIndicesLength;
        uint256 nodeOrderLength = metadata.totalNodes * 2;
        if (
            metadata.nodeOrderOffset > route.length
                || route.length - metadata.nodeOrderOffset != nodeOrderLength
        ) {
            revert InvalidCompactRoute();
        }
    }

    function _validateCompactRoute(
        bytes calldata route,
        CompactRouteMetadata memory metadata,
        uint256[] memory pathNodeOffsets,
        uint256[] memory pathNodeCounts,
        uint256[] memory pathAmounts
    ) private view {
        uint256[] memory computedLoads = new uint256[](metadata.uniqueEdgeCount);
        uint256 previousFrom;
        uint256 previousTo;
        for (uint256 i = 0; i < metadata.uniqueEdgeCount; ++i) {
            uint256 offset = metadata.edgeRecordsOffset + i * 32;
            uint256 fromAgent = _readUint64(route, offset);
            uint256 toAgent = _readUint64(route, offset + 8);
            uint256 loadAmount = _readUint128(route, offset + 16);
            if (loadAmount == 0) {
                revert InvalidAggregateLoad();
            }
            if (
                i != 0
                    && (fromAgent < previousFrom
                        || (fromAgent == previousFrom && toAgent <= previousTo))
            ) {
                revert NonCanonicalEdgeTable();
            }
            previousFrom = fromAgent;
            previousTo = toAgent;
        }

        uint256 edgeCursor = metadata.edgeIndicesOffset;
        uint256 nodeOrderCursor = metadata.nodeOrderOffset;
        for (uint256 i = 0; i < metadata.pathCount; ++i) {
            uint256 nodeCount = pathNodeCounts[i];
            uint256 nodesOffset = pathNodeOffsets[i];
            uint256 previousNode;
            for (uint256 j = 0; j < nodeCount; ++j) {
                uint256 localPosition = _readUint16(route, nodeOrderCursor);
                nodeOrderCursor += 2;
                if (localPosition >= nodeCount) {
                    revert InvalidNodeOrder();
                }
                uint256 node = _readUint64(route, nodesOffset + localPosition * 8);
                _requireRegisteredAgent(node);
                if (j != 0) {
                    if (node == previousNode) {
                        revert PathNotSimple();
                    }
                    if (node < previousNode) {
                        revert InvalidNodeOrder();
                    }
                }
                previousNode = node;
            }

            for (uint256 j = 1; j < nodeCount; ++j) {
                uint256 edgeIndex = _readUint16(route, edgeCursor);
                edgeCursor += 2;
                if (edgeIndex >= metadata.uniqueEdgeCount) {
                    revert InvalidEdgeIndex();
                }
                uint256 loadOffset = metadata.edgeRecordsOffset + edgeIndex * 32;
                if (
                    _readUint64(route, loadOffset) != _readUint64(route, nodesOffset + (j - 1) * 8)
                        || _readUint64(route, loadOffset + 8)
                            != _readUint64(route, nodesOffset + j * 8)
                ) {
                    revert InvalidEdgeIndex();
                }
                computedLoads[edgeIndex] += pathAmounts[i];
            }
        }

        for (uint256 i = 0; i < metadata.uniqueEdgeCount; ++i) {
            if (computedLoads[i] != _readUint128(route, metadata.edgeRecordsOffset + i * 32 + 16)) {
                revert InvalidAggregateLoad();
            }
        }
    }

    function _validatePathHeaders(uint256 senderAgent, uint256 receiverAgent, Path[] calldata paths)
        private
        view
        returns (uint256 totalSegments, uint256 totalNodes, uint256 submittedAmount)
    {
        for (uint256 i = 0; i < paths.length; ++i) {
            Path calldata path = paths[i];
            uint256 nodeCount = path.nodes.length;
            if (nodeCount < 2 || nodeCount - 1 > maxHops) {
                revert InvalidPathLength();
            }
            if (path.nodes[0] != senderAgent || path.nodes[nodeCount - 1] != receiverAgent) {
                revert InvalidPathEndpoints();
            }
            if (path.amount == 0) {
                revert InvalidRouteValue();
            }
            if (path.amount > type(uint128).max) {
                revert ValueOutOfRange();
            }
            submittedAmount += path.amount;
            totalSegments += nodeCount - 1;
            totalNodes += nodeCount;
        }
    }

    function _validateWitnessShape(
        RouteWitness calldata witness,
        uint256 totalSegments,
        uint256 totalNodes
    ) private view {
        uint256 uniqueEdgeCount = witness.edgeLoads.length;
        if (uniqueEdgeCount > maxUniqueEdges) {
            revert UniqueEdgeLimitExceeded();
        }
        if (
            uniqueEdgeCount == 0 || uniqueEdgeCount > totalSegments
                || witness.edgeIndices.length != totalSegments
                || witness.nodeOrder.length != totalNodes
        ) {
            revert InvalidWitnessShape();
        }
    }

    function _validateCanonicalWitness(Path[] calldata paths, RouteWitness calldata witness)
        private
        view
    {
        uint256 uniqueEdgeCount = witness.edgeLoads.length;
        uint256[] memory computedLoads = new uint256[](uniqueEdgeCount);

        for (uint256 i = 0; i < uniqueEdgeCount; ++i) {
            EdgeLoad calldata load = witness.edgeLoads[i];
            if (load.amount == 0) {
                revert InvalidAggregateLoad();
            }
            if (
                load.fromAgent > type(uint64).max || load.toAgent > type(uint64).max
                    || load.amount > type(uint128).max
            ) {
                revert ValueOutOfRange();
            }
            if (i != 0) {
                EdgeLoad calldata previous = witness.edgeLoads[i - 1];
                if (
                    load.fromAgent < previous.fromAgent
                        || (load.fromAgent == previous.fromAgent
                            && load.toAgent <= previous.toAgent)
                ) {
                    revert NonCanonicalEdgeTable();
                }
            }
        }

        uint256 edgeCursor;
        uint256 nodeOrderCursor;
        for (uint256 i = 0; i < paths.length; ++i) {
            Path calldata path = paths[i];
            uint256 nodeCount = path.nodes.length;
            uint256 previousNode;
            for (uint256 j = 0; j < nodeCount; ++j) {
                uint256 localPosition = witness.nodeOrder[nodeOrderCursor++];
                if (localPosition >= nodeCount) {
                    revert InvalidNodeOrder();
                }
                uint256 node = path.nodes[localPosition];
                _requireRegisteredAgent(node);
                if (j != 0) {
                    if (node == previousNode) {
                        revert PathNotSimple();
                    }
                    if (node < previousNode) {
                        revert InvalidNodeOrder();
                    }
                }
                previousNode = node;
            }

            for (uint256 j = 1; j < nodeCount; ++j) {
                uint256 edgeIndex = witness.edgeIndices[edgeCursor++];
                if (edgeIndex >= uniqueEdgeCount) {
                    revert InvalidEdgeIndex();
                }
                EdgeLoad calldata load = witness.edgeLoads[edgeIndex];
                if (load.fromAgent != path.nodes[j - 1] || load.toAgent != path.nodes[j]) {
                    revert InvalidEdgeIndex();
                }
                computedLoads[edgeIndex] += path.amount;
            }
        }

        for (uint256 i = 0; i < uniqueEdgeCount; ++i) {
            EdgeLoad calldata load = witness.edgeLoads[i];
            if (computedLoads[i] != load.amount) {
                revert InvalidAggregateLoad();
            }
        }
    }

    function _validatePackedWitness(
        Path[] calldata paths,
        PackedRouteWitness calldata witness,
        uint256 totalSegments,
        uint256 totalNodes
    ) private view {
        uint256 uniqueEdgeCount = witness.edgeLoads.length;
        if (
            uniqueEdgeCount == 0 || uniqueEdgeCount > totalSegments
                || uniqueEdgeCount > maxUniqueEdges
                || uniqueEdgeCount > uint256(type(uint16).max) + 1
                || totalSegments > type(uint256).max / 2 || totalNodes > type(uint256).max / 2
                || witness.edgeIndices.length != totalSegments * 2
                || witness.nodeOrder.length != totalNodes * 2
        ) {
            revert InvalidWitnessShape();
        }

        for (uint256 i = 0; i < uniqueEdgeCount; ++i) {
            EdgeLoad calldata load = witness.edgeLoads[i];
            if (load.amount == 0) {
                revert InvalidAggregateLoad();
            }
            if (
                load.fromAgent > type(uint64).max || load.toAgent > type(uint64).max
                    || load.amount > type(uint128).max
            ) {
                revert ValueOutOfRange();
            }
            if (i != 0) {
                EdgeLoad calldata previous = witness.edgeLoads[i - 1];
                if (
                    load.fromAgent < previous.fromAgent
                        || (load.fromAgent == previous.fromAgent
                            && load.toAgent <= previous.toAgent)
                ) {
                    revert NonCanonicalEdgeTable();
                }
            }
        }

        uint256 edgeCursor;
        uint256 nodeOrderCursor;
        uint256[] memory computedLoads = new uint256[](uniqueEdgeCount);
        for (uint256 i = 0; i < paths.length; ++i) {
            Path calldata path = paths[i];
            uint256 nodeCount = path.nodes.length;
            uint256 previousNode;
            if (nodeCount > uint256(type(uint16).max) + 1) {
                revert InvalidPathLength();
            }
            for (uint256 j = 0; j < nodeCount; ++j) {
                uint256 localPosition = _readPackedUint16(witness.nodeOrder, nodeOrderCursor++);
                if (localPosition >= nodeCount) {
                    revert InvalidNodeOrder();
                }
                uint256 node = path.nodes[localPosition];
                _requireRegisteredAgent(node);
                if (j != 0) {
                    if (node == previousNode) {
                        revert PathNotSimple();
                    }
                    if (node < previousNode) {
                        revert InvalidNodeOrder();
                    }
                }
                previousNode = node;
            }

            for (uint256 j = 1; j < nodeCount; ++j) {
                uint256 edgeIndex = _readPackedUint16(witness.edgeIndices, edgeCursor++);
                if (edgeIndex >= uniqueEdgeCount) {
                    revert InvalidEdgeIndex();
                }
                EdgeLoad calldata load = witness.edgeLoads[edgeIndex];
                if (load.fromAgent != path.nodes[j - 1] || load.toAgent != path.nodes[j]) {
                    revert InvalidEdgeIndex();
                }
                computedLoads[edgeIndex] += path.amount;
            }
        }

        for (uint256 i = 0; i < uniqueEdgeCount; ++i) {
            if (computedLoads[i] != witness.edgeLoads[i].amount) {
                revert InvalidAggregateLoad();
            }
        }
    }

    function _readPackedUint16(bytes calldata data, uint256 index)
        private
        pure
        returns (uint256 value)
    {
        uint256 offset = index * 2;
        assembly {
            value := shr(240, calldataload(add(data.offset, offset)))
        }
    }

    function _nextTransactionId() private returns (uint256 transactionId) {
        transactionId = nextTransactionId;
        if (transactionId > type(uint64).max) {
            revert ValueOutOfRange();
        }
        nextTransactionId = transactionId + 1;
    }

    function _storeReceipt(
        uint256 transactionId,
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        uint256 uniqueEdgeCount,
        bytes memory loadWitness
    ) private returns (uint256 deadline) {
        bytes32 routeCommitment = _routeCommitmentMemory(transactionId, loadWitness);
        return _writeReceipt(
            transactionId,
            senderAgent,
            receiverAgent,
            amount,
            uniqueEdgeCount,
            routeCommitment,
            ReceiptKind.Routed,
            false,
            0
        );
    }

    function _storeReceiptCalldata(
        uint256 transactionId,
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        uint256 uniqueEdgeCount,
        bytes calldata loadWitness
    ) private returns (uint256 deadline) {
        bytes32 routeCommitment = _routeCommitmentCalldata(transactionId, loadWitness);
        return _writeReceipt(
            transactionId,
            senderAgent,
            receiverAgent,
            amount,
            uniqueEdgeCount,
            routeCommitment,
            ReceiptKind.Routed,
            false,
            0
        );
    }

    function _storeBaselineReceipt(
        uint256 transactionId,
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        uint256 uniqueEdgeCount
    ) private returns (uint256 deadline) {
        return _writeReceipt(
            transactionId,
            senderAgent,
            receiverAgent,
            amount,
            uniqueEdgeCount,
            bytes32(0),
            ReceiptKind.Routed,
            true,
            0
        );
    }

    function _writeReceipt(
        uint256 transactionId,
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        uint256 uniqueEdgeCount,
        bytes32 routeCommitment,
        ReceiptKind kind,
        bool storesLoads,
        uint256 trustRootAgent
    ) private returns (uint256 deadline) {
        deadline = block.timestamp + feedbackTimeout;
        if (
            senderAgent > type(uint64).max || receiverAgent > type(uint64).max
                || trustRootAgent > type(uint64).max
                || amount > type(uint128).max || uniqueEdgeCount > type(uint16).max
                || deadline > type(uint64).max
        ) {
            revert ValueOutOfRange();
        }
        packedReceipts[transactionId] = PackedReceipt({
            routeCommitment: routeCommitment,
            amount: uint128(amount),
            senderAgent: uint64(senderAgent),
            receiverAgent: uint64(receiverAgent),
            trustRootAgent: uint64(trustRootAgent),
            deadline: uint64(deadline),
            uniqueEdgeCount: uint16(uniqueEdgeCount),
            flags: RECEIPT_EXISTS | (kind == ReceiptKind.Seed ? RECEIPT_SEED : 0)
                | (storesLoads ? RECEIPT_STORED_LOADS : 0)
        });
        if (kind == ReceiptKind.Routed) {
            emit RouteCommitted(transactionId, routeCommitment);
        }
    }

    function _persistReceiptLoad(
        uint256 transactionId,
        uint256 fromAgent,
        uint256 toAgent,
        uint256 amount
    ) private {
        storedReceiptLoads[transactionId].push(
            StoredReceiptLoad({
                fromAgent: uint64(fromAgent), toAgent: uint64(toAgent), amount: uint128(amount)
            })
        );
    }

    function _encodeCalldataLoads(EdgeLoad[] calldata loads)
        private
        pure
        returns (bytes memory encoded)
    {
        uint256 count = loads.length;
        encoded = new bytes(2 + count * 32);
        assembly {
            mstore(add(encoded, 32), shl(240, count))
        }
        for (uint256 i = 0; i < count; ++i) {
            EdgeLoad calldata load = loads[i];
            _writeLoad(encoded, i, load.fromAgent, load.toAgent, load.amount);
        }
    }

    function _encodeMemoryLoads(EdgeLoad[] memory loads)
        private
        pure
        returns (bytes memory encoded)
    {
        uint256 count = loads.length;
        encoded = new bytes(2 + count * 32);
        assembly {
            mstore(add(encoded, 32), shl(240, count))
        }
        for (uint256 i = 0; i < count; ++i) {
            EdgeLoad memory load = loads[i];
            _writeLoad(encoded, i, load.fromAgent, load.toAgent, load.amount);
        }
    }

    function _writeLoad(
        bytes memory encoded,
        uint256 index,
        uint256 fromAgent,
        uint256 toAgent,
        uint256 amount
    ) private pure {
        uint256 offset = 34 + index * 32;
        assembly {
            mstore(add(encoded, offset), shl(192, fromAgent))
            mstore(add(add(encoded, offset), 8), shl(192, toAgent))
            mstore(add(add(encoded, offset), 16), shl(128, amount))
        }
    }

    function _routeCommitmentMemory(uint256 transactionId, bytes memory loadWitness)
        private
        view
        returns (bytes32)
    {
        return keccak256(
            abi.encode(
                ROUTE_COMMITMENT_DOMAIN,
                block.chainid,
                address(this),
                transactionId,
                ReceiptKind.Routed,
                keccak256(loadWitness)
            )
        );
    }

    function _routeCommitmentCalldata(uint256 transactionId, bytes calldata loadWitness)
        private
        view
        returns (bytes32)
    {
        return keccak256(
            abi.encode(
                ROUTE_COMMITMENT_DOMAIN,
                block.chainid,
                address(this),
                transactionId,
                ReceiptKind.Routed,
                keccak256(loadWitness)
            )
        );
    }

    function _requireReceiptWitness(
        uint256 transactionId,
        PackedReceipt storage receipt,
        bytes calldata loadWitness
    ) private view {
        if (loadWitness.length < 2) {
            revert InvalidReceiptWitness();
        }
        uint256 count = _readUint16(loadWitness, 0);
        if (
            count != uint256(receipt.uniqueEdgeCount) || loadWitness.length != 2 + count * 32
                || _routeCommitmentCalldata(transactionId, loadWitness) != receipt.routeCommitment
        ) {
            revert InvalidReceiptWitness();
        }
    }

    function _readUint16(bytes calldata data, uint256 offset) private pure returns (uint256 value) {
        assembly {
            value := shr(240, calldataload(add(data.offset, offset)))
        }
    }

    function _readUint64(bytes calldata data, uint256 offset) private pure returns (uint256 value) {
        assembly {
            value := shr(192, calldataload(add(data.offset, offset)))
        }
    }

    function _readUint128(bytes calldata data, uint256 offset)
        private
        pure
        returns (uint256 value)
    {
        assembly {
            value := shr(128, calldataload(add(data.offset, offset)))
        }
    }

    function _validateQuadraticPaths(Path[] calldata paths, uint256 totalSegments)
        private
        view
        returns (EdgeLoad[] memory loads)
    {
        loads = new EdgeLoad[](totalSegments);
        uint256 uniqueEdgeCount;
        for (uint256 i = 0; i < paths.length; ++i) {
            Path calldata path = paths[i];
            uint256 nodeCount = path.nodes.length;
            for (uint256 j = 0; j < nodeCount; ++j) {
                uint256 node = path.nodes[j];
                _requireRegisteredAgent(node);
                for (uint256 k = 0; k < j; ++k) {
                    if (path.nodes[k] == node) {
                        revert PathNotSimple();
                    }
                }
            }

            for (uint256 j = 1; j < nodeCount; ++j) {
                uint256 fromAgent = path.nodes[j - 1];
                uint256 toAgent = path.nodes[j];
                bool found;
                for (uint256 k = 0; k < uniqueEdgeCount; ++k) {
                    if (loads[k].fromAgent == fromAgent && loads[k].toAgent == toAgent) {
                        loads[k].amount += path.amount;
                        found = true;
                        break;
                    }
                }
                if (!found) {
                    if (uniqueEdgeCount >= maxUniqueEdges) {
                        revert UniqueEdgeLimitExceeded();
                    }
                    loads[uniqueEdgeCount] =
                        EdgeLoad({ fromAgent: fromAgent, toAgent: toAgent, amount: path.amount });
                    ++uniqueEdgeCount;
                }
            }
        }

        for (uint256 i = 1; i < uniqueEdgeCount; ++i) {
            EdgeLoad memory key = loads[i];
            uint256 j = i;
            while (
                j != 0
                    && (key.fromAgent < loads[j - 1].fromAgent
                        || (key.fromAgent == loads[j - 1].fromAgent
                            && key.toAgent < loads[j - 1].toAgent))
            ) {
                loads[j] = loads[j - 1];
                --j;
            }
            loads[j] = key;
        }

        assembly {
            mstore(loads, uniqueEdgeCount)
        }
    }

    function _applySenderResolution(
        uint256 transactionId,
        PackedReceipt storage receipt,
        FeedbackScore score,
        EdgeUpdateKind updateKind,
        bytes calldata loadWitness
    ) private {
        if (_receiptKind(receipt) == ReceiptKind.Seed) {
            if (loadWitness.length != 0) {
                revert UnexpectedReceiptWitness();
            }
            uint256 senderAgent = uint256(receipt.senderAgent);
            uint256 receiverAgent = uint256(receipt.receiverAgent);
            uint256 trustRootAgent = uint256(receipt.trustRootAgent);
            uint256 amount = uint256(receipt.amount);
            EdgeState storage rootEdge = edgeStates[trustRootAgent][receiverAgent];
            if (rootEdge.reserved < amount || rootEdge.total < rootEdge.reserved) {
                revert ReservationInvariant();
            }
            rootEdge.reserved -= amount;
            if (score == FeedbackScore.Negative) {
                rootEdge.total -= amount;
            }
            _emitEdgeState(trustRootAgent, receiverAgent, updateKind, transactionId);
            if (score == FeedbackScore.Positive) {
                EdgeState storage directEdge = edgeStates[senderAgent][receiverAgent];
                directEdge.exists = true;
                directEdge.total += amount;
                _emitEdgeState(senderAgent, receiverAgent, updateKind, transactionId);
            }
            return;
        }

        uint256 count = uint256(receipt.uniqueEdgeCount);
        if (_receiptFlag(receipt, RECEIPT_STORED_LOADS)) {
            StoredReceiptLoad[] storage loads = storedReceiptLoads[transactionId];
            if (loads.length != count) {
                revert ReservationInvariant();
            }
            for (uint256 i = 0; i < count; ++i) {
                StoredReceiptLoad storage load = loads[i];
                _applyRoutedSenderLoad(
                    transactionId,
                    uint256(load.fromAgent),
                    uint256(load.toAgent),
                    uint256(load.amount),
                    score,
                    updateKind
                );
            }
        } else {
            _requireReceiptWitness(transactionId, receipt, loadWitness);
            uint256 cursor = 2;
            for (uint256 i = 0; i < count; ++i) {
                uint256 fromAgent = _readUint64(loadWitness, cursor);
                uint256 toAgent = _readUint64(loadWitness, cursor + 8);
                uint256 loadAmount = _readUint128(loadWitness, cursor + 16);
                cursor += 32;
                _applyRoutedSenderLoad(
                    transactionId, fromAgent, toAgent, loadAmount, score, updateKind
                );
            }
        }

        if (score == FeedbackScore.Positive) {
            uint256 senderAgent = uint256(receipt.senderAgent);
            uint256 receiverAgent = uint256(receipt.receiverAgent);
            EdgeState storage directEdge = edgeStates[senderAgent][receiverAgent];
            directEdge.exists = true;
            directEdge.total += uint256(receipt.amount);
            _emitEdgeState(senderAgent, receiverAgent, updateKind, transactionId);
        }
    }

    function _applyRoutedSenderLoad(
        uint256 transactionId,
        uint256 fromAgent,
        uint256 toAgent,
        uint256 loadAmount,
        FeedbackScore score,
        EdgeUpdateKind updateKind
    ) private {
        EdgeState storage edge = edgeStates[fromAgent][toAgent];
        if (edge.reserved < loadAmount) {
            revert ReservationInvariant();
        }
        edge.reserved -= loadAmount;
        if (score == FeedbackScore.Negative) {
            edge.total -= loadAmount;
        }
        _emitEdgeState(fromAgent, toAgent, updateKind, transactionId);
    }

    function _applyReceiverResolution(
        uint256 transactionId,
        PackedReceipt storage receipt,
        FeedbackScore score
    ) private {
        if (score != FeedbackScore.Negative) {
            return;
        }

        uint256 receiverAgent = uint256(receipt.receiverAgent);
        uint256 senderAgent = uint256(receipt.senderAgent);
        EdgeState storage reverseEdge = edgeStates[receiverAgent][senderAgent];
        if (!reverseEdge.exists) {
            return;
        }
        uint256 available = reverseEdge.total - reverseEdge.reserved;
        uint256 receiptAmount = uint256(receipt.amount);
        uint256 reduction = receiptAmount < available ? receiptAmount : available;
        reverseEdge.total -= reduction;
        _emitEdgeState(receiverAgent, senderAgent, EdgeUpdateKind.ReceiverFeedback, transactionId);
    }

    function _finalizeReceiptIfComplete(uint256 transactionId, PackedReceipt storage receipt)
        private
    {
        if (
            !_receiptFlag(receipt, RECEIPT_SENDER_RESOLVED)
                || !_receiptFlag(receipt, RECEIPT_RECEIVER_RESOLVED)
        ) {
            return;
        }
        receipt.flags |= RECEIPT_FINALIZED;
        if (_receiptFlag(receipt, RECEIPT_STORED_LOADS)) {
            delete storedReceiptLoads[transactionId];
        }
        emit ReceiptFinalized(transactionId);
    }

    function _requireOpenReceipt(uint256 transactionId)
        private
        view
        returns (PackedReceipt storage receipt)
    {
        receipt = packedReceipts[transactionId];
        if (!_receiptFlag(receipt, RECEIPT_EXISTS) || _receiptFlag(receipt, RECEIPT_FINALIZED)) {
            revert ReceiptMissing();
        }
    }

    function _receiptFlag(PackedReceipt storage receipt, uint8 flag) private view returns (bool) {
        return receipt.flags & flag != 0;
    }

    function _receiptKind(PackedReceipt storage receipt) private view returns (ReceiptKind) {
        return _receiptFlag(receipt, RECEIPT_SEED) ? ReceiptKind.Seed : ReceiptKind.Routed;
    }

    function _requireRegisteredAgent(uint256 agentId) private view {
        if (!agents[agentId].exists) {
            revert InvalidAgent();
        }
    }

    function _requireAgentOwner(uint256 agentId, address caller) private view {
        _requireRegisteredAgent(agentId);
        if (agents[agentId].owner != caller) {
            revert Unauthorized();
        }
    }

    function _emitEdgeState(
        uint256 fromAgent,
        uint256 toAgent,
        EdgeUpdateKind kind,
        uint256 referenceId
    ) private {
        EdgeState storage edge = edgeStates[fromAgent][toAgent];
        emit EdgeStateUpdated(
            fromAgent,
            toAgent,
            edge.total - edge.reserved,
            edge.reserved,
            edge.total,
            kind,
            referenceId
        );
    }

    function _safeTransferFrom(address from, address to, uint256 amount) private {
        (bool success, bytes memory returnData) =
            address(assetToken).call(abi.encodeCall(IERC20Minimal.transferFrom, (from, to, amount)));
        if (
            !success
                || (returnData.length != 0
                    && (returnData.length < 32 || !abi.decode(returnData, (bool))))
        ) {
            revert TokenTransferFailed();
        }
    }
}
