#!/usr/bin/env python3
"""Render a user interaction graph JSON file as a self-contained HTML visualization."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from dataset.scripts.render_contract_graph import _filter_graph_for_visualization
else:
    from dataset.scripts.render_contract_graph import _filter_graph_for_visualization

DEFAULT_GRAPH_INPUT = "user_interaction_graph.json"
DEFAULT_HTML_OUTPUT = "user_interaction_graph.html"
DEFAULT_MAX_NODES = 250
DEFAULT_MIN_EDGE_COUNT = 1


def _build_html(graph: dict, initial_graph: dict, source_name: str) -> str:
    graph_json = json.dumps(graph, separators=(",", ":"), ensure_ascii=False)
    initial_json = json.dumps(initial_graph, separators=(",", ":"), ensure_ascii=False)
    title = f"User Interaction Graph: {source_name}"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title}</title>
  <style>
    :root {{
      --bg: #f5f0e8;
      --panel: rgba(255,255,255,0.88);
      --text: #16212f;
      --muted: #5f6e80;
      --owner: #bf5a36;
      --participant: #216b74;
      --highlight: #efb43c;
      --edge: rgba(22,33,47,0.18);
      --edge-strong: rgba(191,90,54,0.62);
      --grid: rgba(22,33,47,0.04);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: Georgia, "Times New Roman", serif;
      color: var(--text);
      background:
        radial-gradient(circle at top left, rgba(191,90,54,0.16), transparent 24%),
        radial-gradient(circle at bottom right, rgba(33,107,116,0.16), transparent 28%),
        linear-gradient(135deg, #efe5d6, var(--bg));
    }}
    .layout {{ display: grid; grid-template-columns: 340px 1fr; min-height: 100vh; }}
    .panel {{
      padding: 24px 20px;
      background: var(--panel);
      backdrop-filter: blur(12px);
      border-right: 1px solid rgba(22,33,47,0.08);
      overflow-y: auto;
    }}
    h1 {{ margin: 0 0 10px; font-size: 28px; line-height: 1.05; }}
    p {{ margin: 0 0 12px; color: var(--muted); line-height: 1.45; }}
    .control {{ margin: 16px 0; }}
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
      border: 1px solid rgba(22,33,47,0.15);
      background: rgba(255,255,255,0.92);
      color: var(--text);
      border-radius: 12px;
      font: inherit;
    }}
    .control button {{
      cursor: pointer;
      background: linear-gradient(135deg, var(--owner), #d37a4d);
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
      border: 1px solid rgba(22,33,47,0.08);
    }}
    .stat strong {{ display: block; font-size: 24px; }}
    .legend {{
      margin-top: 18px;
      padding-top: 16px;
      border-top: 1px solid rgba(22,33,47,0.08);
      font-size: 14px;
      color: var(--muted);
    }}
    .legend-row {{
      display: flex;
      align-items: center;
      gap: 8px;
      margin: 8px 0;
    }}
    .swatch {{ width: 12px; height: 12px; border-radius: 999px; }}
    .canvas-wrap {{ position: relative; min-width: 0; }}
    #graph {{
      display: block;
      width: 100%;
      height: 100vh;
      cursor: grab;
    }}
    #graph.grabbing {{ cursor: grabbing; }}
    .overlay {{
      position: absolute;
      top: 18px;
      right: 18px;
      padding: 10px 12px;
      border-radius: 12px;
      background: rgba(255,255,255,0.8);
      color: var(--muted);
      border: 1px solid rgba(22,33,47,0.08);
      font-size: 13px;
      max-width: min(460px, 80vw);
      white-space: pre-line;
    }}
    .tips {{
      margin-top: 10px;
      font-size: 13px;
      color: var(--muted);
      line-height: 1.4;
    }}
    @media (max-width: 920px) {{
      .layout {{ grid-template-columns: 1fr; }}
      .panel {{ border-right: 0; border-bottom: 1px solid rgba(22,33,47,0.08); }}
      #graph {{ height: 70vh; }}
    }}
  </style>
</head>
<body>
  <div class="layout">
    <aside class="panel">
      <h1>User Interaction Graph</h1>
      <p>This is a directed graph: each arrow points from sender to receiver. The visible graph is filtered from the downloaded owner-linked interactions.</p>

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
        <label for="node-filter">Node filter</label>
        <select id="node-filter">
          <option value="all">All nodes</option>
          <option value="owners">Agent owners only</option>
          <option value="participants">Non-owner counterparties only</option>
        </select>
      </div>
      <div class="control">
        <label for="usage-filter">Usage heuristic</label>
        <select id="usage-filter">
          <option value="all">All owner-linked edges</option>
          <option value="callee-owner">Receiver owns agent</option>
          <option value="owner-participant">Owner ↔ participant only</option>
          <option value="owner-involved">At least one owner endpoint</option>
        </select>
      </div>
      <div class="control">
        <label for="search">Highlight address</label>
        <input id="search" type="text" placeholder="0xabc...">
      </div>
      <div class="control">
        <button id="apply">Apply Filters</button>
      </div>

      <div class="legend">
        <div class="legend-row"><span class="swatch" style="background: var(--owner)"></span> Address that owned at least one agent</div>
        <div class="legend-row"><span class="swatch" style="background: var(--participant)"></span> Other interacting address</div>
        <div class="legend-row"><span class="swatch" style="background: var(--highlight)"></span> Search match</div>
      </div>
      <div class="tips">
        Drag empty space to pan. Scroll to zoom. Drag a node to inspect local structure.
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
    const state = {{
      graph: initialGraph,
      hoveredNode: null,
      hoveredEdge: null,
      draggingNode: null,
      panning: false,
      search: "",
      view: {{ scale: 1, offsetX: 0, offsetY: 0 }},
      simulation: null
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
    const nodeFilterEl = document.getElementById("node-filter");
    const usageFilterEl = document.getElementById("usage-filter");
    const searchEl = document.getElementById("search");
    let animationHandle = null;
    let lastPointer = {{ x: 0, y: 0 }};

    function directedDegrees(graph) {{
      const degree = new Map();
      for (const node of graph.vertices) {{
        degree.set(node.id, {{ indegree: 0, outdegree: 0, total: 0 }});
      }}
      for (const edge of graph.edges) {{
        const weight = edge.count || 1;
        const sourceStats = degree.get(edge.source) || {{ indegree: 0, outdegree: 0, total: 0 }};
        const targetStats = degree.get(edge.target) || {{ indegree: 0, outdegree: 0, total: 0 }};
        sourceStats.outdegree += weight;
        sourceStats.total += weight;
        targetStats.indegree += weight;
        targetStats.total += weight;
        degree.set(edge.source, sourceStats);
        degree.set(edge.target, targetStats);
      }}
      return degree;
    }}

    function updateStats() {{
      fullNodesEl.textContent = fullGraph.vertex_count.toLocaleString();
      fullEdgesEl.textContent = fullGraph.edge_count.toLocaleString();
      visibleNodesEl.textContent = state.graph.vertices.length.toLocaleString();
      visibleEdgesEl.textContent = state.graph.edges.length.toLocaleString();
    }}

    function filterGraph() {{
      const minEdgeCount = Math.max(1, Number(minEdgeCountEl.value) || 1);
      const maxNodes = Math.max(20, Number(maxNodesEl.value) || {DEFAULT_MAX_NODES});
      const nodeFilter = nodeFilterEl.value;
      const usageFilter = usageFilterEl.value;
      const search = searchEl.value.trim().toLowerCase();
      state.search = search;

      let vertices = fullGraph.vertices.map(node => ({{ ...node }}));
      let edges = fullGraph.edges.filter(edge => (edge.count || 1) >= minEdgeCount);
      const nodeById = new Map(vertices.map(node => [node.id, node]));

      if (usageFilter !== "all") {{
        edges = edges.filter(edge => {{
          const sourceNode = nodeById.get(edge.source);
          const targetNode = nodeById.get(edge.target);
          const sourceOwner = !!sourceNode?.is_agent_owner;
          const targetOwner = !!targetNode?.is_agent_owner;
          if (usageFilter === "callee-owner") return targetOwner;
          if (usageFilter === "owner-involved") return sourceOwner || targetOwner;
          if (usageFilter === "owner-participant") return sourceOwner !== targetOwner;
          return true;
        }});
      }}

      if (nodeFilter === "owners") vertices = vertices.filter(node => node.is_agent_owner);
      if (nodeFilter === "participants") vertices = vertices.filter(node => !node.is_agent_owner);

      const allowed = new Set(vertices.map(node => node.id));
      edges = edges.filter(edge => allowed.has(edge.source) && allowed.has(edge.target));

      const degree = directedDegrees({{ vertices, edges }});
      const ranked = Array.from(allowed).sort((a, b) => {{
        const da = degree.get(a)?.total || 0;
        const db = degree.get(b)?.total || 0;
        return db - da || a.localeCompare(b);
      }});
      const selected = new Set(ranked.slice(0, maxNodes));
      vertices = vertices
        .filter(node => selected.has(node.id))
        .map(node => {{
          const stats = degree.get(node.id) || {{ indegree: 0, outdegree: 0, total: 0 }};
          return {{ ...node, indegree: stats.indegree, outdegree: stats.outdegree, weighted_degree: stats.total }};
        }});
      edges = edges.filter(edge => selected.has(edge.source) && selected.has(edge.target));

      state.graph = {{ vertices, edges }};
      state.view = {{ scale: 1, offsetX: 0, offsetY: 0 }};
      initializeLayout();
      updateStats();
    }}

    function resizeCanvas() {{
      const rect = canvas.getBoundingClientRect();
      const ratio = window.devicePixelRatio || 1;
      canvas.width = Math.floor(rect.width * ratio);
      canvas.height = Math.floor(rect.height * ratio);
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    }}

    function initializeLayout() {{
      resizeCanvas();
      const width = canvas.clientWidth;
      const height = canvas.clientHeight;
      const degrees = directedDegrees(state.graph);
      const spiralBase = Math.min(width, height) * 0.34;
      const nodes = state.graph.vertices.map((node, index) => {{
        const angle = index * 0.55;
        const radius = spiralBase * Math.sqrt((index + 1) / Math.max(1, state.graph.vertices.length));
        const stats = degrees.get(node.id) || {{ indegree: 0, outdegree: 0, total: 0 }};
        return {{
          ...node,
          indegree: node.indegree ?? stats.indegree,
          outdegree: node.outdegree ?? stats.outdegree,
          degree: node.weighted_degree ?? stats.total,
          x: width / 2 + Math.cos(angle) * radius * 1.8,
          y: height / 2 + Math.sin(angle) * radius * 1.8,
          vx: 0,
          vy: 0,
          fx: null,
          fy: null,
          radius: 5 + Math.sqrt(Math.max(1, node.weighted_degree ?? stats.total)),
        }};
      }});
      const nodeById = new Map(nodes.map(node => [node.id, node]));
      const edges = state.graph.edges
        .map(edge => ({{ ...edge, sourceNode: nodeById.get(edge.source), targetNode: nodeById.get(edge.target) }}))
        .filter(edge => edge.sourceNode && edge.targetNode);
      state.simulation = {{ nodes, edges }};
      if (!animationHandle) animate();
    }}

    function worldToScreen(point) {{
      return {{
        x: point.x * state.view.scale + state.view.offsetX,
        y: point.y * state.view.scale + state.view.offsetY,
      }};
    }}

    function screenToWorld(x, y) {{
      return {{
        x: (x - state.view.offsetX) / state.view.scale,
        y: (y - state.view.offsetY) / state.view.scale,
      }};
    }}

    function step() {{
      const sim = state.simulation;
      if (!sim) return;
      const width = canvas.clientWidth;
      const height = canvas.clientHeight;
      const centerX = width / 2;
      const centerY = height / 2;

      for (let i = 0; i < sim.nodes.length; i += 1) {{
        const a = sim.nodes[i];
        for (let j = i + 1; j < sim.nodes.length; j += 1) {{
          const b = sim.nodes[j];
          let dx = b.x - a.x;
          let dy = b.y - a.y;
          const distSq = dx * dx + dy * dy + 0.01;
          const force = 4600 / distSq;
          const dist = Math.sqrt(distSq);
          dx /= dist;
          dy /= dist;
          a.vx -= dx * force;
          a.vy -= dy * force;
          b.vx += dx * force;
          b.vy += dy * force;

          const minSpacing = a.radius + b.radius + 10;
          if (dist < minSpacing) {{
            const push = (minSpacing - dist) * 0.08;
            a.vx -= dx * push;
            a.vy -= dy * push;
            b.vx += dx * push;
            b.vy += dy * push;
          }}
        }}
      }}

      for (const edge of sim.edges) {{
        const a = edge.sourceNode;
        const b = edge.targetNode;
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const dist = Math.max(1, Math.sqrt(dx * dx + dy * dy));
        const desired = 90 + Math.min(180, 14 * Math.max(1, edge.count || 1));
        const spring = (dist - desired) * 0.0035;
        const nx = dx / dist;
        const ny = dy / dist;
        a.vx += nx * spring;
        a.vy += ny * spring;
        b.vx -= nx * spring;
        b.vy -= ny * spring;
      }}

      for (const node of sim.nodes) {{
        node.vx += (centerX - node.x) * 0.0006;
        node.vy += (centerY - node.y) * 0.0006;
        node.vx *= 0.9;
        node.vy *= 0.9;
        if (node.fx !== null && node.fy !== null) {{
          node.x = node.fx;
          node.y = node.fy;
          node.vx = 0;
          node.vy = 0;
        }} else {{
          node.x += node.vx;
          node.y += node.vy;
        }}
      }}
    }}

    function drawArrow(from, to, edge, highlighted) {{
      const dx = to.x - from.x;
      const dy = to.y - from.y;
      const distance = Math.max(1, Math.sqrt(dx * dx + dy * dy));
      const nx = dx / distance;
      const ny = dy / distance;
      const start = {{
        x: from.x + nx * (from.radius + 2),
        y: from.y + ny * (from.radius + 2),
      }};
      const end = {{
        x: to.x - nx * (to.radius + 10),
        y: to.y - ny * (to.radius + 10),
      }};
      const edgeWidth = highlighted ? 2.2 : Math.min(4.5, 0.8 + Math.log2((edge.count || 1) + 1));
      ctx.strokeStyle = highlighted ? "rgba(191,90,54,0.72)" : "rgba(22,33,47,0.18)";
      ctx.lineWidth = edgeWidth;
      ctx.beginPath();
      ctx.moveTo(start.x, start.y);
      ctx.lineTo(end.x, end.y);
      ctx.stroke();

      const arrowSize = 7 + edgeWidth;
      ctx.fillStyle = highlighted ? "rgba(191,90,54,0.72)" : "rgba(22,33,47,0.28)";
      ctx.beginPath();
      ctx.moveTo(end.x, end.y);
      ctx.lineTo(end.x - nx * arrowSize - ny * arrowSize * 0.45, end.y - ny * arrowSize + nx * arrowSize * 0.45);
      ctx.lineTo(end.x - nx * arrowSize + ny * arrowSize * 0.45, end.y - ny * arrowSize - nx * arrowSize * 0.45);
      ctx.closePath();
      ctx.fill();
    }}

    function draw() {{
      const width = canvas.clientWidth;
      const height = canvas.clientHeight;
      ctx.clearRect(0, 0, width, height);
      ctx.fillStyle = "#f8f3e8";
      ctx.fillRect(0, 0, width, height);

      ctx.save();
      ctx.translate(state.view.offsetX, state.view.offsetY);
      ctx.scale(state.view.scale, state.view.scale);

      const sim = state.simulation;
      if (!sim) {{
        ctx.restore();
        return;
      }}

      for (const edge of sim.edges) {{
        const highlighted = state.hoveredEdge === edge ||
          (state.search && (edge.source.includes(state.search) || edge.target.includes(state.search)));
        drawArrow(edge.sourceNode, edge.targetNode, edge, highlighted);
      }}

      for (const node of sim.nodes) {{
        const highlighted = state.search && node.id.includes(state.search);
        ctx.beginPath();
        ctx.fillStyle = highlighted ? "#efb43c" : node.is_agent_owner ? "#bf5a36" : "#216b74";
        ctx.arc(node.x, node.y, node.radius, 0, Math.PI * 2);
        ctx.fill();
        if (state.hoveredNode === node || highlighted) {{
          ctx.lineWidth = 2;
          ctx.strokeStyle = "rgba(22,33,47,0.55)";
          ctx.stroke();
        }}
      }}

      ctx.restore();
    }}

    function animate() {{
      step();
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
      const local = screenToWorld(clientX - rect.left, clientY - rect.top);
      state.hoveredNode = null;
      state.hoveredEdge = null;
      if (!state.simulation) return;

      for (const node of state.simulation.nodes) {{
        if (Math.hypot(node.x - local.x, node.y - local.y) <= node.radius + 3) {{
          state.hoveredNode = node;
          const role = node.is_agent_owner ? "agent owner" : "participant";
          hoverCard.textContent =
            `${{node.id}}\\nrole=${{role}}\\nindegree=${{node.indegree || 0}}\\noutdegree=${{node.outdegree || 0}}\\ntotal=${{node.degree || 0}}\\nagents=${{node.agent_count || 0}}`;
          return;
        }}
      }}

      for (const edge of state.simulation.edges) {{
        if (distanceToSegment(local.x, local.y, edge.sourceNode.x, edge.sourceNode.y, edge.targetNode.x, edge.targetNode.y) < 5) {{
          state.hoveredEdge = edge;
          hoverCard.textContent =
            `${{edge.source}} -> ${{edge.target}}\\ncount=${{edge.count}}\\nexternal=${{edge.external_count || 0}}\\ninternal=${{edge.internal_count || 0}}\\nagent_ids=${{(edge.agent_ids || []).length}}`;
          return;
        }}
      }}
      hoverCard.textContent = "Hover a node or edge";
    }}

    canvas.addEventListener("mousemove", event => {{
      const rect = canvas.getBoundingClientRect();
      const x = event.clientX - rect.left;
      const y = event.clientY - rect.top;
      updateHover(event.clientX, event.clientY);
      if (state.draggingNode) {{
        const local = screenToWorld(x, y);
        state.draggingNode.fx = local.x;
        state.draggingNode.fy = local.y;
      }} else if (state.panning) {{
        state.view.offsetX += x - lastPointer.x;
        state.view.offsetY += y - lastPointer.y;
      }}
      lastPointer = {{ x, y }};
    }});

    canvas.addEventListener("mousedown", event => {{
      const rect = canvas.getBoundingClientRect();
      lastPointer = {{ x: event.clientX - rect.left, y: event.clientY - rect.top }};
      updateHover(event.clientX, event.clientY);
      if (state.hoveredNode) {{
        state.draggingNode = state.hoveredNode;
        state.draggingNode.fx = state.draggingNode.x;
        state.draggingNode.fy = state.draggingNode.y;
      }} else {{
        state.panning = true;
        canvas.classList.add("grabbing");
      }}
    }});

    window.addEventListener("mouseup", () => {{
      if (state.draggingNode) {{
        state.draggingNode.fx = null;
        state.draggingNode.fy = null;
        state.draggingNode = null;
      }}
      state.panning = false;
      canvas.classList.remove("grabbing");
    }});

    canvas.addEventListener("wheel", event => {{
      event.preventDefault();
      const rect = canvas.getBoundingClientRect();
      const x = event.clientX - rect.left;
      const y = event.clientY - rect.top;
      const before = screenToWorld(x, y);
      const factor = event.deltaY < 0 ? 1.08 : 0.92;
      state.view.scale = Math.max(0.25, Math.min(4, state.view.scale * factor));
      state.view.offsetX = x - before.x * state.view.scale;
      state.view.offsetY = y - before.y * state.view.scale;
    }}, {{ passive: false }});

    window.addEventListener("resize", initializeLayout);
    document.getElementById("apply").addEventListener("click", filterGraph);
    searchEl.addEventListener("keydown", event => {{ if (event.key === "Enter") filterGraph(); }});

    updateStats();
    initializeLayout();
  </script>
</body>
</html>
"""


def render_user_graph_html(
    graph_path: str = DEFAULT_GRAPH_INPUT,
    output_path: str = DEFAULT_HTML_OUTPUT,
    *,
    max_nodes: int = DEFAULT_MAX_NODES,
    min_edge_count: int = DEFAULT_MIN_EDGE_COUNT,
) -> Path:
    graph_file = Path(graph_path)
    graph = json.loads(graph_file.read_text(encoding="utf-8"))
    initial_graph = _filter_graph_for_visualization(graph, min_edge_count=min_edge_count, max_nodes=max_nodes)
    html = _build_html(graph, initial_graph, graph_file.name)
    output_file = Path(output_path)
    output_file.write_text(html, encoding="utf-8")
    return output_file


def main() -> int:
    parser = argparse.ArgumentParser(description="Render a user interaction graph JSON as an HTML visualization.")
    parser.add_argument("--graph", default=DEFAULT_GRAPH_INPUT, help="Input graph JSON file")
    parser.add_argument("--output", default=DEFAULT_HTML_OUTPUT, help="Output HTML file")
    parser.add_argument("--max-nodes", type=int, default=DEFAULT_MAX_NODES, help="Initial node limit")
    parser.add_argument("--min-edge-count", type=int, default=DEFAULT_MIN_EDGE_COUNT, help="Initial edge-count filter")
    args = parser.parse_args()

    output = render_user_graph_html(
        graph_path=args.graph,
        output_path=args.output,
        max_nodes=args.max_nodes,
        min_edge_count=args.min_edge_count,
    )
    print(f"Rendered user interaction graph to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
