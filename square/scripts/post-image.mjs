#!/usr/bin/env node
import {parseArgs,resolveApiKey,uploadImage,publish} from "./lib.mjs";
const a=process.argv.slice(2);
try{
 const {text}=parseArgs(a,["text"]);
 const {images}=parseArgs(a,[],["images"]);
 const paths=(images||"").split(",").map(x=>x.trim()).filter(Boolean);
 if(!paths.length)throw Error("--images is required");
 if(paths.length>4)throw Error("Maximum 4 images per post");
 const key=resolveApiKey(), imageList=[];
 for(const p of paths) imageList.push(await uploadImage(key,p));
 const result=await publish(key,{contentType:1,bodyTextOnly:text,imageList});
 console.log("Success!");
 console.log("ID: "+(result?.id??"unavailable"));
 console.log("Link: "+(result?.shareLink??"unavailable"));
}catch(e){console.error("Failed: "+e.message);process.exit(1);}
