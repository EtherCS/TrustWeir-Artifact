#!/usr/bin/env python3
"""Download user interactions with ERC-8004 agents by tracing agent owners over time."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import UTC, date, datetime, time as datetime_time
import hashlib
from http.client import IncompleteRead, RemoteDisconnected
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DEFAULT_TX_OUTPUT_PATH = "agent_owner_interactions.json"
DEFAULT_GRAPH_OUTPUT_PATH = "user_interaction_graph.json"
DEFAULT_CHECKPOINT_PATH = "agent_owner_interactions_through_2026-08-02.checkpoint.json"
DEFAULT_MANIFEST_OUTPUT_PATH = "agent_owner_interactions_manifest.json"
USER_AGENT = "TrustWeir-Agent-Owner-Downloader/1.0"
ETHERSCAN_API_URL = "https://api.etherscan.io/v2/api"
ETHERSCAN_CHAIN_ID = "1"
ETHERSCAN_COLLECTION_MODE = "etherscan-v2-account-and-logs"
ETHERSCAN_LOG_PAGE_SIZE = 200
ETHERSCAN_ACCOUNT_PAGE_SIZE = 200
ETHERSCAN_MIN_PAGE_SIZE = 100
ETHERSCAN_MAX_RESULT_WINDOW = 10_000
DEFAULT_HTTP_RETRIES = 3
DEFAULT_RETRY_BACKOFF_SECONDS = 1.0
DEFAULT_ETHERSCAN_MIN_INTERVAL_SECONDS = 0.75
DEFAULT_ETHERSCAN_RATE_LIMIT_RETRIES = 6
DEFAULT_ETHERSCAN_RATE_LIMIT_BACKOFF_SECONDS = 2.0
ERC8004_ETHEREUM_CONTRACTS = {
    "identity_registry": "0x8004a169fb4a3325136eb29fa0ceb6d2e539a432",
    "reputation_registry": "0x8004baa17c55a88189ae136b182e5fda19de9b63",
}
ERC8004_ETHEREUM_DEPLOYMENT_BLOCK = 24_339_871
PAPER_DATASET_END_BLOCK = 25_664_244
PAPER_DATASET_END_DATE = "2026-08-02"
PAPER_DATASET_START_TIMESTAMP_UTC = "2026-01-29T10:20:23Z"
PAPER_DATASET_END_TIMESTAMP_UTC = None
PAPER_DATASET_START_BLOCK_URL = "https://etherscan.io/block/24339871"
PAPER_DATASET_END_BLOCK_URL = "https://etherscan.io/block/25664244"
IDENTITY_REGISTRY_ADDRESS = ERC8004_ETHEREUM_CONTRACTS["identity_registry"]
REPUTATION_REGISTRY_ADDRESS = ERC8004_ETHEREUM_CONTRACTS["reputation_registry"]
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"
ERC721_TRANSFER_TOPIC0 = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


class DownloadError(RuntimeError):
    pass


_LAST_ETHERSCAN_REQUEST_AT = 0.0


@dataclass(frozen=True, order=True)
class ChainPosition:
    block_number: int
    transaction_index: int
    log_index: int = -1


@dataclass(frozen=True)
class OwnershipInterval:
    agent_id: int
    owner: str
    start: ChainPosition
    end: ChainPosition | None


class ProgressReporter:
    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled

    def log(self, message: str) -> None:
        if not self.enabled:
            return
        now = datetime.now().strftime("%H:%M:%S")
        print(f"[{now}] {message}", flush=True)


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
                        "an active Etherscan V2 key, or try again later."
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


def _save_json(path: str, payload: Any) -> None:
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def _load_json(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as input_file:
        for chunk in iter(lambda: input_file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git_provenance(repo_root: Path | None = None) -> tuple[str | None, bool | None]:
    root = repo_root or Path(__file__).resolve().parents[2]
    try:
        commit = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    except (FileNotFoundError, subprocess.CalledProcessError):
        return None, None
    return commit or None, bool(status.strip())


def _manifest_file_entry(path: str | Path) -> dict[str, Any]:
    file_path = Path(path)
    return {
        "path": str(file_path),
        "size_bytes": file_path.stat().st_size,
        "sha256": _sha256_file(file_path),
    }


def build_dataset_manifest(
    *,
    payload: dict[str, Any],
    transactions_output_path: str | Path,
    graph_output_path: str | Path,
    collector_commit: str | None = None,
    collector_dirty: bool | None = None,
) -> dict[str, Any]:
    if collector_commit is None and collector_dirty is None:
        collector_commit, collector_dirty = _git_provenance()

    start_block = int(payload["start_block"])
    end_block = int(payload["end_block"])
    graph = payload["graph"]
    return {
        "schema": "trustweir-owner-interactions-manifest/v1",
        "dataset": "erc8004-agent-owner-interactions-ethereum-mainnet",
        "manifest_created_at_utc": datetime.now(UTC).isoformat(),
        "chain": {
            "name": "ethereum-mainnet",
            "chain_id": int(ETHERSCAN_CHAIN_ID),
        },
        "contracts": ERC8004_ETHEREUM_CONTRACTS,
        "collection": {
            "mode": ETHERSCAN_COLLECTION_MODE,
            "source": payload["source"],
            "collected_at_utc": payload["fetched_at"],
            "start_block": start_block,
            "start_block_timestamp_utc": (
                PAPER_DATASET_START_TIMESTAMP_UTC
                if start_block == ERC8004_ETHEREUM_DEPLOYMENT_BLOCK
                else None
            ),
            "start_block_explorer_url": (
                PAPER_DATASET_START_BLOCK_URL
                if start_block == ERC8004_ETHEREUM_DEPLOYMENT_BLOCK
                else None
            ),
            "end_block": end_block,
            "requested_end_date": payload.get("requested_end_date"),
            "end_block_resolution": payload.get("end_block_resolution"),
            "end_block_timestamp_utc": (
                PAPER_DATASET_END_TIMESTAMP_UTC
                if end_block == PAPER_DATASET_END_BLOCK
                else None
            ),
            "end_block_explorer_url": (
                PAPER_DATASET_END_BLOCK_URL
                if end_block == PAPER_DATASET_END_BLOCK
                else None
            ),
            "end_block_inclusive": True,
            "collector": {
                "script": "dataset/scripts/download_agent_owner_interactions.py",
                "git_commit": collector_commit,
                "git_dirty": collector_dirty,
            },
        },
        "files": {
            "owner_interactions": _manifest_file_entry(transactions_output_path),
            "derived_user_graph": _manifest_file_entry(graph_output_path),
        },
        "counts": {
            "transfer_events": int(payload["transfer_event_count"]),
            "ownership_intervals": int(payload["ownership_interval_count"]),
            "interaction_transactions": int(payload["interaction_transaction_count"]),
            "owners_processed": int(payload["owner_count"]),
            "graph_vertices": int(graph["vertex_count"]),
            "graph_edges": int(graph["edge_count"]),
        },
    }


def _load_checkpoint(path: str) -> dict[str, Any] | None:
    checkpoint = Path(path)
    if not checkpoint.exists():
        return None
    return _load_json(path)


def _save_checkpoint(path: str, payload: dict[str, Any]) -> None:
    _save_json(path, payload)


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


def _binary_status(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in {0, 1}:
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "success", "succeeded", "ok"}:
            return True
        if normalized in {"0", "false", "failure", "failed", "error", "reverted"}:
            return False
    return None


def _transaction_succeeded(tx: dict[str, Any]) -> bool | None:
    receipt_status = _binary_status(tx.get("txreceipt_status"))
    is_error = _binary_status(tx.get("isError"))
    if receipt_status is False or is_error is True:
        return False
    if receipt_status is True or is_error is False:
        return True
    return None


def _rpc_call(rpc_url: str, method: str, params: list[Any], timeout: int) -> Any:
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    response = _http_post_json(rpc_url, payload, timeout)
    if "error" in response:
        raise DownloadError(f"RPC error for {method}: {response['error']}")
    return response["result"]


def _discover_latest_block(rpc_url: str, timeout: int) -> int:
    return _normalize_hex_block(_rpc_call(rpc_url, "eth_blockNumber", [], timeout)) or 0


def _etherscan_block_for_timestamp(*, api_url: str, api_key: str, timestamp: int, timeout: int) -> int:
    payload = _http_get_json(
        f"{api_url}?{urlencode({'chainid': ETHERSCAN_CHAIN_ID, 'module': 'block', 'action': 'getblocknobytime', 'timestamp': timestamp, 'closest': 'before', 'apikey': api_key})}",
        timeout,
    )
    if not isinstance(payload, dict) or str(payload.get("status")) != "1":
        raise DownloadError(f"Etherscan could not resolve timestamp {timestamp}: {payload}")
    try:
        return int(payload["result"])
    except (KeyError, TypeError, ValueError) as exc:
        raise DownloadError(f"Etherscan returned an invalid block for timestamp {timestamp}: {payload}") from exc


def _etherscan_latest_block(*, api_url: str, api_key: str, timeout: int) -> int:
    payload = _http_get_json(
        f"{api_url}?{urlencode({'chainid': ETHERSCAN_CHAIN_ID, 'module': 'proxy', 'action': 'eth_blockNumber', 'apikey': api_key})}",
        timeout,
    )
    if not isinstance(payload, dict) or "result" not in payload:
        raise DownloadError(f"Etherscan could not resolve the latest block: {payload}")
    latest = _normalize_hex_block(payload.get("result"))
    if latest is None:
        raise DownloadError(f"Etherscan returned an invalid latest block: {payload}")
    return latest


def _resolve_end_date(*, end_date: str, api_url: str, api_key: str, timeout: int) -> int:
    normalized = end_date.strip().lower()
    if normalized == "latest":
        return _etherscan_latest_block(api_url=api_url, api_key=api_key, timeout=timeout)
    try:
        requested_date = date.fromisoformat(end_date)
    except ValueError as exc:
        raise DownloadError("--end-date must be YYYY-MM-DD or latest") from exc
    end_of_day = datetime.combine(requested_date, datetime_time.max, tzinfo=UTC)
    return _etherscan_block_for_timestamp(
        api_url=api_url,
        api_key=api_key,
        timestamp=int(end_of_day.timestamp()),
        timeout=timeout,
    )


def _etherscan_list_request(api_url: str, params: dict[str, Any], timeout: int) -> list[dict[str, Any]]:
    url = f"{api_url}?{urlencode(params)}"
    for attempt in range(DEFAULT_ETHERSCAN_RATE_LIMIT_RETRIES + 1):
        payload = _http_get_json(url, timeout)
        if not isinstance(payload, dict):
            raise DownloadError("Unexpected Etherscan response format")

        result = payload.get("result")
        status = str(payload.get("status", ""))
        message = str(payload.get("message", ""))
        response_text = f"{status} {message} {result}".lower()
        is_rate_limited = (
            "max calls per sec" in response_text
            or "rate limit" in response_text
            or "rate-limit" in response_text
        )
        if is_rate_limited:
            if attempt >= DEFAULT_ETHERSCAN_RATE_LIMIT_RETRIES:
                raise DownloadError(
                    "Etherscan request remained rate-limited after "
                    f"{DEFAULT_ETHERSCAN_RATE_LIMIT_RETRIES} retries: "
                    f"status={status} message={message} result={result}"
                )
            time.sleep(DEFAULT_ETHERSCAN_RATE_LIMIT_BACKOFF_SECONDS * (attempt + 1))
            continue

        if isinstance(result, list):
            return result
        if status == "0" and result in {"No transactions found", "No records found", None}:
            return []
        raise DownloadError(f"Etherscan request failed: status={status} message={message} result={result}")


def _is_etherscan_result_window_error(exc: DownloadError) -> bool:
    return "Result window is too large" in str(exc)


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


def _fetch_etherscan_paginated(
    api_url: str,
    base_params: dict[str, Any],
    start_block: int,
    end_block: int,
    timeout: int,
    page_size: int = ETHERSCAN_ACCOUNT_PAGE_SIZE,
) -> list[dict[str, Any]]:
    if start_block > end_block:
        return []

    max_page = max(1, ETHERSCAN_MAX_RESULT_WINDOW // page_size)
    records: list[dict[str, Any]] = []
    try:
        for page in range(1, max_page + 1):
            page_records = _etherscan_list_request(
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


def _fetch_transfer_logs(
    api_url: str,
    contract_address: str,
    start_block: int,
    end_block: int,
    timeout: int,
    api_key: str,
    page_size: int = ETHERSCAN_LOG_PAGE_SIZE,
    progress: ProgressReporter | None = None,
    depth: int = 0,
) -> list[dict[str, Any]]:
    if start_block > end_block:
        return []
    if progress is not None and depth <= 1:
        progress.log(
            f"Fetching transfer logs for blocks {start_block:,}-{end_block:,} "
            f"(page_size={page_size})"
        )

    params = {
        "chainid": ETHERSCAN_CHAIN_ID,
        "module": "logs",
        "action": "getLogs",
        "address": contract_address,
        "topic0": ERC721_TRANSFER_TOPIC0,
        "fromBlock": start_block,
        "toBlock": end_block,
        "page": 1,
        "offset": page_size,
        "apikey": api_key,
    }
    try:
        logs = _etherscan_list_request(api_url, params, timeout)
    except DownloadError as exc:
        if start_block >= end_block or not _is_retryable_download_error(exc):
            raise
        midpoint = (start_block + end_block) // 2
        left = _fetch_transfer_logs(
            api_url,
            contract_address,
            start_block,
            midpoint,
            timeout,
            api_key=api_key,
            page_size=page_size,
            progress=progress,
            depth=depth + 1,
        )
        right = _fetch_transfer_logs(
            api_url,
            contract_address,
            midpoint + 1,
            end_block,
            timeout,
            api_key=api_key,
            page_size=page_size,
            progress=progress,
            depth=depth + 1,
        )
        deduped: dict[tuple[str, str], dict[str, Any]] = {}
        for entry in left + right:
            key = (str(entry.get("transactionHash", "")), str(entry.get("logIndex", "")))
            deduped[key] = entry
        return sorted(
            deduped.values(),
            key=lambda item: (
                _coerce_int(item.get("blockNumber")) or 0,
                _coerce_int(item.get("transactionIndex")) or 0,
                _coerce_int(item.get("logIndex")) or 0,
            ),
        )
    if len(logs) < page_size or start_block == end_block:
        return logs

    midpoint = (start_block + end_block) // 2
    left = _fetch_transfer_logs(
        api_url,
        contract_address,
        start_block,
        midpoint,
        timeout,
        api_key=api_key,
        page_size=page_size,
        progress=progress,
        depth=depth + 1,
    )
    right = _fetch_transfer_logs(
        api_url,
        contract_address,
        midpoint + 1,
        end_block,
        timeout,
        api_key=api_key,
        page_size=page_size,
        progress=progress,
        depth=depth + 1,
    )
    deduped: dict[tuple[str, str], dict[str, Any]] = {}
    for entry in left + right:
        key = (str(entry.get("transactionHash", "")), str(entry.get("logIndex", "")))
        deduped[key] = entry
    return sorted(
        deduped.values(),
        key=lambda item: (
            _coerce_int(item.get("blockNumber")) or 0,
            _coerce_int(item.get("transactionIndex")) or 0,
            _coerce_int(item.get("logIndex")) or 0,
        ),
    )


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


def _topic_to_address(topic: str) -> str:
    return "0x" + topic[-40:].lower()


def _topic_to_int(topic: str) -> int:
    return int(topic, 16)


def _parse_transfer_events(logs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for entry in logs:
        topics = entry.get("topics")
        if not isinstance(topics, list) or len(topics) < 4:
            continue
        events.append(
            {
                "from": _topic_to_address(str(topics[1])),
                "to": _topic_to_address(str(topics[2])),
                "agent_id": _topic_to_int(str(topics[3])),
                "position": ChainPosition(
                    block_number=_coerce_int(entry.get("blockNumber")) or 0,
                    transaction_index=_coerce_int(entry.get("transactionIndex")) or 0,
                    log_index=_coerce_int(entry.get("logIndex")) or 0,
                ),
                "transaction_hash": entry.get("transactionHash"),
            }
        )
    return sorted(events, key=lambda item: item["position"])


def build_ownership_intervals(transfer_events: list[dict[str, Any]]) -> list[OwnershipInterval]:
    intervals: list[OwnershipInterval] = []
    active: dict[int, tuple[str, ChainPosition]] = {}

    for event in transfer_events:
        agent_id = int(event["agent_id"])
        from_address = str(event["from"])
        to_address = str(event["to"])
        position = event["position"]
        previous = active.get(agent_id)

        if previous is not None:
            previous_owner, start_position = previous
            intervals.append(
                OwnershipInterval(
                    agent_id=agent_id,
                    owner=previous_owner,
                    start=start_position,
                    end=position,
                )
            )
            del active[agent_id]

        if to_address != ZERO_ADDRESS:
            active[agent_id] = (to_address, position)
        elif previous is None and from_address != ZERO_ADDRESS:
            intervals.append(
                OwnershipInterval(
                    agent_id=agent_id,
                    owner=from_address,
                    start=position,
                    end=position,
                )
            )

    for agent_id, (owner, start_position) in active.items():
        intervals.append(
            OwnershipInterval(
                agent_id=agent_id,
                owner=owner,
                start=start_position,
                end=None,
            )
        )

    return sorted(intervals, key=lambda item: (item.owner, item.start))


def _position_from_transaction(tx: dict[str, Any]) -> ChainPosition:
    return ChainPosition(
        block_number=_coerce_int(tx.get("blockNumber")) or 0,
        transaction_index=_coerce_int(tx.get("transactionIndex")) or 0,
        log_index=-1,
    )


def _is_position_in_interval(position: ChainPosition, interval: OwnershipInterval) -> bool:
    if position < interval.start:
        return False
    if interval.end is not None and not (position < interval.end):
        return False
    return True


def _fetch_address_transactions(
    owner_address: str,
    *,
    api_key: str,
    api_url: str,
    start_block: int,
    end_block: int,
    timeout: int,
    page_size: int = ETHERSCAN_ACCOUNT_PAGE_SIZE,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    common = {
        "chainid": ETHERSCAN_CHAIN_ID,
        "module": "account",
        "address": owner_address,
        "sort": "asc",
        "apikey": api_key,
    }
    normal = _fetch_etherscan_paginated(
        api_url,
        {**common, "action": "txlist"},
        start_block=start_block,
        end_block=end_block,
        timeout=timeout,
        page_size=page_size,
    )
    internal = _fetch_etherscan_paginated(
        api_url,
        {**common, "action": "txlistinternal"},
        start_block=start_block,
        end_block=end_block,
        timeout=timeout,
        page_size=page_size,
    )
    return normal, internal


def _dedupe_interaction_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for record in records:
        key = (
            str(record.get("transaction_hash")),
            str(record.get("owner_address")),
            str(record.get("source")),
            str(record.get("target")),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(record)
    return deduped


def _collect_interaction_records(
    *,
    ownership_intervals: list[OwnershipInterval],
    api_key: str,
    api_url: str,
    start_block: int,
    end_block: int,
    timeout: int,
    owner_limit: int | None = None,
    page_size: int = ETHERSCAN_ACCOUNT_PAGE_SIZE,
    checkpoint_path: str | None = None,
    progress: ProgressReporter | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    intervals_by_owner: dict[str, list[OwnershipInterval]] = {}
    owner_agent_ids: dict[str, set[int]] = {}
    for interval in ownership_intervals:
        intervals_by_owner.setdefault(interval.owner, []).append(interval)
        owner_agent_ids.setdefault(interval.owner, set()).add(interval.agent_id)

    owner_addresses = sorted(intervals_by_owner.keys())
    if owner_limit is not None:
        owner_addresses = owner_addresses[:owner_limit]

    excluded_counterparties = {
        ZERO_ADDRESS,
        IDENTITY_REGISTRY_ADDRESS,
        REPUTATION_REGISTRY_ADDRESS,
    }
    checkpoint = _load_checkpoint(checkpoint_path) if checkpoint_path else None
    if checkpoint is not None:
        checkpoint_start = checkpoint.get("start_block")
        checkpoint_end = checkpoint.get("end_block")
        if checkpoint_start != start_block or checkpoint_end != end_block:
            raise DownloadError(
                "Checkpoint interval does not match the requested collection interval: "
                f"checkpoint={checkpoint_start}-{checkpoint_end}, "
                f"requested={start_block}-{end_block}. "
                "Use a new checkpoint path or remove the stale checkpoint."
            )
    records: list[dict[str, Any]] = [] if checkpoint is None else list(checkpoint.get("interactions", []))
    owner_summaries: list[dict[str, Any]] = [] if checkpoint is None else list(checkpoint.get("owners", []))
    completed_owners: set[str] = set() if checkpoint is None else set(checkpoint.get("completed_owners", []))

    if progress is not None and checkpoint_path:
        if checkpoint is None:
            progress.log(f"No checkpoint found at {checkpoint_path}; starting fresh")
        else:
            progress.log(
                f"Resuming from checkpoint {checkpoint_path} "
                f"with {len(completed_owners)} completed owners"
            )

    for index, owner_address in enumerate(owner_addresses, start=1):
        if owner_address in completed_owners:
            if progress is not None:
                progress.log(f"Skipping owner {index}/{len(owner_addresses)} {owner_address} (already checkpointed)")
            continue
        intervals = sorted(intervals_by_owner[owner_address], key=lambda item: item.start)
        if progress is not None:
            progress.log(
                f"Processing owner {index}/{len(owner_addresses)} {owner_address} "
                f"with {len(intervals)} ownership intervals"
            )
        normal_txs, internal_txs = _fetch_address_transactions(
            owner_address,
            api_key=api_key,
            api_url=api_url,
            start_block=start_block,
            end_block=end_block,
            timeout=timeout,
            page_size=page_size,
        )
        owner_summary = (
            {
                "owner_address": owner_address,
                "agent_ids": sorted(owner_agent_ids[owner_address]),
                "normal_transaction_count": len(normal_txs),
                "internal_transaction_count": len(internal_txs),
            }
        )
        owner_summaries.append(owner_summary)
        if progress is not None:
            progress.log(
                f"Fetched {len(normal_txs)} normal and {len(internal_txs)} internal txs for {owner_address}"
            )

        for tx in normal_txs:
            records.extend(
                _match_transaction_to_interactions(
                    tx=tx,
                    owner_address=owner_address,
                    intervals=intervals,
                    excluded_counterparties=excluded_counterparties,
                    interaction_type="external",
                )
            )
        for tx in internal_txs:
            records.extend(
                _match_transaction_to_interactions(
                    tx=tx,
                    owner_address=owner_address,
                    intervals=intervals,
                    excluded_counterparties=excluded_counterparties,
                    interaction_type="internal",
                )
            )
        completed_owners.add(owner_address)
        if checkpoint_path:
            _save_checkpoint(
                checkpoint_path,
                {
                    "source": "etherscan-owner-interactions-checkpoint",
                    "updated_at": datetime.now(UTC).isoformat(),
                    "start_block": start_block,
                    "end_block": end_block,
                    "completed_owners": sorted(completed_owners),
                    "owners": owner_summaries,
                    "interactions": records,
                },
            )
            if progress is not None:
                progress.log(
                    f"Checkpoint saved after owner {owner_address} "
                    f"({len(completed_owners)}/{len(owner_addresses)} owners complete)"
                )

    return records, {"owners": owner_summaries}


def _match_transaction_to_interactions(
    *,
    tx: dict[str, Any],
    owner_address: str,
    intervals: list[OwnershipInterval],
    excluded_counterparties: set[str],
    interaction_type: str,
) -> list[dict[str, Any]]:
    from_address = _normalize_address(tx.get("from"))
    to_address = _normalize_address(tx.get("to"))
    if from_address != owner_address and to_address != owner_address:
        return []

    if from_address == owner_address:
        direction = "outbound"
        counterparty = to_address
        source = owner_address
        target = to_address
    else:
        direction = "inbound"
        counterparty = from_address
        source = from_address
        target = owner_address

    if not counterparty or counterparty in excluded_counterparties:
        return []

    position = _position_from_transaction(tx)
    active_agent_ids = sorted(
        interval.agent_id for interval in intervals if _is_position_in_interval(position, interval)
    )
    if not active_agent_ids:
        return []

    return [
        {
            "transaction_hash": tx.get("hash") or tx.get("transactionHash"),
            "block_number": position.block_number,
            "transaction_index": position.transaction_index,
            "from": from_address,
            "to": to_address,
            "source": source,
            "target": target,
            "counterparty": counterparty,
            "owner_address": owner_address,
            "agent_ids": active_agent_ids,
            "interaction_type": interaction_type,
            "direction": direction,
            "value_wei": _coerce_int(tx.get("value")) or 0,
            "time_stamp": _coerce_int(tx.get("timeStamp")),
            "transaction_succeeded": _transaction_succeeded(tx),
        }
    ]


def build_user_interaction_graph(
    interaction_records: list[dict[str, Any]],
    ownership_intervals: list[OwnershipInterval],
) -> dict[str, Any]:
    owner_agent_ids: dict[str, set[int]] = {}
    for interval in ownership_intervals:
        owner_agent_ids.setdefault(interval.owner, set()).add(interval.agent_id)

    unique_interactions: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for record in interaction_records:
        key = (
            str(record["transaction_hash"]),
            str(record["source"]),
            str(record["target"]),
            str(record["interaction_type"]),
        )
        item = unique_interactions.setdefault(
            key,
            {
                "transaction_hash": record["transaction_hash"],
                "source": record["source"],
                "target": record["target"],
                "interaction_type": record["interaction_type"],
                "block_number": record["block_number"],
                "value_wei": record["value_wei"],
                "owner_addresses": set(),
                "agent_ids": set(),
            },
        )
        item["owner_addresses"].add(str(record["owner_address"]))
        item["agent_ids"].update(int(agent_id) for agent_id in record["agent_ids"])

    vertices: dict[str, dict[str, Any]] = {}
    edge_map: dict[tuple[str, str], dict[str, Any]] = {}

    def ensure_vertex(address: str) -> None:
        if address in vertices:
            return
        agent_ids = sorted(owner_agent_ids.get(address, set()))
        vertices[address] = {
            "id": address,
            "is_agent_owner": bool(agent_ids),
            "agent_ids": agent_ids,
            "agent_count": len(agent_ids),
        }

    for item in unique_interactions.values():
        source = str(item["source"])
        target = str(item["target"])
        ensure_vertex(source)
        ensure_vertex(target)
        edge = edge_map.setdefault(
            (source, target),
            {
                "source": source,
                "target": target,
                "count": 0,
                "external_count": 0,
                "internal_count": 0,
                "transaction_hashes": [],
                "first_block": item["block_number"],
                "last_block": item["block_number"],
                "total_value_wei": 0,
                "owner_addresses": set(),
                "agent_ids": set(),
            },
        )
        edge["count"] += 1
        if item["interaction_type"] == "external":
            edge["external_count"] += 1
        else:
            edge["internal_count"] += 1
        edge["transaction_hashes"].append(item["transaction_hash"])
        edge["total_value_wei"] += int(item["value_wei"])
        edge["owner_addresses"].update(item["owner_addresses"])
        edge["agent_ids"].update(item["agent_ids"])
        edge["first_block"] = min(edge["first_block"], int(item["block_number"]))
        edge["last_block"] = max(edge["last_block"], int(item["block_number"]))

    edges = []
    for edge in edge_map.values():
        edges.append(
            {
                **edge,
                "owner_addresses": sorted(edge["owner_addresses"]),
                "agent_ids": sorted(edge["agent_ids"]),
            }
        )

    return {
        "vertex_count": len(vertices),
        "edge_count": len(edges),
        "vertices": sorted(vertices.values(), key=lambda item: item["id"]),
        "edges": sorted(edges, key=lambda item: (item["source"], item["target"])),
    }


def download_agent_owner_interactions_via_etherscan(
    *,
    api_key: str,
    api_url: str,
    start_block: int,
    end_block: int,
    timeout: int,
    owner_limit: int | None = None,
    account_page_size: int = ETHERSCAN_ACCOUNT_PAGE_SIZE,
    log_page_size: int = ETHERSCAN_LOG_PAGE_SIZE,
    checkpoint_path: str | None = None,
    progress: ProgressReporter | None = None,
) -> dict[str, Any]:
    if progress is not None:
        progress.log(
            f"Starting owner interaction download for blocks {start_block:,}-{end_block:,}"
        )
    transfer_logs = _fetch_transfer_logs(
        api_url=api_url,
        contract_address=IDENTITY_REGISTRY_ADDRESS,
        start_block=start_block,
        end_block=end_block,
        timeout=timeout,
        api_key=api_key,
        page_size=log_page_size,
        progress=progress,
    )
    transfer_events = _parse_transfer_events(transfer_logs)
    if progress is not None:
        progress.log(f"Parsed {len(transfer_events)} transfer events from the identity registry")
    ownership_intervals = build_ownership_intervals(transfer_events)
    if progress is not None:
        progress.log(f"Built {len(ownership_intervals)} ownership intervals")
    interaction_records, stats = _collect_interaction_records(
        ownership_intervals=ownership_intervals,
        api_key=api_key,
        api_url=api_url,
        start_block=start_block,
        end_block=end_block,
        timeout=timeout,
        owner_limit=owner_limit,
        page_size=account_page_size,
        checkpoint_path=checkpoint_path,
        progress=progress,
    )
    interaction_records = _dedupe_interaction_records(interaction_records)
    graph = build_user_interaction_graph(interaction_records, ownership_intervals)
    if progress is not None:
        progress.log(
            f"Built graph with {graph['vertex_count']} vertices and {graph['edge_count']} edges"
        )

    return {
        "source": "etherscan-owner-interactions",
        "identity_registry_address": IDENTITY_REGISTRY_ADDRESS,
        "start_block": start_block,
        "end_block": end_block,
        "fetched_at": datetime.now(UTC).isoformat(),
        "transfer_event_count": len(transfer_events),
        "ownership_interval_count": len(ownership_intervals),
        "interaction_transaction_count": len(interaction_records),
        "owner_count": len(stats["owners"]),
        "owners": stats["owners"],
        "ownership_intervals": [
            {
                "agent_id": interval.agent_id,
                "owner": interval.owner,
                "start_block": interval.start.block_number,
                "start_transaction_index": interval.start.transaction_index,
                "end_block": None if interval.end is None else interval.end.block_number,
                "end_transaction_index": None if interval.end is None else interval.end.transaction_index,
            }
            for interval in ownership_intervals
        ],
        "interactions": interaction_records,
        "graph": graph,
    }


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Download transactions where users interact with ERC-8004 registered agents, "
            "interpreting agent interaction as interaction with the agent owner."
        )
    )
    parser.add_argument(
        "--etherscan-api-key",
        default=os.getenv("ETHERSCAN_API_KEY"),
        help="Etherscan API key",
    )
    parser.add_argument(
        "--etherscan-api-url",
        default=ETHERSCAN_API_URL,
        help="Etherscan-compatible API URL",
    )
    parser.add_argument(
        "--start-block",
        type=int,
        default=ERC8004_ETHEREUM_DEPLOYMENT_BLOCK,
        help="Start block number",
    )
    end_selector = parser.add_mutually_exclusive_group()
    end_selector.add_argument(
        "--end-block",
        type=int,
        default=PAPER_DATASET_END_BLOCK,
        help=(
            "Inclusive end block number "
            f"(default: {PAPER_DATASET_END_BLOCK}, the frozen paper cutoff for {PAPER_DATASET_END_DATE})"
        ),
    )
    end_selector.add_argument(
        "--end-date",
        default=None,
        help=(
            "Inclusive UTC end date in YYYY-MM-DD form, or latest to resolve the current "
            f"Ethereum head block (default: the frozen {PAPER_DATASET_END_DATE} cutoff)"
        ),
    )
    parser.add_argument(
        "--transactions-output",
        default=DEFAULT_TX_OUTPUT_PATH,
        help="Output JSON path for interaction transactions",
    )
    parser.add_argument(
        "--graph-output",
        default=DEFAULT_GRAPH_OUTPUT_PATH,
        help="Output JSON path for the user interaction graph",
    )
    parser.add_argument(
        "--manifest-output",
        default=DEFAULT_MANIFEST_OUTPUT_PATH,
        help="Output JSON path for the dataset provenance manifest",
    )
    parser.add_argument(
        "--checkpoint-path",
        default=DEFAULT_CHECKPOINT_PATH,
        help="Checkpoint JSON used for resuming long downloads",
    )
    parser.add_argument("--timeout", type=int, default=60, help="HTTP timeout in seconds")
    parser.add_argument(
        "--owner-limit",
        type=int,
        default=None,
        help="Optional cap on the number of owner addresses to process",
    )
    parser.add_argument(
        "--account-page-size",
        type=int,
        default=ETHERSCAN_ACCOUNT_PAGE_SIZE,
        help="Etherscan page size for owner account transaction queries",
    )
    parser.add_argument(
        "--log-page-size",
        type=int,
        default=ETHERSCAN_LOG_PAGE_SIZE,
        help="Etherscan page size for identity registry transfer-log queries",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Reduce progress output",
    )
    return parser


def main() -> int:
    args = build_argument_parser().parse_args()

    if not args.etherscan_api_key:
        raise DownloadError("Provide --etherscan-api-key or set ETHERSCAN_API_KEY")

    if args.end_date is not None and args.end_block != PAPER_DATASET_END_BLOCK:
        raise DownloadError("Specify either --end-date or --end-block, not both")
    requested_end_date = args.end_date or PAPER_DATASET_END_DATE
    if args.end_date is None:
        end_block = args.end_block
        if end_block == PAPER_DATASET_END_BLOCK:
            requested_end_date = PAPER_DATASET_END_DATE
            end_block_resolution = "frozen-paper-cutoff"
        else:
            requested_end_date = None
            end_block_resolution = "explicit-block"
    else:
        end_block = _resolve_end_date(
            end_date=args.end_date,
            api_url=args.etherscan_api_url,
            api_key=args.etherscan_api_key,
            timeout=args.timeout,
        )
        end_block_resolution = "latest-head" if args.end_date.strip().lower() == "latest" else "etherscan-timestamp"

    checkpoint_path = args.checkpoint_path
    if args.end_date is not None and checkpoint_path == DEFAULT_CHECKPOINT_PATH:
        checkpoint_path = f"agent_owner_interactions_through_{end_block}.checkpoint.json"

    if args.start_block > end_block:
        raise DownloadError(
            f"Start block {args.start_block} must not exceed end block {end_block}"
        )

    progress = ProgressReporter(enabled=not args.quiet)
    payload = download_agent_owner_interactions_via_etherscan(
        api_key=args.etherscan_api_key,
        api_url=args.etherscan_api_url,
        start_block=args.start_block,
        end_block=end_block,
        timeout=args.timeout,
        owner_limit=args.owner_limit,
        account_page_size=args.account_page_size,
        log_page_size=args.log_page_size,
        checkpoint_path=checkpoint_path,
        progress=progress,
    )
    payload["requested_end_date"] = requested_end_date
    payload["end_block_resolution"] = end_block_resolution
    _save_json(args.transactions_output, payload)
    _save_json(args.graph_output, payload["graph"])
    manifest = build_dataset_manifest(
        payload=payload,
        transactions_output_path=args.transactions_output,
        graph_output_path=args.graph_output,
    )
    _save_json(args.manifest_output, manifest)
    if checkpoint_path and Path(checkpoint_path).exists():
        progress.log(f"Final outputs saved; checkpoint retained at {checkpoint_path}")
    print(
        f"Saved {payload['interaction_transaction_count']} interaction transactions and "
        f"{payload['graph']['edge_count']} user graph edges; "
        f"manifest written to {args.manifest_output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
