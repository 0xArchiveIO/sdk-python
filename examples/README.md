# Python examples

Short scripts for the [0xArchive Python SDK](https://pypi.org/project/oxarchive/), one job each. Copy a single script or follow the Riskfolio-Lib walkthrough below. Most link to a fuller project in [0xArchiveIO/examples](https://github.com/0xArchiveIO/examples) with charts and saved output.

- [`candles_to_csv.py`](candles_to_csv.py): Hourly BTC candles for the last 7 full UTC days, written to a CSV file. Fuller project: [Hyperliquid OHLCV candles to CSV](https://github.com/0xArchiveIO/examples/tree/main/hyperliquid-candles-to-csv).
- [`check_symbol.py`](check_symbol.py): Checks a symbol before a backtest. It requires an exact match in the current Hyperliquid or Lighter catalog, then at least one recorded trade in the backtest window, and never swaps in a similar symbol. [Example output](#check-a-symbol-before-a-backtest) below.
- [`funding_history.py`](funding_history.py): Hourly BTC funding for the last 7 full UTC days: the average, the annualized rate, the highest and lowest hour, and how many hours were positive. Fuller project: [Hyperliquid funding rate history and open interest](https://github.com/0xArchiveIO/examples/tree/main/hyperliquid-funding-rate-history).
- [`funding_rankings.py`](funding_rankings.py): Ten perps ranked by funding over the trailing 90 and 180 days, with simple APR and compounded yield in separate columns. Needs Build or above; a run costs about 2,570 credits. [Its test](test_funding_rankings.py) fails if an hourly rate is annualized as an 8-hour rate. Fuller project: [Hyperliquid funding rate history and open interest](https://github.com/0xArchiveIO/examples/tree/main/hyperliquid-funding-rate-history).
- [`l4_order_book.py`](l4_order_book.py): The BTC L4 order book at noon UTC yesterday, where every resting order carries its wallet address: the five wallets resting the most size within 10 bps of mid. Fuller project: [Hyperliquid L4 order book data with wallet addresses](https://github.com/0xArchiveIO/examples/tree/main/hyperliquid-l4-order-book).
- [`liquidations.py`](liquidations.py): Every BTC liquidation fill from yesterday (UTC): the count, the notional of longs and of shorts liquidated, and the largest fill. Fuller project: [Historical Hyperliquid liquidation data and cascade detection](https://github.com/0xArchiveIO/examples/tree/main/hyperliquid-liquidation-data).
- [BTC and ETH portfolio risk with Riskfolio-Lib](riskfolio-longer-history/): Compare one week with 90 days of Hyperliquid and Lighter perpetuals. Both optimizations favored BTC on each venue. Requires Python 3.11+ and Build or above.

## Run one

For the single-file scripts, start at the root of a clone of this repository:

```bash
pip install oxarchive
export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://www.0xarchive.io/signup
python examples/candles_to_csv.py
```

The candle, funding history, L4, liquidation and symbol-check scripts read whole UTC days that end before today, or a past instant, so they run on a Free key; `funding_rankings.py` and the Riskfolio-Lib walkthrough need Build or above. Free keys read the most recent 30 days, measured to the second, and after an account's first 30 days they cannot read today (UTC). On Free, set `DAYS` in the candles and funding scripts to 29 at most; Build and above read the full retained archive.

Change `SYMBOL` at the top of a script to read another Hyperliquid perp. `check_symbol.py` takes the venue and symbol on the command line instead.

## Check a symbol before a backtest

`check_symbol.py` checks a symbol and a window before a backtest runs: it requires an exact match in the venue's current Hyperliquid or Lighter catalog, then at least one recorded trade in the window. On December 11, 2026 it rejected `BTC-PERP`, a ticker that is not in either catalog, and confirmed `BTC` with a trade at 00:00:00.519 UTC on December 10. An invented ticker stops at the catalog; a window with no trades stops at the trade read. A real but wrong listed symbol still passes, so pass the market you mean. The recorded runs:

```text
$ python examples/check_symbol.py hyperliquid BTC-PERP
BTC-PERP not found in the current hyperliquid catalog.
Delisted markets may be missing from the current catalog.
(exit code 2)

$ python examples/check_symbol.py hyperliquid KPEPE
KPEPE not found in the current hyperliquid catalog.
Delisted markets may be missing from the current catalog.
Listed symbols with a similar spelling: kPEPE
(exit code 2)

$ python examples/check_symbol.py lighter 1000TOSHI --start 2026-12-09 --end 2026-12-10
Window: [2026-12-09T00:00:00+00:00, 2026-12-10T00:00:00+00:00)
lighter 1000TOSHI: listed (market ID 81, status inactive), but no trades recorded between 2026-12-09T00:00:00+00:00 and 2026-12-10T00:00:00+00:00 (end excluded).
(exit code 3)

$ python examples/check_symbol.py hyperliquid BTC --start 2026-12-10 --end 2026-12-11
Window: [2026-12-10T00:00:00+00:00, 2026-12-11T00:00:00+00:00)
hyperliquid BTC: verified (active: True, max leverage 40x).
First trade returned: 2026-12-10T00:00:00.519000+00:00, price 50412.
(exit code 0)
```

- Exit codes: 0 when the symbol is in the current catalog and has at least one recorded trade in the window, 2 when it is not in the catalog, 3 when it is listed but has no trades in the window, 4 when part of a Lighter window is not finalized yet and no trade was found in the rest, 1 for input or API errors. A wrapper script or agent can stop on anything but 0.
- Similar spellings are printed for a person to choose from. The check itself never uses them.
- "Not found" means not in the current catalog. A delisted market can be missing from it, so a miss is not proof the market never existed.
- The default window is yesterday (UTC). Pass `--start` and `--end` for your backtest window; the end is excluded. One trade shows the market traded in the window; it does not measure how complete the history is. Status and leverage in the output come from the current catalog.
- Lighter trade history is finalized once a day. If the window runs past the latest finalized time and no trade turns up before it, the script exits 4 and names the part it checked instead of reporting no trades.
- To run the check inside your own code, import `check_symbol(client, venue, symbol, start, end)`. It returns a `Result` with `status` set to `"verified"`, `"not_found"`, `"no_trades"` or `"incomplete"`.

A check usually reads the catalog and, for a listed symbol, one page of trade history limited to one trade; more pages cost more. Rerunning a dated example needs plan access to those dates, and the catalog it checks is always the current one. Get a free API key at [0xarchive.io](https://www.0xarchive.io/signup?utm_source=github&utm_medium=sdk-python&utm_campaign=check-symbol).
