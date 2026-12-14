import json
import tempfile
import unittest
from pathlib import Path

from dataset.scripts import render_contract_graph


class RenderContractGraphTests(unittest.TestCase):
    def test_filter_graph_for_visualization_limits_nodes(self):
        graph = {
            "vertices": [{"id": "a"}, {"id": "b"}, {"id": "c"}],
            "edges": [
                {"source": "a", "target": "b", "count": 3},
                {"source": "a", "target": "c", "count": 1},
            ],
        }

        filtered = render_contract_graph._filter_graph_for_visualization(graph, min_edge_count=2, max_nodes=2)

        self.assertEqual(filtered["vertex_count"], 2)
        self.assertEqual(filtered["edge_count"], 1)
        self.assertEqual({vertex["id"] for vertex in filtered["vertices"]}, {"a", "b"})

    def test_render_graph_html_writes_html_file(self):
        graph = {
            "vertex_count": 2,
            "edge_count": 1,
            "vertices": [{"id": "a"}, {"id": "b"}],
            "edges": [{"source": "a", "target": "b", "count": 1, "contract_addresses": []}],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            graph_path = Path(tmpdir) / "graph.json"
            output_path = Path(tmpdir) / "graph.html"
            graph_path.write_text(json.dumps(graph), encoding="utf-8")

            written = render_contract_graph.render_graph_html(
                graph_path=str(graph_path),
                output_path=str(output_path),
                max_nodes=100,
                min_edge_count=1,
            )

            html = written.read_text(encoding="utf-8")

        self.assertEqual(written, output_path)
        self.assertIn("Interaction Graph", html)
        self.assertIn('"vertex_count":2', html)
