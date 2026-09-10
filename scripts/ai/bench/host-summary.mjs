#!/usr/bin/env node
// Summarize observed OS headroom, not GPU allocation. No cluster access.
import fs from 'node:fs';
const [input,start,end,pageBytesText,destination]=process.argv.slice(2);
const from=Date.parse(start),until=Date.parse(end),pageBytes=Number(pageBytesText);
if(!input||!Number.isFinite(from)||!Number.isFinite(until)||from>until||![4096,16384,65536].includes(pageBytes))throw new Error('Usage: host-summary.mjs samples.jsonl start-ISO end-ISO verified-page-bytes [new-result.json]');
const samples=fs.readFileSync(input,'utf8').trim().split('\n').filter(Boolean).map(line=>JSON.parse(line)).filter(r=>Date.parse(r.at)>=from&&Date.parse(r.at)<=until);
function summary(values){const sorted=values.toSorted((a,b)=>a-b),n=sorted.length;if(!n)return null;return{min:sorted[0],median:n%2?sorted[(n-1)/2]:(sorted[n/2-1]+sorted[n/2])/2,max:sorted[n-1]};}
function parse(record){
  const fields={};
  for(const match of record.sample.matchAll(/^(\w+):\s+(\d+) kB$/gm))fields[match[1]]=Number(match[2]);
  for(const match of record.sample.matchAll(/^(pswpin|pswpout) (\d+)$/gm))fields[match[1]]=Number(match[2]);
  for(const match of record.sample.matchAll(/^(some|full) avg10=([\d.]+) avg60=([\d.]+) avg300=([\d.]+) total=(\d+)$/gm)){
    fields[`psi_${match[1]}_avg10`]=Number(match[2]);fields[`psi_${match[1]}_total_us`]=Number(match[5]);
  }
  for(const key of ['MemTotal','MemAvailable','SwapTotal','SwapFree','pswpin','pswpout','psi_some_total_us','psi_full_total_us'])if(!Number.isFinite(fields[key]))throw new Error(`Missing ${key} at ${record.at}`);
  return{at:record.at,...fields};
}
const hosts={};
for(const host of [...new Set(samples.map(r=>r.host))]){
  const records=samples.filter(r=>r.host===host),good=records.filter(r=>!r.error).map(parse).sort((a,b)=>Date.parse(a.at)-Date.parse(b.at));
  if(!good.length){hosts[host]={samples:0,errors:records.length};continue;}
  const first=good[0],last=good.at(-1),stats={};
  for(const key of ['MemTotal','MemAvailable','MemFree','Cached','Shmem','SUnreclaim'])stats[`${key}_GiB`]=summary(good.map(r=>r[key]/1048576));
  hosts[host]={samples:good.length,errors:records.length-good.length,first_sample:first.at,last_sample:last.at,...stats,
    swap_occupied_GiB:{first:(first.SwapTotal-first.SwapFree)/1048576,last:(last.SwapTotal-last.SwapFree)/1048576},
    swap_in_MiB:(last.pswpin-first.pswpin)*pageBytes/1048576,swap_out_MiB:(last.pswpout-first.pswpout)*pageBytes/1048576,
    psi_some_avg10_percent:summary(good.map(r=>r.psi_some_avg10)),psi_full_avg10_percent:summary(good.map(r=>r.psi_full_avg10)),
    psi_some_stall_us:last.psi_some_total_us-first.psi_some_total_us,psi_full_stall_us:last.psi_full_total_us-first.psi_full_total_us};
  if(last.pswpin<first.pswpin||last.pswpout<first.pswpout||hosts[host].psi_some_stall_us<0||hosts[host].psi_full_stall_us<0)throw new Error(`Counters reset for ${host}; split the observation interval`);
}
if(!Object.keys(hosts).length)throw new Error('No samples in requested interval');
const result={requested_interval:{start,end},page_bytes:pageBytes,note:'OS accounting at sampled instants, not GPU allocation. MemAvailable includes reclaimable memory. Swap occupancy is not swap I/O. Counter deltas cover first to last retained sample only.',hosts};
const json=JSON.stringify(result,null,2)+'\n';
if(destination)fs.writeFileSync(destination,json,{flag:'wx'});
else process.stdout.write(json);
