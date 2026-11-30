"""
Live monitor. Each run checks the newest 5-min candles and sends clean ntfy notifications:
  • Heavy BUYING / SELLING pressure        • Broke yesterday's high / low
  • Full normal day done                   • NY first-hour direction (+ global backdrop)
  • High-impact US news in 15 minutes      • Daily brief at 10:00 Dubai with today's levels
"""

import csv
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests

import engine as E
import news as N

NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
DRY_RUN = os.environ.get("DRY_RUN") == "1"
STATE_FILE, LOG_FILE, STATS_FILE = "state.json", "alerts.csv", "stats.json"
DUBAI = timezone(timedelta(hours=4))
BRIEF_AT = (16, 45)   # daily brief just before the 17:00 trading window
CHECK_WINDOW = timedelta(minutes=int(os.environ.get("CHECK_WINDOW_MIN", "17")))  # look at candles closed this recently
NEWS_WARNING = timedelta(minutes=20)


# ───────── helpers ─────────
def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def notify(title, body, tags="", priority="default"):
    print(f"--- {title}\n{body}\n")
    if DRY_RUN or not NTFY_TOPIC:
        return
    try:
        requests.post(f"https://ntfy.sh/{NTFY_TOPIC}", data=body.encode("utf-8"),
                      headers={"Title": title, "Tags": tags, "Priority": priority},
                      timeout=15).raise_for_status()
    except Exception as e:
        print(f"notify failed: {e}")


def fetch(symbol, period, interval, tries=3):
    import yfinance as yf
    err = None
    for i in range(tries):
        try:
            df = yf.Ticker(symbol).history(period=period, interval=interval, auto_adjust=False)
            if df is not None and not df.empty:
                return df.tz_convert("UTC")
        except Exception as e:
            err = e
        time.sleep(3 * (i + 1))
    raise RuntimeError(f"no data for {symbol}: {err}")


def px(key, x):
    return E.MARKETS[key]["fmt"].format(x)


def amt(key, x):
    """Signed move in the market's unit: +42 pts / −$3.20."""
    sign = "+" if x >= 0 else "−"
    if E.MARKETS[key]["unit"] == "pts":
        return f"{sign}{abs(x):,.0f} pts"
    return f"{sign}${px(key, abs(x))}"


def size(key, x):
    return f"{abs(x):,.0f} pts" if E.MARKETS[key]["unit"] == "pts" else f"${px(key, abs(x))}"


def where_vs_yesterday(key, row):
    if row["Close"] > row["pdh"]:
        return f"Above yesterday's high {px(key, row['pdh'])}"
    if row["Close"] < row["pdl"]:
        return f"Below yesterday's low {px(key, row['pdl'])}"
    return f"Inside yesterday's range {px(key, row['pdl'])}–{px(key, row['pdh'])}"


def history(stats, key, kind):
    s = stats.get(key, {}).get(kind)
    if not s or not s.get("n"):
        return ""
    if kind == "first_hour":
        return (f"\nLast {s['n']} days: first-hour direction held to NY close {s['held']:.0%} · "
                f"hour 2 moved back toward yesterday's close {s['back_to_pdc']:.0%}")
    w, n = s["win30"], s["n"]
    if n < 10:
        return f"\nLast 60 days: only {n} similar alerts — not enough history yet"
    if w <= 0.45:
        return f"\nLast 60 days ({n} alerts): price REVERSED within 30 min {1 - w:.0%} of the time"
    if w >= 0.55:
        return f"\nLast 60 days ({n} alerts): price KEPT GOING for 30 min {w:.0%} of the time"
    return f"\nLast 60 days ({n} alerts): no clear edge — about 50/50 after 30 min"


# ───────── messages ─────────
def msg_pressure(key, row, stats):
    side = row["pressure"]
    extreme = bool(row.get("extreme", False))
    who = "buyers" if side == "BUY" else "sellers"
    share = (1 + row["imb"]) / 2 if side == "BUY" else (1 - row["imb"]) / 2
    title = (f"{E.MARKETS[key]['name']} {'EXTREME' if extreme else 'heavy'} "
             f"{'BUYING' if side == 'BUY' else 'SELLING'}")
    body = (f"Volume {row['rvol']:.1f}x normal for this time · {share:.0%} {who}\n"
            f"{amt(key, row['move'])} in 15 min → {px(key, row['Close'])}\n"
            f"{where_vs_yesterday(key, row)} · {row['range_used']:.0%} of a normal day used"
            + history(stats, key, ("extreme_" if extreme else "pressure_") + side.lower()))
    return title, body, ("green_circle" if side == "BUY" else "red_circle"), "high"


def msg_level(key, row, kind, stats):
    name = E.MARKETS[key]["name"]
    if kind == "pdh":
        title = f"{name} broke yesterday's high"
        body = (f"{px(key, row['Close'])} above {px(key, row['pdh'])}\n"
                f"Next level: R1 {px(key, row['r1'])}")
        tags = "arrow_up"
    else:
        title = f"{name} broke yesterday's low"
        body = (f"{px(key, row['Close'])} below {px(key, row['pdl'])}\n"
                f"Next level: S1 {px(key, row['s1'])}")
        tags = "arrow_down"
    body += f"\n{row['range_used']:.0%} of a normal day ({size(key, row['adr'])}) used"
    return title, body + history(stats, key, "break_" + kind), tags, "default"


def msg_fullday(key, row):
    rng = row["day_high"] - row["day_low"]
    return (f"{E.MARKETS[key]['name']} has done a full normal day",
            f"Today's range {size(key, rng)} = {row['range_used']:.0%} of normal ({size(key, row['adr'])}).\n"
            f"Moves often tire from here — careful chasing.", "hourglass", "default")


def msg_first_hour(key, row, stats, macro_text):
    move = row["Close"] - row["fh_open"]
    direction = "UP" if move > 0 else "DOWN"
    gap = row["Close"] - row["pdc"]
    body = (f"{amt(key, move)} since NY open ({abs(move) / row['adr']:.0%} of a normal day)\n"
            f"First-hour range {px(key, row['fh_low'])}–{px(key, row['fh_high'])}\n"
            f"Yesterday's close {px(key, row['pdc'])}: price is {size(key, gap)} "
            f"{'above' if gap > 0 else 'below'} it"
            + history(stats, key, "first_hour")
            + (f"\n\n{macro_text}" if macro_text else ""))
    return f"{E.MARKETS[key]['name']} first hour: {direction}", body, "compass", "high"


def msg_brief(rows, events, macro_text, now):
    lines = []
    for key, row in rows.items():
        lines.append(f"{E.MARKETS[key]['name']}: yday H {px(key, row['pdh'])} · L {px(key, row['pdl'])} "
                     f"· C {px(key, row['pdc'])}\n"
                     f"   Pivot {px(key, row['pivot'])} · R1 {px(key, row['r1'])} · "
                     f"S1 {px(key, row['s1'])} · normal day {size(key, row['adr'])}")
    today = now.astimezone(DUBAI).date()
    todays = [e for e in events if N.event_time(e).astimezone(DUBAI).date() == today]
    if todays:
        lines.append("\nUS news today (Dubai time):")
        lines += [f"   {N.event_time(e).astimezone(DUBAI):%H:%M}  {e['title']}" for e in todays]
    else:
        lines.append("\nNo high-impact US news today.")
    if macro_text:
        lines.append("\n" + macro_text)
    return "Daily brief", "\n".join(lines), "sunrise", "default"


# ───────── main ─────────
def run(data=None, now=None, macro_data=None, events=None):
    now = now or datetime.now(timezone.utc)
    state = load_json(STATE_FILE, {})
    stats = load_json(STATS_FILE, {})
    alerts, latest = [], {}
    macro_cache = {"text": None}

    def macro_text():
        if macro_cache["text"] is None:
            m = macro_data if macro_data is not None else N.macro(fetch)
            macro_cache["text"] = N.macro_lines(m)
        return macro_cache["text"]

    sent = set(state.get("sent", []))

    def send(key, ts, kind, message, side=""):
        uid = f"{ts.isoformat()}|{key}|{kind}"
        if uid in sent:
            return False
        notify(*message)
        sent.add(uid)
        alerts.append({"time": ts.isoformat(), "market": key, "type": kind, "side": side})
        return True

    for key, mk in E.MARKETS.items():
        ms = state.setdefault(key, {})
        try:
            b = data[key] if data else E.prepare(fetch(mk["symbol"], "1mo", "5m"))
        except Exception as e:
            print(f"{key}: skipped ({e})")
            continue
        closed = b[b.index + E.BAR <= now]
        if closed.empty:
            continue
        latest[key] = closed.iloc[-1]
        # No per-run bookkeeping: check recently closed candles; `sent` stops duplicates
        new = closed[closed.index + E.BAR >= now - CHECK_WINDOW]

        for ts, row in new.iterrows():
            if pd.isna(row["adr"]):
                continue
            window = E.in_trade_window(ts)
            side = row["pressure"]
            # Pressure: any heavy pressure in your window; outside it only EXTREME, London/NY only
            if side and (window or (row["extreme"] and E.in_london_or_ny(ts))):
                prev = ms.get("pressure_" + side)
                if not prev or ts - pd.Timestamp(prev) >= E.PRESSURE_COOLDOWN:
                    if send(key, ts, "pressure", msg_pressure(key, row, stats), side):
                        ms["pressure_" + side] = ts.isoformat()
            if not window:
                continue
            if row["ev_pdh"]:
                send(key, ts, "break_pdh", msg_level(key, row, "pdh", stats), "BUY")
            if row["ev_pdl"]:
                send(key, ts, "break_pdl", msg_level(key, row, "pdl", stats), "SELL")
            if row["ev_fullday"]:
                send(key, ts, "full_day", msg_fullday(key, row))
            if row["ev_firsthour"]:
                send(key, ts, "first_hour", msg_first_hour(key, row, stats, macro_text()),
                     "BUY" if row["Close"] > row["fh_open"] else "SELL")

    # US news calendar (refreshed every 6 hours)
    cal = state.setdefault("calendar", {})
    if events is None:
        fetched = cal.get("fetched")
        if not fetched or now - datetime.fromisoformat(fetched) > timedelta(hours=6):
            try:
                cal["events"], cal["fetched"] = N.calendar(), now.isoformat()
            except Exception as e:
                print(f"calendar: {e}")
        events = cal.get("events", [])
    warned = set(state.get("news_warned", []))
    for e in events:
        t = N.event_time(e)
        td = t.astimezone(DUBAI)
        in_window = (16, 45) <= (td.hour, td.minute) < (E.TRADE_WINDOW_DUBAI[1], 0)
        if in_window and timedelta(0) < t - now <= NEWS_WARNING and e["time"] + e["title"] not in warned:
            mins = int((t - now).total_seconds() // 60)
            extra = " · ".join(x for x in [f"forecast {e['forecast']}" if e["forecast"] else "",
                                               f"previous {e['previous']}" if e["previous"] else ""] if x)
            notify(f"US news in {mins} min: {e['title']}",
                   f"{t.astimezone(DUBAI):%H:%M} Dubai" + (f" · {extra}" if extra else "")
                   + "\nExpect fast moves in NAS100 and Gold.", "newspaper", "high")
            warned.add(e["time"] + e["title"])
    state["news_warned"] = sorted(warned)[-50:]

    # Daily brief
    now_dubai = now.astimezone(DUBAI)
    if (now_dubai.hour, now_dubai.minute) >= BRIEF_AT and state.get("brief_day") != now_dubai.date().isoformat():
        rows = {k: r for k, r in latest.items() if not pd.isna(r["pdh"]) and not pd.isna(r["adr"])}
        if rows:
            notify(*msg_brief(rows, events, macro_text(), now))
            state["brief_day"] = now_dubai.date().isoformat()

    state["sent"] = sorted(sent)[-300:]
    for k in E.MARKETS:
        state.get(k, {}).pop("last_bar", None)
        if k in state and not state[k]:
            del state[k]
    with open(STATE_FILE, "w") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
    if alerts or not os.path.exists(LOG_FILE):
        new_file = not os.path.exists(LOG_FILE)
        with open(LOG_FILE, "a", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=["time", "market", "type", "side"])
            if new_file:
                w.writeheader()
            w.writerows(alerts)


if __name__ == "__main__":
    if "--test" in sys.argv:
        notify("Alerts are working", "Test notification from your GitHub monitor.", "white_check_mark")
    else:
        run()
