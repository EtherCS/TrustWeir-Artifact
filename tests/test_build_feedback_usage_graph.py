import unittest

from dataset.scripts import build_feedback_usage_graph


class BuildFeedbackUsageGraphTests(unittest.TestCase):
    def test_builds_graph_from_feedback_to_historical_owner(self):
        contract_transactions_payload = {
            "transactions": [
                {
                    "hash": "0xaaa",
                    "from": "0x1111111111111111111111111111111111111111",
                    "to": build_feedback_usage_graph.REPUTATION_REGISTRY_ADDRESS,
                    "blockNumber": "110",
                    "transactionIndex": "0",
                    "timeStamp": "123",
                    "methodId": build_feedback_usage_graph.GIVE_FEEDBACK_METHOD_ID,
                    "input": (
                        "0x3c036a7e"
                        "000000000000000000000000000000000000000000000000000000000000002a"
                        "0000000000000000000000000000000000000000000000000000000000000000"
                    ),
                }
            ]
        }
        owner_interactions_payload = {
            "ownership_intervals": [
                {
                    "agent_id": 42,
                    "owner": "0x2222222222222222222222222222222222222222",
                    "start_block": 100,
                    "start_transaction_index": 0,
                    "end_block": None,
                    "end_transaction_index": None,
                }
            ]
        }

        payload = build_feedback_usage_graph.build_feedback_usage_graph(
            contract_transactions_payload,
            owner_interactions_payload,
        )

        self.assertEqual(payload["feedback_event_count"], 1)
        self.assertEqual(payload["vertex_count"], 2)
        self.assertEqual(payload["edge_count"], 1)
        edge = payload["edges"][0]
        self.assertEqual(edge["source"], "0x1111111111111111111111111111111111111111")
        self.assertEqual(edge["target"], "0x2222222222222222222222222222222222222222")
        self.assertEqual(edge["weight"], 1)
        self.assertEqual(edge["agent_ids"], [42])
