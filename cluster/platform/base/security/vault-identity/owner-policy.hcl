# Routine human administration: application secrets and configuration visibility.
# Recovery/root tokens remain necessary for seal, auth-backend and policy changes.
path "kv/data/apps/*" {
  capabilities = ["create", "read", "update", "delete", "patch"]
}
path "kv/metadata" {
  capabilities = ["list"]
}
path "kv/metadata/*" {
  capabilities = ["read", "list"]
}
path "sys/mounts" {
  capabilities = ["read"]
}
path "sys/mounts/*" {
  capabilities = ["read"]
}
path "sys/auth" {
  capabilities = ["read"]
}
path "sys/health" {
  capabilities = ["read"]
}
path "sys/leader" {
  capabilities = ["read"]
}
