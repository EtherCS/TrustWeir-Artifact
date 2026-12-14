import tempfile
import unittest
from pathlib import Path

from offchain.graph import EdgeState, TrustGraph
from offchain.indexer.indexer import (
    EDGE_STATE_UPDATED_TOPIC,
    RECEIPT_LOAD_RECORDED_TOPIC,
    TrustRepIndexer,
)


CONTRACT = "0x" + "12" * 20


def _word(value):
    return f"{value:064x}"


def _event(block, log_index, source, target, available, reserved):
    return {
        "address": CONTRACT,
        "topics": [
            EDGE_STATE_UPDATED_TOPIC,
            "0x" + _word(source),
            "0x" + _word(target),
            "0x" + _word(1),
        ],
        "data": "0x"
        + "".join(
            _word(value)
            for value in (available, reserved, available + reserved, 3)
        ),
        "blockNumber": hex(block),
        "transactionIndex": "0x0",
        "logIndex": hex(log_index),
        "removed": False,
    }


def _receipt_load_event(block, log_index, transaction_id, source, target, amount):
    return {
        "address": CONTRACT,
        "topics": [
            RECEIPT_LOAD_RECORDED_TOPIC,
            "0x" + _word(transaction_id),
            "0x" + _word(source),
            "0x" + _word(target),
        ],
        "data": "0x" + _word(amount),
        "blockNumber": hex(block),
        "transactionIndex": "0x0",
        "logIndex": hex(log_index),
        "removed": False,
    }


class FakeRpc:
    def __init__(self):
        self.latest = 12
        self.events = [
            _event(4, 0, 1, 2, 10, 0),
            _event(8, 0, 1, 2, 7, 3),
            _receipt_load_event(8, 1, 1, 1, 2, 3),
            _event(9, 0, 2, 3, 5, 0),
        ]
        self.states = {
            (1, 2): EdgeState(7, 3),
            (2, 3): EdgeState(5, 0),
        }

    def block_number(self):
        return self.latest

    def chain_id(self):
        return 31337

    def block(self, block):
        number = 10 if block == "finalized" else int(block)
        return {"number": hex(number), "hash": "0x" + f"{number:064x}"}

    def logs(self, *, address, topic0, from_block, to_block):
        self.assert_filter = (address, topic0)
        return [
            event
            for event in reversed(self.events)
            if str(event["topics"][0]).lower() == topic0.lower()
            and from_block <= int(event["blockNumber"], 16) <= to_block
        ]

    def eth_call(self, *, to, data, block):
        source = int(data[10:74], 16)
        target = int(data[74:138], 16)
        state = self.states.get((source, target))
        if state is None:
            values = (0, 0, 0, 0)
        else:
            values = (
                state.available,
                state.reserved,
                state.total,
                1,
            )
        return "0x" + "".join(_word(value) for value in values)


class TrustGraphTest(unittest.TestCase):
    def test_filters_routable_edges_and_round_trips(self):
        graph = TrustGraph()
        graph.update_edge(2, 3, EdgeState(8, 2))
        graph.update_edge(1, 2, EdgeState(0, 0))
        self.assertEqual(graph.available_capacities(), {(2, 3): 8})
        self.assertEqual(TrustGraph.from_dict(graph.to_dict()).to_dict(), graph.to_dict())


class TrustRepIndexerTest(unittest.TestCase):
    def test_replays_finalized_events_checks_getters_and_measures(self):
        rpc = FakeRpc()
        indexer = TrustRepIndexer(rpc, CONTRACT, 3, confirmation_depth=2, query_size=3)
        metrics = indexer.sync(check_contract=True)

        self.assertEqual(indexer.last_processed_block, 10)
        self.assertEqual(indexer.graph.require_edge(1, 2), EdgeState(7, 3))
        self.assertEqual(indexer.graph.require_edge(2, 3), EdgeState(5, 0))
        self.assertEqual(metrics.edge_updates, 3)
        self.assertEqual(metrics.receipt_loads, 1)
        self.assertEqual(
            indexer.receipt_witness(1),
            b"\x00\x01" + (1).to_bytes(8, "big") + (2).to_bytes(8, "big") + (3).to_bytes(16, "big"),
        )
        self.assertEqual(metrics.lag_blocks, 2)
        self.assertGreater(metrics.updates_per_second, 0)
        self.assertGreater(metrics.approximate_memory_bytes, 0)

    def test_snapshot_is_deterministic_and_reorg_checked(self):
        rpc = FakeRpc()
        indexer = TrustRepIndexer(rpc, CONTRACT, 3, confirmation_depth=2)
        indexer.sync()
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "first.json"
            second = Path(directory) / "second.json"
            indexer.export_snapshot(first)
            restored = TrustRepIndexer.import_snapshot(rpc, first)
            restored.export_snapshot(second)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            self.assertEqual(restored.graph.to_dict(), indexer.graph.to_dict())

    def test_finalized_tag_mode(self):
        rpc = FakeRpc()
        indexer = TrustRepIndexer(rpc, CONTRACT, 3, confirmation_depth=None)
        metrics = indexer.sync()
        self.assertEqual(metrics.to_block, 10)
        self.assertEqual(metrics.lag_blocks, 2)


if __name__ == "__main__":
    unittest.main()
