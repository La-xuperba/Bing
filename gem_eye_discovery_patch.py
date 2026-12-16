#!/usr/bin/env python3
"""GEM EYE Coin Discovery patcher. Run from ~/gem-eye: python gem_eye_discovery_patch.py"""
import urllib.request
from pathlib import Path

URL = "https://raw.githubusercontent.com/La-xuperba/Bing/main/bot.py"
req = urllib.request.Request(URL, headers={"User-Agent": "GEM-EYE-patcher"})
with urllib.request.urlopen(req, timeout=30) as response:
    source = response.read().decode("utf-8")

def replace_between(text, begin, end, replacement):
    a = text.find(begin)
    b = text.find(end, a + len(begin))
    if a < 0 or b < 0:
        raise RuntimeError("Expected code section not found: " + begin)
    return text[:a] + replacement.rstrip() + "\n\n" + text[b:]

new_analyze = r'''def analyze(row):
    """Any ONE of 1h/2h/4h/1d may pass; others are context, not blockers."""
    sym = row["symbol"]
    candles = {}
    chg = float(row["priceChangePercent"])
    qv = float(row["quoteVolume"])
    for tf in ("1h", "2h", "4h", "1d"):
        k = klines(sym, tf)
        if len(k) >= 55:
            closes = [float(x[4]) for x in k]
            highs = [float(x[2]) for x in k]
            lows = [float(x[3]) for x in k]
            vols = [float(x[5]) for x in k]
            avg_vol = sum(vols[-21:-1]) / 20 or 1
            hi20, lo20 = max(highs[-20:]), min(lows[-20:])
            close = closes[-1]
            ema20 = sma(closes, 20)
            ma50 = sma(closes, 50)
            volx = vols[-1] / avg_vol
            position = (close - lo20) / max(hi20 - lo20, 1e-12)
            # Each timeframe has its own independent pass test.
            tf_pass = volx >= 1.25 and close > ema20 and position >= 0.52 and chg <= 20
            tf_score = min(100, round(
                min(28, max(0, (volx - 1) * 10)) +
                (20 if close > ema20 else 0) +
                (15 if ema20 > ma50 else 0) +
                (15 if position >= 0.65 else 8 if position >= 0.52 else 0) +
                (10 if -8 <= chg <= 12 else 0) +
                (12 if qv >= 1_000_000 else 7 if qv >= 250_000 else 0)
            ))
            candles[tf] = {
                "close": close, "ema20": ema20, "ma50": ma50,
                "volx": volx, "high20": hi20, "low20": lo20,
                "position20": round(position, 3), "pass": bool(tf_pass),
                "score": tf_score, "closes": closes[-60:]
            }
    if not candles:
        return None
    passing = [t for t, v in candles.items() if v["pass"]]
    best_tf = max(candles, key=lambda t: candles[t]["score"])
    best = candles[best_tf]
    any_tf_pass = bool(passing)
    # Only block when every available timeframe is weak and 24h price change is negative.
    sell_pressure = chg < 0 and all(v["close"] < v["ema20"] for v in candles.values())
    extended = chg > 20
    score = best["score"]
    status = "WATCHLIST"
    # Passing ANY timeframe qualifies the coin for PRE-PUMP review; it is not a BUY.
    if any_tf_pass and not extended and not sell_pressure:
        status = "PRE-PUMP"
    # BUY remains disabled until robust Spot order-flow checks are implemented.
    return {
        "symbol": sym, "status": status, "score": score, "best_timeframe": best_tf,
        "passing_timeframes": passing, "any_timeframe_pass": any_tf_pass,
        "price": best["close"], "change_24h_pct": chg, "quote_volume_24h": qv,
        "volume_ratio_1h": round(candles.get("1h", best)["volx"], 2),
        "sell_pressure": sell_pressure, "extended": extended,
        "timeframes": {t: {k:v for k,v in x.items() if k != "closes"} for t,x in candles.items()},
        "chart_closes": best["closes"],
        "updated": datetime.now(timezone.utc).isoformat()
    }
'''

new_main = r'''def main():
    d = load_state()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if d.get("square_day") != today:
        d["square_day"], d["square_count"], d["square_sent"] = today, 0, {}
    info = api(BASE + "/api/v3/exchangeInfo")
    ticks = api(BASE + "/api/v3/ticker/24hr")
    if not info or not ticks:
        raise SystemExit("Binance Spot API unavailable")

    # Discover and record the FULL eligible active Spot USDT universe.
    meta = {x["symbol"]: x for x in info["symbols"]}
    allowed = {
        x["symbol"] for x in info["symbols"]
        if x.get("status") == "TRADING" and x.get("quoteAsset") == "USDT"
        and x.get("isSpotTradingAllowed")
    }
    excluded = ("UPUSDT", "DOWNUSDT", "BULLUSDT", "BEARUSDT")
    rows = [x for x in ticks if x["symbol"] in allowed
            and "BSTOCK" not in x["symbol"].upper()
            and not any(z in x["symbol"] for z in excluded)]
    rows.sort(key=lambda x: float(x.get("quoteVolume", 0)), reverse=True)
    now_ms = int(time.time() * 1000)
    discovery = []
    for row in rows:
        sym = row["symbol"]
        m = meta.get(sym, {})
        onboard = int(m.get("onboardDate", 0) or 0)
        discovery.append({
            "symbol": sym, "base_asset": m.get("baseAsset"),
            "quote_asset": m.get("quoteAsset"),
            "quote_volume_24h": float(row.get("quoteVolume", 0)),
            "change_24h_pct": float(row.get("priceChangePercent", 0)),
            "trade_count_24h": int(row.get("count", 0) or 0),
            "new_listing": bool(onboard and now_ms - onboard <= 45 * 86400000),
            "onboard_date_ms": onboard or None
        })
    d["discovery"] = discovery
    print("FULL DISCOVERY | eligible Spot USDT pairs:", len(discovery))

    # All eligible pairs are discovered; a staged shortlist receives the expensive 4-TF scan.
    row_by_symbol = {x["symbol"]: x for x in rows}
    ranked = sorted(rows, key=lambda x: (
        min(float(x.get("quoteVolume", 0)), 20_000_000) ** 0.35 *
        (1 + min(int(x.get("count", 0) or 0), 50000) / 50000) *
        (1 + min(max(float(x.get("priceChangePercent", 0)), 0), 12) / 30)
    ), reverse=True)
    shortlist = {x["symbol"]: x for x in ranked[:90]}
    for item in discovery:
        if item["new_listing"] and item["symbol"] in row_by_symbol:
            shortlist[item["symbol"]] = row_by_symbol[item["symbol"]]
    for sym in list(d.get("watchlist", {}).keys()):
        if sym in row_by_symbol:
            shortlist[sym] = row_by_symbol[sym]
    scan_rows = list(shortlist.values())[:130]
    print("DEEP ANALYSIS shortlist:", len(scan_rows), "| any one timeframe can pass")

    results = []
    for i, row in enumerate(scan_rows, 1):
        try:
            sig = analyze(row)
            if sig:
                results.append(sig)
                d["watchlist"][sig["symbol"]] = sig
        except Exception as e:
            print("Skip", row["symbol"], str(e)[:140])
        if i % 20 == 0:
            print("Deep scanned", i, "/", len(scan_rows))

    # Separate momentum alerts; not buy signals and not guaranteed pump calls.
    gainers = [r for r in rows if 3 <= float(r["priceChangePercent"]) <= 35
               and float(r["quoteVolume"]) >= 500000]
    gainers.sort(key=lambda x: (float(x.get("priceChangePercent", 0)),
                                float(x.get("quoteVolume", 0))), reverse=True)
    flash_signals = []
    for row in gainers[:3]:
        flash_signals.append({
            "symbol": row["symbol"], "status": "TOP 3 FLASH SPIKE", "score": 0,
            "price": float(row["lastPrice"]),
            "change_24h_pct": float(row["priceChangePercent"]),
            "quote_volume_24h": float(row["quoteVolume"]),
            "volume_ratio_1h": 0, "chart_closes": [],
            "updated": datetime.now(timezone.utc).isoformat()
        })

    candidates = [x for x in results if x["status"] in ("WATCHLIST", "PRE-PUMP")]
    candidates += flash_signals
    priority = {"BUY CONFIRMATION": 4, "PRE-PUMP": 3,
                "TOP 3 FLASH SPIKE": 2, "WATCHLIST": 1}
    candidates.sort(key=lambda x: (priority.get(x["status"], 0), x["score"],
                                   x["change_24h_pct"]), reverse=True)
    remaining = max(0, min(MAX_PER_SCAN, MAX_PER_DAY - int(d.get("square_count", 0))))
    posted = 0
    for sig in candidates:
        if posted >= remaining:
            break
        key = sig["symbol"] + "|" + sig["status"]
        if d["square_sent"].get(key) == today:
            continue
        companions = [x for x in results if x["symbol"] != sig["symbol"] and x["score"] >= 55][:10]
        if len(companions) < 2:
            for row in gainers:
                if row["symbol"] != sig["symbol"] and all(x["symbol"] != row["symbol"] for x in companions):
                    companions.append({"symbol": row["symbol"]})
                if len(companions) >= 2:
                    break
        try:
            if publish_one(sig, companions[:2], posted):
                d["square_sent"][key] = today
                d["square_count"] += 1
                posted += 1
                print("Published", sig["symbol"], sig["status"], d["square_count"])
            else:
                print("Not marked sent; will retry next run:", key)
        except Exception as e:
            print("Post error", key, str(e)[:180])

    d["signals"] = (d["signals"] + results + flash_signals)[-500:]
    d["last_run"] = datetime.now(timezone.utc).isoformat()
    d["watchlist"] = {k: v for k, v in d["watchlist"].items()
                       if (datetime.now(timezone.utc) - datetime.fromisoformat(v["updated"])).days < 14}
    save_state(d)
    print("DONE | discovered", len(discovery), "| deeply analyzed", len(results),
          "| posted", posted, "| daily total", d["square_count"])
'''

source = replace_between(source, "def analyze(row):", "\ndef make_chart(", new_analyze)
source = replace_between(source, "def main():", '\nif __name__ == "__main__":', new_main)
source = source.replace(
    '"watchlist": list(d["watchlist"].values()),\n        "signals": d["signals"][-500:]',
    '"watchlist": list(d["watchlist"].values()),\n        "discovery": d.get("discovery", []),\n        "signals": d["signals"][-500:]'
)
out = Path("bot.py.new")
out.write_text(source, encoding="utf-8")
print("Created:", out.resolve())
print("Original bot.py is unchanged. Review bot.py.new, then replace bot.py after testing.")
