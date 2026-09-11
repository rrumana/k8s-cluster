#!/usr/bin/env node
// Synthetic tool round trip. No real tools or external actions are executed.
import fs from 'node:fs';
import {isDeepStrictEqual} from 'node:util';
import {profile} from './run.mjs';
const [output,confirm]=process.argv.slice(2);
if(!output||confirm!=='--execute'||fs.existsSync(output))throw Error('Usage: tools-smoke.mjs new-result.json --execute');
const base=process.env.VLLM_BASE_URL||'http://127.0.0.1:18000',key=process.env.VLLM_API_KEY,u=new URL(base);
if(u.protocol!=='http:'||!['127.0.0.1','localhost'].includes(u.hostname)||u.pathname!=='/'||u.username||u.password||u.search||u.hash||!key)throw Error('Loopback HTTP origin and API key required');
async function request(endpoint,body){
  const r=await fetch(base+endpoint,{method:body?'POST':'GET',headers:{Authorization:`Bearer ${key}`,'Content-Type':'application/json'},redirect:'error',signal:AbortSignal.timeout(300000),...(body?{body:JSON.stringify(body)}:{})});
  if(!r.ok)throw Error(`${endpoint} HTTP ${r.status}`);
  return r.json();
}
const model=process.env.VLLM_MODEL||(await request('/v1/models')).data[0].id;
const messages=[{role:'user',content:'Use lookup_inventory to check the quantity of SKU TEST-42 in warehouse north. After receiving the tool result, return only a JSON object with sku and quantity.'}];
const tools=[{type:'function',function:{name:'lookup_inventory',description:'Read the current inventory for a SKU and warehouse.',parameters:{type:'object',properties:{sku:{type:'string'},warehouse:{type:'string'}},required:['sku','warehouse'],additionalProperties:false}}}];
const common={model,...profile('low'),temperature:0,max_tokens:1024,tools,tool_choice:'auto'};
const started=new Date().toISOString();
const first=await request('/v1/chat/completions',{...common,messages});
const choice=first.choices?.[0],assistant=choice?.message,calls=assistant?.tool_calls||[];
let callPass=false;
try{callPass=choice.finish_reason==='tool_calls'&&calls.length===1&&calls[0].function.name==='lookup_inventory'&&isDeepStrictEqual(JSON.parse(calls[0].function.arguments),{sku:'TEST-42',warehouse:'north'});}catch{}
let second=null,answerPass=false;
if(callPass){
  second=await request('/v1/chat/completions',{...common,messages:[...messages,assistant,{role:'tool',tool_call_id:calls[0].id,content:'{"sku":"TEST-42","warehouse":"north","quantity":17}'}]});
  try{answerPass=second.choices[0].finish_reason==='stop'&&isDeepStrictEqual(JSON.parse(second.choices[0].message.content),{sku:'TEST-42',quantity:17});}catch{}
}
const pass=callPass&&answerPass;
fs.writeFileSync(output,JSON.stringify({model,started,completed:new Date().toISOString(),profile:'low',note:'Synthetic tool arguments and result; no real inventory system was accessed.',pass,callPass,answerPass,first,second},null,2)+'\n',{flag:'wx'});
console.log(JSON.stringify({model,pass,callPass,answerPass}));
if(!pass)process.exitCode=1;
