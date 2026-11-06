# Vertical Pod Autoscaler

Controllers and CRDs are pinned to **1.8.1**. The CRDs are vendored from the
matching `kubernetes/autoscaler` release; upgrade them with all three images.
Recommender history remains in existing VPA checkpoints.

The admission controller has two replicas, a local cert-manager CA and serving
certificate with automatic renewal, and a static webhook. It does not register
or overwrite that webhook itself. Argo ignores only the injected CA bundle.
The webhook fails open and matches an explicit allowlist of existing application
labels in the productivity, web and databases namespaces. This scopes new-pod
admission without forcing a deployment rollout merely to add an opt-in label.
Only a matching, active VPA can change a pod; other VPAs remain Off.

The updater uses the InPlace feature gate, respects disruption budgets, and has
permission to patch `pods/resize`. It deliberately has **no pod eviction or
delete permission**. Initial adopters must use `updateMode: InPlace` with
bounded `RequestsOnly` container policies. Requests can change without a pod
restart; existing hard limits remain unchanged. Other VPAs stay `Off` until
individually reviewed. Do not enable resizing on Spark GPU workloads, Ceph
OSDs, or fixed-heap engines through a wildcard policy.

Validate changes using VPA recommendations, pod resource/status fields,
container restart counts and pod UIDs. A successful in-place update keeps the
pod and container identities intact. A new pod receives its requests through
the webhook. Test both paths before expanding the allowlist.

Eva kubelets use `memorySwap.swapBehavior: NoSwap` with `failSwapOn: false`.
This keeps host zram available while preventing Kubernetes containers from
swapping. `LimitedSwap` makes memory resizes infeasible even when RAM is free.
The bootstrap KubeletConfiguration and live `kube-system/kubelet-config`
ConfigMap must agree so a future kubeadm upgrade preserves this policy.
After correcting an infeasible resize, submit a fresh resize generation;
Kubernetes does not periodically retry an infeasible request.

The homepage canary resized requests on Eva 2 and Eva 3 without changing pod
UIDs, container IDs or restart counts. Qdrant uses a conservative 1Gi minimum
request, above twice its observed seven-day peak, while retaining its existing
8Gi memory limit and all three replicas. Resource requests reserve scheduler
capacity; reducing a request does not itself reduce an application's RAM use.

References: [VPA quick start](https://github.com/kubernetes/autoscaler/blob/vertical-pod-autoscaler-1.8.1/vertical-pod-autoscaler/docs/quickstart.md),
[upstream deployment/RBAC](https://github.com/kubernetes/autoscaler/tree/vertical-pod-autoscaler-1.8.1/vertical-pod-autoscaler/deploy).
