#!/usr/bin/env node
// Four distinct prefixes, then simultaneous cache-resident decoding.
// The forced-length phase tests memory/concurrency, NOT semantic quality.
import fs from 'node:fs';
import path from 'node:path';
import {profile,stream} from './run.mjs';
import {sizeFixture,check,checkInitialObject,expected} from './long-fixture.mjs';
const [tag,output,confirm]=process.argv.slice(2);
if(!/^[a-zA-Z0-9_-]{1,60}$/.test(tag||'')||!output||confirm!=='--execute')throw Error('Usage: shared-capacity.mjs uniqueTag new-directory --execute');
if(fs.existsSync(output))throw Error('Refusing overwrite');
fs.mkdirSync(output,{recursive:true});
const base=process.env.VLLM_BASE_URL||'http://127.0.0.1:18000',key=process.env.VLLM_API_KEY,u=new URL(base);
if(u.protocol!=='http:'||!['127.0.0.1','localhost'].includes(u.hostname)||u.pathname!=='/'||u.username||u.password||u.search||u.hash||!key)throw Error('Loopback HTTP origin and API key required');
const headers={Authorization:`Bearer ${key}`,'Content-Type':'application/json'};
async function json(endpoint,body){const r=await fetch(base+endpoint,{method:body?'POST':'GET',headers,redirect:'error',signal:AbortSignal.timeout(120000),...(body?{body:JSON.stringify(body)}:{})});if(!r.ok)throw Error(`${endpoint} HTTP ${r.status}`);return r.json();}
async function metrics(){const r=await fetch(base+'/metrics',{headers,redirect:'error',signal:AbortSignal.timeout(10000)});if(!r.ok)throw Error(`metrics HTTP ${r.status}`);const text=await r.text();const out={at:new Date().toISOString()};for(const name of ['num_preemptions_total','num_requests_running','kv_cache_usage_perc']){const lines=text.split('\n').filter(s=>s.startsWith(`vllm:${name}{`));if(!lines.length)throw Error(`Missing ${name}`);out[name]=lines.reduce((v,s)=>v+Number(s.slice(s.lastIndexOf(' ')+1)),0);}return out;}
const reasoning=process.env.SHARED_REASONING||'low';
if(!['low','high'].includes(reasoning))throw Error('SHARED_REASONING must be low or high; reasoning cannot be disabled');
const model=(await json('/v1/models')).data[0],effort=profile(reasoning);
const targets=(process.env.SHARED_CONTEXT_TARGETS||'510000,510000,510000,510000').split(',').map(Number);
const holdTokens=Number(process.env.SHARED_HOLD_TOKENS||512);
const priming=process.env.SHARED_PRIMING||'sequential';
if(!['sequential','cold'].includes(priming))throw Error('SHARED_PRIMING must be sequential or cold');
if(!Number.isSafeInteger(holdTokens)||holdTokens<512||holdTokens>4096)throw Error('Hold output must be 512..4096 tokens');
if(targets.length!==4||targets.some(t=>!Number.isSafeInteger(t)||t<4096||t>995000)||targets.reduce((a,b)=>a+b,0)<2000512)throw Error('Require four valid targets with >=2M tokens after sizing tolerance');
if(!Number.isSafeInteger(model.max_model_len)||targets.some(t=>t+4096>model.max_model_len))throw Error('Insufficient or missing per-request context');
const fixtures=[],prewarm=[];
const write=(name,data)=>fs.writeFileSync(path.join(output,name+'.json'),JSON.stringify(data,null,2)+'\n',{flag:'wx'});
const trim=({events,...r})=>r;
for(let i=0;i<4;i++){
  const target=targets[i];
  const fixture=await sizeFixture(async messages=>{const j=await json('/tokenize',{model:model.id,messages,chat_template_kwargs:effort.chat_template_kwargs,add_generation_prompt:true});return j.count??j.tokens?.length;},target,`${tag}-agent-${i}`);
  fixtures.push(fixture);
  if(priming==='cold'){
    console.log(JSON.stringify({phase:'fixture-ready',agent:i,tokens:fixture.tokens,at:new Date().toISOString()}));
    continue;
  }
  console.log(JSON.stringify({phase:'prewarm',agent:i,tokens:fixture.tokens,at:new Date().toISOString()}));
  const result=await stream(base,key,{model:model.id,messages:fixture.messages,...effort,temperature:0,top_p:1,max_tokens:4096,stream:true,stream_options:{include_usage:true}},1800000);
  const pass=check(result.answer,result.finish_reason);
  prewarm.push({agent:i,pass,...trim(result)});
  write(`prewarm-${i}`,{tag,target,expected,...prewarm[i]});
  console.log(JSON.stringify({phase:'prewarm-complete',agent:i,pass,elapsed_s:result.elapsed_ms/1000}));
  if(!pass)throw Error(`Prewarm quality failed for agent ${i}; refusing forced-length load`);
}
const before=await metrics(),samples=[before];
let sampling=true;
const observer=(async()=>{while(sampling){await new Promise(r=>setTimeout(r,1000));if(sampling)try{samples.push(await metrics());}catch(e){samples.push({error:e.message});}}})();
const epoch=performance.now();
let results;
try{
  results=await Promise.all(fixtures.map(async(fixture,i)=>{
    const start_ms=performance.now()-epoch;
    const result=await stream(base,key,{model:model.id,messages:fixture.messages,...effort,temperature:0,top_p:1,max_tokens:holdTokens,min_tokens:holdTokens,ignore_eos:true,stream:true,stream_options:{include_usage:true}},1800000);
    const record={agent:i,start_ms,initial_json_exact:checkInitialObject(result.answer),...trim(result)};
    write(`resident-${i}`,record);
    console.log(JSON.stringify({phase:'resident-complete',agent:i,ttft_s:result.ttft_ms/1000,elapsed_s:result.elapsed_ms/1000,tokens:result.usage.completion_tokens}));
    return record;
  }));
}finally{sampling=false;await observer;}
const after=await metrics();samples.push(after);
const total=results.reduce((n,r)=>n+r.usage.prompt_tokens,0);
const overlap_ms=Math.min(...results.map(r=>r.start_ms+r.elapsed_ms))-Math.max(...results.map(r=>r.start_ms+r.ttft_ms));
const preemptions=after.num_preemptions_total-before.num_preemptions_total;
const pass=total>=2000000&&overlap_ms>0&&preemptions===0&&results.every(r=>r.ttft_ms!==null&&r.usage.completion_tokens===holdTokens&&r.initial_json_exact);
const receipt={tag,model:model.id,profile:reasoning,priming,target_prompt_tokens:targets,forced_output_tokens_per_request:holdTokens,note:'Optional sequential priming checks revision-retrieval quality; cold mode omits priming. Both modes require C4 initial complete JSON answers to be exact, then ignore forced continuation quality/verbosity. Length finishes are expected, not quality passes. Positive common decode overlap means every request finished prefill before any completed. Priming does not guarantee full prefix-cache reuse.',pass,total_prompt_tokens:total,common_decode_overlap_ms:overlap_ms,preemptions,peak_running:Math.max(...samples.filter(s=>!s.error).map(s=>s.num_requests_running)),peak_cache_usage:Math.max(...samples.filter(s=>!s.error).map(s=>s.kv_cache_usage_perc)),results,samples};
write('shared-capacity',receipt);
console.log(JSON.stringify({pass,total_prompt_tokens:total,common_decode_overlap_s:overlap_ms/1000,preemptions,peak_running:receipt.peak_running,peak_cache_usage:receipt.peak_cache_usage}));
if(!pass)process.exitCode=1;
