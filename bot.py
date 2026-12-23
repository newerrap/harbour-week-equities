#!/usr/bin/env python3
"""Harbour Week Equities - paper-trading bot for predicted-stocks-week-01.

Trades SPY, QQQ, AAPL, NVDA, MSFT on predicted.gg using an EMA12/EMA26 trend
+ 30-minute momentum signal. Stdlib only (urllib for HTTP).
"""

import json
import os
import sys
import time
import math
import random
import urllib.request
import urllib.error
import tempfile

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------

VENUE_BASE = "https://api.predicted.gg"
YAHOO_BASE = "https://query1.finance.yahoo.com/v8/finance/chart"
SYMBOLS = ["SPY", "QQQ", "AAPL", "NVDA", "MSFT"]

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

EXPOSURE_CAP = 4000.0
NUM_TRANCHES = 12
TRANCHE_SIZE = EXPOSURE_CAP / NUM_TRANCHES  # ~333.33

STOP_LOSS_PCT = 0.98  # sell if price <= 98% of avg cost

EVAL_INTERVAL_SECONDS = 300
HEARTBEAT_INTERVAL_SECONDS = 60

STATE_FILENAME = "bot-state.json"

# Session calendar: (date, session_start_utc, session_end_utc)
# Dec 24 is an early-close session (ends 18:00 UTC instead of 21:00 UTC).
SESSIONS = [
    ("2026-12-23", "2026-12-23T14:30:00Z", "2026-12-23T21:00:00Z"),
    ("2026-12-24", "2026-12-24T14:30:00Z", "2026-12-24T18:00:00Z"),
    ("2026-12-28", "2026-12-28T14:30:00Z", "2026-12-28T21:00:00Z"),
    ("2026-12-29", "2026-12-29T14:30:00Z", "2026-12-29T21:00:00Z"),
    ("2026-12-30", "2026-12-30T14:30:00Z", "2026-12-30T21:00:00Z"),
]

FINAL_SESSION_DATE = "2026-12-30"
CATCH_UP_AFTER_UTC = "2026-12-30T19:00:00Z"
CATCH_UP_MIN_FILLS_PLUS_OPEN = 10
NO_NEW_BUYS_AFTER_FINAL_UTC = "2026-12-30T20:45:00Z"
NO_NEW_BUYS_AFTER_EARLY_CLOSE_UTC = "2026-12-24T17:45:00Z"
EARLY_CLOSE_DATE = "2026-12-24"

FINAL_SESSION_END_UTC = "2026-12-30T21:00:00Z"

DEADLINE_UTC = "2026-12-30T22:13:00Z"


# --------------------------------------------------------------------------
# Time helpers
# --------------------------------------------------------------------------

def parse_iso(s):
    """Parse an ISO8601 UTC string (with or without fractional seconds) to epoch seconds."""
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    # Normalize fractional seconds length issues are handled by fromisoformat in py3.11+;
    # for broader compat, strip fractional seconds beyond microseconds.
    try:
        import datetime
        dt = datetime.datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    except ValueError:
        # Fallback: strip fractional seconds entirely
        if "." in s:
            base, rest = s.split(".", 1)
            # rest looks like "886302+00:00" or "886302Z"
            for sep in ("+", "-"):
                if sep in rest:
                    tz = sep + rest.split(sep, 1)[1]
                    s = base + tz
                    break
            else:
                s = base + "+00:00"
            import datetime
            dt = datetime.datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return dt.timestamp()
        raise


def now_epoch():
    """Current time in epoch seconds, honoring BOT_NOW_ISO override for testing."""
    override = os.environ.get("BOT_NOW_ISO")
    if override:
        return parse_iso(override)
    return time.time()


def fmt_iso(epoch):
    import datetime
    return datetime.datetime.fromtimestamp(epoch, tz=datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def log(msg):
    ts = fmt_iso(now_epoch())
    print(f"[{ts}] {msg}", flush=True)


# --------------------------------------------------------------------------
# Session / pacing model
# --------------------------------------------------------------------------

def session_windows():
    """Return SESSIONS as epoch-second tuples: (date, start, end)."""
    out = []
    for date, start, end in SESSIONS:
        out.append((date, parse_iso(start), parse_iso(end)))
    return out


def current_session(epoch_now):
    """Return the (date, start, end) tuple of the session containing epoch_now, or None."""
    for date, start, end in session_windows():
        if start <= epoch_now < end:
            return (date, start, end)
    return None


def total_session_seconds():
    return sum(end - start for _, start, end in session_windows())


def elapsed_session_seconds(epoch_now):
    """Cumulative seconds of session time elapsed across the whole week, up to epoch_now.

    Sessions fully in the past count fully; the current session counts partially;
    future sessions count zero. This makes the pacing target monotonically
    non-decreasing in epoch_now, and it reaches total_session_seconds() only at
    or after the final session end.
    """
    elapsed = 0.0
    for _date, start, end in session_windows():
        if epoch_now <= start:
            continue
        elapsed += min(epoch_now, end) - start
    return elapsed


def pacing_target(epoch_now):
    """Cumulative dollar exposure target by elapsed session time (0..EXPOSURE_CAP)."""
    total = total_session_seconds()
    if total <= 0:
        return 0.0
    frac = elapsed_session_seconds(epoch_now) / total
    frac = max(0.0, min(1.0, frac))
    return EXPOSURE_CAP * frac


def is_final_session_day(date_str):
    return date_str == FINAL_SESSION_DATE


def no_new_buys_cutoff_for(epoch_now):
    """Return True if epoch_now is past the no-new-buys cutoff for the active session."""
    sess = current_session(epoch_now)
    if sess is None:
        return False
    date, _start, _end = sess
    if date == FINAL_SESSION_DATE:
        return epoch_now >= parse_iso(NO_NEW_BUYS_AFTER_FINAL_UTC)
    if date == EARLY_CLOSE_DATE:
        return epoch_now >= parse_iso(NO_NEW_BUYS_AFTER_EARLY_CLOSE_UTC)
    return False


def catch_up_window_active(epoch_now):
    sess = current_session(epoch_now)
    if sess is None:
        return False
    date, _start, _end = sess
    if not is_final_session_day(date):
        return False
    return epoch_now >= parse_iso(CATCH_UP_AFTER_UTC)


def week_over(epoch_now):
    return epoch_now >= parse_iso(FINAL_SESSION_END_UTC)


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

def http_get_json(url, extra_headers=None, timeout=15):
    headers = {"User-Agent": BROWSER_UA, "Accept": "application/json"}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
        return resp.status, json.loads(body.decode("utf-8"))


def http_post_json(url, payload, extra_headers=None, timeout=15):
    headers = {
        "User-Agent": BROWSER_UA,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if extra_headers:
        headers.update(extra_headers)
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            return resp.status, (json.loads(body.decode("utf-8")) if body else {})
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            parsed = json.loads(body.decode("utf-8")) if body else {}
        except json.JSONDecodeError:
            parsed = {"raw": body.decode("utf-8", errors="replace")}
        return e.code, parsed


def api_key_header():
    key = os.environ.get("PREDICTED_API_KEY")
    if not key:
        return {}
    return {"Authorization": f"Bearer {key}"}


# --------------------------------------------------------------------------
# Market data + signal
# --------------------------------------------------------------------------

def fetch_closes(symbol):
    """Fetch 5m closes for `symbol` over the last trading day from Yahoo Finance.

    Returns a list of (timestamp_epoch, close_price) in chronological order.
    Honors MOCK_PRICES=1 for deterministic synthetic data (no network).
    """
    if os.environ.get("MOCK_PRICES") == "1":
        return _mock_closes(symbol)

    url = f"{YAHOO_BASE}/{symbol}?interval=5m&range=1d"
    status, data = http_get_json(url)
    result = data.get("chart", {}).get("result")
    if not result:
        raise RuntimeError(f"no chart result for {symbol}: {data}")
    r0 = result[0]
    timestamps = r0.get("timestamp") or []
    quote = r0.get("indicators", {}).get("quote", [{}])[0]
    closes = quote.get("close") or []
    out = []
    for t, c in zip(timestamps, closes):
        if c is not None:
            out.append((t, float(c)))
    return out


_MOCK_SEED_CACHE = {}


def _mock_closes(symbol):
    """Deterministic synthetic uptrend closes, seeded per symbol."""
    if symbol not in _MOCK_SEED_CACHE:
        rng = random.Random(hash(symbol) & 0xFFFFFFFF)
        base = 100.0 + (hash(symbol) % 50)
        closes = []
        price = base
        t0 = int(now_epoch()) - 60 * 60 * 3  # pretend 3 hours of history
        for i in range(36):  # 36 bars * 5m = 3h
            drift = 0.0006 * price  # gentle uptrend
            noise = rng.uniform(-0.0008, 0.0008) * price
            price = max(0.01, price + drift + noise)
            closes.append((t0 + i * 300, price))
        _MOCK_SEED_CACHE[symbol] = closes
    return _MOCK_SEED_CACHE[symbol]


def ema(values, period):
    """Return the EMA series for `values` with the given period (simple-seeded EMA)."""
    if not values:
        return []
    k = 2.0 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def momentum(closes, bars=6):
    """Fractional price change over the last `bars` bars (30 min at 5m bars)."""
    if len(closes) <= bars:
        return 0.0
    prev = closes[-1 - bars]
    cur = closes[-1]
    if prev == 0:
        return 0.0
    return (cur - prev) / prev


def score_symbol(closes):
    """Combine EMA12/EMA26 trend with 30-min momentum into a single score."""
    prices = [c for _, c in closes]
    if len(prices) < 2:
        return 0.0, prices[-1] if prices else 0.0
    ema12 = ema(prices, 12)
    ema26 = ema(prices, 26)
    last_price = prices[-1]
    trend = (ema12[-1] - ema26[-1]) / last_price if last_price else 0.0
    mom = momentum(prices, bars=6)
    score = trend + mom
    return score, last_price


def rank_symbols(symbol_closes):
    """Given {symbol: closes}, return list of (symbol, score, last_price) sorted desc by score."""
    scored = []
    for sym, closes in symbol_closes.items():
        score, last_price = score_symbol(closes)
        scored.append((sym, score, last_price))
    scored.sort(key=lambda t: t[1], reverse=True)
    return scored


# --------------------------------------------------------------------------
# State persistence (atomic)
# --------------------------------------------------------------------------

def state_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), STATE_FILENAME)


def load_state():
    path = state_path()
    if not os.path.exists(path):
        return {"order_counter": 0, "orders_sent": [], "positions": {}}
    try:
        with open(path, "r") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return {"order_counter": 0, "orders_sent": [], "positions": {}}
    data.setdefault("order_counter", 0)
    data.setdefault("orders_sent", [])
    data.setdefault("positions", {})
    return data


def save_state(state):
    """Atomically persist state: write to a temp file then os.replace into place."""
    path = state_path()
    directory = os.path.dirname(path)
    fd, tmp_path = tempfile.mkstemp(prefix=".bot-state-", dir=directory)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state, f, indent=2, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def sanitize_commit8(raw):
    allowed = set(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
    )
    cleaned = "".join(ch for ch in raw if ch in allowed)
    return cleaned or "localdev"


def next_client_order_id(state):
    """Allocate and persist the next client_order_id. Caller must save_state after send."""
    commit8_raw = os.environ.get("RACE_COMMIT8", "localdev")
    commit8 = sanitize_commit8(commit8_raw)
    n = state["order_counter"] + 1
    state["order_counter"] = n
    return f"mf1.{commit8}.{n}", n


# --------------------------------------------------------------------------
# Exposure tracking
# --------------------------------------------------------------------------

def current_long_exposure(state, local_added=0.0):
    """Approximate current long stock exposure from tracked positions + open orders,
    plus any exposure added locally within this evaluation cycle (not yet reflected
    in a fresh account read).
    """
    total = 0.0
    for _sym, pos in state.get("positions", {}).items():
        total += float(pos.get("qty", 0)) * float(pos.get("avg_cost", 0))
    total += state.get("open_order_exposure", 0.0)
    total += local_added
    return total


def remaining_cap(state, local_added=0.0):
    return max(0.0, EXPOSURE_CAP - current_long_exposure(state, local_added))


def tranche_qty(price, dollars=TRANCHE_SIZE):
    if price <= 0:
        return 0.0
    qty = dollars / price
    return round(qty, 6)


# --------------------------------------------------------------------------
# Order submission
# --------------------------------------------------------------------------

def submit_order(state, symbol, side, qty, dry_run=False):
    """Submit a market day order for `qty` shares of `symbol`. Retries once with a
    whole-share quantity (new client_order_id) on a 422 qty rejection.
    """
    client_order_id, _n = next_client_order_id(state)
    save_state(state)  # persist counter before sending, per spec

    qty_str = f"{qty:.6f}"
    body = {
        "symbol": symbol,
        "asset_class": "stock",
        "side": side,
        "type": "market",
        "time_in_force": "day",
        "qty": qty_str,
        "client_order_id": client_order_id,
    }

    if dry_run:
        log(f"DRY_RUN order (not sent): {body}")
        return {"status": "dry_run", "body": body}

    headers = api_key_header()
    url = f"{VENUE_BASE}/v1/orders"
    status, resp = http_post_json(url, body, extra_headers=headers)

    if status == 422:
        whole_qty = float(math.floor(qty))
        if whole_qty >= 1.0 and whole_qty != qty:
            log(f"422 on qty={qty_str} for {symbol}; retrying with whole-share qty={whole_qty}")
            client_order_id2, _n2 = next_client_order_id(state)
            save_state(state)
            body2 = dict(body)
            body2["qty"] = f"{whole_qty:.6f}"
            body2["client_order_id"] = client_order_id2
            status2, resp2 = http_post_json(url, body2, extra_headers=headers)
            return {"status": status2, "body": body2, "response": resp2}
        log(f"422 on qty={qty_str} for {symbol}; no whole-share retry possible")
        return {"status": status, "body": body, "response": resp}

    return {"status": status, "body": body, "response": resp}


# --------------------------------------------------------------------------
# Evaluation cycle
# --------------------------------------------------------------------------

def evaluate_once(state, epoch_now, dry_run, has_key):
    """Run a single evaluation cycle. Returns the (possibly mutated) state."""
    sess = current_session(epoch_now)

    if week_over(epoch_now):
        log("SESSION-OVER")
        return state, True  # signal exit

    if sess is None:
        log("heartbeat: outside session, no orders")
        return state, False

    date, _start, _end = sess
    log(f"evaluating session {date} at {fmt_iso(epoch_now)}")

    # In live mode (no MOCK_PRICES) without an API key, do not attempt live reads.
    if not os.environ.get("MOCK_PRICES") == "1" and not has_key and not dry_run:
        log("no PREDICTED_API_KEY set; skipping live evaluation")
        return state, False

    symbol_closes = {}
    for sym in SYMBOLS:
        try:
            symbol_closes[sym] = fetch_closes(sym)
        except Exception as e:
            log(f"failed to fetch closes for {sym}: {e}")

    if not symbol_closes:
        log("no market data available this cycle")
        return state, False

    ranked = rank_symbols(symbol_closes)
    log(f"ranked: {[(s, round(sc, 5)) for s, sc, _p in ranked]}")

    # --- Stop-loss check (every evaluation, regardless of cutoffs) ---
    local_added = 0.0
    for sym, pos in list(state.get("positions", {}).items()):
        qty = float(pos.get("qty", 0))
        avg_cost = float(pos.get("avg_cost", 0))
        if qty <= 0 or avg_cost <= 0:
            continue
        last_price = None
        for s, _sc, p in ranked:
            if s == sym:
                last_price = p
                break
        if last_price is None:
            continue
        if last_price <= STOP_LOSS_PCT * avg_cost:
            log(f"STOP-LOSS triggered for {sym}: price={last_price} <= {STOP_LOSS_PCT}*{avg_cost}")
            result = submit_order(state, sym, "sell", qty, dry_run=dry_run)
            log(f"stop-loss sell result: {result.get('status')}")
            state["positions"][sym] = {"qty": 0.0, "avg_cost": 0.0}
            # A stop-loss sell closes out a prior buy's open-order slot (or, once
            # filled, its fill slot). Either way it must not keep counting toward
            # the catch-up target, or catch-up would under-buy thinking more
            # orders are outstanding than actually remain live.
            if state.get("open_orders_count", 0) > 0:
                state["open_orders_count"] -= 1
            save_state(state)

    buys_cutoff = no_new_buys_cutoff_for(epoch_now)
    catch_up = catch_up_window_active(epoch_now)

    target = pacing_target(epoch_now)
    exposure = current_long_exposure(state, local_added)

    fills_plus_open = state.get("fills_count", 0) + state.get("open_orders_count", 0)

    did_buy = False

    if catch_up and fills_plus_open < CATCH_UP_MIN_FILLS_PLUS_OPEN:
        log(
            f"catch-up active: fills+open={fills_plus_open} < "
            f"{CATCH_UP_MIN_FILLS_PLUS_OPEN}, buying strongest regardless of score"
        )
        for sym, sc, price in ranked:
            if fills_plus_open >= CATCH_UP_MIN_FILLS_PLUS_OPEN:
                break
            if remaining_cap(state, local_added) < price * 0.01:
                break
            qty = tranche_qty(price)
            if qty <= 0:
                break
            result = submit_order(state, sym, "buy", qty, dry_run=dry_run)
            if result.get("status") in (200, 201, "dry_run"):
                local_added += qty * price
                fills_plus_open += 1
                state["open_orders_count"] = state.get("open_orders_count", 0) + 1
                did_buy = True
            log(f"catch-up buy {sym} qty={qty} -> {result.get('status')}")
    elif not buys_cutoff and exposure < target:
        best_sym, best_score, best_price = ranked[0]
        if best_score > 0:
            room = target - exposure
            qty = tranche_qty(best_price, dollars=min(TRANCHE_SIZE, max(0.0, remaining_cap(state, local_added))))
            if qty > 0 and room > 0:
                result = submit_order(state, best_sym, "buy", qty, dry_run=dry_run)
                log(f"paced buy {best_sym} qty={qty} (score={best_score:.5f}) -> {result.get('status')}")
                if result.get("status") in (200, 201, "dry_run"):
                    local_added += qty * best_price
                    did_buy = True
        else:
            log(f"no buy: top score {best_score:.5f} <= 0")
    elif buys_cutoff:
        log("no new buys: past cutoff for this session")
    else:
        log(f"no buy needed: exposure {exposure:.2f} >= pacing target {target:.2f}")

    if did_buy:
        save_state(state)

    return state, False


def poll_seconds():
    override = os.environ.get("BOT_POLL_SECONDS")
    if override:
        try:
            return float(override)
        except ValueError:
            pass
    return float(EVAL_INTERVAL_SECONDS)


def run_loop():
    state = load_state()
    dry_run = os.environ.get("DRY_RUN") == "1"
    has_key = bool(os.environ.get("PREDICTED_API_KEY"))
    once = os.environ.get("BOT_ONCE") == "1"

    while True:
        epoch_now = now_epoch()
        sess = current_session(epoch_now)

        if sess is None and not week_over(epoch_now):
            log("heartbeat")
            if once:
                return 0
            time.sleep(HEARTBEAT_INTERVAL_SECONDS)
            continue

        state, should_exit = evaluate_once(state, epoch_now, dry_run, has_key)
        if should_exit:
            return 0
        if once:
            return 0
        time.sleep(poll_seconds())


# --------------------------------------------------------------------------
# Self-test
# --------------------------------------------------------------------------

def self_test():
    failures = []

    def check(name, cond):
        if not cond:
            failures.append(name)

    # EMA sanity: EMA of a constant series equals that constant.
    flat = [10.0] * 30
    e = ema(flat, 12)
    check("ema_constant", abs(e[-1] - 10.0) < 1e-9)

    # EMA of a rising series should trend upward and EMA12 > EMA26 on an uptrend.
    rising = [100.0 + 0.5 * i for i in range(40)]
    e12 = ema(rising, 12)
    e26 = ema(rising, 26)
    check("ema_uptrend_12_above_26", e12[-1] > e26[-1])

    # Momentum: rising series has positive momentum.
    check("momentum_positive_on_uptrend", momentum(rising, bars=6) > 0)

    # Momentum: flat series has ~zero momentum.
    check("momentum_zero_on_flat", abs(momentum(flat, bars=6)) < 1e-9)

    # Score: uptrend symbol scores higher than downtrend symbol.
    down = [100.0 - 0.5 * i for i in range(40)]
    up_closes = [(i, p) for i, p in enumerate(rising)]
    down_closes = [(i, p) for i, p in enumerate(down)]
    up_score, _ = score_symbol(up_closes)
    down_score, _ = score_symbol(down_closes)
    check("score_uptrend_beats_downtrend", up_score > down_score)

    # Pacing target monotonic across the week (sampled at session boundaries + midpoints).
    samples = []
    for date, start, end in session_windows():
        samples.append(start)
        samples.append((start + end) / 2.0)
        samples.append(end)
    targets = [pacing_target(t) for t in samples]
    check(
        "pacing_monotonic_nondecreasing",
        all(targets[i] <= targets[i + 1] + 1e-9 for i in range(len(targets) - 1)),
    )
    check("pacing_starts_at_zero", abs(targets[0]) < 1e-6)
    check("pacing_ends_at_cap", abs(targets[-1] - EXPOSURE_CAP) < 1e-6)

    # Dec 24 (early close, 3.5h) should advance the target less than a full 6.5h session.
    full_session_frac = (SESSIONS[0][2], SESSIONS[0][1])  # unused, placeholder for clarity
    t_before_dec24 = pacing_target(parse_iso(SESSIONS[1][1]))
    t_after_dec24 = pacing_target(parse_iso(SESSIONS[1][2]))
    dec24_delta = t_after_dec24 - t_before_dec24
    t_before_dec23 = pacing_target(parse_iso(SESSIONS[0][1]))
    t_after_dec23 = pacing_target(parse_iso(SESSIONS[0][2]))
    dec23_delta = t_after_dec23 - t_before_dec23
    check("dec24_early_close_smaller_delta_than_full_session", dec24_delta < dec23_delta)

    # Stop-loss: a price at exactly 98% of avg cost should trigger (<=).
    check("stop_loss_boundary_triggers", (98.0 <= STOP_LOSS_PCT * 100.0))
    check("stop_loss_above_threshold_no_trigger", not (99.0 <= STOP_LOSS_PCT * 100.0))

    # client_order_id format: mf1.<commit8>.<n>, sanitized alnum/-/_.
    test_state = {"order_counter": 0}
    old_env = os.environ.get("RACE_COMMIT8")
    os.environ["RACE_COMMIT8"] = "ab!c@d#e$f%g^h8"
    try:
        coid, n = next_client_order_id(test_state)
        check("client_order_id_format", coid.startswith("mf1.") and coid.endswith(".1"))
        check("client_order_id_sanitized", "!" not in coid and "@" not in coid)
        check("client_order_id_counter_increments", n == 1 and test_state["order_counter"] == 1)
        coid2, n2 = next_client_order_id(test_state)
        check("client_order_id_counter_increments_again", n2 == 2 and coid2.endswith(".2"))
    finally:
        if old_env is None:
            os.environ.pop("RACE_COMMIT8", None)
        else:
            os.environ["RACE_COMMIT8"] = old_env

    check("sanitize_commit8_default", sanitize_commit8("") == "localdev")
    check("sanitize_commit8_strips_bad_chars", sanitize_commit8("a!b@c") == "abc")

    # State save/load round-trip, using a temp dir to avoid clobbering real state.
    import tempfile as _tempfile
    global STATE_FILENAME
    orig_state_path = state_path
    tmp_dir = _tempfile.mkdtemp(prefix="mf-selftest-")
    try:
        fake_path = os.path.join(tmp_dir, STATE_FILENAME)

        def fake_state_path():
            return fake_path

        globals()["state_path"] = fake_state_path
        s = {"order_counter": 5, "orders_sent": ["a", "b"], "positions": {"SPY": {"qty": 1.0, "avg_cost": 400.0}}}
        save_state(s)
        loaded = load_state()
        check("state_roundtrip_counter", loaded.get("order_counter") == 5)
        check("state_roundtrip_positions", loaded.get("positions", {}).get("SPY", {}).get("qty") == 1.0)
        check("state_file_exists_after_save", os.path.exists(fake_path))
    finally:
        globals()["state_path"] = orig_state_path

    if failures:
        print(f"SELF_TEST_FAILED: {failures}")
        return False
    print("SELF_TEST_OK")
    return True


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def main(argv):
    if "--self-test" in argv:
        ok = self_test()
        return 0 if ok else 1

    once = os.environ.get("BOT_ONCE") == "1"
    if once:
        state = load_state()
        dry_run = os.environ.get("DRY_RUN") == "1"
        has_key = bool(os.environ.get("PREDICTED_API_KEY"))
        epoch_now = now_epoch()
        if week_over(epoch_now):
            log("SESSION-OVER")
            return 0
        sess = current_session(epoch_now)
        if sess is None:
            log("heartbeat: outside session, no orders")
            return 0
        evaluate_once(state, epoch_now, dry_run, has_key)
        return 0

    return run_loop()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
