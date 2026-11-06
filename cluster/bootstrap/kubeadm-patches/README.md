# Per-node kubeadm patches

The general cluster kubelet configuration uses `NoSwap`, which allows in-place
VPA memory updates on the Evas. The Spark GPU workers retain their existing
`LimitedSwap` setting and are excluded from VPA and the descheduler.

When upgrading a Spark, copy the `spark/` directory to the host and pass its
absolute path to `kubeadm upgrade node --patches=/path/to/spark`. Keep the NVIDIA
containerd runtime configuration intact. Its version 3 image settings pin the
sandbox to `registry.k8s.io/pause:3.10.2`; the Eva NixOS module owns that setting
on the other hosts.

The validated cluster patch is Kubernetes 1.36.6. Linkerd edge-26.11.1 tests
Kubernetes through 1.36; the separately prepared 1.37 Nix profile is inactive.
Same-minor kubelet updates were applied one host at a time without a reboot,
with runtime container identities, CNI chaining, CSI registration and GPU
resources checked afterward. AMD's device plugin restarts when kubelet
recreates its registration socket; wait for its GPU resource to return before
continuing. Spark GPUs expose three time-sharing slots per physical GB10.
