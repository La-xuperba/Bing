# GEM EYE Binance Square Edition

## Install into `La-xuperba/Bing`
Upload/replace these paths on the repository's `main` branch:
- `bot.py`
- `requirements.txt`
- `.github/workflows/scan.yml`
- `square/scripts/lib.mjs`
- `square/scripts/post-image.mjs`

Keep the GitHub Actions secret named `BINANCE_SQUARE_OPENAPI_KEY`. Do not paste the key into files or chat.

## Limits
- Maximum 30 attempts per scan.
- Maximum 99 successful posts per UTC day (under Binance's 100/day cap).
- One chart image per post; hard limit 4 images in the publisher.
- Posts are deduplicated by coin + status for the UTC day.
- A post is marked sent only after the official publisher reports success.

## Important signal safety
`BUY_CONFIRMATION_ENABLED` is false by default. The current gate requires Spot order-book and Futures context. If either endpoint is unavailable, no BUY CONFIRMATION is issued. Do not turn it on until live tests verify the endpoints and the confirmation logic. WATCHLIST and PRE-PUMP are informational, not buy recommendations.

## Current scan coverage
The bot ranks liquid USDT Spot pairs and analyzes up to the first 220 by 24h quote volume each run across 1h/2h/4h/1d. It excludes leveraged symbols and B-stock tokens. This is not a full scan of every listed USDT pair yet.
