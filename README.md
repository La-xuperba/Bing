# GEM EYE — GitHub Actions

## Install
1. Create a new GitHub repository (e.g. `gem-eye`).
2. Upload every file from this ZIP, preserving folders, to branch `main`.
3. Repository → Settings → Secrets and variables → Actions → New repository secret:
   - `TELEGRAM_TOKEN`
   - `TELEGRAM_CHAT_ID`
4. Settings → Pages → Deploy from branch → `main` → `/docs`.
5. Actions → GEM EYE Auto Scanner → Run workflow.

Scans every 30 minutes. It discovers eligible USDT Spot pairs without a 120-symbol cap, keeps a 14-day watchlist, evaluates 1h/2h/4h/1d, sends PRE-PUMP and BUY CONFIRMATION alerts, and up to 3 momentum FLASH watch alerts per run.

**Important:** Futures data is read-only; no orders are placed. Standard Binance klines are not true aggressor-side order-flow data, so this starter uses candle structure plus public futures funding/open-interest context. FLASH is momentum discovery, not a buy recommendation. Binance Square image publishing is not included in this clean GitHub starter and needs official API credentials and signing/upload integration.
