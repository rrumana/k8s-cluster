"""Homepage Spark layout/metric contracts; requires PyYAML."""
from pathlib import Path
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]


class SparkDashboardTests(unittest.TestCase):
    def test_third_node_row_and_existing_metric_types(self):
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
                self.assertEqual(layout["Accelerators"], {"header": False, "style": "row", "columns": 2})
                order = list(groups)
                self.assertEqual(order.index("Accelerators"), order.index("Nodes") + 1)
                self.assertEqual([next(iter(card)) for card in groups["Accelerators"]], ["spark-1", "spark-2"])
                expected = ["CPU", "GPU", "RAM", "Temp"] if name == "homepage" else ["Ready", "CPU", "RAM", "Temp"]
                for rank, card in enumerate(groups["Accelerators"], 1):
                    service = card[f"spark-{rank}"]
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
                    else:
                        self.assertEqual(metrics["Ready"]["query"], f'kube_node_status_condition{{node="spark-{rank}",condition="Ready",status="true"}}')
                deployment = yaml.safe_load((directory / "deployment.yaml").read_text())
                revision = "2026-09-10-spark-gpu-activity" if name == "homepage" else "2026-09-10-spark-row-openwebui-status"
                self.assertEqual(deployment["spec"]["template"]["metadata"]["annotations"]["homepage.rcrumana.xyz/config-revision"], revision)


if __name__ == "__main__":
    unittest.main()
