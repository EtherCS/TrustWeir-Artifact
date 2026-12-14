import json
import unittest
from unittest.mock import patch

from dataset.scripts import download_agents


class DownloadAgentsTests(unittest.TestCase):
    def test_collects_agents_from_embedded_json(self):
        html = (
            '<script id="__NEXT_DATA__" type="application/json">'
            '{"props":{"pageProps":{"agents":[{"agentId":"a1","name":"alpha"},'
            '{"agentId":"a2","name":"beta"}]}}}'
            "</script>"
        )

        with patch.object(download_agents, "_http_get", return_value=html):
            payload = download_agents.download_all_agents("https://8004scan.io/networks", timeout=5)

        self.assertEqual(payload["total_agents"], 2)
        self.assertEqual({a["agentId"] for a in payload["agents"]}, {"a1", "a2"})

    def test_discovers_and_paginates_api_urls(self):
        html = '<script>const endpoint="/api/agents?page=1";</script>'

        page1 = json.dumps(
            {
                "agents": [{"agentId": "a1", "name": "alpha"}],
                "pagination": {"page": 1, "totalPages": 2},
            }
        )
        page2 = json.dumps({"agents": [{"agentId": "a2", "name": "beta"}]})

        responses = {
            "https://8004scan.io/networks": html,
            "https://8004scan.io/api/agents?page=1": page1,
            "https://8004scan.io/api/agents?page=2": page2,
        }

        def fake_get(url, timeout=None, **kwargs):
            return responses[url]

        with patch.object(download_agents, "_http_get", side_effect=fake_get):
            payload = download_agents.download_all_agents("https://8004scan.io/networks", timeout=5)

        self.assertEqual(payload["total_agents"], 2)
        self.assertEqual({a["agentId"] for a in payload["agents"]}, {"a1", "a2"})

    def test_falls_back_to_sitemap_agent_urls(self):
        html = "<html><body>No embedded agent JSON</body></html>"
        sitemap = """<?xml version=\"1.0\" encoding=\"UTF-8\"?>
<urlset xmlns=\"http://www.sitemaps.org/schemas/sitemap/0.9\">
  <url><loc>https://8004scan.io/agents/bsc/123</loc></url>
  <url><loc>https://8004scan.io/agents/base/456</loc></url>
</urlset>
"""

        responses = {
            "https://8004scan.io/networks": html,
            "https://8004scan.io/sitemap.xml": sitemap,
        }

        def fake_get(url, timeout=None, **kwargs):
            return responses[url]

        with patch.object(download_agents, "_http_get", side_effect=fake_get):
            payload = download_agents.download_all_agents("https://8004scan.io/networks", timeout=5)

        self.assertEqual(payload["total_agents"], 2)
        self.assertEqual({a["agent_id"] for a in payload["agents"]}, {"123", "456"})


if __name__ == "__main__":
    unittest.main()
