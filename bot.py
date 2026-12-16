import os
import json
from pathlib import Path
from datetime import datetime, timezone

import requests

S = requests.Session()
S.headers["User-Agent"] = "GEM-EYE/2.0"

# Binance public Spot Market Data endpoint
BASE = "https://data-api.binance.vision"

# Futures data is read-only. No futures trading.
FUT = "https://fapi.binance.com"

STATE = Path("data/state.json")
OUT = Path("docs/signals.json")

TF = ["1h", "2h", "4h", "1d"]
MIN = int(os.getenv("MIN_SCORE", "55"))


def get(url, params=None):
    try:
        r = S.get(url, params=params, timeout=20)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        print("API ERROR:", url, e)
        return None


def tg(message):
    token = os.getenv("TELEGRAM_TOKEN")
    chat = os.getenv("TELEGRAM_CHAT_ID")

    if not token or not chat:
        print("Telegram credentials missing")
        return

    try:
        S.post(
            "https://api.telegram.org/bot" + token + "/sendMessage",
            json={
                "chat_id": chat,
                "text": message
            },
            timeout=15
        ).raise_for_status()

    except Exception as e:
        print("Telegram ERROR:", e)


def load():
    try:
        d = json.loads(STATE.read_text())
    except Exception:
        d = {}

    defaults = {
        "watchlist": {},
        "signals": [],
        "sent": {},
        "last_run": None
    }

    for key, value in defaults.items():
        if not isinstance(d.get(key), type(value)):
            d[key] = value

    return d


def save(d):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)

    STATE.write_text(json.dumps(d, indent=2))

    OUT.write_text(json.dumps({
        "updated": d["last_run"],
        "watchlist": list(d["watchlist"].values()),
        "signals": d["signals"][-300:]
    }, indent=2))


def candles(symbol, timeframe):
    return get(
        BASE + "/api/v3/klines",
        {
            "symbol": symbol,
            "interval": timeframe,
            "limit": 80
        }
    ) or []


def calc(k):
    if len(k) < 55:
        return None

    c = [float(x[4]) for x in k]
    h = [float(x[2]) for x in k]
    l = [float(x[3]) for x in k]
    v = [float(x[5]) for x in k]

    avg = sum(v[-21:-1]) / 20 or 1
    vr = v[-1] / avg

    e20 = sum(c[-20:]) / 20
    e50 = sum(c[-50:]) / 50

    loc = (
        (c[-1] - l[-1]) /
        max(h[-1] - l[-1], 1e-12)
    )

    return {
        "price": c[-1],
        "ema20": e20,
        "ema50": e50,
        "volx": vr,
        "loc": loc,
        "ret": (c[-1] / c[-2] - 1) * 100,
        "high20": max(h[-20:]),
        "low20": min(l[-20:])
    }


def analyze(row):
    sym = row["symbol"]
    qv = float(row["quoteVolume"])

    tf = {}

    for t in TF:
        m = calc(candles(sym, t))

        if m:
            tf[t] = m

    if not tf:
        return None

    m = tf.get("1h", next(iter(tf.values())))

    score = min(100, round(
        min(20, max(0, (m["volx"] - 1) * 8))
        + (15 if m["price"] > m["ema20"] else 0)
        + (10 if m["ema20"] > m["ema50"] else 0)
        + (10 if m["loc"] > 0.65 else 0)
        + (
            10 if -3 <= float(row["priceChangePercent"]) <= 12
            else 0
        )
        + (10 if len(tf) == 4 else 0)
        + (
            10 if qv > 1e6
            else 5 if qv > 250000
            else 0
        ),
        1
    ))

    sell = m["loc"] < 0.35 and m["ret"] < 0
    liquid = qv >= 250000

    change = float(row["priceChangePercent"])
    extended = change > 25

    # Futures data: read-only context
    funding = get(
        FUT + "/fapi/v1/premiumIndex",
        {"symbol": sym}
    )

    oi = get(
        FUT + "/fapi/v1/openInterest",
        {"symbol": sym}
    )

    buy = (
        score >= 75
        and liquid
        and m["price"] > m["ema20"] > m["ema50"]
        and not sell
        and not extended
        and m["loc"] >= 0.55
    )

    status = (
        "BUY CONFIRMATION" if buy
        else "PRE-PUMP" if score >= MIN and not extended
        else "WATCHLIST"
    )

    return {
        "symbol": sym,
        "status": status,
        "score": score,
        "price": m["price"],
        "change_24h_pct": change,
        "quote_volume_24h": qv,
        "volume_ratio_1h": round(m["volx"], 2),
        "sell_pressure": sell,
        "liquid": liquid,
        "extended": extended,
        "timeframes": tf,

        "futures_readonly": {
            "funding": (
                funding.get("lastFundingRate")
                if funding else None
            ),
            "open_interest": (
                oi.get("openInterest")
                if oi else None
            )
        },

        "updated": datetime.now(timezone.utc).isoformat()
    }


def main():
    d = load()

    print("GEM EYE scanner starting...")
    print("Spot API:", BASE)

    info = get(BASE + "/api/v3/exchangeInfo")
    ticks = get(BASE + "/api/v3/ticker/24hr")

    if not info or not ticks:
        raise SystemExit("Binance Spot API unavailable")

    allowed = {
        x["symbol"]
        for x in info["symbols"]
        if (
            x.get("status") == "TRADING"
            and x.get("quoteAsset") == "USDT"
            and x.get("isSpotTradingAllowed")
        )
    }

    excluded = (
        "UPUSDT",
        "DOWNUSDT",
        "BULLUSDT",
        "BEARUSDT"
    )

    rows = [
        x for x in ticks
        if (
            x["symbol"] in allowed
            and not any(z in x["symbol"] for z in excluded)
            and "BSTOCK" not in x["symbol"].upper()
        )
    ]

    rows.sort(
        key=lambda x: float(x["quoteVolume"]),
        reverse=True
    )

    print("Eligible Spot pairs:", len(rows))

    results = []

    for i, r in enumerate(rows, 1):
        try:
            x = analyze(r)

            if x:
                results.append(x)
                d["watchlist"][x["symbol"]] = x

        except Exception as e:
            print("Skip", r["symbol"], e)

        if i % 30 == 0:
            print("Scanned", i, "/", len(rows))

    now = datetime.now(timezone.utc)
    stamp = now.isoformat()
    hour_key = now.strftime("%Y-%m-%d-%H")

    # Retain watchlist history for 14 days
    d["watchlist"] = {
        k: v for k, v in d["watchlist"].items()
        if (
            now - datetime.fromisoformat(v["updated"])
        ).days < 14
    }

    new = []

    for x in results:
        if x["status"] in (
            "PRE-PUMP",
            "BUY CONFIRMATION"
        ):
            key = x["symbol"] + ":" + x["status"]

            if d["sent"].get(key) != hour_key:
                new.append(x)
                d["sent"][key] = hour_key

    # Main signal alerts
    for x in new:
        tg(
            "GEM EYE | " + x["status"]
            + "\n" + x["symbol"]
            + " | Score " + str(x["score"]) + "/100"
            + "\n24h " + str(round(x["change_24h_pct"], 2))
            + "% | Vol " + str(x["volume_ratio_1h"]) + "x"
            + "\nSell pressure: " + str(x["sell_pressure"])
            + "\nResearch alert only."
        )

    # Top 3 FLASH SPIKE discovery alerts
    flash = [
        r for r in rows
        if (
            float(r["priceChangePercent"]) >= 3
            and float(r["quoteVolume"]) >= 500000
        )
    ]

    flash.sort(
        key=lambda r: (
            float(r["priceChangePercent"]),
            float(r["quoteVolume"])
        ),
        reverse=True
    )

    flash_sent = 0

    for r in flash[:3]:
        key = "FLASH:" + r["symbol"]

        if d["sent"].get(key) != hour_key:
            tg(
                "FLASH SPIKE WATCH"
                + "\n" + r["symbol"]
                + " " + str(round(
                    float(r["priceChangePercent"]), 2
                )) + "% 24h"
                + "\nMomentum alert only — NOT BUY confirmation."
            )

            d["sent"][key] = hour_key
            flash_sent += 1

    d["signals"] = (d["signals"] + new)[-500:]
    d["last_run"] = stamp

    save(d)

    print(
        "DONE | Watchlist:", len(d["watchlist"]),
        "| New signals:", len(new),
        "| Flash alerts:", flash_sent
    )


if __name__ == "__main__":
    main()
