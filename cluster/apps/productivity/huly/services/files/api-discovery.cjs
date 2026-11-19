const http = require('node:http')

const origin = 'https://' + process.env.API_HOST
const rpcMethods = new Set([
  'selectWorkspace', 'getWorkspaceInfo', 'getUserWorkspaces', 'getWorkspaceMembers',
  'getPerson', 'getPersonInfo', 'getSocialIds', 'getUserProfile', 'getRegionInfo'
])

function reply(res, status, value) {
  res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' })
  res.end(JSON.stringify(value))
}

async function handle(req, res) {
  const timeout = AbortSignal.timeout(15000)
  if (req.method === 'GET' && req.url === '/config.json') {
    const upstream = await fetch('http://127.0.0.1:8080/config.json', { signal: timeout })
    if (!upstream.ok) return reply(res, 502, { error: 'Huly discovery unavailable' })
    const { FILES_URL, UPLOAD_URL } = await upstream.json()
    return reply(res, 200, { ACCOUNTS_URL: origin + '/accounts', COLLABORATOR_URL: origin, FILES_URL, UPLOAD_URL })
  }

  if (req.method !== 'POST' || req.url !== '/accounts') return reply(res, 404, {})
  if (!/^Bearer \S+$/i.test(req.headers.authorization ?? '')) return reply(res, 401, {})

  const chunks = []
  let size = 0
  for await (const chunk of req) {
    size += chunk.length
    if (size > 65536) return reply(res, 413, {})
    chunks.push(chunk)
  }
  let rpc
  try {
    rpc = JSON.parse(Buffer.concat(chunks))
  } catch {
    return reply(res, 400, {})
  }
  if (!rpcMethods.has(rpc?.method)) return reply(res, 403, {})

  const upstream = await fetch('http://huly-account:3000/', {
    method: 'POST',
    headers: { authorization: req.headers.authorization, 'content-type': 'application/json' },
    body: JSON.stringify({ method: rpc.method, params: rpc.params }),
    signal: timeout,
    redirect: 'error'
  })
  const data = await upstream.json()
  // Huly authenticates the credential and issues the workspace token. Only its
  // advertised service addresses differ for clients on the private ingress.
  if (rpc.method === 'selectWorkspace' && data.result?.endpoint) {
    data.result.endpoint = 'wss://' + process.env.API_HOST
    if (data.result.collaboratorEndpoint) data.result.collaboratorEndpoint = origin
  }
  reply(res, upstream.status, data)
}

http.createServer({ requestTimeout: 15000 }, (req, res) => {
  handle(req, res).catch(() => reply(res, 502, { error: 'Huly upstream unavailable' }))
}).listen(8081)
