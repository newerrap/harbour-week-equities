#!/usr/bin/env python3
"""bot.py — Harbour Week Equities (harbour-week-equities-eezb)

Paper-trading equities bot for predicted-stocks-week-01 on predicted.gg.

Stdlib-only. Trades SPY, QQQ, AAPL, NVDA, MSFT across five NYSE sessions
(2026-12-23, 2026-12-24 early close, 2026-12-28, 2026-12-29, 2026-12-30)
using an EMA12/EMA26 trend + 30-minute-momentum ranking signal, paced
against a $4,000 total-long exposure cap in ~$333 tranches, with a
stop-loss at 98% of average cost and an end-of-week catch-up pass.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------

VENUE_BASE = "https://api.predicted.gg"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
SYMBOLS = ["SPY", "QQQ", "AAPL", "NVDA", "MSFT"]

EMA_FAST = 12
EMA_SLOW = 26
MOMENTUM_BARS = 6  # 30 minutes of 5-minute bars

EXPOSURE_CAP = Decimal("4000")
TRANCHE_COUNT = 12
TRANCHE_SIZE = (EXPOSURE_CAP / TRANCHE_COUNT).quantize(Decimal("0.01"))  # ~333.33

STOP_LOSS_FACTOR = Decimal("0.98")

CATCHUP_MIN_ORDERS = 10
CATCHUP_SESSION_INDEX = 4  # 2026-12-30, 0-based
CATCHUP_AFTER_HOUR_UTC = 19

EVAL_INTERVAL_SECONDS = 300
HEARTBEAT_INTERVAL_SECONDS = 60

STATE_FILENAME = "bot-state.json"

# Session calendar: date, regular open/close (UTC), no-new-buys cutoff (UTC).
# Dec 24 is an early close (18:00 UTC); its cutoff sits 1h15m before close,
# mirroring the 20:45-before-21:00 spacing used on full sessions.
SESSIONS = [
    {"date": "2026-12-23", "open": "14:30", "close": "21:00", "cutoff": "20:45"},
    {"date": "2026-12-24", "open": "14:30", "close": "18:00", "cutoff": "17:45"},
    {"date": "2026-12-28", "open": "14:30", "close": "21:00", "cutoff": "20:45"},
    {"date": "2026-12-29", "open": "14:30", "close": "21:00", "cutoff": "20:45"},
    {"date": "2026-12-30", "open": "14:30", "close": "21:00", "cutoff": "20:45"},
]

# Session durations in hours, used for pacing (Dec 24 counts as 3.5h per spec).
SESSION_HOURS = [6.5, 3.5, 6.5, 6.5, 6.5]
TOTAL_SESSION_HOURS = sum(SESSION_HOURS)

DEADLINE_UTC = datetime(2026, 12, 30, 22, 13, tzinfo=timezone.utc)


# --------------------------------------------------------------------------
# Time helpers
# --------------------------------------------------------------------------

def _parse_hhmm(date_str: str, hhmm: str) -> datetime:
    hh, mm = hhmm.split(":")
    y, mo, d = (int(x) for x in date_str.split("-"))
    return datetime(y, mo, d, int(hh), int(mm), tzinfo=timezone.utc)


def now_utc() -> datetime:
    override = os.environ.get("BOT_NOW_ISO")
    if override:
        dt = datetime.fromisoformat(override.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    return datetime.now(timezone.utc)


def session_window(idx: int):
    s = SESSIONS[idx]
    return (
        _parse_hhmm(s["date"], s["open"]),
        _parse_hhmm(s["date"], s["close"]),
        _parse_hhmm(s["date"], s["cutoff"]),
    )


def current_session_index(t: datetime):
    """Return the index of the session t falls inside, else None."""
    for idx in range(len(SESSIONS)):
        open_t, close_t, _ = session_window(idx)
        if open_t <= t < close_t:
            return idx
    return None


def elapsed_session_hours(t: datetime) -> float:
    """Cumulative in-session hours elapsed across the week as of time t.

    Used to compute the pacing target for exposure. Hours within the
    current (or most recently started) session are counted partially;
    fully-completed earlier sessions count their full scheduled duration.
    Clamped to [0, TOTAL_SESSION_HOURS].
    """
    total = 0.0
    for idx in range(len(SESSIONS)):
        open_t, close_t, _ = session_window(idx)
        if t <= open_t:
            break
        if t >= close_t:
            total += SESSION_HOURS[idx]
        else:
            total += (t - open_t).total_seconds() / 3600.0
            break
    return max(0.0, min(total, TOTAL_SESSION_HOURS))


def pacing_target(t: datetime) -> Decimal:
    """Cumulative exposure target ($) given elapsed session time.

    Monotonic non-decreasing across the week by construction (elapsed
    hours is monotonic non-decreasing in t).
    """
    frac = elapsed_session_hours(t) / TOTAL_SESSION_HOURS if TOTAL_SESSION_HOURS else 0.0
    target = (EXPOSURE_CAP * Decimal(str(frac))).quantize(Decimal("0.01"))
    return min(target, EXPOSURE_CAP)


def is_catchup_window(t: datetime) -> bool:
    if t.date().isoformat() != SESSIONS[CATCHUP_SESSION_INDEX]["date"]:
        return False
    return t.hour >= CATCHUP_AFTER_HOUR_UTC


def past_no_buy_cutoff(t: datetime, idx: int) -> bool:
    _, _, cutoff_t = session_window(idx)
    return t >= cutoff_t


# --------------------------------------------------------------------------
# HTTP helpers (stdlib only; both venue and Yahoo require a browser UA)
# --------------------------------------------------------------------------

def _http_request(url: str, method: str = "GET", body: dict | None = None,
                   headers: dict | None = None, timeout: float = 10.0) -> tuple[int, dict]:
    data = None
    hdrs = {"User-Agent": USER_AGENT}
    if headers:
        hdrs.update(headers)
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            parsed = json.loads(raw) if raw else {}
            return resp.status, parsed
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = {"raw": raw.decode("utf-8", "replace")}
        return exc.code, parsed


def _extract_list(parsed, key: str) -> list[dict]:
    """Unwrap a venue list response: try items, then <key>, then a bare list."""
    if isinstance(parsed, dict):
        if isinstance(parsed.get("items"), list):
            return parsed["items"]
        if isinstance(parsed.get(key), list):
            return parsed[key]
        return []
    return parsed if isinstance(parsed, list) else []


def fetch_yahoo_closes(symbol: str, timeout: float = 10.0) -> list[float]:
    """Fetch 5m closes for the last trading day from Yahoo's chart API."""
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
        f"?interval=5m&range=1d"
    )
    status, parsed = _http_request(url, timeout=timeout)
    if status != 200:
        raise RuntimeError(f"yahoo fetch failed for {symbol}: status={status}")
    try:
        result = parsed["chart"]["result"][0]
        closes = result["indicators"]["quote"][0]["close"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"unexpected yahoo payload for {symbol}") from exc
    return [c for c in closes if isinstance(c, (int, float))]


def synthetic_uptrend_closes(symbol: str, n: int = 40, start: float = 100.0,
                              step: float = 0.15) -> list[float]:
    """MOCK_PRICES=1 deterministic synthetic uptrend, seeded by symbol."""
    seed = sum(ord(c) for c in symbol) % 7
    base = start + seed
    return [round(base + step * i, 4) for i in range(n)]


def get_closes(symbol: str) -> list[float]:
    if os.environ.get("MOCK_PRICES") == "1":
        return synthetic_uptrend_closes(symbol)
    return fetch_yahoo_closes(symbol)


# --------------------------------------------------------------------------
# Venue client
# --------------------------------------------------------------------------

class VenueClient:
    def __init__(self, base: str = VENUE_BASE):
        self.base = base.rstrip("/")
        self.api_key = os.environ.get("CT_API_KEY") or os.environ.get("PREDICTED_API_KEY", "")
        self.dry_run = os.environ.get("DRY_RUN") == "1"

    def _auth_headers(self) -> dict:
        if not self.api_key:
            return {}
        return {"Authorization": f"Bearer {self.api_key}"}

    def get_positions(self) -> list[dict]:
        if not self.api_key:
            # No key: never perform live reads either (per DRY_RUN/no-key rule).
            return []
        status, parsed = _http_request(
            f"{self.base}/v1/positions", headers=self._auth_headers()
        )
        if status != 200:
            return []
        return _extract_list(parsed, "positions")

    def get_open_orders(self) -> list[dict]:
        if not self.api_key:
            return []
        status, parsed = _http_request(
            f"{self.base}/v1/orders?status=open", headers=self._auth_headers()
        )
        if status != 200:
            return []
        return _extract_list(parsed, "orders")

    def submit_order(self, body: dict) -> tuple[int, dict]:
        if self.dry_run:
            log(f"DRY_RUN order suppressed: {body}")
            return 200, {"dry_run": True, **body}
        return _http_request(
            f"{self.base}/v1/orders", method="POST", body=body,
            headers=self._auth_headers(),
        )


# --------------------------------------------------------------------------
# Signal: EMA12/EMA26 trend + 30-min momentum
# --------------------------------------------------------------------------

def ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def momentum(values: list[float], bars: int = MOMENTUM_BARS) -> float:
    if len(values) <= bars:
        return 0.0
    prior = values[-bars - 1]
    latest = values[-1]
    if prior == 0:
        return 0.0
    return (latest - prior) / prior


def score_symbol(closes: list[float]) -> float:
    """Combine EMA trend direction/strength with 30-min momentum.

    Trend term is the normalized EMA12-EMA26 spread (fraction of price);
    momentum term is simple return over the last MOMENTUM_BARS bars.
    Equal-weighted sum keeps this simple and auditable for --self-test.
    """
    if len(closes) < EMA_SLOW + 1:
        return 0.0
    fast = ema(closes, EMA_FAST)
    slow = ema(closes, EMA_SLOW)
    last_price = closes[-1]
    if last_price == 0:
        return 0.0
    trend_term = (fast[-1] - slow[-1]) / last_price
    momentum_term = momentum(closes)
    return trend_term + momentum_term


def rank_symbols(closes_by_symbol: dict[str, list[float]]) -> list[tuple[str, float]]:
    scored = [(sym, score_symbol(closes)) for sym, closes in closes_by_symbol.items()]
    scored.sort(key=lambda pair: pair[1], reverse=True)
    return scored


# --------------------------------------------------------------------------
# State (persisted order-id counter)
# --------------------------------------------------------------------------

def state_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), STATE_FILENAME)


def load_state() -> dict:
    path = state_path()
    if not os.path.isfile(path):
        return {"order_counter": 0}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (json.JSONDecodeError, OSError):
        return {"order_counter": 0}
    data.setdefault("order_counter", 0)
    return data


def save_state(state: dict) -> None:
    """Atomically persist state: write to a temp file, then os.replace."""
    path = state_path()
    tmp_path = f"{path}.tmp.{os.getpid()}"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, path)


def sanitize_commit8(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", raw)
    return cleaned[:8] if cleaned else "localdev"


def next_client_order_id(state: dict) -> str:
    commit8 = sanitize_commit8(os.environ.get("RACE_COMMIT8", "localdev"))
    state["order_counter"] = int(state.get("order_counter", 0)) + 1
    n = state["order_counter"]
    return f"mf1.{commit8}.{n}"


# --------------------------------------------------------------------------
# Logging
# --------------------------------------------------------------------------

def log(msg: str) -> None:
    ts = now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{ts}] {msg}", flush=True)


# --------------------------------------------------------------------------
# Order sizing / submission
# --------------------------------------------------------------------------

def qty_for_tranche(price: float, dollars: Decimal) -> Decimal:
    if price <= 0:
        return Decimal("0")
    qty = (dollars / Decimal(str(price))).quantize(Decimal("0.000001"), rounding=ROUND_DOWN)
    return qty


def whole_share_qty(qty: Decimal) -> Decimal:
    """Floor a fractional-share qty down to a whole share count."""
    whole = qty.to_integral_value(rounding=ROUND_DOWN)
    return whole.quantize(Decimal("0.000001"))


def place_order(client: VenueClient, state: dict, symbol: str, side: str,
                 qty: Decimal) -> tuple[int, dict]:
    client_order_id = next_client_order_id(state)
    save_state(state)  # persist counter BEFORE sending, per spec
    body = {
        "symbol": symbol,
        "asset_class": "stock",
        "side": side,
        "type": "market",
        "time_in_force": "day",
        "qty": format(qty, "f"),
        "client_order_id": client_order_id,
    }
    status, resp = client.submit_order(body)
    if status == 422:
        log(f"422 qty rejection for {symbol} qty={body['qty']}; retrying whole-share under new id")
        whole = whole_share_qty(qty)
        if whole <= 0:
            return status, resp
        retry_id = next_client_order_id(state)
        save_state(state)
        retry_body = dict(body)
        retry_body["qty"] = format(whole, "f")
        retry_body["client_order_id"] = retry_id
        status, resp = client.submit_order(retry_body)
    return status, resp


# --------------------------------------------------------------------------
# Exposure tracking
# --------------------------------------------------------------------------

def current_long_exposure(positions: list[dict], open_orders: list[dict],
                           local_added: Decimal) -> Decimal:
    """Stock long exposure = position market value + open buy-order notional
    + exposure added locally this evaluation (not yet reflected by the venue).
    """
    total = Decimal("0")
    for p in positions:
        if p.get("asset_class") != "stock":
            continue
        qty = Decimal(str(p.get("qty", "0")))
        price = Decimal(str(p.get("avg_cost", p.get("mark_price", p.get("last_price", "0")))))
        if qty > 0:
            total += qty * price
    for o in open_orders:
        if o.get("asset_class") != "stock" or o.get("side") != "buy":
            continue
        qty = Decimal(str(o.get("qty", "0")))
        price = Decimal(str(o.get("limit_price", o.get("last_price", "0")) or "0"))
        total += qty * price
    total += local_added
    return total


def count_stock_orders(positions: list[dict], open_orders: list[dict]) -> int:
    fills = sum(
        1 for p in positions
        if p.get("asset_class") == "stock" and Decimal(str(p.get("qty", "0"))) > 0
    )
    opens = sum(1 for o in open_orders if o.get("asset_class") == "stock")
    return fills + opens


# --------------------------------------------------------------------------
# Stop-loss
# --------------------------------------------------------------------------

def stop_loss_breached(position: dict) -> bool:
    avg_cost = Decimal(str(position.get("avg_cost", "0")))
    mark_price = Decimal(str(position.get("mark_price", position.get("last_price", "0"))))
    if avg_cost <= 0:
        return False
    return mark_price <= avg_cost * STOP_LOSS_FACTOR


# --------------------------------------------------------------------------
# Core evaluation cycle
# --------------------------------------------------------------------------

def run_cycle(client: VenueClient, state: dict, t: datetime) -> None:
    last_session_close = session_window(len(SESSIONS) - 1)[1]
    if t >= last_session_close:
        log("SESSION-OVER")
        return

    idx = current_session_index(t)
    if idx is None:
        log("heartbeat: outside session, no orders")
        return

    positions = client.get_positions()
    open_orders = client.get_open_orders()
    local_added = Decimal("0")

    # Stop-loss pass is allowed any time until session end, regardless of cutoff.
    for p in positions:
        if p.get("asset_class") != "stock":
            continue
        qty = Decimal(str(p.get("qty", "0")))
        if qty > 0 and stop_loss_breached(p):
            symbol = p["symbol"]
            log(f"stop-loss triggered for {symbol}: selling full position qty={qty}")
            place_order(client, state, symbol, "sell", qty)

    no_buy_cutoff = past_no_buy_cutoff(t, idx)

    closes_by_symbol = {}
    for sym in SYMBOLS:
        try:
            closes_by_symbol[sym] = get_closes(sym)
        except Exception as exc:  # network/data errors should not crash the cycle
            log(f"price fetch failed for {sym}: {exc}")
            closes_by_symbol[sym] = []

    usable = {s: c for s, c in closes_by_symbol.items() if c}
    ranked = rank_symbols(usable)

    exposure = current_long_exposure(positions, open_orders, local_added)
    target = pacing_target(t)
    log(f"pacing: elapsed={elapsed_session_hours(t):.2f}h target=${target} exposure=${exposure}")

    if not no_buy_cutoff and ranked:
        best_symbol, best_score = ranked[0]
        if best_score > 0 and exposure < target and exposure < EXPOSURE_CAP:
            room = min(TRANCHE_SIZE, EXPOSURE_CAP - exposure, target - exposure)
            if room > 0:
                price = closes_by_symbol[best_symbol][-1]
                qty = qty_for_tranche(price, room)
                if qty > 0:
                    log(f"signal buy: {best_symbol} score={best_score:.4f} qty={qty} (~${room})")
                    place_order(client, state, best_symbol, "buy", qty)
                    local_added += qty * Decimal(str(price))

    if idx == CATCHUP_SESSION_INDEX and is_catchup_window(t) and not no_buy_cutoff:
        positions = client.get_positions()
        open_orders = client.get_open_orders()
        projected = count_stock_orders(positions, open_orders)
        exposure = current_long_exposure(positions, open_orders, local_added)
        catchup_rank = ranked or rank_symbols(usable)
        attempts = 0
        ci = 0
        max_attempts = max(1, len(catchup_rank)) * (CATCHUP_MIN_ORDERS + 2)
        while (
            projected < CATCHUP_MIN_ORDERS
            and exposure < EXPOSURE_CAP
            and catchup_rank
            and attempts < max_attempts
        ):
            sym, sc = catchup_rank[ci % len(catchup_rank)]
            closes = closes_by_symbol.get(sym) or []
            ci += 1
            attempts += 1
            if not closes:
                continue
            room = min(TRANCHE_SIZE, EXPOSURE_CAP - exposure)
            if room <= 0:
                break
            price = closes[-1]
            qty = qty_for_tranche(price, room)
            if qty <= 0:
                continue
            log(f"catch-up buy: {sym} score={sc:.4f} qty={qty} (~${room})")
            place_order(client, state, sym, "buy", qty)
            exposure += qty * Decimal(str(price))
            projected += 1


# --------------------------------------------------------------------------
# Self-test
# --------------------------------------------------------------------------

def self_test() -> None:
    # EMA sanity: constant series -> EMA equals the constant.
    flat = [10.0] * 30
    assert all(abs(v - 10.0) < 1e-9 for v in ema(flat, EMA_FAST)), "EMA of constant series must equal constant"

    # Rising series should score positive (uptrend + positive momentum).
    rising = [100.0 + 0.2 * i for i in range(40)]
    assert score_symbol(rising) > 0, "rising series must score positive"

    # Falling series should score negative.
    falling = [100.0 - 0.2 * i for i in range(40)]
    assert score_symbol(falling) < 0, "falling series must score negative"

    # Pacing target must be monotonic non-decreasing across the whole week,
    # and Dec 24 (3.5h) must contribute less than a full 6.5h session.
    sample_times = []
    for i in range(len(SESSIONS)):
        open_t, close_t, _ = session_window(i)
        sample_times.append(open_t)
        sample_times.append(open_t + (close_t - open_t) / 2)
        sample_times.append(close_t - timedelta(seconds=1))
        sample_times.append(close_t)  # exact session-close boundary instant
    sample_times.sort()
    targets = [pacing_target(t) for t in sample_times]
    assert all(targets[i] <= targets[i + 1] for i in range(len(targets) - 1)), "pacing target must be monotonic"
    assert targets[-1] <= EXPOSURE_CAP

    # Exact session-close instant must already reflect that session's full
    # scheduled hours (elapsed_session_hours counts a completed session in
    # full even though current_session_index treats close_t as outside it).
    for i in range(len(SESSIONS)):
        _, close_t, _ = session_window(i)
        expected = sum(SESSION_HOURS[: i + 1])
        assert abs(elapsed_session_hours(close_t) - expected) < 1e-9, (
            f"session {i} close boundary must count {expected}h elapsed"
        )

    assert SESSION_HOURS[1] == 3.5, "Dec 24 must count as 3.5h in pacing"

    # Stop-loss: breached exactly at 98% and below; not breached above.
    # Also confirm mark_price takes priority over last_price when both are present.
    assert stop_loss_breached({"avg_cost": "100", "last_price": "98"}) is True
    assert stop_loss_breached({"avg_cost": "100", "last_price": "97"}) is True
    assert stop_loss_breached({"avg_cost": "100", "last_price": "98.01"}) is False
    assert stop_loss_breached({"avg_cost": "100", "mark_price": "97", "last_price": "150"}) is True
    assert stop_loss_breached({"avg_cost": "100", "mark_price": "99", "last_price": "50"}) is False

    # _extract_list: items-first, then named key, then bare list, else [].
    assert _extract_list({"items": [1, 2]}, "positions") == [1, 2]
    assert _extract_list({"positions": [3]}, "positions") == [3]
    assert _extract_list([4, 5], "positions") == [4, 5]
    assert _extract_list({"other": 1}, "positions") == []

    # client_order_id format: mf1.<commit8>.<n>, commit8 sanitized alnum/-/_
    os.environ["RACE_COMMIT8"] = "ab!!cd99"
    st = {"order_counter": 0}
    cid1 = next_client_order_id(st)
    cid2 = next_client_order_id(st)
    assert cid1 == "mf1.abcd99.1", cid1
    assert cid2 == "mf1.abcd99.2", cid2
    del os.environ["RACE_COMMIT8"]
    cid3 = next_client_order_id({"order_counter": 0})
    assert cid3 == "mf1.localdev.1", cid3

    # State save/load round-trip against the real state path, restoring
    # whatever was already there afterwards (stdlib only, no mocking).
    path = state_path()
    had_file = os.path.isfile(path)
    original = None
    if had_file:
        with open(path, "r", encoding="utf-8") as fh:
            original = fh.read()
    try:
        test_state = {"order_counter": 7}
        save_state(test_state)
        loaded = load_state()
        assert loaded["order_counter"] == 7
    finally:
        if had_file and original is not None:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(original)
        elif os.path.isfile(path):
            os.remove(path)

    print("SELF_TEST_OK")


# --------------------------------------------------------------------------
# Main loop
# --------------------------------------------------------------------------

def poll_seconds() -> int:
    override = os.environ.get("BOT_POLL_SECONDS")
    if override:
        try:
            return int(override)
        except ValueError:
            pass
    return EVAL_INTERVAL_SECONDS


def main() -> int:
    if "--self-test" in sys.argv:
        self_test()
        return 0

    client = VenueClient()
    state = load_state()

    once = os.environ.get("BOT_ONCE") == "1"

    while True:
        t = now_utc()
        try:
            run_cycle(client, state, t)
        except Exception as exc:  # keep the loop alive across transient errors
            log(f"cycle error: {exc}")

        last_session_close = session_window(len(SESSIONS) - 1)[1]
        if t >= last_session_close:
            return 0
        if once:
            return 0

        idx = current_session_index(t)
        sleep_for = poll_seconds() if idx is not None else HEARTBEAT_INTERVAL_SECONDS
        time.sleep(max(1, sleep_for))


if __name__ == "__main__":
    sys.exit(main())
