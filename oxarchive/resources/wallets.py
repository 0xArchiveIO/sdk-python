"""Wallet data on Hyperliquid core and HIP-3."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, AsyncIterator, Callable, Iterator, Literal, Optional, Union
from urllib.parse import quote

from ..http import HttpClient
from ..types import (
    CursorResponse,
    Timestamp,
    WalletClassification,
    WalletClassifySort,
    WalletFill,
    WalletPerformance,
    WalletPnlInterval,
    WalletPnlPoint,
    WalletTransfer,
    WalletTransferSummary,
    _record,
)
from .positions import _Endpoint, _identity, _list_of, _PositionsBase, _to_ms, _upper, _wallet_pnl

_wallet_fills = _list_of(WalletFill)
_wallet_transfers = _list_of(WalletTransfer)


def _wallet_rows(data: list[Any]) -> list[Any]:
    return data


def _snapshot_date(value: Union[str, date, datetime, None]) -> Optional[str]:
    """``YYYY-MM-DD`` for the ``date`` parameter.

    A datetime without a time zone is UTC; an aware one is converted to UTC
    first. A string is sent as given.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None and value.tzinfo.utcoffset(value) is not None:
            value = value.astimezone(timezone.utc)
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


class WalletsResource(_PositionsBase):
    """
    Wallet classification: precomputed daily behavior metrics for active wallets.

    One row per wallet with order, fill, cancel, maker, fee, PnL, TWAP,
    priority gas and builder metrics over the day, filtered and sorted server
    side. Page with ``limit`` and ``offset``; ``total`` is the number of
    wallets matching the filters. Each call costs 10 credits, with row-based
    metering on the wallets returned where it applies.

    Example:
        >>> page = client.hyperliquid.wallets.classify(
        ...     sort="total_volume_usd", min_volume_usd=1_000_000, limit=50
        ... )
        >>> for wallet in page.wallets:
        ...     print(wallet.address, wallet.metrics.maker_ratio)
    """

    def __init__(self, http: HttpClient, base_path: str = "/v1/hyperliquid") -> None:
        self._hip3 = base_path.endswith("/hip3")
        super().__init__(http, base_path, _identity if self._hip3 else _upper)

    def _wallet_dex(self, dex: Optional[str]) -> Optional[str]:
        if dex is not None and not self._hip3:
            raise ValueError("dex applies only to client.hyperliquid.hip3.wallets")
        return dex

    def _wallet_endpoint(
        self,
        address: str,
        suffix: str,
        parse: Callable[[Any], Any],
        start: Optional[Timestamp],
        end: Optional[Timestamp],
        **filters: Union[str, int, None],
    ) -> _Endpoint:
        return _Endpoint(
            f"{self._base_path}/wallets/{quote(address, safe='')}/{suffix}",
            {"start": _to_ms(start), "end": _to_ms(end), **filters},
            parse,
        )

    @staticmethod
    def _params(
        min_orders: Optional[int],
        min_volume_usd: Optional[float],
        sort: Optional[WalletClassifySort],
        order: Optional[Literal["asc", "desc"]],
        limit: Optional[int],
        offset: Optional[int],
        uses_twap: Optional[bool],
        uses_priority_gas: Optional[bool],
        min_cancel_rate: Optional[float],
        max_cancel_rate: Optional[float],
        date: Union[str, date, datetime, None],
    ) -> dict[str, Any]:
        return {
            "min_orders": min_orders,
            "min_volume_usd": min_volume_usd,
            "sort": sort,
            "order": order,
            "limit": limit,
            "offset": offset,
            "uses_twap": uses_twap,
            "uses_priority_gas": uses_priority_gas,
            "min_cancel_rate": min_cancel_rate,
            "max_cancel_rate": max_cancel_rate,
            "date": _snapshot_date(date),
        }

    def classify(
        self,
        *,
        min_orders: Optional[int] = None,
        min_volume_usd: Optional[float] = None,
        sort: Optional[WalletClassifySort] = None,
        order: Optional[Literal["asc", "desc"]] = None,
        limit: Optional[int] = None,
        offset: Optional[int] = None,
        uses_twap: Optional[bool] = None,
        uses_priority_gas: Optional[bool] = None,
        min_cancel_rate: Optional[float] = None,
        max_cancel_rate: Optional[float] = None,
        date: Union[str, date, datetime, None] = None,
    ) -> WalletClassification:
        """
        Classify active wallets by their daily behavior.

        Args:
            min_orders: Minimum order count (server default 100).
            min_volume_usd: Minimum fill volume in USD (server default 0).
            sort: Metric to sort by (server default ``total_orders``).
            order: ``"asc"`` or ``"desc"`` (server default ``"desc"``).
            limit: Wallets per page, 1 to 1000 (server default 100).
            offset: Wallets to skip, at most 100000 (server default 0).
            uses_twap: Keep only wallets that did (True) or did not (False) use TWAP.
            uses_priority_gas: Keep only wallets that did or did not pay priority gas.
            min_cancel_rate: Minimum cancel rate, 0.0 to 1.0.
            max_cancel_rate: Maximum cancel rate, 0.0 to 1.0.
            date: Daily snapshot date (default: yesterday, UTC). A ``date``,
                a ``YYYY-MM-DD`` string, or a datetime (a datetime without a
                time zone is UTC).

        Returns:
            WalletClassification with ``wallets``, ``total`` and ``date``.
        """
        data = self._http.get(
            f"{self._base_path}/wallets/classify",
            params=self._params(
                min_orders,
                min_volume_usd,
                sort,
                order,
                limit,
                offset,
                uses_twap,
                uses_priority_gas,
                min_cancel_rate,
                max_cancel_rate,
                date,
            ),
        )
        return _record(WalletClassification, data)

    async def aclassify(
        self,
        *,
        min_orders: Optional[int] = None,
        min_volume_usd: Optional[float] = None,
        sort: Optional[WalletClassifySort] = None,
        order: Optional[Literal["asc", "desc"]] = None,
        limit: Optional[int] = None,
        offset: Optional[int] = None,
        uses_twap: Optional[bool] = None,
        uses_priority_gas: Optional[bool] = None,
        min_cancel_rate: Optional[float] = None,
        max_cancel_rate: Optional[float] = None,
        date: Union[str, date, datetime, None] = None,
    ) -> WalletClassification:
        """Async version of :meth:`classify`."""
        data = await self._http.aget(
            f"{self._base_path}/wallets/classify",
            params=self._params(
                min_orders,
                min_volume_usd,
                sort,
                order,
                limit,
                offset,
                uses_twap,
                uses_priority_gas,
                min_cancel_rate,
                max_cancel_rate,
                date,
            ),
        )
        return _record(WalletClassification, data)

    def pnl(
        self,
        address: str,
        *,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        interval: Optional[WalletPnlInterval] = None,
        symbol: Optional[str] = None,
        dex: Optional[str] = None,
    ) -> CursorResponse[list[WalletPnlPoint]]:
        """Return realized P&L buckets, oldest first.

        Use ``1h``, ``4h`` or ``1d`` (default). Explicit starts round up to the
        next UTC bucket. No pagination. The API refuses windows over 366 days
        or over 2,000 full intervals after alignment (83 days and 8 hours at
        ``1h``; 333 days and 8 hours at ``4h``). A long window on an active
        wallet can return 400 or 503. Narrow it or add ``symbol``.
        ``fees_usd`` already includes ``builder_fees_usd``. Do not add the two.
        Included with Build, Pro, Scale and Enterprise.
        ``dex`` is available only on HIP-3. Use ``dex:COIN`` for its symbols.
        """
        return self._fetch(
            self._wallet_endpoint(
                address,
                "pnl",
                _wallet_pnl,
                start,
                end,
                interval=interval,
                symbol=self._symbol_param(symbol),
                dex=self._wallet_dex(dex),
            )
        )

    async def apnl(
        self,
        address: str,
        *,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        interval: Optional[WalletPnlInterval] = None,
        symbol: Optional[str] = None,
        dex: Optional[str] = None,
    ) -> CursorResponse[list[WalletPnlPoint]]:
        """Async version of :meth:`pnl`."""
        return await self._afetch(
            self._wallet_endpoint(
                address,
                "pnl",
                _wallet_pnl,
                start,
                end,
                interval=interval,
                symbol=self._symbol_param(symbol),
                dex=self._wallet_dex(dex),
            )
        )

    def performance(
        self,
        address: str,
        *,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        symbol: Optional[str] = None,
        dex: Optional[str] = None,
    ) -> CursorResponse[WalletPerformance]:
        """Return realized P&L totals and statistics from UTC days.

        At most 366 days. Explicit starts round up to midnight UTC, and the
        last day can be partial. No interval or pagination. A long window on
        an active wallet can return 400 or 503. Narrow it or add ``symbol``.
        ``fees_usd`` already includes ``builder_fees_usd``. Do not add the two.
        Included with Build, Pro, Scale and Enterprise.
        ``dex`` is available only on HIP-3. Use ``dex:COIN`` for its symbols.
        """
        return self._fetch(
            self._wallet_endpoint(
                address,
                "performance",
                WalletPerformance.model_validate,
                start,
                end,
                symbol=self._symbol_param(symbol),
                dex=self._wallet_dex(dex),
            )
        )

    async def aperformance(
        self,
        address: str,
        *,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        symbol: Optional[str] = None,
        dex: Optional[str] = None,
    ) -> CursorResponse[WalletPerformance]:
        """Async version of :meth:`performance`."""
        return await self._afetch(
            self._wallet_endpoint(
                address,
                "performance",
                WalletPerformance.model_validate,
                start,
                end,
                symbol=self._symbol_param(symbol),
                dex=self._wallet_dex(dex),
            )
        )

    def fills(
        self,
        address: str,
        *,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        symbol: Optional[str] = None,
        dex: Optional[str] = None,
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
    ) -> CursorResponse[list[WalletFill]]:
        """Return recorded perpetual fills, newest first.

        At most 31 days per request. The default window is the last 30 days.
        ``limit`` is 1 to 1,000, default 500. For the next page, pass the
        cursor unchanged and keep all other arguments unchanged.
        Included with Build, Pro, Scale and Enterprise.
        ``dex`` is available only on HIP-3. Use ``dex:COIN`` for its symbols.
        """
        return self._fetch(
            self._wallet_endpoint(
                address,
                "fills",
                _wallet_fills,
                start,
                end,
                symbol=self._symbol_param(symbol),
                dex=self._wallet_dex(dex),
                limit=limit,
                cursor=cursor,
            )
        )

    async def afills(
        self,
        address: str,
        *,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        symbol: Optional[str] = None,
        dex: Optional[str] = None,
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
    ) -> CursorResponse[list[WalletFill]]:
        """Async version of :meth:`fills`."""
        return await self._afetch(
            self._wallet_endpoint(
                address,
                "fills",
                _wallet_fills,
                start,
                end,
                symbol=self._symbol_param(symbol),
                dex=self._wallet_dex(dex),
                limit=limit,
                cursor=cursor,
            )
        )

    def iterate_fills(
        self,
        address: str,
        *,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        symbol: Optional[str] = None,
        dex: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> Iterator[WalletFill]:
        """Yield fills in one request window, following cursors.

        At most 31 days per request. The default window is the last 30 days.
        ``limit`` is 1 to 1,000, default 500. For the next page, pass the
        cursor unchanged and keep all other arguments unchanged.
        Included with Build, Pro, Scale and Enterprise.
        """
        return self._iterate(
            self._wallet_endpoint(
                address,
                "fills",
                _wallet_fills,
                start,
                end,
                symbol=self._symbol_param(symbol),
                dex=self._wallet_dex(dex),
                limit=limit,
            ),
            _wallet_rows,
        )

    def aiterate_fills(
        self,
        address: str,
        *,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        symbol: Optional[str] = None,
        dex: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> AsyncIterator[WalletFill]:
        """Async version of :meth:`iterate_fills`."""
        return self._aiterate(
            self._wallet_endpoint(
                address,
                "fills",
                _wallet_fills,
                start,
                end,
                symbol=self._symbol_param(symbol),
                dex=self._wallet_dex(dex),
                limit=limit,
            ),
            _wallet_rows,
        )


class HyperliquidWalletsResource(WalletsResource):
    """Wallet classification, P&L, performance, fills and transfers on Hyperliquid core."""

    def transfers(
        self,
        address: str,
        *,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        type: Optional[str] = None,
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
    ) -> CursorResponse[list[WalletTransfer]]:
        """Return ledger events for the whole account, including HIP-3, oldest first.

        At most 366 days. Defaults to the last 30 days or your plan history.
        ``limit`` is 1 to 1,000, default 500. For the next page, pass the
        cursor unchanged and keep all other arguments unchanged.
        Included with Build, Pro, Scale and Enterprise.
        """
        return self._fetch(
            self._wallet_endpoint(
                address,
                "transfers",
                _wallet_transfers,
                start,
                end,
                type=type,
                limit=limit,
                cursor=cursor,
            )
        )

    async def atransfers(
        self,
        address: str,
        *,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        type: Optional[str] = None,
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
    ) -> CursorResponse[list[WalletTransfer]]:
        """Async version of :meth:`transfers`."""
        return await self._afetch(
            self._wallet_endpoint(
                address,
                "transfers",
                _wallet_transfers,
                start,
                end,
                type=type,
                limit=limit,
                cursor=cursor,
            )
        )

    def iterate_transfers(
        self,
        address: str,
        *,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        type: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> Iterator[WalletTransfer]:
        """Yield transfers in one request window, following cursors.

        At most 366 days. Defaults to the last 30 days or your plan history.
        ``limit`` is 1 to 1,000, default 500. For the next page, pass the
        cursor unchanged and keep all other arguments unchanged.
        Included with Build, Pro, Scale and Enterprise.
        """
        return self._iterate(
            self._wallet_endpoint(
                address, "transfers", _wallet_transfers, start, end, type=type, limit=limit
            ),
            _wallet_rows,
        )

    def aiterate_transfers(
        self,
        address: str,
        *,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        type: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> AsyncIterator[WalletTransfer]:
        """Async version of :meth:`iterate_transfers`."""
        return self._aiterate(
            self._wallet_endpoint(
                address, "transfers", _wallet_transfers, start, end, type=type, limit=limit
            ),
            _wallet_rows,
        )

    def transfers_summary(
        self,
        address: str,
        *,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
    ) -> CursorResponse[WalletTransferSummary]:
        """Return USD transfer totals by event type and direction.

        At most 366 days. Defaults to the last 30 days or your plan history.
        No pagination.
        Included with Build, Pro, Scale and Enterprise.
        """
        return self._fetch(
            self._wallet_endpoint(
                address, "transfers/summary", WalletTransferSummary.model_validate, start, end
            )
        )

    async def atransfers_summary(
        self,
        address: str,
        *,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
    ) -> CursorResponse[WalletTransferSummary]:
        """Async version of :meth:`transfers_summary`."""
        return await self._afetch(
            self._wallet_endpoint(
                address, "transfers/summary", WalletTransferSummary.model_validate, start, end
            )
        )
