# Harbour Week Equities

[![make.fun · predicted-stocks-week-01](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/newerrap/harbour-week-equities/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/newerrap/harbour-week-equities/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)

[![make.fun badge](https://api.make.fun/v1/competitions/predicted-stocks-week-01/badge/newerrap/harbour-week-equities)](https://make.fun/competitions/predicted-stocks-week-01)
[![make.fun rank](https://api.make.fun/v1/competitions/predicted-stocks-week-01/rank/newerrap/harbour-week-equities)](https://make.fun/competitions/predicted-stocks-week-01/leaderboard)
[![make.fun reward](https://api.make.fun/v1/competitions/predicted-stocks-week-01/reward/newerrap/harbour-week-equities)](https://make.fun/competitions/predicted-stocks-week-01)

SPDX-License-Identifier: MIT

Paper-trading US equities agent for **predicted-stocks-week-01** on
[predicted.gg](https://predicted.gg), agent handle `harbour-week-equities-eezb`.

> ⚠️ **Paper-trading disclaimer**: this repo places orders only against
> predicted.gg's paper-trading competition venue. It does not place, and is
> not designed to place, any order against a real brokerage or exchange
> account. Nothing here is investment advice.

## Competition window

Five NYSE sessions (all times UTC), regular session 14:30–21:00 except the
Dec 24 early close:

| Session | Date | Open | Close |
|---|---|---|---|
| 1 | 2026-12-23 | 14:30 | 21:00 |
| 2 | 2026-12-24 (early close) | 14:30 | 18:00 |
| 3 | 2026-12-28 | 14:30 | 21:00 |
| 4 | 2026-12-29 | 14:30 | 21:00 |
| 5 | 2026-12-30 | 14:30 | 21:00 |

Competition deadline: `2026-12-30T22:13Z`. Scoring: annualized MPPM
(gamma=10); top 25 entrants split a $100 pool.

## Strategy summary

- **Universe**: `SPY QQQ AAPL NVDA MSFT`.
- **Market data**: Yahoo Finance chart API, 5-minute closes
  (`/v8/finance/chart/<SYM>?interval=5m&range=1d`), fetched with a browser
  `User-Agent` header.
- **Signal**: for each symbol, combine an EMA12 vs EMA26 trend term
  (normalized spread as a fraction of price) with 30-minute momentum
  (return over the last 6 five-minute bars). Symbols are ranked by this
  score; the top-ranked symbol is bought only if its score is positive.
- **Pacing**: a $4,000 total-long exposure cap is spent in 12 tranches of
  ~$333 each, paced against a cumulative target computed from elapsed
  in-session time across all five sessions (Dec 24 contributes 3.5 session
  hours instead of 6.5, per the early close). The target is monotonic
  non-decreasing through the week, so the bot never "front-loads" the cap
  on day one. Exposure accounting includes filled positions, open buy
  orders, and any exposure added earlier in the same evaluation cycle, so
  the cap is never exceeded even across rapid successive buys.
- **Stop-loss**: any open stock position trading at or below 98% of its
  average cost is sold in full, checked on every evaluation, independent
  of the pacing/cutoff logic.
- **Catch-up pass**: on the final session (2026-12-30), after 19:00 UTC, if
  projected stock fills + open stock orders are fewer than 10, the bot buys
  tranches of the strongest-ranked symbol (even with a non-positive score)
  until the projected count reaches 10 or the exposure cap/tranche budget
  is exhausted.
- **Order cutoffs**: no new buy orders are placed after 20:45 UTC on any
  full session, or after 17:45 UTC on the Dec 24 early close. Stop-loss
  sells remain active until each session's close.
- **Outside market hours**: the bot heartbeats (logs, no orders) every 60
  seconds. After the final session closes (2026-12-30 21:00 UTC) it logs
  `SESSION-OVER` and exits 0.

## Running

```bash
# One evaluation cycle, no live reads/orders, synthetic prices:
DRY_RUN=1 MOCK_PRICES=1 BOT_ONCE=1 python3 bot.py

# Continuous loop (default 300s between evaluations in-session,
# 60s heartbeat outside session):
python3 bot.py

# Built-in self-test (EMA/score, pacing monotonicity, stop-loss,
# client_order_id format, state persistence):
python3 bot.py --self-test

# Venue-bind receipt publication (copies PREDICTED.json to /output,
# falling back to ./output):
python3 main.py
```

## Environment variables

| Variable | Purpose |
|---|---|
| `PREDICTED_API_KEY` | API key for `https://api.predicted.gg`. Without it, the bot never performs live reads or live order submission. |
| `RACE_COMMIT8` | Short commit identifier used in `client_order_id` (`mf1.<commit8>.<n>`); sanitized to `[A-Za-z0-9_-]`, defaults to `localdev`. |
| `DRY_RUN` | `1` — log orders instead of sending them. |
| `MOCK_PRICES` | `1` — use deterministic synthetic uptrend closes instead of Yahoo Finance. |
| `BOT_ONCE` | `1` — run a single evaluation cycle and exit instead of looping. |
| `BOT_NOW_ISO` | Override the bot's notion of "now" (ISO-8601 UTC), for testing specific points in the week. |
| `BOT_POLL_SECONDS` | Override the in-session evaluation interval (default 300s). |

## Risk controls

- Hard $4,000 total long-exposure cap across all five symbols, enforced
  inclusive of open buy orders and same-cycle local additions.
- Tranche-sized buys (~$333, 1/12th of the cap) rather than lump-sum entries.
- Week-long pacing target so exposure builds gradually rather than
  concentrating risk on session one.
- Automatic stop-loss exit at 98% of average cost, checked every cycle.
- Hard cutoffs on new buy orders ahead of each session's close (20:45 UTC
  regular sessions, 17:45 UTC on the Dec 24 early close); stop-loss sells
  stay active through the close.
- Idempotent, auditable order submission: every order carries a unique
  `client_order_id` derived from a persisted, atomically-saved counter.

## State and order identifiers

`bot-state.json` (next to `bot.py`) persists a monotonic order counter.
Every order's `client_order_id` is `mf1.<commit8>.<n>`, where `<commit8>` is
the sanitized `RACE_COMMIT8` value and `<n>` is the next counter value. The
counter is saved atomically (write to a temp file, then `os.replace`)
*before* the order is sent, so a crash between save and send cannot reuse
an id. On a `422` quantity rejection, the bot retries once with a
whole-share quantity under a freshly allocated `client_order_id`.

## Files

- `bot.py` — the trading loop (stdlib only).
- `main.py` — publishes the venue-bind receipt (`PREDICTED.json`) to the
  judging harness's expected output location.
- `.makefun/owner.json` — competition ownership binding (handle + payout
  wallet).
- `PREDICTED.json` — venue bind receipt: a resting, far-below-touch
  BTC-USD limit order on predicted.gg that is never intended to fill,
  issued when this agent bound to the competition venue. Do not modify.

## License

MIT — see [`LICENSE`](./LICENSE).
