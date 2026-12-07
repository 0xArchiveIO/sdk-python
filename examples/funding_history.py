"""Hourly Hyperliquid BTC funding for the last 7 full UTC days: average, range and sign.

    pip install oxarchive
    export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://www.0xarchive.io/signup
    python funding_history.py

Fuller project that ranks 25 markets and charts funding against open interest:
https://github.com/0xArchiveIO/examples/tree/main/hyperliquid-funding-rate-history
"""

import os
from datetime import datetime, timedelta, timezone

from oxarchive import Client

SYMBOL, DAYS = "BTC", 7

client = Client(api_key=os.environ["OXARCHIVE_API_KEY"])

# Whole UTC days that end before today, so the window also works on a Free key.
today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
start = today - timedelta(days=DAYS)
end = today - timedelta(milliseconds=1)  # range ends are inclusive

rates, cursor = [], None
while True:
    page = client.hyperliquid.funding.history(
        SYMBOL, start=start, end=end, interval="1h", limit=1000, cursor=cursor
    )
    rates.extend(page.data)
    if not page.has_more:
        break
    cursor = page.next_cursor

if not rates:
    print(f"{SYMBOL} funding: 0 hourly rows, {start:%Y-%m-%d} to {end:%Y-%m-%d} UTC")
    raise SystemExit

values = [float(r.funding_rate) for r in rates]
mean = sum(values) / len(values)
high = max(rates, key=lambda r: float(r.funding_rate))
low = min(rates, key=lambda r: float(r.funding_rate))

print(f"{SYMBOL} funding, {len(values)} hourly rows, {start:%Y-%m-%d} to {end:%Y-%m-%d} UTC")
print(f"Average: {mean * 100:.5f}% per hour, {mean * 24 * 365 * 100:+.2f}% annualized (x 24 x 365)")
print(f"Positive in {sum(v > 0 for v in values)} of {len(values)} hours")
print(f"Highest: {float(high.funding_rate) * 100:.5f}% at {high.timestamp:%Y-%m-%d %H:%M} UTC")
print(f"Lowest:  {float(low.funding_rate) * 100:.5f}% at {low.timestamp:%Y-%m-%d %H:%M} UTC")
