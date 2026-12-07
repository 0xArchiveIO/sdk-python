"""Read the Hyperliquid BTC L4 order book at noon UTC yesterday and rank wallets near mid.

Every resting order in an L4 snapshot carries the wallet address that placed it.

    pip install oxarchive
    export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://www.0xarchive.io/signup
    python l4_order_book.py

Fuller project that tracks wallet concentration every 6 hours for 29 days:
https://github.com/0xArchiveIO/examples/tree/main/hyperliquid-l4-order-book
"""

import os
from collections import Counter
from datetime import datetime, timedelta, timezone

from oxarchive import Client

SYMBOL, BAND_BPS = "BTC", 10

client = Client(api_key=os.environ["OXARCHIVE_API_KEY"])

# Noon UTC yesterday: a past instant, so it also works on a Free key.
today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
at = today - timedelta(hours=12)

book = client.hyperliquid.l4_orderbook.get(SYMBOL, timestamp=at)
bids, asks = book["bids"], book["asks"]
print(f"{SYMBOL} L4 book at {book['timestamp']}: {len(bids):,} bids, {len(asks):,} asks")
if not bids or not asks:
    print("No two-sided midpoint at this instant")
    raise SystemExit

best_bid = max(o["price"] for o in bids)
best_ask = min(o["price"] for o in asks)
mid = (best_bid + best_ask) / 2
lo, hi = mid * (1 - BAND_BPS / 10_000), mid * (1 + BAND_BPS / 10_000)

size_by_wallet = Counter()
for order in bids + asks:
    if lo <= order["price"] <= hi:
        size_by_wallet[order["user_address"]] += order["size"]
total = sum(size_by_wallet.values())

print(
    f"Mid {mid:,.2f}; {total:,.4f} {SYMBOL} resting within {BAND_BPS} bps "
    f"from {len(size_by_wallet):,} wallets"
)
for rank, (wallet, size) in enumerate(size_by_wallet.most_common(5), 1):
    print(f"  {rank}. {wallet[:6]}...{wallet[-4:]}  {size:,.4f} {SYMBOL}  {size / total:.1%}")
