// Adapt the published Huly v0.7.426 bundle. Keeping the same line count
// preserves the upstream source map for the unmodified application.
const assert = require('node:assert/strict')
const crypto = require('node:crypto')
const fs = require('node:fs')

const path = process.argv[2]
const original = fs.readFileSync(path, 'utf8')
assert.equal(crypto.createHash('sha256').update(original).digest('hex'),
  'e3fe62e2783ab487fa2d1bb866af060992c809ba68c20d348d8bb7bedb908d19',
  'Revalidate the adapter before changing the upstream fulltext image')

const start = original.indexOf('// ../../foundations/server/packages/elastic/lib/adapter.js')
const end = original.indexOf('// ../../foundations/server/packages/elastic/lib/index.js', start)
assert(start >= 0 && end > start)
const adapter = original.slice(start, end)
const mappingType = /^([ \t]*)type: "_doc",$/gm
assert.equal(Array.from(adapter.matchAll(mappingType)).length, 7)
assert(adapter.includes('var import_elasticsearch = require_elasticsearch();'))
assert(adapter.includes('pipeline: "attachment",'))
const updated = adapter
  .replace('var import_elasticsearch = require_elasticsearch();',
    'var import_elasticsearch = require("@opensearch-project/opensearch");')
  .replace(mappingType, '')
  .replace('pipeline: "attachment",', 'pipeline: "huly-attachment",')
fs.writeFileSync(path, original.slice(0, start) + updated + original.slice(end))
