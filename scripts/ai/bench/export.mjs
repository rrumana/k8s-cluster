#!/usr/bin/env node
// Generate a reviewable, credential-free result artifact; keep raw SSE locally.
import fs from 'node:fs';
import path from 'node:path';
const [directory,destination]=process.argv.slice(2);
if(!directory||!destination)throw new Error('Usage: export.mjs run-directory new-result-file.json');
if(fs.statSync(directory).isFile()){
  const receipt=JSON.parse(fs.readFileSync(directory,'utf8'));
  if(!(receipt.result&&receipt.target_prompt_tokens)&&!(receipt.images&&typeof receipt.pass==='boolean'))throw new Error('Not a standalone capacity/vision receipt');
  const {events,request,...clean}=receipt;
  if(receipt.result){const {events,request,...result}=receipt.result;clean.result=result;}
  fs.writeFileSync(destination,JSON.stringify(clean,null,2)+'\n',{flag:'wx'});
  console.log(`Exported standalone receipt to ${destination}`);
  process.exit(0);
}
const context=fs.existsSync(path.join(directory,'context-manifest.json'));
const manifest=JSON.parse(fs.readFileSync(path.join(directory,context?'context-manifest.json':'manifest.json')));
const pattern=context?/^context-\d+-(cold|warm)\.json$/:/^(off|low|high|max|budget-\d+)-c\d+-r\d+-.*\.json$/;
const records=fs.readdirSync(directory).filter(n=>pattern.test(n)).sort().map(n=>{
  const {events,request,...r}=JSON.parse(fs.readFileSync(path.join(directory,n)));
  return {...r,request_controls:request?{max_tokens:request.max_tokens,temperature:request.temperature,top_p:request.top_p,chat_template_kwargs:request.chat_template_kwargs,reasoning_effort:request.reasoning_effort,thinking_token_budget:request.thinking_token_budget}:null};
});
const batchesPath=path.join(directory,'batches.jsonl');
const batches=fs.existsSync(batchesPath)?fs.readFileSync(batchesPath,'utf8').trim().split('\n').filter(Boolean).map(s=>JSON.parse(s)):[];
fs.mkdirSync(path.dirname(destination),{recursive:true});
fs.writeFileSync(destination,JSON.stringify({manifest,records,batches},null,2)+'\n',{flag:'wx'});
console.log(`Exported ${records.length} records to ${destination}`);
