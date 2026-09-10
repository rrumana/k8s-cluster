#!/usr/bin/env node
// Read-only, low-frequency host sampling. Stop with SIGINT/SIGTERM.
import fs from 'node:fs';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
const exec=promisify(execFile);
const output=process.argv[2];
if(!output) throw new Error('Usage: observe.mjs output.jsonl');
const fd=fs.openSync(output,'ax',0o600);
let stopping=false;
process.on('SIGINT',()=>{stopping=true;}); process.on('SIGTERM',()=>{stopping=true;});
while(!stopping) {
  const started=Date.now();
  await Promise.all(['192.168.1.19','192.168.1.20'].map(async(host)=>{
    try {
      const {stdout}=await exec('ssh',['-o','BatchMode=yes','-o','ConnectTimeout=5',`rcrumana@${host}`,
        "hostname; awk '/^(MemTotal|MemAvailable|MemFree|Cached|SwapTotal|SwapFree|SwapCached|Shmem|SUnreclaim):/' /proc/meminfo; awk '/^(pswpin|pswpout) /' /proc/vmstat; cat /proc/pressure/memory; nvidia-smi --query-gpu=utilization.gpu,temperature.gpu,power.draw --format=csv,noheader,nounits"],{timeout:9000});
      fs.writeSync(fd,JSON.stringify({at:new Date().toISOString(),host,sample:stdout})+'\n');
    } catch(error) { fs.writeSync(fd,JSON.stringify({at:new Date().toISOString(),host,error:error.message})+'\n'); }
  }));
  await new Promise(r=>setTimeout(r,Math.max(0,10000-(Date.now()-started))));
}
fs.closeSync(fd);
