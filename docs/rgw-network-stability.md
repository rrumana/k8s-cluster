# RGW network stability: findings and operating baseline

Investigation: **2026-11-09–10 UTC**. Owner decision: retain **Experiment 1, combined fixes without a storage source cap**, and defer further experiments. Production implementation: `497b0a8`; Authentik automatic reconciliation: `a3f879e`. This is the consolidated record replacing the session's raw benchmark directories, phase reports, captures, and harnesses.

The combined fixes substantially improved availability during backup traffic. A clean five-minute read delivered **5.93 Gb/s**, with zero failures in **875 authenticated dashboard requests, 56 core API requests, and 732 direct Authentik probes**. Residual transport and authentication failures remain; these tests do not establish an availability guarantee. The owner accepted this uncapped configuration for approximately 2 Gb/s WAN upload, ordinary 1/2.5 Gb/s LAN clients, and Wi-Fi on a 1 Gb/s connection. Workstation and inter-node 10 Gb/s bulk transfers remain the exceptional workload.

## Persistent configuration

All retained **cluster** changes are declared in this repository. Argo CD restores workloads after rebuilds, and the network controllers reapply host settings/socket policy after reboots or process replacement. RX resizing waits for healthy Ceph. The workstation is explicitly outside scope: its user-applied runtime RX-ring change is not a cluster persistence requirement. No NixOS repository changes were made during promotion.

| Retained change | Declarative owner | Behavior |
|---|---|---|
| Hypermind pod networking | [Deployment](../cluster/apps/other/hypermind/deployment.yaml), `dbd5c21` | One replica, `hostNetwork: false`, `ClusterFirst`; removes the demonstrated host UDP socket conflict. |
| TCP pacing | [egress-qos ConfigMap](../cluster/platform/base/networking/egress-qos/configmap.yaml), `6aa27fc` | Default leaf `fq`, retaining 10 Gb/s rate/ceiling. |
| Reconciliation and ARM tooling | Same ConfigMap and [DaemonSet](../cluster/platform/base/networking/egress-qos/daemonset.yaml), `3680301` | Failed/malformed queries preserve queues; root absence checked twice; native kubectl architecture. |
| Eva receive rings | Same controller, `b8e63a8` | Eva 1–4, `i40e` only: RX2048, TX unchanged at 512; skip unchanged settings, require HEALTH_OK, settle 20 s with sequential readiness gate. |
| Scoped CUBIC | [controller](../cluster/platform/base/networking/egress-qos/lan-tcp-policy.py), [DaemonSet](../cluster/platform/base/networking/egress-qos/lan-tcp-policy.yaml), `497b0a8` | Persistent bounded reconciliation of eligible user-process LAN TCP sockets on the Evas. |
| Authentik DB DNS bypass | [CNPG Cluster](../cluster/platform/base/data/data-definitions/postgres/pg-platform/cluster.yaml), [Authentik values](../cluster/apps/identity/authentik/values.yaml), `497b0a8` | CNPG-managed primary Service `pg-platform-authentik-rw`, declared ClusterIP `10.45.0.32`; native server/worker host aliases. |
| Authentik automatic sync | [Application](../cluster/platform/gitops/argocd/apps/authentik-app.yaml), `a3f879e` | Automatic sync, pruning, self-healing; pinned chart/image 2026.8.5 retained. |
| Current-load memory failover alarm | [PrometheusRule](../cluster/platform/observability/monitoring/capacity-and-batch-alerts.yaml), `19c7e01` | Observed resident memory versus surviving hosts’ available RAM; five-minute deficit/data-quality warnings, with host-local OSDs and agents excluded from migration. |

The CUBIC controller selects established sockets owned by OSD data connections on ports 6800–7300, RGW, HAProxy, and Linkerd proxies sharing RGW/HAProxy namespaces. LAN scope is `192.168.1.0/24`, pod network `10.44.0.0/16`, and the declared node peers; production generalizes the tested workstation address to other LAN clients. Monitor ports 3300/6789, loopback, same-node OSD connections, unrelated processes, and public WAN peers are excluded. **Host default remains BBR. Kernel-owned CephFS/RBD sockets are outside this user-FD policy.**

Reconciliation runs every0.5 s; new sockets can briefly retain BBR. PID/start-time and duplicated-FD inode checks prevent process/socket reuse errors; socket closure races are tolerated. Only BBR/CUBIC are managed; independently selected algorithms are preserved. There is no expiry, unbounded socket history, host journal, Kubernetes API token, or writable host mount. Privileged host-PID access is needed for `pidfd_getfd`; the image is digest-pinned with read-only root and bounded resources. Read-only `--audit`, aggregate logs, and readiness freshness expose failures. Restarting the controller leaves existing desired settings intact.

Authentik maps only `pg-platform-rw.databases.svc.cluster.local` to the additional Service. This is a **declared Service VIP, not a Pod IP**; CNPG follows the current primary. Its opaque-port annotation matches the original Service. The normal `pg-platform-rw` Service at `10.45.35.190` remains. Rebuilds must recreate/reserve `10.45.0.32` for the additional Service before Authentik starts. Credentials, TLS mode, database data, chart/image version, and the one-second Linkerd timeout are unchanged.

There is **no Ceph/OSD/RGW source cap or HTB class 1:30**. Existing WAN seed shaping remains at1.7 Gb/s guarantee /1.95 Gb/s ceiling. Original NIC offloads, MTU1500, channel/coalescing configuration, and RX-off/TX-off Ethernet PAUSE remain. No switch mirror/RMON experiment, DSCP experiment, or repeated socket-recycling helper is retained.

## Topology and capacity

Eva 1–3 each host four NVMe OSDs and a control-plane member. Eva 4 has no OSDs and hosts an RGW replica; the other RGW is on Eva 2. RGW's EC2+1 pool and ARR's separate EC-backed CephFS pool share OSDs and links. Ingress VIP `192.168.1.230` and the nine-container ARR stack remained on Eva 3. After early cable-induced failover, the platform primary stayed `pg-platform-4` on Eva 1 through the final comparisons.

| Endpoint | Address | Actual switch port |
|---|---|---:|
| Eva 1 |192.168.1.16|9|
| Eva 2 |192.168.1.17|11|
| Eva 3 |192.168.1.18|12|
| Eva 4 |192.168.1.21|10|
| Test workstation |192.168.1.10|5|
| Router |—|1|
| Eva 4 second NIC, temporary capture cable |No IP; now DOWN|2|

The TRENDnet TL2-F7120 v1.0R, firmware1.01.00, answers at `192.168.10.200` over local Ethernet. The vendor specifies a **2 MB packet buffer**. Sustaining >20 Gb/s aggregate rebuild traffic does not test the same limit as short many-to-one bursts. For scale, 20 Gb/s of excess fan-in fills2 MB in about0.8 ms; actual per-port allocation is unknown. [Vendor specification](https://www.trendnet.com/langen/support/support-detail.asp?prod=120_TL2-F7120).

During the clean5.93 Gb/s client read, Eva 3 transmitted **9.79 Gb/s** into switch port 12; traffic toward Eva 3 averaged7.76 Gb/s. The shared ingress/OSD transmitter was near its 10 Gb/s ceiling. Near10 Gb/s of useful client payload needs different placement/capacity. At2.35 Gb/s client load, Eva 3 transmitted only about4.3 Gb/s: sustained saturation does not explain the earlier failures. Client payload omits backend shard and serving traffic, and interval averages hide bursts.

## Causal findings

### DNS socket collision

Hypermind's host-network Hyperswarm process held roughly20 wildcard UDP sockets. Cilium transparent DNS attempted to bind original pod source addresses/ports in that host namespace, logging `address already in use`. Forced queries on occupied ports failed30/30; free-port controls passed30/30. After Hypermind stopped, the same previously occupied ports passed30/30. Pod networking removed this demonstrated collision; the restored replica established direct peers. Other DNS stalls persisted.

### Broken TCP pacing handoff

Long-lived sockets could retain `SK_PACING_FQ` after the QoS controller replaced `fq` with `fq_codel`. TCP then delegated pacing to a queue that ignored departure timestamps. Traces saw73/5732 Eva 1 and47/3218 Eva 3 multi-segment OSD skbs depart >50 microseconds early; worst leads were11.1/29.2 ms.

A loopback-only namespace reproduced the mechanism without Ceph/NIC/switch: the same BBR socket, paced at4 MiB/s, transferred8 MiB in1.998 s with `fq`, then0.00205 s after `fq_codel` replacement. Restoring `fq` took3.890 s including pacing debt. After the repair,21,136 observed OSD skbs had zero early departures. Availability still failed in a later uncapped2.327 Gb/s test:11/662 authenticated requests failed and switch discards remained16,225/s. This real repair was insufficient alone.

### Switch admission loss and host receive pressure

Temporary RMON calibration matched drop events to receive discards exactly across the Eva ports:74,50,97,4256; CRC/alignment increments were zero. This supports resource/admission loss without identifying a specific queue/buffer threshold.

RX2048 eliminated1774 Eva 3 receive misses in one matched interval while switch loss barely changed. Later RX2048 intervals still had misses. Eva 1 recorded413 `rx_missed_errors` in the final paced upload: historical receive drops stepped6120→6533 between02:42:50–02:42:55 UTC November10. The later Authentik503 was at02:44:00.57, **not a temporally matched cause-and-effect event**. The PC separately recorded1331 misses over about184.5 million packets in one paced read. Rings help but do not eliminate every receive-pressure episode.

No sustained global CPU/RAM, softnet, conntrack, or Cilium-map exhaustion was established. Brief scheduling, queue/refill, interrupt, or I/O pressure remains possible. Authentik/HAProxy quota samples around the final three503 s showed zero CPU throttling; PG/RGW had no quotas. Those samples do not rule out every transient host-pressure mechanism.

### Authentik's DNS dependency

Tenant middleware queries PostgreSQL before even the nominal liveness view. Fresh DB connections (`CONN_MAX_AGE=0`) depend on DNS with `ndots:5`; lookups sometimes stalled about5 s, including without RGW traffic. Same-hostname/TLS controls with numeric `hostaddr` completed421/421 connections under12 ms while hostname-only controls still stalled.

Loaded local probes changed from11/116→1/102 liveness failures and11/116→0/102 readiness failures with a DB-name bypass. All600 bypassed lookups were below1 ms. Discards and some DB transport errors continued. Trailing dots and `single-request-reopen` did not repair the stalls. Diagnostic TCP DNS removed5 s stalls but retained roughly1.05 s recoveries; no global resolver change was adopted. The narrow Service-backed alias removes Authentik's DB DNS dependency, not all cluster DNS failures.

### TCP recovery exceeds the proxy budget

Five read-only TLS PG probes using existing proxy-exempt UID2102 recovered after identical-sequence SYN retries in1.018925,1.054978,1.016510,1.043199,1.048592 s. Retransmissions were positively captured at both client and primary. The primary's first SYN-ACK followed the original SYN by12.87,25.99,10.97,18.12,20.98 microseconds. Prompt primary kernel responses coexisted with recoverable handshakes lasting just over one second.

Authentik's outbound Linkerd connect budget is **1000 ms**, shorter than those recoveries. It is a concrete failure amplifier, consistent with roughly1.03 s database connection-closed errors behind three independent final Authentik503 s. Those exact503 s were not captured end to end, so their precise attribution remains an inference. Earlier role-connection-limit rejections are a separate possible contributor; PG need not crash or exhaust connections for the demonstrated failure.

## Measured improvements

There is no defensible single percentage for “all errors since the session started.” Conditions/exposure changed, component improvements cannot be multiplied, and browser intervention contaminated some observations.

| Intervention | Strongest observed comparison | Interpretation limit |
|---|---|---|
| Hypermind pod networking |Forced-port DNS failures30/30→0/30: **100% reduction**|The occupied-port mechanism only.|
| `fq` repair |Zero early departures in21,136 post-fix skbs: **100% observed removal**|Not a wire-loss or uptime percentage; different trace sample sizes.|
| RX512→2048 |1774→0 NIC misses: **100% reduction** in that matched interval|Later2048-ring intervals still had misses; switch loss remained.|
| Complete scoped CUBIC |Discards19,012→3574/s: **81.2% lower**; host TCP ratio2.491%→0.258%: **89.6% lower**|90 s reversal near2.27 Gb/s; Authentik stalls remained.|
| DB-name bypass |Local liveness fraction11/116→1/102: **89.7% lower**; readiness11/116→0/102|Short loaded samples; transport errors remained.|
| Add4 Gb/s storage class to bundle |Read discards/TCP ratio **84.4% /76.0% lower**; upload **79.3% /82.2% lower**|Rate/burst policy tested, then removed.|
| Reconciliation/ARM fixes |Queue preservation and correct binary execution verified|No valid network/application error-reduction percentage.|

### Final combined experiments

Both bundles used scoped CUBIC, RX2048/TX512 on Evas/test PC, Hypermind pod networking, `fq`, controller repairs, and DB DNS bypass; ARR ran. Experiment2 added a **4 Gb/s aggregate storage ceiling per Eva**,32 KiB burst/cburst, priority7, and `fq` leaf for Ceph TCP6800–7300 and RGW8080 responses. It was not an end-to-end4 Gb/s S3 cap. Ordinary traffic could borrow to10 Gb/s with4.3 Gb/s guarantee; WAN policy stayed unchanged.

Read profiles used five persistent streams, random16 MiB ranges over512 disposable32 MiB objects, and a280 MiB/s client limiter (about2.35 Gb/s). Full uploads selected uniformly among512 keys, bounding live data at16 GiB. Maximum reads removed the client limiter. Rates are decimal Gb/s; failures are failures/samples. Browser checks covered authenticated root fetches, selected core APIs, and periodic navigation, not every widget/app.

| Profile | Seconds | Payload Gb/s | Dashboard failures | Core API failures | Direct Authentik failures |
|---|---:|---:|---:|---:|---:|
| Short fresh BBR baseline |13.8|2.322|1/27|0/2|5/18|
| Uncapped read |900|2.347|0/2641|0/170|2/2238|
| Uncapped full upload |600|2.048|0/1763|0/114|0/1488|
| Uncapped max read, manual browser interference |300|5.661|36/794|6/56|0/720|
| Uncapped max read, clean repeat |300|5.929|0/875|0/56|0/732|
| Paced read |900|2.348|0/2640|0/170|0/2262|
| Paced full upload |601|1.989|0/1766|0/114|1/1494|
| Paced max read |300|4.143|0/880|0/57|0/738|

All listed intervals had zero S3 request exceptions. The user disclosed manual reload/navigation during the interfered maximum read and an earlier failed test. Those browser errors and one observer exception cannot establish cluster outages. The original full run completed, followed by an identical clean five-minute repeat after60 s recovery. Use that repeat for maximum-read availability. The13.8 s baseline stopped on an application guard and cannot establish a baseline uptime rate; its five independently collected two-second Authentik timeouts remain real observations outside Firefox.

| Profile | Switch discards/s | Host TCP retransmission ratio | Cluster RX misses | PC RX misses |
|---|---:|---:|---:|---:|
| Short BBR baseline |21637.4|2.7205%|0|0|
| Uncapped read |768.0|0.1078%|0|0|
| Uncapped upload |408.8|0.0849%|0|0|
| Uncapped max, clean repeat |2077.1|0.1248%|0|0|
| Paced read |119.6|0.0258%|0|1331|
| Paced upload |84.6|0.0151%|413|0|
| Paced max read |127.3|0.0098%|0|0|

Pacing preserved target read throughput, cost2.9% upload throughput, and cost30.1% maximum-read throughput. Uncapped read had two independent Authentik503 s; paced upload had one, all associated with DB errors around one second on the then-Eva 4 server. Pacing was useful but not a complete/free fix, and was removed.

Host TCP percentages are `Tcp_RetransSegs/Tcp_OutSegs` in host namespaces, not wire packet-loss probabilities or a census of all pods. Switch values aggregate reported receive discards over the four Eva ports. NIC misses are separate receiver-local counters. None converts directly into an application uptime percentage.

## Negative controls and limits

- **ARR not necessary:** stopped all nine containers; RGW alone at2.345 Gb/s still produced18,626 switch discards/s,3.656% host TCP retransmissions, three fresh PG failures, and Authentik stalls. ARR was restored. Paired DNS saw6560 idle queries with all replies, versus eight missing replies among2908 loaded queries, with zero capture drops.
- **Ingress/PC not necessary:** reads consumed inside the RGW pod reproduced loss/DB failures. Distributed ingress reduced concentration but left Auth failures. Memory-only4.29 Gb/s controls were healthy: generic throughput does not reproduce this Ceph pattern.
- **No single bad cable/port proved:** spare Eva 3 DAC left loss; same NIC/cable moved12→3→12 reproduced failure on both switch ports. The spare stays by owner choice. Early disconnect briefly affected node health and triggered normal PG failovers; healthy primaries were not forced back.
- **TSO/GSO-off did not help:** more discards at similar payload; driver saw single segments while pre-qdisc OSD skbs still reached32–64 KiB. Full original features were restored, including `tx-tcp-mangleid-segmentation: off`, missed by a first coarse restoration. Upstream batching remained.
- **Ethernet PAUSE unsuitable:** suppressed loss but stalled payload near0.52 Gb/s and worsened Authentik failures/restarts. XOFF/XON counters proved backpressure. All NICs restored RX-off/TX-off.
- **CS6/trust insufficient:** packet marks and switch configuration verified, but Auth stalls continued. Without queue counters, ASIC treatment was not proved. Marks/trust restored; this does not disprove every switch QoS design.
- **Tiny MSS secondary:** eight RGW sockets had MSS48, seven more below1024, despite fresh MSS1448 and working DF1500 controls. Pod black-hole probing permits48-byte fallback. Reconnecting only15 degraded flows fixed MSS but loss remained; no MTU change/recycling daemon retained. Cable/PAUSE disruption may have contributed to onset.
- **Thermals contextual:** full uploads reached P310 management thresholds81/83 °C; SMART warning/critical were86/88 °C without media errors. User added airflow and requested continuing through normal throttling. Both final uploads used the corrected512-key distribution. Failing reads also occurred around63–67 °C without thermal management: throttling was not necessary. Cooling/key changes prevent an isolated cooling-effect percentage; permanent airflow remains a hardware follow-up.

Zero-drop SPAN comparisons narrowed missing DNS replies to the sender-NIC/switch-admission boundary:4551 idle replies all appeared; loaded comparisons missed8/2579 and8/3273 after sender transmit observation. Host TX capture precedes the wire and switch mirror tap placement is undocumented, so this does not conclusively assign NIC versus ASIC blame. Later broad TCP captures had kernel capture drops; packet absence cannot localize loss there. The SYN-recovery finding uses positively observed retransmissions and matched probes instead. Service translation and transparent-proxy loopback traffic require normalization during matching.

No defective DAC, X710, switch ASIC, or firmware bug was proved. Burst admission loss and brief receiver pressure can coexist with average CPU/network headroom. Router root access was unnecessary; the investigation made no router changes.

## Promotion and final verification

Temporary experiment configuration was restored first (`4041818`), then selected behavior was implemented permanently in `497b0a8`. The additional DB Service was verified before selectively syncing Authentik server/worker Deployments at04:39 UTC November10; version remained2026.8.5. The ordinary rolling scheduler placed servers/workers on Eva 2/Eva 3 without changing affinity. Loaded acceptance used earlier server placement, so it is not a post-rollout load test of the new placement.

Read-only checks after promotion verified:

- Four CUBIC controller Pods Ready, zero audit errors;750 eligible sockets CUBIC and one newly observed HAProxy socket BBR during the polling window. All four host defaults remained BBR.
- All four primary NICs RX2048/TX512, ordinary class ceiling10 Gb/s, no storage class 1:30.
- Two Auth servers and two workers Ready. Each container resolved the normal DB name to10.45.0.32 and completed a fresh TLS/read-only query against the writable `authentik` primary database.
- Six nodes Ready; Ceph HEALTH_OK; five PG clusters with three ready instances each; Hypermind off host networking.
- Authentik auto-sync/prune/self-heal enabled and live Application Synced/Healthy at `a3f879e`.

The auto-sync hold predated this session: initial bootstrap was manual; `56339ee` explicitly disabled sync for the previous upgrade. The completed migration and pinned version no longer justify a permanent hold. Future major upgrades still need a deliberate migration window/temporary hold; routine configuration now reconciles automatically.

Six permanent controller tests passed: read-only audit, algorithm rollback, closed sockets, visible permission errors, PID reuse, FD inode reuse. Affected Kustomizations rendered successfully. Final health checks are not another benchmark or a claim that every residual fault is fixed.

## Cleanup and change record

Configuration changes/restoration used GitOps; **no mutating kubectl commands**. Temporary helpers journaled originals and had bounded lifetimes. Historical experiment commits remain as the audit trail; shared main was not rewritten.

Source caps, reserved classes, DSCP filters/trust, offload/PAUSE trials, mirrors/RMON entries, management aliases, host-file append helpers, capture namespaces, and one-shot repair helpers were removed/restored. Eva 4 capture NIC is back in the host namespace, DOWN/no IP; its cable to switch 2 can be unplugged. Eva 3 is on switch 12 with the retained spare DAC. Temporary fans remain user-managed. The user's separately disabled OPNsense LAN-to-RFC1918 rule was outside our changes and was not restored by us.

Only each experiment's exact recorded disposable S3 keys were deleted after verifying versioning off; test prefixes finished empty. Existing backups were not deletion targets. Physical stripes are reclaimed by normal asynchronous RGW GC. Isolated Firefox profiles/sessions, switch tokens, observers/captures, tunnels/listeners, and owned temporary node directories were removed.

At the owner's request, the raw `docs/investigations/2026-11-09-rgw/` tree, local RGW benchmark harnesses, `/tmp/rgw-investigation`, private promotion tooling/kubeconfig, and isolated production worktree were removed after consolidation. Production code/tests and unrelated local work were preserved. This single report retains conclusions, representative numbers, limitations, deployed policy, and rollback rather than a reproducible raw-data archive. Credentials and authenticated sessions are not retained here.

## Rollback through GitOps

Pre-promotion main: `40418189d0dcfd0d413d2b913a10814881308a9b`. Do not simply delete the socket controller or DB Service while clients depend on them.

1. Change `POLICY_CC` to `bbr`, commit/push, wait for reconciliation, and verify read-only `--audit` shows eligible surviving sockets BBR. Then remove the DaemonSet, generated ConfigMap, and Kustomization entries. Controller deletion alone intentionally leaves existing algorithm settings until sockets close.
2. Remove Authentik `global.hostAliases`, commit/push, and verify rolled server/worker Pods resolve the normal Service 10.45.35.190 and connect successfully. Only then remove the CNPG additional Service block. Preserve the original primary Service.
3. Earlier Hypermind/fq/RX/controller repairs are independent. To shrink rings, set controller desired `X710_RX_RING` to 512 and complete its health-gated rollout before removing policy; reverting manifests alone does not resize existing rings. Restoring default `fq_codel` reintroduces the proven pacing defect and is not recommended.
4. Authentik auto-sync is independent. A future major migration may temporarily disable it in Git; restore after verification. Preserve pinned versions and migration backups.

Git reverts do not reverse physical DAC/fan changes or the excluded workstation's runtime setting. The accepted configuration requires no reboot, forced failover, or database migration.

## Next experiments for another window

1. **Auth connection budget:** hold the uncapped bundle constant; test only `config.linkerd.io/proxy-outbound-connect-timeout: "3s"` on Authentik. Independently measure health errors, fresh DB recovery, and latency. This permits the observed first TCP retry; proposed, not applied/validated. [Official Linkerd configuration](https://linkerd.io/docs/reference/proxy-configuration/).
2. **Recover link headroom:** move the VIP to non-OSD Eva 4, holding other placement stable. Compare authenticated availability and both hosts' wire rates. Eva 3's measured9.79 Gb/s transmitter provides a concrete capacity hypothesis.
3. **Separate hosts from switching:** direct DAC between spare ports in isolated namespaces, comparing the same reproducible burst pattern against the switch path. Include small UDP/TCP probes, adequately buffered synchronized captures, and per-queue NIC counters. Generic iperf alone is insufficient; moving a real Ceph path requires a reviewed reversible routing/Cilium plan.
4. **Locate admission/batching pressure:** obtain vendor discard semantics, mirror tap position, queue/buffer watermarks. If testing smaller GSO/TSO batching, verify pre-qdisc/driver sizes at fixed MTU/rates/placement and observe kernel Ceph clients too. Avoid blind permutations or unsubstantiated hardware replacement.
5. **Residual DNS:** correlate remaining lost replies with forwarding/receive events after the socket-collision fix. Evaluate local caching/TCP upstreams only with Cilium DNS/FQDN policy behavior preserved. The narrow Auth alias deliberately leaves this wider issue open.

Future acceptance should combine an untouched logged-in browser, independent direct Auth probes, fresh TLS DB connections, host/pod retransmissions, switch discards, and receiver misses. Complete bounded read/write profiles, recording partial runs/manual interventions explicitly. Payload success, application availability, and exact loss localization are separate measurements.

## Eva 4 drive-installation maintenance

Started 2026-11-10T04:52:35.263413+00:00. After the investigation, the owner requested cordoning, draining, and shutting down Eva 4 (`192.168.1.21`) to install three new drives, and explicitly authorized the narrow exception to the no-mutating-kubectl rule for this operation. No disk formatting or OSD enrollment is part of the shutdown.

Preflight: Eva 4 had no OSDs, monitors, control-plane member, or PostgreSQL member. Ceph was HEALTH_OK with 12 OSDs up/in and 601 active+clean PGs. Active CephFS MDS, active manager, one RGW, the NFS gateway, and applications must move. Node-local crash/exporter Pods may remain Pending while the host is cordoned. Persistent application claims use shared Ceph storage; Valkey cache is intentionally ephemeral.

Planned operational commands: `kubectl cordon eva-4`; `kubectl drain eva-4 --ignore-daemonsets --delete-emptydir-data --timeout=15m` using normal eviction/PDB checks, then SSH `sudo systemctl poweroff` only after drain and recovery checks. No force eviction or PDB bypass is planned. The cordon is intentionally retained through the hardware work. Return procedure: power on, verify node/disks and cluster health, then explicitly authorize/perform `kubectl uncordon eva-4`; new OSD enrollment is a separate reviewed GitOps change.

Maintenance result: cordon and normal drain succeeded; all non-DaemonSet Pods were removed from Eva 4 and all its VolumeAttachments detached. Ceph returned to HEALTH_OK with 12/12 OSDs up/in,601 active+clean PGs, active/standby CephFS restored, and RGW/NFS/manager replacements Ready. Shutdown command issued at 2026-11-10T04:54:31.623350+00:00. Rook currently declares only Eva 1–3 devices with useAllNodes/useAllDevices false, so inserted disks will not be automatically consumed.

Shutdown completed: SSH `sudo systemctl poweroff` returned success; at 2026-11-10T04:54:43Z the SSH port was unreachable and the Kubernetes cordon remained set. The API still showed its cached Ready condition immediately afterward. Post-shutdown Ceph was HEALTH_OK with 12/12 OSDs up/in and 601 active+clean PGs; all application Pods outside Eva 4 were Ready, including the relocated Nextcloud and Uptime Kuma. No force eviction, PDB bypass, PVC deletion, Ceph maintenance flag, disk change, or persistent workload placement change was used. DaemonSet records remain assigned to the offline node as expected.

Return check, 2026-11-10 around 05:07 UTC: Eva 4 rebooted and is Ready while still cordoned. Its persistent RX2048/TX512 policy was independently verified after boot. Linux enumerates only two NVMe controllers/drives: WD_BLACK SN850X HS 1 TB, serial 2448BY4A5R09 (mounted NixOS boot/root), and Samsung 990 PRO 2 TB, serial S73WNU0XA05664Y (unmounted existing Windows/NTFS partitions). The other expected new drives are not visible in PCIe/NVMe enumeration; no NVMe timeout/probe failure appeared in the inspected boot log. Both detected drives report zero critical warnings/media errors. No disk was erased, mounted for inspection, or enrolled; no uncordon was performed. Hardware connection/model confirmation is pending.

The owner confirmed the added drives are Samsung 990 PRO: two 4 TB drives on a PCIe-slot adapter and one 2 TB drive. The owner is powering Eva 4 down again to check BIOS bifurcation. Minisforum documents the MS-A2 expansion slot as electrically PCIe 4.0 x8 with support for two x4 links; the intended adapter setting is x4/x4. This is a pending physical/firmware check, not a confirmed cause or completed BIOS change. Expected inventory after correction: the 1 TB boot disk plus 4+4+2 TB data drives. Node remains cordoned; no disk wipe or enrollment has occurred. [Official MS-A2 slot specification](https://store.minisforum.com/products/minisforum-ms-a2-workstation).

### Eva 4 OSD enrollment and secure erase — 2026-11-10

After the BIOS change, Linux detects the expected three Samsungs plus the separate mounted WD boot disk. The owner explicitly authorized secure erasure of the prior-owner Windows data and Ceph enrollment of all three Samsungs, and separately authorized `kubectl uncordon eva-4`. Enrollment uses the GitOps CephCluster explicit by-id inventory; the kubectl exception is only the maintenance scheduling operation.

| Target serial | Model/capacity | Stable by-id name | Preflight |
|---|---|---|---|
|S7DSNJ0Y802754R|Samsung SSD 990 PRO with Heatsink 4TB|`/dev/disk/by-id/nvme-Samsung_SSD_990_PRO_with_Heatsink_4TB_S7DSNJ0Y802754R`|SMART warnings/media errors=0; endurance used0%|
|S73WNU0XA05664Y|Samsung SSD 990 PRO 2TB|`/dev/disk/by-id/nvme-Samsung_SSD_990_PRO_2TB_S73WNU0XA05664Y`|SMART warnings/media errors=0; endurance used7%|
|S7DSNJ0Y706883K|Samsung SSD 990 PRO with Heatsink 4TB|`/dev/disk/by-id/nvme-Samsung_SSD_990_PRO_with_Heatsink_4TB_S7DSNJ0Y706883K`|SMART warnings/media errors=0; endurance used0%|

The excluded boot/root drive is WD_BLACK SN850X HS1 TB, serial `2448BY4A5R09`. Before erase, each target was checked unmounted with no block holders, matching serial/model/capacity and a single namespace; all advertise block-erase sanitize support. Planned erasure is native `nvme sanitize <verified-controller> --sanact=2`, sequentially, followed by successful sanitize-log status, global-erased bit, partition-table reread, signature checks, and bounded zero-read spot checks. Sanitize is irreversible; no copy of unknown previous-owner data is retained.

Plan recorded before erase at 2026-11-10T05:21:20.721410+00:00. Erase result: all three native block erases completed and were verified; OSD enrollment is next. Existing 12 OSDs and the boot disk are not erase targets. No source-rate cap, recovery-policy change, forced restart, or unrelated workload relocation is part of enrollment.

Sanitize receipts (UTC), verified before any Ceph provisioning:

|Serial|Started|Verified complete|Receipt|
|---|---|---|---|
|S73WNU0XA05664Y|2026-11-10T05:21:42.572110+00:00|2026-11-10T05:22:07.620110+00:00|SANACT=2, progress=65535, successful status=1, global-erased=1; no signatures; three 1 MiB zero reads; SMART warnings/media errors=0|
|S7DSNJ0Y802754R|2026-11-10T05:22:07.768860+00:00|2026-11-10T05:23:02.848906+00:00|SANACT=2, progress=65535, successful status=1, global-erased=1; no signatures; three 1 MiB zero reads; SMART warnings/media errors=0|
|S7DSNJ0Y706883K|2026-11-10T05:23:03.012830+00:00|2026-11-10T05:23:48.081963+00:00|SANACT=2, progress=65535, successful status=1, global-erased=1; no signatures; three 1 MiB zero reads; SMART warnings/media errors=0|

This is native controller block-erase sanitize, verified through the [NVMe sanitize status log](https://github.com/linux-nvme/nvme-cli/blob/v2.16/Documentation/nvme-sanitize-log.1), not partition deletion alone. After Ceph writes to the devices, the global-erased bit is expected to clear; the above receipts describe the pre-provisioning state. Unknown previous-owner data has no rollback.

The GitOps change adds only these three by-id paths to Eva 4 in the existing CephCluster inventory, retaining the original 12 devices, explicit selection, 8 GiB per-OSD memory policy, and recovery settings. Expected result is 15 OSDs across four hosts, adding 10.002 TB raw capacity. The fourth future drive is not declared. No rate-cap or network experiment is introduced.

Removal after enrollment must follow Ceph/Rook OSD retirement: evacuate one OSD at a time, wait for safe-to-destroy and healthy placement, then remove/purge through a reviewed GitOps maintenance operation and update the device inventory. A plain Git revert does not safely remove already-created OSDs, and re-erasing a joined device would destroy live cluster data.

Enrollment completed through GitOps revision `5efe332c7ef1c5fcfe7df2c832143ee753f5e6dc`; the normal Argo refresh applied it at 05:28:46 UTC. Authorized `kubectl uncordon eva-4` succeeded before provisioning, and the node is Ready/schedulable. Rook completed its Eva 4 preparation job and started these three BlueStore OSDs, with metadata independently matched to the exact drives:

|OSD|Serial|Raw device bytes|Device class|
|---|---|---:|---|
|11|S7DSNJ0Y802754R|4000787030016|nvme|
|13|S7DSNJ0Y706883K|4000787030016|nvme|
|14|S73WNU0XA05664Y|2000398934016|nvme|

Verification at 2026-11-10T05:32:43.464137+00:00: Ceph HEALTH_OK, 15/15 OSDs up/in across four hosts, all 601 PGs active, and raw capacity 46,057,098,092,544 bytes (about 46.06 TB), up by 10,001,972,994,048 bytes (about 10.002 TB). All OSD Pods were Ready; all application Pods were Ready; all six nodes were Ready; all five PostgreSQL clusters retained three Ready members. The Rook Argo application was Synced/Healthy.

Rebalancing was still in progress: 276 remapped PGs (240 waiting, 36 backfilling); 325 were clean, including three deep-scrubbing PGs. There were no health warnings, inactive PGs, or down/out OSDs. Recovery was moving about 1.16 GB/s in that sample. This is a successful enrollment check, not a claim that redistribution had finished. Native Ceph recovery continues automatically; no recovery flags or limits were changed. No artificial load test was run.

The existing Eva network policy applied after reboot and OSD creation: RX2048/TX512; the read-only CUBIC audit found 183 eligible OSD sockets on CUBIC and zero errors; all four policy Pods Ready. The WD boot disk retained its mounted vfat/btrfs partitions and is absent from OSD metadata. Each Samsung now reports `ceph_bluestore`; old Windows partition/signature data is gone. Post-enrollment SMART warnings/media errors remained zero, with temperatures 38–49°C.

The by-id inventory is persistent; sanitize was a one-time, explicitly authorized destructive preparation step and must never run during reboot/reconciliation or against an enrolled OSD. Temporary local erase/monitor tooling, receipts, and the isolated worktree were removed after this record was committed. The native recovery process is unaffected by stopping the temporary read-only observer. User work outside these changes was preserved.

### Real recovery traffic distribution

A passive 15-second physical-interface counter sample at 2026-11-10 05:35:30–05:35:46 UTC (21:35 PST November 9), after OSD admission, measured the following. It generated no test transfer; Ceph recovery and ordinary workloads continued. The owner reported the dashboard remained responsive during this recovery load.

|Node|Receive Gb/s|Transmit Gb/s|Share of received traffic|
|---|---:|---:|---:|
|Eva 1|2.232|3.939|17.0%|
|Eva 2|1.668|4.099|12.7%|
|Eva 3|2.873|5.658|21.8%|
|Eva 4|6.385|0.019|48.5%|
|Spark 1|0.000112|0.000185|<0.01%|
|Spark 2|0.000081|0.000133|<0.01%|
|All six|13.157|13.716|100%|

Eva 4 received about 798 MB/s (761 MiB/s), below its 10 Gb/s link limit. Cluster totals aggregate separate physical links; each other Eva was also receiving traffic. These counters cover all traffic on the primary interfaces, not solely recovery payload or a source/destination flow matrix. Source TX and destination RX both account for an inter-node transfer, so summing both directions double-counts it; differences between the two aggregate directions also include clients outside the sampled nodes and slightly offset sample boundaries. They are not a loss estimate. All four Evas had zero Linux `rx_dropped`/`tx_dropped` increments in this interval; Spark 2 had one RX drop. Switch discards and hardware receive-miss counters were not sampled here. This is an observed recovery distribution and user responsiveness report, not a new authenticated acceptance benchmark.

### Memory failover alert after OSD enrollment

Read-only investigation at 2026-11-10 05:50–05:52 UTC traced the owner's email to `EvaMemoryFailoverCapacity` in [capacity-and-batch-alerts.yaml](../cluster/platform/observability/monitoring/capacity-and-batch-alerts.yaml). Prometheus calculates it; Alertmanager delivers the warning. The rule originated in `7dc4775`. It already includes `eva-[1-4]` and intentionally excludes the dedicated Sparks. Its “three-node budget” means four Evas minus the largest Eva, not a stale assumption that only three Evas exist.

The exact current calculation was:

| Quantity | GiB |
|---|---:|
| Conservative active Pod reservations before new OSDs, 05:29 UTC |175.728|
| Three new OSDs, 8 GiB request each |24.000|
| Active reservations after enrollment, 05:32 UTC and audit |199.728|
| All four Evas' allocatable memory |241.736|
| Largest Eva's allocatable memory |60.444|
| Remaining three-node capacity used by the rule |181.292|
| Reported excess |18.436|

The condition became active at 05:30:11 UTC as the OSD requests appeared. Its 15-minute hold explains firing around 05:45:11 UTC (21:45 PST November 9). The live alert annotation read 18.44 GiB. The budget uses conservative requested memory, including init/native-sidecar allowances and Pending/Running Pods; it is not current RAM consumption. No runtime memory pressure was reported on any Eva. MemAvailable was approximately 22.0/19.7/27.2/49.4 GiB on Eva 1/2/3/4 respectively.

The current rule assumes every reservation must fit after a host disappears. OSD Pods are explicitly pinned to their physical host (`kubernetes.io/hostname: eva-4` verified on all three new Pods). A failed host's OSDs cannot restart on other nodes without their disks; recovery uses the surviving OSDs and their already-reserved memory. A failed host's DaemonSet instances likewise do not create extra replicas on the surviving hosts. Those lost-node reservations therefore should not be charged to the survivors. Existing surviving OSD and DaemonSet reservations must still be counted.

Using the same conservative Pod budgets, only removing the hypothetical failed node's OSD/DaemonSet reservations, gives:

| Failed host | Its OSD reservations | Its DaemonSet reservations | Remaining aggregate request headroom |
|---|---:|---:|---:|
|Eva 1|32.000 GiB|1.510 GiB|15.087 GiB|
|Eva 2|32.000 GiB|1.510 GiB|15.087 GiB|
|Eva 3|32.000 GiB|1.510 GiB|15.087 GiB|
|Eva 4|24.000 GiB|1.510 GiB|7.073 GiB|

Recommended correction: evaluate each possible failed Eva with `headroom = allocatable(other Evas) - [all active reservations - OSD reservations on failed Eva - DaemonSet reservations on failed Eva]`, then warn on a negative worst-case headroom. Preserve the one-host failure objective, per-node pressure alerts, conservative init accounting, and 8 GiB OSD requests/limits. Raising the threshold to all-four-node capacity or excluding every OSD globally would hide real capacity requirements. This is an aggregate memory model, not proof that all hard-affinity, storage attachment, quorum, or per-node packing constraints permit a particular failover. The worst-case 7.07 GiB buffer is finite and should remain visible as workloads grow.

This diagnostic did not change alert rules, thresholds, requests, or limits. The model correction is proposed, not deployed. Recovery continued with HEALTH_OK, 15 OSDs up/in and all 601 PGs active; the sampled state had 403 clean PGs and 198 remapped PGs with about 1.00 GB/s recovery throughput. The findings are recorded without leaving new diagnostic scripts, tunnels, or data archives.

### Declared reservations versus current memory use

A further read-only audit at 2026-11-10 06:26 UTC clarified the term “demand”: the 199.728 GiB alert value is conservative declared-request bookkeeping, not occupied RAM. Requests guide scheduler placement and do not allocate that memory upfront; limits are a separate enforced ceiling. Live metrics-server Pod working sets summed to 115.373 GiB on the Evas. Different host/Pod scopes, reclaimable-cache definitions, units, and sample times can differ from a dashboard's roughly 120 GB node-usage display.

|Workload group|Alert reservation GiB|Current Pod working set GiB|
|---|---:|---:|
|15 Ceph OSDs|120.000|59.844|
|Search stack, including OpenSearch and Data Prepper|16.842|16.162|
|Other Ceph services and CSI|12.313|3.531|
|Valkey|9.375|0.313|
|All other Eva Pods|41.199|35.523|
|Total|199.728|115.373|

The OSDs alone reserve 60.156 GiB more than their current working set. The existing 8 GiB per-OSD request/limit was retained through enrollment; earlier seven-day OSD peaks of 3.8–5.6 GiB are recorded in the availability guide. Current snapshots do not establish safe lower reservations, especially during recovery or workload changes. The remaining 79.728 GiB of reservations is real declared configuration, rather than an unexplained capacity multiplier.

The audit also found 104 running Eva Pods with zero declared memory requests, including PostgreSQL, some Ceph daemons, Argo, mesh components, and control-plane Pods. They consumed 14.863 GiB in a subsequent sample. These consumers are already included in the actual-usage total above, but contribute zero to the request budget. Pod-level resource overrides were checked and absent, so this was not a hidden Pod-level reservation. Some host/system costs may be covered by node reservations; this is not a measured additional failover deficit. However, the proposed 7.073 GiB corrected failover headroom remains request-accounting-only and is not a guarantee of physical capacity or successful placement. Accounting coverage and request sizing need review alongside the failed-host calculation.

A local scheduling-request calculation from the same Pod specs gave 198.978 GiB, versus the rule's 199.728 GiB. The 0.750 GiB difference came from conservative init/native-sidecar handling for the Gitea Actions runner: its alert budget was 2 GiB, while the calculated scheduling peak was 1.25 GiB. This small extra allowance does not explain the large gap between reservations and current use. No runtime requests, limits, alert definitions, or recovery settings were changed in this clarification.

### Current-load memory failover alarm

The owner authorized replacing reservation-based paging with an estimate of whether the current memory footprint can fit after a node loss. The implementation keeps the name `EvaMemoryFailoverCapacity` in [capacity-and-batch-alerts.yaml](../cluster/platform/observability/monitoring/capacity-and-batch-alerts.yaml), but changes its expression and notification. The old request recordings remain available as diagnostics; they no longer page. Pod requests, limits, OSD budgets, and recovery policy are unchanged.

For each hypothetical failed Eva `n`:

```text
headroom(n) = sum(MemAvailable on other Ready, schedulable Evas)
              - measured movable Pod memory on n
```

The survivor side uses Linux's [MemAvailable estimate](https://docs.kernel.org/filesystems/proc.html#meminfo), which accounts for reclaimable file/slab cache and kernel watermarks without assuming swap. Existing OS, control-plane, OSD, and application use on surviving hosts is already reflected in that available-memory reading. The lost-host replacement estimate uses current anonymous RSS plus measured container-kernel memory from kubelet cAdvisor. It excludes file-cache contents from mandatory replacement memory. It includes applications with no requests and running native-init sidecars. Sandbox, terminated containers, and duplicate scrape series are excluded; `/metrics/cadvisor` is selected explicitly. The installed kubelet metric HELP definitions and live fields were checked.

Rook OSD Pods matching its numbered OSD naming convention are host-local; DaemonSets and Node-owned static control-plane Pods are also excluded from the movable footprint. Other Ceph services, including RGW, remain counted. A fourth OSD consumes available capacity while its host survives but contributes no migration memory when that host fails. Cordoned hosts continue consuming their own memory but offer no destination capacity. Only Ready Evas are modeled; if one is already down, the calculation tests a further loss among the remaining Ready hosts. Sparks remain excluded.

A negative headroom sustained for five minutes raises the warning, naming `failed_node` and the estimated deficit. Per-node memory-pressure alerts remain. Missing exporters, missing RSS/kernel samples, missing Kubernetes metadata, or positive cAdvisor memory that cannot be matched to Pod/container metadata produce `EvaMemoryFailoverMetricsUnavailable` after five minutes. Capacity output is withheld when observations are incomplete instead of substituting zero demand. Legitimate zero-memory/no-movable-Pod cases remain valid.

The model is an aggregate estimate of current RAM, not a peak forecast or guarantee that Kubernetes will place every replacement. Application startup, workload redistribution, large shared-memory/tmpfs allocations, and per-node packing/affinity/storage restrictions may change the outcome. Some container-kernel memory may itself be reclaimable, making that component conservative. These limits do not reintroduce request/limit footprints into the alarm.

Predeployment read-only evaluation at 2026-11-10T07:00:40.233347+00:00 matched all 351 running Eva containers across 237 Pods: four valid hosts, zero unmatched observations, and neither proposed alert active. The snapshot was:

|Hypothetical lost host|Its current available memory GiB|Movable memory GiB|Estimated surviving headroom GiB|
|---|---:|---:|---:|
|eva-1|22.80|13.66|83.98|
|eva-2|21.87|16.08|82.49|
|eva-3|28.69|9.49|82.26|
|eva-4|47.08|0.02|73.33|

Validation used the live Prometheus 3.16.0 `promtool`. [Permanent tests](../scripts/tests/test_eva_memory_failover.py) exercise 27 real PromQL scenarios: current fit despite high/zero requests, cache/scrape duplication, sidecars and kernel memory, non-migrating and migrating Ceph roles, a fourth OSD, Sparks, cordoned/unavailable hosts, genuine deficits and short spikes, valid zeros, failed scrapes, and missing/partial metadata. All passed; the monitoring Kustomization rendered successfully. These are offline rule tests and passive queries, with no synthetic cluster load or test emails.

Rollout verified through GitOps revision `19c7e013073586724e5054a77eb87ac00dd94379`. Argo's `kube-prometheus-stack` application was Synced/Healthy at the new revision; the chart remained 92.21.2. Prometheus loaded all 16 rules in the new group, all evaluated successfully, all four host observations were valid, and no positive memory was unmatched to metadata. The Prometheus container identity was unchanged; configuration reloaded without a restart.

At 2026-11-10T07:10:54.303131+00:00, neither memory alert was present in Prometheus or Alertmanager. The old request warning had stopped being produced and its cached Alertmanager entry expired normally, without a silence. Live estimated headroom was eva-1: 84.15 GiB, eva-2: 83.35 GiB, eva-3: 82.32 GiB, eva-4: 74.60 GiB.

The accompanying storage check found all 15 OSDs up/in and all 594 reported PGs active (586 clean, 8 backfilling). Ceph still reported `BLUESTORE_SLOW_OP_ALERT` on existing OSD 0, also observed before the new rule loaded. No recovery, OSD resource, or network setting was changed for this warning.

Rollback is a GitOps restoration/revert of the rule change from pre-change revision `13b3bc9`; this returns the known reservation-based warning. Temporary copied tooling and passive evaluation data were removed after verification; production rules and tests remain. Unrelated user edits were preserved.

### Post-rebalance deep scrub and trim (2026-11-10 UTC)

The owner requested recovery completion, then a full scrub, then SSD trim. This run is complete and its temporary resources have been retired; the following details record its execution. The dated [archived maintenance workflow](https://git.rcrumana.xyz/rcrumana/k8s-cluster/src/commit/e3a5d7dfe836a8778f8254e6faa83e368adb351a/cluster/platform/base/storage/rook-ceph/maintenance/2026-11-10/maintenance.py) implements that sequence as a one-shot GitOps Job, in a separate `ceph-post-rebalance-maintenance` Argo application. It does not change the Ceph cluster application's normal synchronization or the established network/recovery tuning.

At the 07:38 UTC diagnostic, all 15 OSDs were up/in and all 568 PGs active: 557 clean, ten remapped/backfilling, and one automatically deep-scrubbing. `BLUESTORE_SLOW_OP_ALERT` remained the only health warning. The falling PG count was traced to `cephfs-bulk`: its original 256 PGs were incrementally merging toward an autoscaler target of 64, with 223 still present and placement mapping at 212. Other pools' targets totaled 345, giving an eventual cluster total of 409 if targets remain unchanged. This is additional balancing, not removal of the pool's data. Neither this workflow nor the memory-alert change adjusted those targets. See [Ceph PG autoscaling](https://docs.ceph.com/en/tentacle/rados/operations/placement-groups/).

The workflow's gates and evidence are:

1. Wait for three consecutive clean observations, 20 seconds apart: all expected OSDs up/in, monitor quorum and manager present, every PG active/clean, no running scrub, **and every pool's PG count and placement count equal to their targets**. The target check prevents starting between incremental merge batches. Existing BlueStore slow-operation and overdue-scrub warnings are allowed; unrelated warnings block advancement and integrity errors halt it.
2. Queue every remaining PG through the native periodic `schedule-deep-scrub` command on its primary OSD. There is no coordinator concurrency cap; Ceph's configured `osd_max_scrubs=4` per OSD and normal reservation/recovery/scheduling rules govern execution. The original two-request coordinator cap was removed at the owner's direction, as recorded below. Verify every current PG's `last_deep_scrub_stamp` advances past the stage start; queue acceptance alone is not completion. Newly appearing PGs are included, and recovery pauses further scheduling. Wait for clean, idle PGs again before trimming. No repair command is issued.
3. For OSDs 0–14, one at a time, check Ceph's `osd ok-to-stop`, then temporarily add an allocator-aware offline maintenance init container to that OSD's **Recreate** Deployment. Rook's `ceph.rook.io/do-not-reconcile=true` label holds only that Deployment during the operation. A per-OSD `noout` flag prevents an unnecessary eviction during the check; preexisting flags are preserved. Identity, Rook ownership, Ceph image/version, node, and activation-layout checks precede any patch. Native exclusive device locking remains enabled.
4. After Rook's normal activation, verify OSD/cluster UUIDs and raw-device discard support, run **`ceph-bluestore-tool fsck`**, and proceed only if the metadata check succeeds. Then run **`ceph-bluestore-tool trim --yes-i-really-really-mean-it --bdev-enable-discard=true --bdev-async-discard-threads=0`** against that OSD's path. Each native command has a 30-minute limit plus a 60-second termination grace. The workflow rejects unexpected separate DB/WAL devices rather than silently omitting them. Whole-device `blkdiscard`, secure erase, filesystem `fstrim`, and OSD repair are not used.
5. Require both native success and a positive increase in the raw device's completed-discard and discarded-sector counters. Save a receipt, remove the temporary init/hold and owned `noout`, and wait for the OSD and all PGs to be clean before advancing. Removing the init causes a second normal OSD restart. If another OSD fails during maintenance, restore the current OSD and halt further work.

The offline step is necessary here: OSD 0's effective `bdev_enable_discard` was `false`, and the online daemon exposed no free-space trim command. A further Ceph 20.2.5 source check found that `trim_free_space()` prints completion even when `KernelDevice::try_discard()` returns without I/O because discard is disabled. Therefore the explicit **command-local** discard enable and block-layer evidence are required. This does not enable continuous discard for normal OSD operation. The native trim command itself requires a healthy allocator and an explicit confirmation flag, hence the preceding offline metadata check. References: [BlueStore tool manual](https://docs.ceph.com/en/tentacle/man/8/ceph-bluestore-tool/), [versioned native tool](https://github.com/ceph/ceph/blob/v20.2.5/src/os/bluestore/bluestore_tool.cc), [BlueStore trim](https://github.com/ceph/ceph/blob/v20.2.5/src/os/bluestore/BlueStore.cc), [discard implementation](https://github.com/ceph/ceph/blob/v20.2.5/src/blk/kernel/KernelDevice.cc), and [Rook's maintenance hold](https://github.com/rook/kubectl-rook-ceph/blob/master/pkg/maintenance/start_maintenance.go).

`rook-ceph/ceph-maintenance-20261110-state` retains the phase, progress, active OSD, failures, and per-OSD fsck/trim receipts. Argo ignores its `/data` and respects that exclusion on sync. The coordinator rejects concurrent checkpoint writers, and the Job waits for a previous Pod to terminate before replacement. Completed state prevents repetition. The 72-hour overall deadline and existing `KubeJobFailed` alert bound unattended work; a recorded error requires review rather than blindly proceeding to another disk.

The coordinator has a namespaced ServiceAccount permitting only reads of Pods, get/patch of its checkpoint, and get/patch of the 15 named OSD Deployments. It uses the existing mounted Ceph admin keyring without printing it. Cluster actions run inside this GitOps-deployed workflow; no mutating kubectl command is used. The maintenance worker inherits the OSD's existing device mounts and privileged 8 GiB init-container budget, so it does not increase the OSD Pod's effective memory request. The coordinator itself requests 128 MiB.

A failed worker writes a failure receipt and exits successfully **as an init container**, allowing the OSD to start; the coordinator treats that receipt as failure, restores normal configuration and stops the sequence. Each successful disk also retains a small `.post-rebalance-trim-20261110.json` receipt in its Rook OSD directory to avoid repeating the same trim after a coordinator restart. These receipts contain identities and counters, not credentials. Block-layer discard completion is the recorded result; it is not a secure-erasure certificate or additional logical pool capacity.

Historical observation commands (the one-off resources were retired after completion):

```sh
kubectl -n rook-ceph logs job/ceph-post-rebalance-20261110-r3 --tail=50
kubectl -n rook-ceph get configmap ceph-maintenance-20261110-r2-state -o jsonpath='{.data.state\.json}'
```

Cancellation is a GitOps change setting this Job's `spec.suspend: true`. Allow its termination handler to restore the active Deployment, then verify the checkpoint has no active OSD, all 15 OSDs are up/in, and no dated init/owned maintenance hold or flag remains before pruning the application. An API/node outage can prevent immediate cleanup; retain the checkpoint and reconcile that recorded OSD before resuming. Do not delete the checkpoint as a retry mechanism. Keep the completed Job and checkpoint until results are archived; no TTL or recurring Argo hook is configured.

Predeployment validation: all 15 live Deployment layouts passed the plan checks; read-only worker/device preflights passed on each Eva; 29 offline tests passed, including recovery/PG-merge gates, integrity failures, scrub completion, interrupted maintenance, concurrent-writer rejection, failed fsck, silent no-discard, partial I/O errors, successful discard receipts, and replay prevention. Both the maintenance and Argo-app Kustomizations rendered successfully. No synthetic network/storage load was generated for this work.

GitOps rollout verified at **2026-11-10 07:45 UTC**, revision `1b4508d6ddc85075555267c7f884ba5bfac7f575`: the parent `root` application was Synced/Healthy with a successful operation, and the separate maintenance application was Synced with the expected Progressing health for its Running Job. Pod `ceph-post-rebalance-20261110-nq7cf` was Running on Eva 4 with zero restarts. The live script exactly matched the repository (SHA-256 `45c469f02dea30a2fb776ea21c8ff388bb32e39b628e467f01eef98689807371`). Its durable checkpoint remained `waiting-recovery`; logs showed 562 active PGs, `cephfs-bulk` at 217 toward 64, and seven backfilling groups in the latest sample. All 15 OSD Deployments still had their normal init layout and no maintenance hold. **No requested scrub or trim had started at this verification**; the deployed Job will advance only when its gates pass. Temporary local source downloads, rendered manifests, diagnostic snapshots, and the isolated worktree were removed after recording the results.


### Morning maintenance retry: Python timestamp compatibility

The first Job failed at **2026-11-10 11:57:18 UTC (03:57 PST)**, after recovery/PG convergence allowed it to enter the deep-scrub stage at 11:56:39 UTC. It failed in the first `remaining()` calculation on `2026-11-09T07:18:51.462900+0000`. Ceph's image contains **Python 3.9.25**, whose `datetime.fromisoformat()` rejects the compact `+0000` offset; the newer workstation Python used for the original tests accepted it. The earlier read-only device preflights did not exercise this parser. This was a workflow/runtime validation error, rather than a Ceph recovery or integrity failure.

The failed checkpoint had no pending requests, no scrub-progress record, no active OSD, and no trim receipts. The code path failed before any explicit scrub request or disk maintenance. The morning audit found all 15 OSD Deployments ready, with no temporary trim init/maintenance hold, and no per-OSD flags left behind. Ceph reported **409 active/clean PGs**, no remapped groups or outstanding pool target changes, and only the existing `BLUESTORE_SLOW_OP_ALERT`.

The parser now uses explicit `strptime` formats with `%z` for offset handling, including timestamps with or without fractional seconds. Invalid or timezone-less values still halt the sequence. Failure reporting also preserves the original error instead of repeatedly nesting retry-refusal messages. The unchanged safety and sequencing logic remains in place.

The retry is a new immutable Job, **`ceph-post-rebalance-20261110-r2`**, deployed through GitOps. Its new checkpoint **`ceph-maintenance-20261110-r2-state`** carries the reviewed original run, FSID, deep-scrub phase, cutoff `1794311799.3510146`, and empty pending set, plus the original error/hash and review reason. The original checkpoint remains tracked and excluded from Argo data reconciliation as a forensic archive. RBAC moves checkpoint-write access to the retry's checkpoint. GitOps replaces the failed Job; no mutating kubectl command or direct checkpoint reset is used. The same disk receipt run identifier is retained.

Validation before retry: all **33 tests passed both locally and inside the deployed Ceph image's Python 3.9.25**, using in-memory test modules without container filesystem or cluster changes. All **818 live scrub/deep-scrub timestamps** for 409 PGs parsed, the actual cluster snapshot passed the clean gate, and 407 PGs still needed a deep scrub after the original cutoff. Two automatically completed deep scrubs were already eligible; this is not evidence that the failed Job requested any. The retry and parent-app Kustomizations rendered, and checkpoint identity/cutoff, archive retention, ignore rules, script reference and RBAC wiring were checked.

Retry rollout verified through GitOps revision `37f4f3d446f5bf0a93efbc3e81a6b44478dcf900` at **17:14 UTC**: root was Synced/Healthy, the maintenance application Synced/Progressing, and the retry Pod Running on Eva 4. Its live script matched SHA-256 `001d5b6bb703403f1aa2000f950f4be2533dfc1e5154712418f122c8584bce8e`. The original failure checkpoint remained byte-for-byte unchanged. Both active-checkpoint ignore rules were present in the live Application.

The retry had **one startup restart at 17:10:38 UTC**: Argo rewrote the new checkpoint during initial synchronization before the parent Application's new ignore rule had settled. The checkpoint's managed fields record `argocd-controller` writing data at that exact time; the coordinator's concurrent-writer guard refused further writes and exited. No OSD was offline. The restarted coordinator resumed after the ignore rule was installed; subsequent checkpoint updates were owned by `Python-urllib`, with no additional restart through 17:14 UTC. This initial synchronization race did not alter the archived failure or bypass the guard.

Live progress passed the former failure point: requested PGs `32.a` and `32.b` completed, and large data PGs `21.3f` and `21.3e` were actively deep-scrubbing. By 17:11:24 UTC the checkpoint showed **405 of 409 PGs remaining**: two qualifying automatic scrubs plus two completed requested scrubs. It continued recording both active requests through 17:13:55 UTC without error. All 15 OSDs remained up/in; no trim had started and no integrity error was reported. Completion of the whole deep-scrub/trim sequence is still pending; Running is not a completion claim.


### Remove the coordinator scrub cap

The owner rejected the coordinator's two-request cap and explicitly requested that the cluster's global scrub settings govern parallelism. That additional cap was an unnecessary restriction introduced by the workflow. The replacement coordinator, `ceph-post-rebalance-20261110-r3`, queues **all remaining PGs** and retains the same `ceph-maintenance-20261110-r2-state` checkpoint and original completion cutoff.

The native command matters: immediate operator `deep-scrub` requests bypass `osd_max_scrubs`, so simply issuing hundreds of those requests would not honor the requested policy. The updated workflow issues `ceph tell osd.<acting-primary> schedule-deep-scrub <pgid>` instead, using the installed daemon's verified command interface. This makes each PG due for a normal periodic deep scrub; Ceph controls concurrency and primary/replica reservations. The installed CLI's PG-tell syntax differs from the documentation, so the primary-OSD admin interface was verified directly. Current `osd_max_scrubs=4` is left unchanged. See [Ceph's distinction between forced and scheduled scrubs](https://docs.ceph.com/en/tentacle/rados/operations/placement-groups/) and the [versioned periodic-command implementation](https://github.com/ceph/ceph/blob/v20.2.5/src/osd/scrubber/pg_scrubber.cc).

The scheduling command backdates the PG's persistent scrub history to make it due. Therefore queued PGs are tracked until verified completion, without the former 30-minute requeue loop, which could repeatedly alter the order of a large native queue. Completed PGs and already active scrubs are skipped. There is no request-slot calculation based on active scrubs and no new rate limit.

GitOps replaces the old coordinator Job. The new coordinator waits until that exact previous Job UID and its running Pods have stopped before loading the shared checkpoint. It acknowledges only the expected SIGTERM handoff error, once, in the deep-scrub phase with no active OSD maintenance; unknown failures still require review. The handoff is recorded in the checkpoint. Only read access to the old named Job is added to RBAC. Existing native scrubs continue independently of the coordinator Pod, and the checkpoint's existing Argo ignore rules avoid creating another checkpoint synchronization race. The deep-scrub completion verification, integrity guards and subsequent one-OSD-at-a-time fsck/trim sequence remain unchanged.

Validation: **37 tests passed locally and in Ceph's Python 3.9.25 runtime**. Queue tests now require all 12 fixture PGs to be queued in one pass, and verify that two already active scrubs do not prevent six additional PGs from entering the native queue. Additional tests cover avoiding repeated requests, exclusive coordinator handoff, preserving the original cutoff, and refusal to clear integrity failures. Both Kustomizations rendered. This changes the maintenance coordinator only, without altering the established Ceph or network tuning.

Rollout verified at **2026-11-10 17:45 UTC**, GitOps revision `017d26325aaa9cc439b0534ba89c58b3abe355d0`. Root was Synced/Healthy; maintenance was Synced/Progressing. The replacement Pod was Running on Eva 4 with zero restarts and the live script matched SHA-256 `8fad47970a280099b49bd89ca058e197a5a1b89108f4bc2f698bf12b8defa222`. The old coordinator was gone before the new one loaded the checkpoint; the recorded handoff required no error acknowledgement. The original cutoff `1794311799.3510146` was unchanged.

The complete enqueue pass finished at 17:44:05 UTC. A subsequent live audit found **34 PGs verified, 375 remaining, 60 in the deep-scrub state**, and **zero remaining PGs neither queued nor already scrubbing**. The checkpoint recorded no error. OSD 0's native reservation report showed `scrubs_local: 4`, `osd_max_scrubs: 4`, and its remote reservation limit also 4; the native limits were retained. All 15 OSDs remained up/in, all PGs active/clean (with scrub flags where applicable), and the existing BlueStore slow-operation warning was the only health warning in the sampled status. No trim had started. Temporary source downloads, rendered manifests, validation snapshots and the isolated worktree were removed after recording verification.


### Final result and retirement

The full sequence finished at **2026-11-10 21:24:57 UTC (13:24:57 PST)**. All **409 PGs** passed the post-recovery deep-scrub verification by 20:02:32 UTC, then **all 15 OSDs** passed an offline BlueStore metadata check and allocator-aware trim. Every disk produced a successful receipt with positive completed-discard and discarded-sector counters. The final checkpoint had phase `complete`, no error, no active OSD and no pending scrub requests.

|OSD|Node|Verified discarded TB (decimal)|Completed discard operations|
|---|---|---:|---:|
|0|eva-1|1.474|146,954|
|1|eva-1|1.463|83,010|
|2|eva-2|1.449|171,248|
|3|eva-2|1.484|142,585|
|4|eva-3|1.444|193,682|
|5|eva-3|2.846|310,874|
|6|eva-1|2.696|405,992|
|7|eva-2|2.849|352,024|
|8|eva-3|1.456|203,671|
|9|eva-1|2.921|330,224|
|10|eva-2|2.693|324,822|
|11|eva-4|2.948|44,345|
|12|eva-3|2.922|252,568|
|13|eva-4|2.845|27,596|
|14|eva-4|1.226|17,555|

Total verified block-layer discard: **32,715,972,009,984 bytes (32.716 TB)** across **3,007,150 completed discard operations**. These are free extents reported to the SSDs, not an increase in logical cluster capacity or a secure-erasure certificate. The checkpoint's per-OSD results were archived in this table before deleting temporary state.

The pre-cleanup audit at 2026-11-11 02:21 UTC found **HEALTH_OK**, **15/15 OSDs up/in**, and **409 active/clean PGs**, with all pool counts at their targets. Every OSD Deployment had its normal four init containers, no dated trim init and no `do-not-reconcile` maintenance hold. No per-OSD `noout` or other temporary flags remained.

At the owner's request, GitOps retires the completed coordinator, both checkpoint ConfigMaps, script ConfigMap, ServiceAccount, Role and RoleBinding. Four brief node-pinned cleanup Jobs remove only this run's exact `.post-rebalance-trim-20261110.json` receipts (and matching `.next` files if present) from the 15 verified OSD directories. They run as Ceph UID/GID 167, without privileges, device mounts, credentials or API tokens. Directory and receipt identities must match the completed run before a file is unlinked. Five local boundary checks cover valid deletion, missing receipts, wrong directory identity, wrong receipt identity and symlink rejection. Drive data and production Ceph configuration are outside this cleanup.

After receipt deletion is verified, the cleanup Jobs, script, maintenance Application, dated workflow directory and its dedicated tests are removed as well. The working implementation and its 37 passing runtime tests remain in Git history at `e3a5d7dfe836a8778f8254e6faa83e368adb351a`; this document is the retained operational record. The existing network policy, Ceph settings, enrolled disks and shared Ceph credentials remain in service.


Receipt cleanup was verified through GitOps revision `748cf2ba17e17d29b72a2c4b4b8c63f7acf0af76`: all four cleanup Jobs completed successfully in 3–4 seconds without restarts, their logs confirmed deletion of exactly 15 receipt files, and independent read-only searches found no receipt or partial receipt on any Eva. The old coordinator, both checkpoints and its ServiceAccount/RBAC were absent. The maintenance Application and remaining cleanup resources were then removed from GitOps, along with the dated one-off source and tests. No OSD restart or disk operation was needed for receipt cleanup.

Final retirement verified at **2026-11-11 02:37 UTC**, revision `673138dbe62d6c78008942f6b28520f48acdac8f`: the maintenance Application was absent, no task-owned Jobs, Pods, ConfigMaps, ServiceAccounts, Roles or RoleBindings remained, and root was Synced/Healthy with a successful operation. The production Ceph check remained **HEALTH_OK**, **15 OSDs up/in**, and **409 active/clean PGs**. Both the parent-app and production Ceph Kustomizations rendered after retirement. Local task snapshots, rendered manifests, bytecode and the isolated worktree were removed at close; unrelated user changes and worktrees were preserved. This Markdown file and Git history are the retained record, with no maintenance process left to repeat the work.
