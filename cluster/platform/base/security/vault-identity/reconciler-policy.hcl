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
