import os
import json
import re
import colorsys
import math
import hashlib
import time
import subprocess
from pathlib import Path
from datetime import datetime, timezone

import requests
from io import BytesIO
import random
from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageOps, ImageChops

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
MAX_PER_SCAN = int(os.getenv("SQUARE_MAX_PER_SCAN", "15"))   # effectively no per-scan limit
MAX_PER_DAY = int(os.getenv("SQUARE_MAX_PER_DAY", "15"))
POST_COOLDOWN_SECONDS = int(os.getenv("POST_COOLDOWN_SECONDS", "0"))   # between scans
POST_GAP_SECONDS = 15                                                   # inside one scan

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
        "alerted": {}, "outcomes": [], "last_posted": {}, "image_counter": 0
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
                        "image": item.get("image"),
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
        "logo_url": (intel["market"].get(tag_name(symbol)) or {}).get("image"),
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


def mix(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def fetch_logo(url):
    if not url:
        return None
    try:
        response = SESSION.get(url, timeout=15)
        response.raise_for_status()
        return Image.open(BytesIO(response.content)).convert("RGBA")
    except Exception:
        return None


# ---------------------------------------------------------
# Premium poster: 8 color themes x random element sets. Consecutive posts
# always use different themes (see "variety" counter in main()).
# ---------------------------------------------------------
THEMES = [
    dict(bg=((12, 8, 46), (6, 34, 52)), acc=((120, 255, 110), (255, 200, 70), (90, 230, 255), (190, 110, 255)),
         up=(80, 255, 140), down=(255, 90, 110), metal=((255, 238, 160), (178, 118, 22)), face=((150, 70, 255), (60, 120, 255))),
    dict(bg=((6, 10, 48), (36, 8, 64)), acc=((70, 230, 255), (255, 80, 170), (150, 120, 255), (255, 230, 90)),
         up=(70, 240, 255), down=(255, 80, 150), metal=((244, 250, 255), (110, 130, 165)), face=((0, 170, 255), (140, 60, 255))),
    dict(bg=((46, 8, 30), (60, 20, 8)), acc=((255, 150, 60), (255, 80, 120), (255, 220, 90), (190, 90, 255)),
         up=(255, 210, 80), down=(255, 70, 110), metal=((255, 222, 196), (176, 92, 72)), face=((255, 80, 100), (255, 150, 40))),
    dict(bg=((4, 34, 30), (6, 20, 46)), acc=((60, 255, 170), (255, 215, 90), (70, 200, 255), (170, 255, 90)),
         up=(60, 255, 170), down=(255, 100, 100), metal=((255, 238, 160), (178, 118, 22)), face=((0, 180, 115), (20, 120, 210))),
    dict(bg=((6, 22, 50), (10, 44, 64)), acc=((120, 240, 255), (190, 200, 255), (255, 255, 255), (120, 255, 220)),
         up=(120, 255, 230), down=(255, 120, 160), metal=((240, 250, 255), (100, 140, 180)), face=((40, 150, 255), (80, 230, 230))),
    dict(bg=((44, 6, 20), (16, 10, 46)), acc=((255, 90, 90), (255, 200, 80), (255, 120, 200), (120, 200, 255)),
         up=(120, 255, 160), down=(255, 90, 90), metal=((255, 232, 150), (170, 110, 24)), face=((225, 30, 90), (130, 30, 170))),
    dict(bg=((26, 8, 56), (52, 10, 64)), acc=((230, 120, 255), (120, 200, 255), (255, 215, 110), (120, 255, 190)),
         up=(150, 255, 200), down=(255, 100, 170), metal=((252, 238, 255), (136, 104, 176)), face=((175, 60, 255), (255, 80, 200))),
    dict(bg=((8, 32, 18), (34, 32, 6)), acc=((190, 255, 70), (70, 255, 200), (255, 200, 60), (120, 170, 255)),
         up=(190, 255, 80), down=(255, 110, 90), metal=((255, 208, 146), (144, 84, 32)), face=((70, 180, 40), (0, 160, 160))),
]


def glow_layer(image, painter, blur=14, boost=1.0):
    """painter(draw) draws on a transparent layer; result = glow + crisp copy."""
    w, h = image.size
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    painter(ImageDraw.Draw(layer))
    if blur:
        halo = layer.filter(ImageFilter.GaussianBlur(blur))
        if boost != 1.0:
            halo.putalpha(halo.getchannel("A").point(lambda v: min(255, int(v * boost))))
        image.alpha_composite(halo)
    image.alpha_composite(layer)


def aa_paste(image, size, painter, pos, angle=0, S=3, shrink=1.0):
    """Draw an element at S x scale on its own canvas, rotate, shrink, paste."""
    w, h = size
    layer = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
    painter(ImageDraw.Draw(layer), S)
    if angle:
        layer = layer.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
    layer = layer.resize((int(layer.width * shrink / S), int(layer.height * shrink / S)), Image.Resampling.LANCZOS)
    padded = Image.new("RGBA", (layer.width + 120, layer.height + 120), (0, 0, 0, 0))
    padded.alpha_composite(layer, (60, 60))
    layer = padded
    halo = layer.filter(ImageFilter.GaussianBlur(18))
    x, y = pos[0] - layer.width // 2, pos[1] - layer.height // 2
    image.alpha_composite(halo, (x, y))
    image.alpha_composite(layer, (x, y))


def el_rocket(image, x, y, scale, th, rng):
    a, b = th["acc"][rng.randint(0, 3)], th["acc"][rng.randint(0, 3)]
    def paint(d, S):
        s = lambda *v: tuple(int(i * S) for i in v)
        d.polygon([s(105, 420), s(150, 600), s(195, 420)], fill=(255, 140, 40, 255))
        d.polygon([s(122, 420), s(150, 540), s(178, 420)], fill=(255, 220, 80, 255))
        d.polygon([s(136, 420), s(150, 480), s(164, 420)], fill=(255, 255, 240, 255))
        d.polygon([s(92, 320), s(30, 440), s(108, 420)], fill=b + (255,))
        d.polygon([s(208, 320), s(270, 440), s(192, 420)], fill=b + (255,))
        body = Image.new("L", (300 * S, 600 * S), 0)
        ImageDraw.Draw(body).ellipse(s(88, 40, 212, 440), fill=255)
        base = Image.new("RGBA", body.size, (238, 242, 255, 255))
        bd = ImageDraw.Draw(base)
        bd.rectangle(s(0, 0, 300, 190), fill=a + (255,))
        bd.rectangle(s(0, 335, 300, 358), fill=b + (255,))
        shade = Image.new("RGBA", base.size, (0, 0, 0, 0))
        ImageDraw.Draw(shade).rectangle(s(150, 0, 300, 600), fill=(0, 0, 40, 55))
        base.alpha_composite(shade)
        base.putalpha(body)
        d._image.alpha_composite(base)
        d.ellipse(s(112, 214, 188, 290), fill=(255, 235, 170, 255))
        d.ellipse(s(120, 222, 180, 282), fill=(60, 200, 255, 255))
        d.ellipse(s(130, 230, 150, 250), fill=(255, 255, 255, 160))
    aa_paste(image, (300, 600), paint, (x, y), angle=-32, shrink=0.62)
    # rescale handled by caller via 'scale' (kept for API symmetry)


def el_candles(image, x, y, scale, th, rng):
    n = rng.randint(6, 8)
    def paint(draw):
        px, base = x - n * 15 * scale, y + 90 * scale
        for i in range(n):
            up = rng.random() > 0.3
            col = th["up"] if up else th["down"]
            mid = base - i * 18 * scale - rng.randint(0, 30) * scale
            body = rng.randint(24, 60) * scale
            cx = px + i * 30 * scale
            draw.line((cx, mid - body - 22 * scale, cx, mid + 22 * scale), fill=col + (255,), width=int(4 * scale))
            draw.rounded_rectangle((cx - 9 * scale, mid - body, cx + 9 * scale, mid), radius=3, fill=col + (255,))
    glow_layer(image, paint, blur=10, boost=1.4)


def el_arrows(image, x, y, scale, th, rng):
    col = th["up"]
    pts = [(x - 110 * scale, y + 90 * scale)]
    for i in range(1, 6):
        pts.append((pts[-1][0] + 42 * scale, pts[-1][1] - (30 if i % 2 else -6) * scale - rng.randint(0, 14) * scale))
    def paint(d):
        d.line(pts, fill=col + (255,), width=int(9 * scale), joint="curve")
        (x1, y1), (x0, y0) = pts[-1], pts[-2]
        d.polygon([(x1 + 34 * scale, y1 - 34 * scale), (x1 - 14 * scale, y1 - 14 * scale), (x1 + 12 * scale, y1 + 12 * scale)], fill=col + (255,))
    glow_layer(image, paint, blur=9, boost=1.3)


def el_gem(image, x, y, scale, th, rng):
    col = th["acc"][rng.randint(0, 3)]
    r = 48 * scale
    light, dark = mix(col, (255, 255, 255), 0.55), mix(col, (0, 0, 0), 0.45)
    def paint(d, S):
        c = lambda dx, dy: ((r + dx * r) * S, (r + dy * r) * S)
        d.polygon([c(-.8, -.35), c(-.45, -.8), c(.45, -.8), c(.8, -.35)], fill=light + (255,))
        d.polygon([c(-.8, -.35), c(.8, -.35), c(0, .9)], fill=col + (255,))
        d.polygon([c(-.8, -.35), c(-.2, -.35), c(0, .9)], fill=dark + (255,))
        d.polygon([c(-.45, -.8), c(0, -.35), c(-.2, -.35), c(-.8, -.35)], fill=(255, 255, 255, 140))
        d.polygon([c(.45, -.8), c(0, -.35), c(.8, -.35)], fill=mix(col, (255, 255, 255), 0.25) + (255,))
    aa_paste(image, (int(r * 2), int(r * 2)), paint, (int(x), int(y)), angle=rng.randint(-25, 25), S=4)


def el_minicoin(image, x, y, scale, th, rng):
    r = int(40 * scale)
    def paint(d, S):
        d.ellipse((0, 0, 2 * r * S, 2 * r * S), fill=th["metal"][1] + (255,))
        d.ellipse((3 * S, 3 * S, (2 * r - 3) * S, (2 * r - 3) * S), fill=th["metal"][0] + (255,))
        d.ellipse((10 * S, 10 * S, (2 * r - 10) * S, (2 * r - 10) * S), fill=mix(th["metal"][0], th["metal"][1], 0.35) + (255,))
        d.ellipse((18 * S, 18 * S, (2 * r - 18) * S, (2 * r - 18) * S), outline=th["metal"][0] + (255,), width=3 * S)
    aa_paste(image, (2 * r, 2 * r), paint, (int(x), int(y)), angle=0, S=4)


def el_bolt(image, x, y, scale, th, rng):
    col = th["acc"][1]
    pts = [(0, -60), (-28, 6), (-4, 6), (-18, 60), (30, -10), (4, -10), (22, -60)]
    def paint(d):
        d.polygon([(x + px * scale, y + py * scale) for px, py in pts], fill=col + (255,))
    glow_layer(image, paint, blur=12, boost=1.5)


def el_star(image, x, y, scale, th, rng):
    r = 20 * scale
    col = (255, 255, 255)
    def paint(d):
        k = 0.22
        d.polygon([(x, y - r), (x + r * k, y - r * k), (x + r, y), (x + r * k, y + r * k),
                   (x, y + r), (x - r * k, y + r * k), (x - r, y), (x - r * k, y - r * k)], fill=col + (255,))
    glow_layer(image, paint, blur=8, boost=1.6)


def ribbon_waves(image, th, rng):
    w, h = image.size
    for i in range(4):
        col = th["acc"][i % 4]
        base = rng.randint(330, 560)
        amp, freq, phase = rng.randint(30, 80), rng.uniform(0.004, 0.009), rng.uniform(0, 6.28)
        def paint(d, col=col, base=base, amp=amp, freq=freq, phase=phase):
            for t in range(3):
                pts = [(x, base + t * 11 + amp * math.sin(x * freq + phase + t * 0.5)
                        + 0.25 * amp * math.sin(x * freq * 2.3)) for x in range(0, w + 8, 8)]
                d.line(pts, fill=col + (150 - t * 40,), width=5 - t, joint="curve")
        glow_layer(image, paint, blur=9, boost=1.2)


def background(size, th, rng):
    c1, c2 = th["bg"]
    base = Image.linear_gradient("L").resize((size, size))
    image = ImageOps.colorize(base, c1, c2).convert("RGBA")
    orbs = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    od = ImageDraw.Draw(orbs)
    for i in range(6):
        x, y, r = rng.randint(0, size), rng.randint(0, size), rng.randint(140, 300)
        od.ellipse((x - r, y - r, x + r, y + r), fill=th["acc"][i % 4] + (70,))
    image.alpha_composite(orbs.filter(ImageFilter.GaussianBlur(90)))
    grid = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grid)
    style = rng.choice(("square", "floor", "dots"))
    if style == "square":
        for i in range(0, size, 54):
            gd.line((i, 0, i, size), fill=(255, 255, 255, 14))
            gd.line((0, i, size, i), fill=(255, 255, 255, 14))
    elif style == "floor":
        horizon = 640
        for i in range(-12, 13):
            gd.line((540 + i * 40, horizon, 540 + i * 190, size), fill=(255, 255, 255, 22))
        for k in range(1, 9):
            y = horizon + (k / 8) ** 2 * (size - horizon)
            gd.line((0, y, size, y), fill=(255, 255, 255, 22))
    else:
        for x in range(30, size, 46):
            for y in range(30, size, 46):
                gd.ellipse((x, y, x + 3, y + 3), fill=(255, 255, 255, 40))
    image.alpha_composite(grid)
    bokeh = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bokeh)
    for _ in range(26):
        x, y, r = rng.randint(0, size), rng.randint(0, size), rng.randint(8, 34)
        bd.ellipse((x - r, y - r, x + r, y + r), fill=rng.choice(th["acc"]) + (rng.randint(25, 70),))
    image.alpha_composite(bokeh.filter(ImageFilter.GaussianBlur(5)))
    return image


def draw_coin(image, cx, cy, radius, th, logo, letters, font):
    S, pad = 4, 70
    d = (radius + pad) * 2
    canvas = Image.new("RGBA", (d * S, d * S), (0, 0, 0, 0))
    c = ImageDraw.Draw(canvas)
    mid, R = d * S // 2, radius * S
    light, dark = th["metal"]
    f1, f2 = th["face"]
    thick = int(R * 0.07)
    c.ellipse((mid - R + thick, mid - R + thick * 2, mid + R + thick, mid + R + thick * 2), fill=mix(dark, (0, 0, 0), 0.45))   # coin edge
    for i in range(60):                                                                    # metal rim
        t = i / 59
        r = int(R * (1 - t * 0.9))
        off = int(R * 0.18 * t)
        c.ellipse((mid - r - off, mid - r - off, mid + r - off, mid + r - off), fill=mix(dark, light, t ** 0.7))
    rim = int(R * 0.86)
    c.ellipse((mid - rim, mid - rim, mid + rim, mid + rim), fill=mix(dark, (0, 0, 0), 0.35))
    ring = int(R * 0.81)
    c.ellipse((mid - ring, mid - ring, mid + ring, mid + ring), fill=th["acc"][2])              # neon ring
    face = int(R * 0.76)
    for i in range(50):                                                                    # face gradient
        t = i / 49
        r = int(face * (1 - t * 0.95))
        off = int(face * 0.20 * t)
        c.ellipse((mid - r - off, mid - r - off, mid + r - off, mid + r - off), fill=mix(f2, f1, t) if t < .5 else mix(f1, mix(f1, (255, 255, 255), .5), (t - .5) * 2))
    if logo is not None:
        plate = int(R * 0.54)
        c.ellipse((mid - plate, mid - plate, mid + plate, mid + plate), fill=(255, 255, 255, 255))
        side = int(plate * 1.6)
        fitted = ImageOps.contain(logo, (side, side), Image.Resampling.LANCZOS)
        canvas.alpha_composite(fitted, (mid - fitted.width // 2, mid - fitted.height // 2))
    else:
        text, size = letters[:5], int(R * 0.62)
        big = ImageFont.truetype(font.path, size)
        while size > 24 and c.textlength(text, font=big) > face * 1.5:
            size -= 8
            big = ImageFont.truetype(font.path, size)
        c.text((mid + 6, mid + 10), text, font=big, fill=(20, 10, 70, 150), anchor="mm")
        c.text((mid, mid), text, font=big, fill=(255, 255, 255, 255), anchor="mm")
    gloss = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(gloss).ellipse((mid - R * 0.9, mid - R * 1.15, mid + R * 0.3, mid - R * 0.1), fill=(255, 255, 255, 46))
    clip = Image.new("L", canvas.size, 0)
    ImageDraw.Draw(clip).ellipse((mid - R, mid - R, mid + R, mid + R), fill=255)
    gloss.putalpha(ImageChops.multiply(gloss.getchannel("A"), clip))
    canvas.alpha_composite(gloss)
    coin = canvas.resize((d, d), Image.Resampling.LANCZOS)
    w, h = image.size
    halo = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(halo).ellipse((cx - radius - 20, cy - radius - 20, cx + radius + 20, cy + radius + 20), fill=th["acc"][0] + (190,))
    image.alpha_composite(halo.filter(ImageFilter.GaussianBlur(60)))
    image.alpha_composite(coin, (cx - d // 2, cy - d // 2))


def outlined_name(image, center, text, font, th):
    w, h = image.size
    inner = Image.new("L", (w, h), 0)
    ImageDraw.Draw(inner).text(center, text, font=font, fill=255, anchor="mm")
    outer = Image.new("L", (w, h), 0)
    ImageDraw.Draw(outer).text(center, text, font=font, fill=255, anchor="mm", stroke_width=11)
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    shadow.putalpha(ImageChops.offset(outer, 0, 12).filter(ImageFilter.GaussianBlur(9)).point(lambda v: int(v * .75)))
    image.alpha_composite(shadow)
    halo = Image.new("RGBA", (w, h), th["acc"][0] + (0,))
    halo.putalpha(outer.filter(ImageFilter.GaussianBlur(26)).point(lambda v: min(255, int(v * 1.5))))
    image.alpha_composite(halo)
    x0, y0, x1, y1 = outer.getbbox()
    rim = ImageOps.colorize(Image.linear_gradient("L").resize((x1 - x0, y1 - y0)), th["metal"][0], th["metal"][1]).convert("RGBA")
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0)); layer.paste(rim, (x0, y0)); layer.putalpha(outer)
    image.alpha_composite(layer)
    ix0, iy0, ix1, iy1 = inner.getbbox()
    fill = ImageOps.colorize(Image.linear_gradient("L").resize((ix1 - ix0, iy1 - iy0)), (255, 255, 255), (206, 214, 255)).convert("RGBA")
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0)); layer.paste(fill, (ix0, iy0)); layer.putalpha(inner)
    image.alpha_composite(layer)


def make_image(signal, filename):
    CHARTS.mkdir(parents=True, exist_ok=True)
    size = 1080
    coin = tag_name(signal["symbol"])
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    variety = int(signal.get("variety", 0) or 0)
    seed = hashlib.sha256(f"{coin}|{signal['status']}|{day}|{variety}".encode()).digest()
    rng = random.Random(seed)
    th = THEMES[(variety * 3 + seed[0]) % len(THEMES)]   # step 3 never repeats back-to-back

    image = background(size, th, rng)
    ribbon_waves(image, th, rng)

    # Random element set: different every post.
    left = rng.choice((el_candles, el_gem, el_minicoin, el_arrows))
    right = rng.choice((el_rocket, el_rocket, el_arrows, el_bolt))
    extras = rng.sample((el_gem, el_minicoin, el_star, el_star, el_bolt), 3)
    if right is left:
        left = el_candles
    left(image, 200, 650, 1.0, th, rng)
    right(image, 880, 640, 1.0, th, rng)
    for fn, (ex, ey) in zip(extras, ((235, 330), (850, 300), (500, 215))):
        fn(image, ex + rng.randint(-25, 25), ey + rng.randint(-25, 25), 0.8, th, rng)
    for _ in range(40):
        ImageDraw.Draw(image).ellipse(((x := rng.randint(40, 1040)) , (y := rng.randint(40, 1040)), x + 3, y + 3),
                                      fill=(255, 255, 255, rng.randint(70, 200)))

    draw_coin(image, 540, 360, 178, th, fetch_logo(signal.get("logo_url")), coin, load_font(120))

    # border + label + brand
    border = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(border).rounded_rectangle((28, 28, 1052, 1052), radius=50, outline=th["acc"][2] + (200,), width=4)
    image.alpha_composite(border.filter(ImageFilter.GaussianBlur(6)))
    image.alpha_composite(border)
    draw = ImageDraw.Draw(image)

    status = signal["status"]
    label = {"CONFIRMED": "Breakout Alert", "MOMENTUM": "Momentum Run",
             "CATALYST": "Catalyst Watch"}.get(status, "Early Watch")
    lf = load_font(42)
    lw = draw.textlength(label, font=lf) + 100
    glow_layer(image, lambda d: d.rounded_rectangle((70, 70, 70 + lw, 150), radius=40, fill=th["acc"][0] + (255,)), blur=14)
    draw = ImageDraw.Draw(image)
    draw.text((70 + lw / 2, 110), label, font=lf, fill=(12, 16, 36), anchor="mm")
    brand = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(brand).rounded_rectangle((770, 72, 1010, 148), radius=22, fill=(10, 16, 40, 200),
                                            outline=th["acc"][2] + (255,), width=3)
    image.alpha_composite(brand)
    draw = ImageDraw.Draw(image)
    draw.polygon([(802, 100), (818, 88), (834, 100), (818, 124)], fill=th["acc"][2])
    draw.text((850, 110), "GEM EYE", font=load_font(30), fill=(255, 255, 255), anchor="lm")

    name = "$" + coin
    outlined_name(image, (540, 640), name, fit_font(draw, name, 820, 170), th)
    draw = ImageDraw.Draw(image)

    closes = signal.get("chart_closes") or []
    if len(closes) > 1:
        low, high = min(closes), max(closes)
        span = max(high - low, 1e-12)
        pts = [(90 + i * 900 / (len(closes) - 1), 905 - (v - low) / span * 120) for i, v in enumerate(closes)]
        col = th["up"]
        if rng.random() < 0.5:
            glow_layer(image, lambda d: d.line(pts, fill=col + (255,), width=7, joint="curve"), blur=9, boost=1.4)
            area = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            ImageDraw.Draw(area).polygon(pts + [(990, 920), (90, 920)], fill=col + (50,))
            image.alpha_composite(area)
        else:
            def bars(d):
                for i, (px, py) in enumerate(pts[::2]):
                    d.rounded_rectangle((px - 6, py, px + 6, 920), radius=5, fill=col + (200,))
            glow_layer(image, bars, blur=8)
        draw = ImageDraw.Draw(image)
        x, y = pts[-1]
        draw.ellipse((x - 12, y - 12, x + 12, y + 12), fill=(255, 255, 255), outline=col, width=5)

    change = signal["change_24h_pct"]
    stats = (("SCORE", f"{signal['score']}/100", th["acc"][1], (255, 255, 255)),
             ("24H", f"{change:+.2f}%", th["up"] if change >= 0 else th["down"], th["up"] if change >= 0 else th["down"]),
             ("VOLUME", f"{signal['volume_ratio']:.1f}x", th["acc"][2], (255, 255, 255)),
             ("BUYERS", f"{signal['buy_ratio'] * 100:.0f}%", th["acc"][3], (255, 255, 255)))
    for i, (title, value, edge, vcol) in enumerate(stats):
        left_x = 62 + i * 245
        glow_layer(image, lambda d, lx=left_x, e=edge: d.rounded_rectangle((lx, 935, lx + 226, 1020), radius=22, outline=e + (255,), width=4), blur=8)
        card = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        ImageDraw.Draw(card).rounded_rectangle((left_x + 3, 938, left_x + 223, 1017), radius=20, fill=(8, 12, 34, 175))
        image.alpha_composite(card)
        draw = ImageDraw.Draw(image)
        draw.text((left_x + 113, 958), title, font=load_font(20), fill=edge, anchor="mm")
        draw.text((left_x + 113, 995), value, font=fit_font(draw, value, 196, 40), fill=vcol, anchor="mm")
    draw.text((540, 1040), "Research only  •  Not financial advice", font=load_font(17, bold=False), fill=(200, 205, 230), anchor="mm")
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


def worth_reposting(signal, state):
    """A coin is posted again within 24h only if something genuinely new appears:
    a new stage (e.g. PRE-PUMP -> CONFIRMED / MOMENTUM) or a new catalyst reason."""
    last = state["last_posted"].get(signal["symbol"])
    if not last:
        return True
    if time.time() - last["time"] >= 24 * 3600:
        return True
    if signal["status"] != last["status"]:
        return True
    return bool(set(signal.get("reasons") or []) - set(last.get("reasons") or []))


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
        signal["variety"] = state["image_counter"]
        state["image_counter"] += 1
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
        if not worth_reposting(signal, state):
            continue
        if posted == 0 and last_post_epoch and time.time() - last_post_epoch < POST_COOLDOWN_SECONDS:
            print("Post cooldown active; stop posting this scan")
            break
        if posted > 0:
            time.sleep(POST_GAP_SECONDS)
        try:
            if publish_one(signal, results):
                state["square_sent"][key] = today
                state["last_posted"][signal["symbol"]] = {
                    "time": time.time(), "status": signal["status"],
                    "reasons": signal.get("reasons") or []}
                state["square_count"] += 1
                posted += 1
                last_post_epoch = time.time()
                state["last_post_epoch"] = last_post_epoch
                print("Published", signal["symbol"], signal["status"])
        except Exception as exc:
            print("Post error", key, str(exc)[:180])

    state["last_posted"] = {k: v for k, v in state["last_posted"].items()
                            if time.time() - v["time"] < 48 * 3600}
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
