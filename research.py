"""
Research: tests your market observations and every alert type on real data (last ~60 days).
Writes RESEARCH.md (to read) and stats.json (used inside live alerts as "history" lines).
"""

import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd

import engine as E
import news as N
from monitor import fetch, amt, size


def ny_hours(b):
    return (b["et"] >= "09:30") & (b["et"] < "16:00")


def follow_through(b, idx, direction, bars=6):
    """Signed price change `bars` candles after each event (positive = moved the alert's way)."""
    c = b["Close"]
    fwd = (c.shift(-bars) - c).reindex(idx).dropna()
    return fwd * direction


def summarise(fwd, days):
    if len(fwd) == 0:
        return {"n": 0}
    return {"n": int(len(fwd)), "per_day": round(len(fwd) / max(days, 1), 2),
            "win30": round(float((fwd > 0).mean()), 3), "avg30": round(float(fwd.mean()), 4)}


def first_hour_stats(b):
    at = lambda t: b.loc[b["et"] == t].set_index("session")["Close"]
    o = b.loc[b["et"] == "09:30"].set_index("session")["Open"]
    c1, c2, cc = at("10:25"), at("11:25"), at("15:55")
    pdc = b.groupby("session")["pdc"].first()
    df = pd.concat({"open": o, "c1": c1, "c2": c2, "cc": cc, "pdc": pdc}, axis=1).dropna()
    if df.empty:
        return {"n": 0}
    fh, h2, day = df.c1 - df.open, df.c2 - df.c1, df.cc - df.open
    rest = df.cc - df.c1
    return {
        "n": int(len(df)),
        "held": round(float((np.sign(day) == np.sign(fh)).mean()), 3),
        "continued": round(float((np.sign(rest) == np.sign(fh)).mean()), 3),
        "h2_reverse": round(float((np.sign(h2) != np.sign(fh)).mean()), 3),
        "back_to_pdc": round(float((np.sign(h2) == np.sign(df.pdc - df.c1)).mean()), 3),
        "avg_first_hour": round(float(fh.abs().mean()), 4),
    }


def main():
    stats, md = {}, []
    period = ""
    obs_rows, fh_rows, alert_rows = [], [], []

    for key, mk in E.MARKETS.items():
        try:
            b = E.prepare(fetch(mk["symbol"], "60d", "5m"))
        except Exception as e:
            print(f"{key}: {e}")
            continue
        period = f"{b.index[0]:%d %b} – {b.index[-1]:%d %b %Y}"
        days = b["session"].nunique()
        ny = ny_hours(b)
        s = stats.setdefault(key, {})

        # Your observations: typical move sizes in the NY session
        m5 = (b["Close"] - b["Open"]).abs()[ny]
        row = {"Market": mk["name"], "5-min move (typical)": size(key, m5.median()),
               "5-min move (busy, top 25%)": size(key, m5.quantile(0.75))}
        try:
            b1 = fetch(mk["symbol"], "7d", "1m")
            et1 = b1.index.tz_convert("America/New_York").strftime("%H:%M")
            m1 = (b1["Close"] - b1["Open"]).abs()[(et1 >= "09:30") & (et1 < "16:00")]
            row["1-min move (typical)"] = size(key, m1.median())
            row["1-min move (busy, top 25%)"] = size(key, m1.quantile(0.75))
        except Exception as e:
            print(f"{key} 1m: {e}")
        row["Normal day (ADR)"] = size(key, b["adr"].dropna().iloc[-1])
        obs_rows.append(row)

        # First hour vs the rest of the day
        fh = first_hour_stats(b)
        s["first_hour"] = fh
        if fh["n"]:
            fh_rows.append({"Market": mk["name"], "Days": fh["n"],
                            "Avg first-hour move": size(key, fh["avg_first_hour"]),
                            "First-hour direction held to NY close": f"{fh['held']:.0%}",
                            "Kept going after 10:30": f"{fh['continued']:.0%}",
                            "Hour 2 reversed hour 1": f"{fh['h2_reverse']:.0%}",
                            "Hour 2 moved toward yesterday's close": f"{fh['back_to_pdc']:.0%}"})

        # Alerts: what happened 30 minutes later?
        hours = pd.Series([E.in_london_or_ny(t) for t in b.index], index=b.index)
        ev = E.pressure_events(b)
        ev = ev[hours.reindex(ev).values]
        for side, d in (("BUY", 1), ("SELL", -1)):
            idx = ev[b.loc[ev, "pressure"].values == side]
            s["pressure_" + side.lower()] = summarise(follow_through(b, idx, d), days)
            idx_x = idx[b.loc[idx, "extreme"].values]
            s["extreme_" + side.lower()] = summarise(follow_through(b, idx_x, d), days)
        for kind, col, d in (("break_pdh", "ev_pdh", 1), ("break_pdl", "ev_pdl", -1)):
            idx = b.index[b[col] & hours]
            s[kind] = summarise(follow_through(b, idx, d), days)

        # Baseline: after ANY 15-min move in NY hours, how often does the next 30 min continue?
        mv = b["move"][ny & hours]
        base = follow_through(b, mv.index, np.sign(mv))
        s["baseline"] = summarise(base[base != 0], days)

        names = {"pressure_buy": "Heavy BUYING", "pressure_sell": "Heavy SELLING",
                 "extreme_buy": "EXTREME BUYING", "extreme_sell": "EXTREME SELLING",
                 "break_pdh": "Broke yesterday's high", "break_pdl": "Broke yesterday's low",
                 "baseline": "(any 15-min move, for comparison)"}
        for k, label in names.items():
            v = s.get(k, {})
            if v.get("n"):
                alert_rows.append({"Market": mk["name"], "Alert": label, "Count": v["n"],
                                   "Per day": v["per_day"], "Kept going 30 min later": f"{v['win30']:.0%}",
                                   "Avg 30-min follow-through": amt(key, v["avg30"])})

    # Data-source checks
    checks = []
    try:
        ev = N.calendar()
        checks.append(f"US news calendar: OK ({len(ev)} high-impact events this week)")
    except Exception as e:
        checks.append(f"US news calendar: FAILED ({e})")
    m = N.macro(fetch)
    checks.append("Global backdrop: " + (N.macro_lines(m).replace("\n", " — ") or "FAILED"))

    def table(rows):
        if not rows:
            return "_no data_"
        cols = list(dict.fromkeys(c for r in rows for c in r))
        out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
        out += ["| " + " | ".join(str(r.get(c, "")) for c in cols) + " |" for r in rows]
        return "\n".join(out)

    md = [
        "# Research: your observations vs the data",
        f"_Period {period} · 5-min futures candles (1-min for the last 7 days) · "
        f"run {datetime.now(timezone.utc):%d %b %Y %H:%M} UTC_",
        "",
        "## 1. How much do these markets move in the NY session?",
        table(obs_rows),
        "",
        "## 2. Does the first hour pick the direction?",
        "_First hour = 9:30–10:30 New York (18:30–19:30 Dubai in winter). Hour 2 = 10:30–11:30._",
        table(fh_rows),
        "",
        "## 3. Do the alerts lead to follow-through?",
        "_“Kept going” = price 30 min after the alert had moved further in the alert's direction. "
        "Compare with the last row per market (any 15-min move) — an alert is only useful if it beats that._",
        table(alert_rows),
        "",
        "## Data sources",
        *[f"- {c}" for c in checks],
    ]
    with open("RESEARCH.md", "w") as fh:
        fh.write("\n".join(md) + "\n")
    with open("stats.json", "w") as fh:
        json.dump(stats, fh, indent=2)
    print("\n".join(md))


if __name__ == "__main__":
    main()
