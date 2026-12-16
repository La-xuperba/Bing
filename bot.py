import os,json,time
from pathlib import Path
from datetime import datetime,timezone
import requests
S=requests.Session(); S.headers["User-Agent"]="GEM-EYE/1.0"
BASE="https://api.binance.com"; FUT="https://fapi.binance.com"
STATE=Path("data/state.json"); OUT=Path("docs/signals.json")
TF=["1h","2h","4h","1d"]; MIN=int(os.getenv("MIN_SCORE","55"))
def get(u,p=None):
 try:
  r=S.get(u,params=p,timeout=18); r.raise_for_status(); return r.json()
 except Exception as e: print("API:",e); return None
def tg(t):
 a=os.getenv("TELEGRAM_TOKEN"); b=os.getenv("TELEGRAM_CHAT_ID")
 if a and b:
  try:S.post("https://api.telegram.org/bot"+a+"/sendMessage",json={"chat_id":b,"text":t},timeout=15).raise_for_status()
  except Exception as e:print("Telegram:",e)
def load():
 try:d=json.loads(STATE.read_text())
 except:d={}
 for k,v in {"watchlist":{},"signals":[],"sent":{},"last_run":None}.items():
  if not isinstance(d.get(k),type(v)):d[k]=v
 return d
def save(d):
 STATE.parent.mkdir(exist_ok=True); OUT.parent.mkdir(exist_ok=True)
 STATE.write_text(json.dumps(d,indent=2)); OUT.write_text(json.dumps({"updated":d["last_run"],"watchlist":list(d["watchlist"].values()),"signals":d["signals"][-300:]},indent=2))
def candles(sym,tf):
 return get(BASE+"/api/v3/klines",{"symbol":sym,"interval":tf,"limit":80}) or []
def calc(k):
 if len(k)<55:return None
 c=[float(x[4]) for x in k]; h=[float(x[2]) for x in k]; l=[float(x[3]) for x in k]; v=[float(x[5]) for x in k]
 avg=sum(v[-21:-1])/20 or 1; vr=v[-1]/avg
 e20=sum(c[-20:])/20; e50=sum(c[-50:])/50
 loc=(c[-1]-l[-1])/max(h[-1]-l[-1],1e-12)
 return {"price":c[-1],"ema20":e20,"ema50":e50,"volx":vr,"loc":loc,"ret":(c[-1]/c[-2]-1)*100,"high20":max(h[-20:]),"low20":min(l[-20:])}
def analyze(row):
 sym=row["symbol"]; qv=float(row["quoteVolume"]); tf={}
 for t in TF:
  m=calc(candles(sym,t))
  if m:tf[t]=m
 if not tf:return None
 m=tf.get("1h",next(iter(tf.values())))
 score=min(100,round(min(20,max(0,(m["volx"]-1)*8))+(15 if m["price"]>m["ema20"] else 0)+(10 if m["ema20"]>m["ema50"] else 0)+(10 if m["loc"]>.65 else 0)+(10 if -3<=float(row["priceChangePercent"])<=12 else 0)+(10 if len(tf)==4 else 0)+(10 if qv>1e6 else 5 if qv>250000 else 0),1))
 sell=m["loc"]<.35 and m["ret"]<0; liquid=qv>=250000; extended=float(row["priceChangePercent"])>25
 # Futures data is read-only context; never used to execute orders.
 funding=get(FUT+"/fapi/v1/premiumIndex",{"symbol":sym})
 oi=get(FUT+"/fapi/v1/openInterest",{"symbol":sym})
 buy=score>=75 and liquid and m["price"]>m["ema20"]>m["ema50"] and not sell and not extended and m["loc"]>=.55
 status="BUY CONFIRMATION" if buy else "PRE-PUMP" if score>=MIN and not extended else "WATCHLIST"
 return {"symbol":sym,"status":status,"score":score,"price":m["price"],"change_24h_pct":float(row["priceChangePercent"]),"quote_volume_24h":qv,"volume_ratio_1h":round(m["volx"],2),"sell_pressure":sell,"liquid":liquid,"extended":extended,"timeframes":tf,"futures_readonly":{"funding":funding.get("lastFundingRate") if funding else None,"open_interest":oi.get("openInterest") if oi else None},"updated":datetime.now(timezone.utc).isoformat()}
def main():
 d=load(); info=get(BASE+"/api/v3/exchangeInfo"); ticks=get(BASE+"/api/v3/ticker/24hr")
 if not info or not ticks:raise SystemExit("Binance API unavailable")
 allowed={x["symbol"] for x in info["symbols"] if x.get("status")=="TRADING" and x.get("quoteAsset")=="USDT" and x.get("isSpotTradingAllowed")}
 rows=[x for x in ticks if x["symbol"] in allowed and not any(z in x["symbol"] for z in ("UPUSDT","DOWNUSDT","BULLUSDT","BEARUSDT"))]
 rows.sort(key=lambda x:float(x["quoteVolume"]),reverse=True)
 print("Eligible spot pairs:",len(rows))
 results=[]
 for i,r in enumerate(rows,1):
  try:
   x=analyze(r)
   if x:results.append(x);d["watchlist"][x["symbol"]]=x
  except Exception as e:print("Skip",r["symbol"],e)
  if i%30==0:print("Scanned",i,"/",len(rows))
 now=datetime.now(timezone.utc); stamp=now.isoformat()
 d["watchlist"]={k:v for k,v in d["watchlist"].items() if (now-datetime.fromisoformat(v["updated"])).days<14}
 new=[]
 for x in results:
  if x["status"] in ("PRE-PUMP","BUY CONFIRMATION"):
   key=x["symbol"]+":"+x["status"]
   if d["sent"].get(key)!=now.strftime("%Y-%m-%d-%H"):
    new.append(x);d["sent"][key]=now.strftime("%Y-%m-%d-%H")
 for x in new:
  tg("GEM EYE | "+x["status"]+"\n"+x["symbol"]+" | Score "+str(x["score"])+"/100\n24h "+str(round(x["change_24h_pct"],2))+"% | Vol "+str(x["volume_ratio_1h"])+"x\nSell pressure: "+str(x["sell_pressure"])+"\nResearch alert only.")
 # Top 3 high-momentum/volume discovery alerts; explicitly not BUY signals.
 flash=[r for r in rows if float(r["priceChangePercent"])>=3 and float(r["quoteVolume"])>=500000]
 flash.sort(key=lambda r:(float(r["priceChangePercent"]),float(r["quoteVolume"])),reverse=True)
 for r in flash[:3]:
  key="FLASH:"+r["symbol"]
  if d["sent"].get(key)!=now.strftime("%Y-%m-%d-%H"):
   tg("⚡ TOP 3 FLASH SPIKE WATCH\n"+r["symbol"]+" "+str(round(float(r["priceChangePercent"]),2))+"% 24h\nMomentum alert only — not BUY confirmation.")
   d["sent"][key]=now.strftime("%Y-%m-%d-%H")
 d["signals"]=(d["signals"]+new)[-500:];d["last_run"]=stamp;save(d)
 print("Done. Watchlist",len(d["watchlist"]),"new signals",len(new),"flash",min(3,len(flash)))
if __name__=="__main__":main()
