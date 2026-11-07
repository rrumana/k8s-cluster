"""Quiesce a changed Open WebUI image before its single migration hook."""
import json
import os
import ssl
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen


def quiesce(api, namespace, target, clock=time.monotonic, sleep=time.sleep):
    base = "/apis/apps/v1/namespaces/" + quote(namespace, safe="")
    deployment_path = base + "/deployments/openwebui"
    deployment = api("GET", deployment_path)
    if deployment is None:
        return "initial-install"
    selector = deployment["spec"]["selector"]["matchLabels"]
    pod_path = "/api/v1/namespaces/" + quote(namespace, safe="") + "/pods?" + urlencode(
        {"labelSelector": ",".join(k + "=" + v for k, v in selector.items())}
    )

    def image(pod):
        return next(c["image"] for c in pod["spec"]["containers"] if c["name"] == "openwebui")

    pods = api("GET", pod_path)["items"]
    if image(deployment["spec"]["template"]) == target and all(image(p) == target for p in pods):
        return "same-image-no-interruption"
    api("PATCH", deployment_path + "/scale", {"spec": {"replicas": 0}})
    deadline = clock() + 240
    while api("GET", pod_path)["items"]:
        if clock() >= deadline:
            raise RuntimeError("Old Open WebUI pods remain; schema migration must not start")
        sleep(2)
    return "changed-image-all-old-pods-stopped"


def main():
    directory = Path("/var/run/secrets/kubernetes.io/serviceaccount")
    namespace = (directory / "namespace").read_text().strip()
    token = (directory / "token").read_text().strip()
    context = ssl.create_default_context(cafile=str(directory / "ca.crt"))
    host = os.environ["KUBERNETES_SERVICE_HOST"]
    if ":" in host:
        host = "[" + host + "]"
    base = "https://" + host + ":" + os.environ.get("KUBERNETES_SERVICE_PORT_HTTPS", "443")

    def api(method, path, body=None):
        request = Request(
            base + path,
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/merge-patch+json" if method == "PATCH" else "application/json",
            },
        )
        try:
            with urlopen(request, context=context, timeout=20) as response:
                return json.load(response)
        except HTTPError as error:
            if error.code == 404 and method == "GET" and path.endswith("/deployments/openwebui"):
                return None
            raise RuntimeError("Kubernetes API rejected migration guard: " + method + " " + str(error.code)) from None

    own_path = "/api/v1/namespaces/" + quote(namespace, safe="") + "/pods/" + quote(os.environ["POD_NAME"], safe="")
    own = api("GET", own_path)
    target = next(c["image"] for c in own["spec"]["containers"] if c["name"] == "guard")
    print("Open WebUI migration guard: " + quiesce(api, namespace, target), flush=True)


if __name__ == "__main__":
    main()
