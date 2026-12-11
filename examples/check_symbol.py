"""Check a symbol and one recorded trade before running a backtest.

    pip install oxarchive
    export OXARCHIVE_API_KEY=0xa_your_api_key
    python examples/check_symbol.py hyperliquid BTC
    python examples/check_symbol.py lighter BTC --start 2026-12-09 --end 2026-12-10

Hyperliquid means core perps; Lighter means mainnet. The default is yesterday,
UTC. Use the exact spelling in the current catalog (for example, kPEPE).
Windows are [start, end). ISO dates and times without offsets are UTC.
For Lighter, finalized_through is the last finalized millisecond. For this
existence check, any valid recorded history type qualifies.
One trade verifies existence, not completeness of the trade history.

Exit codes: 0 verified, 1 input or API error, 2 not found,
3 no trades in a fully checked window, 4 incomplete coverage with no trade found.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from copy import copy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from difflib import get_close_matches
from types import SimpleNamespace
from typing import Any, Literal, Optional, Union, cast

from oxarchive import Client, OxArchiveError
from oxarchive.http import HttpClient
from oxarchive.resources.trades import TradesResource
from oxarchive.types import Instrument, LighterInstrument, Trade

MILLISECOND = timedelta(milliseconds=1)
VENUES = ("hyperliquid", "lighter")
SIGNUP_URL = (
    "https://www.0xarchive.io/signup?utm_source=github&utm_medium=sdk-python"
    "&utm_campaign=check-symbol"
)


@dataclass
class Result:
    """No trades is a full-window negative; incomplete is not."""

    status: Literal["verified", "not_found", "no_trades", "incomplete"]
    instrument: Optional[Union[Instrument, LighterInstrument]] = None
    trade_timestamp: Optional[datetime] = None
    trade_price: Optional[str] = None
    finalized_through: Optional[datetime] = None
    suggestions: list[str] = field(default_factory=list)


class CheckError(Exception):
    """A problem the check can report without exposing API payloads."""


def utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def ceil_to_ms(value: datetime) -> datetime:
    # The wire uses integer milliseconds. Round both boundaries up to keep
    # precisely the millisecond ticks in [start, end).
    return value + timedelta(microseconds=(-value.microsecond) % 1000)


def positive_decimal(value: str) -> bool:
    if not isinstance(value, str):
        return False
    try:
        number = Decimal(value)
    except InvalidOperation:
        return False
    return number.is_finite() and number > 0


def strict_trade_resource(trades: TradesResource) -> TradesResource:
    # The SDK can coerce JSON integers to booleans before exposing Trade.
    # Wrap only this resource's GET, without modifying a caller-owned client.
    def get(path: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        body = trades._http.get(path, params=params)
        if any(
            not isinstance(row, dict) or type(row.get("crossed")) is not bool
            for row in body["data"]
        ):
            raise CheckError("The API returned an invalid trade leg.")
        return body

    resource = copy(trades)
    resource._http = cast(HttpClient, SimpleNamespace(get=get))
    return resource


def single_trade(
    rows: list[Trade], symbol: str, wire_start: datetime, wire_end: datetime
) -> Optional[Trade]:
    """Accept a single leg or a consistent two-leg record of one trade."""
    if len(rows) > 2:
        raise CheckError("The API returned more than one trade for limit=1.")
    for row in rows:
        if row.coin != symbol:
            raise CheckError("The API returned a trade for a different symbol.")
        timestamp = row.timestamp
        if not (
            type(row.trade_id) is int
            and type(row.crossed) is bool
            and isinstance(timestamp, datetime)
            and timestamp.utcoffset() is not None
            and timestamp.microsecond % 1000 == 0
            and row.side in ("A", "B")
            and positive_decimal(row.price)
            and positive_decimal(row.size)
        ):
            raise CheckError("The API returned an invalid trade leg.")
        if not wire_start <= timestamp <= wire_end:
            raise CheckError(
                "The API returned a trade outside the requested wire bounds."
            )
    if len(rows) == 2:
        left, right = rows
        if not (
            left.trade_id == right.trade_id
            and {left.side, right.side} == {"A", "B"}
            and {left.crossed, right.crossed} == {True, False}
            and (left.timestamp, left.price, left.size)
            == (right.timestamp, right.price, right.size)
        ):
            raise CheckError("The API returned inconsistent legs for limit=1.")
    return rows[0] if rows else None


def check_symbol(
    client: Client, venue: str, symbol: str, start: datetime, end: datetime
) -> Result:
    """Require a literal catalog match and one recorded trade in [start, end)."""
    start, end = utc(start), utc(end)
    if start >= end:
        raise CheckError("Start must be before end.")
    wire_start, wire_end = ceil_to_ms(start), ceil_to_ms(end) - MILLISECOND
    if wire_start > wire_end:
        raise CheckError("The window must contain at least one millisecond tick.")

    catalog: list[tuple[str, Union[Instrument, LighterInstrument]]]
    if venue == "hyperliquid":
        catalog = [
            (entry.name, entry) for entry in client.hyperliquid.instruments.list()
        ]
        trades = client.hyperliquid.trades
    elif venue == "lighter":
        catalog = [(entry.symbol, entry) for entry in client.lighter.instruments.list()]
        trades = client.lighter.trades
    else:
        raise CheckError("Venue must be hyperliquid or lighter.")
    matches = [entry for name, entry in catalog if name == symbol]
    if len(matches) > 1:
        raise CheckError("ambiguous")
    if not matches:
        names = list(dict.fromkeys(name for name, _ in catalog))
        folded = symbol.casefold()
        suggestions = [name for name in names if name.casefold() == folded][:3]
        if len(suggestions) < 3:
            alternatives = [name for name in names if name not in suggestions]
            suggestions += get_close_matches(
                symbol, alternatives, n=3 - len(suggestions), cutoff=0.75
            )
        return Result("not_found", suggestions=suggestions)
    instrument = matches[0]

    if isinstance(trades, TradesResource):
        trades = strict_trade_resource(trades)
    page = trades.history(symbol, start=wire_start, end=wire_end, limit=1)
    watermark = None
    if venue == "lighter":
        watermark = page.meta.finalized_through if page.meta else None
        if watermark is None:
            raise CheckError("Lighter did not return its finalization watermark.")
    fully_checked = watermark is None or wire_end <= watermark

    cursors = set()
    while True:
        trade = single_trade(page.data, symbol, wire_start, wire_end)
        # Every wire tick is in [start, end). Only finalized Lighter ticks qualify.
        if trade is not None and (watermark is None or trade.timestamp <= watermark):
            return Result(
                "verified", instrument, trade.timestamp, trade.price, watermark
            )
        cursor = page.next_cursor
        if page.has_more:
            if not cursor or not cursor.strip() or cursor in cursors:
                raise CheckError("The API reported more trades without a new cursor.")
        elif cursor:
            raise CheckError("The API returned a next cursor without more trades.")
        if not page.has_more or (watermark is not None and wire_start > watermark):
            return Result(
                "no_trades" if fully_checked else "incomplete",
                instrument,
                finalized_through=watermark,
            )
        # An empty or unfinalized page with a cursor does not prove absence.
        assert cursor is not None
        cursors.add(cursor)
        page = trades.history(
            symbol, start=wire_start, end=wire_end, limit=1, cursor=cursor
        )


def parse_iso(value: str) -> datetime:
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    if re.search(r"[.,]\d{4,}", value):
        raise argparse.ArgumentTypeError(
            "use millisecond precision (at most 3 fractional digits)"
        )
    try:
        return utc(datetime.fromisoformat(value))
    except (ValueError, OverflowError):
        raise argparse.ArgumentTypeError("expected an ISO date or timestamp") from None


def api_message(error: OxArchiveError) -> str:
    if error.error_code == "insufficient_credits" or error.code == 402:
        return "The API key has insufficient credits."
    if error.code == 0:
        return "Could not reach the 0xArchive API."
    if error.code == 401:
        return "API authentication failed. Check OXARCHIVE_API_KEY."
    if error.code == 403 or error.error_code == "historical_depth_exceeded":
        return "The API key or plan does not allow this request or history window."
    if error.code == 429:
        delay = error.details.get("retry_after")
        if type(delay) is int and delay >= 0:
            return f"Rate limit reached. Wait at least {delay} seconds before retrying."
        return "API rate limit reached. Follow Retry-After before retrying."
    return f"The 0xArchive API could not complete the check (HTTP {error.code})."


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check a symbol and one recorded trade before a backtest."
    )
    parser.add_argument("venue", choices=VENUES)
    parser.add_argument("symbol", help="exact spelling in the venue catalog")
    parser.add_argument("--start", type=parse_iso, help="inclusive ISO start (UTC)")
    parser.add_argument("--end", type=parse_iso, help="exclusive ISO end (UTC)")
    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        return 0 if error.code == 0 else 1

    key = os.getenv("OXARCHIVE_API_KEY")
    if not key:
        print(f"Set OXARCHIVE_API_KEY. Get a key at {SIGNUP_URL}", file=sys.stderr)
        return 1

    now = datetime.now(timezone.utc)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = args.start if args.start is not None else today - timedelta(days=1)
    end = args.end if args.end is not None else today
    try:
        with Client(api_key=key) as client:
            result = check_symbol(client, args.venue, args.symbol, start, end)
    except OxArchiveError as error:
        print(api_message(error), file=sys.stderr)
        return 1
    except CheckError as error:
        print(error, file=sys.stderr)
        return 1
    except (KeyError, TypeError, ValueError):
        print("Could not interpret the API response.", file=sys.stderr)
        return 1

    label = f"{args.venue} {args.symbol}"
    if result.status == "not_found":
        print(f"{args.symbol} not found in the current {args.venue} catalog.")
        print("Delisted markets may be missing from the current catalog.")
        if result.suggestions:
            print(
                "Listed symbols with a similar spelling: "
                + ", ".join(result.suggestions)
            )
        return 2

    entry = result.instrument
    assert entry is not None
    if isinstance(entry, LighterInstrument):
        catalog_info = f"market ID {entry.market_id}, status {entry.status}"
    else:
        leverage = f", max leverage {entry.max_leverage}x" if entry.max_leverage else ""
        catalog_info = f"active: {entry.is_active}{leverage}"
    listed = f"{label}: listed ({catalog_info})"

    print(f"Window: [{start.isoformat()}, {end.isoformat()})")
    watermark = result.finalized_through
    if watermark is not None and ceil_to_ms(end) - MILLISECOND > watermark:
        print(
            f"The requested window extends past finalized_through ({watermark.isoformat()})."
        )
        if ceil_to_ms(start) > watermark:
            print(f"{listed}; incomplete: none of the requested window is finalized.")
        else:
            checked_end = watermark + MILLISECOND
            print(f"Checked range: [{start.isoformat()}, {checked_end.isoformat()}).")
            if result.status == "incomplete":
                print(f"{listed}; incomplete: no trades recorded in the checked range.")
    if result.status == "incomplete":
        return 4
    if result.status == "no_trades":
        print(
            f"{listed}, but no trades recorded between "
            f"{start.isoformat()} and {end.isoformat()} (end excluded)."
        )
        return 3

    print(f"{label}: verified ({catalog_info}).")
    assert result.trade_timestamp is not None
    print(
        f"First trade returned: {result.trade_timestamp.isoformat()}, "
        f"price {result.trade_price}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
