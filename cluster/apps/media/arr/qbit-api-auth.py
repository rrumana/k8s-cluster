"""Require native qBittorrent authentication, including requests from proxies."""

from http.cookiejar import CookieJar
import json
import os
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPCookieProcessor, Request


def enforce(base_url, username, password):
    authenticated = build_opener(HTTPCookieProcessor(CookieJar()))
    anonymous = build_opener()

    def request(client, path, data=None):
        payload = urlencode(data).encode() if data is not None else None
        try:
            with client.open(Request(base_url + path, data=payload), timeout=15) as response:
                return response.status, response.read()
        except HTTPError as error:
            status = error.code
            error.close()
            return status, b""

    def login():
        status, body = request(authenticated, "/api/v2/auth/login", {"username": username, "password": password})
        if status != 204 and not (status == 200 and body == b"Ok."):
            raise RuntimeError("qBittorrent rejected the existing service credential")

    login()
    desired = {"bypass_auth_subnet_whitelist_enabled": False, "bypass_local_auth": False}
    status, _ = request(authenticated, "/api/v2/app/setPreferences", {"json": json.dumps(desired)})
    if status not in (200, 204):
        raise RuntimeError("Could not require native qBittorrent authentication")
    # A trusted subnet may skip credential validation and omit a real session
    # during the first login. Authenticate again after removing that bypass.
    login()
    status, body = request(authenticated, "/api/v2/app/preferences")
    if status != 200 or any(json.loads(body).get(key) is not value for key, value in desired.items()):
        raise RuntimeError("qBittorrent authentication preferences did not take effect")
    status, _ = request(anonymous, "/api/v2/app/version")
    if status not in (401, 403):
        raise RuntimeError("qBittorrent still permits anonymous API access")
    print("Native qBittorrent authentication is required; existing service credentials work.")


if __name__ == "__main__":
    enforce("http://qbit.media.svc.cluster.local", os.environ["QB_USERNAME"], os.environ["QB_PASSWORD"])
