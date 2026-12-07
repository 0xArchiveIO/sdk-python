"""Rank Hyperliquid perps by funding over the trailing 90 and 180 days, hour by hour.

    pip install oxarchive
    export OXARCHIVE_API_KEY=0xa_your_api_key   # Build or above: https://0xarchive.io/pricing
    python funding_rankings.py

Needs a Build key or above: the 180-day window reaches past the most recent
30 days that Free keys read. Ranking the ten markets below measured about
2,570 pages of 1,000 rows (about 2,570 credits) in under 3 minutes.

Hyperliquid pays funding every hour, at one eighth of its 8-hour formula rate,
and funding_rate is that hourly rate: 0.0000125 is 0.00125% an hour. Multiply
by 8,760 (24 x 365) for simple APR. The 8-hour formula (x 3 x 365) gives one
eighth of the right APR, for negative rates too. Field reference:
https://docs.0xarchive.io/rest-api/funding

The archive records Hyperliquid's funding rate about once a minute. For each
hourly settlement the script takes the last rate recorded in the 3 minutes
before it. A market with any settlement hour that has no such rate is
withheld from that window, not ranked. Simple APR and compounded yield
(annualized, each hourly payment reinvested) are separate columns, both
funding only, without price moves or fees; the ranking uses simple APR.

test_funding_rankings.py checks this math with no API key or network calls:
    pip install pytest && pytest test_funding_rankings.py

Fuller project that ranks 25 markets and charts funding against open interest:
https://github.com/0xArchiveIO/examples/tree/main/hyperliquid-funding-rate-history
"""

import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal

SYMBOLS = ["BTC", "ETH", "SOL", "HYPE", "XRP", "DOGE", "SUI", "ENA", "FARTCOIN", "kPEPE"]
WINDOWS = [90, 180]  # days

HOUR = timedelta(hours=1)
HOURS_PER_YEAR = 24 * 365  # one settlement every hour
LOOKBACK = timedelta(minutes=3)


def rates_at_settlements(observations, start, end):
    """One rate per settlement hour in (start, end]: the last one recorded in LOOKBACK before it.

    observations are (timestamp, rate) pairs. A rate recorded exactly at the
    hour is left out of that hour. An hour with no rate in its LOOKBACK is
    None; nothing is filled in or carried forward.
    """
    observations = sorted(observations, key=lambda pair: pair[0])
    rates, i, last = [], 0, None
    hour = start + HOUR
    while hour <= end:
        while i < len(observations) and observations[i][0] < hour:
            last = observations[i]
            i += 1
        rates.append(last[1] if last and hour - last[0] <= LOOKBACK else None)
        hour += HOUR
    return rates


def window_stats(hourly_rates):
    """Simple APR and compounded annual yield from a complete run of hourly rates."""
    if not hourly_rates or any(rate is None for rate in hourly_rates):
        raise ValueError("every settlement hour in the window needs a rate")
    n = len(hourly_rates)
    growth = Decimal(1)
    for rate in hourly_rates:
        growth *= 1 + rate
    mean = sum(hourly_rates, Decimal(0)) / n
    return {
        "hours": n,
        "simple_apr": mean * HOURS_PER_YEAR,  # mean hourly rate x 8,760
        # Product of the hourly funding factors, annualized: each payment reinvested.
        "compounded": growth ** (Decimal(HOURS_PER_YEAR) / n) - 1,
        "positive_hours": sum(rate > 0 for rate in hourly_rates),
    }


def rank(rates_by_symbol, days):
    """Markets ranked by simple APR over the last `days`, and the markets withheld."""
    ranked, withheld = [], {}
    for symbol, rates in rates_by_symbol.items():
        window = rates[-days * 24 :]
        missing = (days * 24 - len(window)) + sum(rate is None for rate in window)
        if missing:
            withheld[symbol] = missing
        else:
            ranked.append((symbol, window_stats(window)))
    ranked.sort(key=lambda item: item[1]["simple_apr"], reverse=True)
    return ranked, withheld


def fetch_observations(client, symbol, start, end):
    """Every recorded funding rate for one market in [start, end]."""
    observations, cursor, seen = [], None, set()
    while True:
        page = client.hyperliquid.funding.history(
            symbol, start=start, end=end, limit=1000, cursor=cursor
        )
        observations.extend((r.timestamp, Decimal(r.funding_rate)) for r in page.data)
        if not page.has_more:
            return observations
        cursor = page.next_cursor
        if cursor is None or cursor in seen:
            raise RuntimeError(f"{symbol}: has_more without a new cursor")
        seen.add(cursor)


def main():
    from oxarchive import Client, OxArchiveError

    client = Client(api_key=os.environ["OXARCHIVE_API_KEY"])

    # Whole UTC days ending at 00:00 UTC today, which is the last settlement.
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    first = today - timedelta(days=max(WINDOWS))

    rates_by_symbol = {}
    for symbol in SYMBOLS:
        try:
            observations = fetch_observations(
                client,
                symbol,
                first,
                today - timedelta(milliseconds=1),  # ends are inclusive
            )
        except OxArchiveError as error:
            if error.error_code == "historical_depth_exceeded":
                raise SystemExit(
                    f"{max(WINDOWS)} days of history needs a Build key or above: "
                    "https://0xarchive.io/pricing"
                )
            raise
        rates_by_symbol[symbol] = rates_at_settlements(observations, first, today)
        print(f"{symbol}: {len(observations):,} recorded rates")

    for days in WINDOWS:
        start = today - timedelta(days=days)
        print(
            f"\nTrailing {days} days: {days * 24:,} settlement hours, "
            f"after {start:%Y-%m-%d} 00:00 through {today:%Y-%m-%d} 00:00 UTC"
        )
        print("Each hour's rate: the last one recorded in the 3 minutes before it.")
        print("Positive rate: longs pay shorts. Simple APR = mean hourly rate x 8,760.")
        ranked, withheld = rank(rates_by_symbol, days)
        header = f"{'Market':<10}{'Simple APR':>12}{'Compounded yield':>18}{'Positive hours':>17}"
        print("     " + header)
        for n, (symbol, s) in enumerate(ranked, 1):
            print(
                f"{n:>3}. {symbol:<10}{s['simple_apr']:>+12.2%}{s['compounded']:>+18.2%}"
                f"{s['positive_hours']:>8,} of {s['hours']:,}"
            )
        if withheld:
            print(
                "Withheld, settlement hours with no rate in the 3 minutes before: "
                + ", ".join(f"{symbol} ({n:,})" for symbol, n in withheld.items())
            )


if __name__ == "__main__":
    main()
