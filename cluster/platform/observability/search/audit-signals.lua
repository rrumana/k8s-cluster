-- Keep alert labels small. Object names and the audit ID stay in the audit index.
local protected = {argocd = true, security = true, identity = true}
local argo_readers = {}
for _, name in ipairs({"application-controller", "server", "applicationset-controller", "dex-server", "notifications-controller"}) do
    argo_readers["system:serviceaccount:argocd:argocd-" .. name] = true
end
local function expected_reader(actor, ns)
    return (ns == "argocd" and argo_readers[actor])
        or actor == "system:serviceaccount:argocd:argocd-application-controller"
        or actor == "system:serviceaccount:security:external-secrets"
        or (ns == "security" and actor == "system:serviceaccount:security:external-secrets-cert-controller")
        or actor == "system:serviceaccount:kube-system:generic-garbage-collector"
end

-- Match the exact read-only request made by the node auto-unseal timer.
-- Never put the URI or command arguments in exported labels.
local health_command = {"wget", "-qO-", "-T", "6",
    "http://127.0.0.1:8200/v1/sys/health?standbyok=true&sealedcode=200&uninitcode=200"}
local function vault_health_probe(event, ref)
    if event.impersonatedUser or not (ref.name or ""):match("^vault%-app%-replicated%-[012]$") then return false end
    local path, query = (event.requestURI or ""):match("^([^?]+)%?(.+)$")
    if path ~= "/api/v1/namespaces/security/pods/" .. ref.name .. "/exec" then return false end
    local count, container = 0, false
    for param in query:gmatch("[^&]+") do
        local key, value = param:match("^([^=]+)=(.*)$")
        if key == "command" then
            count = count + 1
            value = value:gsub("%%(%x%x)", function(hex) return string.char(tonumber(hex, 16)) end)
            if value ~= health_command[count] then return false end
        elseif key == "container" and value == "vault" and not container then
            container = true
        elseif not ((key == "stderr" or key == "stdout") and value == "true") then
            return false
        end
    end
    return container and count == #health_command
end

function classify(tag, ts, event)
    local ref = event.objectRef or {}
    local actor = (event.impersonatedUser or event.user or {}).username or ""
    local code = tonumber((event.responseStatus or {}).code)
    if not code or actor == "" or event.stage == "RequestReceived" then return 0, ts, event end
    local ns, resource, verb = ref.namespace or "cluster", ref.resource or "", event.verb
    local denied = code == 401 or code == 403
    local signal
    if protected[ns] and resource == "secrets" and actor:match("^system:serviceaccount:")
        and (verb == "get" or verb == "list" or verb == "watch")
        and (denied or not expected_reader(actor, ns)) then
        signal = "workload_secret_read"
    elseif protected[ns] and (ref.subresource == "exec" or ref.subresource == "attach" or ref.subresource == "portforward") then
        signal = "interactive_pod_access"
        if ns == "security" and resource == "pods" and ref.subresource == "exec" and verb == "get"
            and code == 101 and actor == "kubernetes-admin" and vault_health_probe(event, ref) then
            signal = "vault_health_probe"
        end
    elseif protected[ns] and ref.subresource == "token" and (denied or not actor:match("^system:node:")) then
        if not denied and actor == "system:serviceaccount:security:external-secrets"
            and ns == "security" and ref.name == "external-secrets" then return 0, ts, event end
        signal = "service_account_token_request"
    elseif (resource == "clusterrolebindings" or (protected[ns] and resource == "rolebindings"))
        and (verb == "create" or verb == "update" or verb == "patch" or verb == "delete") then
        if code == 404 and verb == "delete" then return 0, ts, event end
        signal = "rbac_binding_change"
    end
    if not signal then return 0, ts, event end
    local y,m,d,h,min,s = (event.stageTimestamp or ""):match("^(%d+)-(%d+)-(%d+)T(%d+):(%d+):(%d+)")
    if not y then return 0, ts, event end
    event.signal_time = os.time({year=y, month=m, day=d, hour=h, min=min, sec=s})
    event.signal_kind = signal
    event.signal_actor = actor
    event.signal_namespace = ns
    event.signal_action = verb .. "/" .. (ref.subresource or resource)
    event.signal_result = tostring(code)
    return 2, ts, event
end
