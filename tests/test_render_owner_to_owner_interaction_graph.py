import json
import tempfile
import unittest
from pathlib import Path

from dataset.scripts import render_owner_to_owner_interaction_graph


class RenderOwnerToOwnerInteractionGraphTests(unittest.TestCase):
    def test_render_owner_to_owner_graph_html_writes_html_file(self):
        graph = {
            "vertex_count": 2,
            "edge_count": 1,
            "vertices": [
                {"id": "a", "is_agent_owner": True, "agent_ids": [1], "agent_count": 1},
                {"id": "b", "is_agent_owner": True, "agent_ids": [2], "agent_count": 1},
            ],
            "edges": [{"source": "a", "target": "b", "count": 2}],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            graph_path = Path(tmpdir) / "graph.json"
            output_path = Path(tmpdir) / "graph.html"
            graph_path.write_text(json.dumps(graph), encoding="utf-8")

            result = render_owner_to_owner_interaction_graph.render_user_graph_html(
                graph_path=str(graph_path),
                output_path=str(output_path),
                max_nodes=100,
                min_edge_count=1,
            )

            html = Path(result).read_text(encoding="utf-8")

        self.assertEqual(Path(result), output_path)
        self.assertIn("User Interaction Graph", html)
        self.assertIn('"edge_count":1', html)
