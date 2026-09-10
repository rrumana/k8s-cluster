# GB10 Accelerator Plane

Status: accelerator platform and primary AI application migration are live and
validated as of 2026-09-10.

The authoritative implementation, qualification evidence, and remaining gaps
are recorded in [`ai-redesign.md`](ai-redesign.md). Public OpenWebUI, LiteLLM,
and the two-rank EXL3/DFlash vLLM service are live; LibreChat is retired.

This document records the implemented NVIDIA accelerator plane and the agreed
application rollout. The steady-state scheduling contract remains in
[`workload-placement-plan.md`](workload-placement-plan.md).

## Installed Nodes

| Node | Cluster LAN | Private links | Role |
| --- | --- | --- | --- |
| `spark-1` | `192.168.1.19` | `192.168.100.10`, `192.168.101.10` | GPU accelerator worker |
| `spark-2` | `192.168.1.20` | `192.168.100.11`, `192.168.101.11` | GPU accelerator worker |

Each node has:

- NVIDIA GB10 Grace Blackwell with 20 ARM64 CPU cores.
- 128 GB physical unified CPU/GPU memory; Kubernetes sees about 121 GiB.
- DGX OS 7.5.0 / Ubuntu 24.04.5, kernel `6.17.0-1032-nvidia`, and NVIDIA
  driver `580.173.02`.
- A 10 Gb cluster-LAN connection, local NVMe, and two logical ConnectX-7
  interfaces presented by the single QSFP56 cable.
- Kubernetes `v1.36.2`, containerd `2.2.1`, and the NVIDIA container runtime as
  the default runtime.

The GB10 memory is unified rather than separate host RAM and VRAM. Model
weights, KV cache, CUDA allocations, the operating system, Kubernetes, and
ordinary pods all compete for the same physical memory.

## Network

The 10 Gb LAN carries Kubernetes, Cilium, Ceph client, registry, and service
traffic. The private fabric is deliberately not a Kubernetes node address or a
default route; it is reserved for NCCL and other explicit cross-Spark traffic.

The private interfaces are configured persistently by
`/etc/netplan/40-cx7.yaml` on each Spark:

```text
lane 1: 192.168.100.10/24 <-> 192.168.100.11/24
lane 2: 192.168.101.10/24 <-> 192.168.101.11/24
```

Both paths pass ICMP and RoCEv2 tests. `ib_write_bw` measured approximately
111.7 Gb/s on one path and 185.1 Gb/s aggregate when both paths were exercised
simultaneously. This is consistent with NVIDIA's stacked-Spark design, in which
one nominal 200 Gb cable presents two logical interfaces.

Known hardware/driver issue: a warm reboot of `spark-1` caused its Realtek
10 Gb controller to disappear from the PCIe bus. Removing power long enough
for a complete cold cycle restored it. Wi-Fi remains enabled on that node as a
lower-priority management fallback. Avoid unnecessary warm reboots and cold
cycle the affected Spark if this recurs.

## Kubernetes Placement

Both systems are worker-only nodes with these labels:

```text
node-role.kubernetes.io/gpu-accelerator=
homelab.rcrumana.xyz/node-plane=accelerator
homelab.rcrumana.xyz/accelerator=nvidia-gb10
```

and this taint:

```text
homelab.rcrumana.xyz/accelerator=nvidia-gb10:NoSchedule
```

Only explicitly admitted applications and required node-local agents tolerate
the taint. The Sparks do not host control-plane components, Ceph daemons, or
authoritative state. Model, build, and transcode caches may use local NVMe only
when they are reconstructible.

The following platform services have been validated on ARM64:

- Cilium and Cilium Envoy, including the Linkerd CNI chain.
- Rook Ceph RBD and CephFS CSI node plugins.
- Prometheus node exporter and Fluent Bit container compatibility.
- NVIDIA GPU Operator, GPU Feature Discovery, device plugin, DCGM exporter,
  and CUDA validation.

Rook disk discovery remains restricted to the three storage nodes so it cannot
claim Spark-local NVMe. Cross-node tests successfully wrote an RBD volume on
one Spark, detached it, read it from the other, and mounted CephFS with working
cluster DNS on each node.

## GPU Allocation Model

The GPU Operator uses the DGX OS driver and container toolkit instead of
replacing the tested host stack. GB10 does not provide MIG partitions, so the
device plugin advertises three time-sliced `nvidia.com/gpu` claims per physical
GPU.

Time-slicing is admission accounting, not isolation:

- Every GPU consumer requests exactly one `nvidia.com/gpu` claim.
- A request for more than one claim is rejected to prevent a pod from receiving
  multiple references to the same physical GPU.
- CUDA contexts compete for compute and unified memory.
- There is no GPU-memory limit or fault boundary between the three consumers.
- DCGM cannot reliably attribute shared-GPU metrics to individual containers.

Kubernetes CPU and memory requests/limits remain important. In particular,
memory limits must leave room for the host and platform DaemonSets because an
aggregate cluster surplus cannot protect a single unified-memory node from
local pressure.

## Application Deployment

The agreed AI serving path is:

```text
clients -> OpenWebUI -> LiteLLM -> two-node vLLM
                                    |
                                    +-- GLM-5.3-Flash EXL3 + DFlash7
```

### vLLM

- The three `llama.cpp` serving deployments have been replaced by vLLM.
- Run the pinned Mia EXL3/DFlash runtime
  (`1caea9a10b26ae93b88d08e82d1e7abb0dc45a42`) with TP2 target and TP2 DFlash7
  draft across both Sparks and direct distributed traffic over the private
  200 Gb fabric. The `exl3-1caea9a` image is pinned at
  `sha256:09b431327c7b0dd937124a3ee8f13893d10ec2511052deeb3e68ed5b3cab7e26`.
- The deployed geometry is 131,072 context, `0.82` GPU-memory
  utilization with automatic KV sizing and no explicit cap, four sequences,
  7,168 batched tokens, FP8 KV, prefix caching, and CUDA graphs. Adaptive,
  dense-FP8, and abliteration paths stay off. The multimodal envelope is two
  images and zero video; MM profiling is skipped because the upstream dummy
  profile OOMs.
- Each host keeps the pinned target, draft, and optional Qwen assets on local
  NVMe. GLM context capacity takes priority over colocated GPU consumers.
- Pinned checkpoints and reconstructible compiler caches live on local NVMe.
  The legacy CephFS model cache and its approximately 243 GiB subvolume have
  been removed after exact CSI identity checks.
- Qualification passed 128,084-token retrieval in 79 seconds, four-way
  concurrency, and single-stream output around 33 tokens/s for prose and 44
  tokens/s for code. Two 224-pixel images, tool calls, reasoning, and request
  cancellation also passed. TP2 still depends on both Sparks and is not
  runtime HA.

### OpenWebUI and LiteLLM

- Three OpenWebUI replicas are live across the control-plane nodes.
- Back OpenWebUI with PostgreSQL, Valkey, and Qdrant on their normal durable
  data tiers.
- Two LiteLLM replicas provide the stable OpenAI-compatible routing layer.
- Optional Qwen embedding and reranking passed real tests but remain scaled to
  zero because GLM's 131,072-token capacity has priority under tight unified
  memory. The first platform-administrator SSO login remains a human step.
- The public Authentik redirect, TLS route, and Secure cookie behavior were
  checked before cutover.

### Immich machine learning

- Pilot `immich-machine-learning` on a Spark after its current face-processing
  backlog is complete.
- Validate the exact ARM64/CUDA image before changing placement; do not assume
  an x86-only CUDA tag will run on Grace ARM.
- Keep the Immich server, PostgreSQL, Valkey, photo library, and durable model
  data external to the Sparks during the pilot.
- ML latency is lower priority than interactive inference. Jobs may slow down
  or resume later when vLLM creates compute or memory pressure.

### Jellyfin

- Pilot Jellyfin on one Spark with NVIDIA NVENC/NVDEC.
- Keep media on canonical CephFS and transcode/cache data on local scratch.
- Validate ARM64 image support, codec coverage, quality, concurrent transcodes,
  CephFS throughput, and coexistence with vLLM.
- Keep Plex as the fallback until the pilot is representative; retire Plex if
  Jellyfin proves reliable.

## Rollout Status

The CUDA, fabric, image, model, OpenWebUI, LiteLLM, public ingress, and legacy
retirement stages are complete. Remaining work is the first human
platform-administrator SSO login, longer operational soak/failure observation,
and the separately gated Immich and Jellyfin pilots. Optional RAG workers stay
parked unless coexistence can preserve the primary GLM context target.

No control-node DIMMs should be removed merely because aggregate cluster memory
is large. First eliminate the AMD GPU memory carve, observe normal and failure
loads, and prove that every control node can be drained without unacceptable
memory pressure.

## Reproducibility

[`../scripts/bootstrap-dgx-spark-node.sh`](../scripts/bootstrap-dgx-spark-node.sh)
captures the reusable host bootstrap: kernel settings, Kubernetes packages,
containerd/NVIDIA configuration, private-link netplan, and the minimal Cilium
bootstrap required before Linkerd installs the final chained CNI configuration.

The GPU Operator, Harbor credentials, platform tolerations, ARM64 artifact
promotion rules, and workload-placement changes are represented in this
repository. They are not durable GitOps state until the changes are reviewed,
committed, and pushed to the branch watched by Argo CD.

## References

- [NVIDIA: Connect Two Sparks](https://build.nvidia.com/spark/connect-two-sparks/stacked-sparks)
- [NVIDIA GPU Operator installation](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/getting-started.html)
- [NVIDIA GPU time-slicing](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/gpu-sharing.html)
- [NVIDIA DGX Spark clustering](https://docs.nvidia.com/dgx/dgx-spark/spark-clustering.html)
- [Jellyfin NVIDIA acceleration](https://jellyfin.org/docs/general/post-install/transcoding/hardware-acceleration/nvidia/)
