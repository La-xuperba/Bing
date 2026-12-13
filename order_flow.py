"""Read-only Binance Spot + USDⓈ-M Futures order-flow snapshots.
No private keys and no order/trading endpoints are used.
"""
from __future__ import annotations

import time
import requests

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "GEM-EYE-public-market-analysis/1.0"})
SPOT_HOSTS = ("https://data-api.binance.vision", "https://api.binance.com")
FUTURES_HOSTS = ("https://fapi.binance.com", "https://fapi1.binance.com")


def _get(hosts, path, params=None):
    last = None
    for attempt, host in enumerate(hosts):
        try:
            r = SESSION.get(host + path, params=params, timeout=8)
            if r.status_code in (418, 429):
                last = f"rate_limited_{r.status_code}"
                retry = r.headers.get("Retry-After")
                try: wait = max(1, min(20, int(float(retry)))) if retry else min(8, 2 ** attempt)
                except Exception: wait = min(8, 2 ** attempt)
                time.sleep(wait)
                continue
            r.raise_for_status()
            return r.json()
        except Exception as exc:
            last = str(exc)[:160]
            if attempt + 1 < len(hosts):
                time.sleep(min(2, 0.4 * (attempt + 1)))
    return None


def _trade_flow(rows, is_agg=False):
    buy = sell = 0.0
    count = 0
    for t in rows or []:
        try:
            # aggTrades: m=True => buyer was maker => seller initiated.
            # recent trades: isBuyerMaker has the same meaning.
            buyer_maker = bool(t.get("m", t.get("isBuyerMaker", True)))
            qty = float(t.get("q", t.get("qty", 0)))
            price = float(t.get("p", t.get("price", 0)))
            quote = qty * price
            if buyer_maker:
                sell += quote
            else:
                buy += quote
            count += 1
        except (TypeError, ValueError):
            continue
    total = buy + sell
    return {"buy_quote": buy, "sell_quote": sell, "delta_quote": buy - sell,
            "delta_pct": ((buy - sell) / total * 100) if total else 0.0,
            "cvd_quote_sample": buy - sell, "buy_ratio": buy / total if total else 0.5, "trades": count}


def _book_imbalance(book):
    try:
        bids = sum(float(p) * float(q) for p, q in book.get("bids", []))
        asks = sum(float(p) * float(q) for p, q in book.get("asks", []))
        return bids / (bids + asks) if bids + asks else 0.5
    except Exception:
        return None


def fetch_order_flow(symbol: str, previous_oi: float | None = None):
    """Fetch one public snapshot. Missing endpoints are reported as unavailable."""
    spot_trades = _get(SPOT_HOSTS, "/api/v3/aggTrades", {"symbol": symbol, "limit": 500})
    spot_book = _get(SPOT_HOSTS, "/api/v3/depth", {"symbol": symbol, "limit": 20})
    fut_trades = _get(FUTURES_HOSTS, "/fapi/v1/aggTrades", {"symbol": symbol, "limit": 500})
    fut_book = _get(FUTURES_HOSTS, "/fapi/v1/depth", {"symbol": symbol, "limit": 20})
    oi_data = _get(FUTURES_HOSTS, "/fapi/v1/openInterest", {"symbol": symbol})
    funding_data = _get(FUTURES_HOSTS, "/fapi/v1/fundingRate", {"symbol": symbol, "limit": 1})
    ratio_data = _get(FUTURES_HOSTS, "/futures/data/globalLongShortAccountRatio",
                      {"symbol": symbol, "period": "5m", "limit": 1})

    spot = _trade_flow(spot_trades) if isinstance(spot_trades, list) else None
    futures = _trade_flow(fut_trades) if isinstance(fut_trades, list) else None
    oi = None
    try:
        oi = float(oi_data["openInterest"]) if isinstance(oi_data, dict) else None
    except (KeyError, TypeError, ValueError):
        pass
    oi_change = ((oi / previous_oi - 1) * 100) if oi is not None and previous_oi else None
    funding = None
    try:
        funding = float(funding_data[-1]["fundingRate"]) if funding_data else None
    except (TypeError, KeyError, ValueError, IndexError):
        pass
    long_short = None
    try:
        long_short = float(ratio_data[-1]["longShortRatio"]) if ratio_data else None
    except (TypeError, KeyError, ValueError, IndexError):
        pass
    sb, fb = _book_imbalance(spot_book or {}), _book_imbalance(fut_book or {})

    # Transparent score: only available components contribute; no invented zeroes.
    parts = []
    if spot: parts.append((max(0, min(100, 50 + spot["delta_pct"] * 1.2)), 0.35))
    if futures: parts.append((max(0, min(100, 50 + futures["delta_pct"] * 1.0)), 0.25))
    if sb is not None: parts.append((sb * 100, 0.15))
    if fb is not None: parts.append((fb * 100, 0.10))
    if oi_change is not None:
        parts.append((max(0, min(100, 50 + oi_change * 4)), 0.10))
    if funding is not None:
        # Extreme positive funding is a crowding risk; negative funding is not automatically bullish.
        parts.append((max(0, min(100, 60 - max(0, funding) * 30000)), 0.05))
    weight = sum(w for _, w in parts)
    score = round(sum(v * w for v, w in parts) / weight) if weight else None
    return {"symbol": symbol, "timestamp": int(time.time()), "spot": spot, "futures": futures,
            "spot_book_imbalance": sb, "futures_book_imbalance": fb,
            "open_interest": oi, "open_interest_change_pct": oi_change,
            "funding_rate": funding, "global_long_short_ratio": long_short,
            "score": score, "coverage": round(weight / 1.0, 2),
            "liquidity_sweep": None,
            "note": "Public read-only snapshot. Trade delta/CVD is only the sampled recent trades, not full historical CVD; OI change is versus the previous stored snapshot and may span multiple scan intervals. Liquidity sweep is a candle sweep/reclaim proxy, not proof of a resting-order sweep. Missing fields are unavailable."}
