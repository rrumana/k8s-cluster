// Run inside the transactor during operator setup. Use the Huly tool identity
// for the membership transaction. The listener only receives its member token.
const { createHmac, randomUUID } = require('node:crypto')

async function grantProjects(workspace, bot) {
  const system = '1749089e-22e6-48de-af4e-165e18fbd2f9'
  const encode = value => Buffer.from(JSON.stringify(value)).toString('base64url')
  const claims = { account: system, workspace, extra: { service: 'tool' }, exp: Math.floor(Date.now() / 1000) + 60 }
  const data = encode({ typ: 'JWT', alg: 'HS256' }) + '.' + encode(claims)
  const token = data + '.' + createHmac('sha256', process.env.SERVER_SECRET).update(data).digest('base64url')
  const headers = { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' }
  async function call(method, body) {
    const res = await fetch('http://localhost:3333/api/v1/' + method + '/' + workspace, {
      headers, method: body ? 'POST' : 'GET', body: body && JSON.stringify(body), signal: AbortSignal.timeout(10000)
    })
    if (!res.ok) throw Error('Huly returned HTTP ' + res.status)
    const result = await res.json()
    if (result?.error) throw Error('Huly rejected the membership request')
    return result
  }
  const projectClass = 'tracker:class:Project'
  async function project(identifier, name, isPrivate) {
    const result = await call('find-all', { _class: projectClass, query: { identifier }, options: { limit: 2 } })
    const projects = result.value ?? result
    if (projects.length !== 1 || projects[0].name !== name || projects[0].private !== isPrivate) {
      throw Error('Unexpected project or visibility for ' + identifier)
    }
    return projects[0]
  }
  const author = (await call('account')).primarySocialId
  // Public projects can be discovered by workspace users, but their issues
  // and activity require project membership too.
  for (const spec of [
    ['LAB', 'Homelab Platform', false],
    ['PORT', 'Portfolio Website', true],
    ['GOL', 'Reverse Game of Life', false]
  ]) {
    const target = await project(...spec)
    if (target.members.includes(bot)) continue
    const common = { space: 'core:space:Tx', modifiedBy: author, modifiedOn: Date.now() }
    const update = { ...common, _id: randomUUID(), _class: 'core:class:TxUpdateDoc', objectClass: projectClass,
      objectId: target._id, objectSpace: target.space, operations: { $push: { members: bot } } }
    await call('tx', { ...common, _id: randomUUID(), _class: 'core:class:TxApplyIf', objectSpace: 'core:space:Tx',
      scope: 'huly-gitea-project-membership', match: [], notMatch: [{ _class: projectClass, query: { _id: target._id, members: bot } }],
      txes: [update], notify: true })
    if (!(await project(...spec)).members.includes(bot)) throw Error('Huly did not persist membership')
  }
}

grantProjects(...process.argv.slice(2)).catch(err => { console.error(err.message); process.exitCode = 1 })
