#!/usr/bin/env bash
# Run on a cordoned/drained existing Spark, after every API server is at 1.37.2.
# Node configuration is versioned here; do not run the day-zero bootstrap script.
set -euo pipefail
readonly target=1.37.2-1.1
readonly patch_dir="${1:?Usage: sudo $0 /absolute/path/to/spark-patches}"
[[ $EUID == 0 && $(uname -m) == aarch64 ]]
case $(hostname -s) in spark-1|spark-2) ;; *) echo 'Not a cluster Spark' >&2; exit 1;; esac
[[ -f "$patch_dir/kubeletconfiguration+merge.yaml" ]]
[[ $(kubelet --version) == 'Kubernetes v1.36.6' ]]
readonly runtime_before="$(sha256sum /etc/containerd/config.toml)"
readonly driver_before="$(nvidia-smi --query-gpu=driver_version --format=csv,noheader)"
readonly kernel_before="$(uname -r)"

cat >/etc/apt/sources.list.d/kubernetes.list <<'EOF'
deb [signed-by=/etc/apt/keyrings/kubernetes-apt-keyring.gpg] https://pkgs.k8s.io/core:/stable:/v1.37/deb/ /
EOF
apt-get update
for package in kubeadm kubelet kubectl; do
  apt-cache madison "$package" | awk '{print $3}' | grep -Fx "$target" >/dev/null
done
# Installing only kubeadm first preserves the old kubelet until configuration
# has been migrated with the host's LimitedSwap patch.
apt-mark unhold kubeadm
DEBIAN_FRONTEND=noninteractive apt-get install -y "kubeadm=$target"
apt-mark hold kubeadm
kubeadm upgrade node --patches="$patch_dir" --skip-phases=addon/kube-proxy
grep -q 'swapBehavior: LimitedSwap' /var/lib/kubelet/config.yaml
grep -q 'failSwapOn: false' /var/lib/kubelet/config.yaml
apt-mark unhold kubelet kubectl
DEBIAN_FRONTEND=noninteractive apt-get install -y "kubelet=$target" "kubectl=$target"
apt-mark hold kubeadm kubelet kubectl
systemctl daemon-reload
systemctl restart kubelet
systemctl is-active --quiet kubelet
[[ $(kubelet --version) == 'Kubernetes v1.37.2' ]]
[[ $(sha256sum /etc/containerd/config.toml) == "$runtime_before" ]]
[[ $(nvidia-smi --query-gpu=driver_version --format=csv,noheader) == "$driver_before" ]]
[[ $(uname -r) == "$kernel_before" ]]
dpkg-query -W kubeadm kubelet kubectl
echo 'Kubernetes upgraded; containerd configuration, NVIDIA driver and kernel preserved'
