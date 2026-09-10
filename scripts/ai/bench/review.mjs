#!/usr/bin/env node
// Render one matched condition for human answer review; no automated prose score.
import fs from 'node:fs';
import path from 'node:path';
const [directory,condition,destination]=process.argv.slice(2);
if(!directory||!/^((off|low|high|max)|budget-\d+)-c\d+-r\d+$/.test(condition||'')||!destination)throw new Error('Usage: review.mjs run-directory low-c1-r1 new-review.md');
const corpus=JSON.parse(fs.readFileSync(new URL('./corpus.json',import.meta.url)));
const manifest=JSON.parse(fs.readFileSync(path.join(directory,'manifest.json')));
function fenced(s){const fence='`'.repeat(Math.max(3,...[...s.matchAll(/`+/g)].map(m=>m[0].length+1)));return `${fence}\n${s}\n${fence}`;}
let text=`# ${manifest.recipe}: ${condition} answer review\n\nThis is one pass of eight synthetic tasks, not an intelligence ranking.\nPrompts, answers, and reasoning are preserved verbatim below. Prose requires\nhuman review; exact JSON checks do not measure prose quality.\n\n`;
for(const test of corpus.cases){
  const filename=path.join(directory,`${condition}-${test.id}.json`);
  if(!fs.existsSync(filename))throw new Error(`Missing ${filename}`);
  const r=JSON.parse(fs.readFileSync(filename));
  text+=`## ${test.id}\n\n### Question\n\n${fenced(test.prompt)}\n\n`;
  if(test.rubric)text+=`### Review rubric\n\n${fenced(JSON.stringify(test.rubric,null,2))}\n\n`;
  if(r.error){text+=`Request failed: ${fenced(JSON.stringify(r.error))}\n\n`;continue;}
  text+=`### Answer\n\n${fenced(r.answer||'')}\n\n`;
  if(r.reasoning)text+=`### Returned reasoning\n\n${fenced(r.reasoning)}\n\n`;
  text+=`### Receipt\n\n${fenced(JSON.stringify({finish_reason:r.finish_reason,usage:r.usage,elapsed_ms:r.elapsed_ms,ttft_ms:r.ttft_ms,validation:r.validation},null,2))}\n\n`;
}
fs.writeFileSync(destination,text,{flag:'wx'});
