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
