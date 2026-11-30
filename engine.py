"""
The alert engine — every rule lives here, shared by the live monitor and the research.

1. VOLUME PRESSURE (quant method)
   • Relative volume by time of day: volume is always high at the open and low at lunch, so each
     5-min candle is compared with the SAME time of day over the last 20 sessions (not a flat average).
   • Bulk Volume Classification (Easley, López de Prado & O'Hara, 2012): each candle's volume is split
     into buyers vs sellers using how far price moved relative to normal volatility.
   → Alert when the last 15 min traded >= 2.5x normal volume AND one side dominates.

2. PREVIOUS-DAY LEVELS
   Yesterday's high (PDH), low (PDL), close (PDC), floor-trader pivot (P, R1, S1) and the average
   daily range (ADR, 14 days). Alerts when price breaks PDH/PDL and when today has done a full normal day.

3. DIRECTION
   • NY first hour (9:30–10:30 New York): which way the market picked, and how far.
   • Global backdrop: VIX (fear), US dollar index, US 10-year yield, and today's high-impact US news.
"""

import math

import numpy as np
import pandas as pd

MARKETS = {
    "NAS100": {"symbol": "NQ=F", "name": "NAS100", "fmt": "{:,.0f}", "unit": "pts"},
    "GOLD": {"symbol": "GC=F", "name": "Gold", "fmt": "{:,.1f}", "unit": "$"},
    "OIL": {"symbol": "BZ=F", "name": "Brent", "fmt": "{:,.2f}", "unit": "$"},
}
BAR = pd.Timedelta(minutes=5)

# ───────── Settings ─────────
RVOL_DAYS = 20          # sessions used for "normal volume at this time of day"
PRESSURE_BARS = 3       # measure pressure over the last 15 minutes
RVOL_MIN = 2.5          # volume >= 2.5x normal for this time of day
IMB_MIN = 0.50          # imbalance >= 0.5  ->  at least 75% buyers (or sellers)
SIGMA_BARS = 100        # candles used to measure normal 5-min volatility
EXTREME_RVOL = 4.0      # "extreme": volume >= 4x normal for this time of day
EXTREME_IMB = 0.70      # ... and >= 85% buyers (or sellers)
PRESSURE_COOLDOWN = pd.Timedelta(minutes=30)
ADR_LEN = 14
TRADE_WINDOW_DUBAI = (17, 20)   # all alerts 17:00-20:00 Dubai; outside it only EXTREME pressure in London/NY

_erf = np.vectorize(math.erf)


def session_key(index):
    """Futures trading day: 18:00 New York to 17:00 next day, labelled by its closing date."""
    ny = index.tz_convert("America/New_York")
    return pd.to_datetime((ny + pd.Timedelta(hours=6)).date)


def in_trade_window(ts):
    start, end = TRADE_WINDOW_DUBAI
    return start <= ts.tz_convert("Asia/Dubai").hour < end


def in_london_or_ny(ts):
    """London 08:00-16:30 London time, New York 09:30-16:00 New York time (summer time handled)."""
    lon, ny = ts.tz_convert("Europe/London"), ts.tz_convert("America/New_York")
    t_lon, t_ny = lon.hour * 60 + lon.minute, ny.hour * 60 + ny.minute
    return 480 <= t_lon < 990 or 570 <= t_ny < 960


def _first_in_session(mask, session):
    mask = mask.fillna(False).astype(bool)
    return mask & (mask.astype(int).groupby(session).cumsum() == 1)


def prepare(bars):
    """5-min OHLCV (UTC index) -> same bars with levels, pressure and event columns."""
    b = bars[["Open", "High", "Low", "Close", "Volume"]].copy()
    b = b[(b["Close"] > 0) & (b["Open"] > 0)]
    b["Volume"] = b["Volume"].fillna(0).astype(float)
    # Free data has occasional bad ticks: cap candle wicks at 4x the recent typical candle size
    body_hi, body_lo = b[["Open", "Close"]].max(axis=1), b[["Open", "Close"]].min(axis=1)
    cap = 4 * (b["High"] - b["Low"]).rolling(50, min_periods=10).median().bfill()
    b["High"] = np.minimum(b["High"], body_hi + cap)
    b["Low"] = np.maximum(b["Low"], body_lo - cap)
    b["session"] = session_key(b.index)
    b["et"] = b.index.tz_convert("America/New_York").strftime("%H:%M")
    c, s = b["Close"], b["session"]
    g = b.groupby("session")

    # ── 2. Previous-day levels ──
    daily = pd.DataFrame({"high": g["High"].max(), "low": g["Low"].min(), "close": g["Close"].last()})
    prev = daily.shift(1)
    adr = (daily["high"] - daily["low"]).rolling(ADR_LEN, min_periods=5).mean().shift(1)
    b["pdh"], b["pdl"], b["pdc"] = s.map(prev["high"]), s.map(prev["low"]), s.map(prev["close"])
    b["adr"] = s.map(adr)
    b["pivot"] = (b["pdh"] + b["pdl"] + b["pdc"]) / 3
    b["r1"] = 2 * b["pivot"] - b["pdl"]
    b["s1"] = 2 * b["pivot"] - b["pdh"]
    b["day_high"], b["day_low"] = g["High"].cummax(), g["Low"].cummin()
    b["range_used"] = (b["day_high"] - b["day_low"]) / b["adr"]

    # ── 1. Volume pressure ──
    expected = b.groupby("et")["Volume"].transform(
        lambda v: v.shift(1).rolling(RVOL_DAYS, min_periods=5).mean())
    vsum = b["Volume"].rolling(PRESSURE_BARS).sum()
    b["rvol"] = vsum / expected.rolling(PRESSURE_BARS).sum().replace(0, np.nan)
    dp = c.diff()
    sigma = dp.rolling(SIGMA_BARS, min_periods=20).std()
    z = (dp / sigma).clip(-6, 6).fillna(0).values
    buy_vol = b["Volume"] * 0.5 * (1 + _erf(z / math.sqrt(2)))
    b["imb"] = (2 * buy_vol.rolling(PRESSURE_BARS).sum() - vsum) / vsum.replace(0, np.nan)
    b["move"] = c - c.shift(PRESSURE_BARS)
    hot = (b["rvol"] >= RVOL_MIN) & (b["imb"].abs() >= IMB_MIN)
    b["pressure"] = np.where(hot & (b["imb"] > 0) & (b["move"] > 0), "BUY",
                             np.where(hot & (b["imb"] < 0) & (b["move"] < 0), "SELL", ""))
    b["extreme"] = (b["pressure"] != "") & (b["rvol"] >= EXTREME_RVOL) & (b["imb"].abs() >= EXTREME_IMB)

    # ── Level events (first time each session) ──
    b["ev_pdh"] = _first_in_session(c > b["pdh"], s)
    b["ev_pdl"] = _first_in_session(c < b["pdl"], s)
    b["ev_fullday"] = _first_in_session(b["range_used"] >= 1.0, s)

    # ── 3. NY first hour ──
    fh = (b["et"] >= "09:30") & (b["et"] < "10:30")
    b["fh_open"] = b["Open"].where(b["et"] == "09:30").groupby(s).transform("first")
    b["fh_high"] = b["High"].where(fh).groupby(s).transform("max")
    b["fh_low"] = b["Low"].where(fh).groupby(s).transform("min")
    b["ev_firsthour"] = (b["et"] == "10:25") & b["fh_open"].notna()
    return b


def pressure_events(b):
    """Pressure signals after the 30-min cooldown per direction (same logic live and in research)."""
    out, last = [], {}
    for ts, side in b.loc[b["pressure"] != "", "pressure"].items():
        if side in last and ts - last[side] < PRESSURE_COOLDOWN:
            continue
        last[side] = ts
        out.append(ts)
    return pd.Index(out)
