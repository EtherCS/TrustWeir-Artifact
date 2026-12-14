// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import { MockERC20 } from "../src/MockERC20.sol";
import { TrustRep } from "../src/TrustRep.sol";
import { TestBase } from "./TestBase.sol";

abstract contract TrustRepFixture is TestBase {
    uint256 internal constant T_FB = 7 days;
    uint256 internal constant H_MAX = 3;
    uint256 internal constant K_MAX = 2;
    uint256 internal constant U_MAX = H_MAX * K_MAX;
    uint256 internal constant USER_FUNDS = 1_000_000 ether;
    uint256 internal constant ROOT_CAPACITY = 1_000_000 ether;

    address internal constant ALICE = address(0xA11CE);
    address internal constant BOB = address(0xB0B);
    address internal constant CAROL = address(0xCA401);
    address internal constant DAVE = address(0xDA7E);
    address internal constant ERIN = address(0xE111);
    address internal constant FINALIZER = address(0xF1A1);

    MockERC20 internal token;
    TrustRep internal trustRep;

    uint256 internal aliceAgent;
    uint256 internal bobAgent;
    uint256 internal carolAgent;
    uint256 internal daveAgent;
    uint256 internal erinAgent;
    mapping(uint256 transactionId => bytes witness) internal receiptWitnesses;

    struct EdgeSnapshot {
        uint256 available;
        uint256 reserved;
        uint256 total;
        bool exists;
    }

    function setUp() public virtual {
        token = new MockERC20(address(this), 10_000_000 ether);
        trustRep = new TrustRep(address(token), T_FB, H_MAX, K_MAX, U_MAX);

        _fundAndApprove(ALICE);
        _fundAndApprove(BOB);
        _fundAndApprove(CAROL);
        _fundAndApprove(DAVE);
        _fundAndApprove(ERIN);

        aliceAgent = _register(ALICE, "ipfs://alice");
        bobAgent = _register(BOB, "ipfs://bob");
        carolAgent = _register(CAROL, "ipfs://carol");
        daveAgent = _register(DAVE, "ipfs://dave");
        erinAgent = _register(ERIN, "ipfs://erin");

        uint256[] memory roots = new uint256[](4);
        uint256[] memory providers = new uint256[](4);
        uint256[] memory capacities = new uint256[](4);
        for (uint256 i = 0; i < roots.length; ++i) {
            roots[i] = erinAgent;
            capacities[i] = ROOT_CAPACITY;
        }
        providers[0] = aliceAgent;
        providers[1] = bobAgent;
        providers[2] = carolAgent;
        providers[3] = daveAgent;
        trustRep.initializeTrustRoots(roots, providers, capacities);
    }

    function _fundAndApprove(address account) internal {
        assertTrue(token.transfer(account, USER_FUNDS), "fund user");
        vm.prank(account);
        assertTrue(token.approve(address(trustRep), type(uint256).max), "approve TrustRep");
    }

    function _register(address owner, string memory metadataURI)
        internal
        returns (uint256 agentId)
    {
        vm.prank(owner);
        agentId = trustRep.register(metadataURI);
    }

    function _activateEdge(address owner, uint256 fromAgent, uint256 toAgent, uint256 amount)
        internal
    {
        vm.prank(owner);
        uint256 transactionId = trustRep.seedPay(fromAgent, erinAgent, toAgent, amount);
        vm.prank(owner);
        trustRep.feedback(
            transactionId, TrustRep.FeedbackRole.Sender, TrustRep.FeedbackScore.Positive, ""
        );
    }

    function _edge(uint256 fromAgent, uint256 toAgent)
        internal
        view
        returns (EdgeSnapshot memory snapshot)
    {
        (snapshot.available, snapshot.reserved, snapshot.total, snapshot.exists) =
            trustRep.getEdge(fromAgent, toAgent);
    }

    function _singlePath(uint256[] memory nodes, uint256 amount)
        internal
        pure
        returns (TrustRep.Path[] memory paths)
    {
        paths = new TrustRep.Path[](1);
        paths[0] = TrustRep.Path({ nodes: nodes, amount: amount });
    }

    function _transact(
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        TrustRep.Path[] memory paths
    ) internal returns (uint256 transactionId) {
        TrustRep.RouteWitness memory witness = _canonicalWitness(paths);
        transactionId = trustRep.transact(senderAgent, receiverAgent, amount, paths, witness);
        receiptWitnesses[transactionId] = _loadWitness(witness.edgeLoads);
    }

    function _transactQuadratic(
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        TrustRep.Path[] memory paths
    ) internal returns (uint256 transactionId) {
        transactionId = trustRep.transactQuadratic(senderAgent, receiverAgent, amount, paths);
        receiptWitnesses[transactionId] = _loadWitness(_canonicalWitness(paths).edgeLoads);
    }

    function _transactCanonicalStore(
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        TrustRep.Path[] memory paths
    ) internal returns (uint256 transactionId) {
        transactionId = trustRep.transactCanonicalStore(
            senderAgent, receiverAgent, amount, paths, _canonicalWitness(paths)
        );
    }

    function _transactQuadraticStore(
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        TrustRep.Path[] memory paths
    ) internal returns (uint256 transactionId) {
        transactionId = trustRep.transactQuadraticStore(senderAgent, receiverAgent, amount, paths);
    }

    function _loadWitness(TrustRep.EdgeLoad[] memory loads)
        internal
        pure
        returns (bytes memory encoded)
    {
        encoded = abi.encodePacked(uint16(loads.length));
        for (uint256 i = 0; i < loads.length; ++i) {
            encoded = bytes.concat(
                encoded,
                abi.encodePacked(
                    uint64(loads[i].fromAgent), uint64(loads[i].toAgent), uint128(loads[i].amount)
                )
            );
        }
    }

    function _submitSenderFeedback(uint256 transactionId, TrustRep.FeedbackScore score) internal {
        trustRep.feedback(
            transactionId, TrustRep.FeedbackRole.Sender, score, receiptWitnesses[transactionId]
        );
    }

    function _resolve(uint256 transactionId) internal {
        trustRep.resolve(
            transactionId, TrustRep.FeedbackRole.Sender, receiptWitnesses[transactionId]
        );
        trustRep.resolve(transactionId, TrustRep.FeedbackRole.Receiver, "");
    }

    function _resolveBatch(uint256[] memory transactionIds) internal {
        uint256 resolutionCount = transactionIds.length * 2;
        uint256[] memory expandedIds = new uint256[](resolutionCount);
        TrustRep.FeedbackRole[] memory roles = new TrustRep.FeedbackRole[](resolutionCount);
        bytes[] memory witnesses = new bytes[](resolutionCount);
        for (uint256 i = 0; i < transactionIds.length; ++i) {
            expandedIds[i * 2] = transactionIds[i];
            roles[i * 2] = TrustRep.FeedbackRole.Sender;
            witnesses[i * 2] = receiptWitnesses[transactionIds[i]];
            expandedIds[i * 2 + 1] = transactionIds[i];
            roles[i * 2 + 1] = TrustRep.FeedbackRole.Receiver;
        }
        trustRep.resolveBatch(expandedIds, roles, witnesses);
    }

    function _emptyWitness() internal pure returns (TrustRep.RouteWitness memory witness) {
        witness = TrustRep.RouteWitness({
            edgeLoads: new TrustRep.EdgeLoad[](0),
            edgeIndices: new uint256[](0),
            nodeOrder: new uint256[](0)
        });
    }

    function _canonicalWitness(TrustRep.Path[] memory paths)
        internal
        pure
        returns (TrustRep.RouteWitness memory witness)
    {
        (uint256 totalSegments, uint256 totalNodes) = _routeDimensions(paths);
        TrustRep.EdgeLoad[] memory canonicalLoads = _canonicalLoads(paths, totalSegments);
        witness = TrustRep.RouteWitness({
            edgeLoads: canonicalLoads,
            edgeIndices: _canonicalEdgeIndices(paths, canonicalLoads, totalSegments),
            nodeOrder: _canonicalNodeOrder(paths, totalNodes)
        });
    }

    function _packedWitness(TrustRep.Path[] memory paths)
        internal
        pure
        returns (TrustRep.PackedRouteWitness memory witness)
    {
        TrustRep.RouteWitness memory canonical = _canonicalWitness(paths);
        witness.edgeLoads = canonical.edgeLoads;
        witness.edgeIndices = _packUint16(canonical.edgeIndices);
        witness.nodeOrder = _packUint16(canonical.nodeOrder);
    }

    function _packUint16(uint256[] memory values) private pure returns (bytes memory packed) {
        packed = new bytes(values.length * 2);
        for (uint256 i = 0; i < values.length; ++i) {
            if (values[i] > type(uint16).max) {
                revert("test value exceeds uint16");
            }
            packed[2 * i] = bytes1(uint8(values[i] >> 8));
            packed[2 * i + 1] = bytes1(uint8(values[i]));
        }
    }

    function _compactRoute(
        uint256 senderAgent,
        uint256 receiverAgent,
        uint256 amount,
        TrustRep.Path[] memory paths
    ) internal pure returns (bytes memory route) {
        TrustRep.RouteWitness memory witness = _canonicalWitness(paths);
        route = abi.encodePacked(
            uint8(1),
            uint64(senderAgent),
            uint64(receiverAgent),
            uint128(amount),
            uint16(paths.length)
        );
        for (uint256 i = 0; i < paths.length; ++i) {
            route = bytes.concat(
                route, abi.encodePacked(uint16(paths[i].nodes.length), uint128(paths[i].amount))
            );
            for (uint256 j = 0; j < paths[i].nodes.length; ++j) {
                route = bytes.concat(route, abi.encodePacked(uint64(paths[i].nodes[j])));
            }
        }
        route = bytes.concat(route, _loadWitness(witness.edgeLoads));
        for (uint256 i = 0; i < witness.edgeIndices.length; ++i) {
            route = bytes.concat(route, abi.encodePacked(uint16(witness.edgeIndices[i])));
        }
        for (uint256 i = 0; i < witness.nodeOrder.length; ++i) {
            route = bytes.concat(route, abi.encodePacked(uint16(witness.nodeOrder[i])));
        }
    }

    function _routeDimensions(TrustRep.Path[] memory paths)
        private
        pure
        returns (uint256 totalSegments, uint256 totalNodes)
    {
        for (uint256 i = 0; i < paths.length; ++i) {
            totalSegments += paths[i].nodes.length - 1;
            totalNodes += paths[i].nodes.length;
        }
    }

    function _canonicalLoads(TrustRep.Path[] memory paths, uint256 totalSegments)
        private
        pure
        returns (TrustRep.EdgeLoad[] memory canonicalLoads)
    {
        TrustRep.EdgeLoad[] memory workingLoads = new TrustRep.EdgeLoad[](totalSegments);
        uint256 uniqueEdgeCount;
        for (uint256 i = 0; i < paths.length; ++i) {
            TrustRep.Path memory path = paths[i];
            for (uint256 j = 1; j < path.nodes.length; ++j) {
                bool found;
                for (uint256 k = 0; k < uniqueEdgeCount; ++k) {
                    if (
                        workingLoads[k].fromAgent == path.nodes[j - 1]
                            && workingLoads[k].toAgent == path.nodes[j]
                    ) {
                        workingLoads[k].amount += path.amount;
                        found = true;
                        break;
                    }
                }
                if (!found) {
                    workingLoads[uniqueEdgeCount++] = TrustRep.EdgeLoad({
                        fromAgent: path.nodes[j - 1], toAgent: path.nodes[j], amount: path.amount
                    });
                }
            }
        }

        for (uint256 i = 1; i < uniqueEdgeCount; ++i) {
            TrustRep.EdgeLoad memory key = workingLoads[i];
            uint256 j = i;
            while (j != 0 && _edgeLess(key, workingLoads[j - 1])) {
                workingLoads[j] = workingLoads[j - 1];
                --j;
            }
            workingLoads[j] = key;
        }

        canonicalLoads = new TrustRep.EdgeLoad[](uniqueEdgeCount);
        for (uint256 i = 0; i < uniqueEdgeCount; ++i) {
            canonicalLoads[i] = workingLoads[i];
        }
    }

    function _canonicalEdgeIndices(
        TrustRep.Path[] memory paths,
        TrustRep.EdgeLoad[] memory canonicalLoads,
        uint256 totalSegments
    ) private pure returns (uint256[] memory edgeIndices) {
        edgeIndices = new uint256[](totalSegments);
        uint256 edgeCursor;
        for (uint256 i = 0; i < paths.length; ++i) {
            TrustRep.Path memory path = paths[i];
            for (uint256 j = 1; j < path.nodes.length; ++j) {
                for (uint256 k = 0; k < canonicalLoads.length; ++k) {
                    if (
                        canonicalLoads[k].fromAgent == path.nodes[j - 1]
                            && canonicalLoads[k].toAgent == path.nodes[j]
                    ) {
                        edgeIndices[edgeCursor++] = k;
                        break;
                    }
                }
            }
        }
    }

    function _canonicalNodeOrder(TrustRep.Path[] memory paths, uint256 totalNodes)
        private
        pure
        returns (uint256[] memory nodeOrder)
    {
        nodeOrder = new uint256[](totalNodes);
        uint256 nodeCursor;
        for (uint256 i = 0; i < paths.length; ++i) {
            uint256[] memory localOrder = _sortedNodePositions(paths[i].nodes);
            for (uint256 j = 0; j < localOrder.length; ++j) {
                nodeOrder[nodeCursor++] = localOrder[j];
            }
        }
    }

    function _sortedNodePositions(uint256[] memory nodes)
        private
        pure
        returns (uint256[] memory localOrder)
    {
        localOrder = new uint256[](nodes.length);
        for (uint256 i = 0; i < nodes.length; ++i) {
            localOrder[i] = i;
        }
        for (uint256 i = 1; i < nodes.length; ++i) {
            uint256 key = localOrder[i];
            uint256 j = i;
            while (j != 0 && nodes[key] < nodes[localOrder[j - 1]]) {
                localOrder[j] = localOrder[j - 1];
                --j;
            }
            localOrder[j] = key;
        }
    }

    function _edgeLess(TrustRep.EdgeLoad memory left, TrustRep.EdgeLoad memory right)
        private
        pure
        returns (bool)
    {
        return left.fromAgent < right.fromAgent
            || (left.fromAgent == right.fromAgent && left.toAgent < right.toAgent);
    }

    function _nodes2(uint256 first, uint256 second) internal pure returns (uint256[] memory nodes) {
        nodes = new uint256[](2);
        nodes[0] = first;
        nodes[1] = second;
    }

    function _nodes3(uint256 first, uint256 second, uint256 third)
        internal
        pure
        returns (uint256[] memory nodes)
    {
        nodes = new uint256[](3);
        nodes[0] = first;
        nodes[1] = second;
        nodes[2] = third;
    }

    function _nodes4(uint256 first, uint256 second, uint256 third, uint256 fourth)
        internal
        pure
        returns (uint256[] memory nodes)
    {
        nodes = new uint256[](4);
        nodes[0] = first;
        nodes[1] = second;
        nodes[2] = third;
        nodes[3] = fourth;
    }

    function _feedbackBothNeutral(uint256 transactionId) internal {
        vm.prank(ALICE);
        _submitSenderFeedback(transactionId, TrustRep.FeedbackScore.Neutral);
        vm.prank(CAROL);
        trustRep.feedback(
            transactionId, TrustRep.FeedbackRole.Receiver, TrustRep.FeedbackScore.Neutral, ""
        );
    }
}

contract TrustRepSetupTest is TrustRepFixture {
    function testConfigurationAndInternalRegistration() public view {
        assertEq(address(trustRep.assetToken()), address(token), "asset token");
        assertEq(trustRep.feedbackTimeout(), T_FB, "feedback timeout");
        assertEq(trustRep.maxHops(), H_MAX, "max hops");
        assertEq(trustRep.maxPaths(), K_MAX, "max paths");
        assertEq(trustRep.maxUniqueEdges(), U_MAX, "max unique edges");

        (address owner, string memory metadataURI, bool exists) = trustRep.agents(aliceAgent);
        assertEq(owner, ALICE, "registered owner");
        assertTrue(exists, "agent exists");
        assertTrue(
            keccak256(bytes(metadataURI)) == keccak256(bytes("ipfs://alice")), "metadata URI"
        );
    }

    function testAnyoneCanRegisterWithoutOperatorApproval() public {
        address newcomer = address(0x12345);
        vm.prank(newcomer);
        uint256 agentId = trustRep.register("ipfs://newcomer");
        (address owner,, bool exists) = trustRep.agents(agentId);
        assertEq(owner, newcomer, "newcomer owner");
        assertTrue(exists, "newcomer exists");
    }

    function testConstructorRejectsInvalidParameters() public {
        vm.expectRevert(TrustRep.InvalidAssetToken.selector);
        new TrustRep(address(0), T_FB, H_MAX, K_MAX, U_MAX);

        vm.expectRevert(TrustRep.InvalidParameter.selector);
        new TrustRep(address(token), 0, H_MAX, K_MAX, U_MAX);

        vm.expectRevert(TrustRep.InvalidParameter.selector);
        new TrustRep(address(token), T_FB, 0, K_MAX, U_MAX);

        vm.expectRevert(TrustRep.InvalidParameter.selector);
        new TrustRep(address(token), T_FB, H_MAX, 0, U_MAX);

        vm.expectRevert(TrustRep.InvalidParameter.selector);
        new TrustRep(address(token), T_FB, H_MAX, K_MAX, 0);

        vm.expectRevert(TrustRep.InvalidParameter.selector);
        new TrustRep(address(token), T_FB, H_MAX, K_MAX, U_MAX + 1);
    }
}

abstract contract TrustRepRouteFixture is TrustRepFixture {
    function setUp() public override {
        super.setUp();
        _activateEdge(ALICE, aliceAgent, bobAgent, 100 ether);
        _activateEdge(BOB, bobAgent, carolAgent, 100 ether);
        _activateEdge(BOB, bobAgent, daveAgent, 100 ether);
        _activateEdge(DAVE, daveAgent, carolAgent, 100 ether);
        _activateEdge(BOB, bobAgent, aliceAgent, 100 ether);
        _activateEdge(ALICE, aliceAgent, carolAgent, 100 ether);
    }
}

contract TrustRepSeedPaymentTest is TrustRepFixture {
    function testSeedPaymentTransfersValueAndKeepsCapacityProvisional() public {
        uint256 senderBalanceBefore = token.balanceOf(ALICE);
        uint256 receiverBalanceBefore = token.balanceOf(BOB);

        vm.prank(ALICE);
        uint256 transactionId = trustRep.seedPay(aliceAgent, erinAgent, bobAgent, 100 ether);

        EdgeSnapshot memory rootEdge = _edge(erinAgent, bobAgent);
        EdgeSnapshot memory directEdge = _edge(aliceAgent, bobAgent);
        assertEq(rootEdge.available, ROOT_CAPACITY - 100 ether, "root capacity reserved");
        assertEq(rootEdge.reserved, 100 ether, "root capacity is provisional");
        assertEq(rootEdge.total, ROOT_CAPACITY, "root capacity is retained");
        assertFalse(directEdge.exists, "direct edge waits for positive feedback");
        assertEq(token.balanceOf(ALICE), senderBalanceBefore - 100 ether, "sender paid receiver");
        assertEq(
            token.balanceOf(BOB), receiverBalanceBefore + 100 ether, "receiver paid exactly once"
        );
        assertEq(
            uint256(trustRep.getReceiptKind(transactionId)),
            uint256(TrustRep.ReceiptKind.Seed),
            "typed seed receipt"
        );
        assertEq(trustRep.getReceiptTrustRoot(transactionId), erinAgent, "receipt TrustRoot");
        assertEq(trustRep.getReceiptLoadCount(transactionId), 0, "seed has no route loads");
    }

    function testPositiveSenderFeedbackActivatesSeedCapacity() public {
        vm.prank(ALICE);
        uint256 transactionId = trustRep.seedPay(aliceAgent, erinAgent, bobAgent, 100 ether);
        vm.prank(ALICE);
        trustRep.feedback(
            transactionId, TrustRep.FeedbackRole.Sender, TrustRep.FeedbackScore.Positive, ""
        );

        EdgeSnapshot memory rootEdge = _edge(erinAgent, bobAgent);
        EdgeSnapshot memory edge = _edge(aliceAgent, bobAgent);
        assertEq(rootEdge.available, ROOT_CAPACITY, "root reservation released");
        assertEq(rootEdge.reserved, 0, "root reservation resolved");
        assertEq(edge.available, 100 ether, "successful seed becomes available");
        assertEq(edge.total, 100 ether, "successful seed capacity created");
    }

    function testNeutralNegativeAndTimeoutRemoveProvisionalSeedCapacity() public {
        TrustRep.FeedbackScore[2] memory scores =
            [TrustRep.FeedbackScore.Neutral, TrustRep.FeedbackScore.Negative];
        for (uint256 i = 0; i < scores.length; ++i) {
            vm.prank(ALICE);
            uint256 transactionId = trustRep.seedPay(aliceAgent, erinAgent, bobAgent, 10 ether);
            vm.prank(ALICE);
            trustRep.feedback(transactionId, TrustRep.FeedbackRole.Sender, scores[i], "");
        }

        vm.prank(ALICE);
        uint256 timedOut = trustRep.seedPay(aliceAgent, erinAgent, bobAgent, 10 ether);
        (,,, uint256 deadline,,,,) = trustRep.receipts(timedOut);
        vm.warp(deadline);
        vm.prank(FINALIZER);
        trustRep.resolve(timedOut, TrustRep.FeedbackRole.Sender, "");

        EdgeSnapshot memory rootEdge = _edge(erinAgent, bobAgent);
        EdgeSnapshot memory edge = _edge(aliceAgent, bobAgent);
        assertEq(rootEdge.available, ROOT_CAPACITY - 10 ether, "negative seed consumes root capacity");
        assertEq(rootEdge.reserved, 0, "root reservations removed");
        assertEq(rootEdge.total, ROOT_CAPACITY - 10 ether, "negative seed depletes root capacity");
        assertEq(edge.available, 0, "unsuccessful seeds create no available capacity");
        assertEq(edge.total, 0, "unsuccessful seeds create no direct capacity");
    }

    function testSeedPaymentValidatesEndpointsAmountWitnessAndFunding() public {
        vm.prank(BOB);
        vm.expectRevert(TrustRep.Unauthorized.selector);
        trustRep.seedPay(aliceAgent, erinAgent, bobAgent, 1 ether);

        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidAgent.selector);
        trustRep.seedPay(aliceAgent, erinAgent, 999_999, 1 ether);

        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidAmount.selector);
        trustRep.seedPay(aliceAgent, erinAgent, bobAgent, 0);

        vm.prank(ALICE);
        vm.expectRevert(TrustRep.TrustRootRequired.selector);
        trustRep.seedPay(aliceAgent, carolAgent, bobAgent, 1 ether);

        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidEdge.selector);
        trustRep.seedPay(aliceAgent, erinAgent, aliceAgent, 1 ether);

        vm.prank(ALICE);
        uint256 transactionId = trustRep.seedPay(aliceAgent, erinAgent, bobAgent, 1 ether);
        vm.prank(ALICE);
        vm.expectRevert(TrustRep.UnexpectedReceiptWitness.selector);
        trustRep.feedback(
            transactionId, TrustRep.FeedbackRole.Sender, TrustRep.FeedbackScore.Positive, hex"0000"
        );

        vm.prank(ALICE);
        token.approve(address(trustRep), 0);
        vm.prank(ALICE);
        vm.expectRevert(TrustRep.TokenTransferFailed.selector);
        trustRep.seedPay(aliceAgent, erinAgent, bobAgent, 1 ether);
    }
}

contract TrustRepRouteValidationTest is TrustRepRouteFixture {
    function testOnlySenderOwnerCanSubmitRoute() public {
        vm.prank(BOB);
        vm.expectRevert(TrustRep.Unauthorized.selector);
        _transact(
            aliceAgent, carolAgent, 1 ether, _singlePath(_nodes2(aliceAgent, carolAgent), 1 ether)
        );
    }

    function testRejectsEmptyAndOversizedPathSetsBeforePathInspection() public {
        TrustRep.Path[] memory empty = new TrustRep.Path[](0);
        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidPathCount.selector);
        trustRep.transact(aliceAgent, carolAgent, 1 ether, empty, _emptyWitness());

        TrustRep.Path[] memory oversized = new TrustRep.Path[](K_MAX + 1);
        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidPathCount.selector);
        trustRep.transact(aliceAgent, carolAgent, 1 ether, oversized, _emptyWitness());
    }

    function testRejectsInvalidLengthBeforeInspectingVertices() public {
        TrustRep.Path[] memory tooShort = new TrustRep.Path[](1);
        tooShort[0] = TrustRep.Path({ nodes: new uint256[](1), amount: 1 ether });
        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidPathLength.selector);
        trustRep.transact(aliceAgent, carolAgent, 1 ether, tooShort, _emptyWitness());

        uint256[] memory tooLongNodes = new uint256[](H_MAX + 2);
        for (uint256 i = 0; i < tooLongNodes.length; ++i) {
            tooLongNodes[i] = 999_999;
        }
        TrustRep.Path[] memory tooLong = _singlePath(tooLongNodes, 1 ether);
        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidPathLength.selector);
        trustRep.transact(aliceAgent, carolAgent, 1 ether, tooLong, _emptyWitness());
    }

    function testRejectsWrongEndpointsZeroPathValueAndWrongSum() public {
        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidPathEndpoints.selector);
        _transact(
            aliceAgent, carolAgent, 1 ether, _singlePath(_nodes2(bobAgent, carolAgent), 1 ether)
        );

        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidRouteValue.selector);
        _transact(aliceAgent, carolAgent, 1 ether, _singlePath(_nodes2(aliceAgent, carolAgent), 0));

        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidRouteValue.selector);
        _transact(
            aliceAgent, carolAgent, 2 ether, _singlePath(_nodes2(aliceAgent, carolAgent), 1 ether)
        );
    }

    function testRejectsUnregisteredNodeMissingEdgeAndCycle() public {
        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidAgent.selector);
        _transact(
            aliceAgent,
            carolAgent,
            1 ether,
            _singlePath(_nodes3(aliceAgent, 999_999, carolAgent), 1 ether)
        );

        vm.prank(ALICE);
        vm.expectRevert(TrustRep.EdgeMissing.selector);
        _transact(
            aliceAgent,
            carolAgent,
            1 ether,
            _singlePath(_nodes3(aliceAgent, erinAgent, carolAgent), 1 ether)
        );

        vm.prank(ALICE);
        vm.expectRevert(TrustRep.PathNotSimple.selector);
        _transact(
            aliceAgent,
            carolAgent,
            1 ether,
            _singlePath(_nodes4(aliceAgent, bobAgent, aliceAgent, carolAgent), 1 ether)
        );
    }

    function testRejectsOversizedOrIncompleteCanonicalWitnessBeforeVertices() public {
        TrustRep.Path[] memory paths = _singlePath(_nodes2(aliceAgent, carolAgent), 1 ether);
        TrustRep.RouteWitness memory oversized = _canonicalWitness(paths);
        oversized.edgeLoads = new TrustRep.EdgeLoad[](2);

        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidWitnessShape.selector);
        trustRep.transact(aliceAgent, carolAgent, 1 ether, paths, oversized);

        TrustRep.RouteWitness memory incomplete = _canonicalWitness(paths);
        incomplete.edgeIndices = new uint256[](0);
        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidWitnessShape.selector);
        trustRep.transact(aliceAgent, carolAgent, 1 ether, paths, incomplete);
    }

    function testRejectsNonCanonicalEdgeTableAndIncorrectAggregate() public {
        TrustRep.Path[] memory paths =
            _singlePath(_nodes3(aliceAgent, bobAgent, carolAgent), 10 ether);
        TrustRep.RouteWitness memory unordered = _canonicalWitness(paths);
        TrustRep.EdgeLoad memory first = unordered.edgeLoads[0];
        unordered.edgeLoads[0] = unordered.edgeLoads[1];
        unordered.edgeLoads[1] = first;

        vm.prank(ALICE);
        vm.expectRevert(TrustRep.NonCanonicalEdgeTable.selector);
        trustRep.transact(aliceAgent, carolAgent, 10 ether, paths, unordered);

        TrustRep.RouteWitness memory wrongLoad = _canonicalWitness(paths);
        wrongLoad.edgeLoads[0].amount += 1;
        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidAggregateLoad.selector);
        trustRep.transact(aliceAgent, carolAgent, 10 ether, paths, wrongLoad);
    }

    function testRejectsInvalidEdgeIndexAndNodeOrderCertificate() public {
        TrustRep.Path[] memory paths =
            _singlePath(_nodes3(aliceAgent, bobAgent, carolAgent), 10 ether);
        TrustRep.RouteWitness memory wrongEdge = _canonicalWitness(paths);
        wrongEdge.edgeIndices[0] = wrongEdge.edgeLoads.length;

        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidEdgeIndex.selector);
        trustRep.transact(aliceAgent, carolAgent, 10 ether, paths, wrongEdge);

        TrustRep.RouteWitness memory wrongOrder = _canonicalWitness(paths);
        uint256 firstPosition = wrongOrder.nodeOrder[0];
        wrongOrder.nodeOrder[0] = wrongOrder.nodeOrder[2];
        wrongOrder.nodeOrder[2] = firstPosition;
        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidNodeOrder.selector);
        trustRep.transact(aliceAgent, carolAgent, 10 ether, paths, wrongOrder);
    }
}

contract TrustRepRouteAdmissionTest is TrustRepRouteFixture {
    function testCanonicalStoreBaselinePersistsPackedLoadsUntilFinalization() public {
        TrustRep.Path[] memory paths =
            _singlePath(_nodes3(aliceAgent, bobAgent, carolAgent), 10 ether);

        vm.prank(ALICE);
        uint256 transactionId = _transactCanonicalStore(aliceAgent, carolAgent, 10 ether, paths);

        assertTrue(trustRep.receiptStoresLoads(transactionId), "stored receipt mode");
        assertEq(trustRep.getStoredReceiptLoadCount(transactionId), 2, "stored load count");
        (uint256 fromAgent, uint256 toAgent, uint256 amount) =
            trustRep.getStoredReceiptLoad(transactionId, 0);
        assertEq(fromAgent, aliceAgent, "stored source");
        assertEq(toAgent, bobAgent, "stored target");
        assertEq(amount, 10 ether, "stored amount");

        vm.prank(ALICE);
        trustRep.feedback(
            transactionId, TrustRep.FeedbackRole.Sender, TrustRep.FeedbackScore.Neutral, ""
        );
        assertEq(trustRep.getStoredReceiptLoadCount(transactionId), 2, "loads retained while open");
        vm.prank(CAROL);
        trustRep.feedback(
            transactionId, TrustRep.FeedbackRole.Receiver, TrustRep.FeedbackScore.Neutral, ""
        );
        assertEq(
            trustRep.getStoredReceiptLoadCount(transactionId), 0, "loads cleared at finalization"
        );
        assertEq(_edge(aliceAgent, bobAgent).reserved, 0, "stored load released");
    }

    function testQuadraticStoreBaselineUsesSameTypedReceiptLifecycle() public {
        TrustRep.Path[] memory paths =
            _singlePath(_nodes3(aliceAgent, bobAgent, carolAgent), 10 ether);

        vm.prank(ALICE);
        uint256 transactionId = _transactQuadraticStore(aliceAgent, carolAgent, 10 ether, paths);

        assertEq(uint256(trustRep.getReceiptKind(transactionId)), 0, "routed receipt kind");
        assertTrue(trustRep.receiptStoresLoads(transactionId), "stored receipt mode");
        assertEq(trustRep.getStoredReceiptLoadCount(transactionId), 2, "stored load count");
        vm.warp(block.timestamp + T_FB);
        trustRep.resolve(transactionId, TrustRep.FeedbackRole.Sender, "");
        trustRep.resolve(transactionId, TrustRep.FeedbackRole.Receiver, "");
        assertEq(trustRep.getStoredReceiptLoadCount(transactionId), 0, "timeout clears loads");
        (,,,, bool senderResolved, bool receiverResolved, bool finalized,) =
            trustRep.receipts(transactionId);
        assertTrue(senderResolved, "sender resolved");
        assertTrue(receiverResolved, "receiver resolved");
        assertTrue(finalized, "receipt finalized");
    }

    function testCompactRouteAdmitsAndCommitsLoads() public {
        TrustRep.Path[] memory paths =
            _singlePath(_nodes3(aliceAgent, bobAgent, carolAgent), 10 ether);
        bytes memory route = _compactRoute(aliceAgent, carolAgent, 10 ether, paths);

        vm.prank(ALICE);
        uint256 transactionId = trustRep.transactCompact(route);

        bytes memory loadWitness = _loadWitness(_canonicalWitness(paths).edgeLoads);
        assertEq(trustRep.getReceiptLoadCount(transactionId), 2, "compact unique loads");
        assertTrue(trustRep.verifyReceiptWitness(transactionId, loadWitness), "compact commitment");
        vm.prank(ALICE);
        trustRep.feedback(
            transactionId, TrustRep.FeedbackRole.Sender, TrustRep.FeedbackScore.Neutral, loadWitness
        );
        assertEq(_edge(aliceAgent, bobAgent).reserved, 0, "compact load released");
    }

    function testCompactRouteRejectsTruncatedEncoding() public {
        TrustRep.Path[] memory paths =
            _singlePath(_nodes3(aliceAgent, bobAgent, carolAgent), 10 ether);
        bytes memory route = _compactRoute(aliceAgent, carolAgent, 10 ether, paths);
        assembly {
            mstore(route, sub(mload(route), 1))
        }
        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidCompactRoute.selector);
        trustRep.transactCompact(route);
    }

    function testPackedWitnessAdmitsAndRecordsReceiptLoads() public {
        TrustRep.Path[] memory paths =
            _singlePath(_nodes3(aliceAgent, bobAgent, carolAgent), 10 ether);

        vm.prank(ALICE);
        uint256 transactionId = trustRep.transactPacked(
            aliceAgent, carolAgent, 10 ether, paths, _packedWitness(paths)
        );

        assertEq(trustRep.getReceiptLoadCount(transactionId), 2, "packed unique loads");
        bytes memory loadWitness = _loadWitness(_canonicalWitness(paths).edgeLoads);
        assertTrue(trustRep.verifyReceiptWitness(transactionId, loadWitness), "packed commitment");
    }

    function testQuadraticAggregationPreservesReceiptLoads() public {
        TrustRep.Path[] memory paths = new TrustRep.Path[](2);
        paths[0] =
            TrustRep.Path({ nodes: _nodes3(aliceAgent, bobAgent, carolAgent), amount: 50 ether });
        paths[1] = TrustRep.Path({
            nodes: _nodes4(aliceAgent, bobAgent, daveAgent, carolAgent), amount: 50 ether
        });

        vm.prank(ALICE);
        uint256 transactionId = _transactQuadratic(aliceAgent, carolAgent, 100 ether, paths);

        assertEq(trustRep.getReceiptLoadCount(transactionId), 4, "quadratic unique edge loads");
        EdgeSnapshot memory shared = _edge(aliceAgent, bobAgent);
        assertEq(shared.available, 0, "quadratic aggregate reservation");
        assertEq(shared.reserved, 100 ether, "quadratic shared load");
    }

    function testAggregatesOverlappingPathsBeforeCapacityCheck() public {
        TrustRep.Path[] memory paths = new TrustRep.Path[](2);
        paths[0] =
            TrustRep.Path({ nodes: _nodes3(aliceAgent, bobAgent, carolAgent), amount: 60 ether });
        paths[1] = TrustRep.Path({
            nodes: _nodes4(aliceAgent, bobAgent, daveAgent, carolAgent), amount: 50 ether
        });

        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InsufficientEdgeCapacity.selector);
        _transact(aliceAgent, carolAgent, 110 ether, paths);

        EdgeSnapshot memory sharedEdge = _edge(aliceAgent, bobAgent);
        assertEq(sharedEdge.available, 100 ether, "failed route is atomic");
        assertEq(sharedEdge.reserved, 0, "no failed reservation");
    }

    function testSuccessfulRouteReservesAggregatedLoadsAndRecordsReceipt() public {
        TrustRep.Path[] memory paths = new TrustRep.Path[](2);
        paths[0] =
            TrustRep.Path({ nodes: _nodes3(aliceAgent, bobAgent, carolAgent), amount: 50 ether });
        paths[1] = TrustRep.Path({
            nodes: _nodes4(aliceAgent, bobAgent, daveAgent, carolAgent), amount: 50 ether
        });
        uint256 receiverBalanceBefore = token.balanceOf(CAROL);

        vm.prank(ALICE);
        uint256 transactionId = _transact(aliceAgent, carolAgent, 100 ether, paths);

        assertEq(token.balanceOf(CAROL), receiverBalanceBefore + 100 ether, "receiver paid");
        EdgeSnapshot memory shared = _edge(aliceAgent, bobAgent);
        assertEq(shared.available, 0, "aggregate shared load reserved");
        assertEq(shared.reserved, 100 ether, "shared reservation");
        assertEq(shared.total, 100 ether, "total capacity preserved");
        assertEq(trustRep.getReceiptLoadCount(transactionId), 4, "unique receipt edge loads");
        assertTrue(
            trustRep.verifyReceiptWitness(transactionId, receiptWitnesses[transactionId]),
            "route load commitment"
        );

        (
            uint256 sender,
            uint256 receiver,
            uint256 receiptAmount,
            uint256 deadline,
            bool senderResolved,
            bool receiverResolved,
            bool finalized,
            bool exists
        ) = trustRep.receipts(transactionId);
        assertEq(sender, aliceAgent, "receipt sender");
        assertEq(receiver, carolAgent, "receipt receiver");
        assertEq(receiptAmount, 100 ether, "receipt amount");
        assertEq(deadline, block.timestamp + T_FB, "receipt deadline");
        assertFalse(senderResolved, "sender unresolved");
        assertFalse(receiverResolved, "receiver unresolved");
        assertFalse(finalized, "receipt open");
        assertTrue(exists, "receipt exists");
    }

    function testPaymentFailureRevertsReservationsAndReceipt() public {
        vm.prank(ALICE);
        token.approve(address(trustRep), 0);
        EdgeSnapshot memory beforeEdge = _edge(aliceAgent, carolAgent);
        uint256 nextTransactionIdBefore = trustRep.nextTransactionId();

        vm.prank(ALICE);
        vm.expectRevert(TrustRep.TokenTransferFailed.selector);
        _transact(
            aliceAgent, carolAgent, 10 ether, _singlePath(_nodes2(aliceAgent, carolAgent), 10 ether)
        );

        EdgeSnapshot memory afterEdge = _edge(aliceAgent, carolAgent);
        assertEq(afterEdge.available, beforeEdge.available, "available rolled back");
        assertEq(afterEdge.reserved, 0, "reservation rolled back");
        assertEq(trustRep.nextTransactionId(), nextTransactionIdBefore, "receipt id rolled back");
    }

    function testTimeoutResolutionReleasesReservation() public {
        vm.prank(ALICE);
        uint256 transactionId = _transact(
            aliceAgent, carolAgent, 10 ether, _singlePath(_nodes2(aliceAgent, carolAgent), 10 ether)
        );
        vm.warp(block.timestamp + T_FB);

        vm.prank(FINALIZER);
        _resolve(transactionId);

        EdgeSnapshot memory edge = _edge(aliceAgent, carolAgent);
        assertEq(edge.available, 100 ether, "reservation released");
        assertEq(edge.reserved, 0, "no reservation");
        assertEq(trustRep.getReceiptLoadCount(transactionId), 1, "committed load count retained");
        (,,,, bool senderResolved, bool receiverResolved, bool finalized,) =
            trustRep.receipts(transactionId);
        assertTrue(senderResolved, "sender resolved");
        assertTrue(receiverResolved, "receiver resolved");
        assertTrue(finalized, "receipt finalized");
    }
}

contract TrustRepFeedbackTest is TrustRepRouteFixture {
    function testSenderFeedbackRejectsMissingAlteredAndUnrelatedWitnesses() public {
        TrustRep.Path[] memory firstPath =
            _singlePath(_nodes3(aliceAgent, bobAgent, carolAgent), 10 ether);
        vm.prank(ALICE);
        uint256 firstId = _transact(aliceAgent, carolAgent, 10 ether, firstPath);

        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidReceiptWitness.selector);
        trustRep.feedback(firstId, TrustRep.FeedbackRole.Sender, TrustRep.FeedbackScore.Neutral, "");

        bytes memory altered = receiptWitnesses[firstId];
        altered[altered.length - 1] = bytes1(uint8(altered[altered.length - 1]) ^ 1);
        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidReceiptWitness.selector);
        trustRep.feedback(
            firstId, TrustRep.FeedbackRole.Sender, TrustRep.FeedbackScore.Neutral, altered
        );

        TrustRep.EdgeLoad[] memory reorderedLoads = _canonicalWitness(firstPath).edgeLoads;
        TrustRep.EdgeLoad memory firstLoad = reorderedLoads[0];
        reorderedLoads[0] = reorderedLoads[1];
        reorderedLoads[1] = firstLoad;
        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidReceiptWitness.selector);
        trustRep.feedback(
            firstId,
            TrustRep.FeedbackRole.Sender,
            TrustRep.FeedbackScore.Neutral,
            _loadWitness(reorderedLoads)
        );

        TrustRep.EdgeLoad[] memory duplicateLoads = _canonicalWitness(firstPath).edgeLoads;
        duplicateLoads[1] = duplicateLoads[0];
        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidReceiptWitness.selector);
        trustRep.feedback(
            firstId,
            TrustRep.FeedbackRole.Sender,
            TrustRep.FeedbackScore.Neutral,
            _loadWitness(duplicateLoads)
        );

        TrustRep.Path[] memory secondPath = _singlePath(_nodes2(aliceAgent, carolAgent), 10 ether);
        vm.prank(ALICE);
        uint256 secondId = _transact(aliceAgent, carolAgent, 10 ether, secondPath);
        vm.prank(ALICE);
        vm.expectRevert(TrustRep.InvalidReceiptWitness.selector);
        trustRep.feedback(
            secondId,
            TrustRep.FeedbackRole.Sender,
            TrustRep.FeedbackScore.Neutral,
            receiptWitnesses[firstId]
        );
    }

    function testRouteCommitmentIsBoundToContractAndTransaction() public {
        TrustRep.Path[] memory paths = _singlePath(_nodes2(aliceAgent, carolAgent), 10 ether);
        vm.prank(ALICE);
        uint256 transactionId = _transact(aliceAgent, carolAgent, 10 ether, paths);
        bytes memory witness = receiptWitnesses[transactionId];
        TrustRep other = new TrustRep(address(token), T_FB, H_MAX, K_MAX, U_MAX);

        bytes32 localCommitment = trustRep.computeRouteCommitment(transactionId, witness);
        bytes32 otherContractCommitment = other.computeRouteCommitment(transactionId, witness);
        bytes32 otherTransactionCommitment =
            trustRep.computeRouteCommitment(transactionId + 1, witness);
        vm.chainId(block.chainid + 1);
        bytes32 otherChainCommitment = trustRep.computeRouteCommitment(transactionId, witness);
        assertTrue(localCommitment != otherContractCommitment, "contract domain separation");
        assertTrue(localCommitment != otherTransactionCommitment, "transaction separation");
        assertTrue(localCommitment != otherChainCommitment, "chain domain separation");
    }

    function testPositiveSenderFeedbackReleasesRouteAndCreatesDirectEarnedCapacity() public {
        TrustRep.Path[] memory paths =
            _singlePath(_nodes3(aliceAgent, bobAgent, daveAgent), 10 ether);
        vm.prank(ALICE);
        uint256 transactionId = _transact(aliceAgent, daveAgent, 10 ether, paths);

        vm.prank(ALICE);
        _submitSenderFeedback(transactionId, TrustRep.FeedbackScore.Positive);

        EdgeSnapshot memory firstRouteEdge = _edge(aliceAgent, bobAgent);
        EdgeSnapshot memory secondRouteEdge = _edge(bobAgent, daveAgent);
        EdgeSnapshot memory directEdge = _edge(aliceAgent, daveAgent);
        assertEq(firstRouteEdge.available, 100 ether, "first route load released");
        assertEq(firstRouteEdge.reserved, 0, "first route reservation resolved");
        assertEq(secondRouteEdge.available, 100 ether, "second route load released");
        assertEq(secondRouteEdge.reserved, 0, "second route reservation resolved");
        assertTrue(directEdge.exists, "direct earned edge created");
        assertEq(directEdge.available, 10 ether, "direct earned capacity");
    }

    function testNeutralSenderFeedbackOnlyReleasesReservation() public {
        TrustRep.Path[] memory paths = _singlePath(_nodes2(aliceAgent, carolAgent), 10 ether);
        vm.prank(ALICE);
        uint256 transactionId = _transact(aliceAgent, carolAgent, 10 ether, paths);

        vm.prank(ALICE);
        _submitSenderFeedback(transactionId, TrustRep.FeedbackScore.Neutral);

        EdgeSnapshot memory directEdge = _edge(aliceAgent, carolAgent);
        assertEq(directEdge.available, 100 ether, "reservation released");
        assertEq(directEdge.reserved, 0, "reservation resolved");
        assertEq(directEdge.total, 100 ether, "no capacity created");
    }

    function testNegativeSenderFeedbackPermanentlyConsumesEveryRouteLoad() public {
        TrustRep.Path[] memory paths =
            _singlePath(_nodes3(aliceAgent, bobAgent, carolAgent), 10 ether);
        vm.prank(ALICE);
        uint256 transactionId = _transact(aliceAgent, carolAgent, 10 ether, paths);

        vm.prank(ALICE);
        _submitSenderFeedback(transactionId, TrustRep.FeedbackScore.Negative);

        EdgeSnapshot memory firstRouteEdge = _edge(aliceAgent, bobAgent);
        EdgeSnapshot memory secondRouteEdge = _edge(bobAgent, carolAgent);
        EdgeSnapshot memory directEdge = _edge(aliceAgent, carolAgent);
        assertEq(firstRouteEdge.available, 90 ether, "first available remains");
        assertEq(firstRouteEdge.reserved, 0, "first reservation consumed");
        assertEq(firstRouteEdge.total, 90 ether, "first total depleted");
        assertEq(secondRouteEdge.available, 90 ether, "second available remains");
        assertEq(secondRouteEdge.reserved, 0, "second reservation consumed");
        assertEq(secondRouteEdge.total, 90 ether, "second total depleted");
        assertEq(directEdge.total, 100 ether, "no direct capacity created");
    }

    function testPositiveAndNeutralReceiverFeedbackNeverCreateReverseCapacity() public {
        TrustRep.Path[] memory positivePath = _singlePath(_nodes2(aliceAgent, carolAgent), 10 ether);
        vm.prank(ALICE);
        uint256 positiveId = _transact(aliceAgent, carolAgent, 10 ether, positivePath);
        vm.prank(CAROL);
        trustRep.feedback(
            positiveId, TrustRep.FeedbackRole.Receiver, TrustRep.FeedbackScore.Positive, ""
        );

        TrustRep.Path[] memory neutralPath = _singlePath(_nodes2(aliceAgent, carolAgent), 10 ether);
        vm.prank(ALICE);
        uint256 neutralId = _transact(aliceAgent, carolAgent, 10 ether, neutralPath);
        vm.prank(CAROL);
        trustRep.feedback(
            neutralId, TrustRep.FeedbackRole.Receiver, TrustRep.FeedbackScore.Neutral, ""
        );

        EdgeSnapshot memory reverseEdge = _edge(carolAgent, aliceAgent);
        EdgeSnapshot memory routeEdge = _edge(aliceAgent, carolAgent);
        assertFalse(reverseEdge.exists, "receiver feedback creates no reverse edge");
        assertEq(routeEdge.reserved, 20 ether, "receiver feedback does not resolve route loads");
    }

    function testNegativeReceiverFeedbackReducesOnlyAvailableReverseCapacity() public {
        _activateEdge(CAROL, carolAgent, aliceAgent, 5 ether);
        TrustRep.Path[] memory reversePath = _singlePath(_nodes2(carolAgent, aliceAgent), 3 ether);
        vm.prank(CAROL);
        _transact(carolAgent, aliceAgent, 3 ether, reversePath);

        TrustRep.Path[] memory paths = _singlePath(_nodes2(aliceAgent, carolAgent), 10 ether);
        vm.prank(ALICE);
        uint256 transactionId = _transact(aliceAgent, carolAgent, 10 ether, paths);
        vm.prank(CAROL);
        trustRep.feedback(
            transactionId, TrustRep.FeedbackRole.Receiver, TrustRep.FeedbackScore.Negative, ""
        );

        EdgeSnapshot memory reverseEdge = _edge(carolAgent, aliceAgent);
        EdgeSnapshot memory routeEdge = _edge(aliceAgent, carolAgent);
        assertEq(reverseEdge.available, 0, "available reverse capacity depleted");
        assertEq(reverseEdge.reserved, 3 ether, "reverse reservation untouched");
        assertEq(reverseEdge.total, 3 ether, "only available capacity removed");
        assertEq(routeEdge.reserved, 10 ether, "receiver feedback does not resolve route");
    }

    function testFeedbackPermitsEitherOrderAndRejectsReplay() public {
        TrustRep.Path[] memory paths = _singlePath(_nodes2(aliceAgent, carolAgent), 10 ether);
        vm.prank(ALICE);
        uint256 transactionId = _transact(aliceAgent, carolAgent, 10 ether, paths);

        vm.prank(CAROL);
        trustRep.feedback(
            transactionId, TrustRep.FeedbackRole.Receiver, TrustRep.FeedbackScore.Neutral, ""
        );
        vm.prank(CAROL);
        vm.expectRevert(TrustRep.FeedbackAlreadyResolved.selector);
        trustRep.feedback(
            transactionId, TrustRep.FeedbackRole.Receiver, TrustRep.FeedbackScore.Negative, ""
        );

        vm.prank(ALICE);
        _submitSenderFeedback(transactionId, TrustRep.FeedbackScore.Neutral);
        vm.prank(ALICE);
        vm.expectRevert(TrustRep.ReceiptMissing.selector);
        _submitSenderFeedback(transactionId, TrustRep.FeedbackScore.Positive);

        EdgeSnapshot memory routeEdge = _edge(aliceAgent, carolAgent);
        assertEq(routeEdge.available, 100 ether, "reservation released exactly once");
        assertEq(routeEdge.reserved, 0, "no unresolved reservation");
        assertEq(trustRep.getReceiptLoadCount(transactionId), 1, "committed load count retained");
        (,,,, bool senderResolved, bool receiverResolved, bool finalized,) =
            trustRep.receipts(transactionId);
        assertTrue(senderResolved, "sender finalized");
        assertTrue(receiverResolved, "receiver finalized");
        assertTrue(finalized, "receipt finalized");
    }

    function testExactFeedbackDeadlineBoundary() public {
        TrustRep.Path[] memory paths = _singlePath(_nodes2(aliceAgent, carolAgent), 10 ether);
        vm.prank(ALICE);
        uint256 transactionId = _transact(aliceAgent, carolAgent, 10 ether, paths);
        (,,, uint256 deadline,,,,) = trustRep.receipts(transactionId);

        vm.warp(deadline - 1);
        vm.prank(ALICE);
        _submitSenderFeedback(transactionId, TrustRep.FeedbackScore.Neutral);
        vm.prank(FINALIZER);
        vm.expectRevert(TrustRep.FeedbackStillOpen.selector);
        trustRep.resolve(
            transactionId, TrustRep.FeedbackRole.Sender, receiptWitnesses[transactionId]
        );

        vm.warp(deadline);
        vm.prank(CAROL);
        vm.expectRevert(TrustRep.FeedbackClosed.selector);
        trustRep.feedback(
            transactionId, TrustRep.FeedbackRole.Receiver, TrustRep.FeedbackScore.Neutral, ""
        );
        vm.prank(FINALIZER);
        trustRep.resolve(transactionId, TrustRep.FeedbackRole.Receiver, "");

        (,,,, bool senderResolved, bool receiverResolved, bool finalized,) =
            trustRep.receipts(transactionId);
        assertTrue(senderResolved, "pre-deadline sender feedback accepted");
        assertTrue(receiverResolved, "receiver resolved at deadline");
        assertTrue(finalized, "receipt finalized at deadline");
    }

    function testSingleAndBoundedBatchTimeoutResolution() public {
        uint256[] memory transactionIds = new uint256[](3);
        for (uint256 i = 0; i < transactionIds.length; ++i) {
            TrustRep.Path[] memory paths = _singlePath(_nodes2(aliceAgent, carolAgent), 10 ether);
            vm.prank(ALICE);
            transactionIds[i] = _transact(aliceAgent, carolAgent, 10 ether, paths);
        }

        vm.prank(FINALIZER);
        vm.expectRevert(TrustRep.FeedbackStillOpen.selector);
        _resolveBatch(transactionIds);

        (,,, uint256 deadline,,,,) = trustRep.receipts(transactionIds[0]);
        vm.warp(deadline);
        vm.prank(FINALIZER);
        _resolveBatch(transactionIds);

        EdgeSnapshot memory routeEdge = _edge(aliceAgent, carolAgent);
        assertEq(routeEdge.available, 100 ether, "all reservations released");
        assertEq(routeEdge.reserved, 0, "batch leaves no reservation");
        for (uint256 i = 0; i < transactionIds.length; ++i) {
            assertEq(trustRep.getReceiptLoadCount(transactionIds[i]), 1, "committed count retained");
            (,,,, bool senderResolved, bool receiverResolved, bool finalized,) =
                trustRep.receipts(transactionIds[i]);
            assertTrue(senderResolved, "sender timeout finalized");
            assertTrue(receiverResolved, "receiver timeout finalized");
            assertTrue(finalized, "batch receipt finalized");
        }

        uint256[] memory empty = new uint256[](0);
        vm.expectRevert(TrustRep.InvalidResolutionBatch.selector);
        _resolveBatch(empty);
        uint256[] memory oversized = new uint256[](trustRep.MAX_RESOLUTION_BATCH() + 1);
        vm.expectRevert(TrustRep.InvalidResolutionBatch.selector);
        _resolveBatch(oversized);
    }
}

contract TrustRepCanonicalGasTest is TrustRepFixture {
    uint256 internal constant GAS_H_MAX = 6;
    uint256 internal constant GAS_K_MAX = 4;

    uint256[] private overlapAgents;
    uint256[] private uniqueAgents;
    uint256 private rootAgent;

    function setUp() public override {
        token = new MockERC20(address(this), 10_000_000 ether);
        trustRep = new TrustRep(address(token), T_FB, GAS_H_MAX, GAS_K_MAX, GAS_H_MAX * GAS_K_MAX);
        assertTrue(token.approve(address(trustRep), type(uint256).max), "approve benchmark");
        rootAgent = trustRep.register("root");

        for (uint256 i = 0; i < GAS_H_MAX + 1; ++i) {
            overlapAgents.push(trustRep.register("overlap"));
        }

        uint256 uniqueAgentCount = 2 + GAS_K_MAX * (GAS_H_MAX - 1);
        for (uint256 i = 0; i < uniqueAgentCount; ++i) {
            uniqueAgents.push(trustRep.register("unique"));
        }
        uint256 providerCount = overlapAgents.length + uniqueAgents.length;
        uint256[] memory roots = new uint256[](providerCount);
        uint256[] memory providers = new uint256[](providerCount);
        uint256[] memory capacities = new uint256[](providerCount);
        for (uint256 i = 0; i < overlapAgents.length; ++i) {
            roots[i] = rootAgent;
            providers[i] = overlapAgents[i];
            capacities[i] = GAS_K_MAX * 1 ether;
        }
        for (uint256 i = 0; i < uniqueAgents.length; ++i) {
            roots[overlapAgents.length + i] = rootAgent;
            providers[overlapAgents.length + i] = uniqueAgents[i];
            capacities[overlapAgents.length + i] = 1 ether;
        }
        trustRep.initializeTrustRoots(roots, providers, capacities);
        for (uint256 i = 1; i < overlapAgents.length; ++i) {
            _activateOwnedEdge(overlapAgents[i - 1], overlapAgents[i], GAS_K_MAX * 1 ether);
        }
        for (uint256 i = 0; i < GAS_K_MAX; ++i) {
            uint256[] memory nodes = _uniqueBenchmarkNodes(i);
            for (uint256 j = 1; j < nodes.length; ++j) {
                _activateOwnedEdge(nodes[j - 1], nodes[j], 1 ether);
            }
        }
    }

    function _activateOwnedEdge(uint256 fromAgent, uint256 toAgent, uint256 amount) private {
        uint256 transactionId = trustRep.seedPay(fromAgent, rootAgent, toAgent, amount);
        trustRep.feedback(
            transactionId, TrustRep.FeedbackRole.Sender, TrustRep.FeedbackScore.Positive, ""
        );
    }

    function testGasCanonicalWitnessMaximalOverlap() public {
        vm.pauseGasMetering();
        TrustRep.Path[] memory paths = new TrustRep.Path[](GAS_K_MAX);
        for (uint256 i = 0; i < GAS_K_MAX; ++i) {
            paths[i] = TrustRep.Path({ nodes: _copyStorageArray(overlapAgents), amount: 1 ether });
        }
        TrustRep.RouteWitness memory witness = _canonicalWitness(paths);
        vm.resumeGasMetering();

        uint256 transactionId = trustRep.transact(
            overlapAgents[0], overlapAgents[GAS_H_MAX], GAS_K_MAX * 1 ether, paths, witness
        );

        vm.pauseGasMetering();
        assertEq(trustRep.getReceiptLoadCount(transactionId), GAS_H_MAX, "overlap unique edges");
        vm.resumeGasMetering();
    }

    function testGasCanonicalWitnessMaximalUniqueEdges() public {
        vm.pauseGasMetering();
        TrustRep.Path[] memory paths = new TrustRep.Path[](GAS_K_MAX);
        for (uint256 i = 0; i < GAS_K_MAX; ++i) {
            paths[i] = TrustRep.Path({ nodes: _uniqueBenchmarkNodes(i), amount: 1 ether });
        }
        TrustRep.RouteWitness memory witness = _canonicalWitness(paths);
        vm.resumeGasMetering();

        uint256 transactionId = trustRep.transact(
            uniqueAgents[0], uniqueAgents[1], GAS_K_MAX * 1 ether, paths, witness
        );

        vm.pauseGasMetering();
        assertEq(
            trustRep.getReceiptLoadCount(transactionId),
            GAS_K_MAX * GAS_H_MAX,
            "all route edges unique"
        );
        vm.resumeGasMetering();
    }

    function _uniqueBenchmarkNodes(uint256 pathIndex)
        private
        view
        returns (uint256[] memory nodes)
    {
        nodes = new uint256[](GAS_H_MAX + 1);
        nodes[0] = uniqueAgents[0];
        for (uint256 i = 1; i < GAS_H_MAX; ++i) {
            nodes[i] = uniqueAgents[2 + pathIndex * (GAS_H_MAX - 1) + i - 1];
        }
        nodes[GAS_H_MAX] = uniqueAgents[1];
    }

    function _copyStorageArray(uint256[] storage source)
        private
        view
        returns (uint256[] memory copy)
    {
        copy = new uint256[](source.length);
        for (uint256 i = 0; i < source.length; ++i) {
            copy[i] = source[i];
        }
    }
}

contract FalseReturnToken {
    function transfer(address, uint256) external pure returns (bool) {
        return false;
    }

    function transferFrom(address, address, uint256) external pure returns (bool) {
        return false;
    }
}

contract ReentrantToken {
    mapping(address account => uint256 amount) public balanceOf;
    mapping(address owner => mapping(address spender => uint256 amount)) public allowance;

    TrustRep private trustRep;
    uint256 private ownedAgent;
    uint256 private targetAgent;
    uint256 private rootAgent;
    bool private attackEnabled;
    bool public guardObserved;

    error ReentryWasNotBlocked();
    error InsufficientBalance();
    error InsufficientAllowance();

    constructor(uint256 supply) {
        balanceOf[address(this)] = supply;
    }

    function configure(TrustRep trustRep_, uint256 targetAgent_, uint256 rootAgent_) external {
        trustRep = trustRep_;
        targetAgent = targetAgent_;
        rootAgent = rootAgent_;
        ownedAgent = trustRep_.register("reentrant-token-agent");
        allowance[address(this)][address(trustRep_)] = type(uint256).max;
    }

    function attackSeedPay(uint256 amount) external {
        attackEnabled = true;
        trustRep.seedPay(ownedAgent, rootAgent, targetAgent, amount);
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount;
        return true;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        _transfer(msg.sender, to, amount);
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        if (attackEnabled) {
            attackEnabled = false;
            (bool ok, bytes memory returnData) = address(trustRep)
                .call(abi.encodeCall(TrustRep.seedPay, (ownedAgent, rootAgent, targetAgent, 1)));
            bytes4 selector;
            if (returnData.length >= 4) {
                assembly {
                    selector := mload(add(returnData, 32))
                }
            }
            if (ok || selector != TrustRep.Reentrancy.selector) {
                revert ReentryWasNotBlocked();
            }
            guardObserved = true;
        }

        uint256 currentAllowance = allowance[from][msg.sender];
        if (currentAllowance < amount) {
            revert InsufficientAllowance();
        }
        if (currentAllowance != type(uint256).max) {
            allowance[from][msg.sender] = currentAllowance - amount;
        }
        _transfer(from, to, amount);
        return true;
    }

    function ownedAgentId() external view returns (uint256) {
        return ownedAgent;
    }

    function _transfer(address from, address to, uint256 amount) private {
        uint256 balance = balanceOf[from];
        if (balance < amount) {
            revert InsufficientBalance();
        }
        balanceOf[from] = balance - amount;
        balanceOf[to] += amount;
    }
}

contract TrustRepSafeTokenTest is TestBase {
    function testFalseReturningTokenCannotCreateUnfundedCapacity() public {
        FalseReturnToken token = new FalseReturnToken();
        TrustRep trustRep = new TrustRep(address(token), 1 days, 3, 2, 6);
        uint256 first = trustRep.register("first");
        uint256 second = trustRep.register("second");
        uint256 root = trustRep.register("root");
        uint256[] memory roots = new uint256[](1);
        uint256[] memory providers = new uint256[](1);
        uint256[] memory capacities = new uint256[](1);
        roots[0] = root;
        providers[0] = second;
        capacities[0] = 1 ether;
        trustRep.initializeTrustRoots(roots, providers, capacities);

        vm.expectRevert(TrustRep.TokenTransferFailed.selector);
        trustRep.seedPay(first, root, second, 1 ether);

        (uint256 available, uint256 reserved,, bool exists) = trustRep.getEdge(first, second);
        assertEq(available, 0, "no available capacity");
        assertEq(reserved, 0, "no reserved capacity");
        assertFalse(exists, "edge not created");
    }

    function testTokenCallbackCannotReenterSeedPay() public {
        ReentrantToken token = new ReentrantToken(100 ether);
        TrustRep trustRep = new TrustRep(address(token), 1 days, 3, 2, 6);
        uint256 targetAgent = trustRep.register("target");
        uint256 rootAgent = trustRep.register("root");
        uint256[] memory roots = new uint256[](1);
        uint256[] memory providers = new uint256[](1);
        uint256[] memory capacities = new uint256[](1);
        roots[0] = rootAgent;
        providers[0] = targetAgent;
        capacities[0] = 100 ether;
        trustRep.initializeTrustRoots(roots, providers, capacities);
        token.configure(trustRep, targetAgent, rootAgent);

        token.attackSeedPay(10 ether);

        assertTrue(token.guardObserved(), "reentrancy guard observed");
        (uint256 available, uint256 reserved,, bool exists) =
            trustRep.getEdge(rootAgent, targetAgent);
        assertEq(available, 90 ether, "outer seed reserves root capacity");
        assertEq(reserved, 10 ether, "outer seed reserved");
        assertTrue(exists, "outer edge exists");
    }
}
