#!/usr/bin/env bash
# Execute only inside the disposable VM created by vm.nix.
set -euo pipefail
[[ $(hostname) == linkerd137-lab ]]
cd /root/lab
export KUBECONFIG=/root/lab/kubeconfig
readonly context=kind-linkerd137-lab
k() { kubectl --kubeconfig "$KUBECONFIG" --context "$context" "$@"; }
h() { helm --kubeconfig "$KUBECONFIG" --kube-context "$context" "$@"; }
mkdir -p results
[[ $(k config current-context) == "$context" ]]
[[ $(k config view --minify -o jsonpath='{.clusters[0].cluster.server}') == https://127.0.0.1:* ]]
[[ $(k get nodes -o name | wc -l) == 3 ]]
k get nodes -o name | while read -r node; do [[ "$node" == node/linkerd137-lab-* ]]; done

# Kubelets cannot self-register reserved role labels; apply this lab placement
# stand-in with the administrator after kind joins the worker. It is not promoted.
k label node linkerd137-lab-worker node-role.kubernetes.io/control-plane= --overwrite

# Seed only the fresh lab nodes; Linkerd subsequently owns adding its CNI chain.
for node in linkerd137-lab-control-plane linkerd137-lab-worker linkerd137-lab-worker2; do
  docker exec -i "$node" sh -c 'mkdir -p /etc/cni/net.d; cat > /etc/cni/net.d/05-cilium.conflist' <<'JSON'
{"cniVersion":"0.3.1","name":"cilium","plugins":[{"type":"cilium-cni","enable-debug":false,"log-file":"/var/run/cilium/cilium-cni.log"}]}
JSON
done
api_host=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' linkerd137-lab-control-plane)
h install cilium cilium --repo https://helm.cilium.io --version 1.20.4 -n kube-system \
  --set k8sServiceHost="$api_host" --set k8sServicePort=6443 \
  --set kubeProxyReplacement=true --set ipam.mode=kubernetes \
  --set routingMode=native --set autoDirectNodeRoutes=true \
  --set ipv4NativeRoutingCIDR=10.210.0.0/16 --set bpf.masquerade=true \
  --set loadBalancer.mode=dsr --set loadBalancer.dsrDispatch=opt \
  --set cni.customConf=true --set cni.exclusive=false \
  --set operator.replicas=2 --set hubble.enabled=false --wait --timeout 10m
k wait --for=condition=Ready node --all --timeout=5m
k taint node linkerd137-lab-control-plane node-role.kubernetes.io/control-plane:NoSchedule-

h install cert-manager cert-manager --repo https://charts.jetstack.io \
  --version v1.21.3 --namespace cert-manager --create-namespace \
  --set crds.enabled=true --set replicaCount=2 --set webhook.replicaCount=2 \
  --set cainjector.replicaCount=2 --wait --timeout 10m
k create namespace service-mesh
openssl ecparam -name prime256v1 -genkey -noout -out identity-root.key
openssl req -x509 -new -key identity-root.key -sha256 -days 365 \
  -subj /CN=linkerd137-lab-trust-anchor -out identity-root.crt
k create secret tls linkerd-trust-anchor -n service-mesh --key identity-root.key --cert identity-root.crt
k apply -f identity/issuer.yaml -f identity/webhooks.yaml
k wait -n service-mesh --for=condition=Ready certificate --all --timeout=5m

# Match the Gateway API version in this Linkerd release's upstream test matrix.
k apply --server-side -f https://github.com/kubernetes-sigs/gateway-api/releases/download/v1.5.1/standard-install.yaml
h install linkerd-crds linkerd-crds --repo https://helm.linkerd.io/edge \
  --version 2026.11.1 -n service-mesh --wait --timeout 5m
h install linkerd2-cni linkerd2-cni --repo https://helm.linkerd.io/edge \
  --version 2026.11.1 -n service-mesh -f cni-values.yaml \
  --set image.name=cr.l5d.io/linkerd/cni-plugin --set-json imagePullSecrets='[]' \
  --wait --timeout 5m
h install linkerd-control-plane linkerd-control-plane --repo https://helm.linkerd.io/edge \
  --version 2026.11.1 -n service-mesh -f control-plane-values.yaml -f lab-overrides.yaml \
  --set-file identityTrustAnchorsPEM=identity-root.crt --wait --timeout 10m
k get nodes -o json > results/nodes.json
k get pods -A -o json > results/installed-pods.json
k api-resources --api-group=certificates.k8s.io > results/certificate-apis.txt
h list -A -o json > results/helm-releases.json
h get values cilium -n kube-system -o json > results/cilium-values.json
./linkerd --kubeconfig "$KUBECONFIG" --context "$context" \
  --linkerd-namespace service-mesh --cni-namespace service-mesh check > results/linkerd-check.txt 2>&1
cat results/linkerd-check.txt
