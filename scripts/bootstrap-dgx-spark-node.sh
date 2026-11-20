#!/usr/bin/env bash

set -euo pipefail

readonly KUBERNETES_MINOR="v1.37"
readonly KUBERNETES_PACKAGE_VERSION="1.37.2-1.1"

usage() {
  cat <<'EOF'
Usage: sudo ./bootstrap-dgx-spark-node.sh <qsfp-lane-0-cidr> <qsfp-lane-1-cidr> [qsfp-port: 0|1]

Examples:
  sudo ./bootstrap-dgx-spark-node.sh 192.168.100.10/24 192.168.101.10/24
  sudo ./bootstrap-dgx-spark-node.sh 192.168.100.11/24 192.168.101.11/24 0

This prepares a DGX Spark worker for this cluster. It does not run kubeadm join.
EOF
}

if [[ $EUID -ne 0 ]]; then
  echo "This script must run as root." >&2
  exit 1
fi

if [[ $# -lt 2 || $# -gt 3 || ! ${3:-1} =~ ^[01]$ ]]; then
  usage >&2
  exit 2
fi

readonly qsfp_lane_0_cidr="$1"
readonly qsfp_lane_1_cidr="$2"

readonly qsfp_port="${3:-1}"
readonly lane_0_interface="enp1s0f${qsfp_port}np${qsfp_port}"
readonly lane_1_interface="enP2p1s0f${qsfp_port}np${qsfp_port}"

for interface in "$lane_0_interface" "$lane_1_interface"; do
  if [[ ! -e "/sys/class/net/${interface}" ]]; then
    echo "Required ConnectX-7 interface ${interface} was not found." >&2
    exit 1
  fi
done

install -d -m 0755 /etc/modules-load.d /etc/sysctl.d
cat >/etc/modules-load.d/kubernetes.conf <<'EOF'
overlay
br_netfilter
EOF

modprobe overlay
modprobe br_netfilter

cat >/etc/sysctl.d/99-kubernetes-cri.conf <<'EOF'
net.bridge.bridge-nf-call-iptables = 1
net.bridge.bridge-nf-call-ip6tables = 1
net.ipv4.ip_forward = 1
EOF

sysctl --system >/dev/null

install -d -m 0755 /etc/apt/keyrings
curl -fsSL "https://pkgs.k8s.io/core:/stable:/${KUBERNETES_MINOR}/deb/Release.key" \
  | gpg --dearmor --yes -o /etc/apt/keyrings/kubernetes-apt-keyring.gpg
chmod 0644 /etc/apt/keyrings/kubernetes-apt-keyring.gpg

cat >/etc/apt/sources.list.d/kubernetes.list <<EOF
deb [signed-by=/etc/apt/keyrings/kubernetes-apt-keyring.gpg] https://pkgs.k8s.io/core:/stable:/${KUBERNETES_MINOR}/deb/ /
EOF
chmod 0644 /etc/apt/sources.list.d/kubernetes.list

apt-get update

if ! apt-cache madison kubelet | awk '{print $3}' \
  | grep -Fxq "${KUBERNETES_PACKAGE_VERSION}"; then
  echo "Kubernetes package version ${KUBERNETES_PACKAGE_VERSION} is unavailable." >&2
  exit 1
fi

DEBIAN_FRONTEND=noninteractive apt-get install -y \
  "kubelet=${KUBERNETES_PACKAGE_VERSION}" \
  "kubeadm=${KUBERNETES_PACKAGE_VERSION}" \
  "kubectl=${KUBERNETES_PACKAGE_VERSION}"
apt-mark hold kubelet kubeadm kubectl

readonly containerd_config=/etc/containerd/config.toml
if [[ -f $containerd_config && ! -f ${containerd_config}.pre-kubernetes ]]; then
  cp -a "$containerd_config" "${containerd_config}.pre-kubernetes"
fi

readonly temporary_directory="$(mktemp -d)"
trap 'rm -rf "$temporary_directory"' EXIT
containerd config default >"${temporary_directory}/config.toml"
sed -i 's/SystemdCgroup = false/SystemdCgroup = true/' \
  "${temporary_directory}/config.toml"
install -o root -g root -m 0644 \
  "${temporary_directory}/config.toml" "$containerd_config"

# DGX OS supplies and maintains both the NVIDIA driver and container toolkit.
# Make its runtime the containerd default so Kubernetes GPU consumers work
# without replacing the validated host driver stack.
nvidia-ctk runtime configure \
  --runtime=containerd \
  --set-as-default \
  --enable-cdi

systemctl enable --now containerd
systemctl restart containerd

cat >"${temporary_directory}/40-cx7.yaml" <<EOF
network:
  version: 2
  ethernets:
    ${lane_0_interface}:
      mtu: 9000
      dhcp4: false
      addresses:
        - ${qsfp_lane_0_cidr}
    ${lane_1_interface}:
      mtu: 9000
      dhcp4: false
      addresses:
        - ${qsfp_lane_1_cidr}
EOF
install -o root -g root -m 0600 \
  "${temporary_directory}/40-cx7.yaml" /etc/netplan/40-cx7.yaml

netplan generate
netplan apply

# Cilium is configured with custom-cni-conf=true so that it cannot overwrite
# Linkerd's chained configuration. Seed the Cilium-only configuration before
# kubeadm join; once networking is available, the Linkerd CNI DaemonSet adds
# its binary, kubeconfig, and chained plugin entry.
install -d -m 0755 /etc/cni/net.d
cat >"${temporary_directory}/05-cilium.conflist" <<'EOF'
{
  "cniVersion": "0.3.1",
  "name": "cilium",
  "plugins": [
    {
      "type": "cilium-cni",
      "enable-debug": false,
      "log-file": "/var/run/cilium/cilium-cni.log"
    }
  ]
}
EOF
install -o root -g root -m 0644 \
  "${temporary_directory}/05-cilium.conflist" \
  /etc/cni/net.d/05-cilium.conflist

systemctl enable kubelet

echo "DGX Spark node preparation complete. The node is ready for kubeadm join."
echo "Avoid an unnecessary warm reboot: this hardware has exhibited a Realtek 10 Gb PCIe warm-boot failure."
