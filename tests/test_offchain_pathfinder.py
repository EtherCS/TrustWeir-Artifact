import unittest

from offchain.graph import EdgeState, TrustGraph
from offchain.pathfinder import (
    RouteValidationError,
    RoutePath,
    RouteWitness,
    bounded_capacity_scaling_route,
    bounded_unscaled_bfs_route,
    bounded_widest_route,
    encode_canonical_witness,
    encode_compact_route,
    evaluate_queries,
    exact_constrained_oracle,
    single_path_route,
    unrestricted_max_flow,
    validate_route,
    widest_path,
)


def _graph():
    graph = TrustGraph()
    for source, target, available in (
        (1, 2, 5),
        (2, 4, 5),
        (1, 3, 4),
        (3, 4, 4),
        (1, 5, 100),
        (5, 6, 100),
        (6, 4, 100),
    ):
        graph.update_edge(source, target, EdgeState(available, 0))
    graph.update_edge(2, 3, EdgeState(100, 0))
    return graph


class PathfinderTest(unittest.TestCase):
    def test_max_flow_bounded_route_and_widest_baseline(self):
        graph = _graph()
        self.assertEqual(unrestricted_max_flow(graph, 1, 4), 109)
        route = bounded_capacity_scaling_route(
            graph, 1, 4, 8, max_hops=2, max_paths=2
        )
        self.assertTrue(route.complete)
        self.assertEqual(len(route.paths), 2)
        self.assertTrue(all(len(path.nodes) - 1 <= 2 for path in route.paths))
        widest = widest_path(graph, 1, 4, max_hops=2)
        self.assertEqual(widest, ((1, 2, 4), 5))
        self.assertFalse(single_path_route(graph, 1, 4, 8, max_hops=2).complete)

    def test_bounded_algorithm_ablations_respect_hop_and_path_limits(self):
        graph = _graph()
        for algorithm in (bounded_unscaled_bfs_route, bounded_widest_route):
            route = algorithm(graph, 1, 4, 8, max_hops=2, max_paths=2)
            self.assertTrue(route.complete)
            self.assertLessEqual(len(route.paths), 2)
            self.assertTrue(all(len(path.nodes) - 1 <= 2 for path in route.paths))

    def test_canonical_witness_and_local_validation(self):
        graph = _graph()
        route = bounded_capacity_scaling_route(
            graph, 1, 4, 8, max_hops=2, max_paths=2
        )
        witness = encode_canonical_witness(route.paths)
        self.assertEqual(
            [(load.from_agent, load.to_agent) for load in witness.edge_loads],
            sorted((load.from_agent, load.to_agent) for load in witness.edge_loads),
        )
        validate_route(
            graph, 1, 4, 8, route.paths, witness, max_hops=2, max_paths=2
        )
        malformed = RouteWitness(
            witness.edge_loads,
            (len(witness.edge_loads),) + witness.edge_indices[1:],
            witness.node_order,
        )
        with self.assertRaises(RouteValidationError):
            validate_route(
                graph, 1, 4, 8, route.paths, malformed, max_hops=2, max_paths=2
            )

    def test_packed_witness_argument_uses_two_byte_indices(self):
        paths = (RoutePath((1, 2, 4), 8),)
        witness = encode_canonical_witness(paths)
        self.assertEqual(witness.packed_cast_argument(), "([(1,2,8),(2,4,8)],0x00000001,0x000000010002)")

    def test_complete_compact_route_and_committed_load_encoding(self):
        paths = (RoutePath((1, 4), 8),)
        witness = encode_canonical_witness(paths)
        encoded = encode_compact_route(1, 4, 8, paths, witness)
        self.assertEqual(encoded[0], 1)
        self.assertEqual(int.from_bytes(encoded[1:9], "big"), 1)
        self.assertEqual(int.from_bytes(encoded[9:17], "big"), 4)
        self.assertEqual(witness.load_witness_bytes(), encoded[69:103])
        self.assertEqual(len(encoded), 109)
        with self.assertRaises(RouteValidationError):
            encode_compact_route(1 << 64, 4, 8, paths, witness)

    def test_exact_oracle_and_quality_measurement(self):
        graph = _graph()
        exact = exact_constrained_oracle(
            graph, 1, 4, max_hops=2, max_paths=2, capacity_limit=100
        )
        self.assertEqual(exact.routed, 9)
        evaluations = evaluate_queries(
            graph, [(1, 4, 8), (1, 4, 10)], max_hops=2, max_paths=2
        )
        self.assertEqual(len(evaluations), 2)
        self.assertEqual(evaluations[0].exact_flow, 8)
        self.assertEqual(evaluations[0].unrestricted_flow, 109)

    def test_zero_capacity_edges_are_excluded(self):
        graph = TrustGraph()
        graph.update_edge(1, 2, EdgeState(0, 0))
        graph.update_edge(2, 3, EdgeState(10, 0))
        route = bounded_capacity_scaling_route(
            graph, 1, 3, 1, max_hops=2, max_paths=1
        )
        self.assertFalse(route.complete)


if __name__ == "__main__":
    unittest.main()
