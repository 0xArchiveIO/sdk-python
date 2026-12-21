"""Hourly perpetuals for LumiBot. Install lumibot separately before importing."""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

import pandas as pd
from lumibot.data_sources import PandasData
from lumibot.entities import Asset, ContractSpec, Data

from ..client import Client

_HOUR = timedelta(hours=1)


def perpetual(symbol: str) -> Asset:
    """Linear, one-times USDC model. Quantities are base units, not lots."""
    if not re.fullmatch(r"[A-Z0-9]+", symbol):
        raise ValueError("Use an uppercase perpetual base symbol such as BTC")
    spec = ContractSpec(symbol, "USDC", "USDC", quantity_unit="base")
    return Asset(symbol, "crypto_future", leverage=1, contract_spec=spec)


def _hours(resource: Any, venue: str, symbol: str, start: datetime, end: datetime) -> Iterator[Any]:
    # Check continuity before LumiBot can pad missing prices or replay a page twice.
    expected = start
    cursor = None
    seen = set()
    while True:
        page = resource.history(
            symbol,
            start=start,
            end=int(end.timestamp() * 1000) - 1,
            interval="1h",
            limit=1000,
            cursor=cursor,
        )
        if page.meta and (
            page.meta.venue not in (None, venue) or page.meta.symbol not in (None, symbol)
        ):
            raise ValueError("Unexpected venue or symbol in archive page")
        cursor = page.next_cursor
        if page.has_more != bool(cursor) or cursor in seen:
            raise ValueError("Inconsistent or repeated archive page cursor")
        for row in page.data:
            if (
                row.timestamp != expected
                or expected >= end
                or getattr(row, "coin", symbol) != symbol
            ):
                raise ValueError(f"Expected hourly {symbol} data at {expected}")
            yield row
            expected += _HOUR
        if not page.has_more:
            break
        seen.add(cursor)
    if expected != end:
        raise ValueError(f"Incomplete hourly {symbol} history at {expected}")


class ArchiveData(PandasData):
    """Load one Hyperliquid or Lighter perpetual for [start, end) on the UTC hour grid."""

    def __init__(
        self,
        datetime_start: datetime,
        datetime_end: datetime,
        *,
        venue: str,
        symbol: str,
        include_funding: bool = False,
        pandas_data: Any = None,
        **kwargs: Any,
    ) -> None:
        if venue not in ("hyperliquid", "lighter") or pandas_data is not None:
            raise ValueError("Choose hyperliquid or lighter instead of supplying pandas_data")
        self.asset = perpetual(symbol)
        if datetime_start.utcoffset() is None or datetime_end.utcoffset() is None:
            raise ValueError("Use timezone-aware dates")
        start = datetime_start.astimezone(timezone.utc)
        end = datetime_end.astimezone(timezone.utc)
        if not start < end <= datetime.now(timezone.utc) or any(
            dt.minute or dt.second or dt.microsecond for dt in (start, end)
        ):
            raise ValueError("Use complete hours with start < end <= now")

        rows = []
        self._observations = None
        with Client(integration="lumibot") as client:
            market = client.hyperliquid if venue == "hyperliquid" else client.lighter
            for bar in _hours(market.candles, venue, symbol, start, end):
                prices = (bar.open, bar.high, bar.low, bar.close, bar.volume)
                if not (
                    all(map(math.isfinite, prices))
                    and bar.volume >= 0
                    and 0 < bar.low <= min(bar.open, bar.close)
                    and max(bar.open, bar.close) <= bar.high
                ):
                    raise ValueError(f"Invalid hourly candle at {bar.timestamp}")
                rows.append((bar.timestamp, *prices))
            if include_funding:
                rates = {
                    r.timestamp + _HOUR: float(r.funding_rate)
                    for r in _hours(market.funding, venue, symbol, start, end)
                }
                if not all(map(math.isfinite, rates.values())):
                    raise ValueError("Invalid hourly funding observation")
                self._observations = pd.Series(rates, name="funding_rate")

        columns = ["datetime", "open", "high", "low", "close", "volume"]
        frame = pd.DataFrame(rows, columns=columns).set_index("datetime")
        data = Data(self.asset, frame, quote=Asset("USDC", "crypto"), timestep="hour")
        super().__init__(datetime_start, datetime_end, pandas_data=[data], **kwargs)

    def funding_observations(self) -> pd.Series:
        """Hourly mean rates known by the simulation clock, not funding settlements."""
        if self._observations is None:
            raise ValueError("Set include_funding=True to request hourly funding observations")
        return self._observations.loc[: self.get_datetime()].copy()
