import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import fs from 'node:fs';
import {profile,validate,stream} from './run.mjs';

test('profiles distinguish reasoning cap from total completion cap',()=>{
  assert.equal(profile('off').chat_template_kwargs.enable_thinking,false);
  assert.equal(profile('low').reasoning_effort,'low');
  assert.equal(profile('budget-512').thinking_token_budget,512);
  assert.equal(profile('budget-512').max_tokens,undefined);
  assert.equal(profile('high','qwen').reasoning_effort,'xhigh');
  assert.equal(profile('budget-2048','qwen').chat_template_kwargs.reasoning_effort,'xhigh');
  assert.equal(profile('budget-0').thinking_token_budget,0);
  assert.throws(()=>profile('budget--1'));
});
test('corpus contains eight unique fixed tasks and four exact JSON answers',()=>{
  const corpus=JSON.parse(fs.readFileSync(new URL('./corpus.json',import.meta.url)));
  assert.equal(corpus.cases.length,8);
  assert.equal(new Set(corpus.cases.map(c=>c.id)).size,8);
  assert.equal(corpus.cases.filter(c=>c.kind==='json').length,4);
  for(const c of corpus.cases.filter(c=>c.kind==='json')) {
    assert.equal(validate(c,JSON.stringify(c.expected),'stop').exact_pass,true);
    assert.equal(validate(c,'```json\n'+JSON.stringify(c.expected)+'\n```','stop').exact_pass,false);
    assert.equal(validate(c,'{}','length').truncated,true);
    assert.equal(validate(c,JSON.stringify(c.expected),'length').exact_pass,false);
  }
});
test('expected schedules and placements independently satisfy constraints',()=>{
  const corpus=JSON.parse(fs.readFileSync(new URL('./corpus.json',import.meta.url)));
  const schedule=corpus.cases.find(c=>c.id==='json-schedule').expected;
  const durations={A:3,B:2,C:4,D:2,E:1}, deps={A:[],B:[],C:['A'],D:['A','B'],E:['C','D']};
  const jobs=Object.fromEntries(schedule.schedule.map(j=>[j.job,j]));
  for(const j of schedule.schedule){
    assert.equal(j.end-j.start,durations[j.job]);
    for(const d of deps[j.job])assert.ok(j.start>=jobs[d].end);
    for(const other of schedule.schedule.filter(o=>o.worker===j.worker&&o.job!==j.job))assert.ok(j.end<=other.start||other.end<=j.start);
  }
  assert.equal(Math.max(...schedule.schedule.map(j=>j.end)),schedule.makespan_minutes);
  assert.equal(schedule.critical_path.reduce((n,id)=>n+durations[id],0),schedule.makespan_minutes);
  const placement=corpus.cases.find(c=>c.id==='json-placement').expected;
  const sizes={'api-a':6,'api-b':6,indexer:14,encoder:8,worker:10};
  for(const node of ['spark-1','spark-2']){
    const used=Object.entries(placement.placements).filter(([,n])=>n===node).reduce((n,[id])=>n+sizes[id],0);
    assert.ok(used<=24);assert.equal(used,placement.used_gib[node]);assert.equal(24-used,placement.remaining_gib[node]);
  }
  assert.notEqual(placement.placements['api-a'],placement.placements['api-b']);
});
test('SSE counts native usage, separates reasoning aliases, requires final usage',async()=>{
  const server=http.createServer((req,res)=>{
    res.writeHead(200,{'Content-Type':'text/event-stream'});
    res.write('data: '+JSON.stringify({choices:[{delta:{reasoning:'Think'}}]})+'\n\n');
    res.write('data: '+JSON.stringify({choices:[{delta:{reasoning_content:' more'}}]})+'\n\n');
    setTimeout(()=>{
      res.write('data: '+JSON.stringify({choices:[{delta:{content:'OK'},finish_reason:'stop'}]})+'\n\n');
      res.end('data: '+JSON.stringify({choices:[],usage:{prompt_tokens:20,completion_tokens:10}})+'\n\ndata: [DONE]\n\n');
    },10);
  });
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  try {
    const r=await stream(`http://127.0.0.1:${server.address().port}`,'test',{});
    assert.equal(r.reasoning,'Think more'); assert.equal(r.answer,'OK');
    assert.equal(r.usage.completion_tokens,10); assert.equal(r.events.length,4);
    assert.ok(r.time_to_first_answer_ms>=r.ttft_ms);
  } finally { await new Promise(r=>server.close(r)); }
});
test('incomplete stream and server errors cannot become successful timing records',async()=>{
  for(const payload of ['data: {"error":{"message":"failed"}}\n\n','data: {"choices":[{"delta":{"content":"partial"}}]}\n\n']){
    const server=http.createServer((req,res)=>{res.writeHead(200,{'Content-Type':'text/event-stream'});res.end(payload);});
    await new Promise(r=>server.listen(0,'127.0.0.1',r));
    try {await assert.rejects(stream(`http://127.0.0.1:${server.address().port}`,'test',{}));}
    finally {await new Promise(r=>server.close(r));}
  }
});

test('stream deadline covers a silent response body and redirects are not followed',async()=>{
  let requests=0;
  const server=http.createServer((req,res)=>{
    requests++;
    if(requests===1){res.writeHead(200,{'Content-Type':'text/event-stream'});res.flushHeaders();}
    else {res.writeHead(302,{Location:'/redirect-target'});res.end();}
  });
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  try {
    const base=`http://127.0.0.1:${server.address().port}`;
    await assert.rejects(stream(base,'test',{},50));
    await assert.rejects(stream(base,'test',{},1000),/HTTP 302/);
    assert.equal(requests,2);
  } finally {server.closeAllConnections();await new Promise(r=>server.close(r));}
});
