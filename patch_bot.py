#!/usr/bin/env python3
"""Strict one-time patcher for the supplied existing bot.py."""
from pathlib import Path

p = Path("bot.py")
if not p.exists():
    raise SystemExit("ERROR: bot.py not found. Run this in repository root.")
src = p.read_text(encoding="utf-8")

imp = "from square_publish import publish_image_post"
if imp not in src:
    anchor = "from datetime import datetime, timezone"
    if anchor not in src:
        raise SystemExit("ERROR: import anchor not found; no changes made.")
    src = src.replace(anchor, anchor + "\n" + imp, 1)

anchor = 'poster = make_poster(r, closes=r.get("chart_closes"), output_dir=DATA_DIR / "posters")'
if "publish_image_post(r, poster)" not in src:
    if anchor not in src:
        raise SystemExit("ERROR: poster-generation anchor not found; no changes made.")
    addition = anchor + '''
                # Publish qualified signal poster through Binance's official Square skill.
                square_ok, square_msg = publish_image_post(r, poster)
                print(f"[Binance Square] {'SUCCESS' if square_ok else 'INFO'}: {r.get('sym')}: {square_msg}", flush=True)'''
    src = src.replace(anchor, addition, 1)

p.write_text(src, encoding="utf-8")
print("Patched bot.py successfully.")
