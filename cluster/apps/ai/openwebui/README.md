# Open WebUI migration ordering

Normal full-application Argo syncs run an image-aware guard at Sync wave -5,
the single database migration Job at wave 0, then the application Deployment
at wave 10. The guard uses the same pinned upstream image as the application;
Renovate must update every image reference together.

When the image is unchanged and all matching pods use that image, the guard
does nothing. Configuration-only syncs keep the existing application running.
On a changed image, including old pods remaining from a prior rollout, it
scales only `ai/openwebui` to zero and waits for every matching pod, including
terminating pods, to disappear. The migration then runs once, and the later
Deployment wave resumes the declared replicas. A failed guard or migration
stops the sync. After quiescing, it leaves the application stopped until the
failure is resolved; automatically resuming an old binary against a changed
schema would be unsafe.

The guard is a Sync hook rather than PreSync so its dedicated account, RBAC
and ConfigMap exist on first installation. Its account can read pods and the
named Deployment and patch only that Deployment's scale subresource. The
application account receives no Kubernetes API permission. Behavioral checks:

```sh
python3 scripts/test-openwebui-migration-guard.py
```

Version changes can therefore cause a deliberate application outage. This
barrier does not create backups, prove schema compatibility or make a migration
reversible. Take and verify independent database backups, rehearse major
updates and schedule the interruption before approving the change. Use a full
application sync; selective resource syncs skip hooks and this ordering.
