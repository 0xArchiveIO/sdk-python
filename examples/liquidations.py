"""Every Hyperliquid BTC liquidation fill from yesterday (UTC), split into longs and shorts.

    pip install oxarchive
    export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://www.0xarchive.io/signup
    python liquidations.py

Fuller project that finds liquidation cascades across four markets over 29 days:
https://github.com/0xArchiveIO/examples/tree/main/hyperliquid-liquidation-data
"""

import os
from datetime import datetime, timedelta, timezone

from oxarchive import Client

SYMBOL = "BTC"

client = Client(api_key=os.environ["OXARCHIVE_API_KEY"])

# Yesterday as one whole UTC day, so the window also works on a Free key.
today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
start = today - timedelta(days=1)
end = today - timedelta(milliseconds=1)  # range ends are inclusive

fills, cursor = [], None
while True:
    page = client.hyperliquid.liquidations.history(
        SYMBOL, start=start, end=end, limit=1000, cursor=cursor
    )
    fills.extend(page.data)
    if not page.has_more:
        break
    cursor = page.next_cursor

# side "A" is a sell-side fill (a long was liquidated); "B" is a buy-side fill (a short).
notional = {"A": 0.0, "B": 0.0}
for f in fills:
    notional[f.side] += float(f.price) * float(f.size)
largest = max(fills, key=lambda f: float(f.price) * float(f.size), default=None)

print(f"{SYMBOL} liquidation fills on {start:%Y-%m-%d} UTC: {len(fills):,}")
print(f"Longs liquidated:  ${notional['A']:,.0f}")
print(f"Shorts liquidated: ${notional['B']:,.0f}")
if largest:
    side = "long" if largest.side == "A" else "short"
    print(
        f"Largest fill: ${float(largest.price) * float(largest.size):,.0f} ({side}) "
        f"at {largest.timestamp:%H:%M:%S} UTC"
    )
