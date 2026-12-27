"""Quiet Book: cash-funded YES momentum with a small inventory rebalance."""

from decimal import Decimal, ROUND_DOWN
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
import os
import re
import sys
import time
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$", re.IGNORECASE)
ASSET_CLASS = "prediction"
TIME_IN_FORCE = "gtc"
USER_AGENT = "predicted-predictions-week-01-quiet-book"
SIGNAL_THRESHOLD = 0.004
PICKS = 8
TRADED_SUFFIX = "_YES.POLYMARKET"
PICK_MIN_PRICE = 0.15
PICK_MAX_PRICE = 0.85
PICK_MAX_SPREAD = 0.05
MIN_DAYS_TO_END = 8
DAY_SEC = 86_400
MARKETS_READ = 500
LOOKUP_SEC = 900
REJECT_SEC = 6 * 3600


def required_env(*names: str) -> str:
    for name in names:
        val = os.environ.get(name, "").strip()
        if val:
            return val
    raise RuntimeError(f"Missing required environment variable: {' or '.join(names)}")


def api_json(base_url: str, api_key: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}{path}"
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    method = "GET" if payload is None else "POST"
    req = Request(
        url,
        data=data,
        method=method,
        headers={
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    try:
        with urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        try:
            body = exc.read(1200).decode("utf-8", errors="replace")[:300]
        except OSError:
            body = "<unreadable response>"
        raise RuntimeError(f"HTTP {exc.code} {path}: {body}") from exc


def fetch_json(url: str, payload: Any = None) -> Any:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": USER_AGENT}
    with urlopen(Request(url, data=data, headers=headers), timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def compute_signal(closes: list[float]) -> int | None:
    if len(closes) < 12:
        return None
    fast = sum(closes[-4:]) / 4.0
    slow = sum(closes[-12:]) / 12.0
    if slow <= 0.0:
        return 0
    diff = (fast - slow) / slow
    if diff > SIGNAL_THRESHOLD:
        return 1
    if diff < -SIGNAL_THRESHOLD:
        return -1
    return 0


@dataclass
class BotState:
    base_url: str
    api_key: str = field(repr=False)
    commit8: str
    poll_sec: int
    picks: list[str] = field(default_factory=list)
    next_pick: float = 0
    tokens: dict[str, str] = field(default_factory=dict)
    next_lookup: float = 0
    history: dict[str, deque[float]] = field(default_factory=dict)
    priced_at: dict[str, float] = field(default_factory=dict)
    seq: int = 0
    rejected: dict[str, float] = field(default_factory=dict)


@dataclass
class Contract:
    symbol: str
    token: str
    volume: float
    ends_at: float


def contract_symbol(slug: str, side: str, token: str) -> str:
    """predicted.gg's symbol for one side of a Polymarket market, made from the market's slug the way predicted.gg makes it.

    Its API does not send the token id Polymarket prices a contract by, so the bot finds the contract by this name.
    """
    suffix = f"_{side}.POLYMARKET"
    name = re.sub(r"[^A-Z0-9]+", "_", slug.upper()).strip("_")
    room = 64 - len(suffix)
    if len(name) > room:
        digest = hashlib.sha256(f"{name}:{token}".encode("utf-8")).hexdigest()[:8].upper()
        name = f"{name[: room - 9].rstrip('_')}_{digest}"
    return name + suffix


def find_contracts(symbols: list[str]) -> dict[str, Contract]:
    """Looks the symbols up among Polymarket's markets, the most traded of the last 24 hours first."""
    wanted = set(symbols)
    found: dict[str, Contract] = {}
    for offset in range(0, MARKETS_READ, 100):
        markets = fetch_json(
            "https://gamma-api.polymarket.com/markets?active=true&closed=false"
            f"&order=volume24hr&ascending=false&limit=100&offset={offset}"
        )
        for market in markets:
            tokens = market.get("positionIds" if market.get("version") == "v2" else "clobTokenIds") or []
            if isinstance(tokens, str):  # Gamma sends some lists as arrays and some as a string of JSON.
                tokens = json.loads(tokens)
            if not market.get("slug") or len(tokens) != 2:
                continue
            for side, token in zip(("YES", "NO"), tokens):
                symbol = contract_symbol(market["slug"], side, token)
                if symbol in wanted:
                    ends_at = datetime.fromisoformat(market["endDate"]).timestamp() if market.get("endDate") else 0.0
                    found[symbol] = Contract(symbol, token, float(market.get("volume24hr") or 0.0), ends_at)
        if len(markets) < 100 or len(found) == len(wanted):
            break
    return found


def fetch_books(tokens: list[str]) -> dict[str, tuple[float, float]]:
    """The best bid and ask of every token on Polymarket's order book, in one call; a token with one side missing is left out."""
    if not tokens:
        return {}
    books: dict[str, tuple[float, float]] = {}
    for doc in fetch_json("https://clob.polymarket.com/books", [{"token_id": t} for t in tokens]):
        bids = [float(level["price"]) for level in doc.get("bids") or []]
        asks = [float(level["price"]) for level in doc.get("asks") or []]
        if bids and asks:
            books[doc["asset_id"]] = (max(bids), min(asks))
    return books


def fetch_public_prices(state: BotState, symbols: list[str]) -> dict[str, float]:
    """The public price source: the middle of the best bid and ask on Polymarket's order book, in one call for every contract."""
    unknown = [s for s in symbols if s not in state.tokens]
    if unknown and time.time() >= state.next_lookup:
        state.tokens.update({s: c.token for s, c in find_contracts(unknown).items()})
        state.next_lookup = time.time() + LOOKUP_SEC
    books = fetch_books([state.tokens[s] for s in symbols if s in state.tokens])
    prices = {}
    for symbol in symbols:
        token = state.tokens.get(symbol)
        if token in books:
            bid, ask = books[token]
            if 0 < bid <= ask < 1 and ask - bid <= PICK_MAX_SPREAD:
                prices[symbol] = (bid + ask) / 2.0
    return prices


def pick_contracts(state: BotState) -> list[str]:
    """The contracts to trade: open YES contracts, the most traded first, priced in the middle range, with a tight book and an end after the race."""
    listed: list[str] = []
    now = time.time()
    cursor = ""
    while True:
        path = "/v1/instruments?asset_class=prediction&resolution_status=open&limit=500"
        page = api_json(state.base_url, state.api_key, f"{path}&cursor={quote(cursor, safe='')}" if cursor else path)
        listed += [
            i["symbol"]
            for i in page["items"]
            if i["tradable"] and not i.get("close_only") and i["symbol"].endswith(TRADED_SUFFIX)
            and state.rejected.get(i["symbol"], 0) <= now
        ]
        cursor = page.get("next_cursor") if page["has_more"] else ""
        if not cursor:
            break
    if not listed:
        return []
    ends_after = time.time() + MIN_DAYS_TO_END * DAY_SEC
    contracts = [c for c in find_contracts(listed).values() if c.ends_at > ends_after]
    contracts.sort(key=lambda c: c.volume, reverse=True)
    books = fetch_books([c.token for c in contracts])
    picks: list[Contract] = []
    for contract in contracts:
        if contract.token not in books:
            continue
        bid, ask = books[contract.token]
        if PICK_MIN_PRICE <= (bid + ask) / 2.0 <= PICK_MAX_PRICE and ask - bid <= PICK_MAX_SPREAD:
            picks.append(contract)
    picks = picks[:PICKS]
    state.tokens.update({c.symbol: c.token for c in picks})
    return [c.symbol for c in picks]


def log(message: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {message}", flush=True)


def submit(state: BotState, symbol: str, side: str, amount: Decimal) -> None:
    if not symbol.endswith(TRADED_SUFFIX) or side not in ("buy", "sell") or amount <= 0:
        raise ValueError("Invalid order")
    state.seq = max(state.seq + 1, time.time_ns())
    tag = f"mf1.{state.commit8}.{state.seq}"
    size = "notional" if side == "buy" else "qty"
    order = {
        "client_order_id": tag,
        "symbol": symbol,
        "asset_class": ASSET_CLASS,
        "side": side,
        "type": "market",
        size: format(amount, "f"),
        "time_in_force": TIME_IN_FORCE,
    }
    log(f"{tag} {side} {symbol} {size}={amount}")
    result = api_json(state.base_url, state.api_key, "/v1/orders", order)
    log(f"{tag} status={(result.get('order') or {}).get('status', 'accepted')}")


def try_submit(state: BotState, symbol: str, side: str, amount: Decimal) -> bool:
    try:
        submit(state, symbol, side, amount)
        return True
    except (RuntimeError, OSError, ValueError) as exc:
        error = exc.__cause__ if isinstance(exc, RuntimeError) else exc
        if isinstance(error, HTTPError) and error.code == 422:
            state.rejected[symbol] = time.time() + REJECT_SEC
            log(f"{symbol} {side} rejected: {exc}; buys blocked for 6 hours")
        else:
            log(f"{symbol} order unconfirmed: {exc}; no retry this tick")
        return False


def run_step(state: BotState) -> None:
    account = api_json(state.base_url, state.api_key, "/v1/account")
    equity = Decimal(str(account["equity"]))
    if not equity.is_finite() or equity <= 0:
        raise ValueError("Invalid equity")
    snapshot = api_json(state.base_url, state.api_key, "/v1/positions")
    if snapshot.get("has_more"):
        raise ValueError("Incomplete positions")
    held = {}
    for item in snapshot["items"]:
        symbol = item["symbol"]
        if symbol.endswith(TRADED_SUFFIX) and item.get("asset_class", ASSET_CLASS) == ASSET_CLASS:
            qty = Decimal(str(item["qty"]))
            if not qty.is_finite() or qty < 0:
                raise ValueError("Invalid YES inventory")
            if qty:
                held[symbol] = held.get(symbol, 0) + qty

    if time.time() >= state.next_pick:
        state.picks = pick_contracts(state)
        state.next_pick = time.time() + DAY_SEC if state.picks else 0
        log(f"Daily picks: {', '.join(state.picks) or 'none'}")
    if not state.picks and not held:
        log("No picks; skipping orders this tick")
        return
    symbols = list(dict.fromkeys([*state.picks, *held]))
    prices = fetch_public_prices(state, symbols)
    cap = equity * Decimal('0.02')
    target = cap / 2
    activity = Decimal('25.00')
    candidates = []
    orders = {}
    now = time.time()
    for symbol, mid in prices.items():
        if not symbol.endswith(TRADED_SUFFIX) or not 0 < mid < 1:
            continue
        history = state.history.setdefault(symbol, deque(maxlen=12))
        if now - state.priced_at.get(symbol, 0) > 4 * state.poll_sec:
            history.clear()
        history.append(mid)
        state.priced_at[symbol] = now
        signal = compute_signal(list(history))
        price = Decimal(str(mid))
        qty = held.get(symbol, Decimal(0))
        value = qty * price
        eligible = symbol in state.picks and PICK_MIN_PRICE <= mid <= PICK_MAX_PRICE
        if qty and (not eligible or signal == -1 or value > cap):
            orders[symbol] = ("sell", qty)
        elif eligible and signal != -1:
            can_buy = state.rejected.get(symbol, 0) <= now
            if value >= target and value >= activity:
                trim = (activity / price).quantize(Decimal('0.01'), rounding=ROUND_DOWN)
                candidates.append((value, symbol, "sell", trim))
            elif can_buy and cap - value >= activity:
                candidates.append((value, symbol, "buy", activity))
            gap = (target - value).quantize(Decimal('0.01'), rounding=ROUND_DOWN)
            if can_buy and signal == 1 and gap >= activity:
                orders[symbol] = ("buy", gap)

    for _, symbol, side, amount in sorted(candidates):
        orders.pop(symbol, None)
        if try_submit(state, symbol, side, amount):
            break
    else:
        log("No successful $25 rebalance")
    for symbol, (side, amount) in orders.items():
        try_submit(state, symbol, side, amount)


def main() -> None:
    commit = required_env("RACE_COMMIT8").lower()
    if not COMMIT8_RE.fullmatch(commit):
        raise ValueError("RACE_COMMIT8 must contain eight hex digits")
    state = BotState(
        os.getenv("PREDICTED_API_URL") or os.getenv("CT_API_URL") or "https://api.predicted.gg",
        required_env("CT_API_KEY"), commit, max(300, int(os.getenv("POLL_INTERVAL_SEC", "300"))),
    )
    log(f"Quiet Book: prediction only, commit={commit}, poll={state.poll_sec}s")
    while True:
        try:
            run_step(state)
        except Exception as exc:
            log(f"Cycle failed: {exc}")
        if os.getenv("ONCE") == "1":
            return
        time.sleep(state.poll_sec)


if __name__ == "__main__":
    main()
