#!/usr/bin/env node
// Deliberate long-context quality check, separate from throughput benchmarks.
import fs from 'node:fs';
import {profile,stream} from './run.mjs';
import {sizeFixture,check,expected} from './long-fixture.mjs';
const [targetText,tag,output,confirm]=process.argv.slice(2),target=Number(targetText);
if(!Number.isSafeInteger(target)||target<4096||target>995000||!output||confirm!=='--execute')throw Error('Usage: context-quality.mjs targetTokens uniqueTag new.json --execute');
if(fs.existsSync(output))throw Error('Refusing overwrite');
const base=process.env.VLLM_BASE_URL||'http://127.0.0.1:18000',key=process.env.VLLM_API_KEY,u=new URL(base);
if(u.protocol!=='http:'||!['127.0.0.1','localhost'].includes(u.hostname)||u.pathname!=='/'||u.username||u.password||u.search||u.hash||!key)throw Error('Loopback HTTP origin and API key required');
const headers={Authorization:`Bearer ${key}`,'Content-Type':'application/json'};
async function json(endpoint,body){const r=await fetch(base+endpoint,{method:body?'POST':'GET',headers,redirect:'error',signal:AbortSignal.timeout(120000),...(body?{body:JSON.stringify(body)}:{})});if(!r.ok)throw Error(`${endpoint} HTTP ${r.status}`);return r.json();}
const model=(await json('/v1/models')).data[0];
if(target+4096>model.max_model_len)throw Error('Target/output exceed advertised cap');
const effort=profile('low');
const fixture=await sizeFixture(async messages=>{const j=await json('/tokenize',{model:model.id,messages,chat_template_kwargs:effort.chat_template_kwargs,add_generation_prompt:true});return j.count??j.tokens?.length;},target,tag);
console.log(JSON.stringify({phase:'sized',tag,tokens:fixture.tokens}));
const result=await stream(base,key,{model:model.id,messages:fixture.messages,...effort,temperature:0,top_p:1,max_tokens:4096,stream:true,stream_options:{include_usage:true}},1800000);
const pass=check(result.answer,result.finish_reason)&&result.usage.prompt_tokens>=target-128&&result.usage.prompt_tokens<=target;
const {events,...receipt}=result;
fs.writeFileSync(output,JSON.stringify({tag,target,actual_prompt_tokens:fixture.tokens,expected,profile:'low',pass,...receipt},null,2)+'\n',{flag:'wx'});
console.log(JSON.stringify({tag,pass,answer:result.answer,ttft_s:result.ttft_ms/1000,elapsed_s:result.elapsed_ms/1000,usage:result.usage}));
if(!pass)process.exitCode=1;
