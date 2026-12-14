import unittest
import tempfile
import json
from pathlib import Path

from dataset.scripts import extract_owner_to_owner_transactions


class ExtractOwnerToOwnerTransactionsTests(unittest.TestCase):
    def test_filters_to_transactions_where_both_endpoints_own_agents(self):
        payload = {
            "ownership_intervals": [
                {"agent_id": 1, "owner": "0x1111111111111111111111111111111111111111"},
                {"agent_id": 2, "owner": "0x2222222222222222222222222222222222222222"},
            ],
            "interactions": [
                {
                    "transaction_hash": "0xaaa",
                    "block_number": 10,
                    "source": "0x1111111111111111111111111111111111111111",
                    "target": "0x2222222222222222222222222222222222222222",
                    "value_wei": 5,
                },
                {
                    "transaction_hash": "0xaab",
                    "block_number": 11,
                    "source": "0x1111111111111111111111111111111111111111",
                    "target": "0x3333333333333333333333333333333333333333",
                    "value_wei": 7,
                },
            ],
        }

        result = extract_owner_to_owner_transactions.filter_owner_to_owner_interactions(payload)

        self.assertEqual(result["interaction_transaction_count"], 1)
        self.assertEqual(result["owner_vertex_count"], 2)
        self.assertEqual(result["owner_edge_count"], 1)
        self.assertEqual(result["interactions"][0]["transaction_hash"], "0xaaa")
        self.assertEqual(result["graph"]["edges"][0]["total_value_wei"], 5)

    def test_extract_and_render_writes_json_and_html_outputs(self):
        payload = {
            "ownership_intervals": [
                {"agent_id": 1, "owner": "0x1111111111111111111111111111111111111111"},
                {"agent_id": 2, "owner": "0x2222222222222222222222222222222222222222"},
            ],
            "interactions": [
                {
                    "transaction_hash": "0xaaa",
                    "block_number": 10,
                    "source": "0x1111111111111111111111111111111111111111",
                    "target": "0x2222222222222222222222222222222222222222",
                    "value_wei": 5,
                }
            ],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            input_path = Path(tmpdir) / "input.json"
            output_path = Path(tmpdir) / "filtered.json"
            graph_path = Path(tmpdir) / "graph.json"
            quality_report_path = Path(tmpdir) / "quality.json"
            html_path = Path(tmpdir) / "graph.html"
            input_path.write_text(json.dumps(payload), encoding="utf-8")

            result, rendered_html = extract_owner_to_owner_transactions.extract_and_render_owner_to_owner_interactions(
                input_path=str(input_path),
                output_path=str(output_path),
                graph_output_path=str(graph_path),
                quality_report_output_path=str(quality_report_path),
                html_output_path=str(html_path),
                max_nodes=100,
                min_edge_count=1,
            )

            html = html_path.read_text(encoding="utf-8")
            quality_report = json.loads(quality_report_path.read_text(encoding="utf-8"))

        self.assertEqual(result["interaction_transaction_count"], 1)
        self.assertEqual(quality_report, result["data_quality_report"])
        self.assertEqual(rendered_html, str(html_path))
        self.assertIn("User Interaction Graph", html)

    def test_cleans_routing_workload_and_reports_each_filter(self):
        owner_a = "0x1111111111111111111111111111111111111111"
        owner_b = "0x2222222222222222222222222222222222222222"
        non_owner = "0x3333333333333333333333333333333333333333"
        dead = extract_owner_to_owner_transactions.DEAD_ADDRESS
        payload = {
            "ownership_intervals": [
                {"agent_id": 1, "owner": owner_a},
                {"agent_id": 2, "owner": owner_b},
                {"agent_id": 3, "owner": dead},
            ],
            "interactions": [
                {
                    "transaction_hash": "0xretained",
                    "source": owner_a,
                    "target": owner_b,
                    "value_wei": 5,
                    "transaction_succeeded": True,
                },
                {
                    "transaction_hash": "0xunknown",
                    "source": owner_b,
                    "target": owner_a,
                    "value_wei": 13,
                },
                {
                    "transaction_hash": "0xfailed",
                    "source": owner_a,
                    "target": owner_b,
                    "value_wei": 7,
                    "transaction_succeeded": False,
                },
                {
                    "transaction_hash": "0xzero",
                    "source": owner_a,
                    "target": owner_b,
                    "value_wei": 0,
                    "transaction_succeeded": True,
                },
                {
                    "transaction_hash": "0xloop",
                    "source": owner_a,
                    "target": owner_a,
                    "value_wei": 3,
                    "transaction_succeeded": True,
                },
                {
                    "transaction_hash": "0xdead",
                    "source": owner_a,
                    "target": dead,
                    "value_wei": 11,
                    "transaction_succeeded": True,
                },
                {
                    "transaction_hash": "0xnonowner",
                    "source": owner_a,
                    "target": non_owner,
                    "value_wei": 17,
                    "transaction_succeeded": True,
                },
                {
                    "transaction_hash": "0xinvalid",
                    "source": None,
                    "target": owner_a,
                    "value_wei": 19,
                    "transaction_succeeded": True,
                },
            ],
        }

        result = extract_owner_to_owner_transactions.filter_owner_to_owner_interactions(payload)

        self.assertEqual(
            [record["transaction_hash"] for record in result["interactions"]],
            ["0xretained", "0xunknown"],
        )
        report = result["data_quality_report"]
        self.assertEqual(report["summary"]["input"], {"transactions": 8, "value_wei": 75})
        self.assertEqual(
            report["summary"]["owner_to_owner_candidates"],
            {"transactions": 5, "value_wei": 28},
        )
        self.assertEqual(report["summary"]["retained"], {"transactions": 2, "value_wei": 18})
        self.assertEqual(report["summary"]["retained_with_unknown_execution_status"], 1)
        removed_by_reason = {
            stage["exclusion_reason"]: stage["removed"]["transactions"]
            for stage in report["filter_stages"]
        }
        self.assertEqual(
            removed_by_reason,
            {
                "invalid_endpoint": 1,
                "excluded_address": 1,
                "non_owner_endpoint": 1,
                "failed_or_reverted": 1,
                "self_loop": 1,
                "zero_negative_or_invalid_value": 1,
            },
        )
        self.assertEqual(result["owner_vertex_count"], 2)
        self.assertEqual(result["owner_edge_count"], 2)

    def test_default_exclusions_cover_zero_burn_and_registries(self):
        self.assertEqual(
            extract_owner_to_owner_transactions.DEFAULT_EXCLUDED_ADDRESSES,
            {
                extract_owner_to_owner_transactions.ZERO_ADDRESS,
                extract_owner_to_owner_transactions.DEAD_ADDRESS,
                extract_owner_to_owner_transactions.IDENTITY_REGISTRY_ADDRESS,
                extract_owner_to_owner_transactions.REPUTATION_REGISTRY_ADDRESS,
            },
        )
