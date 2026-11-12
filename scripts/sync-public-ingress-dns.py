#!/usr/bin/env python3
"""Reconcile DNS for explicitly approved public ingress edges.

Run after Argo reconciles ingress changes. Preserve existing record targets;
proxy flags change only with --sync-proxy-status. Credentials stay in memory.
"""

import argparse
import base64
import json
import subprocess
import urllib.parse
import urllib.request


def kubernetes(*args):
    return json.loads(subprocess.check_output(["kubectl", *args, "-o", "json"]))


def proxy_updates(name, records, origin_addresses, proxied, sync_proxy_status):
    compatible = all(
        (record["type"] == "CNAME" and record["content"] == "direct.rcrumana.xyz")
        or (record["type"] in ("A", "AAAA") and record["content"] in origin_addresses)
        for record in records
    )
    mismatches = [record for record in records if record.get("proxied") != proxied]
    if not compatible or (mismatches and not sync_proxy_status):
        raise RuntimeError("Existing DNS differs from the declared ingress edge: " + name)
    return [(name, record["id"], proxied) for record in mismatches]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Create missing records")
    parser.add_argument("--sync-proxy-status", action="store_true", help="Also reconcile proxy flags on compatible existing records")
    args = parser.parse_args()
    secret = kubernetes("-n", "cert-manager", "get", "secret", "cloudflare-api-token-secret")
    token = base64.b64decode(secret["data"]["api-token"]).decode()

    def cloudflare(path, body=None, method=None):
        request = urllib.request.Request(
            "https://api.cloudflare.com/client/v4/" + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            method=method,
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.load(response)
        if not result.get("success"):
            raise RuntimeError("Cloudflare rejected the DNS operation")
        return result["result"]

    zones = cloudflare("zones?name=rcrumana.xyz")
    if len(zones) != 1:
        raise RuntimeError("Expected exactly one rcrumana.xyz zone")
    zone = zones[0]["id"]
    origins = cloudflare(f"zones/{zone}/dns_records?name=direct.rcrumana.xyz")
    origin_addresses = {record["content"] for record in origins if record["type"] in ("A", "AAAA")}
    if not origin_addresses or any(record.get("proxied") for record in origins):
        raise RuntimeError("The direct origin must have DNS-only address records")
    names = {}
    for ingress in kubernetes("get", "ingress", "-A")["items"]:
        labels = ingress["metadata"].get("labels", {})
        if (
            labels.get("security.rcrumana.xyz/exposure") == "public"
            and labels.get("security.rcrumana.xyz/public-approved") == "true"
            and labels.get("security.rcrumana.xyz/public-edge") in ("direct", "cloudflare")
        ):
            for rule in ingress["spec"].get("rules", []):
                host = rule["host"]
                if (host != "rcrumana.xyz" and not host.endswith(".rcrumana.xyz")) or "*" in host:
                    raise RuntimeError("Unexpected public hostname: " + host)
                proxied = labels["security.rcrumana.xyz/public-edge"] == "cloudflare"
                if host in names and names[host] != proxied:
                    raise RuntimeError("Conflicting ingress edge declarations: " + host)
                names[host] = proxied

    missing = []
    updates = []
    for name, proxied in sorted(names.items()):
        records = cloudflare(f"zones/{zone}/dns_records?" + urllib.parse.urlencode({"name": name}))
        records = [record for record in records if record["type"] in ("A", "AAAA", "CNAME")]
        if records:
            updates.extend(proxy_updates(name, records, origin_addresses, proxied, args.sync_proxy_status))
        else:
            if name == "rcrumana.xyz":
                raise RuntimeError("The apex website record must already exist")
            missing.append((name, proxied))

    # Validate every existing record before performing any writes.
    for name, record_id, proxied in updates:
        if args.apply:
            cloudflare(f"zones/{zone}/dns_records/{record_id}", {"proxied": proxied}, method="PATCH")
        print(("Updated " if args.apply else "Would update ") + name + (" (proxied)" if proxied else " (DNS-only)"))
    for name, proxied in missing:
        if args.apply:
            cloudflare(f"zones/{zone}/dns_records", {
                "type": "CNAME", "name": name, "content": "direct.rcrumana.xyz",
                "ttl": 1, "proxied": proxied,
                "comment": "Approved public Kubernetes ingress; scripts/sync-public-ingress-dns.py",
            })
        print(("Created " if args.apply else "Would create ") + name + (" (proxied)" if proxied else " (DNS-only)"))
    print(f"Validated {len(names)} approved public hostnames; {len(missing)} missing records; {len(updates)} proxy changes.")


if __name__ == "__main__":
    main()
