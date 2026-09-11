import test from 'node:test';
import assert from 'node:assert/strict';
import {records,expected,messages,check,sizeFixture} from './long-fixture.mjs';
test('latest revision differs from last occurrence; total independently recomputed',()=>{
  const latest={};for(const r of records)if(!latest[r.id]||r.revision>latest[r.id].revision)latest[r.id]=r;
  const amounts=Object.fromEntries(Object.entries(latest).map(([id,r])=>[id,r.amount]));
  assert.deepEqual(amounts,expected.amounts);
  assert.equal(Object.values(amounts).reduce((a,b)=>a+b,0),expected.total);
  assert.equal(check(JSON.stringify(expected),'stop'),true);
  assert.equal(check(JSON.stringify(expected),'length'),false);
});
test('records are spread across filler and sizing stays below cap',async()=>{
  const m=messages(9000,'test')[1].content;
  assert.equal((m.match(/PROJECT_RECORD/g)||[]).length,8);
  const fixture=await sizeFixture(async ms=>Math.ceil(ms[1].content.length/4),10000,'test');
  assert.ok(fixture.tokens<=10000&&fixture.tokens>=9872);
  assert.throws(()=>messages(1,'bad/tag'));
});
