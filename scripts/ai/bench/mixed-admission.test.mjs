import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {spawn} from 'node:child_process';
import {expected} from './long-fixture.mjs';

for(const starved of [false,true])test(`small admission gate rejects starvation=${starved}`,async()=>{
  const root=fs.mkdtempSync(path.join(os.tmpdir(),'glm-admission-test-'));
  const output=path.join(root,'result.json');let calls=0;
  const server=http.createServer(async(req,res)=>{
    let raw='';for await(const b of req)raw+=b;
    const body=raw?JSON.parse(raw):null;
    const count=messages=>Math.ceil(messages[1].content.length/4);
    if(req.url==='/v1/models'){res.end(JSON.stringify({data:[{id:'test',max_model_len:1000000}]}));return;}
    if(req.url==='/tokenize'){res.end(JSON.stringify({count:count(body.messages)}));return;}
    const index=calls++;assert.equal(body.reasoning_effort,'low');assert.equal(body.min_tokens,512);
    setTimeout(()=>{
      res.writeHead(200,{'Content-Type':'text/event-stream'});
      res.write('data: '+JSON.stringify({choices:[{delta:{content:JSON.stringify(expected)},finish_reason:null}]})+'\n\n');
      setTimeout(()=>{
        res.write('data: '+JSON.stringify({choices:[{delta:{},finish_reason:'length'}],usage:{prompt_tokens:count(body.messages),completion_tokens:512}})+'\n\n');
        res.end('data: [DONE]\n\n');
      },100);
    },starved&&index===1?300:0);
  });
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  try{
    const child=spawn(process.execPath,[new URL('./mixed-admission.mjs',import.meta.url).pathname,'test',output,'--execute'],{env:{...process.env,VLLM_API_KEY:'fake-test-key',VLLM_BASE_URL:`http://127.0.0.1:${server.address().port}`},stdio:['ignore','pipe','pipe']});
    let logs='';child.stdout.on('data',b=>logs+=b);child.stderr.on('data',b=>logs+=b);
    const code=await new Promise(r=>child.on('exit',r));assert.equal(code,starved?1:0,logs);
    const receipt=JSON.parse(fs.readFileSync(output));assert.equal(receipt.pass,!starved);
    assert.equal(receipt.kind,'mixed-admission-only');assert.equal(calls,2);
    assert.equal(receipt.common_decode_overlap_ms>0,!starved);
    assert.ok(receipt.results.every(r=>r.initial_json_exact));
  }finally{await new Promise(r=>server.close(r));fs.rmSync(root,{recursive:true,force:true});}
});
