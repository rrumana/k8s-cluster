# Bootstrap this narrowly scoped role from the independently held recovery token.
path "sys/auth" {
  capabilities = ["read"]
}
path "sys/auth/oidc" {
  capabilities = ["create", "read", "update", "sudo"]
}
path "sys/auth/oidc/tune" {
  capabilities = ["read", "update", "sudo"]
}
path "auth/oidc/config" {
  capabilities = ["create", "read", "update"]
}
path "auth/oidc/role/homelab-owner" {
  capabilities = ["create", "read", "update"]
}
path "sys/policies/acl/homelab-owner" {
  capabilities = ["create", "read", "update"]
}
path "sys/audit" {
  capabilities = ["read", "sudo"]
}
# Permit only the private file backend. No authority to remove an audit device.
path "sys/audit/private" {
  capabilities = ["create", "update", "sudo"]
  required_parameters = ["type", "options"]
  allowed_parameters = {
    "type" = ["file"]
    "options" = [{ "file_path" = "/vault/audit/audit.log", "mode" = "0600", "log_raw" = "false" }]
  }
}
