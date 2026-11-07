"""Homepage Spark layout/metric contracts; requires PyYAML."""
from pathlib import Path
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]


class SparkDashboardTests(unittest.TestCase):
    def test_shared_node_grid_and_existing_metric_types(self):
        for name in ("homepage", "homepage-client"):
            with self.subTest(dashboard=name):
                directory = ROOT / "cluster/apps/productivity" / name
                config = yaml.safe_load((directory / "configmap.yaml").read_text())["data"]
                layout = yaml.safe_load(config["settings.yaml"])["layout"]
                services = yaml.safe_load(config["services.yaml"])
                groups = {key: value for group in services for key, value in group.items()}
                service_cards = {key: value for card in groups["Services"] for key, value in card.items()}
                self.assertNotIn("LibreChat", service_cards)
                chat = service_cards["OpenWebUI"]
                self.assertEqual(chat["app"], "openwebui")
                self.assertEqual(chat["podSelector"], "app=openwebui")
                self.assertEqual(chat["namespace"], "ai")
                self.assertEqual(chat["href"], "https://chat.rcrumana.xyz")
                self.assertEqual(chat["icon"], "open-webui.png")
                if name == "homepage":
                    for metric in chat["widget"]["metrics"]:
                        self.assertIn("openwebui", metric["query"])
                        self.assertNotIn("librechat", metric["query"])
                self.assertEqual(len(groups["Nodes"]), 6)
                self.assertEqual(layout["Nodes"]["columns"], 3)
                self.assertNotIn("Accelerators", layout)
                self.assertNotIn("Accelerators", groups)
                self.assertEqual([next(iter(card)) for card in groups["Nodes"]], ["eva-1", "eva-2", "eva-3", "eva-4", "spark-1", "spark-2"])
                expected = ["GPU", "RAM", "Temp", "Up"] if name == "homepage" else ["Ready", "CPU", "RAM", "Temp"]
                for rank, card in enumerate(groups["Nodes"][-2:], 1):
                    service = card[f"spark-{rank}"]
                    if name == "homepage":
                        self.assertEqual(service["siteMonitor"], f"http://192.168.1.{18 + rank}:9100/")
                    widget = service["widgets"][0] if "widgets" in service else service["widget"]
                    metrics = {item["label"]: item for item in widget["metrics"]}
                    self.assertEqual(list(metrics), expected)
                    self.assertIn("node_memory_MemAvailable_bytes", metrics["RAM"]["query"])
                    self.assertIn(f"192.168.1.{18 + rank}:9100", metrics["RAM"]["query"])
                    self.assertIn("thermal_thermal_zone0", metrics["Temp"]["query"])
                    if name == "homepage":
                        self.assertEqual(metrics["GPU"]["query"], f'max(DCGM_FI_DEV_GPU_UTIL{{hostname="spark-{rank}"}}) / 100')
                        self.assertEqual(metrics["GPU"]["format"]["scale"], 100)
                        self.assertEqual(metrics["GPU"]["format"]["type"], "percent")
                        self.assertIn("node_infiniband_port_data_transmitted_bytes_total", metrics["Up"]["query"])
                        self.assertIn("sum(rate(", metrics["Up"]["query"])
                        self.assertNotIn("enP7s7", metrics["Up"]["query"])
                    else:
                        self.assertEqual(metrics["Ready"]["query"], f'kube_node_status_condition{{node="spark-{rank}",condition="Ready",status="true"}}')
                deployment = yaml.safe_load((directory / "deployment.yaml").read_text())
                self.assertTrue(deployment["spec"]["template"]["metadata"]["annotations"]["homepage.rcrumana.xyz/config-revision"])
                container = deployment["spec"]["template"]["spec"]["containers"][0]
                self.assertTrue(any(e["name"] == "NODE_OPTIONS" and "agent-policy.cjs" in e["value"] for e in container["env"]))

    def test_runtime_policy_matches_on_both_dashboards(self):
        root = ROOT / "cluster/apps/productivity"
        for file in ("agent-policy.cjs", "widget-resilience.js", "dashboard.css"):
            self.assertEqual((root / "homepage/runtime" / file).read_bytes(), (root / "homepage-client/runtime" / file).read_bytes())



if __name__ == "__main__":
    unittest.main()
