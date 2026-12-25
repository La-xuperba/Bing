#!/usr/bin/env python3
"""Publish qualified GEM EYE posters using Binance's official square-post skill."""
import json, os, re, subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "data" / "square_publish_state.json"
SKILL_DIR = Path(os.environ.get("BINANCE_SQUARE_SKILL_DIR", ROOT / ".binance-skills-hub" / "skills" / "binance" / "square-post"))
MAX_PER_DAY = int(os.environ.get("SQUARE_MAX_PER_DAY", "15"))
MIN_SCORE = float(os.environ.get("SQUARE_POST_MIN_SCORE", "4.5"))
MAX_PER_SCAN = int(os.environ.get("SQUARE_MAX_PER_SCAN", "3"))
_SCAN_POSTS = 0

def _load():
    try:
        x = json.loads(STATE.read_text(encoding="utf-8"))
        return x if isinstance(x, dict) else {}
    except Exception:
        return {}

def _save(x):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(x, indent=2), encoding="utf-8")
    tmp.replace(STATE)

def _category(r):
    score = float(r.get("score") or 0)
    confirmed = (bool(r.get("broke_hi")) and float(r.get("vol_ratio_1h") or 0) >= 2.0
                 and float(r.get("chg_1h") or 0) > 0 and score >= max(MIN_SCORE, 4.8))
    if confirmed:
        return "CONFIRMED"
    if score >= MIN_SCORE and float(r.get("chg24h") or 0) < 15.0:
        return "PRE-PUMP"
    return None

def _caption(r, category):
    sym = re.sub(r"[^A-Z0-9]", "", str(r.get("sym", "")).upper())[:15]
    if not sym:
        raise ValueError("Missing/invalid symbol")
    score, maximum = float(r.get("score") or 0), float(r.get("max_score") or 6)
    chg24, chg1h = float(r.get("chg24h") or 0), float(r.get("chg_1h") or 0)
    vr = float(r.get("vol_ratio_1h") or 0)
    flags = [str(v) for v in (r.get("flags") or [])[:3]]
    lines = [
        f"{category}: ${sym} is showing an early market-activity setup.",
        f"Closed 1h volume: {vr:.2f}x its 168-hour average. Closed 1h change: {chg1h:+.2f}%; 24h change: {chg24:+.2f}%.",
        f"Signal score: {score:.2f}/{maximum:.0f}.",
    ]
    if flags:
        lines.append("Checks/notes: " + "; ".join(flags) + ".")
    lines += ["What are you watching on this market?", "#Crypto #MarketAnalysis", f"${sym}",
              "Not financial advice. Early signals can fail; verify independently."]
    return "\n\n".join(lines)

def publish_image_post(result, svg_path):
    global _SCAN_POSTS
    if _SCAN_POSTS >= MAX_PER_SCAN:
        return False, f"Skipped: per-scan cap ({MAX_PER_SCAN}) reached"
    key = os.environ.get("BINANCE_SQUARE_OPENAPI_KEY", "").strip()
    if not key:
        return False, "BINANCE_SQUARE_OPENAPI_KEY is not configured"
    category = _category(result)
    if not category:
        return False, "Skipped: signal did not meet PRE-PUMP/CONFIRMED rules"
    now = datetime.now(timezone.utc)
    day = now.strftime("%Y-%m-%d")
    state = _load()
    if state.get("date") != day:
        state = {"date": day, "count": 0, "posted": []}
    sym = str(result.get("sym", "")).upper()
    dedup = f"{sym}|{category}|{result.get('closed_1h_ts', '')}"
    if dedup in state.get("posted", []):
        return False, "Skipped: this symbol/category/closed candle was already posted"
    if int(state.get("count", 0)) >= MAX_PER_DAY:
        return False, f"Skipped: daily post cap {MAX_PER_DAY} reached"

    script = SKILL_DIR / "scripts" / "post-image.mjs"
    if not script.is_file():
        return False, f"Official Binance post-image script missing: {script}"
    svg = Path(svg_path).resolve()
    png = svg.with_suffix(".square.png")
    try:
        cv = subprocess.run(["rsvg-convert", "-o", str(png), str(svg)],
                            capture_output=True, text=True, timeout=30)
        if cv.returncode or not png.is_file():
            return False, "SVG-to-PNG conversion failed: " + (cv.stderr[-1200:] or "unknown error")
        env = os.environ.copy()
        env["BINANCE_SQUARE_OPENAPI_KEY"] = key
        proc = subprocess.run(
            ["node", str(script), "--text", _caption(result, category), "--images", str(png)],
            cwd=str(SKILL_DIR), env=env, capture_output=True, text=True, timeout=150
        )
        output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        if proc.returncode != 0:
            return False, f"Square publish failed (exit {proc.returncode}): {output[-2200:]}"
        if "Success!" not in output and "ID:" not in output:
            return False, "No recognizable success response: " + output[-1800:]
        state.setdefault("posted", []).append(dedup)
        _SCAN_POSTS += 1
        state["count"] = int(state.get("count", 0)) + 1
        state["last_post_utc"] = now.isoformat()
        _save(state)
        return True, output[-1800:] or "Official publisher reported success"
    except subprocess.TimeoutExpired:
        return False, "Square publishing timed out after 150 seconds"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"
    finally:
        try:
            if png.exists():
                png.unlink()
        except Exception:
            pass
