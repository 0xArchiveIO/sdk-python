# How does the lookback change BTC and ETH portfolio risk?

On Hyperliquid and Lighter, Riskfolio-Lib put **100.0% in BTC and 0.0% in ETH** in both windows, whether it minimized tail loss or drawdown risk. Extending the window from 7 to 90 days changed the risk estimates in opposite directions. On Hyperliquid, the average loss in the worst 5% of 15-minute returns fell from **0.70% to 0.48%**. The average of the deepest 5% of drawdowns rose from **16.33% to 22.93%**.

<img src="comparison.png" width="560" alt="Minimum-risk portfolios held 100% BTC to one decimal place. From 7 to 90 days, CVaR fell from 0.70% to 0.48% on Hyperliquid and 0.69% to 0.47% on Lighter. CDaR rose from 16.33% to 22.93% and 16.34% to 22.84%, respectively.">

Both windows end on November 15, 2026 UTC. The tutorial week was the most volatile of the 12 full weeks in the longer window for Hyperliquid BTC. The standard deviation of 15-minute returns was 0.290% that week, compared with 0.151% for the quietest week, starting October 5. Drawdowns measure the whole path: a series of small losses can leave a portfolio below its peak for longer.

## Reproduce the comparison

This extends [Tutorial 58](https://github.com/dcajasn/Riskfolio-Lib/pull/299), proposed by [nuttykenzo](https://github.com/nuttykenzo) of 0xArchive. The notebook uses a [free Hugging Face sample](https://huggingface.co/datasets/0xArchive/hyperliquid-lighter-market-data-sample). This script reads crypto trading data from the 0xArchive API and checks the tutorial week against that same sample before fitting either portfolio.

Use Python 3.11+ and a [Build or higher API key](https://www.0xarchive.io/signup?utm_source=github&utm_medium=sdk-python&utm_campaign=riskfolio-longer-history) for the historical dates. Set `OXARCHIVE_API_KEY` in your environment. From the repository root:

```bash
cd examples/riskfolio-longer-history
python -m pip install ../.. \
  riskfolio-lib==7.4.1 pyarrow
python compare.py
```

Choose a longer lookback with `--days` (8 to 365, default 90). The end date stays fixed, so the longer window always includes the tutorial week. For a year:

```bash
python compare.py --days 365
```

The [one-year run](summary-365.json) retained 35,027 returns. The [one-year chart](comparison-365.png) shows how the longer drawdown path changed the result.

The default made 66 archive requests: 60 candle pages, four first-candle probes and two public catalog reads. Estimated cost: 64 credits cold, four with a full cache. The one-year run costs an estimated [248 credits](https://docs.0xarchive.io/credits) cold. The script saves `summary.json` and `comparison.png` under `data/<days>/` and leaves the [recorded result](summary.json) intact.

## What matched

Every one-minute timestamp and close matched the pinned sample for November 9 to 15: 10,076 per contract on Hyperliquid and 10,080 per contract on Lighter. These are perpetual futures, not spot prices. The first one-minute candles returned for both BTC and ETH were March 22, 2025 at 12:00 UTC on Hyperliquid and August 1, 2025 at 00:00 UTC on Lighter. A start date does not imply continuous coverage.

[The script](compare.py) uses the closes of minutes :14, :29, :44 and :59. If either endpoint is missing in any market, it drops the return from all four series. It never fills gaps. The week retained 669 returns and excluded 2. The 90 days starting August 18 retained 8,635 and excluded 4.

## Read the results

- **CVaR** measures tail losses on individual 15-minute returns. **CDaR** measures the deepest drawdowns from the running peak of the sum of returns, without compounding. Each uses a 5% tail. Several observations can come from the same drawdown.
- **`portfolios`** compares long-only minimum risk with a 50/50 mix on each venue. `shares` gives each asset's contribution as a fraction of equal-weight risk. `MV` denotes standard deviation.
- **`assets`** also reports mean absolute deviation, historical VaR, entropic VaR and maximum drawdown. `cross_venue` gives return correlations and relative risk differences. `weekly_std` groups 15-minute returns by complete UTC week starting Monday.

These are in-sample estimates of price risk. They exclude funding, fees and slippage and do not measure trading performance.

[Python examples](../) · [SDK license](../../LICENSE) · [0xArchive Data License](https://0xarchive.io/policies/data-license). Do not redistribute raw candles.
