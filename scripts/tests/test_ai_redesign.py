"""Offline manifest/launcher contracts. Requires kubectl and requirements-ai.txt.

Run: python -m unittest discover -s scripts/tests -p test_ai_redesign.py -v
No Kubernetes writes, model downloads, GPU allocations, or credentials required.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
AI = ROOT / "cluster/apps/ai"
sys.path.insert(0, str(AI / "vllm"))
spec = importlib.util.spec_from_file_location("launcher", AI / "vllm/launch.py")
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)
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
        cls.inference = render("cluster/apps/ai/vllm")
        cls.gateway = render("cluster/apps/ai/llm-gateway")
        cls.apps = render("cluster/platform/gitops/argocd/apps")

    def test_webui_ha_storage_and_scheduling(self):
        deployment = object_named(self.web, "Deployment", "openwebui")
        pod = deployment["spec"]["template"]["spec"]
        self.assertEqual(deployment["spec"]["replicas"], 3)
        self.assertEqual(deployment["spec"]["strategy"]["rollingUpdate"]["maxSurge"], 0)
        self.assertEqual(pod["nodeSelector"]["homelab.rcrumana.xyz/node-plane"], "control")
        self.assertIn("requiredDuringSchedulingIgnoredDuringExecution", pod["affinity"]["podAntiAffinity"])
        self.assertEqual(object_named(self.web, "PodDisruptionBudget", "openwebui")["spec"]["minAvailable"], 2)
        pvc = object_named(self.web, "PersistentVolumeClaim", "openwebui-data-replicated")
        self.assertEqual(pvc["spec"]["accessModes"], ["ReadWriteMany"])
        self.assertEqual(pvc["spec"]["storageClassName"], "cephfs-replicated")
        container = pod["containers"][0]
        self.assertEqual(container["readinessProbe"]["httpGet"]["path"], "/ready")
        self.assertEqual(container["livenessProbe"]["httpGet"]["path"], "/health")
        env = {e["name"]: e.get("value") for e in container["env"]}
        self.assertIn("\nQuery: ", env["RAG_EMBEDDING_QUERY_PREFIX"])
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
        self.assertEqual(config["ENABLE_PERSISTENT_CONFIG"], "false")
        self.assertEqual(config["WEBUI_SESSION_COOKIE_SECURE"], "true")
        self.assertEqual(config["WEBUI_AUTH_COOKIE_SECURE"], "true")
        self.assertEqual(config["ENABLE_DB_MIGRATIONS"], "false")
        self.assertNotIn("WEBUI_AUTH", config)
        self.assertEqual(config["PGSSLCERT"], "/data-ca/client.crt")
        self.assertEqual(config["PGSSLKEY"], "/data-ca/client.key")
        self.assertEqual(config["WEBSOCKET_MANAGER"], "redis")
        self.assertEqual(len(config["REDIS_SENTINEL_HOSTS"].split(",")), 3)
        self.assertEqual(config["REDIS_SENTINEL_HOSTS"], config["WEBSOCKET_SENTINEL_HOSTS"])
        secret = object_named(self.web, "ExternalSecret", "openwebui")["spec"]["target"]["template"]["data"]
        self.assertIn("pg-ai-rw.databases.svc.cluster.local:5432/openwebui", secret["DATABASE_URL"])
        self.assertIn("sslmode=verify-full", secret["DATABASE_URL"])
        self.assertIn("@ai:6379/0", secret["REDIS_URL"])
        self.assertIn("@ai:6379/1", secret["WEBSOCKET_REDIS_URL"])
        self.assertEqual(secret["RAG_OPENAI_API_KEY"], secret["RAG_EXTERNAL_RERANKER_API_KEY"])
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
        secret_refs = [e["valueFrom"]["secretKeyRef"]["key"] for e in container["env"] if "valueFrom" in e]
        self.assertEqual(secret_refs, ["DATABASE_URL"])
        env = {entry["name"]: entry.get("value") for entry in container["env"]}
        self.assertEqual(env["WEBUI_AUTH"], "false")
        self.assertEqual(env["ENABLE_DB_MIGRATIONS"], "false")
        self.assertNotIn("WEBUI_SECRET_KEY", env)
        compile(container["args"][0], "migration-job", "exec")
        self.assertIn("time.monotonic() + 900", container["args"][0])

    def test_rank_placement_and_gpu_budget(self):
        generations = []
        for rank in (0, 1):
            deploy = object_named(self.inference, "Deployment", f"vllm-glm-rank-{rank}")
            pod = deploy["spec"]["template"]["spec"]
            self.assertEqual(deploy["spec"]["strategy"]["type"], "Recreate")
            self.assertEqual(pod["nodeSelector"]["kubernetes.io/hostname"], f"spark-{rank + 1}")
            self.assertTrue(pod["hostNetwork"])
            self.assertNotIn("hostPID", pod)
            self.assertNotIn("hostIPC", pod)
            self.assertFalse(pod["enableServiceLinks"])
            self.assertEqual(pod["containers"][0]["command"], ["python3", "-S", "/launcher/launch.py"])
            if rank == 1:
                for probe in ("startupProbe", "readinessProbe", "livenessProbe"):
                    self.assertEqual(pod["containers"][0][probe]["exec"]["command"][:3], ["python3", "-S", "-c"])
            env = {e["name"]: e["value"] for e in pod["containers"][0]["env"]}
            generations.append(env["PAIR_GENERATION"])
            self.assertEqual(env["WAIT_FOR_RAG"], "false")
            self.assertEqual(env["VLLM_HOST_IP"], f"192.168.100.{10 + rank}")
            self.assertEqual(env["NCCL_NET"], "IB")
            self.assertEqual(env["NCCL_IB_DISABLE"], "0")
            self.assertEqual(env["MODEL_REVISION"], "25a44fdbf16862a46b7cc9921142c6c81350af2f")
            self.assertEqual(env["DRAFT_MODEL_REVISION"], "dc77ff1c99eeb2df044ee3d4f0094eb033fee410")
            self.assertEqual(pod["containers"][0]["resources"]["limits"]["nvidia.com/gpu"], "1")
            volumes = {volume["name"]: volume for volume in pod["volumes"]}
            self.assertEqual(volumes["model"]["hostPath"], {
                "path": "/var/lib/ai/models/GLM-5.3-Flash-EXL3", "type": "Directory"})
            self.assertEqual(volumes["draft"]["hostPath"], {
                "path": "/var/lib/ai/models/GLM-5.3-Flash-DFlash2", "type": "Directory"})
            self.assertIn("exl3-1caea9a", pod["containers"][0]["image"])
            self.assertIn("@sha256:", pod["containers"][0]["image"])
        self.assertEqual(generations[0], generations[1])
        service = object_named(self.inference, "Service", "vllm-glm")
        self.assertEqual(service["spec"]["selector"]["rank"], "0")
        for name, node in (("embedding", "spark-1"), ("reranker", "spark-2")):
            pod = object_named(self.inference, "Deployment", f"qwen3-{name}")["spec"]["template"]["spec"]
            self.assertEqual(pod["nodeSelector"]["kubernetes.io/hostname"], node)
            self.assertNotIn("hostNetwork", pod)
            self.assertIn("@sha256:", pod["containers"][0]["image"])

    def test_gitops_retirement_and_gateway_identity(self):
        self.assertFalse(any(d["kind"] == "Application" and d["metadata"]["name"] == "librechat" for d in self.apps))
        self.assertFalse((AI / "retired/kustomization.yaml").exists())
        blueprint_config = yaml.safe_load((ROOT / "cluster/apps/identity/authentik/blueprints-configmap.yaml").read_text())
        blueprint_text = "\n".join(blueprint_config["data"].values())
        self.assertNotIn("app-librechat", blueprint_text)
        self.assertIn('"app-openwebui",', blueprint_text)
        foundation = yaml.load(blueprint_config["data"]["00-rcrumana-foundation.yaml"], Loader=yaml.BaseLoader)
        group = next(e for e in foundation["entries"] if e["model"] == "authentik_core.group" and e["identifiers"].get("name") == "app-openwebui")
        self.assertEqual(group["attrs"]["is_superuser"], "false")
        self.assertNotIn("users", group["attrs"])
        identity = yaml.load(blueprint_config["data"]["10-rcrumana-identity.yaml"], Loader=yaml.BaseLoader)
        immich = next(e for e in identity["entries"] if e["model"] == "authentik_core.application" and e["identifiers"].get("slug") == "immich")
        self.assertEqual(immich["attrs"]["meta_launch_url"], "https://immich.rcrumana.xyz")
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
        config = next(d["data"]["config.yaml"] for d in self.gateway if d["kind"] == "ConfigMap")
        routes = yaml.safe_load(config)["model_list"]
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0]["model_name"], "GLM-5.3-Flash")
        self.assertNotIn("llama-swap", config)

    def test_openwebui_backup_is_explicitly_dormant(self):
        directory = "cluster/platform/base/backup/volsync/replicationsources"
        active = render(directory)
        self.assertFalse(any(d["kind"] == "ReplicationSource" and d["metadata"]["name"] == "openwebui-data-backup" for d in active))
        disabled = yaml.safe_load((ROOT / directory / "disabled/openwebui.yaml").read_text())
        self.assertTrue(disabled["spec"]["paused"])
        self.assertEqual(disabled["spec"]["restic"]["cacheAccessModes"], ["ReadWriteOnce"])

    def test_references_resolve_and_staged_apps_are_registered(self):
        names = {d["metadata"]["name"] for d in self.apps}
        self.assertIn("valkey-ai", names)
        self.assertIn("openwebui", names)
        self.assertIn("vllm", names)
        # Inference is qualified separately from the public-chat cutover.
        for name, source_path in (("vllm", "cluster/apps/ai/vllm"),):
            application = yaml.safe_load(
                (ROOT / f"cluster/platform/gitops/argocd/apps/{name}-app.yaml").read_text())
            self.assertEqual(application["kind"], "Application")
            self.assertEqual(application["metadata"]["name"], name)
            self.assertEqual(application["spec"]["source"]["path"], source_path)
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


class LauncherContracts(unittest.TestCase):
    def test_optional_rag_does_not_block_primary_chat(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(launcher, "urlopen") as fetch:
            launcher.wait_for_rag()
            fetch.assert_not_called()

    def test_revision_mismatch_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".ready").write_text("wrong\n")
            (root / "config.json").write_text("{}")
            with self.assertRaises(RuntimeError):
                launcher.verify_model(root, "expected")
            (root / ".ready").write_text("expected\n")
            launcher.verify_model(root, "expected")

    def test_gid_selects_matching_ipv4_rocev2_only(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            port = root / "rocep1s0f1/ports/1"
            (port / "gids").mkdir(parents=True)
            (port / "gid_attrs/types").mkdir(parents=True)
            for index, kind, address in ((0, "IB/RoCE v1", "::ffff:c0a8:640a"), (1, "RoCE v2", "::ffff:c0a8:640b"), (2, "RoCE v2", "::ffff:c0a8:640a")):
                (port / "gids" / str(index)).write_text(address)
                (port / "gid_attrs/types" / str(index)).write_text(kind)
            self.assertEqual(launcher.resolve_gid("rocep1s0f1", "192.168.100.10", root), "2")
            with self.assertRaises(RuntimeError):
                launcher.resolve_gid("rocep1s0f1", "192.168.1.19", root)

    def capture_launch(self, role, rank="0"):
        env = dict(SERVING_ROLE=role, NODE_RANK=rank, MODEL_PATH="/model", MODEL_REVISION="pin", DRAFT_MODEL_PATH="/draft", DRAFT_MODEL_REVISION="draft-pin", VLLM_HOST_IP="192.168.100.10", API_BIND_IP="192.168.1.19", NCCL_IB_HCA="rocep1s0f1", SERVED_MODEL_NAME="Qwen3-Reranker-0.6B")
        with patch.dict(os.environ, env, clear=True), patch.object(launcher, "verify_model"), patch.object(launcher, "resolve_gid", return_value="3"), patch.object(launcher.resource, "setrlimit"), patch.object(launcher.os, "execvp") as execute:
            with patch.object(launcher, "wait_for_rag"), patch.object(launcher, "synchronize"), patch.dict(os.environ, {"PAIR_GENERATION": "test-generation"}):
                launcher.main()
            return execute.call_args.args[1]

    def test_dual_rail_requires_consistent_gid_and_exact_hca_names(self):
        env = dict(NCCL_IB_HCA="rocep1s0f1", VLLM_HOST_IP="192.168.100.10", FABRIC_SECONDARY_HCA="roceP2p1s0f1", FABRIC_SECONDARY_IP="192.168.101.10")
        with patch.dict(os.environ, env, clear=True), patch.object(launcher, "resolve_gid", return_value="3"):
            launcher.configure_fabric()
            self.assertEqual(os.environ["NCCL_IB_HCA"], "=rocep1s0f1,roceP2p1s0f1")
            self.assertEqual(os.environ["NCCL_IB_GID_INDEX"], "3")
        with patch.dict(os.environ, env, clear=True), patch.object(launcher, "resolve_gid", side_effect=["3", "5"]):
            with self.assertRaises(RuntimeError):
                launcher.configure_fabric()

    def test_glm_exl3_tp2_dflash_and_memory_contract(self):
        args = self.capture_launch("glm")
        self.assertEqual(args[args.index("--tensor-parallel-size") + 1], "2")
        self.assertEqual(args[args.index("--gpu-memory-utilization") + 1], "0.82")
        self.assertEqual(args[args.index("--max-model-len") + 1], "131072")
        self.assertEqual(args[args.index("--max-num-seqs") + 1], "4")
        self.assertEqual(args[args.index("--max-num-batched-tokens") + 1], "7168")
        self.assertEqual(args[args.index("--kv-cache-dtype") + 1], "fp8")
        self.assertNotIn("--kv-cache-memory-bytes", args)
        speculative = json.loads(args[args.index("--speculative-config") + 1])
        self.assertEqual(speculative["method"], "dflash")
        self.assertEqual(speculative["model"], "/draft")
        self.assertEqual(speculative["num_speculative_tokens"], 7)
        self.assertEqual(speculative["draft_tensor_parallel_size"], 2)
        self.assertIn("--enable-prefix-caching", args)
        self.assertNotIn("--enforce-eager", args)
        self.assertNotIn("--moe-backend", args)
        self.assertIn("--skip-mm-profiling", args)
        self.assertEqual(json.loads(args[args.index("--limit-mm-per-prompt") + 1]),
                         {"image": 2, "video": 0})
        self.assertEqual(args[args.index("--chat-template") + 1],
                         "/opt/glm53/chat_template.jinja")
        self.assertNotIn("--headless", args)
        self.assertIn("--headless", self.capture_launch("glm", "1"))

    def test_reranker_classification_adapter_and_template(self):
        args = self.capture_launch("reranker")
        overrides = json.loads(args[args.index("--hf-overrides") + 1])
        self.assertTrue(overrides["is_original_qwen3_reranker"])
        self.assertEqual(overrides["classifier_from_token"], ["no", "yes"])
        self.assertIn("/launcher/qwen3_reranker.jinja", args)
        self.assertNotIn("--hf-overrides", self.capture_launch("embedding"))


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
