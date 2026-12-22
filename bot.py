import os
import json
import re
import colorsys
import hashlib
import time
import subprocess
from pathlib import Path
from datetime import datetime, timezone

import requests
from PIL import Image, ImageDraw, ImageFont, ImageFilter

# =========================================================
# GEM EYE — Binance Spot Discovery, Technical Analysis & Publishing
# Spot market only. Futures data is not used for execution.
# =========================================================

BASE = "https://data-api.binance.vision"
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "GEM-EYE/6.0"})

STATE = Path("data/state.json")
OUT = Path("docs/signals.json")
CHARTS = Path("docs/charts")
PERF = Path("docs/performance.json")

MIN_SCORE = int(os.getenv("MIN_SCORE", "65"))
# Quality-first publishing limits: small batches, fewer daily posts, longer spacing.
MAX_PER_SCAN = min(3, int(os.getenv("SQUARE_MAX_PER_SCAN", "3")))
MAX_PER_DAY = min(6, int(os.getenv("SQUARE_MAX_PER_DAY", "6")))
POST_COOLDOWN_SECONDS = max(1800, int(os.getenv("POST_COOLDOWN_SECONDS", "7200")))

# Early-pump filters (starting values: tune them from docs/performance.json)
MIN_QUOTE_VOLUME = float(os.getenv("MIN_QUOTE_VOLUME", "500000"))
CHANGE_MIN, CHANGE_MAX = -3.0, 8.0     # 24h change window, %
MAX_SPREAD_PCT = 0.35
MIN_VOLUME_RATIO = 1.5                  # last 3 closed 15m candles vs previous 20
MIN_BUY_RATIO = 0.55                    # taker buy share
MAX_RESISTANCE_DIST = 3.0               # % below resistance
SQUEEZE_FACTOR = 0.75
SCAN_CHANGE_MAX = 40.0                  # widest 24h gain that is still scanned
CATALYST_VOL_MCAP = 0.30                # 24h volume / market cap

# Exact tokenized-stock / BSTOCK symbols supplied by the user.
BSTOCK_BLOCKLIST = {
    "AAOIB", "AAPLB", "ADBEB", "AGPUB", "ALABB", "AMATB", "AMCB",
    "AMDB", "AMZNB", "ANTB", "ARMB", "ARTYB", "ASMLB", "ASTSB",
    "AVGOB", "AXTIB", "BABAB", "BBB", "BEB", "BMNRB", "BNCB",
    "BOTB", "BRKBB", "BYDB", "CBRSB", "COHRB", "COINB", "COSTB",
    "CRCLB", "CRDOB", "CRMB", "CRWDB", "CRWVB", "CYPHB", "DELLB",
    "DJTB", "DRAMB", "EWYB", "FLNCB", "FWDIB", "GLWB", "GMEB",
    "GOOGLB", "GPROB", "GSB", "HIMSB", "HOODB", "HPEB", "IBITB",
    "IBMB", "IGVB", "INTCB", "INTWB", "IRENB", "JPMB", "KORUB",
    "KSTRB", "LITEB", "LLYB", "MDBB", "METAB", "MRNAB", "MRVLB",
    "MSFTB", "MSTRB", "MUB", "MUUB", "MVLLB", "NBISB", "NFLXB",
    "NOKB", "NVDAB", "ORCLB", "PDDB", "PENGB", "PLTRB", "PYPLB",
    "QCOMB", "QNTB", "QQQB", "RDDTB", "RKLBB", "SECZB", "SHAZB",
    "SKDDB", "SKHYB", "SKUUB", "SMCIB", "SMHB", "SNDKB", "SNXXB", "SOXLB",
    "SOXSB", "SPCXB", "SPYB", "SQQQB", "STXB", "TENCENTB", "TMFB",
    "TQQQB", "TSLAB", "TSMB", "TTWOB", "USARB", "USDEB", "UVXYB",
    "VSTB", "WDCB", "WENB", "XIAOMIB", "ZMB"
}

# Stablecoin bases. This is an exclusion set, not a ticker-suffix rule.
STABLECOINS = {
    "USDT", "USDC", "BUSD", "FDUSD", "TUSD", "DAI", "USDE",
    "USDS", "USDP", "USDD", "PYUSD", "USTC", "FRAX", "USDX",
    "EURC", "EURI", "AEUR", "XUSD", "USDS", "GUSD", "LUSD", "SUSD",
    "USDX", "USD1", "RLUSD", "USDY", "USDTB"
}
QUOTE_ASSETS = ("USDT", "USDC", "FDUSD", "BUSD", "TUSD", "BTC", "ETH", "BNB")


def api(url, params=None):
    for attempt in range(4):
        try:
            response = SESSION.get(url, params=params, timeout=20)
            if response.status_code in (418, 429):
                time.sleep(2 + attempt * 3)
                continue
            response.raise_for_status()
            return response.json()
        except Exception as exc:
            if attempt == 3:
                print("API ERROR:", url, str(exc)[:180])
                return None
            time.sleep(1 + attempt)
    return None


def get_base_asset(symbol):
    symbol = str(symbol).upper().strip()
    for quote in sorted(QUOTE_ASSETS, key=len, reverse=True):
        if symbol.endswith(quote):
            return symbol[:-len(quote)]
    return symbol


def is_excluded_coin(symbol):
    base = get_base_asset(symbol)
    return base in BSTOCK_BLOCKLIST or base in STABLECOINS


def filter_eligible_coins(rows):
    return [row for row in rows if not is_excluded_coin(row.get("symbol", ""))]


def load_state():
    try:
        data = json.loads(STATE.read_text())
    except Exception:
        data = {}
    defaults = {
        "watchlist": {}, "signals": [], "square_day": "",
        "square_count": 0, "square_sent": {},
        "alerted": {}, "outcomes": []
    }
    for key, value in defaults.items():
        if not isinstance(data.get(key), type(value)):
            data[key] = value
    return data


def save_state(data):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(data, indent=2))
    OUT.write_text(json.dumps({
        "updated": data.get("last_run"),
        "watchlist": list(data["watchlist"].values()),
        "signals": data["signals"][-500:]
    }, indent=2))


def klines(symbol, interval, limit=160):
    """Return CLOSED candles only, so volume and breakouts cannot repaint."""
    rows = api(BASE + "/api/v3/klines", {
        "symbol": symbol, "interval": interval, "limit": limit
    }) or []
    now_ms = int(time.time() * 1000)
    return [row for row in rows if int(row[6]) < now_ms]


def ema(values, period):
    if len(values) < period:
        return 0.0
    multiplier = 2 / (period + 1)
    result = sum(values[:period]) / period
    for value in values[period:]:
        result = (value - result) * multiplier + result
    return result


def rsi(values, period=14):
    if len(values) <= period:
        return 50.0
    gains, losses = [], []
    for old, new in zip(values[-period-1:-1], values[-period:]):
        delta = new - old
        gains.append(max(delta, 0))
        losses.append(max(-delta, 0))
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0
    return 100 - (100 / (1 + (sum(gains) / period) / avg_loss))


def return_4h(candles):
    """% change over the last 16 closed 15m candles."""
    if len(candles) < 17:
        return 0.0
    return (float(candles[-1][4]) / float(candles[-17][4]) - 1) * 100


def is_squeezed(highs, lows):
    """Range of the 20 candles before the trigger vs the three blocks before it."""
    def block(start, end):
        low = min(lows[start:end])
        return (max(highs[start:end]) - low) / max(low, 1e-12)
    recent = block(-23, -3)
    older = (block(-83, -63) + block(-63, -43) + block(-43, -23)) / 3
    return recent < older * SQUEEZE_FACTOR


def is_stable_like(row):
    """Catches new stablecoins by behaviour: ~$1 price and almost no movement."""
    try:
        last = float(row.get("lastPrice", 0))
        high, low = float(row.get("highPrice", 0)), float(row.get("lowPrice", 0))
    except (TypeError, ValueError):
        return False
    return 0.95 <= last <= 1.05 and low > 0 and (high - low) / low < 0.01


def get_intel():
    """Free 'reason to pump' data. Every source may fail; the scan still works."""
    intel = {"market": {}, "trending": set(), "listings": set()}
    try:
        for page in (1, 2, 3, 4):
            rows = api("https://api.coingecko.com/api/v3/coins/markets", {
                "vs_currency": "usd", "order": "market_cap_desc",
                "per_page": 250, "page": page}) or []
            for item in rows:
                symbol = str(item.get("symbol", "")).upper()
                if symbol and symbol not in intel["market"]:
                    intel["market"][symbol] = {
                        "mcap": float(item.get("market_cap") or 0),
                        "volume": float(item.get("total_volume") or 0)}
            time.sleep(1.5)
    except Exception as exc:
        print("CoinGecko markets unavailable:", str(exc)[:100])
    try:
        data = api("https://api.coingecko.com/api/v3/search/trending") or {}
        for entry in data.get("coins", []):
            intel["trending"].add(str(entry["item"]["symbol"]).upper())
    except Exception as exc:
        print("CoinGecko trending unavailable:", str(exc)[:100])
    try:
        data = api("https://www.binance.com/bapi/composite/v1/public/cms/article/list/query",
                   {"type": 1, "catalogId": 48, "pageNo": 1, "pageSize": 20}) or {}
        for article in data["data"]["catalogs"][0]["articles"]:
            title = article.get("title", "")
            if re.search(r"list|airdrop|launch|seed tag|monitoring", title, re.I):
                intel["listings"].update(re.findall(r"\(([A-Z0-9]{2,12})\)", title))
    except Exception as exc:
        print("Binance announcements unavailable:", str(exc)[:100])
    print("Intel | market:", len(intel["market"]), "| trending:",
          len(intel["trending"]), "| announcements:", len(intel["listings"]))
    return intel


def find_reasons(coin, intel):
    reasons = []
    info = intel["market"].get(coin)
    if info and info["mcap"] > 0:
        ratio = info["volume"] / info["mcap"]
        if ratio >= CATALYST_VOL_MCAP:
            reasons.append(f"24h volume is {ratio * 100:.0f}% of market cap")
    if coin in intel["trending"]:
        reasons.append("trending on CoinGecko")
    if coin in intel["listings"]:
        reasons.append("recent Binance announcement")
    return reasons


def analyze(row, btc_return, intel):
    symbol = row["symbol"]
    change = float(row["priceChangePercent"])
    quote_volume = float(row["quoteVolume"])

    m15 = klines(symbol, "15m")
    if len(m15) < 110:
        return None
    highs = [float(x[2]) for x in m15]
    lows = [float(x[3]) for x in m15]
    closes = [float(x[4]) for x in m15]
    volumes = [float(x[5]) for x in m15]
    price = closes[-1]

    base_volume = sum(volumes[-23:-3]) / 20
    if base_volume <= 0:
        return None
    volume_ratio = (sum(volumes[-3:]) / 3) / base_volume
    last_volume_ratio = volumes[-1] / max(sum(volumes[-21:-1]) / 20, 1e-12)
    recent_total = sum(volumes[-3:])
    buy_ratio = (sum(float(x[9]) for x in m15[-3:]) / recent_total
                 if recent_total else 0.0)

    # Cheap gate: every tier needs some real buying activity right now.
    if volume_ratio < 1.3 or buy_ratio < 0.52:
        return None

    resistance = max(highs[-49:-1])
    breakout = price > resistance
    distance = (max(highs[-48:]) - price) / max(highs[-48:]) * 100
    reasons = find_reasons(tag_name(symbol), intel)

    h1 = [float(x[4]) for x in klines(symbol, "1h")]
    h4 = [float(x[4]) for x in klines(symbol, "4h")]
    if len(h1) < 60 or len(h4) < 30:
        return None
    trend_1h = h1[-1] > ema(h1, 20)
    trend_4h = h4[-1] > ema(h4, 20)
    squeezed = is_squeezed(highs, lows)
    relative = return_4h(m15) - btc_return
    rsi_value = rsi(closes)

    score = max(0, round(
        min(25, 15 + (volume_ratio - MIN_VOLUME_RATIO) * 8)
        + min(20, 12 + (buy_ratio - MIN_BUY_RATIO) * 100)
        + (20 if squeezed else 0)
        + (15 if relative > 0 else 0)
        + (10 if trend_1h else 0)
        + (10 if trend_4h else 0)
    ))

    status = "REJECTED"
    early = (CHANGE_MIN <= change <= CHANGE_MAX and score >= MIN_SCORE
             and rsi_value <= 75 and trend_1h
             and volume_ratio >= MIN_VOLUME_RATIO and buy_ratio >= MIN_BUY_RATIO
             and (breakout or distance <= MAX_RESISTANCE_DIST))
    if early and breakout and last_volume_ratio >= 1.8 and relative > 0:
        status = "CONFIRMED"
    elif early and not breakout:
        status = "PRE-PUMP"
    elif reasons and -3 <= change <= 25 and rsi_value <= 80:
        status = "CATALYST"
    elif (CHANGE_MAX < change <= SCAN_CHANGE_MAX and trend_1h and relative > 0
          and volume_ratio >= MIN_VOLUME_RATIO and buy_ratio >= MIN_BUY_RATIO
          and rsi_value <= 82 and score >= MIN_SCORE):
        status = "MOMENTUM"

    return {
        "symbol": symbol, "status": status, "score": score,
        "price": price, "change_24h_pct": change,
        "quote_volume_24h": quote_volume,
        "volume_ratio": round(volume_ratio, 2),
        "buy_ratio": round(buy_ratio, 3),
        "resistance": resistance,
        "distance_pct": round(distance, 2),
        "squeeze": squeezed, "vs_btc_4h": round(relative, 2),
        "trend_4h": trend_4h, "rsi": round(rsi_value, 1),
        "reasons": reasons,
        "chart_closes": closes[-64:],
        "updated": datetime.now(timezone.utc).isoformat()
    }


# ---------------------------------------------------------
# Colorful coin poster
# ---------------------------------------------------------
def load_font(size, bold=True):
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    for path in ("/usr/share/fonts/truetype/dejavu/" + name, name):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def fit_font(draw, text, max_width, size):
    font = load_font(size)
    while size > 20 and draw.textlength(text, font=font) > max_width:
        size -= 4
        font = load_font(size)
    return font


def hsv(hue, sat, val):
    return tuple(int(c * 255) for c in colorsys.hsv_to_rgb(hue % 1.0, sat, val))


def make_image(signal, filename):
    """1080x1080 poster. Colors are unique per coin and change daily."""
    CHARTS.mkdir(parents=True, exist_ok=True)
    size = 1080
    coin = tag_name(signal["symbol"])
    seed = hashlib.sha256(
        (coin + datetime.now(timezone.utc).strftime("%Y%m%d")).encode()).digest()
    hue = seed[0] / 255

    # Four-corner gradient
    grad = Image.new("RGB", (2, 2))
    grad.putpixel((0, 0), hsv(hue, 0.85, 0.55))
    grad.putpixel((1, 0), hsv(hue + 0.16, 0.90, 0.60))
    grad.putpixel((0, 1), hsv(hue - 0.18, 0.85, 0.30))
    grad.putpixel((1, 1), hsv(hue + 0.38, 0.85, 0.38))
    image = grad.resize((size, size), Image.Resampling.BICUBIC).convert("RGBA")

    # Soft glowing orbs
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    g = ImageDraw.Draw(glow)
    for i in range(6):
        x, y = seed[1+i] * 4, seed[7+i] * 4
        r = 90 + seed[13+i] // 2
        g.ellipse((x-r, y-r, x+r, y+r), fill=hsv(hue + i * 0.17, 0.75, 1.0) + (135,))
    image.alpha_composite(glow.filter(ImageFilter.GaussianBlur(65)))

    panel = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    p = ImageDraw.Draw(panel)
    p.rounded_rectangle((45, 45, 1035, 1035), radius=48, fill=(8, 8, 25, 105),
                        outline=(255, 255, 255, 120), width=3)
    image.alpha_composite(panel)
    draw = ImageDraw.Draw(image)

    white, soft = (255, 255, 255), (225, 228, 245)
    accent = hsv(hue + 0.13, 0.55, 1.0)

    def center(y, text, font, fill=white):
        draw.text((size / 2, y), text, font=font, fill=fill, anchor="mm")

    label = {"CONFIRMED": "BREAKOUT ALERT", "MOMENTUM": "MOMENTUM RUN",
             "CATALYST": "CATALYST WATCH"}.get(signal["status"], "EARLY WATCH")
    font = load_font(38)
    half = draw.textlength(label, font=font) / 2 + 40
    draw.rounded_rectangle((540-half, 82, 540+half, 156), radius=37, fill=accent)
    center(119, label, font, (20, 16, 45))

    # Coin medallion
    for radius, color in ((178, hsv(hue + 0.13, 0.7, 1.0)),
                          (160, white), (146, hsv(hue + 0.55, 0.75, 0.85))):
        draw.ellipse((540-radius, 362-radius, 540+radius, 362+radius), fill=color)
    center(362, coin[:6], fit_font(draw, coin[:6], 245, 100))

    name = "$" + coin
    name_font = fit_font(draw, name, 900, 148)
    draw.text((546, 621), name, font=name_font, fill=(0, 0, 0), anchor="mm")
    center(615, name, name_font)

    # Real 15m closes (last 16 hours)
    closes = signal.get("chart_closes") or []
    if len(closes) > 1:
        low, high = min(closes), max(closes)
        span = max(high - low, 1e-12)
        points = [(105 + i * 870 / (len(closes) - 1), 815 - (v - low) / span * 100)
                  for i, v in enumerate(closes)]
        draw.line(points, fill=accent, width=8, joint="curve")
        x, y = points[-1]
        draw.ellipse((x-12, y-12, x+12, y+12), fill=white)

    stats = (("SCORE", f"{signal['score']}/100"),
             ("24H", f"{signal['change_24h_pct']:+.2f}%"),
             ("VOLUME", f"{signal['volume_ratio']:.1f}x"),
             ("BUYERS", f"{signal['buy_ratio'] * 100:.0f}%"))
    for i, (title, value) in enumerate(stats):
        left = 80 + i * 235
        draw.rounded_rectangle((left, 852, left + 215, 965), radius=26, fill=white)
        draw.text((left + 107, 882), title, font=load_font(23), fill=(95, 90, 130), anchor="mm")
        draw.text((left + 107, 928), value, font=fit_font(draw, value, 195, 40),
                  fill=(25, 20, 55), anchor="mm")
    center(1003, "GEM EYE  •  Binance Spot  •  Not financial advice",
           load_font(23, bold=False), soft)
    image.convert("RGB").save(filename, format="PNG")


def tag_name(symbol):
    base = get_base_asset(symbol)
    return base.replace("_", "").replace("-", "")


def build_post_text(signal, companions=None):
    """$cashtags appear only at the start or in the middle, never at the end."""
    coin = "$" + tag_name(signal["symbol"])
    change = f"{signal['change_24h_pct']:+.2f}%"
    volume = f"{signal['volume_ratio']:.1f}x"
    buyers = f"{signal['buy_ratio'] * 100:.0f}%"
    distance = f"{signal['distance_pct']:.1f}%"

    status = signal["status"]
    reason = (signal.get("reasons") or ["unusual activity"])[0]
    if status == "CONFIRMED":
        openings = [
            f"{coin} just closed above resistance on 15m with {volume} volume.",
            f"Breakout on the radar: {coin} cleared its recent high, buyers at {buyers}.",
            f"Volume is backing {coin} ({volume}) as price moves past resistance.",
        ]
        questions = ["Can it hold this level on a retest?",
                     "Would you wait for a retest first?"]
        tags = "#Breakout #CryptoAnalysis"
    elif status == "MOMENTUM":
        openings = [
            f"{coin} is already {change} in 24h and volume is still {volume} with buyers at {buyers}.",
            f"Momentum is still alive in {coin}: {change} today, buyers {buyers}.",
            f"{coin} keeps attracting volume ({volume}) after a {change} move.",
        ]
        questions = ["Chase it, or wait for a pullback?",
                     "Is this move still early or already crowded?"]
        tags = "#Momentum #CryptoAnalysis"
    elif status == "CATALYST":
        openings = [
            f"{coin} has a possible catalyst: {reason}.",
            f"Something is happening in {coin}: {reason}, with {volume} volume.",
            f"Worth a look: {coin} ({reason}), buyers at {buyers}.",
        ]
        questions = ["Is this a real catalyst or just noise?",
                     "Would you wait for price confirmation?"]
        tags = "#Catalyst #CryptoAnalysis"
    else:
        openings = [
            f"{coin} is pressing near resistance ({distance} away) with {volume} volume.",
            f"Early watch: {coin} shows {buyers} taker buying before any breakout.",
            f"Activity is picking up in {coin}, volume {volume} while 24h is only {change}.",
        ]
        questions = ["Will it break out, or get rejected?",
                     "What trigger are you waiting for?"]
        tags = "#PrePump #CryptoAnalysis"

    number = int(hashlib.sha256(
        (coin + datetime.now(timezone.utc).strftime("%Y%m%d")).encode()).hexdigest(), 16)
    lines = [openings[number % len(openings)],
             f"24h: {change} | Buyers: {buyers} | Score: {signal['score']}/100"]

    others = []
    for item in (companions or []):
        symbol = item.get("symbol", "")
        if symbol and symbol != signal["symbol"] and not is_excluded_coin(symbol):
            tag = "$" + tag_name(symbol)
            if tag not in others:
                others.append(tag)
    if others:
        lines.append("Also watching " + " and ".join(others[:2]) + " on the same scan.")

    lines.append(questions[number % len(questions)])
    lines.append("Not financial advice.\n" + tags)
    return "\n".join(lines)


# ---------------------------------------------------------
# Instant Telegram alert and result tracking
# ---------------------------------------------------------
def send_telegram(signal, image_path, text):
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return False
    try:
        with open(image_path, "rb") as photo:
            response = requests.post(
                f"https://api.telegram.org/bot{token}/sendPhoto",
                data={"chat_id": chat_id, "caption": text[:1024]},
                files={"photo": photo}, timeout=30)
        return response.ok
    except Exception as exc:
        print("TELEGRAM ERROR:", type(exc).__name__)   # never print the token URL
        return False


def price_after(symbol, start_ms):
    rows = api(BASE + "/api/v3/klines", {
        "symbol": symbol, "interval": "1m", "startTime": start_ms, "limit": 1})
    return float(rows[0][1]) if rows else None


def update_outcomes(state):
    """Fill 1h / 4h / 24h results for past signals and write a summary."""
    now_ms = int(time.time() * 1000)
    for item in state["outcomes"]:
        for label, hours in (("1h", 1), ("4h", 4), ("24h", 24)):
            target = item["time_ms"] + hours * 3600_000
            if "r_" + label in item or now_ms < target + 60_000:
                continue
            price = price_after(item["symbol"], target)
            if price:
                item["r_" + label] = round((price / item["price"] - 1) * 100, 2)
        if "max_24h" not in item and now_ms > item["time_ms"] + 24 * 3600_000:
            rows = api(BASE + "/api/v3/klines", {
                "symbol": item["symbol"], "interval": "15m",
                "startTime": item["time_ms"], "limit": 96})
            if rows:
                high = max(float(x[2]) for x in rows)
                item["max_24h"] = round((high / item["price"] - 1) * 100, 2)

    summary = {}
    for status in ("PRE-PUMP", "CONFIRMED", "CATALYST", "MOMENTUM"):
        group = [x for x in state["outcomes"] if x["status"] == status]
        stats = {"signals": len(group)}
        for key in ("r_1h", "r_4h", "r_24h", "max_24h"):
            values = [x[key] for x in group if key in x]
            if values:
                stats[key] = {
                    "count": len(values),
                    "average_pct": round(sum(values) / len(values), 2),
                    "positive_pct": round(100 * sum(v > 0 for v in values) / len(values), 1)
                }
        summary[status] = stats
    PERF.parent.mkdir(parents=True, exist_ok=True)
    PERF.write_text(json.dumps(summary, indent=2))


def image_for(signal):
    path = CHARTS / (signal["symbol"] + "_" + signal["status"] + ".png")
    make_image(signal, path)
    return path


def publish_one(signal, companions=None):
    if is_excluded_coin(signal["symbol"]):
        print("BLOCKED FROM POST:", signal["symbol"])
        return False
    command = [
        "node", "square/scripts/post-image.mjs",
        "--text", build_post_text(signal, companions),
        "--images", str(image_for(signal))
    ]
    result = subprocess.run(
        command, env=os.environ.copy(), capture_output=True, text=True, timeout=180
    )
    print(result.stdout[-1000:])
    if result.returncode != 0:
        print("SQUARE POST FAILED:", result.stderr[-1000:])
        return False
    return "Success!" in result.stdout


def is_leveraged(symbol, bases):
    """BTCUP / ETHDOWN are leveraged tokens; JUP and SYRUP are not."""
    base = get_base_asset(symbol)
    return any(base.endswith(s) and base[:-len(s)] in bases
               for s in ("UP", "DOWN", "BULL", "BEAR"))


def spread_pct(row):
    bid, ask = float(row.get("bidPrice", 0)), float(row.get("askPrice", 0))
    return (ask - bid) / ask * 100 if bid > 0 and ask > 0 else 100.0


def main():
    # Basic exclusion-filter self-test before any network request or posting.
    assert is_excluded_coin("AAPLBUSDT")
    assert is_excluded_coin("NVDABUSDT")
    assert is_excluded_coin("USDCUSDT")
    assert all(is_excluded_coin(symbol + "USDT") for symbol in BSTOCK_BLOCKLIST)
    assert not is_excluded_coin("SOLUSDT")
    assert not is_excluded_coin("BTCUSDT")
    print("Exclusion filter: PASS | BSTOCK symbols:", len(BSTOCK_BLOCKLIST))

    state = load_state()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if state.get("square_day") != today:
        state["square_day"] = today
        state["square_count"] = 0
        state["square_sent"] = {}
        state["alerted"] = {}

    exchange_info = api(BASE + "/api/v3/exchangeInfo")
    tickers = api(BASE + "/api/v3/ticker/24hr")
    if not exchange_info or not tickers:
        raise SystemExit("Binance Spot API unavailable")

    allowed = {
        item["symbol"] for item in exchange_info["symbols"]
        if item.get("status") == "TRADING"
        and item.get("quoteAsset") == "USDT"
        and item.get("isSpotTradingAllowed")
    }
    bases = {get_base_asset(s) for s in allowed}
    rows = filter_eligible_coins([
        row for row in tickers
        if row.get("symbol") in allowed
        and not is_leveraged(row["symbol"], bases)
        and not is_stable_like(row)
    ])
    rows = [
        row for row in rows
        if float(row.get("quoteVolume", 0)) >= MIN_QUOTE_VOLUME
        and CHANGE_MIN <= float(row.get("priceChangePercent", 0)) <= SCAN_CHANGE_MAX
        and spread_pct(row) <= MAX_SPREAD_PCT
    ]
    print("Pairs to deep scan:", len(rows))

    intel = get_intel()
    btc = klines("BTCUSDT", "15m")
    if len(btc) < 17:
        raise SystemExit("BTC data unavailable")
    btc_return = return_4h(btc)

    results = []
    for index, row in enumerate(rows, 1):
        try:
            signal = analyze(row, btc_return, intel)
            if signal and signal["status"] != "REJECTED":
                results.append(signal)
        except Exception as exc:
            print("Skip", row["symbol"], str(exc)[:150])
        if index % 50 == 0:
            print("Deep scanned", index, "/", len(rows))

    # Early signals first, then by score and liquidity.
    order = {"PRE-PUMP": 4, "CONFIRMED": 3, "CATALYST": 2, "MOMENTUM": 1}
    results.sort(key=lambda x: (order.get(x["status"], 0), x["score"],
                                x["quote_volume_24h"]), reverse=True)

    # 1) Record every new signal and alert Telegram immediately (no cooldown).
    for signal in results:
        key = signal["symbol"] + "|" + signal["status"]
        if state["alerted"].get(key) == today:
            continue
        state["alerted"][key] = today
        state["outcomes"].append({
            "symbol": signal["symbol"], "status": signal["status"],
            "time_ms": int(time.time() * 1000), "price": signal["price"],
            "score": signal["score"], "volume_ratio": signal["volume_ratio"],
            "buy_ratio": signal["buy_ratio"], "squeeze": signal["squeeze"],
            "vs_btc_4h": signal["vs_btc_4h"]
        })
        try:
            if send_telegram(signal, image_for(signal), build_post_text(signal)):
                print("Telegram sent", signal["symbol"])
        except Exception as exc:
            print("Alert error", key, str(exc)[:150])

    # 2) Binance Square: daily limit and cooldown apply only here.
    remaining = max(
        0, min(MAX_PER_SCAN, MAX_PER_DAY - int(state.get("square_count", 0)))
    )
    posted = 0
    last_post_epoch = float(state.get("last_post_epoch", 0) or 0)
    for signal in results:
        if posted >= remaining:
            break
        key = signal["symbol"] + "|" + signal["status"]
        if state["square_sent"].get(key) == today:
            continue
        if last_post_epoch and time.time() - last_post_epoch < POST_COOLDOWN_SECONDS:
            print("Post cooldown active; stop posting this scan")
            break
        try:
            if publish_one(signal, results):
                state["square_sent"][key] = today
                state["square_count"] += 1
                posted += 1
                last_post_epoch = time.time()
                state["last_post_epoch"] = last_post_epoch
                print("Published", signal["symbol"], signal["status"])
        except Exception as exc:
            print("Post error", key, str(exc)[:180])

    update_outcomes(state)
    state["outcomes"] = state["outcomes"][-1000:]

    # Keep state small: no candle arrays are saved.
    slim = [{k: v for k, v in x.items() if k != "chart_closes"} for x in results]
    state["signals"] = [
        {k: v for k, v in x.items() if k not in ("chart_data", "timeframes")}
        for x in (state["signals"] + slim)[-500:]
        if not is_excluded_coin(x.get("symbol", ""))
    ]
    for item in slim:
        state["watchlist"][item["symbol"]] = item
    state["watchlist"] = {
        key: {k: v for k, v in value.items() if k not in ("chart_data", "timeframes")}
        for key, value in state["watchlist"].items()
        if not is_excluded_coin(key)
        and (datetime.now(timezone.utc) -
             datetime.fromisoformat(value["updated"])).days < 14
    }
    state["last_run"] = datetime.now(timezone.utc).isoformat()
    save_state(state)
    print("DONE | signals", len(results), "| posted", posted,
          "| daily total", state["square_count"])


if __name__ == "__main__":
    main()
