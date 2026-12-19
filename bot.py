import os
import json
import time
import subprocess
from pathlib import Path
from datetime import datetime, timezone

import requests
from PIL import Image, ImageDraw, ImageFont

# =========================================================
# GEM EYE — Binance Spot Discovery, Technical Analysis & Publishing
# Spot market only. Futures data is not used for execution.
# =========================================================

BASE = "https://data-api.binance.vision"
FUT = "https://fapi.binance.com"  # read-only context only; BUY remains disabled
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "GEM-EYE/5.0"})

STATE = Path("data/state.json")
OUT = Path("docs/signals.json")
CHARTS = Path("docs/charts")

MIN_SCORE = int(os.getenv("MIN_SCORE", "55"))
MAX_PER_SCAN = min(30, int(os.getenv("SQUARE_MAX_PER_SCAN", "30")))
MAX_PER_DAY = min(99, int(os.getenv("SQUARE_MAX_PER_DAY", "99")))
POST_COOLDOWN_SECONDS = max(60, int(os.getenv("POST_COOLDOWN_SECONDS", "300")))
BUY_ENABLED = False  # GEM EYE is signal-only; execution is not supported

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
    "SKHYB", "SKUUB", "SMCIB", "SMHB", "SNDKB", "SNXXB", "SOXLB",
    "SOXSB", "SPCXB", "SPYB", "SQQQB", "STXB", "TENCENTB", "TMFB",
    "TQQQB", "TSLAB", "TSMB", "TTWOB", "USARB", "USDEB", "UVXYB",
    "VSTB", "WDCB", "WENB", "XIAOMIB", "ZMB"
}

# Stablecoin bases. This is an exclusion set, not a ticker-suffix rule.
STABLECOINS = {
    "USDT", "USDC", "BUSD", "FDUSD", "TUSD", "DAI", "USDE",
    "USDS", "USDP", "USDD", "PYUSD", "USTC", "FRAX", "USDX",
    "EURC", "EURI", "AEUR", "USDS", "GUSD", "LUSD", "SUSD",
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
        "square_count": 0, "square_sent": {}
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
    return api(BASE + "/api/v3/klines", {
        "symbol": symbol, "interval": interval, "limit": limit
    }) or []


def sma(values, period):
    return sum(values[-period:]) / period if len(values) >= period else 0.0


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
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def detect_pattern(highs, lows, closes):
    if len(closes) < 25:
        return "Pattern unavailable"
    recent_highs = highs[-20:]
    recent_lows = lows[-20:]
    h1, h2 = max(recent_highs[:10]), max(recent_highs[10:])
    l1, l2 = min(recent_lows[:10]), min(recent_lows[10:])
    if abs(h1 - h2) / max(h1, h2, 1e-12) < 0.012 and l2 > l1 * 1.015:
        return "Ascending triangle candidate"
    if h2 < h1 * 0.99 and l2 > l1 * 1.01:
        return "Consolidation / possible bull flag"
    if closes[-1] > max(highs[-21:-1]):
        return "20-candle resistance breakout"
    return "No clear confirmed pattern"


def analyze(row):
    symbol = row["symbol"]
    change = float(row["priceChangePercent"])
    quote_volume = float(row["quoteVolume"])
    timeframe_data = {}

    # Evaluate every timeframe independently. Any ONE can pass.
    for timeframe in ("1h", "2h", "4h", "1d"):
        candles = klines(symbol, timeframe)
        # Binance includes the still-forming candle at the end. Ignore it so
        # classifications are based only on closed candles.
        if candles:
            candles = candles[:-1]
        if len(candles) < 110:
            continue

        opens = [float(x[1]) for x in candles]
        highs = [float(x[2]) for x in candles]
        lows = [float(x[3]) for x in candles]
        closes = [float(x[4]) for x in candles]
        volumes = [float(x[5]) for x in candles]

        avg_volume = sum(volumes[-21:-1]) / 20 or 1
        volume_ratio = volumes[-1] / avg_volume
        high20 = max(highs[-20:])
        low20 = min(lows[-20:])
        position = (closes[-1] - low20) / max(high20 - low20, 1e-12)
        ema20 = ema(closes, 20)
        ema10 = ema(closes, 10)
        ema55 = ema(closes, 55)
        ma50 = sma(closes, 50)
        rsi_value = rsi(closes)
        pattern = detect_pattern(highs, lows, closes)

        tf_pass = (
            volume_ratio >= 1.25
            and closes[-1] > ema20
            and position >= 0.52
            and change <= 20
        )
        tf_score = min(100, round(
            min(25, max(0, (volume_ratio - 1) * 10))
            + (15 if closes[-1] > ema20 else 0)
            + (10 if ema10 > ema20 else 0)
            + (10 if ema20 > ema55 else 0)
            + (10 if position >= 0.65 else 5 if position >= 0.52 else 0)
            + (10 if 45 <= rsi_value <= 68 else 0)
            + (10 if -8 <= change <= 12 else 0)
            + (10 if quote_volume >= 1_000_000 else 5 if quote_volume >= 250_000 else 0)
        ))
        timeframe_data[timeframe] = {
            "close": closes[-1], "open": opens[-1],
            "ema10": ema10, "ema20": ema20, "ema55": ema55,
            "ma50": ma50, "rsi": round(rsi_value, 2),
            "volume_ratio": round(volume_ratio, 2),
            "high20": high20, "low20": low20,
            "position20": round(position, 3),
            "pass": bool(tf_pass), "score": tf_score,
            "pattern": pattern,
            "opens": opens[-150:], "highs": highs[-150:],
            "lows": lows[-150:], "closes": closes[-150:],
            "volumes": volumes[-150:]
        }

    if not timeframe_data:
        return None

    passing = [tf for tf, item in timeframe_data.items() if item["pass"]]
    best_tf = max(timeframe_data, key=lambda tf: timeframe_data[tf]["score"])
    best = timeframe_data[best_tf]
    score = best["score"]

    # Three-tier signal classification. These are evidence grades, not
    # probabilities or guaranteed outcomes. Never promote an extended coin.
    sell_pressure = all(
        item["close"] < item["ema20"] for item in timeframe_data.values()
    ) and change < 0
    extended = change > 20
    passing_count = len(passing)
    best_rsi = float(best["rsi"])
    best_volume = float(best["volume_ratio"])
    status = "WATCHLIST"

    if passing and score >= MIN_SCORE and not extended and not sell_pressure:
        status = "EARLY ALERT"
    if (passing_count >= 2 and score >= 68 and not extended
            and not sell_pressure and 42 <= best_rsi <= 72):
        status = "CONFIRMED SIGNAL"
    if (passing_count >= 3 and score >= 80 and best_volume >= 1.5
            and 48 <= best_rsi <= 68 and change <= 15
            and not extended and not sell_pressure):
        status = "HIGH CONFIDENCE"

    # Trading is not part of GEM EYE. No wallet, order or execution code.
    if BUY_ENABLED:
        print("BUY setting ignored: GEM EYE is signal-only:", symbol)

    chart_tf = best_tf
    chart = timeframe_data[chart_tf]
    return {
        "symbol": symbol, "status": status, "score": score,
        "signal_category": status,
        "passing_timeframes_count": passing_count,
        "best_timeframe": best_tf, "passing_timeframes": passing,
        "price": chart["close"], "change_24h_pct": change,
        "quote_volume_24h": quote_volume,
        "volume_ratio_1h": chart["volume_ratio"],
        "sell_pressure": sell_pressure, "extended": extended,
        "pattern": chart["pattern"], "rsi": chart["rsi"],
        "timeframes": {
            tf: {k: v for k, v in item.items()
                 if k not in ("opens", "highs", "lows", "closes", "volumes")}
            for tf, item in timeframe_data.items()
        },
        "chart_data": {
            "timeframe": chart_tf, "opens": chart["opens"],
            "highs": chart["highs"], "lows": chart["lows"],
            "closes": chart["closes"], "volumes": chart["volumes"],
            "ema10": ema(chart["closes"], 10),
            "ema20": ema(chart["closes"], 20),
            "ema55": ema(chart["closes"], 55),
            "ma50": sma(chart["closes"], 50),
            "ma100": sma(chart["closes"], 100),
            "high20": chart["high20"], "low20": chart["low20"]
        },
        "updated": datetime.now(timezone.utc).isoformat()
    }


def load_fonts():
    paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    ]
    try:
        return (
            ImageFont.truetype(paths[1], 43),
            ImageFont.truetype(paths[1], 25),
            ImageFont.truetype(paths[0], 18),
            ImageFont.truetype(paths[0], 15)
        )
    except Exception:
        default = ImageFont.load_default()
        return default, default, default, default


def macd_series(values, fast=12, slow=26, signal_period=9):
    def series_ema(data, period):
        if not data:
            return []
        alpha = 2 / (period + 1)
        out = [float(data[0])]
        for value in data[1:]:
            out.append(float(value) * alpha + out[-1] * (1 - alpha))
        return out
    if len(values) < slow + signal_period:
        return [], [], []
    fast_line = series_ema(values, fast)
    slow_line = series_ema(values, slow)
    line = [a - b for a, b in zip(fast_line, slow_line)]
    sig = series_ema(line, signal_period)
    hist = [a - b for a, b in zip(line, sig)]
    return line, sig, hist


def make_chart(signal, filename, style_index=0):
    """Render evidence-based technical chart, or a clearly-labelled artwork fallback."""
    CHARTS.mkdir(parents=True, exist_ok=True)
    width, height = 1200, 900
    styles = [
        {"name": "EMERALD GRID", "bg": (5, 18, 19), "palette": ((37, 225, 157), (255, 105, 125), (70, 160, 255)), "motif": 0},
        {"name": "GOLD EDITION", "bg": (23, 17, 9), "palette": ((255, 195, 72), (240, 93, 100), (255, 225, 150)), "motif": 1},
        {"name": "CYBER NEON", "bg": (9, 10, 28), "palette": ((75, 225, 255), (255, 91, 145), (170, 120, 255)), "motif": 2},
        {"name": "AURORA", "bg": (8, 24, 25), "palette": ((160, 245, 105), (255, 115, 165), (90, 225, 195)), "motif": 3},
        {"name": "BLUEPRINT", "bg": (8, 17, 31), "palette": ((105, 180, 255), (255, 125, 105), (205, 175, 255)), "motif": 4},
        {"name": "VIOLET LUXE", "bg": (22, 11, 29), "palette": ((210, 145, 255), (255, 115, 135), (255, 205, 120)), "motif": 5},
        {"name": "ARCTIC GLASS", "bg": (9, 23, 31), "palette": ((100, 235, 235), (255, 135, 115), (180, 225, 255)), "motif": 6},
    ]
    style = styles[style_index % len(styles)]
    up_color, down_color, accent = style["palette"]
    image = Image.new("RGB", (width, height), style["bg"])
    draw = ImageDraw.Draw(image)
    title_font, sub_font, text_font, tiny_font = load_fonts()
    motif = style["motif"]
    if motif == 0:
        for x in range(-900, width, 90):
            draw.line((x, 0, x + 900, 900), fill=(13, 43, 39), width=1)
    elif motif == 1:
        for i in range(18):
            draw.line((0, 250 + i * 22, 420 + i * 35, 0), fill=(54, 39, 19), width=2)
            draw.line((1200, 620 + i * 15, 850 - i * 20, 900), fill=(54, 39, 19), width=2)
    elif motif == 2:
        for y in range(0, height, 13):
            draw.line((0, y, width, y), fill=(22, 24, 57), width=1)
        for x in range(40, width, 180):
            draw.line((x, 0, x - 180, height), fill=(25, 25, 65), width=2)
    elif motif == 3:
        for i in range(12):
            y = 40 + i * 70
            draw.arc((-250, y - 180, 900, y + 260), 190, 345, fill=(18, 65 + i, 57), width=3)
    elif motif == 4:
        for x in range(35, width, 34):
            for y in range(35, height, 34):
                draw.ellipse((x, y, x + 2, y + 2), fill=(30, 53, 78))
    elif motif == 5:
        for r in (170, 260, 350, 440, 530):
            draw.ellipse((600-r, 440-r, 600+r, 440+r), outline=(48, 28, 64), width=2)
    else:
        for x in range(-300, 1500, 160):
            draw.polygon([(x, 0), (x + 70, 0), (x - 250, 900), (x - 320, 900)], outline=(20, 51, 65))
    draw.rounded_rectangle((24, 20, 1176, 875), radius=28, outline=accent, width=2)
    # Give each post a different composition, not only a different palette.
    layout_variant = style_index % 5
    base_symbol = get_base_asset(signal.get("symbol", "GEM")).replace("USDT", "")
    if layout_variant == 0:
        draw.rounded_rectangle((40, 28, 49, 865), radius=4, fill=accent)
        draw.text((1030, 42), "01 / RADAR", font=tiny_font, fill=accent)
    elif layout_variant == 1:
        draw.rounded_rectangle((42, 28, 1158, 225), radius=22, outline=accent, width=3)
        draw.line((65, 222, 1135, 222), fill=accent, width=2)
        draw.text((950, 42), "FIELD NOTE", font=tiny_font, fill=accent)
    elif layout_variant == 2:
        draw.rectangle((875, 25, 1170, 230), fill=tuple(max(0, int(c * 0.55)) for c in style["bg"]))
        draw.text((900, 90), base_symbol[:9], font=title_font, fill=accent)
        draw.text((900, 150), "ASSET FOCUS", font=tiny_font, fill=(175, 195, 190))
    elif layout_variant == 3:
        draw.line((55, 30, 55, 220), fill=accent, width=6)
        draw.ellipse((1040, 35, 1145, 140), outline=accent, width=4)
        draw.ellipse((1060, 55, 1125, 120), outline=up_color, width=3)
        draw.text((1060, 75), "GE", font=tiny_font, fill=up_color)
    else:
        draw.rounded_rectangle((42, 30, 1158, 100), radius=16, fill=tuple(max(0, int(c * 0.7)) for c in style["bg"]), outline=accent, width=1)
        draw.text((930, 52), "MARKET BRIEF", font=tiny_font, fill=accent)
    status = signal.get("status", "WATCHLIST")
    draw.text((55, 38), "GEM EYE  /  " + style["name"] + "  /  SPOT MARKET INTELLIGENCE", font=text_font, fill=(190, 205, 200))
    draw.text((55, 72), status, font=title_font, fill=up_color)
    draw.text((58, 130), signal.get("symbol", "UNKNOWN"), font=sub_font, fill=(245, 249, 247))
    draw.text((58, 169),
              f"Score {signal.get('score', 0)}/100   |   TF {signal.get('best_timeframe', '—')}   |   24h {signal.get('change_24h_pct', 0):.2f}%",
              font=text_font, fill=(185, 207, 200))
    draw.text((58, 202),
              f"Pattern: {signal.get('pattern', 'Not available')}   |   RSI: {signal.get('rsi', '—')}",
              font=tiny_font, fill=(155, 185, 177))

    data = signal.get("chart_data") or {}
    opens, highs, lows, closes, volumes = (data.get(k, []) for k in ("opens", "highs", "lows", "closes", "volumes"))
    import math
    valid = (
        len(closes) >= 110
        and all(len(a) == len(closes) for a in (opens, highs, lows, volumes))
        and all(all(math.isfinite(float(v)) and float(v) > 0 for v in arr)
                for arr in (opens, highs, lows, closes))
        and all(float(lows[i]) <= min(float(opens[i]), float(closes[i]))
                <= max(float(opens[i]), float(closes[i])) <= float(highs[i])
                for i in range(len(closes)))
    )

    if not valid:
        # Premium non-technical artwork only. No chart-like bars or invented market data.
        cx, cy = 850, 475
        if motif in (0, 5):
            for radius, shade in ((300, (17, 48, 48)), (245, (20, 67, 61)),
                                  (185, (25, 91, 76)), (125, (33, 118, 91))):
                draw.ellipse((cx-radius, cy-radius, cx+radius, cy+radius), outline=shade, width=5)
        elif motif in (1, 4):
            for i in range(9):
                draw.polygon([(cx, cy-300+i*18), (cx+280-i*18, cy),
                              (cx, cy+300-i*18), (cx-280+i*18, cy)], outline=accent, width=2)
        elif motif == 2:
            for i in range(12):
                draw.arc((cx-300+i*12, cy-300+i*12, cx+300-i*12, cy+300-i*12),
                         i*20, 270+i*20, fill=accent, width=4)
        else:
            for i in range(10):
                draw.line((cx-300, cy-260+i*55, cx+300, cy-100+i*55), fill=(25, 65, 65), width=8)
        draw.ellipse((cx-112, cy-112, cx+112, cy+112), fill=style["bg"], outline=up_color, width=8)
        draw.ellipse((cx-82, cy-82, cx+82, cy+82), outline=accent, width=4)
        draw.text((cx-60, cy-42), "GE", font=title_font, fill=(240, 255, 249))
        for angle in range(0, 360, 45):
            rad = math.radians(angle)
            px = cx + int(275 * math.cos(rad))
            py = cy + int(275 * math.sin(rad))
            draw.ellipse((px-9, py-9, px+9, py+9), fill=accent)
        draw.text((58, 330), signal.get("symbol", "CRYPTO").replace("USDT", ""),
                  font=title_font, fill=(240, 250, 246))
        draw.text((62, 395), "GEM EYE MARKET WATCH", font=sub_font, fill=up_color)
        draw.text((62, 455), status, font=sub_font, fill=(245, 248, 245))
        draw.text((62, 510), "Spot market research", font=text_font, fill=(165, 195, 185))
        draw.text((55, 825), "GEM EYE • Research only", font=tiny_font, fill=(125, 155, 150))
        image.save(filename, format="PNG")
        return

    # Use a recent, readable window. Values are computed from real Binance OHLCV.
    opens, highs, lows, closes, volumes = [a[-120:] for a in (opens, highs, lows, closes, volumes)]
    n = len(closes)
    left, right = 80, 1120
    price_top, price_bottom = 270, 555
    vol_top, vol_bottom = 575, 650
    rsi_top, rsi_bottom = 680, 745
    macd_top, macd_bottom = 765, 820
    lo, hi = min(lows), max(highs)
    pad = max((hi-lo)*0.10, abs(hi)*0.001)
    lo, hi = lo-pad, hi+pad
    span = max(hi-lo, 1e-12)
    step = (right-left)/n
    def xcoord(i): return left + (i+0.5)*step
    def ycoord(v): return price_bottom - (v-lo)/span*(price_bottom-price_top)

    for i in range(5):
        y = price_top + i*(price_bottom-price_top)/4
        draw.line((left, y, right, y), fill=(29, 48, 55), width=1)

    # Fibonacci retracement from visible swing low to swing high.
    swing_low, swing_high = min(lows), max(highs)
    fib_levels = ((0.0, swing_high), (0.236, swing_high-(swing_high-swing_low)*0.236),
                  (0.382, swing_high-(swing_high-swing_low)*0.382),
                  (0.5, swing_high-(swing_high-swing_low)*0.5),
                  (0.618, swing_high-(swing_high-swing_low)*0.618),
                  (0.786, swing_high-(swing_high-swing_low)*0.786), (1.0, swing_low))
    for ratio, value in fib_levels:
        y = ycoord(value)
        draw.line((left, y, right, y), fill=(67, 75, 69), width=1)
        draw.text((right-65, y-15), f"{ratio:.3f}", font=tiny_font, fill=(145, 165, 150))

    candle_w = max(3, min(10, int(step*0.62)))
    for i, (op, high, low, close) in enumerate(zip(opens, highs, lows, closes)):
        x = xcoord(i); color = up_color if close >= op else down_color
        draw.line((x, ycoord(high), x, ycoord(low)), fill=color, width=2)
        y1, y2 = ycoord(op), ycoord(close)
        draw.rectangle((x-candle_w/2, min(y1,y2), x+candle_w/2, max(y1,y2)+1), fill=color)

    def rolling_average(values, period, exponential=False):
        out=[]
        if exponential:
            alpha=2/(period+1); current=None
            for i,v in enumerate(values):
                current=float(v) if current is None else float(v)*alpha+current*(1-alpha)
                out.append(current)
        else:
            for i in range(len(values)):
                out.append(sum(values[max(0,i-period+1):i+1])/min(i+1,period))
        return out

    for period, color, exp in ((10,(255,215,95),True),(20,(80,190,255),True),
                               (55,(235,125,190),True),(50,(185,145,255),False),
                               (100,(100,220,215),False)):
        if n < period: continue
        vals=rolling_average(closes,period,exp)
        pts=[(xcoord(i),ycoord(v)) for i,v in enumerate(vals) if i >= period-1]
        if len(pts)>1: draw.line(pts, fill=color, width=2)

    # Mark a candidate pattern with the actual local resistance/support area.
    pattern = signal.get("pattern", "")
    if "triangle" in pattern.lower() or "flag" in pattern.lower() or "breakout" in pattern.lower():
        resistance=max(highs[-20:-1])
        ry=ycoord(resistance)
        draw.line((xcoord(max(0,n-24)), ry, right, ry), fill=accent, width=3)
        draw.rounded_rectangle((left+8, price_top+8, left+360, price_top+42), radius=8, fill=(16,38,39), outline=accent, width=1)
        draw.text((left+18, price_top+15), "PATTERN AREA / RESISTANCE", font=tiny_font, fill=accent)

    # Volume bars.
    vmax=max(volumes) or 1
    for i,v in enumerate(volumes):
        x=xcoord(i); y=vol_bottom-(v/vmax)*(vol_bottom-vol_top)
        color=up_color if closes[i]>=opens[i] else down_color
        draw.rectangle((x-candle_w/2,y,x+candle_w/2,vol_bottom), fill=color)

    # RSI panel (Wilder-style smoothed approximation).
    rsi_vals=[]
    for i in range(n):
        if i < 14: rsi_vals.append(50.0); continue
        gains=[]; losses=[]
        for a,b in zip(closes[i-14:i],closes[i-13:i]):
            d=b-a; gains.append(max(d,0)); losses.append(max(-d,0))
        ag=sum(gains)/14; al=sum(losses)/14
        rsi_vals.append(100 if al==0 else 100-(100/(1+ag/al)))
    draw.line((left,rsi_top+(rsi_bottom-rsi_top)*0.3,right,rsi_top+(rsi_bottom-rsi_top)*0.3),fill=(90,65,65),width=1)
    draw.line((left,rsi_top+(rsi_bottom-rsi_top)*0.7,right,rsi_top+(rsi_bottom-rsi_top)*0.7),fill=(90,65,65),width=1)
    rpts=[(xcoord(i),rsi_bottom-v/100*(rsi_bottom-rsi_top)) for i,v in enumerate(rsi_vals)]
    draw.line(rpts,fill=(255,205,95),width=2)

    # MACD histogram panel.
    mline, msig, mhist = macd_series(closes)
    if mhist:
        mmax=max(max(abs(v) for v in mhist),1e-12)
        mid=(macd_top+macd_bottom)/2
        draw.line((left,mid,right,mid),fill=(75,90,95),width=1)
        for i,v in enumerate(mhist):
            y=mid-(v/mmax)*(macd_bottom-macd_top)*0.46
            color=up_color if v>=0 else down_color
            draw.rectangle((xcoord(i)-candle_w/2,min(mid,y),xcoord(i)+candle_w/2,max(mid,y)+1),fill=color)
        line_scale = max(max(abs(v) for v in mline), max(abs(v) for v in msig), 1e-12)
        macd_pts = [(xcoord(i), mid-(v/line_scale)*(macd_bottom-macd_top)*0.40)
                    for i,v in enumerate(mline)]
        sig_pts = [(xcoord(i), mid-(v/line_scale)*(macd_bottom-macd_top)*0.40)
                   for i,v in enumerate(msig)]
        if len(macd_pts) > 1:
            draw.line(macd_pts, fill=(90, 205, 255), width=2)
            draw.line(sig_pts, fill=(255, 205, 95), width=2)

    draw.text((55, 238), "PRICE • EMA 10/20/55 • MA 50/100 • FIBONACCI", font=tiny_font, fill=(165,190,182))
    draw.text((55, 558), "VOLUME", font=tiny_font, fill=(165,190,182))
    draw.text((55, 657), "RSI 14", font=tiny_font, fill=(165,190,182))
    draw.text((55, 747), "MACD 12/26/9", font=tiny_font, fill=(165,190,182))
    draw.text((55, 850), "Binance Spot OHLCV • Pattern labels are candidates, not guarantees • Research only", font=tiny_font, fill=(125,155,150))
    image.save(filename, quality=95)


def tag_name(symbol):
    base = get_base_asset(symbol)
    return base.replace("_", "").replace("-", "")


def build_post_text(signal, companions=None):
    """Create a coin-specific post with varied editorial angles and wording."""
    primary = tag_name(signal["symbol"])
    status = signal.get("status", "WATCHLIST")
    change = float(signal.get("change_24h_pct", 0) or 0)
    volume_ratio = float(signal.get("volume_ratio_1h", 0) or 0)
    timeframe = signal.get("best_timeframe", "")
    score = int(signal.get("score", 0) or 0)
    rsi_value = signal.get("rsi")
    pattern = str(signal.get("pattern", "") or "")
    has_pattern = bool(pattern and not pattern.lower().startswith(("no clear", "pattern unavailable")))

    # Stable per-coin variation: different editorial angle, not just a changed ticker.
    variant = sum(ord(ch) for ch in primary) % 8
    move = f"{change:+.2f}%"
    volume_note = (f"{volume_ratio:.2f}x its recent average" if volume_ratio > 0 else "not available")
    tf_note = timeframe or "the selected timeframe"

    if status == "HIGH CONFIDENCE":
        openings = [
            f"{primary} has cleared multiple checks: {move} over 24h, with {volume_note} volume on {tf_note}.",
            f"Multi-timeframe strength is showing in {primary}. Its 24h move is {move}; relative volume is {volume_note}.",
            f"A stronger setup is forming in {primary}: {move} over 24h and {volume_note} volume on {tf_note}.",
        ]
        questions = ["Which level would invalidate this setup for you?",
                     "Do you see enough follow-through to keep this on your radar?",
                     "What would you watch next before trusting this move?"]
    elif status == "CONFIRMED SIGNAL":
        openings = [
            f"{primary} has confirmation across more than one timeframe. The 24h move is {move}; volume is {volume_note} on {tf_note}.",
            f"A multi-timeframe signal has appeared for {primary}: {move} over 24h, with {volume_note} relative volume.",
            f"{primary} is showing a confirmed technical setup, not a guaranteed move. Current 24h change: {move}.",
        ]
        questions = ["Would you wait for a retest, or keep monitoring momentum?",
                     "What price action would strengthen this confirmation?",
                     "Does this setup look sustainable to you?"]
    elif status == "EARLY ALERT":
        openings = [
            f"Early alert on {primary}: 24h change {move}, with {volume_note} volume on {tf_note}.",
            f"{primary} is showing an early technical change. Volume is {volume_note}; the 24h move is {move}.",
            f"{primary} is on the early-watch list after a {move} 24h move. Confirmation is still developing.",
        ]
        questions = ["Would you keep this on a watchlist, or wait for confirmation?",
                     "What would you need to see before trusting this setup?",
                     "Is this worth monitoring, or does it need more evidence?"]
    elif status == "TOP 3 FLASH SPIKE":
        openings = [
            f"Momentum check: {primary} has moved {move} in 24 hours. That is a fast move, not a buy signal.",
            f"On the radar — {primary} is up {move} over 24h. The next question is whether momentum can hold.",
            f"{primary} is moving quickly ({move} in 24h). Chasing a spike can be risky; watch how price behaves next.",
            f"A fresh momentum burst in {primary}: {move} over 24h. Is this strength sustainable?",
        ]
        questions = ["Would you watch for a pullback, or stay away after this move?",
                     "Do you think this momentum can continue, or is it overheating?",
                     "Would you wait for consolidation before considering it?"]
    elif status == "PRE-PUMP":
        structure = f" The current chart read is {pattern.lower()}." if has_pattern else " The setup is still developing; no clear pattern is confirmed."
        openings = [
            f"Early setup watch: {primary} is up {move}, while {tf_note} volume is {volume_note}.{structure}",
            f"{primary} is drawing attention before a confirmed breakout. Volume is {volume_note} on {tf_note}; 24h change: {move}.{structure}",
            f"Not calling a pump — just tracking the setup. {primary} shows {move} over 24h and {volume_note} volume on {tf_note}.{structure}",
            f"Pre-breakout watch for {primary}: {move} over 24h, with activity at {volume_note} on {tf_note}.{structure}",
        ]
        questions = ["Would you keep this on a watchlist, or wait for a clearer trigger?",
                     "What would you need to see before trusting this setup?",
                     "Is this worth monitoring, or does it need more confirmation?"]
    else:
        rsi_note = f" RSI is {float(rsi_value):.1f}." if rsi_value is not None else ""
        openings = [
            f"Watchlist update: {primary} is {move} over 24h. {tf_note} volume is {volume_note}.{rsi_note}",
            f"No buy call here. {primary} stays on the radar with a {move} 24h move and {volume_note} volume on {tf_note}.{rsi_note}",
            f"A closer look at {primary}: price change {move}; activity {volume_note} on {tf_note}.{rsi_note}",
            f"{primary} remains a monitor-only idea for now. 24h move: {move}; relative volume: {volume_note}.{rsi_note}",
        ]
        questions = ["Would you keep watching this, or remove it from the list?",
                     "What confirmation would make this chart more interesting?",
                     "Would you wait for stronger evidence before taking a view?"]

    # Eight distinct combinations of opening and question, selected per asset.
    body = openings[variant % len(openings)] + "\n" + questions[(variant // 2) % len(questions)]

    qualified = []
    for item in (companions or []):
        symbol = item.get("symbol", "")
        if not symbol or symbol == signal.get("symbol") or is_excluded_coin(symbol):
            continue
        if int(item.get("score", 0) or 0) < MIN_SCORE:
            continue
        if item.get("status") not in ("EARLY ALERT", "CONFIRMED SIGNAL", "HIGH CONFIDENCE"):
            continue
        if symbol not in [x.get("symbol") for x in qualified]:
            qualified.append(item)
        if len(qualified) == 2:
            break

    related_tags = {
        "WATCHLIST": ("#MarketWatch", "#CryptoAnalysis"),
        "EARLY ALERT": ("#EarlyAlert", "#CryptoAnalysis"),
        "CONFIRMED SIGNAL": ("#ConfirmedSignal", "#CryptoAnalysis"),
        "HIGH CONFIDENCE": ("#HighConfidence", "#CryptoAnalysis"),
    }.get(status, ("#CryptoAnalysis", "#MarketWatch"))
    hashtags = [f"#{primary}", *related_tags]
    cashtags = [f"${primary}"] + [f"${tag_name(x['symbol'])}" for x in qualified]
    return body + "\n\n" + " ".join(hashtags) + " \n" + " ".join(cashtags) + " "


def publish_one(signal, style, companions=None):
    if is_excluded_coin(signal["symbol"]):
        print("BLOCKED FROM POST:", signal["symbol"])
        return False

    image_path = CHARTS / (
        signal["symbol"] + "_" + signal["status"].replace(" ", "_") + ".png"
    )
    style_seed = sum(ord(ch) for ch in (signal["symbol"] + signal["status"])) + int(style or 0)
    make_chart(signal, image_path, style_seed)
    safe_companions = [x for x in (companions or []) if not is_excluded_coin(x.get("symbol", ""))]
    post_text = build_post_text(signal, safe_companions)
    env = os.environ.copy()
    command = [
        "node", "square/scripts/post-image.mjs",
        "--text", post_text, "--images", str(image_path)
    ]
    result = subprocess.run(
        command, env=env, capture_output=True, text=True, timeout=180
    )
    print(result.stdout[-1000:])
    if result.returncode != 0:
        print("SQUARE POST FAILED:", result.stderr[-1000:])
        return False
    return "Success!" in result.stdout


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
    leveraged_fragments = ("UPUSDT", "DOWNUSDT", "BULLUSDT", "BEARUSDT")
    rows = [
        row for row in tickers
        if row.get("symbol") in allowed
        and not any(fragment in row.get("symbol", "") for fragment in leveraged_fragments)
    ]
    rows = filter_eligible_coins(rows)
    # Re-filter persisted data so previously stored BSTOCK/stablecoin entries disappear.
    state["watchlist"] = {k: v for k, v in state["watchlist"].items() if not is_excluded_coin(k)}
    state["signals"] = [x for x in state["signals"] if not is_excluded_coin(x.get("symbol", ""))]
    rows.sort(key=lambda item: float(item.get("quoteVolume", 0)), reverse=True)
    print("Eligible non-stable, non-BSTOCK Spot pairs:", len(rows))

    # Stage 1: broad discovery. Stage 2: bounded deep analysis to protect API limits.
    shortlist = rows[:130]
    results = []
    for index, row in enumerate(shortlist, 1):
        try:
            signal = analyze(row)
            if signal and not is_excluded_coin(signal["symbol"]):
                results.append(signal)
                state["watchlist"][signal["symbol"]] = signal
        except Exception as exc:
            print("Skip", row["symbol"], str(exc)[:150])
        if index % 20 == 0:
            print("Deep scanned", index, "/", len(shortlist))

    # No separate flash-spike category: late 24h gainers are not early signals.
    flash_signals = []

    candidates = [
        item for item in results
        if item["status"] in ("EARLY ALERT", "CONFIRMED SIGNAL", "HIGH CONFIDENCE")
    ] + flash_signals
    priority = {"HIGH CONFIDENCE": 3, "CONFIRMED SIGNAL": 2, "EARLY ALERT": 1}
    candidates.sort(
        key=lambda item: (priority.get(item["status"], 0),
                          item["score"], item["change_24h_pct"]),
        reverse=True
    )

    remaining = max(
        0, min(MAX_PER_SCAN, MAX_PER_DAY - int(state.get("square_count", 0)))
    )
    posted = 0
    last_post_epoch = float(state.get("last_post_epoch", 0) or 0)
    for signal in candidates:
        if posted >= remaining:
            break
        if is_excluded_coin(signal["symbol"]):
            continue
        key = signal["symbol"] + "|" + signal["status"]
        if state["square_sent"].get(key) == today:
            continue
        try:
            now_epoch = time.time()
            if last_post_epoch and now_epoch - last_post_epoch < POST_COOLDOWN_SECONDS:
                wait_for = POST_COOLDOWN_SECONDS - (now_epoch - last_post_epoch)
                print(f"Post cooldown: waiting {int(wait_for)} seconds")
                time.sleep(wait_for)
            qualified_companions = sorted(
                [x for x in results if x["symbol"] != signal["symbol"]
                 and x.get("score", 0) >= MIN_SCORE
                 and x.get("status") in ("EARLY ALERT", "CONFIRMED SIGNAL", "HIGH CONFIDENCE")
                 and not is_excluded_coin(x["symbol"])],
                key=lambda x: x.get("score", 0), reverse=True
            )
            if publish_one(signal, posted, qualified_companions):
                state["square_sent"][key] = today
                state["square_count"] += 1
                posted += 1
                last_post_epoch = time.time()
                state["last_post_epoch"] = last_post_epoch
                print("Published", signal["symbol"], signal["status"])
        except Exception as exc:
            print("Post error", key, str(exc)[:180])

    # Safety-filter historical exports too, so excluded coins do not linger.
    safe_results = [item for item in results if not is_excluded_coin(item["symbol"])]
    safe_flash = [item for item in flash_signals if not is_excluded_coin(item["symbol"])]
    state["signals"] = (state["signals"] + safe_results + safe_flash)[-500:]
    state["watchlist"] = {
        key: value for key, value in state["watchlist"].items()
        if not is_excluded_coin(key)
        and (datetime.now(timezone.utc) -
             datetime.fromisoformat(value["updated"])).days < 14
    }
    state["last_run"] = datetime.now(timezone.utc).isoformat()
    save_state(state)
    print(
        "DONE | analyzed", len(results),
        "| posted", posted,
        "| daily total", state["square_count"]
    )


if __name__ == "__main__":
    main()
