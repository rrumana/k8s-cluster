"""Provision only OpenWebUI's five shared collections before HA writers start.

Matches the pinned v0.11.3 qdrant_multitenancy adapter. Never delete or resize
an existing collection: mismatched embedding dimensions require reindexing.
"""
import json
import os
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

PREFIX = "openwebui-qwen3-1024-v1"
KINDS = ("memories", "knowledge", "files", "web-search", "hash-based")


def request(method, path, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = Request(
        "https://qdrant.databases.svc.cluster.local:6333" + path,
        method=method, data=data,
        headers={"api-key": os.environ["QDRANT_API_KEY"], "Content-Type": "application/json"},
    )
    context = ssl.create_default_context(cafile="/data-ca/qdrant.crt")
    with urlopen(req, context=context, timeout=30) as response:
        return json.load(response)


def initialize():
    for kind in KINDS:
        path = f"/collections/{PREFIX}_{kind}"
        try:
            existing = request("GET", path)
        except HTTPError as exc:
            if exc.code != 404:
                raise
            request("PUT", path, {
                "vectors": {"size": 1024, "distance": "Cosine", "on_disk": True},
                "hnsw_config": {"m": 0, "payload_m": 16},
                "replication_factor": 2, "write_consistency_factor": 1,
            })
            existing = request("GET", path)
        vectors = existing["result"]["config"]["params"]["vectors"]
        if vectors.get("size") != 1024 or vectors.get("distance") != "Cosine":
            raise RuntimeError(f"Embedding schema mismatch: {PREFIX}_{kind}; reindex explicitly")
        # Idempotently repair a prior partial initialization, including indexes
        # required by the shared cluster's strict-mode filtering policy.
        for field in ("tenant_id", "metadata.hash", "metadata.file_id"):
            schema = {"type": "keyword", "on_disk": True}
            if field == "tenant_id":
                schema["is_tenant"] = True
            request("PUT", path + "/index?wait=true", {"field_name": field, "field_schema": schema})


def main():
    deadline = time.monotonic() + 900
    while True:
        try:
            initialize()
            print("OpenWebUI Qdrant collections and tenant indexes are ready")
            return
        except (URLError, TimeoutError, OSError):
            if time.monotonic() >= deadline:
                raise RuntimeError("Qdrant did not become ready; inspect its service and credentials") from None
            time.sleep(10)


if __name__ == "__main__":
    main()
