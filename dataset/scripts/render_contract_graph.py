#!/usr/bin/env python3
"""Render a contract interaction graph JSON file as a self-contained HTML visualization."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

DEFAULT_GRAPH_INPUT = "contract_interaction_graph.json"
DEFAULT_HTML_OUTPUT = "contract_interaction_graph.html"
DEFAULT_MAX_NODES = 250
DEFAULT_MIN_EDGE_COUNT = 1


def _compute_weighted_degrees(graph: dict[str, Any]) -> dict[str, int]:
    degrees: dict[str, int] = {vertex["id"]: 0 for vertex in graph.get("vertices", [])}
    for edge in graph.get("edges", []):
        weight = int(edge.get("count", 1) or 1)
        source = edge.get("source")
        target = edge.get("target")
        if isinstance(source, str):
            degrees[source] = degrees.get(source, 0) + weight
        if isinstance(target, str):
            degrees[target] = degrees.get(target, 0) + weight
    return degrees


def _filter_graph_for_visualization(
    graph: dict[str, Any],
    *,
    min_edge_count: int = DEFAULT_MIN_EDGE_COUNT,
    max_nodes: int = DEFAULT_MAX_NODES,
) -> dict[str, Any]:
    degrees = _compute_weighted_degrees(graph)
    filtered_edges = [edge for edge in graph.get("edges", []) if int(edge.get("count", 1) or 1) >= min_edge_count]

    node_ids: set[str] = set()
    for edge in filtered_edges:
        source = edge.get("source")
        target = edge.get("target")
        if isinstance(source, str):
            node_ids.add(source)
        if isinstance(target, str):
            node_ids.add(target)

    ranked_node_ids = sorted(node_ids, key=lambda node_id: (-degrees.get(node_id, 0), node_id))
    if max_nodes > 0:
        selected_node_ids = set(ranked_node_ids[:max_nodes])
    else:
        selected_node_ids = set(ranked_node_ids)

    selected_edges = [
        edge
        for edge in filtered_edges
        if edge.get("source") in selected_node_ids and edge.get("target") in selected_node_ids
    ]
    vertex_lookup = {vertex["id"]: vertex for vertex in graph.get("vertices", []) if isinstance(vertex.get("id"), str)}
    selected_vertices = [
        {
            **vertex_lookup[node_id],
            "weighted_degree": degrees.get(node_id, 0),
        }
        for node_id in sorted(selected_node_ids)
        if node_id in vertex_lookup
    ]

    return {
        "vertex_count": len(selected_vertices),
        "edge_count": len(selected_edges),
        "vertices": selected_vertices,
        "edges": selected_edges,
    }


def _build_html(graph: dict[str, Any], initial_graph: dict[str, Any], source_name: str) -> str:
    graph_json = json.dumps(graph, separators=(",", ":"), ensure_ascii=False)
    initial_json = json.dumps(initial_graph, separators=(",", ":"), ensure_ascii=False)
    title = f"Contract Interaction Graph: {source_name}"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title}</title>
  <style>
    :root {{
      --bg: #f3efe5;
      --panel: rgba(255,255,255,0.82);
      --text: #132238;
      --muted: #5a6a7d;
      --accent: #a44a3f;
      --accent-2: #1b6b74;
      --edge: rgba(19,34,56,0.18);
      --edge-strong: rgba(164,74,63,0.5);
      --node: #1b6b74;
      --contract: #a44a3f;
      --highlight: #f0b429;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: Georgia, "Times New Roman", serif;
      color: var(--text);
      background:
        radial-gradient(circle at top left, rgba(164,74,63,0.18), transparent 25%),
        radial-gradient(circle at bottom right, rgba(27,107,116,0.18), transparent 30%),
        linear-gradient(135deg, #efe6d3, var(--bg));
    }}
    .layout {{
      display: grid;
      grid-template-columns: 320px 1fr;
      min-height: 100vh;
    }}
    .panel {{
      padding: 24px 20px;
      background: var(--panel);
      backdrop-filter: blur(12px);
      border-right: 1px solid rgba(19,34,56,0.08);
    }}
    h1 {{
      margin: 0 0 10px;
      font-size: 28px;
      line-height: 1.05;
    }}
    p {{
      margin: 0 0 12px;
      color: var(--muted);
      line-height: 1.45;
    }}
    .control {{
      margin: 16px 0;
    }}
    .control label {{
      display: block;
      margin-bottom: 6px;
      font-size: 13px;
      letter-spacing: 0.04em;
      text-transform: uppercase;
      color: var(--muted);
    }}
    .control input, .control select, .control button {{
      width: 100%;
      padding: 10px 12px;
      border: 1px solid rgba(19,34,56,0.15);
      background: rgba(255,255,255,0.92);
      color: var(--text);
      border-radius: 12px;
      font: inherit;
    }}
    .control button {{
      cursor: pointer;
      background: linear-gradient(135deg, var(--accent), #c46b54);
      color: white;
      border: none;
      font-weight: 600;
    }}
    .stats {{
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 12px;
      margin: 18px 0 8px;
    }}
    .stat {{
      padding: 12px;
      border-radius: 14px;
      background: rgba(255,255,255,0.65);
      border: 1px solid rgba(19,34,56,0.08);
    }}
    .stat strong {{
      display: block;
      font-size: 24px;
    }}
    .legend {{
      margin-top: 18px;
      padding-top: 16px;
      border-top: 1px solid rgba(19,34,56,0.08);
      font-size: 14px;
      color: var(--muted);
    }}
    .legend-row {{
      display: flex;
      align-items: center;
      gap: 8px;
      margin: 8px 0;
    }}
    .swatch {{
      width: 12px;
      height: 12px;
      border-radius: 999px;
    }}
    .canvas-wrap {{
      position: relative;
      min-width: 0;
    }}
    #graph {{
      display: block;
      width: 100%;
      height: 100vh;
    }}
    .overlay {{
      position: absolute;
      top: 18px;
      right: 18px;
      padding: 10px 12px;
      border-radius: 12px;
      background: rgba(255,255,255,0.75);
      color: var(--muted);
      border: 1px solid rgba(19,34,56,0.08);
      font-size: 13px;
    }}
    @media (max-width: 920px) {{
      .layout {{ grid-template-columns: 1fr; }}
      .panel {{ border-right: 0; border-bottom: 1px solid rgba(19,34,56,0.08); }}
      #graph {{ height: 70vh; }}
    }}
  </style>
</head>
<body>
  <div class="layout">
    <aside class="panel">
      <h1>Interaction Graph</h1>
      <p>Explore callers and callees around the ERC-8004 Ethereum contracts. Start with a filtered subgraph, then expand as needed.</p>

      <div class="stats">
        <div class="stat"><span>Full nodes</span><strong id="full-nodes"></strong></div>
        <div class="stat"><span>Full edges</span><strong id="full-edges"></strong></div>
        <div class="stat"><span>Visible nodes</span><strong id="visible-nodes"></strong></div>
        <div class="stat"><span>Visible edges</span><strong id="visible-edges"></strong></div>
      </div>

      <div class="control">
        <label for="max-nodes">Max nodes</label>
        <input id="max-nodes" type="number" min="20" step="10" value="{initial_graph['vertex_count']}">
      </div>
      <div class="control">
        <label for="min-edge-count">Minimum edge count</label>
        <input id="min-edge-count" type="number" min="1" step="1" value="1">
      </div>
      <div class="control">
        <label for="contract-filter">Contract filter</label>
        <select id="contract-filter"></select>
      </div>
      <div class="control">
        <label for="search">Highlight address</label>
        <input id="search" type="text" placeholder="0xabc...">
      </div>
      <div class="control">
        <button id="apply">Apply Filters</button>
      </div>

      <div class="legend">
        <div class="legend-row"><span class="swatch" style="background: var(--node)"></span> User / non-contract address</div>
        <div class="legend-row"><span class="swatch" style="background: var(--contract)"></span> ERC-8004 contract address</div>
        <div class="legend-row"><span class="swatch" style="background: var(--highlight)"></span> Search match</div>
      </div>
    </aside>

    <main class="canvas-wrap">
      <canvas id="graph"></canvas>
      <div class="overlay" id="hover-card">Hover a node or edge</div>
    </main>
  </div>

  <script>
    const fullGraph = {graph_json};
    const initialGraph = {initial_json};
    const knownContracts = new Set([
      "0x8004a169fb4a3325136eb29fa0ceb6d2e539a432",
      "0x8004baa17c55a88189ae136b182e5fda19de9b63"
    ]);

    const state = {{
      graph: initialGraph,
      search: "",
      hoveredNode: null,
      hoveredEdge: null,
      draggingNode: null,
      pointerX: 0,
      pointerY: 0
    }};

    const canvas = document.getElementById("graph");
    const ctx = canvas.getContext("2d");
    const hoverCard = document.getElementById("hover-card");
    const fullNodesEl = document.getElementById("full-nodes");
    const fullEdgesEl = document.getElementById("full-edges");
    const visibleNodesEl = document.getElementById("visible-nodes");
    const visibleEdgesEl = document.getElementById("visible-edges");
    const maxNodesEl = document.getElementById("max-nodes");
    const minEdgeCountEl = document.getElementById("min-edge-count");
    const contractFilterEl = document.getElementById("contract-filter");
    const searchEl = document.getElementById("search");

    let deviceRatio = window.devicePixelRatio || 1;
    let animationHandle = null;

    function uniqueContractAddresses(graph) {{
      const contracts = new Set(["all"]);
      for (const edge of graph.edges) {{
        for (const address of (edge.contract_addresses || [])) {{
          contracts.add(address);
        }}
      }}
      return Array.from(contracts);
    }}

    function populateContractFilter() {{
      const options = uniqueContractAddresses(fullGraph);
      contractFilterEl.innerHTML = "";
      for (const value of options) {{
        const option = document.createElement("option");
        option.value = value;
        option.textContent = value === "all" ? "All contracts" : value;
        contractFilterEl.appendChild(option);
      }}
    }}

    function computeDegrees(graph) {{
      const degrees = new Map();
      for (const node of graph.vertices) {{
        degrees.set(node.id, 0);
      }}
      for (const edge of graph.edges) {{
        const weight = edge.count || 1;
        degrees.set(edge.source, (degrees.get(edge.source) || 0) + weight);
        degrees.set(edge.target, (degrees.get(edge.target) || 0) + weight);
      }}
      return degrees;
    }}

    function filterGraph() {{
      const minEdgeCount = Math.max(1, Number(minEdgeCountEl.value) || 1);
      const maxNodes = Math.max(20, Number(maxNodesEl.value) || {DEFAULT_MAX_NODES});
      const contractFilter = contractFilterEl.value;
      const search = searchEl.value.trim().toLowerCase();
      state.search = search;

      let edges = fullGraph.edges.filter(edge => (edge.count || 1) >= minEdgeCount);
      if (contractFilter !== "all") {{
        edges = edges.filter(edge => (edge.contract_addresses || []).includes(contractFilter));
      }}

      const degreeMap = new Map();
      for (const edge of edges) {{
        const weight = edge.count || 1;
        degreeMap.set(edge.source, (degreeMap.get(edge.source) || 0) + weight);
        degreeMap.set(edge.target, (degreeMap.get(edge.target) || 0) + weight);
      }}

      const rankedIds = Array.from(degreeMap.keys()).sort((a, b) => {{
        const diff = (degreeMap.get(b) || 0) - (degreeMap.get(a) || 0);
        return diff || a.localeCompare(b);
      }});
      const selected = new Set(rankedIds.slice(0, maxNodes));
      const verticesById = new Map(fullGraph.vertices.map(node => [node.id, node]));
      const vertices = Array.from(selected)
        .map(id => ({{ ...verticesById.get(id), weighted_degree: degreeMap.get(id) || 0 }}))
        .filter(Boolean);
      const filteredEdges = edges.filter(edge => selected.has(edge.source) && selected.has(edge.target));

      state.graph = {{ vertices, edges: filteredEdges }};
      initializeLayout();
      updateStats();
    }}

    function resizeCanvas() {{
      const rect = canvas.getBoundingClientRect();
      deviceRatio = window.devicePixelRatio || 1;
      canvas.width = Math.floor(rect.width * deviceRatio);
      canvas.height = Math.floor(rect.height * deviceRatio);
      ctx.setTransform(deviceRatio, 0, 0, deviceRatio, 0, 0);
    }}

    function initializeLayout() {{
      resizeCanvas();
      const width = canvas.clientWidth;
      const height = canvas.clientHeight;
      const degrees = computeDegrees(state.graph);
      const nodes = state.graph.vertices.map((node, index) => {{
        const angle = (index / Math.max(1, state.graph.vertices.length)) * Math.PI * 2;
        const radius = Math.min(width, height) * 0.25 + (index % 7) * 8;
        return {{
          ...node,
          degree: degrees.get(node.id) || node.weighted_degree || 0,
          x: width / 2 + Math.cos(angle) * radius,
          y: height / 2 + Math.sin(angle) * radius,
          vx: 0,
          vy: 0,
          fx: null,
          fy: null,
          radius: 4 + Math.sqrt(Math.max(1, degrees.get(node.id) || node.weighted_degree || 1)),
        }};
      }});
      const nodeById = new Map(nodes.map(node => [node.id, node]));
      const edges = state.graph.edges
        .map(edge => ({{
          ...edge,
          sourceNode: nodeById.get(edge.source),
          targetNode: nodeById.get(edge.target),
        }}))
        .filter(edge => edge.sourceNode && edge.targetNode);
      state.simulation = {{ nodes, edges }};
      if (!animationHandle) animate();
    }}

    function runSimulationStep() {{
      const sim = state.simulation;
      if (!sim) return;
      const width = canvas.clientWidth;
      const height = canvas.clientHeight;
      const nodes = sim.nodes;
      const edges = sim.edges;
      const centerX = width / 2;
      const centerY = height / 2;

      for (let i = 0; i < nodes.length; i += 1) {{
        const a = nodes[i];
        for (let j = i + 1; j < nodes.length; j += 1) {{
          const b = nodes[j];
          let dx = b.x - a.x;
          let dy = b.y - a.y;
          let distanceSq = dx * dx + dy * dy + 0.01;
          let force = 1400 / distanceSq;
          dx /= Math.sqrt(distanceSq);
          dy /= Math.sqrt(distanceSq);
          a.vx -= dx * force;
          a.vy -= dy * force;
          b.vx += dx * force;
          b.vy += dy * force;
        }}
      }}

      for (const edge of edges) {{
        const a = edge.sourceNode;
        const b = edge.targetNode;
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const distance = Math.max(1, Math.sqrt(dx * dx + dy * dy));
        const desired = 30 + Math.min(140, 8 * Math.max(1, edge.count || 1));
        const spring = (distance - desired) * 0.0025;
        const nx = dx / distance;
        const ny = dy / distance;
        a.vx += nx * spring;
        a.vy += ny * spring;
        b.vx -= nx * spring;
        b.vy -= ny * spring;
      }}

      for (const node of nodes) {{
        const toCenterX = centerX - node.x;
        const toCenterY = centerY - node.y;
        node.vx += toCenterX * 0.0008;
        node.vy += toCenterY * 0.0008;
        node.vx *= 0.88;
        node.vy *= 0.88;
        if (node.fx !== null && node.fy !== null) {{
          node.x = node.fx;
          node.y = node.fy;
          node.vx = 0;
          node.vy = 0;
        }} else {{
          node.x = Math.max(18, Math.min(width - 18, node.x + node.vx));
          node.y = Math.max(18, Math.min(height - 18, node.y + node.vy));
        }}
      }}
    }}

    function draw() {{
      const width = canvas.clientWidth;
      const height = canvas.clientHeight;
      ctx.clearRect(0, 0, width, height);
      ctx.fillStyle = "#f7f1e4";
      ctx.fillRect(0, 0, width, height);

      const sim = state.simulation;
      if (!sim) return;

      for (const edge of sim.edges) {{
        const highlighted = state.hoveredEdge === edge ||
          (state.search && (edge.source.includes(state.search) || edge.target.includes(state.search)));
        ctx.strokeStyle = highlighted ? "rgba(164,74,63,0.65)" : "rgba(19,34,56,0.16)";
        ctx.lineWidth = highlighted ? 1.8 : Math.min(4, 0.6 + Math.log2((edge.count || 1) + 1));
        ctx.beginPath();
        ctx.moveTo(edge.sourceNode.x, edge.sourceNode.y);
        ctx.lineTo(edge.targetNode.x, edge.targetNode.y);
        ctx.stroke();
      }}

      for (const node of sim.nodes) {{
        const isContract = knownContracts.has(node.id);
        const isHighlighted = state.search && node.id.includes(state.search);
        ctx.beginPath();
        ctx.fillStyle = isHighlighted ? "#f0b429" : isContract ? "#a44a3f" : "#1b6b74";
        ctx.arc(node.x, node.y, node.radius, 0, Math.PI * 2);
        ctx.fill();
        if (state.hoveredNode === node || isHighlighted) {{
          ctx.lineWidth = 2;
          ctx.strokeStyle = "rgba(19,34,56,0.5)";
          ctx.stroke();
        }}
      }}
    }}

    function updateStats() {{
      fullNodesEl.textContent = fullGraph.vertex_count.toLocaleString();
      fullEdgesEl.textContent = fullGraph.edge_count.toLocaleString();
      visibleNodesEl.textContent = state.graph.vertices.length.toLocaleString();
      visibleEdgesEl.textContent = state.graph.edges.length.toLocaleString();
    }}

    function animate() {{
      runSimulationStep();
      draw();
      animationHandle = requestAnimationFrame(animate);
    }}

    function distanceToSegment(px, py, x1, y1, x2, y2) {{
      const dx = x2 - x1;
      const dy = y2 - y1;
      if (dx === 0 && dy === 0) return Math.hypot(px - x1, py - y1);
      const t = Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)));
      const lx = x1 + t * dx;
      const ly = y1 + t * dy;
      return Math.hypot(px - lx, py - ly);
    }}

    function updateHover(clientX, clientY) {{
      const rect = canvas.getBoundingClientRect();
      const x = clientX - rect.left;
      const y = clientY - rect.top;
      state.pointerX = x;
      state.pointerY = y;
      state.hoveredNode = null;
      state.hoveredEdge = null;

      for (const node of state.simulation.nodes) {{
        if (Math.hypot(node.x - x, node.y - y) <= node.radius + 2) {{
          state.hoveredNode = node;
          hoverCard.textContent = `${{node.id}} | degree=${{node.degree}}`;
          return;
        }}
      }}
      for (const edge of state.simulation.edges) {{
        if (distanceToSegment(x, y, edge.sourceNode.x, edge.sourceNode.y, edge.targetNode.x, edge.targetNode.y) < 4) {{
          state.hoveredEdge = edge;
          hoverCard.textContent = `${{edge.source}} -> ${{edge.target}} | count=${{edge.count}} | type=${{edge.interaction_type}}`;
          return;
        }}
      }}
      hoverCard.textContent = "Hover a node or edge";
    }}

    canvas.addEventListener("mousemove", event => {{
      updateHover(event.clientX, event.clientY);
      if (state.draggingNode) {{
        const rect = canvas.getBoundingClientRect();
        state.draggingNode.fx = event.clientX - rect.left;
        state.draggingNode.fy = event.clientY - rect.top;
      }}
    }});
    canvas.addEventListener("mousedown", event => {{
      updateHover(event.clientX, event.clientY);
      if (state.hoveredNode) {{
        state.draggingNode = state.hoveredNode;
        state.draggingNode.fx = state.draggingNode.x;
        state.draggingNode.fy = state.draggingNode.y;
      }}
    }});
    window.addEventListener("mouseup", () => {{
      if (state.draggingNode) {{
        state.draggingNode.fx = null;
        state.draggingNode.fy = null;
        state.draggingNode = null;
      }}
    }});
    window.addEventListener("resize", initializeLayout);
    document.getElementById("apply").addEventListener("click", filterGraph);
    searchEl.addEventListener("keydown", event => {{
      if (event.key === "Enter") filterGraph();
    }});

    populateContractFilter();
    updateStats();
    initializeLayout();
  </script>
</body>
</html>
"""


def render_graph_html(
    graph_path: str = DEFAULT_GRAPH_INPUT,
    output_path: str = DEFAULT_HTML_OUTPUT,
    *,
    max_nodes: int = DEFAULT_MAX_NODES,
    min_edge_count: int = DEFAULT_MIN_EDGE_COUNT,
) -> Path:
    graph_file = Path(graph_path)
    graph = json.loads(graph_file.read_text(encoding="utf-8"))
    initial_graph = _filter_graph_for_visualization(
        graph,
        min_edge_count=min_edge_count,
        max_nodes=max_nodes,
    )
    html = _build_html(graph, initial_graph, graph_file.name)
    output_file = Path(output_path)
    output_file.write_text(html, encoding="utf-8")
    return output_file


def main() -> int:
    parser = argparse.ArgumentParser(description="Render a contract interaction graph JSON as an HTML visualization.")
    parser.add_argument("--graph", default=DEFAULT_GRAPH_INPUT, help="Input graph JSON file")
    parser.add_argument("--output", default=DEFAULT_HTML_OUTPUT, help="Output HTML file")
    parser.add_argument("--max-nodes", type=int, default=DEFAULT_MAX_NODES, help="Initial node limit")
    parser.add_argument("--min-edge-count", type=int, default=DEFAULT_MIN_EDGE_COUNT, help="Initial edge-count filter")
    args = parser.parse_args()

    output = render_graph_html(
        graph_path=args.graph,
        output_path=args.output,
        max_nodes=args.max_nodes,
        min_edge_count=args.min_edge_count,
    )
    print(f"Rendered graph visualization to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
