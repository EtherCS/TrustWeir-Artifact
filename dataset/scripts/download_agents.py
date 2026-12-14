#!/usr/bin/env python3
"""Download ERC-8004 agent data from 8004scan networks page."""

from __future__ import annotations

import argparse
from collections import deque
import json
from html.parser import HTMLParser
import re
from datetime import UTC, datetime
from html import unescape
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse
from urllib.request import Request, urlopen

DEFAULT_NETWORKS_URL = "https://8004scan.io/networks"
DEFAULT_OUTPUT_PATH = "agent_data.json"
USER_AGENT = "TrustWeir-Agent-Downloader/1.0"


class DownloadError(RuntimeError):
    pass


class _ScriptTagParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._in_script = False
        self._buffer: list[str] = []
        self.contents: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "script":
            self._in_script = True
            self._buffer = []

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._buffer.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._in_script:
            self._in_script = False
            self.contents.append("".join(self._buffer))
            self._buffer = []


def _validate_source_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise DownloadError("Only http/https URLs are supported")
    if not parsed.netloc:
        raise DownloadError("URL must include a host")


def _http_get(url: str, timeout: int) -> str:
    _validate_source_url(url)
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json,text/html,*/*"})
    with urlopen(req, timeout=timeout) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        return response.read().decode(charset, errors="replace")


def _safe_json_loads(value: str) -> Any | None:
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


def _discover_json_urls(html: str, page_url: str) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    normalized = unescape(html).replace("\\/", "/")

    for found in re.findall(r"https?://[^\"'\s<>]+", normalized):
        if ".json" in found or "/api/" in found:
            if found not in seen:
                seen.add(found)
                urls.append(found)

    for found in re.findall(r"/(?:api|_next/data)/[^\"'\s<>]+", normalized):
        candidate = urljoin(page_url, found)
        if candidate not in seen:
            seen.add(candidate)
            urls.append(candidate)

    return urls


def _extract_agent_detail_urls(html: str, page_url: str) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    normalized = unescape(html).replace("\\/", "/")

    absolute_matches = re.findall(r"https?://[^\"'\s<>]+/agents/[A-Za-z0-9_-]+/\d+", normalized)
    relative_matches = re.findall(r"/agents/[A-Za-z0-9_-]+/\d+", normalized)

    for found in [*absolute_matches, *relative_matches]:
        candidate = urljoin(page_url, found.rstrip("/\\"))
        if candidate not in seen:
            seen.add(candidate)
            urls.append(candidate)

    return urls


def _build_agent_records_from_urls(agent_urls: list[str]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for agent_url in agent_urls:
        parsed = urlparse(agent_url)
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) < 3 or parts[0] != "agents":
            continue
        records.append(
            {
                "agent_url": urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", "")),
                "network": parts[1],
                "agent_id": parts[2],
            }
        )
    return records


def _discover_agent_urls_from_sitemap(source_url: str, timeout: int) -> list[str]:
    parsed = urlparse(source_url)
    sitemap_url = urlunparse((parsed.scheme, parsed.netloc, "/sitemap.xml", "", "", ""))
    raw = _http_get(sitemap_url, timeout=timeout)

    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return []

    urls: list[str] = []
    seen: set[str] = set()
    for node in root.iter():
        if not node.tag.endswith("loc") or not node.text:
            continue
        loc = node.text.strip()
        if not re.search(r"/agents/[A-Za-z0-9_-]+/\d+$", loc):
            continue
        if loc not in seen:
            seen.add(loc)
            urls.append(loc)
    return urls


def _extract_json_blobs(html: str) -> list[Any]:
    blobs: list[Any] = []
    parser = _ScriptTagParser()
    parser.feed(html)
    for content in parser.contents:
        stripped = unescape(content).strip()
        if not stripped.startswith(("[", "{")):
            continue
        payload = _safe_json_loads(stripped)
        if payload is not None:
            blobs.append(payload)
    return blobs


def _looks_like_agent(node: dict[str, Any]) -> bool:
    normalized_items = {str(key).lower(): value for key, value in node.items()}
    keys = set(normalized_items.keys())
    for key_lc, value in normalized_items.items():
        if "agent" in key_lc and not isinstance(value, (dict, list)):
            return True
    if {"address", "name"}.issubset(keys):
        return True
    if {"id", "name", "network"}.issubset(keys):
        return True
    return False


def _collect_agents(payload: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            if _looks_like_agent(node):
                found.append(node)
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for item in node:
                visit(item)

    visit(payload)
    return found


def _dedupe_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for record in records:
        key = json.dumps(record, sort_keys=True, ensure_ascii=False)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(record)
    return deduped


def _append_page_query(url: str, page: int) -> str:
    parsed = urlparse(url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query["page"] = str(page)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, urlencode(query), parsed.fragment))


def _discover_paged_urls(url: str, payload: Any) -> list[str]:
    if not isinstance(payload, dict):
        return []

    pagination: Any = payload.get("pagination")
    if isinstance(pagination, dict):
        page = pagination.get("page") or pagination.get("currentPage")
        total_pages = pagination.get("totalPages") or pagination.get("pages")
        if isinstance(page, int) and isinstance(total_pages, int) and total_pages > page:
            return [_append_page_query(url, idx) for idx in range(page + 1, total_pages + 1)]

    page = payload.get("page")
    total_pages = payload.get("totalPages")
    if isinstance(page, int) and isinstance(total_pages, int) and total_pages > page:
        return [_append_page_query(url, idx) for idx in range(page + 1, total_pages + 1)]

    next_url = payload.get("next")
    if isinstance(next_url, str) and next_url:
        return [urljoin(url, next_url)]

    return []


def download_all_agents(url: str = DEFAULT_NETWORKS_URL, timeout: int = 30) -> dict[str, Any]:
    _validate_source_url(url)
    html = _http_get(url, timeout=timeout)

    agents: list[dict[str, Any]] = []
    agent_detail_urls: list[str] = _extract_agent_detail_urls(html, url)
    for blob in _extract_json_blobs(html):
        agents.extend(_collect_agents(blob))

    pending_urls = deque(_discover_json_urls(html, url))
    fetched_urls: set[str] = set()

    while pending_urls:
        current = pending_urls.popleft()
        if current in fetched_urls:
            continue
        fetched_urls.add(current)

        raw = _http_get(current, timeout=timeout)
        payload = _safe_json_loads(raw)
        if payload is None:
            agent_detail_urls.extend(_extract_agent_detail_urls(raw, current))
            continue

        agents.extend(_collect_agents(payload))

        for extra in _discover_paged_urls(current, payload):
            if extra not in fetched_urls and extra not in pending_urls:
                pending_urls.append(extra)

    if not agents and not agent_detail_urls:
        agent_detail_urls = _discover_agent_urls_from_sitemap(url, timeout=timeout)
    agents.extend(_build_agent_records_from_urls(agent_detail_urls))

    deduped = _dedupe_records(agents)
    return {
        "source": url,
        "fetched_at": datetime.now(UTC).isoformat(),
        "total_agents": len(deduped),
        "agents": deduped,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Download all available agent data from 8004scan networks page.")
    parser.add_argument("--url", default=DEFAULT_NETWORKS_URL, help="Source page URL (default: %(default)s)")
    parser.add_argument("--output", default=DEFAULT_OUTPUT_PATH, help="Output JSON file path (default: %(default)s)")
    parser.add_argument("--timeout", type=int, default=30, help="HTTP timeout in seconds")
    args = parser.parse_args()

    try:
        payload = download_all_agents(url=args.url, timeout=args.timeout)
    except Exception as exc:  # pragma: no cover - exercised through CLI runtime
        raise DownloadError(f"Failed to download agent data ({type(exc).__name__}): {exc}") from exc

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"Downloaded {payload['total_agents']} agents to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
