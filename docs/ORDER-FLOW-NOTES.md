# GEM EYE — Spot + Futures Order Flow

This release adds **read-only** public-market analysis. It does not submit, amend, or cancel orders and does not use private trading credentials.

## Public data used

- Binance Spot: `GET /api/v3/aggTrades`, `GET /api/v3/depth`
- Binance USDⓈ-M Futures: `GET /fapi/v1/aggTrades`, `GET /fapi/v1/depth`, `GET /fapi/v1/openInterest`, `GET /fapi/v1/fundingRate`, `GET /futures/data/globalLongShortAccountRatio`

## Metrics

- Aggressor buy/sell quote volume and delta on a bounded recent-trade sample.
- Sampled CVD estimate (sum of sampled quote delta), not complete historical exchange CVD.
- Spot and Futures order-book depth imbalance.
- Open Interest snapshot and change versus the previous saved scan.
- Latest funding rate and global account long/short ratio.
- Candle-based liquidity sweep/reclaim proxy.
- A weighted Order Flow score with coverage; unavailable inputs remain unavailable rather than being treated as zero.

## Limits

- Binance public endpoints may be unavailable or rate-limited in some regions. Missing fields are shown as N/A.
- The global long/short ratio is an account ratio, not a count of all market positions.
- Order-book depth is a snapshot and can change or be cancelled; it is not proof of executed liquidity.
- Trade delta is sampled and is not a full-market footprint or full-history CVD.
- Open Interest change compares scans; it is not a tick-by-tick series.
- The scanner caches each symbol's Order Flow snapshot during a scan to reduce API calls.

No Futures trading functionality is included.


## Scanner quality gates (updated)
- Minimum 24h Spot quote volume defaults to 1,000,000 USDT (workflow configurable).
- Swing candidates are checked against the live Spot bid/ask spread; candidates wider than 0.15% are skipped. If the spread endpoint is unavailable, the candidate is not rejected solely for missing data.
- Fresh BUY candidates pause when BTC's latest four candles show a drop of 2.5% or more; normal red candles do not trigger the pause.
- A higher timeframe must confirm an uptrend (1h/2h use 4h, 4h uses 1d, 1d uses 4h).
- Late entries are skipped above 3 ATR from EMA20 or RSI 78.
- Candle-level taker-buy quote ratio and RVOL are included in scoring diagnostics; squeeze is a range-compression proxy, not a guaranteed breakout.
- Order-flow requests are capped at 18 coins per 30-minute scan window. Spot/Futures trade delta is sampled recent trades only; OI change is measured against the previous stored snapshot. All Futures endpoints are public/read-only; no Futures orders are placed.
