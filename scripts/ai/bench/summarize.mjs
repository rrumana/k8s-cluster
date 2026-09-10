#!/usr/bin/env node
import fs from 'node:fs';
import path from 'node:path';

const directories=process.argv.slice(2);
if(!directories.length) throw new Error('Usage: summarize.mjs run-directory [run-directory ...]');
const median=values=>{
  const a=values.filter(x=>typeof x==='number'&&Number.isFinite(x)).sort((a,b)=>a-b);
  return a.length ? (a[Math.floor((a.length-1)/2)]+a[Math.floor(a.length/2)])/2 : null;
};
const fmt=(x,d=1)=>x===null?'—':x.toFixed(d);
console.log('| Recipe | Profile | Concurrency | Kind | Completed / attempted | JSON exact | Truncated | Median decode tok/s¹ | Median latency s | Median reasoning tokens² |');
console.log('|---|---|---:|---|---:|---:|---:|---:|---:|---:|');
for(const directory of directories) {
  const manifest=JSON.parse(fs.readFileSync(path.join(directory,'manifest.json')));
  const records=fs.readdirSync(directory).filter(n=>/^(off|low|high|max|budget-\d+)-c\d+-r\d+-/.test(n)&&n.endsWith('.json')).map(n=>JSON.parse(fs.readFileSync(path.join(directory,n))));
  const groups=new Map();
  for(const r of records){const k=`${r.profile}/${r.concurrency}/${r.kind}`;if(!groups.has(k))groups.set(k,[]);groups.get(k).push(r);}
  for(const group of groups.values()) {
    const first=group[0], good=group.filter(r=>!r.error&&!r.control_error), json=good.filter(r=>r.kind==='json');
    const passed=json.filter(r=>r.validation.exact_pass&&!r.validation.truncated).length;
    console.log(`| ${manifest.recipe} | ${first.profile} | ${first.concurrency} | ${first.kind} | ${good.length}/${group.length} | ${json.length?`${passed}/${json.length}`:'—'} | ${good.filter(r=>r.finish_reason==='length').length} | ${fmt(median(good.map(r=>r.decode_tokens_per_s)))} | ${fmt(median(good.map(r=>r.elapsed_ms/1000)))} | ${fmt(median(good.map(r=>r.reasoning_tokens_native??r.reasoning_tokens_retokenized)),0)} |`);
  }
}
console.log('\n¹ Client-side per-request decode estimate, not summed aggregate throughput. Prose and JSON are separate; latency includes unsuccessful attempts. Inspect per-case results for matched comparisons.');
console.log('² Native reasoning usage when supplied, otherwise retokenized channel estimate. This is not proof of hard-cap enforcement. JSON exact excludes truncated responses; prose requires rubric review.');
