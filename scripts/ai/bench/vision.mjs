#!/usr/bin/env node
// Tiny synthetic vision smoke, separate from the matched text corpus.
import fs from 'node:fs';
import {deflateSync} from 'node:zlib';
import {profile,stream} from './run.mjs';
const [family,output,confirm]=process.argv.slice(2);
if(!['glm','deepseek','qwen'].includes(family)||!output||confirm!=='--execute')throw new Error('Usage: vision.mjs glm|deepseek|qwen new-result.json --execute');
const base=process.env.VLLM_BASE_URL||'http://127.0.0.1:18000',key=process.env.VLLM_API_KEY;
const u=new URL(base);
if(u.protocol!=='http:'||!['127.0.0.1','localhost','[::1]'].includes(u.hostname)||u.pathname!=='/'||u.username||u.password||u.search||u.hash||!key)throw new Error('Loopback HTTP origin and environment API key required');
function crc32(bytes){let crc=0xffffffff;for(const b of bytes){crc^=b;for(let i=0;i<8;i++)crc=(crc>>>1)^((crc&1)?0xedb88320:0);}return(crc^0xffffffff)>>>0;}
function chunk(name,data){const type=Buffer.from(name),length=Buffer.alloc(4),crc=Buffer.alloc(4);length.writeUInt32BE(data.length);crc.writeUInt32BE(crc32(Buffer.concat([type,data])));return Buffer.concat([length,type,data,crc]);}
function png(rgb){const size=224,header=Buffer.alloc(13);header.writeUInt32BE(size,0);header.writeUInt32BE(size,4);header[8]=8;header[9]=2;const pixels=Buffer.alloc(size*(1+size*3));for(let y=0;y<size;y++)for(let x=0;x<size;x++)for(let c=0;c<3;c++)pixels[y*(1+size*3)+1+x*3+c]=rgb[c];return'data:image/png;base64,'+Buffer.concat([Buffer.from([137,80,78,71,13,10,26,10]),chunk('IHDR',header),chunk('IDAT',deflateSync(pixels)),chunk('IEND',Buffer.alloc(0))]).toString('base64');}
const models=await fetch(`${base}/v1/models`,{headers:{Authorization:`Bearer ${key}`},redirect:'error',signal:AbortSignal.timeout(30000)}).then(r=>r.json());
const model=process.env.VLLM_MODEL||models.data[0].id;
const body={model,messages:[{role:'user',content:[{type:'text',text:'Identify the solid color in each image. Return only a JSON object with first and second keys, each a lowercase color name.'},{type:'image_url',image_url:{url:png([255,0,0])}},{type:'image_url',image_url:{url:png([0,0,255])}}]}],...profile('off',family),max_tokens:128,temperature:0,stream:true,stream_options:{include_usage:true}};
const result=await stream(base,key,body);
let pass=false;try{const j=JSON.parse(result.answer);pass=j.first==='red'&&j.second==='blue'&&Object.keys(j).length===2&&result.finish_reason!=='length';}catch{}
fs.writeFileSync(output,JSON.stringify({family,model,images:'two synthetic 224px RGB PNGs, red then blue',...result,pass},null,2)+'\n',{flag:'wx'});
console.log(JSON.stringify({model,pass,answer:result.answer,elapsed_s:result.elapsed_ms/1000}));
if(!pass)process.exitCode=1;
