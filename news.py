"""Global backdrop: high-impact US news calendar + VIX / dollar / yields."""

from datetime import datetime

import requests

CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
MACRO = {"VIX": "^VIX", "Dollar": "DX-Y.NYB", "US10Y": "^TNX"}


def calendar():
    """This week's high-impact USD events (plus oil inventories). Times are timezone-aware."""
    r = requests.get(CALENDAR_URL, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    out = []
    for e in r.json():
        title = e.get("title", "")
        if e.get("country") == "USD" and (e.get("impact") == "High" or "Crude Oil" in title):
            out.append({"time": e["date"], "title": title,
                        "forecast": e.get("forecast", ""), "previous": e.get("previous", "")})
    return out


def macro(fetch):
    """Today's change in VIX, the dollar index and the US 10-year yield."""
    m = {}
    for name, sym in MACRO.items():
        try:
            df = fetch(sym, "5d", "1d")
            last, prev = float(df["Close"].iloc[-1]), float(df["Close"].iloc[-2])
            m[name] = {"last": last, "chg": (last / prev - 1) * 100, "bp": (last - prev) * 100}
        except Exception as e:
            print(f"macro {name}: {e}")
    return m


def macro_lines(m):
    if not m:
        return ""
    parts = []
    if "VIX" in m:
        parts.append(f"VIX {m['VIX']['last']:.1f} ({m['VIX']['chg']:+.0f}%)")
    if "Dollar" in m:
        parts.append(f"Dollar {m['Dollar']['chg']:+.2f}%")
    if "US10Y" in m:
        parts.append(f"10Y yield {m['US10Y']['bp']:+.0f}bp")
    reads = []
    vix = m.get("VIX", {}).get("chg", 0)
    if vix >= 5:
        reads.append("fear rising (risk-off: pressure on NAS100)")
    elif vix <= -5:
        reads.append("fear falling (risk-on: supports NAS100)")
    usd, yld = m.get("Dollar", {}).get("chg", 0), m.get("US10Y", {}).get("bp", 0)
    if usd < -0.15 and yld < -2:
        reads.append("weaker dollar + lower yields: supports Gold")
    elif usd > 0.15 and yld > 2:
        reads.append("stronger dollar + higher yields: headwind for Gold")
    line = " · ".join(parts)
    text = "; ".join(reads)
    return line + ("\n" + text[0].upper() + text[1:] if reads else "")


def event_time(e):
    return datetime.fromisoformat(e["time"])
