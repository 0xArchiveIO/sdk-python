"""Write Hyperliquid BTC hourly candles for the last 7 full UTC days to a CSV file.

    pip install oxarchive
    export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://www.0xarchive.io/signup
    python candles_to_csv.py

Fuller project with a chart and a comparison against Hyperliquid's own API:
https://github.com/0xArchiveIO/examples/tree/main/hyperliquid-candles-to-csv
"""

import csv
import os
from datetime import datetime, timedelta, timezone

from oxarchive import Client

SYMBOL, DAYS = "BTC", 7

client = Client(api_key=os.environ["OXARCHIVE_API_KEY"])

# Whole UTC days that end before today, so the window also works on a Free key.
today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
start = today - timedelta(days=DAYS)
end = today - timedelta(milliseconds=1)  # range ends are inclusive

candles, cursor = [], None
while True:
    page = client.hyperliquid.candles.history(
        SYMBOL, start=start, end=end, interval="1h", limit=10_000, cursor=cursor
    )
    candles.extend(page.data)
    if not page.has_more:
        break
    cursor = page.next_cursor

path = f"hyperliquid_{SYMBOL}_1h.csv"
with open(path, "w", newline="") as f:
    writer = csv.writer(f)
    writer.writerow(
        ["timestamp", "open", "high", "low", "close", "volume", "quote_volume", "trade_count"]
    )
    for c in candles:
        writer.writerow(
            [
                c.timestamp.isoformat(),
                c.open,
                c.high,
                c.low,
                c.close,
                c.volume,
                c.quote_volume,
                c.trade_count,
            ]
        )

print(f"Wrote {len(candles)} of {DAYS * 24} hourly {SYMBOL} candles to {path}")
print(f"Window: {start:%Y-%m-%d} 00:00 to {end:%Y-%m-%d} 23:59:59 UTC")
