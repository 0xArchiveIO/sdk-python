"""Compare price risk on two venues. From this folder: python compare.py --days 90.

Companion to nuttykenzo's proposed Tutorial 58: https://github.com/dcajasn/Riskfolio-Lib/pull/299
"""

import argparse
import json
import os
import time
from itertools import product
from pathlib import Path
from urllib.request import urlopen

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import riskfolio as rp

from oxarchive import Client, OxArchiveError

VENUES = ("hyperliquid", "lighter")
COINS = ("BTC", "ETH")
MARKETS = list(product(VENUES, COINS))
END = pd.Timestamp("2026-11-16", tz="UTC")  # exclusive
WEEK = END - pd.Timedelta(days=7)
REVISION = "073f382fd037b01dd42d0f2acd17489c0f9aa5b5"
SAMPLE = f"https://huggingface.co/datasets/0xArchive/hyperliquid-lighter-market-data-sample/resolve/{REVISION}"
DATA = Path(__file__).resolve().parent / "data"
ALPHA = 0.05


def candles(client, venue, coin, start, end, limit=10_000):
    for attempt in range(3):
        try:
            page = getattr(client, venue).candles.history(
                coin,
                start=start,
                end=end - pd.Timedelta(milliseconds=1),
                interval="1m",
                limit=limit,
            )
            if not page.meta or (page.meta.venue, page.meta.symbol) != (venue, coin):
                raise ValueError(f"Unexpected candle market for {venue} {coin}")
            return page
        except OxArchiveError as exc:
            if attempt == 2 or (exc.error_code != "rate_limited" and exc.code < 500):
                raise
            time.sleep(float(exc.details.get("retry_after") or 2**attempt))
    raise RuntimeError("Retry limit reached")


def coverage(client):
    floors = {
        row.venue: row.available_from
        for row in client.capabilities()
        if row.datatype == "candles" and "1m" in row.intervals
    }
    symbols = {(s.exchange, s.symbol): s for s in client.symbols.list(exchange=VENUES)}
    starts = {}
    for venue, coin in MARKETS:
        # The catalog can list candles without giving a symbol-specific start.
        market = symbols[venue, coin]
        floor = pd.Timestamp(floors[venue])
        hint = market.coverage_by_type.get("candles")
        start = max(floor, pd.Timestamp(hint)) if hint else floor
        probe = candles(client, venue, coin, start, start + pd.Timedelta(days=29), limit=1)
        if not probe.data or probe.data[0].timestamp != start:
            raise ValueError(f"Recheck 1m coverage for {venue} {coin} at {start}")
        starts[f"{venue} {coin}"] = start.isoformat()
    return starts


def history(client, start):
    series = {}
    pages = fresh = 0
    for venue, coin in MARKETS:
        parts = []
        end = END
        while end > start:
            # Six days fit in one page even when every minute is present.
            left = max(start, end - pd.Timedelta(days=6))
            file = DATA / f"{venue}-{coin}-1m-{left.date()}-{end.date()}.json"
            cached = file.exists()
            if cached:
                block = json.loads(file.read_text())
            else:
                page = candles(client, venue, coin, left, end)
                fresh += 1
                block = dict(
                    venue=page.meta.venue,
                    symbol=page.meta.symbol,
                    count=page.meta.count,
                    more=page.has_more,
                    cursor=page.next_cursor,
                    rows=[(c.timestamp.isoformat(), c.close) for c in page.data],
                )
            pages += 1
            rows = block["rows"]
            if (
                block["venue"] != venue
                or block["symbol"] != coin
                or block["more"] is not False
                or block["cursor"] is not None
                or not rows
                or block["count"] != len(rows)
            ):
                raise ValueError(f"Unexpected or incomplete page: {file.name}")
            times, values = zip(*rows)
            idx = pd.to_datetime(list(times), utc=True)
            x = pd.Series(values, index=idx, dtype=float)
            if (
                not idx.is_unique
                or not idx.is_monotonic_increasing
                or not idx.floor("min").equals(idx)
                or idx[0] < left
                or idx[-1] >= end
                or not np.isfinite(x).all()
                or x.min() <= 0
            ):
                raise ValueError(f"Invalid candle times or prices: {file.name}")
            if not cached:
                file.write_text(json.dumps(block))
            parts.append(x)
            end = left
        series[f"{venue} {coin}"] = pd.concat(parts[::-1])
    print(f"Candle pages: {pages} ({fresh} fresh), plus 2 catalogs and 4 first-candle probes")
    return pd.DataFrame(series).sort_index(), pages


def verify_sample(prices):
    counts = {}
    for venue, coin in MARKETS:
        key = f"{venue} {coin}"
        frames = []
        for day in pd.date_range(WEEK, END, inclusive="left"):
            path = f"{venue}/candles_1m/{coin}/{day.date()}.parquet"
            file = DATA / REVISION / path
            if not file.exists():
                file.parent.mkdir(parents=True, exist_ok=True)
                with urlopen(f"{SAMPLE}/{path}", timeout=60) as response:
                    file.write_bytes(response.read())
            frames.append(pd.read_parquet(file, columns=["timestamp", "symbol", "close"]))
        sample = pd.concat(frames, ignore_index=True)
        if not sample.symbol.eq(coin).all() or sample.timestamp.duplicated().any():
            raise ValueError(f"Invalid sample: {key}")
        sample.index = pd.to_datetime(sample.timestamp, utc=True)
        actual = prices.loc[prices.index >= WEEK, key].dropna()
        expected = sample.close.sort_index()
        for x in (actual, expected):
            x.index = x.index.tz_convert("UTC").as_unit("ns")
        pd.testing.assert_series_equal(
            actual, expected, check_exact=True, check_names=False, check_freq=False
        )
        counts[key] = len(actual)
    print("Exact sample matches (timestamp, close):", counts)
    return counts


def risk(x):
    f = rp.RiskFunctions
    path = x.cumsum()
    drawdown = np.maximum.accumulate(path).clip(min=0) - path
    np.testing.assert_allclose(drawdown.max(), f.MDD_Abs(x), rtol=1e-10)
    return {
        "MV": np.std(x, ddof=1),
        "MAD": f.MAD(x),
        "VaR": f.VaR_Hist(x, alpha=ALPHA),
        "CVaR": f.CVaR_Hist(x, alpha=ALPHA),
        "EVaR": f.EVaR_Hist(x, alpha=ALPHA)[0],
        "MDD": f.MDD_Abs(x),
        "CDaR": f.CDaR_Abs(x, alpha=ALPHA),
    }


def portfolio(returns):
    # Optimize in percentage points, evaluate risk in decimal returns.
    model = rp.Portfolio(returns=returns * 100)
    model.alpha = ALPHA
    model.assets_stats(method_mu="hist", method_cov="hist")
    equal = np.full((2, 1), 0.5)
    matrix = returns.to_numpy()
    baseline = risk(matrix @ equal)
    results = {}
    for name in ("MV", "CVaR", "CDaR"):
        total = baseline[name]
        rc = rp.RiskFunctions.Risk_Contribution(equal, returns, rm=name, alpha=ALPHA).ravel()
        np.testing.assert_allclose(rc.sum(), total, rtol=1e-4)
        results[name] = {"equal": total, "shares": dict(zip(COINS, rc / total))}
        if name == "MV":
            continue
        solution = model.optimization(model="Classic", rm=name, obj="MinRisk", rf=0, l=0, hist=True)
        if solution is None:
            raise RuntimeError(f"No solution for {name}")
        weights = solution.weights.reindex(list(COINS))
        if not weights.between(0, 1).all() or not np.isclose(weights.sum(), 1):
            raise ValueError(f"Invalid weights: {name}")
        measure = rp.RiskFunctions.CVaR_Hist if name == "CVaR" else rp.RiskFunctions.CDaR_Abs
        minimum = measure(matrix @ weights.to_numpy()[:, None], alpha=ALPHA)
        if minimum > total + 1e-7:
            raise ValueError(f"Solution worse than equal weights: {name}")
        results[name].update(weights.to_dict(), minimum=minimum)
    return results


def analyze(prices, days):
    start = END - pd.Timedelta(days=days)
    grid = pd.date_range(start, END, freq="min", inclusive="left")
    minutes = prices.reindex(grid)
    endpoints = minutes.iloc[14::15].copy()
    endpoints.index += pd.Timedelta(minutes=1)
    returns = endpoints.pct_change(fill_method=None).dropna()
    if len(returns) < 2:
        raise ValueError("Not enough aligned returns")
    single = {key: risk(returns[[key]].to_numpy()) for key in returns}
    portfolios = {}
    for venue in VENUES:
        pair = returns[[f"{venue} {s}" for s in COINS]].copy()
        pair.columns = list(COINS)
        portfolios[venue] = portfolio(pair)
    cross = {}
    for coin in COINS:
        h, ltr = [f"{venue} {coin}" for venue in VENUES]
        cross[coin] = {
            "correlation": returns[h].corr(returns[ltr]),
            "lighter_vs_hyperliquid": {m: single[ltr][m] / single[h][m] - 1 for m in single[h]},
        }
    # Compare complete Monday-Sunday weeks, excluding the partial week at the start.
    weekly = {}
    for back in range(days // 7, 0, -1):
        monday = END - pd.Timedelta(weeks=back)
        next_monday = monday + pd.Timedelta(weeks=1)
        week = returns.loc[
            (returns.index > monday + pd.Timedelta(minutes=15)) & (returns.index <= next_monday)
        ]
        weekly[str(monday.date())] = week.std(ddof=1).to_dict()
    return dict(
        weekly_std=weekly,
        days=days,
        start=start.isoformat(),
        end_exclusive=END.isoformat(),
        missing_minutes=minutes.isna().sum().to_dict(),
        returns=len(returns),
        excluded=len(endpoints) - 1 - len(returns),
        assets=single,
        cross_venue=cross,
        portfolios=portfolios,
    )


def chart(windows, path):
    ink, muted = "#17221e", "#4d5e57"
    fig, ax = plt.subplots(figsize=(6.4, 8.4), dpi=200)
    fig.subplots_adjust(0, 0, 1, 1)
    ax.set(xlim=(0, 100), ylim=(0, 100))
    ax.axis("off")

    def label(x, y, text, size=14, bold=False, color=ink, align="left"):
        ax.text(
            x,
            y,
            text,
            color=color,
            fontsize=size,
            ha=align,
            va="center",
            fontweight="bold" if bold else "normal",
        )

    week, longer = windows
    ratios = sorted(
        longer["portfolios"][v]["CDaR"]["minimum"] / week["portfolios"][v]["CDaR"]["minimum"]
        for v in VENUES
    )
    low, high = (f"{ratio:.1f}" for ratio in ratios)
    multiple = low if low == high else f"{low}–{high}"
    period = "A year" if longer["days"] == 365 else f"{longer['days']} days"
    label(4, 96, f"{period} vs. one week:", 20, True)
    label(4, 92, f"{multiple}× the estimated drawdown risk", 20, True)
    all_btc = all(
        f"{w['portfolios'][v][m]['BTC']:.1%}" == "100.0%"
        for w in windows
        for v in VENUES
        for m in ("CVaR", "CDaR")
    )
    if all_btc:
        label(4, 87, "Minimum-risk mix: 100% BTC in every case", 16)
    label(4, 83, "BTC and ETH  ·  Long only  ·  Through 15 Nov 2026 UTC", 14, color=muted)
    for top, metric, title, definition, step in [
        (76, "CVaR", "15-minute loss", "Mean loss in the worst 5% of 15-minute returns", 0.002),
        (39, "CDaR", "Drawdown risk", "Mean of the deepest 5% of drawdowns from peak", 0.1),
    ]:
        label(4, top, f"{metric} · {title}", 17, True)
        label(4, top - 4, definition, 15)
        peak = max(w["portfolios"][v][metric]["minimum"] for w in windows for v in VENUES)
        scale = np.ceil(peak / step) * step
        ax.hlines(top - 10, 42, 76, color=muted)
        for fraction in (0, 0.5, 1):
            x = 42 + 34 * fraction
            tick = (
                f"{scale * fraction:.1%}"
                if metric == "CVaR" and fraction
                else f"{scale * fraction:.0%}"
            )
            label(x, top - 8, tick, 13, color=muted, align="center")
            ax.vlines(x, top - 31, top - 9.5, color=muted if not fraction else "#c4d0cb", zorder=0)
        for i, venue in enumerate(VENUES):
            y = top - 13 - i * 11
            label(4, y, venue.title(), 15, True)
            for j, (window, color) in enumerate(zip(windows, ["#858b90", "#00745d"])):
                risk = window["portfolios"][venue][metric]["minimum"]
                level = y - j * 5
                label(39, level, f"{window['days']}d", 15, align="right")
                ax.barh(level, 34 * risk / scale, height=3, left=42, color=color)
                label(96, level, f"{risk:.2%}", 15, True, align="right")
    label(4, 3, "0xArchive  /  Riskfolio-Lib  ·  95% confidence", 14, color=muted)
    fig.savefig(path)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--days", type=int, default=90, help="8 to 365 days through Nov 15, 2026 UTC"
    )
    days = parser.parse_args().days
    if not 8 <= days <= 365:
        parser.error("--days must be between 8 and 365")
    if not os.getenv("OXARCHIVE_API_KEY"):
        parser.error(
            "Set OXARCHIVE_API_KEY with full archive access: https://www.0xarchive.io/signup"
        )
    start = END - pd.Timedelta(days=days)
    DATA.mkdir(exist_ok=True)
    with Client(api_key=os.environ["OXARCHIVE_API_KEY"], timeout=60) as client:
        starts = coverage(client)
        if start < max(map(pd.Timestamp, starts.values())):
            parser.error(f"Start outside shared candle coverage: {starts}")
        prices, pages = history(client, start)
    matched = verify_sample(prices)
    windows = [analyze(prices, n) for n in (7, days)]
    report = dict(
        sample_revision=REVISION,
        matched=matched,
        first_1m=starts,
        alpha=ALPHA,
        candle_pages=pages,
        cold_requests=pages + 6,
        cold_credits=pages + 4,  # The two public catalogs add requests, not credits.
        windows=windows,
    )
    output = DATA / str(days)
    output.mkdir(exist_ok=True)
    text = json.dumps(report, indent=2, allow_nan=False)
    chart(windows, output / "comparison.png")
    (output / "summary.json").write_text(text + "\n")
    print(f"Wrote summary.json and comparison.png in {output}")


if __name__ == "__main__":
    try:
        main()
    except OxArchiveError as error:
        raise SystemExit(
            f"Archive request failed: {error.error_code or error.code}. "
            "Check your key, history access and available credits."
        ) from None
