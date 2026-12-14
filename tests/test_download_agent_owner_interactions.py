import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dataset.scripts import download_agent_owner_interactions
from dataset.scripts import render_user_interaction_graph


class OwnershipIntervalTests(unittest.TestCase):
    def test_builds_ownership_intervals_from_mint_and_transfer(self):
        events = [
            {
                "from": download_agent_owner_interactions.ZERO_ADDRESS,
                "to": "0x1111111111111111111111111111111111111111",
                "agent_id": 1,
                "position": download_agent_owner_interactions.ChainPosition(10, 0, 0),
            },
            {
                "from": "0x1111111111111111111111111111111111111111",
                "to": "0x2222222222222222222222222222222222222222",
                "agent_id": 1,
                "position": download_agent_owner_interactions.ChainPosition(20, 0, 0),
            },
        ]

        intervals = download_agent_owner_interactions.build_ownership_intervals(events)

        self.assertEqual(len(intervals), 2)
        self.assertEqual(intervals[0].owner, "0x1111111111111111111111111111111111111111")
        self.assertEqual(intervals[0].start.block_number, 10)
        self.assertEqual(intervals[0].end.block_number, 20)
        self.assertEqual(intervals[1].owner, "0x2222222222222222222222222222222222222222")
        self.assertIsNone(intervals[1].end)

    def test_matches_transaction_only_while_owner_controls_agent(self):
        owner = "0x1111111111111111111111111111111111111111"
        intervals = [
            download_agent_owner_interactions.OwnershipInterval(
                agent_id=1,
                owner=owner,
                start=download_agent_owner_interactions.ChainPosition(10, 0, 0),
                end=download_agent_owner_interactions.ChainPosition(20, 0, 0),
            )
        ]

        matched = download_agent_owner_interactions._match_transaction_to_interactions(
            tx={
                "hash": "0xaaa",
                "from": owner,
                "to": "0x3333333333333333333333333333333333333333",
                "blockNumber": "15",
                "transactionIndex": "0",
                "value": "7",
                "timeStamp": "100",
            },
            owner_address=owner,
            intervals=intervals,
            excluded_counterparties=set(),
            interaction_type="external",
        )
        unmatched = download_agent_owner_interactions._match_transaction_to_interactions(
            tx={
                "hash": "0xaab",
                "from": owner,
                "to": "0x3333333333333333333333333333333333333333",
                "blockNumber": "21",
                "transactionIndex": "0",
                "value": "7",
                "timeStamp": "100",
            },
            owner_address=owner,
            intervals=intervals,
            excluded_counterparties=set(),
            interaction_type="external",
        )

        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["agent_ids"], [1])
        self.assertIsNone(matched[0]["transaction_succeeded"])
        self.assertEqual(unmatched, [])

    def test_extracts_transaction_execution_status(self):
        self.assertTrue(
            download_agent_owner_interactions._transaction_succeeded(
                {"isError": "0", "txreceipt_status": "1"}
            )
        )
        self.assertFalse(
            download_agent_owner_interactions._transaction_succeeded(
                {"isError": "1", "txreceipt_status": "0"}
            )
        )
        self.assertFalse(
            download_agent_owner_interactions._transaction_succeeded(
                {"isError": "1"}
            )
        )
        self.assertIsNone(download_agent_owner_interactions._transaction_succeeded({}))


class UserGraphTests(unittest.TestCase):
    def test_builds_user_interaction_graph(self):
        owner = "0x1111111111111111111111111111111111111111"
        participant = "0x2222222222222222222222222222222222222222"
        intervals = [
            download_agent_owner_interactions.OwnershipInterval(
                agent_id=1,
                owner=owner,
                start=download_agent_owner_interactions.ChainPosition(10, 0, 0),
                end=None,
            )
        ]
        records = [
            {
                "transaction_hash": "0xaaa",
                "source": participant,
                "target": owner,
                "owner_address": owner,
                "agent_ids": [1],
                "interaction_type": "external",
                "block_number": 11,
                "value_wei": 3,
            },
            {
                "transaction_hash": "0xbbb",
                "source": owner,
                "target": participant,
                "owner_address": owner,
                "agent_ids": [1],
                "interaction_type": "internal",
                "block_number": 12,
                "value_wei": 5,
            },
        ]

        graph = download_agent_owner_interactions.build_user_interaction_graph(records, intervals)

        self.assertEqual(graph["vertex_count"], 2)
        self.assertEqual(graph["edge_count"], 2)
        owner_vertex = next(vertex for vertex in graph["vertices"] if vertex["id"] == owner)
        self.assertTrue(owner_vertex["is_agent_owner"])
        inbound_edge = next(edge for edge in graph["edges"] if edge["source"] == participant)
        self.assertEqual(inbound_edge["agent_ids"], [1])
        self.assertEqual(inbound_edge["count"], 1)


class DownloadFlowTests(unittest.TestCase):
    def test_etherscan_list_request_retries_api_rate_limit_response(self):
        responses = [
            {
                "status": "0",
                "message": "NOTOK",
                "result": "Max calls per sec rate limit reached (3/sec)",
            },
            {"status": "1", "message": "OK", "result": [{"id": 1}]},
        ]

        with (
            patch.object(download_agent_owner_interactions, "_http_get_json", side_effect=responses),
            patch.object(download_agent_owner_interactions.time, "sleep") as sleep,
        ):
            result = download_agent_owner_interactions._etherscan_list_request(
                "https://api.etherscan.io/v2/api",
                {"module": "logs", "action": "getLogs"},
                timeout=5,
            )

        self.assertEqual(result, [{"id": 1}])
        sleep.assert_called_once_with(
            download_agent_owner_interactions.DEFAULT_ETHERSCAN_RATE_LIMIT_BACKOFF_SECONDS
        )

    def test_fetch_transfer_logs_splits_range_on_retryable_download_error(self):
        calls = []

        def fake_list_request(api_url, params, timeout):
            calls.append((params["fromBlock"], params["toBlock"]))
            if params["fromBlock"] == 10 and params["toBlock"] == 20:
                err = download_agent_owner_interactions.DownloadError("Request failed: unexpected eof while reading")
                err.__cause__ = EOFError("unexpected eof while reading")
                raise err
            if params["fromBlock"] == 10 and params["toBlock"] == 15:
                return [
                    {
                        "transactionHash": "0xaaa",
                        "logIndex": "0x0",
                        "blockNumber": "12",
                        "transactionIndex": "0x0",
                        "topics": [],
                    }
                ]
            if params["fromBlock"] == 16 and params["toBlock"] == 20:
                return [
                    {
                        "transactionHash": "0xbbb",
                        "logIndex": "0x0",
                        "blockNumber": "18",
                        "transactionIndex": "0x0",
                        "topics": [],
                    }
                ]
            raise AssertionError(f"Unexpected params: {params}")

        with patch.object(
            download_agent_owner_interactions,
            "_etherscan_list_request",
            side_effect=fake_list_request,
        ):
            logs = download_agent_owner_interactions._fetch_transfer_logs(
                api_url="https://api.etherscan.io/v2/api",
                contract_address=download_agent_owner_interactions.IDENTITY_REGISTRY_ADDRESS,
                start_block=10,
                end_block=20,
                timeout=5,
                api_key="key",
            )

        self.assertEqual(len(logs), 2)
        self.assertEqual(calls[0], (10, 20))

    def test_download_agent_owner_interactions_uses_transfer_logs_and_owner_transactions(self):
        transfer_logs = [
            {
                "topics": [
                    download_agent_owner_interactions.ERC721_TRANSFER_TOPIC0,
                    "0x" + "0" * 64,
                    "0x" + "0" * 24 + "1111111111111111111111111111111111111111",
                    "0x1",
                ],
                "blockNumber": "10",
                "transactionIndex": "0",
                "logIndex": "0",
                "transactionHash": "0xmint",
            }
        ]

        with (
            patch.object(download_agent_owner_interactions, "_fetch_transfer_logs", return_value=transfer_logs),
            patch.object(
                download_agent_owner_interactions,
                "_fetch_address_transactions",
                return_value=(
                    [
                        {
                            "hash": "0xaaa",
                            "from": "0x2222222222222222222222222222222222222222",
                            "to": "0x1111111111111111111111111111111111111111",
                            "blockNumber": "11",
                            "transactionIndex": "0",
                            "value": "4",
                            "timeStamp": "123",
                        }
                    ],
                    [],
                ),
            ),
        ):
            payload = download_agent_owner_interactions.download_agent_owner_interactions_via_etherscan(
                api_key="key",
                api_url="https://api.etherscan.io/v2/api",
                start_block=10,
                end_block=20,
                timeout=5,
            )

        self.assertEqual(payload["interaction_transaction_count"], 1)
        self.assertEqual(payload["graph"]["vertex_count"], 2)
        self.assertEqual(payload["graph"]["edge_count"], 1)

    def test_collect_interaction_records_resumes_from_checkpoint(self):
        owner_a = "0x1111111111111111111111111111111111111111"
        owner_b = "0x2222222222222222222222222222222222222222"
        intervals = [
            download_agent_owner_interactions.OwnershipInterval(
                agent_id=1,
                owner=owner_a,
                start=download_agent_owner_interactions.ChainPosition(10, 0, 0),
                end=None,
            ),
            download_agent_owner_interactions.OwnershipInterval(
                agent_id=2,
                owner=owner_b,
                start=download_agent_owner_interactions.ChainPosition(10, 0, 0),
                end=None,
            ),
        ]
        checkpoint_payload = {
            "start_block": 10,
            "end_block": 20,
            "completed_owners": [owner_a],
            "owners": [{"owner_address": owner_a, "agent_ids": [1], "normal_transaction_count": 1, "internal_transaction_count": 0}],
            "interactions": [
                {
                    "transaction_hash": "0xaaa",
                    "source": "0x3333333333333333333333333333333333333333",
                    "target": owner_a,
                    "owner_address": owner_a,
                    "agent_ids": [1],
                    "interaction_type": "external",
                    "block_number": 11,
                    "value_wei": 1,
                }
            ],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            checkpoint_path = Path(tmpdir) / "checkpoint.json"
            checkpoint_path.write_text(json.dumps(checkpoint_payload), encoding="utf-8")

            with patch.object(
                download_agent_owner_interactions,
                "_fetch_address_transactions",
                return_value=(
                    [
                        {
                            "hash": "0xbbb",
                            "from": "0x4444444444444444444444444444444444444444",
                            "to": owner_b,
                            "blockNumber": "12",
                            "transactionIndex": "0",
                            "value": "2",
                            "timeStamp": "124",
                        }
                    ],
                    [],
                ),
            ) as fetch_mock:
                records, stats = download_agent_owner_interactions._collect_interaction_records(
                    ownership_intervals=intervals,
                    api_key="key",
                    api_url="https://api.etherscan.io/v2/api",
                    start_block=10,
                    end_block=20,
                    timeout=5,
                    checkpoint_path=str(checkpoint_path),
                    progress=download_agent_owner_interactions.ProgressReporter(enabled=False),
                )

        self.assertEqual(fetch_mock.call_count, 1)
        self.assertEqual(len(records), 2)
        self.assertEqual(len(stats["owners"]), 2)

    def test_collect_interaction_records_rejects_stale_checkpoint_interval(self):
        owner = "0x1111111111111111111111111111111111111111"
        intervals = [
            download_agent_owner_interactions.OwnershipInterval(
                agent_id=1,
                owner=owner,
                start=download_agent_owner_interactions.ChainPosition(10, 0, 0),
                end=None,
            )
        ]
        checkpoint_payload = {
            "start_block": 10,
            "end_block": 99_999_999,
            "completed_owners": [owner],
            "owners": [],
            "interactions": [],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            checkpoint_path = Path(tmpdir) / "checkpoint.json"
            checkpoint_path.write_text(json.dumps(checkpoint_payload), encoding="utf-8")

            with self.assertRaisesRegex(
                download_agent_owner_interactions.DownloadError,
                "Checkpoint interval does not match",
            ):
                download_agent_owner_interactions._collect_interaction_records(
                    ownership_intervals=intervals,
                    api_key="key",
                    api_url="https://api.etherscan.io/v2/api",
                    start_block=10,
                    end_block=20,
                    timeout=5,
                    checkpoint_path=str(checkpoint_path),
                )


class DatasetManifestTests(unittest.TestCase):
    def test_cli_defaults_to_frozen_paper_interval(self):
        args = download_agent_owner_interactions.build_argument_parser().parse_args([])

        self.assertEqual(
            args.start_block,
            download_agent_owner_interactions.ERC8004_ETHEREUM_DEPLOYMENT_BLOCK,
        )
        self.assertEqual(
            args.end_block,
            download_agent_owner_interactions.PAPER_DATASET_END_BLOCK,
        )
        self.assertEqual(args.end_block, 25_664_244)
        self.assertEqual(
            args.manifest_output,
            download_agent_owner_interactions.DEFAULT_MANIFEST_OUTPUT_PATH,
        )
        self.assertEqual(
            args.checkpoint_path,
            "agent_owner_interactions_through_2026-08-02.checkpoint.json",
        )

    def test_cli_accepts_end_date_and_latest(self):
        args = download_agent_owner_interactions.build_argument_parser().parse_args(["--end-date", "latest"])

        self.assertEqual(args.end_date, "latest")

    @patch.object(download_agent_owner_interactions, "_http_get_json")
    def test_resolves_calendar_date_to_end_of_day_block(self, http_get_json):
        http_get_json.return_value = {"status": "1", "result": "25103999"}

        block = download_agent_owner_interactions._resolve_end_date(
            end_date="2026-05-15",
            api_url="https://api.etherscan.io/v2/api",
            api_key="key",
            timeout=10,
        )

        self.assertEqual(block, 25_103_999)
        request_url = http_get_json.call_args.args[0]
        self.assertIn("action=getblocknobytime", request_url)
        self.assertIn("timestamp=1778889599", request_url)

    @patch.object(download_agent_owner_interactions, "_http_get_json")
    def test_resolves_latest_to_etherscan_head_block(self, http_get_json):
        http_get_json.return_value = {"jsonrpc": "2.0", "result": "0x17f5e00"}

        block = download_agent_owner_interactions._resolve_end_date(
            end_date="latest",
            api_url="https://api.etherscan.io/v2/api",
            api_key="key",
            timeout=10,
        )

        self.assertEqual(block, int("17f5e00", 16))
        request_url = http_get_json.call_args.args[0]
        self.assertIn("action=eth_blockNumber", request_url)

    def test_builds_manifest_with_provenance_hashes_and_counts(self):
        payload = {
            "source": "etherscan-owner-interactions",
            "start_block": download_agent_owner_interactions.ERC8004_ETHEREUM_DEPLOYMENT_BLOCK,
            "end_block": download_agent_owner_interactions.PAPER_DATASET_END_BLOCK,
            "fetched_at": "2026-05-16T01:00:00+00:00",
            "transfer_event_count": 10,
            "ownership_interval_count": 9,
            "interaction_transaction_count": 8,
            "owner_count": 7,
            "graph": {
                "vertex_count": 6,
                "edge_count": 5,
                "vertices": [],
                "edges": [],
            },
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            transactions_path = Path(tmpdir) / "interactions.json"
            graph_path = Path(tmpdir) / "graph.json"
            transactions_path.write_text('{"interactions":[]}', encoding="utf-8")
            graph_path.write_text('{"vertices":[],"edges":[]}', encoding="utf-8")

            manifest = download_agent_owner_interactions.build_dataset_manifest(
                payload=payload,
                transactions_output_path=transactions_path,
                graph_output_path=graph_path,
                collector_commit="abc123",
                collector_dirty=False,
            )

        self.assertEqual(manifest["schema"], "trustweir-owner-interactions-manifest/v1")
        self.assertEqual(manifest["chain"]["chain_id"], 1)
        self.assertEqual(
            manifest["contracts"],
            download_agent_owner_interactions.ERC8004_ETHEREUM_CONTRACTS,
        )
        self.assertEqual(manifest["collection"]["end_block"], 25_664_244)
        self.assertEqual(
            manifest["collection"]["end_block_timestamp_utc"],
            None,
        )
        self.assertEqual(
            manifest["collection"]["end_block_explorer_url"],
            "https://etherscan.io/block/25664244",
        )
        self.assertTrue(manifest["collection"]["end_block_inclusive"])
        self.assertEqual(manifest["collection"]["collector"]["git_commit"], "abc123")
        self.assertFalse(manifest["collection"]["collector"]["git_dirty"])
        self.assertEqual(manifest["counts"]["interaction_transactions"], 8)
        self.assertEqual(manifest["counts"]["graph_edges"], 5)
        self.assertEqual(len(manifest["files"]["owner_interactions"]["sha256"]), 64)
        self.assertEqual(len(manifest["files"]["derived_user_graph"]["sha256"]), 64)


class RenderUserGraphTests(unittest.TestCase):
    def test_render_user_graph_html_writes_html_file(self):
        graph = {
            "vertex_count": 2,
            "edge_count": 1,
            "vertices": [
                {"id": "a", "is_agent_owner": True, "agent_ids": [1], "agent_count": 1},
                {"id": "b", "is_agent_owner": False, "agent_ids": [], "agent_count": 0},
            ],
            "edges": [{"source": "a", "target": "b", "count": 1, "agent_ids": [1]}],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            graph_path = Path(tmpdir) / "graph.json"
            output_path = Path(tmpdir) / "graph.html"
            graph_path.write_text(json.dumps(graph), encoding="utf-8")
            written = render_user_interaction_graph.render_user_graph_html(
                graph_path=str(graph_path),
                output_path=str(output_path),
                max_nodes=100,
                min_edge_count=1,
            )
            html = written.read_text(encoding="utf-8")

        self.assertEqual(written, output_path)
        self.assertIn("User Interaction Graph", html)
        self.assertIn('"vertex_count":2', html)
        self.assertIn("indegree", html)
        self.assertIn("callee-owner", html)
        self.assertIn("owner-participant", html)
