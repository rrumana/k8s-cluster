#!/usr/bin/env python3
"""Install or update the DeepSeek MCP bridge for the current user's Codex CLI."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import venv


# Keep the same base instructions as the unknown-model fallback in Codex
# 0.174.0. A custom catalog requires its own copy of those instructions.
PROMPT_URL = ("https://raw.githubusercontent.com/openai/codex/"
              "2d42293d1d32079068f1e4ed8aa70fdbf146ec01/codex-rs/models-manager/prompt.md")
PROMPT_SHA256 = "ac8ae107a0d72fe3476b430afb161ea4e67da2e446d778aefc44828160559807"


def install_bytes(data, target):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
        temp.write(data)
    os.replace(temp.name, target)


def model_catalog(profile):
    with urllib.request.urlopen(PROMPT_URL, timeout=20) as response:
        prompt = response.read()
    if hashlib.sha256(prompt).hexdigest() != PROMPT_SHA256:
        raise ValueError("Codex base instructions failed checksum verification")
    model = {
        "slug": profile["model"], "display_name": profile["model"],
        "context_window": profile["model_context_window"],
        "max_context_window": profile["model_context_window"],
        "effective_context_window_percent": 95,
        "auto_compact_token_limit": profile["model_auto_compact_token_limit"],
        "base_instructions": prompt.decode(),
        "shell_type": "unified_exec", "visibility": "none", "priority": 99,
        "supported_in_api": True, "supported_reasoning_levels": [],
        "supports_reasoning_summary_parameter": True, "default_reasoning_summary": "auto",
        "support_verbosity": False, "web_search_tool_type": "text",
        "truncation_policy": {"mode": "bytes", "limit": 10000},
        "experimental_supported_tools": [], "input_modalities": ["text", "image"],
    }
    return (json.dumps({"models": [model]}, indent=2) + "\n").encode()


def install_profile(codex_dir):
    import tomllib

    profile = codex_dir / "homelab.config.toml"
    template = (Path(__file__).resolve().parent.parent / profile.name).read_text()
    defaults = tomllib.loads(template)
    catalog = codex_dir / defaults["model_catalog_json"]
    # The MCP passes profile values as thread overrides, whose relative paths
    # would otherwise resolve against the worker's checkout.
    rendered = template.replace(json.dumps(catalog.name), json.dumps(str(catalog), ensure_ascii=False))
    installed = tomllib.loads(rendered)
    if profile.exists():
        current = profile.read_text()
        settings = tomllib.loads(current)
        projects = settings.pop("projects", {})
        if settings == installed and catalog.exists():
            return
        # Only migrate the previous stock profile. Preserve local trust
        # sections and any custom provider, budget or catalog settings.
        previous = dict(defaults, model_context_window=1048576)
        del previous["model_catalog_json"], previous["model_auto_compact_token_limit"]
        if settings not in (previous, defaults, installed):
            print(f"Preserved customized profile {profile}. Check its model catalog and context limits.")
            return
        if projects:
            _, marker, tail = current.partition("\n[projects.")
            if not marker or tomllib.loads(marker + tail) != {"projects": projects}:
                print(f"Preserved customized profile {profile}. Check its project settings.")
                return
            rendered += marker + tail
    if catalog.exists():
        raise FileExistsError(f"Refusing to overwrite an existing catalog at {catalog}")
    install_bytes(model_catalog(defaults), catalog)
    install_bytes(rendered.encode(), profile)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-parallel", type=int, metavar="N", help="default 4 on first install; retained on update")
    args = parser.parse_args()
    codex = shutil.which("codex")
    if sys.version_info < (3, 11) or not codex:
        parser.error("Install Python 3.11+ and Codex CLI first")
    import tomllib

    if args.max_parallel is not None and args.max_parallel < 1:
        parser.error("--max-parallel must be positive")

    source = Path(__file__).resolve().parent
    prefix = Path.home() / ".local/share/rcrumana/deepseek-task"
    python = prefix / "venv/bin/python"
    script = prefix / "server.py"
    name = "homelab-deepseek"
    # Keep unrelated registrations intact if the chosen name is already in use.
    registrations = json.loads(subprocess.check_output([codex, "mcp", "list", "--json"]))
    existing = next((s["transport"] for s in registrations if s["name"] == name), None)
    if existing and (existing.get("command") != str(python) or existing.get("args", [])[:1] != [str(script)]):
        parser.error(f"A different {name} server is already registered")

    prefix.mkdir(parents=True, exist_ok=True)
    if not python.exists():
        venv.EnvBuilder(with_pip=True).create(prefix / "venv")
    subprocess.run([str(python), "-m", "pip", "install", "--disable-pip-version-check",
                    "-r", str(source / "requirements.txt")], check=True)
    settings = prefix / "settings.toml"
    limit = args.max_parallel
    if limit is None:
        limit = tomllib.loads(settings.read_text())["max_parallel"] if settings.exists() else 4
    if type(limit) is not int or limit < 1:
        parser.error("Set a positive worker limit with --max-parallel N")
    codex_dir = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).resolve()
    content = f"max_parallel = {limit}\ncodex = {json.dumps(codex, ensure_ascii=False)}\n"
    install_bytes(content.encode(), settings)
    install_bytes((source / "server.py").read_bytes(), script)
    codex_dir.mkdir(parents=True, exist_ok=True)
    install_profile(codex_dir)
    transport = {"command": str(python), "args": [str(script), str(codex_dir)]}
    if sys.platform.startswith("linux"):
        # Forward the live desktop session addresses so a worker can unlock the
        # same Secret Service keyring as the signed-in interactive Codex client.
        passthrough = list((existing or {}).get("env_vars") or [])
        names = {v if isinstance(v, str) else v["name"] for v in passthrough}
        for key in ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"):
            if key not in names:
                passthrough.append(key)
        transport["env_vars"] = passthrough
    if not existing or any(existing.get(k) != v for k, v in transport.items()):
        subprocess.run([str(python), str(source / "register.py"), codex],
                       input=json.dumps(transport), text=True, check=True)
    print(f"Installed {name} with {limit} active workers per MCP server.")
    print("Open a new plain codex session in your checkout and ask it to use deepseek_task.")


if __name__ == "__main__":
    main()
