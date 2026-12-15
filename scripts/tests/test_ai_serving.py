"""Offline contracts for current AI serving and its data boundaries. Requires kubectl and requirements-ai.txt.

Run: python -m unittest discover -s scripts/tests -p test_ai_serving.py -v
No Kubernetes writes, model downloads, GPU allocations, or credentials required.
"""
import importlib.util
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
AI = ROOT / "cluster/apps/ai"
bootstrap_spec = importlib.util.spec_from_file_location("qdrant_bootstrap", AI / "openwebui/bootstrap-qdrant.py")
qdrant_bootstrap = importlib.util.module_from_spec(bootstrap_spec)
bootstrap_spec.loader.exec_module(qdrant_bootstrap)


def render(path):
    result = subprocess.run(
        ["kubectl", "kustomize", str(ROOT / path)], check=True,
        capture_output=True, text=True,
    )
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def object_named(docs, kind, name):
    return next(d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name)


class ManifestContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.web = render("cluster/apps/ai/openwebui")
        cls.inference = render("cluster/apps/ai/tensorfold")
        cls.gateway = render("cluster/apps/ai/llm-gateway")
        cls.apps = render("cluster/platform/gitops/argocd/apps")

    def test_webui_ha_storage_and_scheduling(self):
        deployment = object_named(self.web, "Deployment", "openwebui")
        pod = deployment["spec"]["template"]["spec"]
        self.assertEqual(deployment["spec"]["replicas"], 2)
        self.assertEqual(deployment["spec"]["strategy"]["rollingUpdate"]["maxSurge"], 0)
        self.assertEqual(pod["nodeSelector"]["homelab.rcrumana.xyz/node-plane"], "storage")
        self.assertIn("requiredDuringSchedulingIgnoredDuringExecution", pod["affinity"]["podAntiAffinity"])
        self.assertEqual(object_named(self.web, "PodDisruptionBudget", "openwebui")["spec"]["minAvailable"], 1)
        pvc = object_named(self.web, "PersistentVolumeClaim", "openwebui-data-replicated")
        self.assertEqual(pvc["spec"]["accessModes"], ["ReadWriteMany"])
        self.assertEqual(pvc["spec"]["storageClassName"], "cephfs-replicated")
        container = pod["containers"][0]
        self.assertEqual(container["readinessProbe"]["httpGet"]["path"], "/ready")
        self.assertEqual(container["livenessProbe"]["httpGet"]["path"], "/health")
        env = {e["name"]: e.get("value") for e in container.get("env", [])}
        self.assertNotIn("RAG_EMBEDDING_QUERY_PREFIX", env)
        self.assertNotEqual(env.get("WEBUI_AUTH"), "false")
        volumes = {volume["name"]: volume for volume in pod["volumes"]}
        self.assertEqual(volumes["static"], {"name": "static", "emptyDir": {}})
        static_init = next(item for item in pod["initContainers"] if item["name"] == "static-assets")
        self.assertIn('"/writable-static/assets"', static_init["args"][0])
        self.assertEqual(static_init["volumeMounts"], [
            {"name": "static", "mountPath": "/writable-static"}])
        self.assertIn(
            {"name": "static", "mountPath": "/app/backend/open_webui/static", "subPath": "assets"},
            container["volumeMounts"])

    def test_shared_services_and_secret_references(self):
        config = next(d["data"] for d in self.web if d["kind"] == "ConfigMap" and "VECTOR_DB" in d["data"])
        self.assertEqual(config["VECTOR_DB"], "qdrant")
        self.assertEqual(config["QDRANT_PREFER_GRPC"], "false")
        self.assertEqual(config["ENABLE_PERSISTENT_CONFIG"], "true")
        self.assertEqual(config["ENABLE_OAUTH_PERSISTENT_CONFIG"], "true")
        self.assertEqual(config["RESET_CONFIG_ON_START"], "false")
        self.assertEqual(config["WEBUI_SESSION_COOKIE_SECURE"], "true")
        self.assertEqual(config["WEBUI_AUTH_COOKIE_SECURE"], "true")
        self.assertEqual(config["ENABLE_DB_MIGRATIONS"], "false")
        self.assertNotIn("WEBUI_AUTH", config)
        self.assertEqual(config["PGSSLCERT"], "/data-ca/client.crt")
        self.assertEqual(config["PGSSLKEY"], "/data-ca/client.key")
        self.assertEqual(config["WEBSOCKET_MANAGER"], "redis")
        self.assertNotIn("REDIS_SENTINEL_HOSTS", config)
        self.assertNotIn("WEBSOCKET_SENTINEL_HOSTS", config)
        secret = object_named(self.web, "ExternalSecret", "openwebui")["spec"]["target"]["template"]["data"]
        self.assertIn("pg-ai-rw.databases.svc.cluster.local:5432/openwebui", secret["DATABASE_URL"])
        self.assertIn("sslmode=verify-full", secret["DATABASE_URL"])
        self.assertEqual(secret["REDIS_URL"], "redis://openwebui:{{ .valkey | urlquery }}@valkey-apps-primary.databases.svc.cluster.local:6379/0")
        self.assertEqual(secret["WEBSOCKET_REDIS_URL"], "redis://openwebui:{{ .valkey | urlquery }}@valkey-apps-primary.databases.svc.cluster.local:6379/1")
        self.assertNotIn("RAG_OPENAI_API_KEY", secret)
        self.assertNotIn("RAG_EXTERNAL_RERANKER_API_KEY", secret)
        self.assertEqual(config["BYPASS_EMBEDDING_AND_RETRIEVAL"], "true")
        self.assertEqual(config["BYPASS_WEB_SEARCH_EMBEDDING_AND_RETRIEVAL"], "true")
        self.assertEqual(config["ENABLE_RAG_HYBRID_SEARCH"], "false")
        self.assertEqual(config["RAG_EMBEDDING_MODEL"], "")
        self.assertEqual(config["RAG_OPENAI_API_BASE_URL"], "")
        self.assertEqual(config["RAG_EXTERNAL_RERANKER_URL"], "")
        data_ca = object_named(self.web, "ExternalSecret", "openwebui-data-ca")
        data_ca_keys = {entry["secretKey"] for entry in data_ca["spec"]["data"]}
        self.assertNotIn("client.crt", data_ca_keys)
        self.assertNotIn("client.key", data_ca_keys)

    def test_serial_migration_minimal_secrets_and_bounded_wait(self):
        job = object_named(self.web, "Job", "openwebui-db-migrate")
        annotations = job["metadata"]["annotations"]
        self.assertEqual(annotations["argocd.argoproj.io/hook"], "Sync")
        self.assertEqual(annotations["argocd.argoproj.io/sync-wave"], "0")
        container = job["spec"]["template"]["spec"]["containers"][0]
        self.assertNotIn("envFrom", container)
        secret_refs = [e["valueFrom"]["secretKeyRef"]["key"] for e in container["env"] if "secretKeyRef" in e.get("valueFrom", {})]
        self.assertEqual(secret_refs, ["DATABASE_URL"])
        env = {entry["name"]: entry.get("value") for entry in container["env"]}
        self.assertEqual(env["WEBUI_AUTH"], "false")
        self.assertEqual(env["ENABLE_DB_MIGRATIONS"], "false")
        self.assertNotIn("WEBUI_SECRET_KEY", env)
        compile(container["args"][0], "migration-job", "exec")
        self.assertIn("time.monotonic() + 900", container["args"][0])
        self.assertNotIn("UPDATE config", container["args"][0])

    def test_pair_placement_and_shared_model_storage(self):
        deployments = [d for d in self.inference if d["kind"] == "Deployment"]
        self.assertEqual({d["metadata"]["name"] for d in deployments},
                         {f"tensorfold-deepseek41-rank-{rank}" for rank in (0, 1)})
        for rank in (0, 1):
            deploy = object_named(self.inference, "Deployment", f"tensorfold-deepseek41-rank-{rank}")
            pod = deploy["spec"]["template"]["spec"]
            self.assertEqual(deploy["spec"]["replicas"], 1)
            self.assertEqual(deploy["spec"]["strategy"]["type"], "Recreate")
            self.assertEqual(pod["nodeSelector"]["kubernetes.io/hostname"], f"spark-{rank + 1}")
            self.assertTrue(pod["hostNetwork"])
            self.assertFalse(pod["enableServiceLinks"])
            self.assertFalse(pod["automountServiceAccountToken"])
            container = pod["containers"][0]
            self.assertEqual(container["resources"]["limits"]["nvidia.com/gpu"], "1")
            self.assertIn("@sha256:", container["image"])
            volumes = {volume["name"]: volume for volume in pod["volumes"]}
            self.assertEqual(volumes["data"]["hostPath"], {
                "path": "/var/lib/ai/models", "type": "Directory"})
            self.assertEqual(volumes["auth"]["secret"]["secretName"], "ai-inference")
            self.assertTrue(next(m for m in container["volumeMounts"] if m["name"] == "data")["readOnly"])
        service = object_named(self.inference, "Service", "tensorfold-deepseek41")
        self.assertEqual(service["spec"]["selector"]["rank"], "0")
        self.assertFalse(any(d["kind"] == "PersistentVolumeClaim" for d in self.inference))

    def test_gateway_route_and_identity(self):
        web_config = (AI / "openwebui/config.env").read_text()
        self.assertIn("OAUTH_ADMIN_ROLES=platform-admins\n", web_config)
        self.assertIn("OAUTH_ALLOWED_ROLES=app-openwebui,platform-admins\n", web_config)
        app = object_named(self.apps, "Application", "llama-backend")
        self.assertEqual(app["spec"]["source"]["path"], "cluster/apps/ai/llm-gateway")
        deployment = object_named(self.gateway, "Deployment", "llm-gateway")
        gateway_resources = deployment["spec"]["template"]["spec"]["containers"][0]["resources"]
        self.assertEqual(gateway_resources["requests"]["memory"], "2Gi")
        self.assertEqual(gateway_resources["limits"]["memory"], "6Gi")
        self.assertEqual(deployment["spec"]["selector"]["matchLabels"]["app.kubernetes.io/name"], "llama-backend")
        config = next(d["data"]["config.yaml"] for d in self.gateway
                      if d["kind"] == "ConfigMap" and "config.yaml" in d["data"])
        routing = yaml.safe_load(config)
        routes = routing["model_list"]
        self.assertEqual(routing["router_settings"]["model_group_alias"]["DeepSeek-V4.1-Flash-1017"],
                         {"model": "DeepSeek-V4.1-Flash-1214", "hidden": True})
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0]["model_name"], "DeepSeek-V4.1-Flash-1214")
        self.assertEqual(routes[0]["litellm_params"]["api_base"],
                         "http://tensorfold-deepseek41.ai.svc.cluster.local:8888/v1")

    def test_openwebui_backup_is_explicitly_dormant(self):
        directory = "cluster/platform/base/backup/volsync/replicationsources"
        active = render(directory)
        self.assertFalse(any(d["kind"] == "ReplicationSource" and d["metadata"]["name"] == "openwebui-data-backup" for d in active))
        disabled = yaml.safe_load((ROOT / directory / "disabled/openwebui.yaml").read_text())
        self.assertTrue(disabled["spec"]["paused"])
        self.assertEqual(disabled["spec"]["restic"]["cacheAccessModes"], ["ReadWriteOnce"])

    def test_references_resolve_and_inference_ownership_is_preserved(self):
        application = object_named(self.apps, "Application", "vllm")
        self.assertEqual(application["spec"]["source"]["path"], "cluster/apps/ai/tensorfold")
        self.assertTrue(application["spec"]["syncPolicy"]["automated"]["prune"])
        self.assertEqual(object_named(self.inference, "ExternalSecret", "ai-inference")["spec"]["target"]["name"], "ai-inference")
        for docs in (self.web, self.inference, self.gateway):
            configs = {d["metadata"]["name"] for d in docs if d["kind"] == "ConfigMap"}
            for workload in (d for d in docs if d["kind"] in ("Deployment", "Job")):
                pod = workload["spec"]["template"]["spec"]
                for volume in pod.get("volumes", []):
                    if "configMap" in volume:
                        self.assertIn(volume["configMap"]["name"], configs)
                for container in pod["containers"]:
                    for ref in container.get("envFrom", []):
                        if "configMapRef" in ref:
                            self.assertIn(ref["configMapRef"]["name"], configs)


class QdrantBootstrapContracts(unittest.TestCase):
    def test_existing_collections_only_repair_indexes(self):
        response = {"result": {"config": {"params": {"vectors": {"size": 1024, "distance": "Cosine"}}}}}
        with patch.object(qdrant_bootstrap, "request", return_value=response) as request:
            qdrant_bootstrap.initialize()
            self.assertEqual(request.call_count, 20)
            writes = [call.args for call in request.call_args_list if call.args[0] == "PUT"]
            self.assertEqual(len(writes), 15)
            self.assertTrue(all(args[1].startswith("/collections/openwebui-qwen3-1024-v1_") for args in writes))
            self.assertTrue(all(args[1].endswith("/index?wait=true") for args in writes))
            self.assertTrue(writes[0][2]["field_schema"]["is_tenant"])

    def test_incompatible_collection_fails_without_mutation(self):
        response = {"result": {"config": {"params": {"vectors": {"size": 384, "distance": "Cosine"}}}}}
        with patch.object(qdrant_bootstrap, "request", return_value=response) as request:
            with self.assertRaises(RuntimeError):
                qdrant_bootstrap.initialize()
            self.assertEqual(request.call_count, 1)
            self.assertEqual(request.call_args.args[0], "GET")


if __name__ == "__main__":
    unittest.main()
