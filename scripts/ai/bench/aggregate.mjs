#!/usr/bin/env node
// Matched task-volume and end-to-end latency per complete eight-case repeat.
import fs from 'node:fs';
import path from 'node:path';
const directories=process.argv.slice(2);
if(!directories.length)throw Error('Usage: aggregate.mjs run-directory ...');
const rows=[];
for(const directory of directories){
  const manifest=JSON.parse(fs.readFileSync(path.join(directory,'manifest.json')));
  const batches=fs.readFileSync(path.join(directory,'batches.jsonl'),'utf8').trim().split('\n').filter(Boolean).map(JSON.parse);
  const groups=new Map();
  for(const batch of batches){const key=`${batch.profile}/${batch.concurrency}/${batch.repeat}`;if(!groups.has(key))groups.set(key,[]);groups.get(key).push(batch);}
  for(const group of groups.values()){
    const records=group.flatMap(b=>b.ids.map(id=>JSON.parse(fs.readFileSync(path.join(directory,id+'.json')))));
    const good=records.filter(r=>!r.error&&!r.control_error), json=good.filter(r=>r.kind==='json');
    const complete=good.length===manifest.cases.length&&new Set(good.map(r=>r.case_id)).size===manifest.cases.length;
    rows.push({recipe:manifest.recipe,profile:group[0].profile,concurrency:group[0].concurrency,repeat:group[0].repeat,
      complete,attempted:records.length,completed:good.length,json_exact:json.filter(r=>r.validation.exact_pass).length,json_attempted:json.length,
      truncated:good.filter(r=>r.finish_reason==='length').length,
      native_output_tokens:good.reduce((n,r)=>n+r.usage.completion_tokens,0),
      reasoning_tokens_retokenized:good.reduce((n,r)=>n+(r.reasoning_tokens_retokenized??0),0),
      answer_tokens_retokenized:good.reduce((n,r)=>n+(r.answer_tokens_retokenized??0),0),
      batch_wall_seconds:group.reduce((n,b)=>n+b.elapsed_ms,0)/1000,
      summed_request_seconds:good.reduce((n,r)=>n+r.elapsed_ms,0)/1000,
      note:'Batch wall time sums sequential batches; do not sum per-request latency at concurrency >1. Prose requires review; retokenized channel counts exclude some native delimiters.'});
  }
}
console.log(JSON.stringify(rows,null,2));
