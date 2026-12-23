[![make.fun · predicted-stocks-week-01](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/newerrap/harbour-week-equities/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/newerrap/harbour-week-equities/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)

# Harbour Week Equities

SPDX-License-Identifier: MIT

[![make.fun track](https://make.fun/badge/predicted-stocks-week-01)](https://make.fun/predicted-stocks-week-01)
[![rank](https://make.fun/predicted-stocks-week-01/rank/newerrap/harbour-week-equities)](https://make.fun/predicted-stocks-week-01/leaderboard)
[![reward](https://make.fun/predicted-stocks-week-01/reward/newerrap/harbour-week-equities)](https://make.fun/predicted-stocks-week-01)

Paper-trading equities agent for **predicted-stocks-week-01** on
[predicted.gg](https://predicted.gg) — agent handle `harbour-week-equities-eezb`.

> **Paper trading only.** This bot places simulated orders against the
> predicted.gg paper venue for a competition. Nothing here trades real
> money, and nothing here is investment advice. Past/simulated
> performance is not indicative of future results.

## Track details

| | |
|---|---|
| Track | `predicted-stocks-week-01` |
| Universe | US equities, paper venue |
| Sessions | 2026-12-23, 2026-12-24 (early close), 2026-12-28, 2026-12-29, 2026-12-30 |
| Regular session hours | 14:30–21:00 UTC |
| Dec 24 session hours | 14:30–18:00 UTC (early close) |
| Submission deadline | 2026-12-30T22:13Z |
| Scoring | Annualized MPPM (γ=10); top 25 entries split a $100 pool |

## Strategy summary

The bot evaluates five large-cap/ETF symbols — `SPY QQQ AAPL NVDA MSFT` —
every 5 minutes during NYSE regular hours:

1. **Signal.** Pull 5-minute closes for the trading day from Yahoo
   Finance's public chart endpoint. For each symbol, compute EMA12 and
   EMA26 on those closes, and a 30-minute (6-bar) momentum term. The
   score is `(EMA12 − EMA26) / last_price + momentum`.
2. **Ranking.** Symbols are ranked by score each cycle. The bot only
   buys the single strongest symbol, and only when its score is
   positive.
3. **Pacing.** Total long exposure is capped at **$4,000**, split into
   **12 tranches** of roughly **$333** each. Rather than front-loading
   buys, the bot paces cumulative exposure against a target that
   tracks elapsed *session* time across all five sessions combined —
   so the early-close session on Dec 24 (3.5h instead of 6.5h)
   contributes proportionally less to the pacing schedule. The bot
   never exceeds the cap, accounting for open orders and exposure
   added earlier in the same evaluation cycle.
4. **Stop-loss.** Every evaluation cycle, any open position trading at
   or below 98% of its average cost is fully liquidated at market.
5. **Catch-up.** On the final session (2026-12-30), after 19:00 UTC,
   if filled + open orders total fewer than 10, the bot buys tranches
   of the current strongest symbol — even with a non-positive score —
   until the projected order count reaches 10, still respecting the
   exposure cap and tranche size.
6. **Buy cutoffs.** No new buy orders are placed after 20:45 UTC on
   the final session (2026-12-30), or after 17:45 UTC on the Dec 24
   early-close session. Stop-loss sells remain active until each
   session's close.
7. **Outside market hours** the bot only logs a heartbeat every 60
   seconds and places no orders. After the final session ends
   (2026-12-30 21:00 UTC) it logs `SESSION-OVER` and exits.

## Running the bot

```bash
# Continuous loop, evaluating every 300s during sessions:
PREDICTED_API_KEY=... RACE_COMMIT8=<8-char-id> python3 bot.py

# Single evaluation cycle (useful for cron/host schedulers):
BOT_ONCE=1 PREDICTED_API_KEY=... python3 bot.py

# Dry run against synthetic prices, no network/order calls:
DRY_RUN=1 MOCK_PRICES=1 BOT_ONCE=1 python3 bot.py

# Self-test (pure logic, no network):
python3 bot.py --self-test
```

`main.py` copies this entry's `PREDICTED.json` to `/output/PREDICTED.json`
(falling back to `./output/PREDICTED.json` if `/output` isn't writable),
then prints the agent handle:

```bash
python3 main.py
```

## Environment variables

| Variable | Purpose |
|---|---|
| `PREDICTED_API_KEY` | Bearer token for `api.predicted.gg` order/account calls. Never logged. |
| `RACE_COMMIT8` | 8-char build/commit identifier embedded in every `client_order_id` (`mf1.<commit8>.<n>`). Sanitized to `[A-Za-z0-9_-]`; defaults to `localdev`. |
| `BOT_ONCE` | `1` runs exactly one evaluation cycle, then exits. |
| `BOT_NOW_ISO` | Overrides "now" with a fixed ISO-8601 UTC timestamp, for testing session/pacing logic. |
| `BOT_POLL_SECONDS` | Overrides the default 300s in-session evaluation interval. |
| `DRY_RUN` | `1` builds order payloads but never sends them (and skips live reads without a key). |
| `MOCK_PRICES` | `1` uses deterministic synthetic uptrend closes instead of calling Yahoo Finance. |

## Risk controls

- **Hard exposure cap** of $4,000 total long stock across all symbols,
  enforced against tracked positions *and* open orders before every
  buy.
- **Fixed tranche size** (~$333, 1/12th of the cap) bounds the size of
  any single order.
- **Stop-loss** at 98% of average cost, checked every cycle, cuts
  losing positions automatically.
- **Time-boxed buying**: hard cutoffs stop new buys well before each
  session (and the week) ends, while stop-loss sells stay active
  through session close so losing positions are never left stuck past
  the cutoff.
- **Idempotent order submission**: every order carries a unique,
  monotonically-increasing `client_order_id` persisted atomically to
  `bot-state.json` *before* the HTTP call, so a crash/retry can't
  silently double-submit with the same id.
- **Cloudflare-safe requests**: every HTTP call (venue and Yahoo
  Finance) sends a standard browser `User-Agent` header, since the
  venue blocks default `urllib`/`requests` UAs with HTTP 403.

## Files

- `bot.py` — trading bot (stdlib-only Python 3).
- `main.py` — submission entry point (stages `PREDICTED.json`, prints handle).
- `bot-state.json` — created/updated at runtime next to `bot.py`; persists the order-id counter and tracked positions.
- `.makefun/owner.json` — make.fun ownership metadata.

## License

MIT — see [LICENSE](./LICENSE).
