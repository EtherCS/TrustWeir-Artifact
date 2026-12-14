import socket
import ssl
import unittest
from http.client import IncompleteRead, RemoteDisconnected
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from dataset.scripts import download_contract_transactions


class BuildInteractionGraphTests(unittest.TestCase):
    def test_coerce_int_accepts_empty_hex_marker(self):
        self.assertIsNone(download_contract_transactions._coerce_int("0x"))

    def test_builds_aggregated_edges_for_external_and_internal_calls(self):
        transactions = [
            {
                "hash": "0xaaa",
                "from": "0x1111111111111111111111111111111111111111",
                "to": "0x2222222222222222222222222222222222222222",
                "blockNumber": "0x10",
                "value": "0x5",
            },
            {
                "hash": "0xaab",
                "from": "0x1111111111111111111111111111111111111111",
                "to": "0x2222222222222222222222222222222222222222",
                "blockNumber": "0x11",
                "value": "0x7",
            },
        ]
        internal_transactions = [
            {
                "hash": "0xbbb",
                "from": "0x2222222222222222222222222222222222222222",
                "to": "0x3333333333333333333333333333333333333333",
                "blockNumber": "12",
                "value": "9",
            }
        ]

        graph = download_contract_transactions.build_interaction_graph(transactions, internal_transactions)

        self.assertEqual(graph["vertex_count"], 3)
        self.assertEqual(graph["edge_count"], 2)
        external_edge = next(edge for edge in graph["edges"] if edge["interaction_type"] == "external")
        self.assertEqual(external_edge["count"], 2)
        self.assertEqual(external_edge["total_value_wei"], 12)
        self.assertEqual(external_edge["first_block"], 16)
        self.assertEqual(external_edge["last_block"], 17)

    def test_skips_zero_value_edges_when_requested(self):
        graph = download_contract_transactions.build_interaction_graph(
            [
                {
                    "hash": "0xaaa",
                    "from": "0x1111111111111111111111111111111111111111",
                    "to": "0x2222222222222222222222222222222222222222",
                    "blockNumber": "0x10",
                    "value": "0x0",
                }
            ],
            include_zero_value_edges=False,
        )

        self.assertEqual(graph["vertex_count"], 0)
        self.assertEqual(graph["edge_count"], 0)


class RpcModeTests(unittest.TestCase):
    def test_rpc_log_mode_collects_hashes_and_builds_graph(self):
        contract = "0x9999999999999999999999999999999999999999"

        def fake_rpc_call(rpc_url, method, params, timeout):
            if method == "eth_blockNumber":
                return "0x11"
            if method == "eth_getLogs":
                block_filter = params[0]
                if block_filter["fromBlock"] == "0x0" and block_filter["toBlock"] == "0x11":
                    return [{"transactionHash": "0xaaa"}]
            raise AssertionError(f"Unexpected RPC call: {method} {params}")

        def fake_batch_call(rpc_url, calls, timeout):
            method = calls[0][0]
            if method == "eth_getTransactionByHash":
                return [
                    {
                        "hash": "0xaaa",
                        "from": "0x1111111111111111111111111111111111111111",
                        "to": contract,
                        "blockNumber": "0x11",
                        "value": "0x0",
                    }
                ]
            if method == "eth_getTransactionReceipt":
                return [{"transactionHash": "0xaaa", "status": "0x1"}]
            raise AssertionError(f"Unexpected batch call: {method}")

        with (
            patch.object(download_contract_transactions, "_rpc_call", side_effect=fake_rpc_call),
            patch.object(download_contract_transactions, "_rpc_batch_call", side_effect=fake_batch_call),
        ):
            payload = download_contract_transactions.download_contract_activity_via_rpc_logs(
                contract_address=contract,
                rpc_url="https://rpc.example",
                start_block=0,
                end_block=None,
                timeout=5,
                block_chunk=32,
            )

        self.assertEqual(payload["total_transactions"], 1)
        self.assertEqual(payload["graph"]["vertex_count"], 2)
        self.assertEqual(payload["graph"]["edge_count"], 1)
        self.assertIn("0xaaa", payload["receipts_by_hash"])


class EtherscanModeTests(unittest.TestCase):
    def test_redacts_api_key_from_error_messages(self):
        error = HTTPError(
            "https://api.etherscan.io/v2/api?apikey=SECRET&module=account",
            403,
            "Forbidden",
            hdrs=None,
            fp=None,
        )

        with (
            patch.object(download_contract_transactions, "urlopen", side_effect=error),
            patch.object(download_contract_transactions.time, "sleep", return_value=None),
        ):
            with self.assertRaises(download_contract_transactions.DownloadError) as ctx:
                download_contract_transactions._http_get_json(
                    "https://api.etherscan.io/v2/api?apikey=SECRET&module=account",
                    timeout=1,
                    retries=0,
                )

        self.assertIn("apikey=<redacted>", str(ctx.exception))
        self.assertNotIn("apikey=SECRET", str(ctx.exception))
        self.assertIn("HTTP 403 Forbidden", str(ctx.exception))

    def test_http_get_json_retries_timeout_errors(self):
        responses = [
            TimeoutError("The read operation timed out"),
            socket.timeout("The read operation timed out"),
            b'{"status":"1","message":"OK","result":[]}',
        ]

        class FakeHeaders:
            @staticmethod
            def get_content_charset():
                return "utf-8"

        class FakeResponse:
            headers = FakeHeaders()

            def __init__(self, payload):
                self._payload = payload

            def read(self):
                return self._payload

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        def fake_urlopen(request, timeout):
            response = responses.pop(0)
            if isinstance(response, BaseException):
                raise response
            return FakeResponse(response)

        with (
            patch.object(download_contract_transactions, "urlopen", side_effect=fake_urlopen),
            patch.object(download_contract_transactions.time, "sleep", return_value=None),
        ):
            payload = download_contract_transactions._http_get_json("https://example.test", timeout=1, retries=2)

        self.assertEqual(payload["result"], [])

    def test_http_get_json_retries_incomplete_read(self):
        responses = [
            IncompleteRead(b'{"status":"1","message":"OK","result":[', 10),
            b'{"status":"1","message":"OK","result":[]}',
        ]

        class FakeHeaders:
            @staticmethod
            def get_content_charset():
                return "utf-8"

        class FakeResponse:
            headers = FakeHeaders()

            def __init__(self, payload):
                self._payload = payload

            def read(self):
                return self._payload

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        def fake_urlopen(request, timeout):
            response = responses.pop(0)
            if isinstance(response, BaseException):
                raise response
            return FakeResponse(response)

        with (
            patch.object(download_contract_transactions, "urlopen", side_effect=fake_urlopen),
            patch.object(download_contract_transactions.time, "sleep", return_value=None),
        ):
            payload = download_contract_transactions._http_get_json("https://example.test", timeout=1, retries=1)

        self.assertEqual(payload["result"], [])

    def test_http_get_json_retries_ssl_eof_errors(self):
        responses = [
            URLError(ssl.SSLError("EOF occurred in violation of protocol")),
            b'{"status":"1","message":"OK","result":[]}',
        ]

        class FakeHeaders:
            @staticmethod
            def get_content_charset():
                return "utf-8"

        class FakeResponse:
            headers = FakeHeaders()

            def __init__(self, payload):
                self._payload = payload

            def read(self):
                return self._payload

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        def fake_urlopen(request, timeout):
            response = responses.pop(0)
            if isinstance(response, BaseException):
                raise response
            return FakeResponse(response)

        with (
            patch.object(download_contract_transactions, "urlopen", side_effect=fake_urlopen),
            patch.object(download_contract_transactions.time, "sleep", return_value=None),
        ):
            payload = download_contract_transactions._http_get_json("https://example.test", timeout=1, retries=1)

        self.assertEqual(payload["result"], [])

    def test_http_get_json_retries_remote_disconnected(self):
        responses = [
            RemoteDisconnected("Remote end closed connection without response"),
            b'{"status":"1","message":"OK","result":[]}',
        ]

        class FakeHeaders:
            @staticmethod
            def get_content_charset():
                return "utf-8"

        class FakeResponse:
            headers = FakeHeaders()

            def __init__(self, payload):
                self._payload = payload

            def read(self):
                return self._payload

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        def fake_urlopen(request, timeout):
            response = responses.pop(0)
            if isinstance(response, BaseException):
                raise response
            return FakeResponse(response)

        with (
            patch.object(download_contract_transactions, "urlopen", side_effect=fake_urlopen),
            patch.object(download_contract_transactions.time, "sleep", return_value=None),
        ):
            payload = download_contract_transactions._http_get_json("https://example.test", timeout=1, retries=1)

        self.assertEqual(payload["result"], [])

    def test_http_get_json_retries_connection_reset(self):
        responses = [
            URLError(ConnectionResetError(54, "Connection reset by peer")),
            b'{"status":"1","message":"OK","result":[]}',
        ]

        class FakeHeaders:
            @staticmethod
            def get_content_charset():
                return "utf-8"

        class FakeResponse:
            headers = FakeHeaders()

            def __init__(self, payload):
                self._payload = payload

            def read(self):
                return self._payload

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        def fake_urlopen(request, timeout):
            response = responses.pop(0)
            if isinstance(response, BaseException):
                raise response
            return FakeResponse(response)

        with (
            patch.object(download_contract_transactions, "urlopen", side_effect=fake_urlopen),
            patch.object(download_contract_transactions.time, "sleep", return_value=None),
        ):
            payload = download_contract_transactions._http_get_json("https://example.test", timeout=1, retries=1)

        self.assertEqual(payload["result"], [])

    def test_fetch_etherscan_transactions_uses_v2_shape_and_pagination(self):
        calls = []

        def fake_request(api_url, params, timeout):
            calls.append((api_url, params.copy()))
            if params["action"] == "txlist":
                return [{"hash": "0xaaa"}] if params["page"] == 1 else []
            if params["action"] == "txlistinternal":
                return [{"hash": "0xbbb"}] if params["page"] == 1 else []
            raise AssertionError(f"Unexpected action: {params['action']}")

        with patch.object(download_contract_transactions, "_etherscan_request", side_effect=fake_request):
            normal, internal = download_contract_transactions._fetch_etherscan_transactions(
                contract_address="0x9999999999999999999999999999999999999999",
                api_key="key",
                api_url="https://api.etherscan.io/v2/api",
                start_block=24_339_871,
                end_block=99_999_999,
                timeout=5,
            )

        self.assertEqual(normal, [{"hash": "0xaaa"}])
        self.assertEqual(internal, [{"hash": "0xbbb"}])
        self.assertEqual(calls[0][0], "https://api.etherscan.io/v2/api")
        self.assertEqual(calls[0][1]["chainid"], download_contract_transactions.ETHERSCAN_CHAIN_ID)
        self.assertEqual(calls[0][1]["offset"], download_contract_transactions.ETHERSCAN_PAGE_SIZE)
        self.assertEqual(calls[0][1]["page"], 1)

    def test_fetch_etherscan_paginated_splits_large_result_windows(self):
        calls = []

        def fake_request(api_url, params, timeout):
            calls.append((params["startblock"], params["endblock"], params["page"]))
            if params["startblock"] == 0 and params["endblock"] == 100:
                raise download_contract_transactions.DownloadError(
                    "Etherscan request failed: status=0 message=Result window is too large, "
                    "PageNo x Offset size must be less than or equal to 10000 result=None"
                )
            if params["startblock"] == 0 and params["endblock"] == 50:
                return [{"hash": "0xaaa"}] if params["page"] == 1 else []
            if params["startblock"] == 51 and params["endblock"] == 100:
                return [{"hash": "0xbbb"}] if params["page"] == 1 else []
            raise AssertionError(f"Unexpected params: {params}")

        with patch.object(download_contract_transactions, "_etherscan_request", side_effect=fake_request):
            records = download_contract_transactions._fetch_etherscan_paginated(
                "https://api.etherscan.io/v2/api",
                {
                    "chainid": "1",
                    "module": "account",
                    "action": "txlist",
                    "address": "0x9999999999999999999999999999999999999999",
                    "sort": "asc",
                    "apikey": "key",
                },
                start_block=0,
                end_block=100,
                timeout=5,
            )

        self.assertEqual(records, [{"hash": "0xaaa"}, {"hash": "0xbbb"}])
        self.assertEqual(calls[0], (0, 100, 1))

    def test_fetch_etherscan_paginated_reduces_page_size_on_timeout(self):
        calls = []

        def fake_request(api_url, params, timeout):
            calls.append((params["startblock"], params["endblock"], params["page"], params["offset"]))
            if params["offset"] == 1_000:
                raise download_contract_transactions.DownloadError(
                    "Request failed for https://api.etherscan.io/v2/api: The read operation timed out"
                )
            return [{"hash": "0xaaa"}] if params["page"] == 1 else []

        with patch.object(download_contract_transactions, "_etherscan_request", side_effect=fake_request):
            records = download_contract_transactions._fetch_etherscan_paginated(
                "https://api.etherscan.io/v2/api",
                {
                    "chainid": "1",
                    "module": "account",
                    "action": "txlist",
                    "address": "0x9999999999999999999999999999999999999999",
                    "sort": "asc",
                    "apikey": "key",
                },
                start_block=0,
                end_block=100,
                timeout=5,
            )

        self.assertEqual(records, [{"hash": "0xaaa"}])
        self.assertEqual(calls[0], (0, 100, 1, 1_000))
        self.assertEqual(calls[1], (0, 100, 1, 500))

    def test_fetch_etherscan_paginated_reduces_page_size_on_ssl_eof_error(self):
        calls = []

        def fake_request(api_url, params, timeout):
            calls.append((params["startblock"], params["endblock"], params["page"], params["offset"]))
            if params["offset"] == 1_000:
                err = download_contract_transactions.DownloadError(
                    "Request failed for https://api.etherscan.io/v2/api: "
                    "<urlopen error [SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol>"
                )
                err.__cause__ = URLError(ssl.SSLError("UNEXPECTED_EOF_WHILE_READING"))
                raise err
            return [{"hash": "0xaaa"}] if params["page"] == 1 else []

        with patch.object(download_contract_transactions, "_etherscan_request", side_effect=fake_request):
            records = download_contract_transactions._fetch_etherscan_paginated(
                "https://api.etherscan.io/v2/api",
                {
                    "chainid": "1",
                    "module": "account",
                    "action": "txlist",
                    "address": "0x9999999999999999999999999999999999999999",
                    "sort": "asc",
                    "apikey": "key",
                },
                start_block=0,
                end_block=100,
                timeout=5,
            )

        self.assertEqual(records, [{"hash": "0xaaa"}])
        self.assertEqual(calls[0], (0, 100, 1, 1_000))
        self.assertEqual(calls[1], (0, 100, 1, 500))

    def test_etherscan_mode_combines_normal_and_internal_transactions(self):
        normal = [
            {
                "hash": "0xaaa",
                "from": "0x1111111111111111111111111111111111111111",
                "to": "0x9999999999999999999999999999999999999999",
                "blockNumber": "100",
                "value": "1",
            }
        ]
        internal = [
            {
                "hash": "0xbbb",
                "from": "0x9999999999999999999999999999999999999999",
                "to": "0x2222222222222222222222222222222222222222",
                "blockNumber": "101",
                "value": "2",
            }
        ]

        with patch.object(
            download_contract_transactions,
            "_fetch_etherscan_transactions",
            return_value=(normal, internal),
        ):
            payload = download_contract_transactions.download_contract_activity_via_etherscan(
                contract_address="0x9999999999999999999999999999999999999999",
                api_key="key",
                api_url="https://api.etherscan.io/api",
                start_block=0,
                end_block=999,
                timeout=5,
            )

        self.assertEqual(payload["total_transactions"], 1)
        self.assertEqual(payload["total_internal_transactions"], 1)
        self.assertEqual(payload["graph"]["vertex_count"], 3)
        self.assertEqual(payload["graph"]["edge_count"], 2)

    def test_multi_contract_etherscan_mode_merges_contracts(self):
        def fake_single_contract(contract_address, api_key, api_url, start_block, end_block, timeout):
            if contract_address.endswith("a432"):
                return {
                    "source": "etherscan",
                    "contract_address": contract_address,
                    "total_transactions": 1,
                    "total_internal_transactions": 0,
                    "transactions": [
                        {
                            "hash": "0xaaa",
                            "from": "0x1111111111111111111111111111111111111111",
                            "to": contract_address,
                            "blockNumber": "24339880",
                            "value": "0",
                        }
                    ],
                    "internal_transactions": [],
                    "graph": {},
                }
            return {
                "source": "etherscan",
                "contract_address": contract_address,
                "total_transactions": 1,
                "total_internal_transactions": 1,
                "transactions": [
                    {
                        "hash": "0xbbb",
                        "from": "0x2222222222222222222222222222222222222222",
                        "to": contract_address,
                        "blockNumber": "24339890",
                        "value": "0",
                    }
                ],
                "internal_transactions": [
                    {
                        "hash": "0xccc",
                        "from": contract_address,
                        "to": "0x3333333333333333333333333333333333333333",
                        "blockNumber": "24339891",
                        "value": "1",
                    }
                ],
                "graph": {},
            }

        with patch.object(
            download_contract_transactions,
            "download_contract_activity_via_etherscan",
            side_effect=fake_single_contract,
        ):
            payload = download_contract_transactions.download_multi_contract_activity_via_etherscan(
                contract_addresses=[
                    "0x8004a169fb4a3325136eb29fa0ceb6d2e539a432",
                    "0x8004baa17c55a88189ae136b182e5fda19de9b63",
                ],
                api_key="key",
                api_url="https://api.etherscan.io/api",
                start_block=24_339_871,
                end_block=999,
                timeout=5,
            )

        self.assertEqual(payload["total_transactions"], 2)
        self.assertEqual(payload["total_internal_transactions"], 1)
        self.assertEqual(len(payload["contracts"]), 2)
        self.assertEqual(payload["graph"]["edge_count"], 3)
