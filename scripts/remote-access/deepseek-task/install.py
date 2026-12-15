#!/usr/bin/env python3
"""Install or update the DeepSeek MCP bridge for the current user's Codex CLI."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import venv


def install_bytes(data, target):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
        temp.write(data)
    os.replace(temp.name, target)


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
    profile = codex_dir / "homelab.config.toml"
    if not profile.exists():
        install_bytes((source.parent / profile.name).read_bytes(), profile)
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
