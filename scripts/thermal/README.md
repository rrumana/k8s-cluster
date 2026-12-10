# LAB-32 · Six-node thermal and power qualification

Run after the final cooling hardware, chassis panels, rack placement and fan settings are installed. Operate from a workstation outside the PDU and test circuit. Budget time for preparation, staged ramp, one full hour at combined load, cooldown and service restoration. Use the same ambient conditions and settings when comparing runs.

## Electrical boundary

The wall meter measures the PDU input. Verify that it feeds all six machines, including both Sparks, and document switches, UPS losses or other devices included in the reading. Identify other loads on the 15 A branch, including intermittent loads. Remove them or reserve a conservative upper bound for their current. Unknown remaining load makes branch headroom inconclusive.

The controller imposes a conservative **12 A planning ceiling** on the combined PDU stop limit and other-load reserve. This is an operating choice for always-on equipment. For example, reserving 2 A elsewhere allows a PDU stop of at most 10 A. Use the lower limit if the plug meter, receptacle, PDU, UPS, or any cable has a lower rating. Enter a separate watt stop within all equipment ratings. Verify the meter displays real watts, RMS amps and AC volts before starting. A watt-only display cannot establish breaker headroom. Watts divided by nominal volts can understate current.

Watch the meter continuously. Press Ctrl-C in the controller terminal immediately at a stop limit, on an unstable reading, UPS overload, abnormal fan noise, hot plug, odor, or hardware alarm. The software sees manual entries only. It cannot detect a fast transient or protect the branch. Avoid testing by tripping the breaker. One passing hour establishes a measured envelope at the recorded ambient, workload and shared load. Startup inrush after an outage, other seasons, simultaneous appliance starts and heavier instruction mixes remain separate conditions. [Eaton on continuous load and breaker ratings](https://www.eaton.com/content/dam/eaton/products/electrical-circuit-protection/molded-case-circuit-breakers/eaton-mccb-100-percent-rating-application-note-ap01200008e-en-us.pdf)

## Window preparation

1. Record the Git revisions, desired replica counts, CronJob schedules, original cordon state, model/fan settings and a working recovery path from the external workstation. Keep the runbook and restoration revision locally. Set the maintenance window before making permanent declarative changes.
2. Reboot **one node at a time** for tuning. Confirm the node is Ready and the cluster has quorum, 16 OSDs up/in and clean PGs before continuing. Perform all reboots before spinning up test clients.
3. Through GitOps, stop external intake and background writers, pause scheduled jobs and autoscalers, stop application clients and both TensorFold ranks, then shut down databases using their operators’ supported clean shutdown/hibernation. Flush pending work and disconnect external NFS/Ceph clients. Avoid scaling operator-generated children behind the operator. Record the exceptions you actually need. A generic drain of all six nodes can evict the storage or control services needed to recover. Keep the API, etcd quorum, DNS/networking, Ceph MON/MGR/OSDs, Rook toolbox, SSH and GitOps recovery path available. If Gitea is paused, arrange and test its bootstrap/restore path first. Health checks below remain live through the window.
4. From the repo root, use these read-only checks. `preflight` reads all six nodes, compiles the Radeon compute shader without dispatch, checks CUDA libraries, and maps the 16 OSDs. A thermal stop at idle requires investigation before applying load.

   ```sh
   Q=./scripts/thermal/qualify.py
   WORK="$HOME/thermal-lab32-$(date +%Y%m%d-%H%M%S)"
   mkdir -m 700 "$WORK"
   "$Q" preflight
   "$Q" inventory > "$WORK/candidate-owners"
   ```

   Review candidate owners and verify every remaining workload is an intended dependency or a documented exception. Save the reviewed list as `$WORK/approved-owners`. The controller rejects newly observed unapproved owners, including pending workloads. It cannot verify database flushes, external writers, or that an approved process is idle. Check these separately.
5. Use the random namespace printed by a passing preflight. Prepare **only in the window**, preferably before the final idle baseline, and allow time for Ceph to settle. Preparation writes 64 GiB of synthetic incompressible data in the named scratch namespace of the replicated pool. It requires at least 256 GiB logical pool headroom and refuses an occupied namespace. Use one operator per namespace; record the namespace even if preparation is interrupted.

   ```sh
   NS=lab32-...   # paste the complete UUID namespace
   "$Q" prepare "$NS" --confirm-scratch
   "$Q" preflight
   ```

## Run and observe

In a second terminal on the observer workstation, set `Q` and `WORK` to the same paths. Enter a baseline reading, a new reading **at least 15 seconds after each stage starts**, and a reading at least once a minute throughout the soak. Record the highest observed reading immediately and separately note the meter's peak-hold readings and timestamps if available. Use concurrent W/A/V readings; peaks from different times must be labeled separately.

```sh
while read -r -p 'Measured watts amps volts: ' W A V; do
  "$Q" meter "$WORK/meter.json" --watts "$W" --amps "$A" --volts "$V"
done
```

In the controller terminal, set the variables below to the **actual** PDU watt stop, PDU amp stop, reserved non-PDU amps, measured inlet temperature and a meaningful minimum sustained physical read rate per OSD in MiB/s. For example, a 100 MiB/s per-drive target requires at least 1,600 MiB/s across the 16 devices. Choose the floor before the run and record why. The readers themselves run unrestricted.

```sh
"$Q" run "$NS" --allowlist "$WORK/approved-owners" --meter "$WORK/meter.json" \
  --out "$WORK/soak" --max-watts "$PDU_WATT_STOP" --max-amps "$PDU_AMP_STOP" \
  --other-amps "$OTHER_BRANCH_AMP_RESERVE" --ambient "$INLET_C" \
  --disk-mib-s "$MIN_MIB_PER_OSD" --notes "$HARDWARE_AND_METER_NOTES" --confirm-window
```

The load is temporary. SSH starts one low-priority CPU hashing worker per allowed logical CPU. A headless GLES compute shader loads each Eva Radeon 610M; cuBLAS SGEMM loads each Spark GB10. These host workers also work with nodes cordoned. Allocation of a GPU time slice alone is insufficient evidence of load.

The Ceph client ramps to four outstanding random 4 MiB reads of the prepared objects. This bounds memory in the toolbox, which has a 256 MiB limit. To prevent a cache or the toolbox network link from hiding a cold drive, the controller also stages one sequential direct reader per OSD, four drives per step. Each reader validates the running OSD's block symlink against Ceph metadata, opens it **read-only with direct I/O**, and discards the data. No raw writes, filesystem mounts or customer-object scans are used. Actual per-device read throughput is sampled independently from Linux block counters.

The first full qualifying sample starts the 3,600-second timer. The controller requires every measured logical CPU and each GPU to reach at least 95% utilization, continued client reads, and each OSD drive above the chosen rate for at least 95% of measured soak time. A coverage gap over 30 seconds ends the test. Every node's least-busy CPU and its GPU must reach 99% at least once during the soak. Sampling targets five seconds. Six node leases, sixteen OSD-reader leases and the client lease expire after 25 seconds without instructions; child loads have independent time bounds. A disconnect or Ctrl-C makes the run incomplete.

Temperature stops are 95°C for Eva CPU/Spark ACPI zones, 85°C for GPU, 70°C for composite SSD temperature and 85°C for other hwmon sensors, including secondary SSD sensors. These are conservative **test stops**, not universal vendor thermal ratings. Inspect lower equipment-specific limits before running; lower the constants in version control when necessary. Hardware critical/emergency indicators and NVIDIA thermal-slowdown flags also stop the run. The script records available CPU clocks and sensor readings. Inspect fan motion, PSU/PDU, connector temperatures and uninstrumented components separately. If cooling failure, throttling or power sag is observed, stop and record the stage even if a sensor threshold has not fired.

## Restore and report

1. Confirm every worker acknowledged stop. On missing acknowledgements, verify the LAB-32 processes on the relevant host or OSD/toolbox container have exited before restoring workloads. Investigate any device errors, thermal throttling, resets, or slow I/O reported by kernel/Ceph logs during the window. If a breaker operated, end the run and investigate before restoring power.
2. When Ceph is healthy, log two minutes of unloaded sensor readings and remove the named scratch objects. Cleanup also works on an interrupted preparation with the original UUID.

   ```sh
   "$Q" cooldown "$WORK/cooldown.jsonl"
   "$Q" cleanup "$NS" --confirm-scratch
   kubectl -n rook-ceph exec deploy/rook-ceph-tools -- ceph -s
   kubectl get nodes
   ```
3. Restore original node scheduling, databases, applications and ingress through the recorded GitOps plan, then resume jobs/autoscaling. Verify database readiness, Ceph quorum and clean PGs, Argo sync, SSO, a representative application read, and actual inference. Check that all original enabled schedules and replica counts are restored.
4. Attach `plan.json`, `samples.jsonl`, `summary.json`, cooldown readings and operator notes to LAB-32. Record peak observed and sustained PDU W/A, branch-load reserve, worst node and sensor, per-drive throughput, utilization coverage, and whether temperatures plateaued near the end. Compare baseline/soak clocks and investigate sustained declines. If the meter hit a limit, record the highest completed stage and first limiting observation. Grant operational sign-off only after the meter, thermal trend, service restoration and error-log review. The automatic result alone cannot certify breaker protection, unmeasured hotspots or an absolute hardware maximum.

### Thermal-only window

Use the same window preparation, scratch namespace, reviewed allowlist, staged load and restoration procedure. For temperature characterization without electrical measurements, run the controller directly without the meter-entry terminal.

```sh
"$Q" run "$NS" --thermal-only --allowlist "$WORK/approved-owners" \
  --out "$WORK/soak" --disk-mib-s "$MIN_MIB_PER_OSD" \
  --notes "$HARDWARE_NOTES" --confirm-window
```

Ambient temperature is optional in this mode. The result records temperature, utilization and storage coverage. Electrical peaks are null and breaker headroom remains unassessed.
