#!/usr/bin/env python3
"""Seed the two bridge identities in Vault and reconcile the listed Gitea hooks."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import uuid

ROOT = Path(__file__).resolve().parents[1]
REPOS = json.loads((ROOT / "cluster/apps/productivity/huly/gitea/repositories.json").read_text())
URL = "http://huly-gitea.productivity.svc.cluster.local:8080/gitea"
HOOK = "Huly pull request links"
BOT = "huly-pr-links"
BOT_ID = str(uuid.uuid5(uuid.NAMESPACE_DNS, "huly-gitea.productivity.rcrumana.xyz"))
GITEA = ["kubectl", "-n", "development", "exec", "deploy/gitea", "-c", "gitea", "--",
         "gitea", "--config", "/data/gitea/conf/app.ini", "admin", "user"]


def run(args, stdin=None):
    # Some CLI commands produce secrets on success or include them in errors.
    proc = subprocess.run(args, input=stdin, text=True, capture_output=True)
    if proc.returncode:
        raise RuntimeError(f"{args[0]} operation failed (exit {proc.returncode})")
    return proc.stdout.strip()


def sql(cluster, database, statement):
    primary = run(["kubectl", "-n", "databases", "get", "cluster", cluster,
                   "-o", "jsonpath={.status.currentPrimary}"])
    return run(["kubectl", "-n", "databases", "exec", "-i", primary, "-c", "postgres",
                "--", "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-d", database], statement)


def huly_account():
    # Passwordless machine account with only a native social ID and one USER membership.
    # Do not adopt an existing person's identity or silently reduce/elevate an assigned role.
    result = sql("pg-productivity", "huly", f"""
BEGIN;
SET LOCAL ROLE huly;
SELECT pg_advisory_xact_lock(hashtext('huly-gitea-bootstrap'));
DO $bot$
DECLARE bot CONSTANT uuid := '{BOT_ID}'; ws uuid;
BEGIN
  SELECT uuid INTO STRICT ws FROM global_account.workspace WHERE url='homelab';
  INSERT INTO global_account.person(uuid,first_name,last_name) VALUES(bot,'Gitea','PR Links')
    ON CONFLICT(uuid) DO NOTHING;
  IF NOT EXISTS (SELECT FROM global_account.person WHERE uuid=bot AND first_name='Gitea' AND last_name='PR Links')
    OR EXISTS (SELECT FROM global_account.social_id WHERE person_uuid=bot AND (type<>'huly' OR value<>bot::text))
    THEN RAISE EXCEPTION 'Existing identity differs from the bridge bot'; END IF;
  INSERT INTO global_account.account(uuid,max_workspaces) VALUES(bot,0) ON CONFLICT(uuid) DO NOTHING;
  INSERT INTO global_account.social_id(type,value,person_uuid,verified_on)
    VALUES('huly',bot::text,bot,(extract(epoch from now())*1000)::bigint) ON CONFLICT(type,value) DO NOTHING;
  IF NOT EXISTS (SELECT FROM global_account.social_id WHERE type='huly' AND value=bot::text AND person_uuid=bot)
    THEN RAISE EXCEPTION 'Unexpected social ID owner'; END IF;
  INSERT INTO global_account.workspace_members(workspace_uuid,account_uuid,role)
    VALUES(ws,bot,'USER') ON CONFLICT DO NOTHING;
  IF EXISTS (SELECT FROM global_account.workspace_members WHERE account_uuid=bot AND (workspace_uuid<>ws OR role<>'USER'))
    THEN RAISE EXCEPTION 'Unexpected workspace role'; END IF;
END $bot$;
SELECT uuid FROM global_account.workspace WHERE url='homelab';
COMMIT;
""")
    workspace = str(uuid.UUID(result.strip()))
    # Equivalent to Huly's generate-token command. Only the workspace member
    # token leaves the account pod. The platform signing key stays there.
    mint = """const c=require('node:crypto');
const enc=v=>Buffer.from(JSON.stringify(v)).toString('base64url');
const data=enc({typ:'JWT',alg:'HS256'})+'.'+enc({account:process.argv[1],workspace:process.argv[2]});
process.stdout.write(data+'.'+c.createHmac('sha256',process.env.SERVER_SECRET).update(data).digest('base64url'));"""
    token = run(["kubectl", "-n", "productivity", "exec", "deploy/huly-account", "-c", "account",
                 "--", "node", "-e", mint, BOT_ID, workspace])
    return workspace, token


def seed():
    vault_token = json.loads((Path.home() / "vault-init.json").read_text())["root_token"]
    prefix = ["kubectl", "-n", "security", "exec", "-i", "vault-app-replicated-0", "--", "sh", "-ec"]
    shell = "IFS= read -r VAULT_TOKEN\nexport VAULT_TOKEN\n"
    path = "apps/productivity/huly-gitea"
    proc = subprocess.run(prefix+[shell+f"vault kv get -format=json -mount=kv {path}"],
                          input=vault_token+"\n", text=True, capture_output=True)
    if proc.returncode:
        if "No value found" not in proc.stderr:
            raise RuntimeError("Could not read bridge Vault path")
        old, version = {}, 0
    else:
        entry = json.loads(proc.stdout)["data"]
        old, version = entry["data"], entry["metadata"]["version"]
    data = dict(old)
    workspace, huly_token = huly_account()
    data.update({"workspace": workspace, "bot-id": BOT_ID, "huly-token": huly_token})
    data.setdefault("webhook-key", secrets.token_hex(32))
    identity = sql("pg-platform", "gitea",
                   f"""SELECT type,is_restricted,email,is_admin FROM "user" WHERE lower_name='{BOT}';""")
    if not identity:
        run(GITEA + ["create", "--user-type", "Bot", "--restricted", "--username", BOT,
                     "--email", BOT+"@homelab.invalid", "--fullname", "Huly PR Links"])
    elif identity != f"4|t|{BOT}@homelab.invalid|f":
        raise RuntimeError("Existing Gitea identity differs from the expected restricted bot")
    if "gitea-token" not in data:
        data["gitea-token"] = run(GITEA + ["generate-access-token", "--username", BOT, "--raw",
                                           "--token-name", HOOK, "--scopes", "read:repository,read:issue"])
    if data != old:
        run(prefix + [shell+f"vault kv put -cas={version} -mount=kv {path} @/dev/stdin >/dev/null"],
            vault_token+"\n"+json.dumps(data))
    return data


def api(token, path, method="GET", data=None):
    req = Request("https://git.rcrumana.xyz/api/v1"+path, method=method,
                  headers={"Authorization": "token "+token, "Content-Type": "application/json"},
                  data=None if data is None else json.dumps(data).encode())
    with urlopen(req, timeout=20) as response:
        raw = response.read()
    return json.loads(raw) if raw else None


def hooks(token, config, test):
    deliveries = {}
    for repo_id, name in REPOS.items():
        path = "/repos/"+name
        if str(api(token, path)["id"]) != repo_id:
            raise RuntimeError("Repository ID mismatch for "+name)
        try:
            access = api(token, path+"/collaborators/"+BOT+"/permission")
        except HTTPError as exc:
            if exc.code != 404:
                raise
            access = None
        if not access or access["permission"] == "none":
            api(token, path+"/collaborators/"+BOT, "PUT", {"permission": "read"})
        effective = api(token, path+"/collaborators/"+BOT+"/permission")["permission"]
        if effective == "none":
            # Gitea 28.3's single-user access recalculation omits read grants
            # on public personal repos even for restricted bots. Materialize
            # only the read collaboration already approved through the API.
            sql("pg-platform", "gitea", f"""
                INSERT INTO access(user_id,repo_id,mode)
                SELECT c.user_id,c.repo_id,c.mode FROM collaboration c
                JOIN "user" u ON u.id=c.user_id JOIN repository r ON r.id=c.repo_id
                WHERE u.lower_name='{BOT}' AND u.is_restricted AND u.type=4
                  AND r.id={int(repo_id)} AND NOT r.is_private AND c.mode=1
                ON CONFLICT(user_id,repo_id) DO NOTHING;
            """)
            effective = api(token, path+"/collaborators/"+BOT+"/permission")["permission"]
        if effective != "read":
            raise RuntimeError("Unexpected bot repository permission on "+name)
        if str(api(config["gitea-token"], path)["id"]) != repo_id:
            raise RuntimeError("Bridge cannot read "+name)
        existing = [h for h in api(token, path+"/hooks") if h.get("name")==HOOK or h["config"].get("url")==URL]
        if len(existing)>1:
            raise RuntimeError("Duplicate bridge hooks on "+name)
        desired = {"type": "gitea", "active": True, "name": HOOK, "events": ["pull_request"],
                   "config": {"url": URL, "content_type": "json", "secret": config["webhook-key"]}}
        if existing:
            hook_id = existing[0]["id"]
            api(token, path+f"/hooks/{hook_id}", "PATCH", desired)
        else:
            hook_id = api(token, path+"/hooks", "POST", desired)["id"]
        if test:
            previous = sql("pg-platform", "gitea", f"SELECT coalesce(max(id),0) FROM hook_task WHERE hook_id={int(hook_id)};")
            deliveries[int(hook_id)] = int(previous)
            api(token, path+f"/hooks/{hook_id}/tests", "POST")
        print(f"{name} hook {hook_id} configured", flush=True)
    if deliveries:
        deadline = time.monotonic() + 45
        while deliveries and time.monotonic() < deadline:
            for hook_id, previous in list(deliveries.items()):
                result = sql("pg-platform", "gitea", f"""
                    SELECT is_succeed, response_content::jsonb->>'status' FROM hook_task
                    WHERE hook_id={hook_id} AND id>{previous} AND event_type='push' AND is_delivered
                    ORDER BY id DESC LIMIT 1;
                """)
                if result == "t|204":
                    del deliveries[hook_id]
                elif result:
                    raise RuntimeError(f"Gitea test delivery failed for hook {hook_id}: {result}")
            if deliveries:
                time.sleep(1)
        if deliveries:
            raise RuntimeError(f"Timed out waiting for Gitea test deliveries: {list(deliveries)}")
        print("Gitea confirmed all signed test deliveries returned HTTP 204.")


if __name__ == "__main__":
    if set(sys.argv[1:]) - {"--test-delivery", "--seed-only"}:
        sys.exit("Usage: configure-huly-gitea.py [--seed-only | --test-delivery]")
    config = seed()
    if "--seed-only" in sys.argv:
        sys.exit(0)
    # A caller-provided owner token is also supported. The in-cluster bootstrap
    # token exists only during reconciliation and never enters the webhook pod.
    run(["kubectl", "-n", "productivity", "exec", "deploy/huly-gitea", "--", "python", "-B", "-c",
         "import sys; sys.path.insert(0, '/app'); import bridge; bridge.Huly().ensure_contact()"])
    run(["kubectl", "-n", "productivity", "exec", "-i", "deploy/huly-transactor", "--", "node", "-",
         config["workspace"], BOT_ID], (ROOT / "scripts/huly-gitea-project.cjs").read_text())
    token = os.environ.get("GITEA_HOOK_SETUP_TOKEN")
    temporary = "huly-hook-setup-"+uuid.uuid4().hex
    try:
        if not token:
            token = run(GITEA + ["generate-access-token", "--username", "rcrumana", "--raw",
                                 "--token-name", temporary, "--scopes", "write:repository"])
        hooks(token, config, "--test-delivery" in sys.argv)
    finally:
        if not os.environ.get("GITEA_HOOK_SETUP_TOKEN"):
            sql("pg-platform","gitea",f"""DELETE FROM access_token WHERE name='{temporary}'
                AND uid=(SELECT id FROM "user" WHERE lower_name='rcrumana');""")
