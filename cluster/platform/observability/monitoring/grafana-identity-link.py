"""Bind the existing Grafana owner to the pinned Authentik subject before startup."""

from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3


SUBJECT = "c582b58e-fc7d-446e-9a18-7c75d97c8801"
MODULE = "oauth_generic_oauth"
OWNER_EMAIL = "ryan.rumana+admin@gmail.com"


def link(database):
    database = Path(database)
    if not database.exists() or database.stat().st_size == 0:
        print("No existing Grafana database; native SSO will provision the owner.")
        return
    with sqlite3.connect(database, timeout=30) as connection:
        connection.row_factory = sqlite3.Row
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='user'").fetchone():
            print("Grafana schema is not initialized; native SSO will provision the owner.")
            return
        connection.execute("BEGIN IMMEDIATE")
        if not connection.execute('SELECT 1 FROM "user" LIMIT 1').fetchone():
            print("No Grafana users exist; native SSO will provision the owner.")
            return
        owner = connection.execute('SELECT id, uid, login, email, is_admin, is_disabled FROM "user" WHERE id=1').fetchone()
        if not owner or owner["login"] != "admin" or not owner["is_admin"] or owner["is_disabled"]:
            raise RuntimeError("Refusing to link an unexpected or disabled Grafana administrator")
        if owner["email"] not in ("admin@localhost", OWNER_EMAIL):
            raise RuntimeError("The existing Grafana administrator has an unexpected email")
        bindings = connection.execute(
            "SELECT user_id, user_uid, auth_id FROM user_auth WHERE auth_module=? AND (user_id=1 OR auth_id=?)",
            (MODULE, SUBJECT),
        ).fetchall()
        if bindings:
            if len(bindings) != 1 or bindings[0]["user_id"] != 1 or bindings[0]["auth_id"] != SUBJECT or bindings[0]["user_uid"] != owner["uid"]:
                raise RuntimeError("Refusing to replace or steal an existing Grafana OAuth identity")
            print("Existing Grafana administrator is already linked to Authentik.")
            return
        if connection.execute('SELECT 1 FROM "user" WHERE id<>1 AND email=?', (OWNER_EMAIL,)).fetchone():
            raise RuntimeError("The Authentik owner email belongs to another Grafana account")
        # This changes only authentication metadata. Account IDs, dashboards,
        # organization roles, API keys, preferences and the password stay intact.
        connection.execute(
            "INSERT INTO user_auth (user_id,user_uid,auth_module,auth_id,created) VALUES (?,?,?,?,?)",
            (1, owner["uid"], MODULE, SUBJECT, datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")),
        )
        print("Linked existing Grafana administrator ID 1 to the pinned Authentik subject.")


if __name__ == "__main__":
    link(os.environ.get("GRAFANA_DATABASE", "/var/lib/grafana/grafana.db"))
