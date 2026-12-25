# GEM EYE — Binance Square setup

This bundle adds an integration hook to your existing scanner. It does not replace
or rewrite the scanning/scoring logic.

## Files
- `square_publish.py`: signal filtering, daily cap, duplicate protection, official publisher invocation.
- `patch_bot.py`: safely adds the integration hook to your current `bot.py`.
- `.github/workflows/gem-eye.yml`: one scan per scheduled workflow run.
- `requirements.txt`: no third-party Python packages required.

## Setup
1. Copy `square_publish.py`, `patch_bot.py`, `requirements.txt` to the repository root.
2. Replace `.github/workflows/gem-eye.yml` with the supplied workflow.
3. Run `python patch_bot.py` from repository root (after placing your current `bot.py` there).
4. Commit and push the modified `bot.py` and new files.
5. GitHub repository → Settings → Secrets and variables → Actions:
   - `BINANCE_SQUARE_OPENAPI_KEY` = your Square posting key
   - `TELEGRAM_TOKEN` = Telegram bot token (optional)
   - `TELEGRAM_CHAT_ID` = Telegram chat ID (optional)

Never put secret values in code or send them in chat.

## Publishing criteria
- CONFIRMED: score >= 4.8, closed 1h candle breaks the previous 12h box high,
  closed 1h volume ratio >= 2.0x and closed 1h candle is green.
- PRE-PUMP: score >= 4.5 and 24h change below +15%.
- Up to 3 posts per scan and 15 per UTC day.
- Deduplication uses symbol + category + closed 1h candle timestamp.
- No trading, wallet connection, or buy/sell execution.

The existing scanner's `SCORE_THRESHOLD = 4.0` remains unchanged. The separate
Square publisher applies the stricter 4.5/4.8 posting thresholds. Existing
scanner uses `TELEGRAM_BOT_TOKEN`; workflow maps your `TELEGRAM_TOKEN` secret
to that exact environment variable.

## Validation
The workflow clones Binance's official skill repository and invokes its
`scripts/post-image.mjs`. SVG posters are rasterized to PNG via `rsvg-convert`
before upload. The first Actions run is required to verify the API key and
actual publishing response. A qualifying signal is not guaranteed on every scan.

Official references:
- https://www.binance.com/en/skills/detail/binance/square-post
- https://github.com/binance/binance-skills-hub/tree/main/skills/binance/square-post
- https://www.binance.com/square/creator-center/home
