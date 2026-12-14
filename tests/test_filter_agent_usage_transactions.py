import unittest

from dataset.scripts import filter_agent_usage_transactions


class FilterAgentUsageTransactionsTests(unittest.TestCase):
    def test_decode_give_feedback_agent_id(self):
        input_data = (
            "0x3c036a7e"
            "000000000000000000000000000000000000000000000000000000000000002a"
            "0000000000000000000000000000000000000000000000000000000000000000"
        )
        self.assertEqual(filter_agent_usage_transactions._decode_give_feedback_agent_id(input_data), 42)

    def test_filter_keeps_only_sender_to_owner_pairs_backed_by_feedback(self):
        interactions_payload = {
            "ownership_intervals": [
                {
                    "agent_id": 42,
                    "owner": "0x2222222222222222222222222222222222222222",
                    "start_block": 100,
                    "start_transaction_index": 0,
                    "end_block": None,
                    "end_transaction_index": None,
                }
            ],
            "interactions": [
                {
                    "transaction_hash": "0xaaa",
                    "block_number": 120,
                    "source": "0x1111111111111111111111111111111111111111",
                    "target": "0x2222222222222222222222222222222222222222",
                    "from": "0x1111111111111111111111111111111111111111",
                    "to": "0x2222222222222222222222222222222222222222",
                    "value_wei": 2000000000000000000,
                },
                {
                    "transaction_hash": "0xaab",
                    "block_number": 121,
                    "source": "0x3333333333333333333333333333333333333333",
                    "target": "0x2222222222222222222222222222222222222222",
                    "from": "0x3333333333333333333333333333333333333333",
                    "to": "0x2222222222222222222222222222222222222222",
                    "value_wei": 1000000000000000000,
                },
            ],
        }
        contract_transactions_payload = {
            "transactions": [
                {
                    "hash": "0xfff",
                    "from": "0x1111111111111111111111111111111111111111",
                    "to": filter_agent_usage_transactions.REPUTATION_REGISTRY_ADDRESS,
                    "blockNumber": "110",
                    "transactionIndex": "0",
                    "methodId": filter_agent_usage_transactions.GIVE_FEEDBACK_METHOD_ID,
                    "input": (
                        "0x3c036a7e"
                        "000000000000000000000000000000000000000000000000000000000000002a"
                        "0000000000000000000000000000000000000000000000000000000000000000"
                    ),
                }
            ]
        }

        payload = filter_agent_usage_transactions.filter_agent_usage_interactions(
            interactions_payload,
            contract_transactions_payload,
        )

        self.assertEqual(payload["filtered_interaction_count"], 1)
        self.assertEqual(payload["interactions"][0]["transaction_hash"], "0xaaa")
        self.assertEqual(payload["graph"]["edge_count"], 1)
        self.assertEqual(payload["graph"]["edges"][0]["weight"], "2")
