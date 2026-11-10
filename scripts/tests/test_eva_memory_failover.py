"""Exercise the deployed PromQL with promtool, Python 3 and PyYAML.

Run: PROMTOOL=/path/to/promtool python scripts/tests/test_eva_memory_failover.py
Fixtures use bytes and contain four Evas with 4/4/4/3 OSDs. No cluster writes.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

G = 1024 ** 3
PREFIX = "eva_pool:memory_current_load_failover_headroom_bytes"
NODES = [f"eva-{i}" for i in range(1, 5)]


class Fixture:
    def __init__(self):
        self.series = []
        self.add("up", {"job": "kube-state-metrics"}, 1)
        for i, node in enumerate(NODES):
            ip = ["192.168.1.16", "192.168.1.17", "192.168.1.18", "192.168.1.21"][i]
            self.add("kube_node_info", {"job": "kube-state-metrics", "node": node, "internal_ip": ip}, 1)
            self.add("kube_node_status_condition", {"job": "kube-state-metrics", "node": node, "condition": "Ready", "status": "true"}, 1)
            self.add("kube_node_spec_unschedulable", {"job": "kube-state-metrics", "node": node}, 0)
            self.add("kube_node_status_allocatable", {"job": "kube-state-metrics", "node": node, "resource": "memory"}, 60 * G)
            self.add("up", {"job": "node-exporter", "instance": ip + ":9100"}, 1)
            self.add("node_memory_MemAvailable_bytes", {"job": "node-exporter", "instance": ip + ":9100"}, 16 * G)
            self.add("up", {"job": "kubelet", "metrics_path": "/metrics/cadvisor", "node": node}, 1)
            for j in range(4 if i < 3 else 3):
                self.pod(node, "rook-ceph", f"rook-ceph-osd-{i * 4 + j}-hash", "osd", 6 * G, request=8 * G)
            self.pod(node, "kube-system", "agent-" + node, "agent", G, owner="DaemonSet", request=G)
            self.pod(node, "kube-system", "kube-apiserver-" + node, "api", 2 * G, owner="Node", request=2 * G)
            self.pod(node, "apps", "app-" + node, "app", 8 * G, request=20 * G)
        # Presence of the family is required even when this completed init is idle.
        self.add("kube_pod_init_container_status_running", {"job": "kube-state-metrics", "namespace": "apps", "pod": "app-eva-1", "container": "setup"}, 0)

    def add(self, metric, labels, value, values=None):
        self.series.append({"metric": metric, "labels": labels, "values": values or f"{value}+0x16"})

    def pod(self, node, namespace, pod, container, rss, owner="ReplicaSet", request=0):
        labels = {"job": "kube-state-metrics", "namespace": namespace, "pod": pod}
        self.add("kube_pod_info", {**labels, "node": node}, 1)
        self.add("kube_pod_owner", {**labels, "owner_kind": owner, "owner_is_controller": "true", "owner_name": owner + "-owner"}, 1)
        self.add("kube_pod_container_resource_requests", {**labels, "node": node, "container": container, "resource": "memory"}, request)
        self.container(node, namespace, pod, container, rss)

    def container(self, node, namespace, pod, container, rss, kernel=0, init=False, running=1):
        labels = {"job": "kubelet", "metrics_path": "/metrics/cadvisor", "node": node, "namespace": namespace, "pod": pod, "container": container}
        self.add("container_memory_rss", labels, rss)
        self.add("container_memory_kernel_usage", labels, kernel)
        status = "kube_pod_init_container_status_running" if init else "kube_pod_container_status_running"
        self.add(status, {"job": "kube-state-metrics", "namespace": namespace, "pod": pod, "container": container}, running)

    def change(self, metric, match, value=None, remove=False, values=None):
        found = False
        for row in self.series[:]:
            if row["metric"] == metric and all(row["labels"].get(k) == v for k, v in match.items()):
                found = True
                if remove:
                    self.series.remove(row)
                else:
                    row["values"] = values or f"{value}+0x16"
        assert found, (metric, match)

    def input(self):
        return [{"series": r["metric"] + "{" + ",".join(k + "=" + json.dumps(v) for k, v in sorted(r["labels"].items())) + "}", "values": r["values"]} for r in self.series]


def capacity_alert(node, deficit):
    return {
        "exp_labels": {"failed_node": node, "severity": "warning"},
        "exp_annotations": {
            "summary": f"Current memory load may not fit after losing {node}",
            "description": f"If {node} fails now, its movable workloads exceed the other Ready, schedulable Evas' available memory by {deficit}GiB. This estimates current memory use with reclaimable file cache excluded; host-local OSDs, node agents and static control-plane copies do not move. Scheduling and startup requirements still need separate checks.",
        },
    }


def metrics_alert(node):
    return {
        "exp_labels": {"node": node, "severity": "warning"},
        "exp_annotations": {
            "summary": "Eva current-memory failover monitoring has incomplete data",
            "description": f"Memory observations or Kubernetes metadata are incomplete for {node}. Check node-exporter, kubelet cAdvisor and kube-state-metrics; the current-load failover estimate requires complete data.",
        },
    }


def case(name, fixture, headroom=None, alerts=(), missing=()):
    if headroom is None:
        headroom = {n: 40 for n in NODES}
    return {
        "name": name,
        "interval": "30s",
        "input_series": fixture.input(),
        "promql_expr_test": [{"expr": PREFIX, "eval_time": "6m", "exp_samples": [
            {"labels": PREFIX + '{failed_node="' + n + '"}', "value": value * G}
            for n, value in headroom.items()
        ]}],
        "alert_rule_test": [
            {"eval_time": "6m", "alertname": "EvaMemoryFailoverCapacity", "exp_alerts": list(alerts)},
            {"eval_time": "6m", "alertname": "EvaMemoryFailoverMetricsUnavailable", "exp_alerts": [metrics_alert(n) for n in missing]},
        ],
    }


def cases():
    tests = [case("large reservations do not page when current load fits", Fixture())]
    f = Fixture()
    f.change("kube_pod_container_resource_requests", {}, 0)
    tests.append(case("whole workloads with no request still count by measured usage", f))
    f = Fixture()
    f.change("container_memory_rss", {}, 0)
    tests.append(case("present zero-byte observations are valid data", f, {n: 48 for n in NODES}))
    f = Fixture()
    for n in NODES:
        f.add("container_memory_working_set_bytes", {"job": "kubelet", "metrics_path": "/metrics/resource", "node": n, "namespace": "apps", "pod": "app-" + n, "container": "app"}, 50 * G)
        f.add("container_memory_rss", {"job": "kubelet", "metrics_path": "/metrics/resource", "node": n, "namespace": "apps", "pod": "app-" + n, "container": "app"}, 50 * G)
    tests.append(case("file cache and a second resource scrape do not inflate migration", f))
    f = Fixture()
    f.add("container_memory_rss", {"job": "kubelet", "metrics_path": "/metrics/cadvisor", "node": "eva-1", "namespace": "apps", "pod": "app-eva-1", "container": "app", "endpoint": "duplicate"}, 8 * G)
    tests.append(case("duplicate cadvisor series are counted once", f))
    f = Fixture()
    f.container("eva-1", "apps", "app-eva-1", "proxy", 3 * G, kernel=G, init=True)
    tests.append(case("running native sidecars and kernel memory count without requests", f, {**{n: 40 for n in NODES}, "eva-1": 36}))
    f = Fixture()
    f.change("container_memory_kernel_usage", {"pod": "app-eva-1"}, 2 * G)
    tests.append(case("current application kernel memory moves with its process", f, {**{n: 40 for n in NODES}, "eva-1": 38}))
    f = Fixture()
    f.container("eva-1", "apps", "app-eva-1", "old", 30 * G, running=0)
    f.container("eva-1", "apps", "app-eva-1", "POD", 30 * G)
    # The sandbox is a cAdvisor cgroup, never a Kubernetes application container.
    f.change("kube_pod_container_status_running", {"container": "POD"}, remove=True)
    tests.append(case("terminated containers and sandbox are excluded", f))
    f = Fixture()
    for r in f.series[:]:
        if r["labels"].get("pod") == "app-eva-4":
            f.series.remove(r)
    tests.append(case("a host with only non-migrating pods legitimately has zero movable bytes", f, {**{n: 40 for n in NODES}, "eva-4": 48}))
    f = Fixture()
    f.pod("eva-4", "rook-ceph", "rook-ceph-rgw-backups-test", "rgw", 4 * G)
    tests.append(case("RGW is movable even though it is a Ceph service", f, {**{n: 40 for n in NODES}, "eva-4": 36}))
    f = Fixture()
    f.pod("eva-4", "rook-ceph", "rook-ceph-osd-prepare-eva-4-test", "prepare", 5 * G, owner="Job")
    tests.append(case("OSD prepare names are not mistaken for running disk-bound OSDs", f, {**{n: 40 for n in NODES}, "eva-4": 35}))
    f = Fixture()
    f.pod("eva-4", "rook-ceph", "rook-ceph-osd-15-hash", "osd", 6 * G, request=8 * G)
    f.change("node_memory_MemAvailable_bytes", {"instance": "192.168.1.21:9100"}, 10 * G)
    tests.append(case("a fourth OSD stays local on loss but consumes capacity in surviving cases", f, {**{n: 34 for n in NODES}, "eva-4": 40}))
    f = Fixture()
    f.pod("spark-1", "ai", "model-spark", "model", 90 * G, request=100 * G)
    f.add("node_memory_MemAvailable_bytes", {"job": "node-exporter", "instance": "192.168.1.19:9100"}, 80 * G)
    tests.append(case("Spark workloads and memory are outside the Eva pool", f))
    f = Fixture()
    f.change("kube_node_spec_unschedulable", {"node": "eva-4"}, 1)
    tests.append(case("cordoned hosts cannot receive replacement workloads", f, {**{n: 24 for n in NODES}, "eva-4": 40}))
    f = Fixture()
    f.change("kube_node_status_condition", {"node": "eva-4"}, 0)
    f.change("up", {"job": "node-exporter", "instance": "192.168.1.21:9100"}, 0)
    f.change("up", {"job": "kubelet", "node": "eva-4"}, 0)
    tests.append(case("evaluate a further failure using only currently Ready hosts", f, {n: 24 for n in NODES[:-1]}))
    f = Fixture()
    for n in NODES:
        f.change("container_memory_rss", {"pod": "app-" + n}, (10 if n == "eva-1" else 2) * G)
    f.change("node_memory_MemAvailable_bytes", {}, 2 * G)
    pressure = case("real present-load deficit pages for the hypothetical failed host", f, {**{n: 4 for n in NODES}, "eva-1": -4}, [capacity_alert("eva-1", 4)])
    pressure["alert_rule_test"].append({"eval_time": "4m", "alertname": "EvaMemoryFailoverCapacity", "exp_alerts": []})
    tests.append(pressure)
    f.change("node_memory_MemAvailable_bytes", {}, values=f"{2 * G}+0x3 {16 * G}+0x12")
    tests.append(case("short pressure spike does not page after recovery", f, {**{n: 46 for n in NODES}, "eva-1": 38}))
    for metric, match in [
        ("container_memory_rss", {"pod": "app-eva-1"}),
        ("container_memory_kernel_usage", {"pod": "app-eva-1"}),
        ("node_memory_MemAvailable_bytes", {"instance": "192.168.1.16:9100"}),
    ]:
        f = Fixture()
        f.change(metric, match, remove=True)
        tests.append(case("missing " + metric + " is monitoring failure, not zero memory", f, {}, missing=["eva-1"]))
    for labels in [{"job": "node-exporter", "instance": "192.168.1.16:9100"}, {"job": "kubelet", "node": "eva-1"}]:
        f = Fixture()
        f.change("up", labels, 0)
        tests.append(case("failed scrape " + labels["job"] + " invalidates old samples", f, {}, missing=["eva-1"]))
    for metric in ["kube_pod_info", "kube_pod_container_status_running"]:
        f = Fixture()
        f.change(metric, {"pod": "app-eva-1"}, remove=True)
        tests.append(case("positive memory with missing " + metric + " metadata cannot be silently omitted", f, {}, missing=["eva-1"]))
    f = Fixture()
    f.change("up", {"job": "kube-state-metrics"}, 0)
    tests.append(case("KSM outage cannot produce optimistic headroom", f, {}, missing=["eva-pool"]))
    f = Fixture()
    f.change("kube_pod_init_container_status_running", {}, remove=True)
    tests.append(case("missing native-sidecar metadata invalidates the estimate", f, {}, missing=["eva-pool"]))
    f = Fixture()
    f.change("kube_node_status_condition", {"node": "eva-4"}, remove=True)
    tests.append(case("missing readiness metadata cannot silently shrink the observed pool", f, {}, missing=["eva-pool"]))
    return tests


class MemoryFailoverRules(unittest.TestCase):
    def test_prometheus_failure_scenarios(self):
        promtool = os.environ.get("PROMTOOL") or shutil.which("promtool")
        self.assertTrue(promtool, "Install promtool or set PROMTOOL; PyYAML is also required")
        root = Path(__file__).resolve().parents[2]
        manifest = yaml.safe_load((root / "cluster/platform/observability/monitoring/capacity-and-batch-alerts.yaml").read_text())
        scenarios = cases()
        with tempfile.TemporaryDirectory(prefix="eva-memory-rules-") as temp:
            temp = Path(temp)
            (temp / "rules.yaml").write_text(yaml.safe_dump(manifest["spec"], sort_keys=False))
            (temp / "tests.yaml").write_text(yaml.safe_dump({"rule_files": ["rules.yaml"], "evaluation_interval": "30s", "group_eval_order": [g["name"] for g in manifest["spec"]["groups"]], "tests": scenarios}, sort_keys=False))
            result = subprocess.run([str(Path(promtool).resolve()), "test", "rules", "tests.yaml"], cwd=temp, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        print(f"Validated {len(scenarios)} Prometheus failure/data-quality scenarios")


if __name__ == "__main__":
    unittest.main()
