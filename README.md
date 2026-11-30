# Trading alerts — NAS100 · Gold · Brent

Phone notifications via ntfy (topic **`niv-nas100-dff2840e`**). Free.

## Notifications
| Alert | What it means |
|---|---|
| **NAS100 heavy BUYING / SELLING** | Last 15 min traded ≥2.5x the normal volume *for that time of day*, and ≥75% of it was one side |
| **Gold broke yesterday's high / low** | First break of the previous day's high or low today, with the next pivot level |
| **… has done a full normal day** | Today's range has reached the 14-day average daily range |
| **… first hour: UP / DOWN** | 10:30 New York: the direction the NY open picked, distance from yesterday's close, VIX / dollar / yields |
| **US news in 15 min: CPI …** | High-impact US data coming (Forex Factory calendar) |
| **Daily brief** (10:00 Dubai) | Yesterday's high/low/close, pivot, R1/S1, normal day range, today's US news |

Each alert includes how that alert type performed over the last 60 days (from `stats.json`).

## Files
- `engine.py` — all the rules and settings
- `news.py` — news calendar, VIX, dollar, yields
- `monitor.py` — live alerts · `research.py` → `RESEARCH.md` + `stats.json` (refreshed every Sunday)
- `alerts.csv` — log of every alert sent

## Making it run (cron-job.org, light schedule)
The monitor only runs when cron-job.org starts it — about 560 short runs a week, and it only saves to this repo when it sends an alert.
1. **GitHub token:** Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate.
   Repository access: *Only select repositories* → `nas100-alerts`. Permissions → Actions: **Read and write**. Copy the token.
2. **cron-job.org** (free): create **two** cronjobs with the same settings, only the schedule differs. Time zone: **Asia/Dubai**.
   - URL: `https://api.github.com/repos/NiveditaRBhat/nas100-alerts/actions/workflows/monitor.yml/dispatches`
   - Advanced → Request method **POST**
   - Headers: `Authorization: Bearer YOUR_TOKEN` · `Accept: application/vnd.github+json`
   - Request body: `{"ref":"main"}`
   - **Job 1 – NY session:** every 5 minutes · hours 17–23 · Monday–Friday
   - **Job 2 – Daytime:** every 15 minutes · hours 10–16 · Monday–Friday

Data: Yahoo Finance futures (NQ, GC, BZ) — a few minutes delayed. Futures prices differ slightly from CFD prices.
