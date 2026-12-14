import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from offchain.client import ReceiptView, TransactionResult, TrustRepClient
from offchain.client.cast_backend import GAS_PROFILE_TOPIC, _gas_profile
from offchain.graph import EdgeState, TrustGraph


def _result(operation, *, status=True, gas=100, cause=None):
    return TransactionResult(
        operation=operation,
        transaction_hash="0xabc",
        status=status,
        gas_used=gas,
        block_number=10,
        block_timestamp=100,
        event_reference_id=None,
        rpc_started_at="rpc",
        submitted_at="submitted",
        included_at="included",
        finalized_at="finalized",
        revert_cause=cause,
    )


class FakeBackend:
    def __init__(self, *, transact_status=True):
        self.transact_status = transact_status
        self.now = 90
        self.receipts = {}
        self.next_id = 1
        self.resolved_batches = []
        self.resolved_witnesses = []

    def next_transaction_id(self):
        return self.next_id

    def max_resolution_batch(self):
        return 2

    def block_timestamp(self):
        return self.now

    def receipt(self, transaction_id):
        return self.receipts.get(
            transaction_id, ReceiptView(0, 0, 0, 0, False, False, False, False, "routed")
        )

    def seed_pay(self, private_key, sender_agent, trust_root_agent, receiver_agent, amount):
        transaction_id = self.next_id
        self.next_id += 1
        self.receipts[transaction_id] = ReceiptView(sender_agent, receiver_agent, amount, 100, False, False, False, True, "seed")
        return replace(_result("seed_pay"), event_reference_id=transaction_id)

    def transact(self, private_key, sender_agent, receiver_agent, amount, paths, witness):
        if not self.transact_status:
            return _result("transact", status=False, gas=77, cause="stale route")
        transaction_id = self.next_id
        self.next_id += 1
        self.receipts[transaction_id] = ReceiptView(
            sender_agent, receiver_agent, amount, 100, False, False, False, True, "routed"
        )
        return replace(_result("transact"), event_reference_id=transaction_id)

    def feedback(self, private_key, transaction_id, role, score, load_witness=None):
        current = self.receipts[transaction_id]
        sender = current.sender_resolved or role == "sender"
        receiver = current.receiver_resolved or role == "receiver"
        self.receipts[transaction_id] = ReceiptView(
            current.sender_agent,
            current.receiver_agent,
            current.amount,
            current.deadline,
            sender,
            receiver,
            sender and receiver,
            True,
            current.kind,
        )
        return _result(f"feedback_{role}")

    def resolve_batch(self, private_key, transaction_ids, roles, load_witnesses):
        self.resolved_batches.append(tuple(transaction_ids))
        self.resolved_roles = getattr(self, "resolved_roles", [])
        self.resolved_roles.append(tuple(roles))
        self.resolved_witnesses.append(tuple(load_witnesses))
        for transaction_id, role in zip(transaction_ids, roles):
            current = self.receipts[transaction_id]
            sender = current.sender_resolved or role == "sender"
            receiver = current.receiver_resolved or role == "receiver"
            self.receipts[transaction_id] = ReceiptView(
                current.sender_agent,
                current.receiver_agent,
                current.amount,
                current.deadline,
                sender,
                receiver,
                sender and receiver,
                True,
                current.kind,
            )
        return _result("resolve_batch")


def _graph():
    graph = TrustGraph()
    graph.update_edge(1, 2, EdgeState(10, 0))
    graph.update_edge(2, 3, EdgeState(10, 0))
    return graph


class ClientTest(unittest.TestCase):
    def test_decodes_phase_gas_profile(self):
        checkpoints = [1000, 900, 700, 600, 300, 250, 200]
        data = "0x" + "".join(f"{value:064x}" for value in checkpoints)
        receipt = {
            "logs": [
                {
                    "address": "0xTrustRep",
                    "topics": [GAS_PROFILE_TOPIC, "0x2a"],
                    "data": data,
                }
            ]
        }

        profile = _gas_profile(receipt, "0xtrustrep")
        self.assertIsNotNone(profile)
        self.assertEqual(profile["transaction_id"], 42)
        self.assertEqual(profile["phase_gas"]["headers"], 100)
        self.assertEqual(profile["phase_gas"]["route_validation"], 200)
        self.assertEqual(profile["phase_gas"]["edge_updates_and_receipt_loads"], 300)
        self.assertTrue(profile["profile_event_excluded"])

    def test_tracks_seed_route_feedback_and_role_timeout(self):
        backend = FakeBackend()
        client = TrustRepClient(backend, _graph(), max_hops=2, max_paths=2)
        transaction_id, route = client.submit_routed_transaction("key", 1, 3, 5)
        self.assertEqual(transaction_id, 1)
        self.assertTrue(route.complete)
        self.assertIsNotNone(client.operations[0].query_elapsed_ns)

        client.submit_feedback("receiver", 1, "receiver", "neutral")
        backend.now = 100
        results = client.resolve_expired("resolver")
        self.assertEqual(len(results), 1)
        self.assertTrue(backend.receipt(1).finalized)
        self.assertEqual(backend.resolved_batches, [(1,)])
        self.assertEqual(backend.resolved_roles, [("sender",)])
        self.assertEqual(backend.resolved_witnesses, [(client.route_load_witnesses[1],)])

        seed_id = client.submit_seed_payment("owner", 1, 3, 2, 4)
        self.assertEqual(seed_id, 2)
        self.assertTrue(client.submit_feedback("owner", seed_id, "sender", "positive").status)

    def test_records_revert_cause_and_wasted_gas(self):
        backend = FakeBackend(transact_status=False)
        client = TrustRepClient(backend, _graph(), max_hops=2, max_paths=2)
        transaction_id, _route = client.submit_routed_transaction("key", 1, 3, 5)
        self.assertIsNone(transaction_id)
        transaction = client.operations[-1].transaction
        self.assertEqual(transaction.revert_cause, "stale route")
        self.assertEqual(transaction.wasted_gas, 77)

    def test_route_load_witnesses_survive_restart(self):
        backend = FakeBackend()
        client = TrustRepClient(backend, _graph(), max_hops=2, max_paths=2)
        transaction_id, _route = client.submit_routed_transaction("key", 1, 3, 5)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "witnesses.json"
            client.export_witnesses(path)
            restored = TrustRepClient(backend, _graph(), max_hops=2, max_paths=2)
            restored.import_witnesses(path)
            self.assertEqual(
                restored.route_load_witnesses[transaction_id],
                client.route_load_witnesses[transaction_id],
            )


if __name__ == "__main__":
    unittest.main()
