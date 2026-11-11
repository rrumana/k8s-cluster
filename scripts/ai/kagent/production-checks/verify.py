#!/usr/bin/env python3
"""Read-only HTTP checks of the temporary, GitOps-provisioned mesh fixtures."""
import datetime
import json
from pathlib import Path
import subprocess
import sys

NS = "kagent-platform-checks"
receipt = {"kubernetes": "1.37.2", "linkerd": "edge-26.11.1", "requests": []}


def k(*args, check=True):
    return subprocess.run(["kubectl", *args], capture_output=True, text=True, check=check, timeout=45)


def request(client, url, status, forged=False):
    args = ["exec", "-n", NS, client, "-c", "client", "--", "curl", "-sS", "--max-time", "5", "-w", "\n%{http_code}"]
    if forged:
        args += ["-H", "l5d-client-id: allowed." + NS + ".serviceaccount.identity.service-mesh.cluster.local"]
    r = k(*args, url, check=False)
    body, _, code = r.stdout.rpartition("\n")
    entry = {"client": client, "url": url, "status": code, "forged_identity": forged}
    receipt["requests"].append(entry)
    assert r.returncode == 0 and code == str(status), entry
    if status == 200:
        assert body == "linkerd137-pass", entry


try:
    nodes = json.loads(k("get", "nodes", "-o", "json").stdout)["items"]
    assert len(nodes) == 6 and all(n["status"]["nodeInfo"]["kubeletVersion"] == "v1.37.2" for n in nodes)
    pods = json.loads(k("-n", NS, "get", "pods", "-o", "json").stdout)["items"]
    allowed = [p for p in pods if p["metadata"].get("labels", {}).get("app") == "mesh-allowed"]
    servers = [p for p in pods if p["metadata"].get("labels", {}).get("app") == "mesh-server"]
    assert len(allowed) == 6 and {p["spec"]["nodeName"] for p in allowed} == {n["metadata"]["name"] for n in nodes}
    assert len(servers) == 2 and len({p["spec"]["nodeName"] for p in servers}) == 2
    for p in pods:
        names = [c["name"] for c in p["spec"].get("initContainers", []) + p["spec"]["containers"]]
        if p["metadata"]["name"] == "plaintext-v2":
            assert "linkerd-proxy" not in names
        else:
            assert "linkerd-proxy" in names
        assert all(c["ready"] for c in p["status"]["containerStatuses"])
    urls = ["http://server." + NS + ".svc.cluster.local:8080/", *["http://" + p["status"]["podIP"] + ":8080/" for p in servers]]
    for p in allowed:
        for url in urls:
            request(p["metadata"]["name"], url, 200)
    for client in ["denied-v2", "plaintext-v2"]:
        for url in urls:
            request(client, url, 403)
        request(client, urls[0], 403, forged=True)
    metrics = k("-n", NS, "exec", allowed[0]["metadata"]["name"], "-c", "client", "--", "curl", "-sS", "http://127.0.0.1:4191/metrics").stdout
    tls = [line for line in metrics.splitlines() if 'tls="true"' in line and "server." + NS + ".serviceaccount.identity.service-mesh.cluster.local" in line and not line.startswith("#") and float(line.rsplit(" ", 1)[1]) > 0]
    assert tls, "No positive mTLS metric for the fixture server identity"
    invalid = {"apiVersion": "linkerd.io/v1alpha2", "kind": "ServiceProfile", "metadata": {"namespace": NS, "name": "invalid." + NS + ".svc.cluster.local"}, "spec": {"routes": [{"name": "invalid", "condition": {"method": "GET", "pathRegex": "/"}, "timeout": "one-second"}]}}
    r = subprocess.run(["kubectl", "create", "--dry-run=server", "-f", "-"], input=json.dumps(invalid), capture_output=True, text=True, timeout=30)
    assert r.returncode != 0 and "invalid timeout" in r.stderr
    receipt.update(result="passed", nodes=[p["spec"]["nodeName"] for p in allowed], positive_mtls_metric=True, invalid_service_profile_rejected=True)
    print("Linkerd: six-node service/direct-Pod access, mTLS identity, plaintext/wrong-SA/forged-header rejection, webhook validation passed")
except BaseException:
    receipt["result"] = "failed"
    raise
finally:
    receipt["finished_at_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    Path(sys.argv[1]).write_text(json.dumps(receipt, indent=2) + "\n")
