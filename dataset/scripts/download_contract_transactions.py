#!/usr/bin/env python3
"""Download Ethereum transactions related to a smart contract and build an interaction graph."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from http.client import IncompleteRead, RemoteDisconnected
import json
import os
from pathlib import Path
import socket
import ssl
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

USER_AGENT = "TrustWeir-Contract-Downloader/1.0"
DEFAULT_TX_OUTPUT_PATH = "contract_transactions.json"
DEFAULT_GRAPH_OUTPUT_PATH = "contract_interaction_graph.json"
DEFAULT_BLOCK_CHUNK = 2_000
ETHERSCAN_API_URL = "https://api.etherscan.io/v2/api"
ETHERSCAN_CHAIN_ID = "1"
ETHERSCAN_PAGE_SIZE = 1_000
ETHERSCAN_MIN_PAGE_SIZE = 100
ETHERSCAN_MAX_RESULT_WINDOW = 10_000
DEFAULT_HTTP_RETRIES = 3
DEFAULT_RETRY_BACKOFF_SECONDS = 1.0
DEFAULT_ETHERSCAN_MIN_INTERVAL_SECONDS = 0.4
ERC8004_ETHEREUM_CONTRACTS = {
    "identity_registry": "0x8004a169fb4a3325136eb29fa0ceb6d2e539a432",
    "reputation_registry": "0x8004baa17c55a88189ae136b182e5fda19de9b63",
}
ERC8004_ETHEREUM_DEPLOYMENT_BLOCK = 24_339_871
ERC8004_ETHEREUM_DEPLOYMENT_DATE = "2026-01-29"


class DownloadError(RuntimeError):
    pass


_LAST_ETHERSCAN_REQUEST_AT = 0.0


def _redact_api_key(text: str) -> str:
    if "apikey=" not in text:
        return text
    prefix, suffix = text.split("apikey=", 1)
    if "&" in suffix:
        _, rest = suffix.split("&", 1)
        return f"{prefix}apikey=<redacted>&{rest}"
    return f"{prefix}apikey=<redacted>"


def _throttle_etherscan_request(url: str) -> None:
    global _LAST_ETHERSCAN_REQUEST_AT
    if "api.etherscan.io" not in url:
        return
    now = time.monotonic()
    wait_time = DEFAULT_ETHERSCAN_MIN_INTERVAL_SECONDS - (now - _LAST_ETHERSCAN_REQUEST_AT)
    if wait_time > 0:
        time.sleep(wait_time)
    _LAST_ETHERSCAN_REQUEST_AT = time.monotonic()


def _is_timeout_exception(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return True
    if isinstance(exc, URLError) and isinstance(exc.reason, (TimeoutError, socket.timeout)):
        return True
    return "timed out" in str(exc).lower()


def _is_retryable_http_exception(exc: BaseException) -> bool:
    if _is_timeout_exception(exc):
        return True
    if isinstance(exc, ConnectionResetError):
        return True
    if isinstance(exc, IncompleteRead):
        return True
    if isinstance(exc, RemoteDisconnected):
        return True
    if isinstance(exc, ssl.SSLError):
        return True
    if isinstance(exc, URLError) and isinstance(exc.reason, ConnectionResetError):
        return True
    if isinstance(exc, URLError) and isinstance(exc.reason, IncompleteRead):
        return True
    if isinstance(exc, URLError) and isinstance(exc.reason, RemoteDisconnected):
        return True
    if isinstance(exc, URLError) and isinstance(exc.reason, ssl.SSLError):
        return True
    if "unexpected eof while reading" in str(exc).lower():
        return True
    if "remote end closed connection without response" in str(exc).lower():
        return True
    if "connection reset by peer" in str(exc).lower():
        return True
    return "incompleteread" in str(exc).lower()


def _http_get_json(url: str, timeout: int, retries: int = DEFAULT_HTTP_RETRIES) -> Any:
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    last_exc: BaseException | None = None
    for attempt in range(retries + 1):
        try:
            _throttle_etherscan_request(url)
            with urlopen(request, timeout=timeout) as response:
                charset = response.headers.get_content_charset() or "utf-8"
                return json.loads(response.read().decode(charset, errors="replace"))
        except (
            HTTPError,
            URLError,
            json.JSONDecodeError,
            TimeoutError,
            socket.timeout,
            ConnectionResetError,
            IncompleteRead,
            RemoteDisconnected,
            ssl.SSLError,
        ) as exc:
            last_exc = exc
            is_http_403 = isinstance(exc, HTTPError) and exc.code == 403
            if attempt >= retries or (not _is_retryable_http_exception(exc) and not is_http_403):
                safe_url = _redact_api_key(url)
                if is_http_403:
                    raise DownloadError(
                        "Request failed for "
                        f"{safe_url}: HTTP 403 Forbidden. "
                        "Etherscan rejected the request at the HTTP layer, which usually means "
                        "temporary edge/firewall blocking, an API-key/IP enforcement issue, or an "
                        "overly aggressive request pattern. Retry after a pause, verify the key is "
                        "an active Etherscan V2 key, or use rpc-logs mode."
                    ) from exc
                raise DownloadError(f"Request failed for {safe_url}: {exc}") from exc
            time.sleep(DEFAULT_RETRY_BACKOFF_SECONDS * (attempt + 1))
    raise DownloadError(f"Request failed for {_redact_api_key(url)}: {last_exc}")


def _http_post_json(url: str, payload: Any, timeout: int, retries: int = DEFAULT_HTTP_RETRIES) -> Any:
    request = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    last_exc: BaseException | None = None
    for attempt in range(retries + 1):
        try:
            with urlopen(request, timeout=timeout) as response:
                charset = response.headers.get_content_charset() or "utf-8"
                return json.loads(response.read().decode(charset, errors="replace"))
        except (
            HTTPError,
            URLError,
            json.JSONDecodeError,
            TimeoutError,
            socket.timeout,
            ConnectionResetError,
            IncompleteRead,
            RemoteDisconnected,
            ssl.SSLError,
        ) as exc:
            last_exc = exc
            if attempt >= retries or not _is_retryable_http_exception(exc):
                raise DownloadError(f"RPC request failed for {url}: {exc}") from exc
            time.sleep(DEFAULT_RETRY_BACKOFF_SECONDS * (attempt + 1))
    raise DownloadError(f"RPC request failed for {url}: {last_exc}")


def _normalize_address(value: str | None) -> str | None:
    if not value:
        return None
    return value.lower()


def _normalize_hex_block(value: str | int | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    if value.startswith("0x"):
        return int(value, 16)
    return int(value)


def _coerce_int(value: str | int | None) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.lower() == "0x":
        return None
    if isinstance(value, str) and value.startswith("0x"):
        return int(value, 16)
    return int(value)


def _rpc_call(rpc_url: str, method: str, params: list[Any], timeout: int) -> Any:
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    response = _http_post_json(rpc_url, payload, timeout)
    if "error" in response:
        raise DownloadError(f"RPC error for {method}: {response['error']}")
    return response["result"]


def _rpc_batch_call(rpc_url: str, calls: list[tuple[str, list[Any]]], timeout: int) -> list[Any]:
    payload = [
        {"jsonrpc": "2.0", "id": idx + 1, "method": method, "params": params}
        for idx, (method, params) in enumerate(calls)
    ]
    response = _http_post_json(rpc_url, payload, timeout)
    if not isinstance(response, list):
        raise DownloadError("RPC batch call did not return a list")

    indexed = {item["id"]: item for item in response}
    results: list[Any] = []
    for idx in range(1, len(calls) + 1):
        item = indexed[idx]
        if "error" in item:
            raise DownloadError(f"RPC batch error: {item['error']}")
        results.append(item["result"])
    return results


def _fetch_logs_for_range(
    rpc_url: str,
    contract_address: str,
    start_block: int,
    end_block: int,
    timeout: int,
) -> list[dict[str, Any]]:
    return _rpc_call(
        rpc_url,
        "eth_getLogs",
        [
            {
                "address": contract_address,
                "fromBlock": hex(start_block),
                "toBlock": hex(end_block),
            }
        ],
        timeout,
    )


def _discover_latest_block(rpc_url: str, timeout: int) -> int:
    return _normalize_hex_block(_rpc_call(rpc_url, "eth_blockNumber", [], timeout)) or 0


def _collect_transaction_hashes_from_logs(
    rpc_url: str,
    contract_address: str,
    start_block: int,
    end_block: int,
    block_chunk: int,
    timeout: int,
) -> list[str]:
    tx_hashes: list[str] = []
    seen: set[str] = set()
    current = start_block

    while current <= end_block:
        chunk_end = min(current + block_chunk - 1, end_block)
        try:
            logs = _fetch_logs_for_range(rpc_url, contract_address, current, chunk_end, timeout)
        except DownloadError:
            if block_chunk <= 1:
                raise
            smaller_chunk = max(1, block_chunk // 2)
            return _collect_transaction_hashes_from_logs(
                rpc_url,
                contract_address,
                current,
                end_block,
                smaller_chunk,
                timeout,
            )

        for entry in logs:
            tx_hash = entry.get("transactionHash")
            if isinstance(tx_hash, str) and tx_hash not in seen:
                seen.add(tx_hash)
                tx_hashes.append(tx_hash)
        current = chunk_end + 1

    return tx_hashes


def _fetch_transactions_and_receipts(
    rpc_url: str,
    tx_hashes: list[str],
    timeout: int,
    batch_size: int = 50,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    transactions: list[dict[str, Any]] = []
    receipts_by_hash: dict[str, dict[str, Any]] = {}

    for index in range(0, len(tx_hashes), batch_size):
        chunk = tx_hashes[index : index + batch_size]
        tx_calls = [("eth_getTransactionByHash", [tx_hash]) for tx_hash in chunk]
        receipt_calls = [("eth_getTransactionReceipt", [tx_hash]) for tx_hash in chunk]

        tx_results = _rpc_batch_call(rpc_url, tx_calls, timeout)
        receipt_results = _rpc_batch_call(rpc_url, receipt_calls, timeout)

        for tx, receipt in zip(tx_results, receipt_results, strict=True):
            if tx is None:
                continue
            tx_hash = tx.get("hash")
            if isinstance(tx_hash, str):
                transactions.append(tx)
                if isinstance(receipt, dict):
                    receipts_by_hash[tx_hash] = receipt

    return transactions, receipts_by_hash


def _etherscan_request(
    api_url: str,
    params: dict[str, Any],
    timeout: int,
) -> list[dict[str, Any]]:
    url = f"{api_url}?{urlencode(params)}"
    payload = _http_get_json(url, timeout)
    if not isinstance(payload, dict):
        raise DownloadError("Unexpected Etherscan response format")

    result = payload.get("result")
    message = str(payload.get("message", ""))
    status = str(payload.get("status", ""))

    if isinstance(result, list):
        return result
    if status == "0" and result == "No transactions found":
        return []
    raise DownloadError(f"Etherscan request failed: status={status} message={message} result={result}")


def _is_etherscan_result_window_error(exc: DownloadError) -> bool:
    return "Result window is too large" in str(exc)


def _is_timeout_error(exc: DownloadError) -> bool:
    return "timed out" in str(exc).lower()


def _is_retryable_download_error(exc: DownloadError) -> bool:
    cause = exc.__cause__
    if cause is not None and _is_retryable_http_exception(cause):
        return True
    text = str(exc).lower()
    return (
        "timed out" in text
        or "incompleteread" in text
        or "unexpected eof while reading" in text
        or "eof occurred in violation of protocol" in text
    )


def _fetch_etherscan_transactions(
    contract_address: str,
    api_key: str,
    api_url: str,
    start_block: int,
    end_block: int,
    timeout: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    common = {
        "chainid": ETHERSCAN_CHAIN_ID,
        "module": "account",
        "address": contract_address,
        "sort": "asc",
        "apikey": api_key,
    }

    normal = _fetch_etherscan_paginated(
        api_url,
        {**common, "action": "txlist"},
        start_block=start_block,
        end_block=end_block,
        timeout=timeout,
    )
    internal = _fetch_etherscan_paginated(
        api_url,
        {**common, "action": "txlistinternal"},
        start_block=start_block,
        end_block=end_block,
        timeout=timeout,
    )
    return normal, internal


def _fetch_etherscan_paginated(
    api_url: str,
    base_params: dict[str, Any],
    start_block: int,
    end_block: int,
    timeout: int,
    page_size: int = ETHERSCAN_PAGE_SIZE,
) -> list[dict[str, Any]]:
    if start_block > end_block:
        return []

    max_page = max(1, ETHERSCAN_MAX_RESULT_WINDOW // page_size)
    records: list[dict[str, Any]] = []
    try:
        for page in range(1, max_page + 1):
            page_records = _etherscan_request(
                api_url,
                {
                    **base_params,
                    "startblock": start_block,
                    "endblock": end_block,
                    "page": page,
                    "offset": page_size,
                },
                timeout,
            )
            records.extend(page_records)
            if len(page_records) < page_size:
                return records
    except DownloadError as exc:
        if _is_retryable_download_error(exc):
            if page_size > ETHERSCAN_MIN_PAGE_SIZE:
                smaller_page_size = max(ETHERSCAN_MIN_PAGE_SIZE, page_size // 2)
                return _fetch_etherscan_paginated(
                    api_url,
                    base_params,
                    start_block=start_block,
                    end_block=end_block,
                    timeout=timeout,
                    page_size=smaller_page_size,
                )
            if start_block < end_block:
                midpoint = (start_block + end_block) // 2
                left = _fetch_etherscan_paginated(
                    api_url,
                    base_params,
                    start_block=start_block,
                    end_block=midpoint,
                    timeout=timeout,
                    page_size=page_size,
                )
                right = _fetch_etherscan_paginated(
                    api_url,
                    base_params,
                    start_block=midpoint + 1,
                    end_block=end_block,
                    timeout=timeout,
                    page_size=page_size,
                )
                return _dedupe_transactions(left + right)
        if _is_etherscan_result_window_error(exc) and start_block < end_block:
            midpoint = (start_block + end_block) // 2
            left = _fetch_etherscan_paginated(
                api_url,
                base_params,
                start_block=start_block,
                end_block=midpoint,
                timeout=timeout,
                page_size=page_size,
            )
            right = _fetch_etherscan_paginated(
                api_url,
                base_params,
                start_block=midpoint + 1,
                end_block=end_block,
                timeout=timeout,
                page_size=page_size,
            )
            return _dedupe_transactions(left + right)
        raise

    if len(records) == max_page * page_size:
        if start_block == end_block:
            return records
        midpoint = (start_block + end_block) // 2
        left = _fetch_etherscan_paginated(
            api_url,
            base_params,
            start_block=start_block,
            end_block=midpoint,
            timeout=timeout,
            page_size=page_size,
        )
        right = _fetch_etherscan_paginated(
            api_url,
            base_params,
            start_block=midpoint + 1,
            end_block=end_block,
            timeout=timeout,
            page_size=page_size,
        )
        return _dedupe_transactions(left + right)

    return records


def _dedupe_transactions(transactions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for tx in transactions:
        tx_hash = tx.get("hash") or tx.get("transactionHash")
        if not isinstance(tx_hash, str):
            continue
        if tx_hash in seen:
            continue
        seen.add(tx_hash)
        deduped.append(tx)
    return deduped


def build_interaction_graph(
    transactions: list[dict[str, Any]],
    internal_transactions: list[dict[str, Any]] | None = None,
    include_zero_value_edges: bool = True,
) -> dict[str, Any]:
    internal_transactions = internal_transactions or []
    vertices: dict[str, dict[str, Any]] = {}
    edge_map: dict[tuple[str, str, str], dict[str, Any]] = {}

    def ensure_vertex(address: str) -> None:
        if address not in vertices:
            vertices[address] = {"id": address}

    def add_edge(
        source: str | None,
        target: str | None,
        tx_hash: str | None,
        block_number: int | None,
        value: int | None,
        interaction_type: str,
        contract_address: str | None,
    ) -> None:
        if not source or not target:
            return
        if not include_zero_value_edges and (value or 0) == 0:
            return
        ensure_vertex(source)
        ensure_vertex(target)
        key = (source, target, interaction_type)
        if key not in edge_map:
            edge_map[key] = {
                "source": source,
                "target": target,
                "interaction_type": interaction_type,
                "count": 0,
                "transaction_hashes": [],
                "first_block": block_number,
                "last_block": block_number,
                "total_value_wei": 0,
                "contract_addresses": [],
            }
        edge = edge_map[key]
        edge["count"] += 1
        if tx_hash:
            edge["transaction_hashes"].append(tx_hash)
        if block_number is not None:
            if edge["first_block"] is None or block_number < edge["first_block"]:
                edge["first_block"] = block_number
            if edge["last_block"] is None or block_number > edge["last_block"]:
                edge["last_block"] = block_number
        edge["total_value_wei"] += value or 0
        if contract_address and contract_address not in edge["contract_addresses"]:
            edge["contract_addresses"].append(contract_address)

    for tx in transactions:
        add_edge(
            _normalize_address(tx.get("from")),
            _normalize_address(tx.get("to")),
            tx.get("hash"),
            _coerce_int(tx.get("blockNumber")),
            _coerce_int(tx.get("value")),
            "external",
            _normalize_address(tx.get("contract_address")),
        )

    for tx in internal_transactions:
        add_edge(
            _normalize_address(tx.get("from")),
            _normalize_address(tx.get("to")),
            tx.get("hash") or tx.get("transactionHash"),
            _coerce_int(tx.get("blockNumber")),
            _coerce_int(tx.get("value")),
            "internal",
            _normalize_address(tx.get("contract_address")),
        )

    return {
        "vertex_count": len(vertices),
        "edge_count": len(edge_map),
        "vertices": sorted(vertices.values(), key=lambda item: item["id"]),
        "edges": sorted(
            edge_map.values(),
            key=lambda item: (item["source"], item["target"], item["interaction_type"]),
        ),
    }


def download_contract_activity_via_rpc_logs(
    contract_address: str,
    rpc_url: str,
    start_block: int,
    end_block: int | None,
    timeout: int,
    block_chunk: int,
) -> dict[str, Any]:
    latest_block = _discover_latest_block(rpc_url, timeout)
    effective_end_block = latest_block if end_block is None else end_block
    tx_hashes = _collect_transaction_hashes_from_logs(
        rpc_url,
        contract_address,
        start_block,
        effective_end_block,
        block_chunk,
        timeout,
    )
    transactions, receipts_by_hash = _fetch_transactions_and_receipts(rpc_url, tx_hashes, timeout)
    transactions = _dedupe_transactions(transactions)
    graph = build_interaction_graph(transactions)
    return {
        "source": "rpc-logs",
        "contract_address": contract_address,
        "start_block": start_block,
        "end_block": effective_end_block,
        "fetched_at": datetime.now(UTC).isoformat(),
        "total_transactions": len(transactions),
        "transactions": transactions,
        "receipts_by_hash": receipts_by_hash,
        "graph": graph,
    }


def download_contract_activity_via_etherscan(
    contract_address: str,
    api_key: str,
    api_url: str,
    start_block: int,
    end_block: int,
    timeout: int,
) -> dict[str, Any]:
    transactions, internal_transactions = _fetch_etherscan_transactions(
        contract_address=contract_address,
        api_key=api_key,
        api_url=api_url,
        start_block=start_block,
        end_block=end_block,
        timeout=timeout,
    )
    graph = build_interaction_graph(transactions, internal_transactions)
    return {
        "source": "etherscan",
        "contract_address": contract_address,
        "start_block": start_block,
        "end_block": end_block,
        "fetched_at": datetime.now(UTC).isoformat(),
        "total_transactions": len(transactions),
        "total_internal_transactions": len(internal_transactions),
        "transactions": transactions,
        "internal_transactions": internal_transactions,
        "graph": graph,
    }


def download_multi_contract_activity_via_etherscan(
    contract_addresses: list[str],
    api_key: str,
    api_url: str,
    start_block: int,
    end_block: int,
    timeout: int,
) -> dict[str, Any]:
    all_transactions: list[dict[str, Any]] = []
    all_internal_transactions: list[dict[str, Any]] = []
    contracts: list[dict[str, Any]] = []

    for contract_address in contract_addresses:
        payload = download_contract_activity_via_etherscan(
            contract_address=contract_address,
            api_key=api_key,
            api_url=api_url,
            start_block=start_block,
            end_block=end_block,
            timeout=timeout,
        )
        contracts.append(
            {
                "contract_address": contract_address,
                "source": payload["source"],
                "total_transactions": payload["total_transactions"],
                "total_internal_transactions": payload["total_internal_transactions"],
            }
        )
        all_transactions.extend(
            [{**tx, "contract_address": contract_address} for tx in payload["transactions"]]
        )
        all_internal_transactions.extend(
            [{**tx, "contract_address": contract_address} for tx in payload["internal_transactions"]]
        )

    all_transactions = _dedupe_transactions(all_transactions)
    all_internal_transactions = _dedupe_transactions(all_internal_transactions)
    graph = build_interaction_graph(all_transactions, all_internal_transactions)
    return {
        "source": "etherscan",
        "contract_addresses": contract_addresses,
        "start_block": start_block,
        "end_block": end_block,
        "fetched_at": datetime.now(UTC).isoformat(),
        "total_transactions": len(all_transactions),
        "total_internal_transactions": len(all_internal_transactions),
        "contracts": contracts,
        "transactions": all_transactions,
        "internal_transactions": all_internal_transactions,
        "graph": graph,
    }


def save_json(path: str, payload: Any) -> None:
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download Ethereum transactions related to a smart contract and build an interaction graph."
    )
    parser.add_argument("--contract-address", help="Ethereum contract address to analyze")
    parser.add_argument(
        "--contract-addresses",
        nargs="+",
        help="Analyze multiple contract addresses in one run",
    )
    parser.add_argument(
        "--erc8004-ethereum",
        action="store_true",
        help=(
            "Analyze the two known ERC-8004 Ethereum mainnet contracts "
            f"from {ERC8004_ETHEREUM_DEPLOYMENT_DATE} onward"
        ),
    )
    parser.add_argument(
        "--mode",
        choices=("etherscan", "rpc-logs"),
        default="etherscan",
        help="Collection strategy (default: %(default)s)",
    )
    parser.add_argument("--rpc-url", default=os.getenv("ETH_RPC_URL"), help="Ethereum JSON-RPC URL for rpc-logs mode")
    parser.add_argument(
        "--etherscan-api-key",
        default=os.getenv("ETHERSCAN_API_KEY"),
        help="Etherscan API key for etherscan mode",
    )
    parser.add_argument(
        "--etherscan-api-url",
        default=ETHERSCAN_API_URL,
        help="Etherscan-compatible API URL (default: %(default)s)",
    )
    parser.add_argument("--start-block", type=int, default=0, help="Start block number (default: %(default)s)")
    parser.add_argument(
        "--end-block",
        default="latest",
        help='End block number or "latest" (default: %(default)s)',
    )
    parser.add_argument(
        "--block-chunk",
        type=int,
        default=DEFAULT_BLOCK_CHUNK,
        help="Block range per eth_getLogs request in rpc-logs mode",
    )
    parser.add_argument(
        "--transactions-output",
        default=DEFAULT_TX_OUTPUT_PATH,
        help="Output JSON path for raw transactions and metadata",
    )
    parser.add_argument(
        "--graph-output",
        default=DEFAULT_GRAPH_OUTPUT_PATH,
        help="Output JSON path for the interaction graph",
    )
    parser.add_argument("--timeout", type=int, default=60, help="HTTP timeout in seconds")
    args = parser.parse_args()
    raw_contract_addresses: list[str] = []
    if args.erc8004_ethereum:
        raw_contract_addresses.extend(ERC8004_ETHEREUM_CONTRACTS.values())
    if args.contract_address:
        raw_contract_addresses.append(args.contract_address)
    if args.contract_addresses:
        raw_contract_addresses.extend(args.contract_addresses)

    contract_addresses = []
    seen_contracts: set[str] = set()
    for raw_address in raw_contract_addresses:
        contract_address = _normalize_address(raw_address)
        if not contract_address or not contract_address.startswith("0x") or len(contract_address) != 42:
            raise DownloadError("Contract address must be a 20-byte hex Ethereum address")
        if contract_address not in seen_contracts:
            seen_contracts.add(contract_address)
            contract_addresses.append(contract_address)
    if not contract_addresses:
        raise DownloadError("Provide at least one contract via --contract-address, --contract-addresses, or --erc8004-ethereum")

    end_block = None if args.end_block == "latest" else int(args.end_block)
    start_block = args.start_block
    if args.erc8004_ethereum and start_block == 0:
        start_block = ERC8004_ETHEREUM_DEPLOYMENT_BLOCK

    if args.mode == "etherscan":
        if not args.etherscan_api_key:
            raise DownloadError("etherscan mode requires --etherscan-api-key or ETHERSCAN_API_KEY")
        effective_end_block = 99_999_999 if end_block is None else end_block
        payload = download_multi_contract_activity_via_etherscan(
            contract_addresses=contract_addresses,
            api_key=args.etherscan_api_key,
            api_url=args.etherscan_api_url,
            start_block=start_block,
            end_block=effective_end_block,
            timeout=args.timeout,
        )
    else:
        if len(contract_addresses) != 1:
            raise DownloadError("rpc-logs mode currently supports exactly one contract address per run")
        if not args.rpc_url:
            raise DownloadError("rpc-logs mode requires --rpc-url or ETH_RPC_URL")
        payload = download_contract_activity_via_rpc_logs(
            contract_address=contract_addresses[0],
            rpc_url=args.rpc_url,
            start_block=start_block,
            end_block=end_block,
            timeout=args.timeout,
            block_chunk=args.block_chunk,
        )

    save_json(args.transactions_output, payload)
    save_json(args.graph_output, payload["graph"])
    print(
        f"Saved {payload['total_transactions']} transactions and "
        f"{payload['graph']['edge_count']} graph edges for "
        f"{', '.join(payload.get('contract_addresses', [payload.get('contract_address', '')]))}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
