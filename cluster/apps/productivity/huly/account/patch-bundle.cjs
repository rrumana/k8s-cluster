// Huly v0.7.426 uses the same signup flag for email/password registration
// and a new OIDC subject. Keep first-time Authentik provisioning available
// while removing the local account entry points from the server RPC table.
const assert = require('node:assert/strict')
const crypto = require('node:crypto')
const fs = require('node:fs')

const path = process.argv[2]
const source = fs.readFileSync(path, 'utf8')
assert.equal(crypto.createHash('sha256').update(source).digest('hex'),
  '51d3d616eda985226034c61c7825ca12381774761e4394ee31581d4b85f216d9',
  'Review authentication methods when updating Huly')
const registration = 'const methods = (0, import_account.getMethods)(hasSignUp);'
assert.equal(source.split(registration).length, 2)
const localMethods = [
  'login', 'loginOtp', 'loginAsGuest', 'validateOtp', 'join', 'signUpJoin',
  'changePassword', 'requestPasswordSetup', 'requestPasswordReset', 'restorePassword',
  'checkAutoJoin', 'exchangeGuestToken', 'addEmailSocialId'
]
const replacement = 'const methods = (0, import_account.getMethods)(false);' +
  ' for (const local of ' + JSON.stringify(localMethods) + ') delete methods[local];'
fs.writeFileSync(path, source.replace(registration, replacement))
