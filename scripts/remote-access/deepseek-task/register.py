"""Register the local stdio transport using Codex's preserving config merge."""
import json
import sys

from openai_codex import CodexConfig
from openai_codex.client import CodexClient
from openai_codex.generated.v2_all import ConfigWriteResponse


if __name__ == "__main__":
    with CodexClient(CodexConfig(codex_bin=sys.argv[1])) as client:
        client.initialize()
        client.request("config/value/write", {
            "keyPath": "mcp_servers.homelab-deepseek",
            "value": json.load(sys.stdin), "mergeStrategy": "upsert",
        }, response_model=ConfigWriteResponse)
