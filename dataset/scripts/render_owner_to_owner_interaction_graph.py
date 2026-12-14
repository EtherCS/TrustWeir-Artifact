#!/usr/bin/env python3
"""Render an owner-to-owner interaction graph JSON file as HTML."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
    from dataset.scripts.render_user_interaction_graph import render_user_graph_html
else:
    from dataset.scripts.render_user_interaction_graph import render_user_graph_html

DEFAULT_GRAPH_INPUT = "json/owner_to_owner_interaction_graph.json"
DEFAULT_HTML_OUTPUT = "html/owner_to_owner_interaction_graph.html"
DEFAULT_MAX_NODES = 250
DEFAULT_MIN_EDGE_COUNT = 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Render an owner-to-owner interaction graph JSON as an HTML visualization."
    )
    parser.add_argument("--graph", default=DEFAULT_GRAPH_INPUT, help="Input graph JSON file")
    parser.add_argument("--output", default=DEFAULT_HTML_OUTPUT, help="Output HTML file")
    parser.add_argument("--max-nodes", type=int, default=DEFAULT_MAX_NODES, help="Initial node limit")
    parser.add_argument(
        "--min-edge-count",
        type=int,
        default=DEFAULT_MIN_EDGE_COUNT,
        help="Initial edge-count filter",
    )
    args = parser.parse_args()

    output = render_user_graph_html(
        graph_path=args.graph,
        output_path=args.output,
        max_nodes=args.max_nodes,
        min_edge_count=args.min_edge_count,
    )
    print(f"Rendered owner-to-owner interaction graph to {Path(output)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
