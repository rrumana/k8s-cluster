import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {spawn} from 'node:child_process';
import {expected} from './long-fixture.mjs';

for(const [targets,priming,reasoning='low'] of [['510000,510000,510000,510000','sequential'],['32000,510000,510000,990000','sequential'],['32000,510000,510000,990000','cold'],['32000,510000,510000,990000','cold','high']])
test(`shared overlap and >=2M native tokens: ${reasoning} ${priming} ${targets}`,async()=>{
  const hold=priming==='cold'?4096:targets.startsWith('32000,')?2048:512;
  const root=fs.mkdtempSync(path.join(os.tmpdir(),'glm-shared-test-'));
  let running=0,forced=0,primed=0;
  const server=http.createServer(async(req,res)=>{
    let raw='';for await(const b of req)raw+=b;
    const body=raw?JSON.parse(raw):null;
    const count=messages=>Math.ceil(messages[1].content.length/4);
    if(req.url==='/v1/models'){res.end(JSON.stringify({data:[{id:'test',max_model_len:1000000}]}));return;}
    if(req.url==='/tokenize'){res.end(JSON.stringify({count:count(body.messages)}));return;}
    if(req.url==='/metrics'){res.end(`vllm:num_preemptions_total{model="test"} 0\nvllm:num_requests_running{model="test"} ${running}\nvllm:kv_cache_usage_perc{model="test"} ${running/6}\n`);return;}
    assert.equal(body.reasoning_effort,reasoning);
    assert.equal(body.chat_template_kwargs.reasoning_effort,reasoning);
    assert.equal(body.chat_template_kwargs.enable_thinking,true);
    if(body.min_tokens){forced++;assert.equal(body.min_tokens,hold);assert.equal(body.ignore_eos,true);}
    else primed++;
    running++;
    res.writeHead(200,{'Content-Type':'text/event-stream'});
    res.write('data: '+JSON.stringify({choices:[{delta:{content:JSON.stringify(expected)},finish_reason:null}]})+'\n\n');
    setTimeout(()=>{
      const completion=body.min_tokens||33;
      res.write('data: '+JSON.stringify({choices:[{delta:{},finish_reason:body.min_tokens?'length':'stop'}],usage:{prompt_tokens:count(body.messages),completion_tokens:completion,total_tokens:count(body.messages)+completion}})+'\n\n');
      res.end('data: [DONE]\n\n');running--;
    },body.min_tokens?200:1);
  });
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  try{
    const child=spawn(process.execPath,[new URL('./shared-capacity.mjs',import.meta.url).pathname,'test',path.join(root,'out'),'--execute'],{env:{...process.env,SHARED_CONTEXT_TARGETS:targets,SHARED_PRIMING:priming,SHARED_REASONING:reasoning,SHARED_HOLD_TOKENS:String(hold),VLLM_API_KEY:'fake-test-key',VLLM_BASE_URL:`http://127.0.0.1:${server.address().port}`},stdio:['ignore','pipe','pipe']});
    let output='';child.stdout.on('data',b=>output+=b);child.stderr.on('data',b=>output+=b);
    const code=await new Promise(r=>child.on('exit',r));assert.equal(code,0,output);
    const result=JSON.parse(fs.readFileSync(path.join(root,'out/shared-capacity.json')));
    assert.equal(result.pass,true);assert.equal(forced,4);
    assert.equal(result.priming,priming);
    assert.equal(result.profile,reasoning);
    assert.equal(primed,priming==='cold'?0:4);
    assert.ok(result.total_prompt_tokens>=2000000);assert.ok(result.common_decode_overlap_ms>0);
    assert.equal(result.preemptions,0);
    assert.ok(result.results.every(r=>r.initial_json_exact));
    assert.equal(result.forced_output_tokens_per_request,hold);
    assert.deepEqual(result.target_prompt_tokens,targets.split(',').map(Number));
    result.results.forEach((r,i)=>assert.ok(r.usage.prompt_tokens>=result.target_prompt_tokens[i]-128&&r.usage.prompt_tokens<=result.target_prompt_tokens[i]));
  }finally{await new Promise(r=>server.close(r));fs.rmSync(root,{recursive:true,force:true});}
});
