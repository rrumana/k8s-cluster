"""Reconcile human Vault OIDC without using or storing a root token in Kubernetes."""

import json
import os
from pathlib import Path
import ssl
from urllib.error import HTTPError
from urllib.request import Request, urlopen


OWNER_SUBJECT = "c582b58e-fc7d-446e-9a18-7c75d97c8801"


def reconcile(request, client_secret, owner_policy):
    mounts = request("GET", "sys/auth")["data"]
    if "oidc/" in mounts:
        if mounts["oidc/"]["type"] != "oidc":
            raise RuntimeError("The existing oidc mount has another authentication type")
    else:
        request("POST", "sys/auth/oidc", {"type": "oidc", "description": "Authentik human administration"})
    current = request("GET", "auth/oidc/config", missing_ok=True)
    config = current.get("data", {}) if current else {}
    issuer = "https://auth.rcrumana.xyz/application/o/vault/"
    if config.get("oidc_discovery_url") not in (None, "", issuer):
        raise RuntimeError("Refusing to replace an existing Vault identity provider")
    role = request("GET", "auth/oidc/role/homelab-owner", missing_ok=True)
    if role and role["data"].get("bound_subject") != OWNER_SUBJECT:
        raise RuntimeError("Refusing to replace another Vault owner's identity")
    request("PUT", "sys/policies/acl/homelab-owner", {"policy": owner_policy})
    request("POST", "auth/oidc/config", {
        "oidc_discovery_url": issuer,
        "oidc_client_id": "vault",
        "oidc_client_secret": client_secret,
        "default_role": "homelab-owner",
    })
    request("POST", "auth/oidc/role/homelab-owner", {
        "role_type": "oidc",
        "user_claim": "sub",
        "bound_audiences": ["vault"],
        "bound_subject": OWNER_SUBJECT,
        "oidc_scopes": ["profile", "email", "groups"],
        "allowed_redirect_uris": [
            "https://secrets.rcrumana.xyz/ui/vault/auth/oidc/oidc/callback",
            "http://localhost:8250/oidc/callback",
            "http://127.0.0.1:8250/oidc/callback",
        ],
        "token_policies": ["homelab-owner"],
        "token_ttl": "1h",
        "token_max_ttl": "8h",
    })
    request("POST", "sys/auth/oidc/tune", {"listing_visibility": "unauth"})


def reconcile_audit(request):
    devices = request("GET", "sys/audit")["data"]
    expected = {"file_path": "/vault/audit/audit.log", "mode": "0600", "log_raw": "false"}
    private = devices.get("private/")
    if private is None:
        request("PUT", "sys/audit/private", {"type": "file", "options": expected})
        return
    if private["type"] != "file" or any(private["options"].get(k) != v for k, v in expected.items()):
        raise RuntimeError("Existing private audit device differs from GitOps configuration")


def main():
    context = ssl.create_default_context(cafile="/vault-ca/ca.crt")
    token = None

    def request(method, path, payload=None, missing_ok=False):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Vault-Token"] = token
        data = json.dumps(payload).encode() if payload is not None else None
        call = Request("https://vault-active.security.svc:8200/v1/" + path, data=data, headers=headers, method=method)
        try:
            with urlopen(call, context=context, timeout=30) as response:
                raw = response.read()
                return json.loads(raw) if raw else {}
        except HTTPError as error:
            status = error.code
            error.close()
            if status == 404 and missing_ok:
                return None
            raise RuntimeError(f"Vault identity operation failed: {method} {path} HTTP {status}") from None

    login = request("POST", "auth/kubernetes/login", {
        "role": "vault-identity-reconciler",
        "jwt": Path("/identity-auth/token").read_text(),
    })
    token = login["auth"]["client_token"]
    reconcile_audit(request)
    reconcile(request, os.environ["OIDC_CLIENT_SECRET"], Path("/identity/owner-policy.hcl").read_text())
    print("Vault owner OIDC is configured; Kubernetes machine authentication and recovery access are unchanged.")


if __name__ == "__main__":
    main()
