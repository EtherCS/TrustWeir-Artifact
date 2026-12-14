"""Small dependency-free Ethereum JSON-RPC client."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any


class RpcError(RuntimeError):
    pass


@dataclass(slots=True)
class JsonRpcClient:
    url: str
    timeout: float = 30.0
    _request_id: int = 0

    def call(self, method: str, params: list[object]) -> Any:
        self._request_id += 1
        body = json.dumps(
            {"jsonrpc": "2.0", "id": self._request_id, "method": method, "params": params},
            separators=(",", ":"),
        ).encode("utf-8")
        request = urllib.request.Request(
            self.url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.load(response)
        except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
            raise RpcError(f"JSON-RPC request failed for {method}: {exc}") from exc
        if "error" in payload:
            error = payload["error"]
            raise RpcError(f"JSON-RPC {method} failed: {error}")
        if "result" not in payload:
            raise RpcError(f"JSON-RPC {method} returned no result")
        return payload["result"]

    def block_number(self) -> int:
        return int(self.call("eth_blockNumber", []), 16)

    def chain_id(self) -> int:
        return int(self.call("eth_chainId", []), 16)

    def block(self, block: str | int) -> dict[str, object]:
        tag = hex(block) if isinstance(block, int) else block
        result = self.call("eth_getBlockByNumber", [tag, False])
        if result is None:
            raise RpcError(f"block {tag} is unavailable")
        return result

    def logs(
        self,
        *,
        address: str,
        topic0: str,
        from_block: int,
        to_block: int,
    ) -> list[dict[str, object]]:
        return self.call(
            "eth_getLogs",
            [
                {
                    "address": address,
                    "topics": [topic0],
                    "fromBlock": hex(from_block),
                    "toBlock": hex(to_block),
                }
            ],
        )

    def eth_call(self, *, to: str, data: str, block: int | str) -> str:
        tag = hex(block) if isinstance(block, int) else block
        return self.call("eth_call", [{"to": to, "data": data}, tag])
