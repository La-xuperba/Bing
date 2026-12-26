#!/usr/bin/env python3
"""
Crypto Early-Activity Detection Bot (Termux-Ready, Zero External Packages)
- Python 3 stdlib only (no pip install needed)
- Uses strictly live public APIs & CLOSED candles (OKX Spot/SWAP, CoinGecko,
  Binance Vision Spot cross-check, DexScreener, GoPlus Security)
- Default loop: scans every 15 minutes; skips repeats unless score delta >= 0.40

Usage in Termux:
  python bot.py --once          # run a single scan now
  python bot.py                 # loop every 15 minutes (900s)
  python bot.py --interval 600  # loop every 10 minutes
  python bot.py --notify        # also send Termux notification (if Termux:API installed)
  python bot.py --reset-state   # clear deduplication memory

Optional Telegram push alerts (set env vars before running):
  export TELEGRAM_BOT_TOKEN="your_bot_token"
  export TELEGRAM_CHAT_ID="your_chat_id"
"""

import argparse
import concurrent.futures
import datetime as dt
import json
import math
import os
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
import html
import re
import uuid
from datetime import datetime, timezone
from square_publish import publish_image_post

# ==================== CONFIG ====================
REPORT_TZ_HOURS = 6             # Bangladesh Standard Time (UTC+6)
MIN_VOLUME_USDT = 1_000_000.0   # 24h quote volume floor
MAX_SPREAD_BPS = 25.0           # max bid-ask spread (0.25%)
MA4H_EXT_MAX_PCT = 6.0          # [X]% max 4h extension above 20-period MA
PUMP_24H_MAX_PCT = 15.0         # [Y]% 24h change ceiling
SELL_TAX_MAX_PCT = 5.0          # [Z]% max sell tax
TOP10_HOLDER_MAX_PCT = 50.0     # [H]% max top-10 raw holder %
DEX_LIQ_MIN_USD = 500_000.0     # [L] min DEX liquidity (for non-L1 tokens)
EXTREME_FUNDING_ABS = 0.0010    # ±0.10% per 8h hard funding cap
CROWDED_LS_HIGH = 3.00          # L/S ratio high hard cap
CROWDED_LS_LOW = 0.45           # L/S ratio low hard cap
MIN_DEPTH_2PCT_USDT = 50_000.0  # min combined ±2% orderbook depth
WASH_RATIO_MAX = 25.0           # 1h quote vol / combined ±2% depth
SCORE_THRESHOLD = 4.0           # min score out of 6.0 to report
PRIOR_QUIET_N = 12              # closed 1h candles for quiet box
DEDUP_SCORE_DELTA = 0.40        # repeat only if |score delta| >= this
MAX_STAGE1_PAIRS = 140          # cap scanned pairs for mobile speed
STAGE2_TOP_N = 35               # deep-score top N by 1h vol ratio
ENRICH_TOP_N = 6                # run DexScreener/GoPlus/Binance check on top N passed
DEFAULT_INTERVAL_SEC = 900      # 15 minutes

DATA_DIR = Path.home() / "early_activity_bot"
DATA_DIR.mkdir(parents=True, exist_ok=True)
STATE_FILE = DATA_DIR / "last_scan_state.json"
LOG_FILE = DATA_DIR / "latest_report.txt"
JSON_FILE = DATA_DIR / "latest_scan.json"

EXTRA_EXCLUDES = {
    "EUR", "GBP", "AUD", "CAD", "CHF", "JPY", "TRY", "BRL", "SGD",
    "USDT", "USDC", "USDS", "USDE", "DAI", "TUSD", "BUSD", "FDUSD",
    "PYUSD", "RLUSD", "USDG", "USD1", "USDD", "USDF", "USD0", "EURC",
    "EURCV", "GHO", "FRAX", "CRVUSD", "GUSD", "USDP", "LUSD", "SUSD",
    "XAUT", "PAXG",
}

CHAIN_TO_GOPLUS = {
    "ethereum": "1",
    "bsc": "56",
    "binance-smart-chain": "56",
    "polygon": "137",
    "polygon-pos": "137",
    "arbitrum": "42161",
    "arbitrum-one": "42161",
    "base": "8453",
    "optimism": "10",
    "optimistic-ethereum": "10",
    "avalanche": "43114",
    "solana": "solana",
}

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; EarlyActivityBot/1.0)"}
DISCLAIMER = "Not financial advice. Early signals often fail and can reverse quickly. Do your own research."


# ==================== HELPERS ====================
def fetch_json(url, timeout=12, retries=2):
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(0.5 * (attempt + 1))
    raise last_err


def fmt_tz(ts_ms=None):
    d = dt.datetime.now(dt.timezone.utc) if ts_ms is None else dt.datetime.fromtimestamp(ts_ms / 1000.0, tz=dt.timezone.utc)
    tz = dt.timezone(dt.timedelta(hours=REPORT_TZ_HOURS))
    return d.astimezone(tz).strftime(f"%Y-%m-%d %H:%M:%S UTC+{REPORT_TZ_HOURS}")


def send_telegram(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False
    # Telegram message limit is 4096 chars; split cleanly
    chunks = [text[i:i + 3900] for i in range(0, len(text), 3900)]
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for chunk in chunks:
        data = urllib.parse.urlencode({"chat_id": chat_id, "text": chunk, "disable_web_page_preview": "true"}).encode()
        try:
            req = urllib.request.Request(url, data=data, headers=HEADERS, method="POST")
            urllib.request.urlopen(req, timeout=12).read()
        except Exception as e:
            print(f"[Telegram ERR] {e}", flush=True)
            return False
    return True


def send_termux_notify(title, body):
    if not shutil.which("termux-notification"):
        return False
    try:
        subprocess.run(
            ["termux-notification", "--title", title, "--content", body[:500]],
            timeout=8, check=False
        )
        return True
    except Exception:
        return False


def sma(vals, n):
    return (sum(vals[-n:]) / n) if len(vals) >= n else None


def true_ranges(candles):
    trs = []
    for i in range(1, len(candles)):
        pc = candles[i - 1]["c"]
        trs.append(max(candles[i]["h"] - candles[i]["l"], abs(candles[i]["h"] - pc), abs(candles[i]["l"] - pc)))
    return trs


def parse_closed_candles(raw):
    """OKX candle: [ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm]. Closed only."""
    out = []
    for r in raw:
        if len(r) >= 9 and str(r[8]) == "1":
            out.append({
                "ts": int(r[0]), "o": float(r[1]), "h": float(r[2]),
                "l": float(r[3]), "c": float(r[4]), "vol_quote": float(r[7]),
            })
    out.sort(key=lambda x: x["ts"])
    return out


def fetch_okx_candles(inst_id, bar, total_needed):
    all_rows = {}
    first_limit = min(300, max(total_needed + 2, 100))
    res = fetch_json(f"https://www.okx.com/api/v5/market/candles?instId={inst_id}&bar={bar}&limit={first_limit}")
    oldest = None
    for row in res.get("data") or []:
        ts = int(row[0])
        all_rows[ts] = row
        oldest = ts if (oldest is None or ts < oldest) else oldest

    after = oldest
    pages = 0
    while len([r for r in all_rows.values() if str(r[8]) == "1"]) < total_needed and after is not None and pages < 4:
        pages += 1
        res = fetch_json(f"https://www.okx.com/api/v5/market/history-candles?instId={inst_id}&bar={bar}&limit=100&after={after}")
        data = res.get("data") or []
        if not data:
            break
        new_oldest = None
        for row in data:
            ts = int(row[0])
            all_rows.setdefault(ts, row)
            new_oldest = ts if (new_oldest is None or ts < new_oldest) else new_oldest
        if new_oldest is None or new_oldest == after:
            break
        after = new_oldest
        time.sleep(0.05)
    return parse_closed_candles(list(all_rows.values()))


# ==================== MARKET DATA ====================
def get_exclusions():
    top10_syms = set()
    top10_list = []
    stables = set(EXTRA_EXCLUDES)
    gaps = []
    try:
        m = fetch_json("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc&per_page=20&page=1")
        for c in m:
            rank = c.get("market_cap_rank")
            if rank and rank <= 10:
                sym = c["symbol"].upper()
                top10_syms.add(sym)
                top10_list.append(sym)
    except Exception as e:
        gaps.append(f"CoinGecko top-10 unavailable: {e}")

    try:
        sc = fetch_json("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&category=stablecoins&order=market_cap_desc&per_page=200&page=1")
        for c in sc:
            stables.add(c["symbol"].upper())
    except Exception as e:
        gaps.append(f"CoinGecko stablecoins list fallback used: {e}")

    return top10_list, top10_syms, stables, gaps


def orderbook_stats(inst_id, ct_val=1.0, is_swap=False):
    res = fetch_json(f"https://www.okx.com/api/v5/market/books?instId={inst_id}&sz=400")
    d = (res.get("data") or [{}])[0]
    bids, asks = d.get("bids") or [], d.get("asks") or []
    if not bids or not asks:
        return None
    bb, ba = float(bids[0][0]), float(asks[0][0])
    mid = (bb + ba) / 2.0
    spread_bps = ((ba - bb) / mid * 10000.0) if mid > 0 else 9999.0
    mult = ct_val if is_swap else 1.0
    b2 = sum(float(p) * float(s) * mult for p, s, *_ in bids if float(p) >= mid * 0.98)
    a2 = sum(float(p) * float(s) * mult for p, s, *_ in asks if float(p) <= mid * 1.02)
    b_cov = (mid - float(bids[-1][0])) / mid * 100.0
    a_cov = (float(asks[-1][0]) - mid) / mid * 100.0
    return {
        "spread_bps": round(spread_bps, 2),
        "bid_2pct": round(b2, 2),
        "ask_2pct": round(a2, 2),
        "total_2pct": round(b2 + a2, 2),
        "ba_ratio": round(b2 / a2, 3) if a2 > 0 else 0.0,
        "covers_2pct": (b_cov >= 2.0 and a_cov >= 2.0),
    }


def fetch_futures(swap_id, sym, ct_val):
    out = {
        "oi_usd": None, "oi_1h_ccy": None, "oi_4h_ccy": None, "oi_24h_ccy": None,
        "funding": None, "ls_1h": None, "ls_4h_ago": None,
        "liq_long": 0.0, "liq_short": 0.0, "liq_n": 0, "gaps": [],
    }
    try:
        rows = sorted(
            fetch_json(f"https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-history?instId={swap_id}&period=1H&limit=30").get("data") or [],
            key=lambda x: int(x[0]),
        )
        if rows:
            oi_ccy, oi_usd = float(rows[-1][2]), float(rows[-1][3])
            out["oi_usd"] = round(oi_usd, 2)
            if len(rows) >= 2 and float(rows[-2][2]) > 0:
                out["oi_1h_ccy"] = round((oi_ccy - float(rows[-2][2])) / float(rows[-2][2]) * 100, 2)
            if len(rows) >= 5 and float(rows[-5][2]) > 0:
                out["oi_4h_ccy"] = round((oi_ccy - float(rows[-5][2])) / float(rows[-5][2]) * 100, 2)
            if len(rows) >= 25 and float(rows[-25][2]) > 0:
                out["oi_24h_ccy"] = round((oi_ccy - float(rows[-25][2])) / float(rows[-25][2]) * 100, 2)
    except Exception as e:
        out["gaps"].append(f"oi:{e}")

    try:
        d = (fetch_json(f"https://www.okx.com/api/v5/public/funding-rate?instId={swap_id}").get("data") or [{}])[0]
        if d.get("fundingRate") is not None:
            out["funding"] = float(d["fundingRate"])
    except Exception as e:
        out["gaps"].append(f"funding:{e}")

    try:
        rows = sorted(
            fetch_json(f"https://www.okx.com/api/v5/rubik/stat/contracts/long-short-account-ratio?ccy={sym}&period=1H").get("data") or [],
            key=lambda x: int(x[0]),
        )
        if rows:
            out["ls_1h"] = float(rows[-1][1])
            if len(rows) >= 5:
                out["ls_4h_ago"] = float(rows[-5][1])
    except Exception as e:
        out["gaps"].append(f"ls:{e}")

    try:
        fam = swap_id.replace("-SWAP", "")
        r = fetch_json(f"https://www.okx.com/api/v5/public/liquidation-orders?instType=SWAP&mgnMode=cross&state=filled&instFamily={fam}&limit=100")
        cutoff = int(time.time() * 1000) - 86400 * 1000
        l_usd = s_usd = 0.0
        n = 0
        for g in r.get("data") or []:
            for d in g.get("details") or []:
                if int(d.get("ts") or d.get("time") or 0) < cutoff:
                    continue
                notional = float(d.get("sz") or 0) * float(d.get("bkPx") or 0) * ct_val
                if d.get("posSide") == "long" or (d.get("posSide") in ("net", "", None) and d.get("side") == "sell"):
                    l_usd += notional
                else:
                    s_usd += notional
                n += 1
        out["liq_long"], out["liq_short"], out["liq_n"] = round(l_usd, 2), round(s_usd, 2), n
    except Exception as e:
        out["gaps"].append(f"liq:{e}")
    return out


# ==================== SCORING ====================
def analyze_pair(cand):
    sym = cand["sym"]
    primary_type = "SPOT" if (cand["spot_id"] and cand["spot_vol"] >= MIN_VOLUME_USDT) else "SWAP"
    pid = cand["spot_id"] if primary_type == "SPOT" else cand["swap_id"]
    tk = cand["spot_tk"] if primary_type == "SPOT" else cand["swap_tk"]
    last = float(tk["last"])
    open24 = float(tk["open24h"])
    chg24 = ((last - open24) / open24 * 100.0) if open24 > 0 else 0.0

    res = {
        "sym": sym,
        "market": f"OKX {'Spot' if primary_type == 'SPOT' else 'SWAP'}",
        "pair": pid,
        "swap_id": cand["swap_id"],
        "ct_val": cand["ct_val"],
        "last": last,
        "chg24h": round(chg24, 2),
        "spot_vol": round(cand["spot_vol"], 0),
        "swap_vol": round(cand["swap_vol"], 0),
        "flags": [],
        "gaps": [],
        "rejected": False,
        "reject_reasons": [],
    }

    try:
        c15 = fetch_okx_candles(pid, "15m", 40)
        c1h = fetch_okx_candles(pid, "1H", 180)
        c4h = fetch_okx_candles(pid, "4H", 40)
        c1d = fetch_okx_candles(pid, "1D", 25)
    except Exception as e:
        res["gaps"].append(f"candles:{e}")
        return res

    if len(c1h) < 170 or len(c15) < 22 or len(c4h) < 22 or len(c1d) < 15:
        res["gaps"].append("insufficient closed candles")
        return res

    # S1: Volume expansion (closed 1h vs prior 168 closed 1h avg)
    last_1h = c1h[-1]
    avg_1h = sum(x["vol_quote"] for x in c1h[-169:-1]) / 168.0
    vol_r = (last_1h["vol_quote"] / avg_1h) if avg_1h > 0 else 0.0
    prev_vol_r = (c1h[-2]["vol_quote"] / avg_1h) if avg_1h > 0 else 0.0
    chg_1h = ((last_1h["c"] - last_1h["o"]) / last_1h["o"] * 100.0) if last_1h["o"] > 0 else 0.0
    s1 = 1.0 if vol_r >= 3.0 else ((vol_r - 1.5) / 1.5 if vol_r >= 1.5 else 0.0)

    # S2: Quiet-before-move (prior N closed 1h ATR vs 20d ATR scaled by sqrt(24))
    tr_1d = true_ranges(c1d)
    atr_20d = sum(tr_1d[-20:]) / min(20, len(tr_1d))
    atr_1h_eq = atr_20d / math.sqrt(24.0)
    tr_1h = true_ranges(c1h)
    prior_atr = sum(tr_1h[-(PRIOR_QUIET_N + 1):-1]) / PRIOR_QUIET_N
    comp = (prior_atr / atr_1h_eq) if atr_1h_eq > 0 else 99.0
    exp = ((last_1h["h"] - last_1h["l"]) / prior_atr) if prior_atr > 0 else 0.0
    box = c1h[-(PRIOR_QUIET_N + 1):-1]
    box_lo, box_hi = min(x["l"] for x in box), max(x["h"] for x in box)
    broke_hi = last_1h["c"] > box_hi
    broke_lo = last_1h["c"] < box_lo
    c_sc = 1.0 if comp <= 0.75 else (max(0.0, (1.0 - comp) / 0.25) if comp < 1.0 else 0.0)
    e_sc = 1.0 if exp >= 1.5 else (max(0.0, (exp - 1.0) / 0.5) if exp > 1.0 else 0.0)
    s2 = 0.5 * c_sc + 0.5 * e_sc

    # S3: MTF alignment (closed candles)
    ma15 = sma([x["c"] for x in c15], 20)
    ma1h = sma([x["c"] for x in c1h], 20)
    ma4h = sma([x["c"] for x in c4h], 20)
    ab15 = c15[-1]["c"] > ma15
    ab1h = c1h[-1]["c"] > ma1h
    ext4h = ((c4h[-1]["c"] - ma4h) / ma4h * 100.0) if ma4h else 0.0
    ok4h = (-2.0 <= ext4h <= MA4H_EXT_MAX_PCT)
    s3 = (0.35 if ab15 else 0.0) + (0.35 if ab1h else 0.0) + (0.30 if ok4h else (0.15 if ext4h < -2.0 else 0.0))
    if ext4h > MA4H_EXT_MAX_PCT:
        res["flags"].append(f"4h +{ext4h:.2f}% > {MA4H_EXT_MAX_PCT}% MA20 cap")

    # S4: Not already pumped
    if chg24 >= PUMP_24H_MAX_PCT:
        s4 = 0.0
        res["flags"].append(f"24h {chg24:+.2f}% >= {PUMP_24H_MAX_PCT}% cap")
    elif chg24 >= 10.0:
        s4 = (PUMP_24H_MAX_PCT - chg24) / (PUMP_24H_MAX_PCT - 10.0)
    elif chg24 >= -2.0:
        s4 = 1.0
    else:
        s4 = 0.5 if chg24 >= -6.0 else 0.25

    # S6: Order book support & wash-trading filter
    ob = None
    s6 = 0.0
    wash_r = None
    try:
        ob = orderbook_stats(pid, cand["ct_val"], is_swap=(primary_type == "SWAP"))
    except Exception as e:
        res["gaps"].append(f"book:{e}")
    if ob:
        s6 = 1.0 if ob["ba_ratio"] >= 1.0 else (max(0.0, (ob["ba_ratio"] - 0.75) / 0.25) if ob["ba_ratio"] >= 0.75 else 0.0)
        wash_r = round(last_1h["vol_quote"] / ob["total_2pct"], 2) if ob["total_2pct"] > 0 else 999.0
        if not ob["covers_2pct"]:
            res["flags"].append("Book top-400 narrower than ±2%")
        if ob["total_2pct"] < MIN_DEPTH_2PCT_USDT:
            res["rejected"] = True
            res["reject_reasons"].append(f"Thin ±2% depth ${ob['total_2pct']:,.0f}")
        elif vol_r >= 2.5 and wash_r > WASH_RATIO_MAX:
            res["rejected"] = True
            res["reject_reasons"].append(f"Wash-risk vol/depth {wash_r:.1f}x")
    else:
        res["gaps"].append("orderbook missing")

    # S5: Futures confirmation
    fut = None
    s5 = None
    if cand["swap_id"]:
        fut = fetch_futures(cand["swap_id"], sym, cand["ct_val"])
        if fut["gaps"]:
            res["gaps"].extend(fut["gaps"])
        fr, ls = fut["funding"], fut["ls_1h"]
        o1, o4 = fut["oi_1h_ccy"], fut["oi_4h_ccy"]
        if fr is not None and abs(fr) > EXTREME_FUNDING_ABS:
            res["rejected"] = True
            res["reject_reasons"].append(f"Extreme funding {fr*100:.4f}%")
        elif fr is not None and abs(fr) > 0.0005:
            res["flags"].append(f"Elevated funding {fr*100:.4f}%")
        if ls is not None and (ls > CROWDED_LS_HIGH or ls < CROWDED_LS_LOW):
            res["rejected"] = True
            res["reject_reasons"].append(f"Crowded L/S {ls:.2f}")
        elif ls is not None and (ls > 2.3 or ls < 0.6):
            res["flags"].append(f"Skewed L/S {ls:.2f}")

        oi_sc = 0.0
        if o1 is not None and o4 is not None:
            oi_sc = 1.0 if (o1 > 0.5 and o4 > 1.0) else (0.6 if (o1 > 0 or o4 > 0.5) else (0.25 if o4 > -0.5 else 0.0))
        elif o1 is not None:
            oi_sc = 0.7 if o1 > 0.5 else (0.35 if o1 > 0 else 0.0)
        if chg_1h < -1.0 and (o1 or 0) > 0.5:
            oi_sc *= 0.4
            res["flags"].append("OI rising on red 1h candle")
        fr_sc = 1.0 if (fr is not None and abs(fr) <= 0.00025) else (0.6 if (fr is not None and abs(fr) <= 0.0005) else 0.0)
        s5 = 0.65 * oi_sc + 0.35 * fr_sc
    else:
        res["gaps"].append("no OKX SWAP market")

    if broke_lo:
        res["flags"].append("Closed 1h broke BELOW 12h box low")
    if chg_1h < 0 and vol_r >= 2.0:
        res["flags"].append(f"High-vol closed 1h was RED ({chg_1h:+.2f}%)")

    vals = [s1, s2, s3, s4, s6] + ([s5] if s5 is not None else [])
    res.update({
        "score": round(sum(vals), 2),
        "max_score": float(len(vals)),
        "scores": {"S1_vol": round(s1, 2), "S2_qbm": round(s2, 2), "S3_mtf": round(s3, 2), "S4_np": round(s4, 2), "S5_fut": (round(s5, 2) if s5 is not None else None), "S6_ob": round(s6, 2)},
        "closed_1h_ts": fmt_tz(last_1h["ts"]),
        "vol_ratio_1h": round(vol_r, 2),
        "prev_vol_ratio_1h": round(prev_vol_r, 2),
        "chg_1h": round(chg_1h, 2),
        "comp": round(comp, 2),
        "exp": round(exp, 2),
        "box": [box_lo, box_hi],
        "broke_hi": broke_hi,
        "ma1h": round(ma1h, 8),
        "ext4h_pct": round(ext4h, 2),
        "ob": ob,
        "wash_r": wash_r,
        "fut": fut,
        "cross": {},
        "chart_closes": [x["c"] for x in c1h[-60:]],  # real closed 1h closes only
    })
    return res


# ==================== CROSS-CHECK & ON-CHAIN ====================
def enrich_candidate(r):
    sym = r["sym"]
    okx_px = r["last"]
    # 1) Binance Vision Spot cross-check
    try:
        pair = f"{sym}USDT"
        t = fetch_json(f"https://data-api.binance.vision/api/v3/ticker/24hr?symbol={pair}", timeout=8, retries=1)
        kl = fetch_json(f"https://data-api.binance.vision/api/v3/klines?symbol={pair}&interval=1h&limit=171", timeout=8, retries=1)[:-1]
        b_vr = None
        if len(kl) >= 169:
            avg7 = sum(float(x[7]) for x in kl[-169:-1]) / 168.0
            b_vr = round(float(kl[-1][7]) / avg7, 2) if avg7 > 0 else None
        r["cross"]["binance"] = {
            "pair": pair, "vol24h": round(float(t["quoteVolume"]), 0),
            "chg24h": round(float(t["priceChangePercent"]), 2), "vol_ratio_1h": b_vr,
        }
    except Exception:
        r["cross"]["binance"] = None

    # 2) OKX SWAP orderbook when Spot is primary
    if r["market"] == "OKX Spot" and r["swap_id"]:
        try:
            r["cross"]["swap_ob"] = orderbook_stats(r["swap_id"], r["ct_val"], is_swap=True)
        except Exception:
            pass

    # 3) DexScreener + GoPlus audit (strict price match & spoof guard)
    try:
        ds = fetch_json(f"https://api.dexscreener.com/latest/dex/search?q={urllib.parse.quote(sym)}", timeout=10, retries=1)
        matched = []
        for p in ds.get("pairs") or []:
            if (p.get("baseToken") or {}).get("symbol", "").upper() != sym:
                continue
            pu = float(p.get("priceUsd") or 0)
            if pu > 0 and abs(pu - okx_px) / max(okx_px, 1e-12) < 0.15:
                matched.append(p)
        matched.sort(key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0), reverse=True)
        if matched:
            top = matched[0]
            chain = top.get("chainId")
            addr = top["baseToken"]["address"]
            liq = float((top.get("liquidity") or {}).get("usd") or 0)
            gp = CHAIN_TO_GOPLUS.get(chain)
            audit = {"chain": chain, "dex": top.get("dexId"), "addr": addr, "liq_usd": round(liq, 0), "vol24h_usd": round(float((top.get("volume") or {}).get("h24") or 0), 0)}
            if gp:
                u = f"https://api.gopluslabs.io/api/v1/solana/token_security?contract_addresses={addr}" if gp == "solana" else f"https://api.gopluslabs.io/api/v1/token_security/{gp}?contract_addresses={addr}"
                gd = (fetch_json(u, timeout=10, retries=1).get("result") or {})
                info = gd.get(addr.lower()) or gd.get(addr) or {}
                if info:
                    hs = info.get("holders") or []
                    holders_n = int(info.get("holder_count") or 0)
                    top10 = round(sum(float(h.get("percent", 0)) * 100 for h in hs[:10]), 2)
                    # Ignore obvious spoofed clones with tiny holder counts (EVM & Solana)
                    if holders_n < 150 and top10 > 95:
                        audit["spoof_skipped"] = True
                    else:
                        audit["holders"] = holders_n
                        audit["top10_raw_pct"] = top10
                        if gp == "solana":
                            audit["mintable"] = (info.get("mintable") or {}).get("status")
                            audit["freezable"] = (info.get("freezable") or {}).get("status")
                        else:
                            audit["honeypot"] = info.get("is_honeypot")
                            audit["sell_tax_pct"] = float(info.get("sell_tax") or 0) * 100.0
                            audit["mintable"] = info.get("is_mintable")
                            lps = info.get("lp_holders") or []
                            audit["lp_locked_pct"] = round(sum(float(h.get("percent", 0)) * 100 for h in lps if h.get("is_locked") == 1), 2)
                        # Hard risk flags from GoPlus/DexScreener
                        if audit.get("honeypot") == "1" or (audit.get("sell_tax_pct") or 0) > SELL_TAX_MAX_PCT:
                            r["rejected"] = True
                            r["reject_reasons"].append("Honeypot or high sell tax")
                        if liq < DEX_LIQ_MIN_USD and holders_n > 0:
                            r["flags"].append(f"DEX liq ${liq:,.0f} < ${DEX_LIQ_MIN_USD:,.0f}")
                        if top10 > TOP10_HOLDER_MAX_PCT:
                            r["flags"].append(f"Top-10 raw holders {top10:.1f}% > {TOP10_HOLDER_MAX_PCT:.0f}% (check CEX/treasury tags)")
            if not audit.get("spoof_skipped"):
                r["cross"]["onchain"] = audit
    except Exception as e:
        r["gaps"].append(f"onchain:{e}")


# ==================== SCAN RUNNER ====================
def run_scan(notify=False):
    ts_ms = int(time.time() * 1000)
    print(f"\n[{fmt_tz(ts_ms)}] Running early-activity scan...", flush=True)

    top10_list, top10_syms, stables, excl_gaps = get_exclusions()
    spot_insts = {x["instId"]: x for x in fetch_json("https://www.okx.com/api/v5/public/instruments?instType=SPOT")["data"] if x["state"] == "live" and x["quoteCcy"] == "USDT"}
    swap_insts = {x["instId"]: x for x in fetch_json("https://www.okx.com/api/v5/public/instruments?instType=SWAP")["data"] if x["state"] == "live" and x.get("instCategory") == "1" and x["instId"].endswith("-USDT-SWAP")}
    spot_tks = {x["instId"]: x for x in fetch_json("https://www.okx.com/api/v5/market/tickers?instType=SPOT")["data"] if x["instId"] in spot_insts}
    swap_tks = {x["instId"]: x for x in fetch_json("https://www.okx.com/api/v5/market/tickers?instType=SWAP")["data"] if x["instId"] in swap_insts}

    by_sym = {}
    for iid, t in spot_tks.items():
        sym = spot_insts[iid]["baseCcy"].upper()
        if sym in top10_syms or sym in stables:
            continue
        vol = float(t.get("volCcy24h") or 0)
        b, a = float(t.get("bidPx") or 0), float(t.get("askPx") or 0)
        sp = ((a - b) / ((a + b) / 2.0) * 10000.0) if (b > 0 and a > 0) else 9999.0
        rec = by_sym.setdefault(sym, {"sym": sym, "spot_id": None, "swap_id": None, "spot_vol": 0.0, "swap_vol": 0.0, "spot_sp": 9999.0, "swap_sp": 9999.0, "spot_tk": None, "swap_tk": None, "ct_val": 1.0})
        rec.update({"spot_id": iid, "spot_vol": vol, "spot_sp": sp, "spot_tk": t})

    for iid, t in swap_tks.items():
        sym = iid.split("-")[0].upper()
        if sym in top10_syms or sym in stables:
            continue
        vol = float(t.get("volCcy24h") or 0) * float(t.get("last") or 0)
        b, a = float(t.get("bidPx") or 0), float(t.get("askPx") or 0)
        sp = ((a - b) / ((a + b) / 2.0) * 10000.0) if (b > 0 and a > 0) else 9999.0
        rec = by_sym.setdefault(sym, {"sym": sym, "spot_id": None, "swap_id": None, "spot_vol": 0.0, "swap_vol": 0.0, "spot_sp": 9999.0, "swap_sp": 9999.0, "spot_tk": None, "swap_tk": None, "ct_val": 1.0})
        rec.update({"swap_id": iid, "swap_vol": vol, "swap_sp": sp, "swap_tk": t, "ct_val": float(swap_insts[iid].get("ctVal") or 1.0)})

    pool = []
    for rec in by_sym.values():
        mv = max(rec["spot_vol"], rec["swap_vol"])
        if mv < MIN_VOLUME_USDT:
            continue
        sp = rec["spot_sp"] if (rec["spot_id"] and rec["spot_vol"] >= MIN_VOLUME_USDT) else rec["swap_sp"]
        if sp > MAX_SPREAD_BPS:
            continue
        rec["max_vol"] = mv
        pool.append(rec)
    pool.sort(key=lambda x: x["max_vol"], reverse=True)
    pool = pool[:MAX_STAGE1_PAIRS]

    def stage1(c):
        pid = c["spot_id"] if (c["spot_id"] and c["spot_vol"] >= MIN_VOLUME_USDT) else c["swap_id"]
        try:
            c1h = fetch_okx_candles(pid, "1H", 172)
            if len(c1h) < 170:
                return None
            avg = sum(x["vol_quote"] for x in c1h[-169:-1]) / 168.0
            return (c1h[-1]["vol_quote"] / avg if avg > 0 else 0.0, c)
        except Exception:
            return None

    s1_hits = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
        for res in ex.map(stage1, pool):
            if res is not None:
                s1_hits.append(res)
    s1_hits.sort(key=lambda x: x[0], reverse=True)

    deep_pool = [c for _, c in s1_hits[:STAGE2_TOP_N]]
    analyzed = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        for r in ex.map(analyze_pair, deep_pool):
            if "score" in r:
                analyzed.append(r)

    analyzed.sort(key=lambda x: (not x["rejected"], x["score"]), reverse=True)
    passed = [r for r in analyzed if not r["rejected"] and r["score"] >= SCORE_THRESHOLD]
    for r in passed[:ENRICH_TOP_N]:
        enrich_candidate(r)
    # Re-filter in case GoPlus rejected a coin
    rejected = [r for r in analyzed if r["rejected"]]
    passed = [r for r in analyzed if not r["rejected"] and r["score"] >= SCORE_THRESHOLD]

    # Deduplication against previous scan state
    prev = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    reportable = []
    for r in passed:
        ps = prev.get(r["sym"], {}).get("score")
        if ps is None:
            r["status_tag"] = "NEW"
            reportable.append(r)
        elif abs(r["score"] - ps) >= DEDUP_SCORE_DELTA:
            r["status_tag"] = f"DELTA {r['score'] - ps:+.2f}"
            reportable.append(r)

    new_state = dict(prev)
    for r in passed:
        new_state[r["sym"]] = {"score": r["score"], "ts": fmt_tz(ts_ms), "pair": r["pair"]}
    STATE_FILE.write_text(json.dumps(new_state, indent=2))

    # Build mobile-friendly report
    lines = [
        "=== EARLY-ACTIVITY SCAN ===",
        f"Time: {fmt_tz(ts_ms)}",
        f"Excluded top-10: {', '.join(top10_list) or 'fallback'}",
        f"Scanned: {len(s1_hits)} pairs | Passed(>={SCORE_THRESHOLD}): {len(passed)} | New/Changed: {len(reportable)} | Rejected: {len(rejected)}",
    ]
    if excl_gaps:
        lines.append("Warnings: " + "; ".join(excl_gaps))
    lines.append("")

    if not reportable:
        lines.append("No new coins or material score shifts this cycle.")
    else:
        for i, r in enumerate(reportable[:8], 1):
            ob = r["ob"] or {}
            f = r["fut"] or {}
            bn = r["cross"].get("binance")
            oc = r["cross"].get("onchain")
            sw_ob = r["cross"].get("swap_ob")
            bn_str = f"Binance Spot {bn['pair']} 1hVol={bn['vol_ratio_1h']}x 24h={bn['chg24h']:+.2f}%" if bn else "Binance Spot: N/A"
            oi_str = f"OI_USD=${(f.get('oi_usd') or 0)/1e6:.2f}M ccy1h={f.get('oi_1h_ccy')}% ccy4h={f.get('oi_4h_ccy')}% FR={(f.get('funding') or 0)*100:.4f}% L/S={f.get('ls_1h')}" if r["fut"] else "Futures: N/A"
            ob_str = f"Book ±2% B=${ob.get('bid_2pct',0):,.0f}/A=${ob.get('ask_2pct',0):,.0f} ({ob.get('ba_ratio')}x, {ob.get('spread_bps')}bps)"
            if sw_ob:
                ob_str += f" | SWAP ±2% B=${sw_ob['bid_2pct']:,.0f}/A=${sw_ob['ask_2pct']:,.0f} ({sw_ob['ba_ratio']}x)"
            oc_str = (
                f"On-chain({oc['chain']}/{oc['dex']}): liq=${oc['liq_usd']:,.0f}, holders={oc.get('holders','?')}, top10={oc.get('top10_raw_pct','?')}%"
                if oc else "On-chain: N/A (native L1 or no verified pool)"
            )
            conf = "Medium" if (r["vol_ratio_1h"] >= 2.0 and not r["flags"] and r["fut"]) else "Low"
            inv_txt = (
                f"close 1h <= {r['box'][1]} or < MA20({r['ma1h']}), vol fades <1.5x, OI reverses down"
                if r["broke_hi"]
                else f"close 1h < {r['box'][0]} or < MA20({r['ma1h']}), vol fades <1.5x, OI reverses down"
            )
            lines.extend([
                f"{i}. {r['sym']} | {r['market']} {r['pair']} [{r['status_tag']}]",
                f"   Score: {r['score']:.2f}/{r['max_score']:.0f} {r['scores']} | Conf: {conf}",
                f"   Px: {r['last']} | 24h: {r['chg24h']:+.2f}% | Closed 1h({r['closed_1h_ts']}): {r['chg_1h']:+.2f}% Vol={r['vol_ratio_1h']}x (prev {r['prev_vol_ratio_1h']}x)",
                f"   {bn_str}",
                f"   QBM: comp={r['comp']} exp={r['exp']}x box=[{r['box'][0]}, {r['box'][1]}] brokeHi={r['broke_hi']} | 4hExt={r['ext4h_pct']:+.2f}%",
                f"   {oi_str}",
                f"   {ob_str}",
                f"   {oc_str}",
                f"   Flags: {', '.join(r['flags']) if r['flags'] else 'none'}",
                f"   Invalidates if: {inv_txt}",
                f"   Gaps: {', '.join(r['gaps']) if r['gaps'] else 'none (social stream N/A)'}",
                "",
            ])

    if rejected:
        lines.append("Rejected (Hard Risk Filters):")
        for r in rejected[:8]:
            lines.append(f" - {r['pair']} (pre-score {r['score']:.2f}): {'; '.join(r['reject_reasons'])}")
        lines.append("")

    lines.append(DISCLAIMER)
    report_text = "\n".join(lines)
    print(report_text, flush=True)

    LOG_FILE.write_text(report_text)
    JSON_FILE.write_text(json.dumps({"ts": fmt_tz(ts_ms), "passed": passed, "rejected": rejected}, indent=2))

    if reportable:
        if notify:
            top = reportable[0]
            send_termux_notify(f"Early Activity: {top['sym']} ({top['score']:.2f})", f"{top['market']} {top['pair']} Vol={top['vol_ratio_1h']}x 24h={top['chg24h']:+.2f}%")
        send_telegram(report_text)

        # Generate one premium poster for each new/materially changed signal.
        # SVG is sent as a Telegram document because Telegram sendPhoto rejects SVG.
        for r in reportable[:8]:
            try:
                poster = make_poster(r, closes=r.get("chart_closes"), output_dir=DATA_DIR / "posters")
                # Publish qualified signal poster through Binance's official Square skill.
                square_ok, square_msg = publish_image_post(r, poster)
                print(f"[Binance Square] {'SUCCESS' if square_ok else 'INFO'}: {r.get('sym')}: {square_msg}", flush=True)
                caption = (
                    f"{r['sym']} | {r['status_tag']} | Score {r['score']:.2f}/{r['max_score']:.0f}\\n"
                    f"24h {r['chg24h']:+.2f}% | 1h volume {r['vol_ratio_1h']:.2f}x | "
                    f"Closed-candle data • Not financial advice"
                )
                if send_telegram_document(poster, caption=caption):
                    print(f"[Poster sent] {poster}", flush=True)
                else:
                    print(f"[Poster saved; Telegram document not sent] {poster}", flush=True)
            except Exception as e:
                print(f"[Poster ERR] {r.get('sym', 'COIN')}: {e}", flush=True)



# ==================== PREMIUM SIGNAL POSTERS (SVG, stdlib only) ====================
PALETTES = {
    'BTC': ('#F7931A', '#FFCB72', '#241307'), 'ETH': ('#627EEA', '#B9C5FF', '#101632'),
    'SOL': ('#14F195', '#9945FF', '#101027'), 'BNB': ('#F3BA2F', '#FFF0A6', '#211A08'),
    'XRP': ('#35A7FF', '#B5E2FF', '#071B2B'), 'DOGE': ('#C9A227', '#FFE58A', '#211B08'),
    'ADA': ('#2A7DE1', '#91C7FF', '#07182D'), 'AVAX': ('#E84142', '#FF9A9A', '#280B10'),
    'LINK': ('#2A5ADA', '#A7BFFF', '#09132B'), 'DOT': ('#E6007A', '#FF9ACB', '#26091A'),
    'TON': ('#0098EA', '#9CE0FF', '#071C2A'), 'TRX': ('#EF0027', '#FF8798', '#27070E'),
}

def _esc(v):
    return html.escape(str(v if v is not None else ''), quote=True)

def _num(v, digits=4):
    try:
        x = float(v)
        if not math.isfinite(x): return 'N/A'
        if abs(x) >= 1000: return f'{x:,.2f}'
        if abs(x) >= 1: return f'{x:,.{digits}f}'.rstrip('0').rstrip('.')
        return f'{x:.8f}'.rstrip('0').rstrip('.')
    except Exception:
        return 'N/A'

def _sparkline(closes, x=92, y=590, w=896, h=170):
    vals = []
    for v in (closes or []):
        try:
            z = float(v)
            if math.isfinite(z) and z > 0: vals.append(z)
        except Exception: pass
    if len(vals) < 3:
        return '<text x="540" y="680" text-anchor="middle" fill="#A8B2CC" font-size="23">Price history not available for chart</text>'
    lo, hi = min(vals), max(vals)
    span = max(hi - lo, abs(hi) * 0.00001)
    pts = []
    for i, v in enumerate(vals):
        px = x + (i / (len(vals)-1)) * w
        py = y + h - ((v-lo)/span) * h
        pts.append(f'{px:.1f},{py:.1f}')
    first, last = pts[0], pts[-1]
    return (f'<polygon points="{x},{y+h} {" ".join(pts)} {x+w},{y+h}" fill="url(#chartFill)" opacity=".9"/>'
            f'<polyline points="{" ".join(pts)}" fill="none" stroke="url(#chartStroke)" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<circle cx="{last.split(",")[0]}" cy="{last.split(",")[1]}" r="8" fill="#FFFFFF" stroke="url(#chartStroke)" stroke-width="5"/>')

def send_telegram_document(path, caption="GEM EYE early-activity poster"):
    """Send SVG as a Telegram document (Telegram sendPhoto does not accept SVG)."""
    import urllib.request, urllib.parse, uuid
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False
    boundary = "----GEMEYE" + uuid.uuid4().hex
    fields = {"chat_id": chat_id, "caption": caption[:900]}
    chunks = []
    for key, value in fields.items():
        chunks.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n").encode())
    filename = Path(path).name
    data = Path(path).read_bytes()
    chunks.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{filename}\"\r\nContent-Type: image/svg+xml\r\n\r\n").encode() + data + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendDocument", data=b"".join(chunks), headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            return bool(json.loads(response.read().decode()).get("ok"))
    except Exception:
        return False

def make_poster(result, closes=None, output_dir=None):
    """Create a square 1080x1080 SVG poster. `closes` must be real closed-candle closes."""
    sym = re.sub(r'[^A-Z0-9._-]', '', str(result.get('sym', 'COIN')).upper())[:16] or 'COIN'
    fallbacks = [
        ('#7C5CFF', '#35D7FF', '#111126'), ('#FF4D8D', '#FFC857', '#210D20'),
        ('#00C2A8', '#A6FFCB', '#061D1B'), ('#FF6B35', '#FFD166', '#241007'),
        ('#4D96FF', '#B8D8FF', '#08172A'), ('#B967FF', '#FFB3F7', '#1B0B2A'),
        ('#D4AF37', '#FFF1A8', '#211B08'), ('#E94F37', '#FFB4A2', '#260B0A')
    ]
    fallback = fallbacks[sum(ord(ch) for ch in sym) % len(fallbacks)]
    c1, c2, dark = PALETTES.get(sym, fallback)
    out = Path(output_dir or (Path.home() / 'early_activity_bot' / 'posters'))
    out.mkdir(parents=True, exist_ok=True)
    score = result.get('score', 0); max_score = result.get('max_score', 6)
    chg = result.get('chg24h', 0); vr = result.get('vol_ratio_1h', 0)
    price = result.get('last', 'N/A')
    tag = 'EARLY ACTIVITY' if result.get('broke_hi') else 'ACCUMULATION WATCH'
    stamp = datetime.now(timezone.utc).strftime('%d %b %Y • %H:%M UTC')
    safe_sym = _esc(sym)
    chart = _sparkline(closes)
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="1080" viewBox="0 0 1080 1080">
<defs>
 <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop stop-color="{dark}"/><stop offset=".55" stop-color="#10152C"/><stop offset="1" stop-color="#070914"/></linearGradient>
 <linearGradient id="metal" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#FFFFFF"/><stop offset=".22" stop-color="{c2}"/><stop offset=".52" stop-color="{c1}"/><stop offset=".8" stop-color="#34394D"/><stop offset="1" stop-color="#FFFFFF"/></linearGradient>
 <linearGradient id="chartStroke" x1="0" y1="0" x2="1" y2="0"><stop stop-color="{c1}"/><stop offset="1" stop-color="{c2}"/></linearGradient>
 <linearGradient id="chartFill" x1="0" y1="0" x2="0" y2="1"><stop stop-color="{c1}" stop-opacity=".34"/><stop offset="1" stop-color="{c2}" stop-opacity="0"/></linearGradient>
 <radialGradient id="glow"><stop stop-color="{c1}" stop-opacity=".42"/><stop offset="1" stop-color="{c1}" stop-opacity="0"/></radialGradient>
 <filter id="blur"><feGaussianBlur stdDeviation="35"/></filter>
 <filter id="shadow" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur in="SourceAlpha" stdDeviation="14"/><feOffset dy="15"/><feComponentTransfer><feFuncA type="linear" slope=".55"/></feComponentTransfer><feMerge><feMergeNode/><feMergeNode in="SourceGraphic"/></feMerge></filter>
</defs>
<rect width="1080" height="1080" fill="url(#bg)"/>
<circle cx="870" cy="230" r="340" fill="url(#glow)" filter="url(#blur)"/>
<circle cx="150" cy="860" r="270" fill="url(#glow)" filter="url(#blur)"/>
<g opacity=".16" stroke="{c2}" fill="none"><path d="M0 210H1080M0 870H1080"/><circle cx="540" cy="390" r="240"/><circle cx="540" cy="390" r="280" stroke-dasharray="5 18"/></g>
<g font-family="Arial, sans-serif">
 <text x="72" y="88" fill="#C9D2EA" font-size="22" letter-spacing="6">GEM EYE • MARKET INTELLIGENCE</text>
 <rect x="72" y="120" width="310" height="48" rx="24" fill="{c1}" opacity=".18" stroke="{c1}"/>
 <text x="227" y="152" fill="#FFFFFF" font-size="19" text-anchor="middle" letter-spacing="3">{_esc(tag)}</text>
 <g filter="url(#shadow)"><circle cx="540" cy="365" r="174" fill="#080B18" stroke="url(#metal)" stroke-width="17"/><circle cx="540" cy="365" r="148" fill="url(#metal)"/><circle cx="540" cy="365" r="132" fill="{dark}" stroke="#FFFFFF" stroke-opacity=".5" stroke-width="3"/><circle cx="540" cy="365" r="112" fill="none" stroke="{c2}" stroke-opacity=".7" stroke-width="2" stroke-dasharray="4 10"/>
 <text x="540" y="350" fill="#FFFFFF" font-size="92" font-weight="bold" text-anchor="middle">{safe_sym[:5]}</text><text x="540" y="402" fill="{c2}" font-size="21" letter-spacing="5" text-anchor="middle">SIGNAL RADAR</text></g>
 <text x="540" y="590" fill="#FFFFFF" font-size="40" font-weight="bold" text-anchor="middle">{safe_sym} <tspan fill="{c2}">/ USDT</tspan></text>
 <rect x="72" y="620" width="936" height="190" rx="26" fill="#0B1022" stroke="#FFFFFF" stroke-opacity=".12"/>
 <g opacity=".22" stroke="#AAB6D4"><path d="M92 665H988M92 710H988M92 755H988"/></g>{chart}
 <text x="92" y="855" fill="#AAB6D4" font-size="18" letter-spacing="3">CLOSED-CANDLE PRICE TRACE • SOURCE DATA ONLY</text>
 <g>
  <rect x="72" y="895" width="286" height="100" rx="20" fill="#FFFFFF" fill-opacity=".06" stroke="{c1}" stroke-opacity=".5"/>
  <rect x="397" y="895" width="286" height="100" rx="20" fill="#FFFFFF" fill-opacity=".06" stroke="{c2}" stroke-opacity=".5"/>
  <rect x="722" y="895" width="286" height="100" rx="20" fill="#FFFFFF" fill-opacity=".06" stroke="#FFFFFF" stroke-opacity=".2"/>
  <text x="215" y="930" fill="#AAB6D4" font-size="17" text-anchor="middle">LAST PRICE</text><text x="215" y="970" fill="#FFFFFF" font-size="28" font-weight="bold" text-anchor="middle">{_esc(_num(price))}</text>
  <text x="540" y="930" fill="#AAB6D4" font-size="17" text-anchor="middle">24H CHANGE</text><text x="540" y="970" fill="{'#63E6A6' if float(chg or 0) >= 0 else '#FF7788'}" font-size="28" font-weight="bold" text-anchor="middle">{float(chg or 0):+.2f}%</text>
  <text x="865" y="930" fill="#AAB6D4" font-size="17" text-anchor="middle">1H VOLUME RATIO</text><text x="865" y="970" fill="#FFFFFF" font-size="28" font-weight="bold" text-anchor="middle">{float(vr or 0):.2f}x</text>
 </g>
 <text x="72" y="1035" fill="#8792AF" font-size="17">Score {float(score or 0):.2f}/{float(max_score or 6):.0f}  •  { _esc(stamp) }</text>
 <text x="1008" y="1035" fill="#8792AF" font-size="15" text-anchor="end">NOT FINANCIAL ADVICE</text>
</g></svg>'''
    path = out / f'{sym}_{int(datetime.now().timestamp())}.svg'
    path.write_text(svg, encoding='utf-8')
    return str(path)



def main():
    p = argparse.ArgumentParser(description="Termux Crypto Early-Activity Bot")
    p.add_argument("--once", action="store_true", help="Run a single scan and exit")
    p.add_argument("--interval", type=int, default=DEFAULT_INTERVAL_SEC, help="Loop interval in seconds (default 900 = 15 min)")
    p.add_argument("--notify", action="store_true", help="Send Termux notification if Termux:API is installed")
    p.add_argument("--reset-state", action="store_true", help="Reset deduplication state before scanning")
    args = p.parse_args()

    if args.reset_state and STATE_FILE.exists():
        STATE_FILE.unlink()
        print("Cleared previous scan state.", flush=True)

    if args.once:
        run_scan(notify=args.notify)
        return

    print(f"Starting loop every {args.interval}s (Ctrl+C to stop). State dir: {DATA_DIR}", flush=True)
    while True:
        try:
            run_scan(notify=args.notify)
        except KeyboardInterrupt:
            print("\nStopped by user.", flush=True)
            break
        except Exception as e:
            print(f"[Scan error] {e}", flush=True)
        time.sleep(max(60, args.interval))


if __name__ == "__main__":
    main()
