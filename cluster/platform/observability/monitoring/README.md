# Monitoring

The stack uses kube-prometheus-stack 92.21.2, Prometheus Operator 0.94.2,
Prometheus 3.16.0, Alertmanager 0.34.2 and Grafana 13.3.0. Images are mirrored
before rollout. The BusyBox ownership helper is digest pinned because its
upstream version tag changed contents; the previous mirror tag is retained.

Before the Grafana 12-to-13 upgrade, Grafana was stopped and a full snapshot
archive was copied to the personal PC. The isolated restore/migration passed
SQLite integrity and original entity-ID checks. Production retains its PVC,
admin Secret, user password hash and provisioned data-source credential Secret.
An administrator may have changed the login password since initial bootstrap;
the chart's admin Secret is not proof that its password still permits login.

The Prometheus Operator CRDs were backed up and updated before its rollout.
The chart now creates a service-account token Secret for authenticated
control-plane scraping. Verify all three API servers, all six kubelets and
all six node exporters after an upgrade, including historical-data queries.

## Spark CPU-frequency collector

The node exporter 1.12.1 goroutine dump on both Sparks showed `SystemCpufreq`
waiting indefinitely. Other collectors returned normally; excluding `cpufreq`
made the complete response return in approximately 0.1 seconds.

The chart's ServiceMonitor drops both Sparks, while `spark-node-exporters` selects
only those two nodes and passes `exclude[]=cpufreq`. Both retain the existing
`node-exporter` job label and normal target labels. This preserves their other
host metrics and keeps CPU-frequency metrics on all four Evas.
Re-test this exception after a Spark kernel or exporter fix before removing
both complementary target filters together. Do not merely increase the scrape
timeout or discard the whole node's metrics.
