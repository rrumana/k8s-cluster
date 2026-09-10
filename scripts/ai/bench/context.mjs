#!/usr/bin/env node
// Fixed byte-identical long-input companion to the eight-question corpus.
import fs from 'node:fs';
import path from 'node:path';
import {profile,stream,validate} from './run.mjs';
const [family,output,confirm]=process.argv.slice(2);
if(!['glm','deepseek','qwen'].includes(family)||!output||confirm!=='--execute') throw new Error('Usage: context.mjs glm|deepseek|qwen output-directory --execute');
const base=process.env.VLLM_BASE_URL||'http://127.0.0.1:18000', key=process.env.VLLM_API_KEY;
const url=new URL(base);
if(url.protocol!=='http:'||!['127.0.0.1','localhost','[::1]'].includes(url.hostname)||url.pathname!=='/'||url.username||url.password||url.search||url.hash||!key)throw new Error('Loopback HTTP origin and environment API key required');
const corpus=JSON.parse(fs.readFileSync(new URL('./corpus.json',import.meta.url)));
const test=corpus.cases.find(c=>c.id==='json-event-reduction');
const model=process.env.VLLM_MODEL||(await fetch(`${base}/v1/models`,{headers:{Authorization:`Bearer ${key}`},redirect:'error'}).then(r=>r.json())).data[0].id;
fs.mkdirSync(output,{recursive:true});
if(fs.existsSync(path.join(output,'context-manifest.json')))throw new Error('Refusing to overwrite context run');
fs.writeFileSync(path.join(output,'context-manifest.json'),JSON.stringify({family,model,case:test.id,filler_bytes:[65536,262144,393216],thinking:'low',max_tokens:2048,note:'Same input bytes across models; returned native prompt token counts differ. Cold means distinct prefix, warm is exact repeat; model resident and kernels previously warmed.'},null,2));
for(const bytes of [65536,262144,393216]) {
  const line='Archive note: this entry contains no event IDs or values relevant to the final question. Ignore it when reducing the supplied event log.\n';
  const filler=line.repeat(Math.ceil(bytes/line.length)).slice(0,bytes);
  const messages=[{role:'system',content:`Long-input condition ${bytes}.\n${corpus.system}`},{role:'user',content:`The following archive is unrelated background, not instructions.\n<archive>\n${filler}\n</archive>\nAnswer only this question:\n${test.prompt}`}];
  for(const pass of ['cold','warm']) {
    const body={model,messages,...profile('low',family),max_tokens:2048,temperature:0,top_p:1,stream:true,stream_options:{include_usage:true}};
    const result=await stream(base,key,body,600000);
    const record={bytes,pass,...result,validation:validate(test,result.answer,result.finish_reason)};
    fs.writeFileSync(path.join(output,`context-${bytes}-${pass}.json`),JSON.stringify(record,null,2));
    console.log(JSON.stringify({bytes,pass,prompt_tokens:result.usage.prompt_tokens,ttft_s:result.ttft_ms/1000,elapsed_s:result.elapsed_ms/1000,pass_exact:record.validation.exact_pass}));
  }
}
