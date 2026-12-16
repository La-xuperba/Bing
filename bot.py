import os, json, time, subprocess, hashlib
from pathlib import Path
from datetime import datetime, timezone
import requests
from PIL import Image, ImageDraw, ImageFont

BASE = "https://data-api.binance.vision"
FUT = "https://fapi.binance.com"
S = requests.Session()
S.headers.update({"User-Agent": "GEM-EYE/3.0"})
STATE = Path("data/state.json")
OUT = Path("docs/signals.json")
CHARTS = Path("docs/charts")
MIN_SCORE = int(os.getenv("MIN_SCORE", "55"))
MAX_PER_SCAN = min(30, int(os.getenv("SQUARE_MAX_PER_SCAN", "30")))
MAX_PER_DAY = min(99, int(os.getenv("SQUARE_MAX_PER_DAY", "99")))
BUY_ENABLED = os.getenv("BUY_CONFIRMATION_ENABLED", "false").lower() == "true"

def api(url, params=None):
    for attempt in range(3):
        try:
            r = S.get(url, params=params, timeout=18)
            if r.status_code in (418, 429):
                time.sleep(2 + attempt * 3)
                continue
            r.raise_for_status()
            return r.json()
        except Exception as e:
            if attempt == 2:
                print("API ERROR", url, str(e)[:180])
                return None
            time.sleep(1 + attempt)

def load_state():
    try:
        d = json.loads(STATE.read_text())
    except Exception:
        d = {}
    for k, v in {"watchlist": {}, "signals": [], "square_day": "", "square_count": 0, "square_sent": {}}.items():
        if not isinstance(d.get(k), type(v)):
            d[k] = v
    return d

def save_state(d):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(d, indent=2))
    OUT.write_text(json.dumps({
        "updated": d.get("last_run"),
        "watchlist": list(d["watchlist"].values()),
        "signals": d["signals"][-500:]
    }, indent=2))

def klines(symbol, interval, limit=80):
    return api(BASE + "/api/v3/klines", {"symbol": symbol, "interval": interval, "limit": limit}) or []

def sma(a, n):
    return sum(a[-n:]) / n if len(a) >= n else 0

def analyze(row):
    sym = row["symbol"]
    candles = {}
    for tf in ("1h", "2h", "4h", "1d"):
        k = klines(sym, tf)
        if len(k) >= 55:
            closes = [float(x[4]) for x in k]
            highs = [float(x[2]) for x in k]
            lows = [float(x[3]) for x in k]
            vols = [float(x[5]) for x in k]
            avg_vol = sum(vols[-21:-1]) / 20 or 1
            candles[tf] = {
                "close": closes[-1], "ema20": sma(closes, 20), "ma50": sma(closes, 50),
                "volx": vols[-1] / avg_vol, "high20": max(highs[-20:]),
                "low20": min(lows[-20:]), "closes": closes[-60:]
            }
    if "1h" not in candles:
        return None
    m = candles["1h"]
    chg = float(row["priceChangePercent"])
    qv = float(row["quoteVolume"])
    score = min(100, round(
        min(22, max(0, (m["volx"] - 1) * 8)) +
        (15 if m["close"] > m["ema20"] else 0) +
        (12 if m["ema20"] > m["ma50"] else 0) +
        (10 if -3 <= chg <= 12 else 0) +
        (8 if m["close"] >= m["low20"] + (m["high20"]-m["low20"])*0.65 else 0) +
        (8 if len(candles) == 4 else 0) +
        (10 if qv >= 1_000_000 else 5 if qv >= 250_000 else 0)
    ))
    # Do not call a setup BUY without live Spot order-book + Futures confirmation.
    sell_pressure = m["close"] < m["ema20"] and chg < 0
    extended = chg > 25
    status = "WATCHLIST"
    if score >= MIN_SCORE and not extended and not sell_pressure:
        status = "PRE-PUMP"
    buy_ok = False
    if BUY_ENABLED and status == "PRE-PUMP":
        try:
            depth = api("https://api.binance.com/api/v3/depth", {"symbol": sym, "limit": 20})
            funding = api(FUT + "/fapi/v1/premiumIndex", {"symbol": sym})
            oi = api(FUT + "/fapi/v1/openInterest", {"symbol": sym})
            bids = sum(float(x[0])*float(x[1]) for x in depth["bids"])
            asks = sum(float(x[0])*float(x[1]) for x in depth["asks"])
            ratio = bids / max(asks, 1)
            fr = abs(float(funding["lastFundingRate"]))
            buy_ok = ratio >= 1.25 and fr <= 0.001 and bool(oi.get("openInterest"))
        except Exception as e:
            print("BUY gate unavailable", sym, str(e)[:100])
        if buy_ok:
            status = "BUY CONFIRMATION"
    return {
        "symbol": sym, "status": status, "score": score, "price": m["close"],
        "change_24h_pct": chg, "quote_volume_24h": qv, "volume_ratio_1h": round(m["volx"], 2),
        "sell_pressure": sell_pressure, "extended": extended, "timeframes": {
            t: {k:v for k,v in x.items() if k != "closes"} for t,x in candles.items()
        },
        "chart_closes": m["closes"], "updated": datetime.now(timezone.utc).isoformat()
    }

def make_chart(signal, filename, style_index):
    CHARTS.mkdir(parents=True, exist_ok=True)
    w, h = 1200, 675
    im = Image.new("RGB", (w,h), (7, 13, 15))
    d = ImageDraw.Draw(im)
    try:
        font_big = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 54)
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 25)
        small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 19)
    except:
        font_big = font = small = ImageFont.load_default()
    accents = [(38,220,150),(72,180,255),(190,130,255),(255,190,70)]
    accent = accents[style_index % len(accents)]
    d.text((55,35), "GEM EYE", font=font, fill=(180,210,200))
    d.text((55,82), signal["status"], font=font_big, fill=accent)
    d.text((58,155), "$" + signal["symbol"], font=font, fill=(245,250,248))
    d.text((58,198), "Score " + str(signal["score"]) + "/100", font=font, fill=(180,205,195))
    d.text((58,245), "24h " + str(round(signal["change_24h_pct"],2)) + "%  |  Volume " + str(signal["volume_ratio_1h"]) + "x", font=small, fill=(175,195,190))
    vals = signal.get("chart_closes") or []
    if len(vals) > 2:
        left, top, right, bottom = 60, 330, 1140, 590
        lo, hi = min(vals), max(vals)
        span = max(hi-lo, 1e-12)
        pts = [(left+i*(right-left)/(len(vals)-1), bottom-(v-lo)/span*(bottom-top)) for i,v in enumerate(vals)]
        for j in range(5):
            y = top+j*(bottom-top)/4
            d.line((left,y,right,y), fill=(31,53,52), width=1)
        d.line(pts, fill=accent, width=5)
        d.text((60,610), "1H PRICE STRUCTURE  |  Spot market data", font=small, fill=(130,160,150))
    d.text((60,640), "Research only • Not financial advice • GEM EYE", font=small, fill=(105,130,125))
    im.save(filename, quality=92)

def tag_name(symbol):
    base = symbol[:-4] if symbol.endswith("USDT") else symbol
    return base.replace("_","").replace("-","")

def build_post_text(signal, companions):
    coins = []
    for s in [signal["symbol"]] + [x["symbol"] for x in companions]:
        tag = "$" + tag_name(s)
        if tag not in coins:
            coins.append(tag)
        if len(coins) == 3:
            break
    # Fill any missing cashtags with broad, liquid candidates only.
    while len(coins) < 3:
        fallback = ["$BTC", "$ETH", "$BNB"]
        for x in fallback:
            if x not in coins:
                coins.append(x)
                break
    hashtags = []
    for s in [signal["symbol"]] + [x["symbol"] for x in companions]:
        h = "#" + tag_name(s)
        if h not in hashtags:
            hashtags.append(h)
        if len(hashtags) == 3:
            break
    while len(hashtags) < 3:
        for h in ("#Crypto", "#Binance", "#GEMEYE"):
            if h not in hashtags:
                hashtags.append(h)
                break
    status = signal["status"]
    expl = {
        "WATCHLIST": "Monitoring setup only. This is not a buy signal.",
        "PRE-PUMP": "Early setup is developing. Wait for confirmation; do not chase.",
        "BUY CONFIRMATION": "Spot order-book and Futures context passed the configured confirmation gate. Manage risk.",
        "TOP 3 FLASH SPIKE": "Fast momentum detected. This is a discovery alert, not a guaranteed pump or buy call."
    }.get(status, "Market research update.")
    question = "What do you think — watch or wait?"
    body = (f"{status}\n${tag_name(signal['symbol'])} setup | Score {signal['score']}/100\n"
            f"24h change: {signal['change_24h_pct']:.2f}% | 1h volume: {signal['volume_ratio_1h']}x\n"
            f"{expl}\n{question}\n\n"
            + " ".join(coins) + " \n" + " ".join(hashtags) + " ")
    return body

def publish_one(signal, companions, style):
    image_path = CHARTS / (signal["symbol"] + "_" + signal["status"].replace(" ","_") + ".png")
    make_chart(signal, image_path, style)
    text = build_post_text(signal, companions)
    env = os.environ.copy()
    env["BINANCE_SQUARE_OPENAPI_KEY"] = os.getenv("BINANCE_SQUARE_OPENAPI_KEY", "")
    cmd = ["node", "square/scripts/post-image.mjs", "--text", text, "--images", str(image_path)]
    r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=180)
    print(r.stdout[-1000:])
    if r.returncode != 0:
        print("SQUARE POST FAILED", r.stderr[-1000:])
        return False
    return "Success!" in r.stdout

def main():
    d = load_state()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if d.get("square_day") != today:
        d["square_day"], d["square_count"], d["square_sent"] = today, 0, {}
    info = api(BASE + "/api/v3/exchangeInfo")
    ticks = api(BASE + "/api/v3/ticker/24hr")
    if not info or not ticks:
        raise SystemExit("Binance Spot API unavailable")
    allowed = {x["symbol"] for x in info["symbols"] if x.get("status") == "TRADING" and x.get("quoteAsset") == "USDT" and x.get("isSpotTradingAllowed")}
    excluded = ("UPUSDT","DOWNUSDT","BULLUSDT","BEARUSDT")
    rows = [x for x in ticks if x["symbol"] in allowed and "BSTOCK" not in x["symbol"].upper() and not any(z in x["symbol"] for z in excluded)]
    rows.sort(key=lambda x: float(x["quoteVolume"]), reverse=True)
    print("Eligible Spot pairs:", len(rows))
    # Analyze a broad liquid-first universe; all eligible pairs remain visible in gainers selection.
    results = []
    for i, row in enumerate(rows[:220], 1):
        try:
            sig = analyze(row)
            if sig:
                results.append(sig)
                d["watchlist"][sig["symbol"]] = sig
        except Exception as e:
            print("Skip", row["symbol"], str(e)[:140])
        if i % 25 == 0:
            print("Scanned", i)
    # Flash spike = top three positive movers with minimum liquidity; never label as BUY.
    gainers = [r for r in rows if float(r["priceChangePercent"]) >= 3 and float(r["quoteVolume"]) >= 500000]
    gainers.sort(key=lambda x: (float(x["priceChangePercent"]), float(x["quoteVolume"])), reverse=True)
    flash_signals = []
    for row in gainers[:3]:
        flash_signals.append({
            "symbol": row["symbol"], "status": "TOP 3 FLASH SPIKE", "score": 0,
            "price": float(row["lastPrice"]), "change_24h_pct": float(row["priceChangePercent"]),
            "quote_volume_24h": float(row["quoteVolume"]), "volume_ratio_1h": 0,
            "chart_closes": [], "updated": datetime.now(timezone.utc).isoformat()
        })
    # Post candidates: all four categories; avoid repeats per UTC day.
    candidates = [x for x in results if x["status"] in ("WATCHLIST","PRE-PUMP","BUY CONFIRMATION")]
    candidates += flash_signals
    priority = {"BUY CONFIRMATION":4, "PRE-PUMP":3, "TOP 3 FLASH SPIKE":2, "WATCHLIST":1}
    candidates.sort(key=lambda x: (priority.get(x["status"],0), x["score"], x["change_24h_pct"]), reverse=True)
    remaining = max(0, min(MAX_PER_SCAN, MAX_PER_DAY - int(d.get("square_count",0))))
    posted = 0
    for sig in candidates:
        if posted >= remaining:
            break
        key = sig["symbol"] + "|" + sig["status"]
        if d["square_sent"].get(key) == today:
            continue
        companions = [x for x in results if x["symbol"] != sig["symbol"] and x["score"] >= 55][:10]
        # If not enough scored companions, use actual Binance gainers, not random coins.
        if len(companions) < 2:
            for row in gainers:
                if row["symbol"] != sig["symbol"] and all(x["symbol"] != row["symbol"] for x in companions):
                    companions.append({"symbol":row["symbol"]})
                if len(companions) >= 2:
                    break
        try:
            if publish_one(sig, companions[:2], posted):
                d["square_sent"][key] = today
                d["square_count"] += 1
                posted += 1
                print("Published", sig["symbol"], sig["status"], d["square_count"], "/ 99")
            else:
                print("Not marked sent; will retry next run:", key)
        except Exception as e:
            print("Post error", key, str(e)[:180])
    d["signals"] = (d["signals"] + results + flash_signals)[-500:]
    d["last_run"] = datetime.now(timezone.utc).isoformat()
    # keep 14-day watchlist
    d["watchlist"] = {k:v for k,v in d["watchlist"].items() if (datetime.now(timezone.utc)-datetime.fromisoformat(v["updated"])).days < 14}
    save_state(d)
    print("DONE | analyzed",len(results),"| posted",posted,"| daily total",d["square_count"])

if __name__ == "__main__":
    main()
