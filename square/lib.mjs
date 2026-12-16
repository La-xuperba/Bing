import fs from "fs";
import os from "os";
import path from "path";
const V1="https://www.binance.com/bapi/composite/v1/public/pgc/openApi";
const V2="https://www.binance.com/bapi/composite/v2/public/pgc/openApi";
const CONFIG=path.join(os.homedir(),".config","binance-square","openapi-key");
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
function mime(p){return ({jpg:"image/jpeg",jpeg:"image/jpeg",png:"image/png",gif:"image/gif",webp:"image/webp"})[path.extname(p).slice(1).toLowerCase()]||"application/octet-stream";}
export function parseArgs(args,required,optional=[]){const o={};for(const f of [...required,...optional]){const i=args.indexOf("--"+f);if(i>=0&&i+1<args.length)o[f]=args[i+1];}for(const f of required)if(!o[f])throw Error("Missing --"+f);return o;}
export function resolveApiKey(){const k=process.env.BINANCE_SQUARE_OPENAPI_KEY?.trim();if(k)return k;if(fs.existsSync(CONFIG))return fs.readFileSync(CONFIG,"utf8").trim();throw Error("BINANCE_SQUARE_OPENAPI_KEY secret missing");}
async function api(base,endpoint,key,body){const r=await fetch(base+endpoint,{method:"POST",headers:{"X-Square-OpenAPI-Key":key,"Content-Type":"application/json",clienttype:"binanceSkill"},body:JSON.stringify(body)});const raw=await r.text();if(endpoint==="/content/add"&&r.status===504)return {id:null,shareLink:null};let j;try{j=JSON.parse(raw)}catch{throw Error("Square API non-JSON response "+r.status)}if(j.code!=="000000")throw Error("Square API "+j.code+": "+j.message);return j.data;}
export async function uploadImage(key,p){if(!fs.existsSync(p))throw Error("Image not found: "+p);const {presignedUrl,fileTicket}=await api(V2,"/image/presignedUrl",key,{imageName:path.basename(p)});const b=fs.readFileSync(p);const up=await fetch(presignedUrl,{method:"PUT",headers:{"Content-Type":mime(p)},body:b});if(!up.ok)throw Error("Image upload failed "+up.status);for(let i=0;i<10;i++){const s=await api(V2,"/image/imageStatus",key,{fileTicket});if(s.status===1)return s.imageUrl;if(s.status===2)throw Error("Image processing failed: "+s.failedReason);await sleep(3000);}throw Error("Image processing timeout");}
export async function publish(key,body){return api(V1,"/content/add",key,body);}
