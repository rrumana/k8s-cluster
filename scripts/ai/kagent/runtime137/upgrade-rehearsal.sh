#!/usr/bin/env bash
# Disposable VM only. Never pass a production kubeconfig to this script.
set -euo pipefail
[[ $(hostname) == linkerd137-lab ]]
export KUBECONFIG=/root/lab/upgrade-kubeconfig
readonly context=kind-kagent-upgrade
readonly first=kagent-upgrade-control-plane
readonly results=/root/lab/upgrade-results
k() { kubectl --kubeconfig "$KUBECONFIG" --context "$context" "$@"; }
mkdir -p "$results"
[[ $(k config view --minify -o jsonpath='{.clusters[0].cluster.server}') == https://127.0.0.1:* ]]
[[ $(k get nodes -o name | wc -l) == 4 ]]
k get nodes -o name | while read -r node; do [[ "$node" == node/kagent-upgrade-* ]]; done
k wait --for=condition=Ready node --all --timeout=2m
k get nodes -o json > "$results/nodes-before.json"
k -n kube-system get configmap kubeadm-config -o json > "$results/config-before.json"
k create configmap upgrade-sentinel --from-literal=value=synthetic-upgrade-sentinel
for node in "$first" kagent-upgrade-control-plane2 kagent-upgrade-control-plane3 kagent-upgrade-worker; do
  docker cp /root/lab/kubeadm-1.37.2 "$node":/usr/bin/kubeadm
  docker cp /root/lab/kubelet-1.37.2 "$node":/usr/bin/kubelet-1.37.2
  [[ $(docker exec "$node" kubeadm version -o short) == v1.37.2 ]]
done
# The current etcd pin is intentional. Rehearse its explicit one-minor change.
python3 - <<'PY'
import json
from pathlib import Path
root=Path('/root/lab/upgrade-results')
cm=json.loads((root/'config-before.json').read_text())
s=cm['data']['ClusterConfiguration']
assert 'imageTag: 3.6.16-0' in s and '    value: ""' in s
s=s.replace('imageTag: 3.6.16-0', 'imageTag: 3.7.0-0')
s=s.replace('    value: ""', '    value: certificates.k8s.io/v1beta1=true')
cm['data']['ClusterConfiguration']=s
(root/'config-target.json').write_text(json.dumps(cm))
PY
k apply -f "$results/config-target.json"
docker exec "$first" kubeadm upgrade plan > "$results/plan.log" 2>&1
docker exec "$first" kubeadm upgrade apply v1.37.2 --yes > "$results/first-control-plane.log" 2>&1
for node in kagent-upgrade-control-plane2 kagent-upgrade-control-plane3; do
  k get --raw /readyz
  docker exec "$node" kubeadm upgrade node > "$results/$node.log" 2>&1
  [[ $(k get configmap upgrade-sentinel -o jsonpath='{.data.value}') == synthetic-upgrade-sentinel ]]
done
k -n kube-system get pods -l component=kube-apiserver -o json > "$results/apiserver-pods.json"
# Kubelets stay at 1.36 until all three API servers are at 1.37.
python3 - <<'PY'
import json
from pathlib import Path
pods=json.loads(Path('/root/lab/upgrade-results/apiserver-pods.json').read_text())['items']
assert len(pods)==3
assert all(p['spec']['containers'][0]['image'].endswith(':v1.37.2') for p in pods)
PY
for node in "$first" kagent-upgrade-control-plane2 kagent-upgrade-control-plane3 kagent-upgrade-worker; do
  k drain "$node" --ignore-daemonsets --delete-emptydir-data --timeout=3m
  if [[ "$node" == kagent-upgrade-worker ]]; then
    docker exec "$node" kubeadm upgrade node > "$results/$node.log" 2>&1
  fi
  docker exec "$node" sh -c 'systemctl stop kubelet; cp /usr/bin/kubelet-1.37.2 /usr/bin/kubelet; systemctl start kubelet'
  k wait --for=condition=Ready "node/$node" --timeout=2m
  for attempt in {1..30}; do
    [[ $(k get node "$node" -o jsonpath='{.status.nodeInfo.kubeletVersion}') == v1.37.2 ]] && break
    sleep 2
  done
  [[ $(k get node "$node" -o jsonpath='{.status.nodeInfo.kubeletVersion}') == v1.37.2 ]]
  k uncordon "$node"
done
k get nodes -o json > "$results/nodes-after.json"
k get --raw /apis/certificates.k8s.io > "$results/certificate-apis.json"
[[ $(k get configmap upgrade-sentinel -o jsonpath='{.data.value}') == synthetic-upgrade-sentinel ]]
k -n kube-system get pods -l component=etcd -o json > "$results/etcd-pods.json"
k get pods -A -o json > "$results/pods-after.json"
echo 'Three API servers and four kubelets upgraded; synthetic sentinel preserved'
