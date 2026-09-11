#!/usr/bin/env node
// A small behavioral gate for mixed scheduling; NOT a shared-capacity claim.
import fs from 'node:fs';
import {profile,stream} from './run.mjs';
import {sizeFixture,checkInitialObject} from './long-fixture.mjs';
const [tag,output,confirm]=process.argv.slice(2);
if(!/^[a-zA-Z0-9_-]{1,60}$/.test(tag||'')||!output||confirm!=='--execute'||fs.existsSync(output))throw Error('Usage: mixed-admission.mjs unique-tag new-result.json --execute');
const base=process.env.VLLM_BASE_URL||'http://127.0.0.1:18000',key=process.env.VLLM_API_KEY,u=new URL(base);
if(u.protocol!=='http:'||!['127.0.0.1','localhost'].includes(u.hostname)||u.pathname!=='/'||u.username||u.password||u.search||u.hash||!key)throw Error('Loopback HTTP origin and API key required');
async function json(endpoint,body){const r=await fetch(base+endpoint,{method:body?'POST':'GET',headers:{Authorization:`Bearer ${key}`,'Content-Type':'application/json'},redirect:'error',signal:AbortSignal.timeout(120000),...(body?{body:JSON.stringify(body)}:{})});if(!r.ok)throw Error(`${endpoint} HTTP ${r.status}`);return r.json();}
const model=(await json('/v1/models')).data[0],effort=profile('low'),fixtures=[];
for(const [i,target] of [4096,64000].entries())fixtures.push(await sizeFixture(async messages=>{const j=await json('/tokenize',{model:model.id,messages,chat_template_kwargs:effort.chat_template_kwargs,add_generation_prompt:true});return j.count??j.tokens?.length;},target,`${tag}-${i}`));
const started=new Date().toISOString(),epoch=performance.now();
const results=await Promise.all(fixtures.map(async(fixture,agent)=>{
  const start_ms=performance.now()-epoch;
  const {events,...r}=await stream(base,key,{model:model.id,messages:fixture.messages,...effort,temperature:0,top_p:1,max_tokens:512,min_tokens:512,ignore_eos:true,stream:true,stream_options:{include_usage:true}},300000);
  return {agent,start_ms,initial_json_exact:checkInitialObject(r.answer),...r};
}));
const overlap_ms=Math.min(...results.map(r=>r.start_ms+r.elapsed_ms))-Math.max(...results.map(r=>r.start_ms+r.ttft_ms));
const pass=overlap_ms>0&&results.every(r=>r.ttft_ms!==null&&r.initial_json_exact&&r.usage.completion_tokens===512);
fs.writeFileSync(output,JSON.stringify({kind:'mixed-admission-only',tag,model:model.id,started,completed:new Date().toISOString(),pass,common_decode_overlap_ms:overlap_ms,note:'Two cold independent 4K/64K prompts, low reasoning, forced 512-token tails. Requires initial JSON correctness and common decode overlap. This does NOT prove 2M capacity; forced tails are not useful-output speed.',results},null,2)+'\n',{flag:'wx'});
console.log(JSON.stringify({kind:'mixed-admission-only',pass,common_decode_overlap_s:overlap_ms/1000}));
if(!pass)process.exitCode=1;
