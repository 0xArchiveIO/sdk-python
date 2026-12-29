"""Order book API resource."""

from __future__ import annotations

from typing import AsyncIterator, Iterator, Literal, Optional

from .._time import to_unix_ms
from ..http import HttpClient
from ..types import CursorResponse, OrderBook, ResponseMeta, Timestamp, _record
from ..orderbook_reconstructor import (
    _delta_order,
    OrderBookReconstructor,
    OrderbookDelta,
    TickData,
    ReconstructedOrderBook,
)

# Lighter orderbook granularity levels (Lighter only)
LighterGranularity = Literal["checkpoint", "30s", "10s", "1s", "tick"]


class OrderBookResource:
    """
    Order book API resource.

    Example:
        >>> # Get current order book (Hyperliquid)
        >>> orderbook = client.hyperliquid.orderbook.get("BTC")
        >>>
        >>> # Get order book at specific timestamp
        >>> historical = client.hyperliquid.orderbook.get("ETH", timestamp=1704067200000)
        >>>
        >>> # Get order book history
        >>> history = client.hyperliquid.orderbook.history("BTC", start="2024-01-01", end="2024-01-02")
        >>>
        >>> # Lighter order book
        >>> lighter_ob = client.lighter.orderbook.get("BTC")
    """

    def __init__(self, http: HttpClient, base_path: str = "/v1", coin_transform=str.upper):
        self._http = http
        self._base_path = base_path
        self._coin_transform = coin_transform

    _convert_timestamp = staticmethod(to_unix_ms)

    def get(
        self,
        symbol: str,
        *,
        timestamp: Optional[Timestamp] = None,
        depth: Optional[int] = None,
        **kwargs,
    ) -> OrderBook:
        """
        Get order book snapshot for a symbol.

        Args:
            symbol: The symbol (e.g., 'BTC', 'ETH')
            timestamp: Optional timestamp to get historical snapshot
            depth: Number of price levels to return per side

        Returns:
            Order book snapshot
        """
        symbol = self._resolve_symbol(symbol, kwargs)
        data = self._http.get(
            f"{self._base_path}/orderbook/{self._coin_transform(symbol)}",
            params={
                "timestamp": self._convert_timestamp(timestamp),
                "depth": depth,
            },
        )
        return _record(OrderBook, data)

    async def aget(
        self,
        symbol: str,
        *,
        timestamp: Optional[Timestamp] = None,
        depth: Optional[int] = None,
        **kwargs,
    ) -> OrderBook:
        """Async version of get()."""
        symbol = self._resolve_symbol(symbol, kwargs)
        data = await self._http.aget(
            f"{self._base_path}/orderbook/{self._coin_transform(symbol)}",
            params={
                "timestamp": self._convert_timestamp(timestamp),
                "depth": depth,
            },
        )
        return _record(OrderBook, data)

    def history(
        self,
        symbol: str,
        *,
        start: Timestamp,
        end: Timestamp,
        cursor: Optional[Timestamp] = None,
        limit: Optional[int] = None,
        depth: Optional[int] = None,
        granularity: Optional[LighterGranularity] = None,
        **kwargs,
    ) -> CursorResponse[list[OrderBook]]:
        """
        Get historical order book snapshots with cursor-based pagination.

        Args:
            symbol: The symbol (e.g., 'BTC', 'ETH')
            start: Start timestamp (required)
            end: End timestamp (required)
            cursor: Cursor from previous response's next_cursor (timestamp)
            limit: Maximum number of results (default: 100, max: 1000)
            depth: Number of price levels per side in each snapshot (every
                venue: Hyperliquid core, HIP-3, HIP-4, spot and Lighter)
            granularity: Data resolution for the Lighter order book (Lighter
                mainnet and Robinhood Chain only).
                Options: 'checkpoint' (1min, default), '30s', '10s', '1s'.
                Credit multipliers: checkpoint=1x, 30s=2x, 10s=3x, 1s=10x.
                Tick-level data (20x) is a checkpoint plus raw deltas, not
                snapshots: use :meth:`history_tick` for it.

        Returns:
            CursorResponse with order book snapshots and next_cursor for pagination

        Example:
            >>> result = client.orderbook.history("BTC", start=start, end=end, limit=1000)
            >>> snapshots = result.data
            >>> while result.has_more:
            ...     result = client.orderbook.history(
            ...         "BTC", start=start, end=end, cursor=result.next_cursor, limit=1000
            ...     )
            ...     snapshots.extend(result.data)
            >>>
            >>> # Lighter with 10s granularity
            >>> result = client.lighter.orderbook.history(
            ...     "BTC", start=start, end=end, granularity="10s"
            ... )
        """
        symbol = self._resolve_symbol(symbol, kwargs)
        data = self._http.get(
            f"{self._base_path}/orderbook/{self._coin_transform(symbol)}/history",
            params={
                "start": self._convert_timestamp(start),
                "end": self._convert_timestamp(end),
                "cursor": self._convert_timestamp(cursor),
                "limit": limit,
                "depth": depth,
                "granularity": granularity,
            },
        )
        return CursorResponse(
            data=[OrderBook.model_validate(item) for item in data["data"]],
            next_cursor=data.get("meta", {}).get("next_cursor"),
            meta=ResponseMeta.of(data),
        )

    async def ahistory(
        self,
        symbol: str,
        *,
        start: Timestamp,
        end: Timestamp,
        cursor: Optional[Timestamp] = None,
        limit: Optional[int] = None,
        depth: Optional[int] = None,
        granularity: Optional[LighterGranularity] = None,
        **kwargs,
    ) -> CursorResponse[list[OrderBook]]:
        """Async version of history(). start and end are required. See history() for granularity details."""
        symbol = self._resolve_symbol(symbol, kwargs)
        data = await self._http.aget(
            f"{self._base_path}/orderbook/{self._coin_transform(symbol)}/history",
            params={
                "start": self._convert_timestamp(start),
                "end": self._convert_timestamp(end),
                "cursor": self._convert_timestamp(cursor),
                "limit": limit,
                "depth": depth,
                "granularity": granularity,
            },
        )
        return CursorResponse(
            data=[OrderBook.model_validate(item) for item in data["data"]],
            next_cursor=data.get("meta", {}).get("next_cursor"),
            meta=ResponseMeta.of(data),
        )

    @staticmethod
    def _tick_deltas(response: dict) -> list[OrderbookDelta]:
        return [
            OrderbookDelta(
                timestamp=d["timestamp"],
                side=d["side"],
                price=float(d["price"]),
                size=float(d["size"]),
                sequence=d["sequence"],
            )
            for d in response["data"].get("deltas", [])
        ]

    @classmethod
    def _tick_data(cls, response: dict) -> TickData:
        # Check if tick-level data was returned (nested inside "data" wrapper)
        tick_data = response.get("data", {})
        if not isinstance(tick_data, dict) or "checkpoint" not in tick_data or tick_data.get("checkpoint") is None:
            error_msg = response.get("error") or response.get("message") or (
                "Tick-level orderbook data was not returned for this request. "
                "Check the symbol and time range, or use a different granularity."
            )
            raise ValueError(error_msg)

        checkpoint = OrderBook.model_validate(tick_data["checkpoint"])
        return TickData(checkpoint=checkpoint, deltas=cls._tick_deltas(response))

    def _tick_page_params(self, start: Timestamp, end: Timestamp) -> dict:
        """Query for the first page. Later pages add the server's cursor.

        No `depth`: it would trim the checkpoint the book is built from.
        """
        start_ts = self._convert_timestamp(start)
        end_ts = self._convert_timestamp(end)
        if start_ts is None or end_ts is None:
            raise ValueError("start and end timestamps are required")
        return {
            "start": start_ts,
            "end": end_ts,
            "granularity": "tick",
            "limit": 1000,
        }

    @classmethod
    def _tick_page(
        cls, book: OrderBookReconstructor, response: dict, params: dict
    ) -> tuple[list[OrderbookDelta], Optional[dict]]:
        """Read one page: its deltas in order, and the next page's query.

        The first page starts `book` at its checkpoint; later pages carry
        deltas only, which continue the running book.
        """
        if "cursor" not in params:
            tick_data = cls._tick_data(response)
            book.initialize(tick_data.checkpoint)
            deltas = tick_data.deltas
        else:
            deltas = cls._tick_deltas(response)
        cursor = response["data"].get("next_cursor")
        cursor_seq = response["data"].get("next_cursor_seq")
        following = {**params, "cursor": cursor, "cursor_seq": cursor_seq}
        if not deltas or cursor is None or following == params:
            following = None
        return sorted(deltas, key=_delta_order), following

    def history_tick(
        self,
        symbol: str,
        *,
        start: Timestamp,
        end: Timestamp,
        depth: Optional[int] = None,
        **kwargs,
    ) -> TickData:
        """
        Get raw tick-level orderbook data.

        Returns a checkpoint (full orderbook state) and array of deltas.
        Use this when you want to implement custom reconstruction logic
        (e.g., in Rust for maximum performance).

        For automatic reconstruction, use `history_reconstructed()` instead.

        Args:
            symbol: The symbol (e.g., 'BTC', 'ETH')
            start: Start timestamp (required)
            end: End timestamp (required)
            depth: Number of price levels in checkpoint (default: all)

        Returns:
            TickData with checkpoint and deltas

        Example:
            >>> tick_data = client.lighter.orderbook.history_tick(
            ...     "BTC",
            ...     start=datetime.now(timezone.utc) - timedelta(hours=1),
            ...     end=datetime.now(timezone.utc)
            ... )
            >>> print(f"Checkpoint: {tick_data.checkpoint}")
            >>> print(f"Deltas: {len(tick_data.deltas)}")
            >>>
            >>> # Implement your own reconstruction...
            >>> for delta in tick_data.deltas:
            ...     # delta: OrderbookDelta with timestamp, side, price, size, sequence
            ...     pass
        """
        symbol = self._resolve_symbol(symbol, kwargs)
        response = self._http.get(
            f"{self._base_path}/orderbook/{self._coin_transform(symbol)}/history",
            params={
                "start": self._convert_timestamp(start),
                "end": self._convert_timestamp(end),
                "depth": depth,
                "granularity": "tick",
            },
        )
        return self._tick_data(response)

    async def ahistory_tick(
        self,
        symbol: str,
        *,
        start: Timestamp,
        end: Timestamp,
        depth: Optional[int] = None,
        **kwargs,
    ) -> TickData:
        """Async version of history_tick(). See history_tick() for details."""
        symbol = self._resolve_symbol(symbol, kwargs)
        response = await self._http.aget(
            f"{self._base_path}/orderbook/{self._coin_transform(symbol)}/history",
            params={
                "start": self._convert_timestamp(start),
                "end": self._convert_timestamp(end),
                "depth": depth,
                "granularity": "tick",
            },
        )
        return self._tick_data(response)

    def history_reconstructed(
        self,
        symbol: str,
        *,
        start: Timestamp,
        end: Timestamp,
        depth: Optional[int] = None,
        emit_all: bool = True,
        **kwargs,
    ) -> list[ReconstructedOrderBook]:
        """
        Get reconstructed tick-level orderbook history.

        Fetches raw tick data and reconstructs full orderbook state at each delta.
        All reconstruction happens client-side for optimal server performance.

        Reads every page of the range. For large time ranges, use
        `iterate_reconstructed()`, which yields one snapshot at a time.

        Args:
            symbol: The symbol (e.g., 'BTC', 'ETH')
            start: Start timestamp (required)
            end: End timestamp (required)
            depth: Maximum price levels to include in output
            emit_all: If True, return snapshot after every delta.
                     If False, only return final state.

        Returns:
            List of reconstructed orderbook snapshots

        Example:
            >>> # Get all snapshots
            >>> snapshots = client.lighter.orderbook.history_reconstructed(
            ...     "BTC",
            ...     start=datetime.now(timezone.utc) - timedelta(hours=1),
            ...     end=datetime.now(timezone.utc)
            ... )
            >>> for ob in snapshots:
            ...     print(ob.timestamp, "Best bid:", ob.bids[0].px, "Best ask:", ob.asks[0].px)
            >>>
            >>> # Get only final state
            >>> [final] = client.lighter.orderbook.history_reconstructed(
            ...     "BTC", start=start, end=end, emit_all=False
            ... )
        """
        if emit_all:
            return list(
                self.iterate_tick_history(symbol, start=start, end=end, depth=depth, **kwargs)
            )
        symbol = self._resolve_symbol(symbol, kwargs)
        path = f"{self._base_path}/orderbook/{self._coin_transform(symbol)}/history"
        params: Optional[dict] = self._tick_page_params(start, end)
        book = OrderBookReconstructor()
        while params:
            response = self._http.get(path, params=params)
            deltas, params = self._tick_page(book, response, params)
            for delta in deltas:
                book.apply_delta(delta)
        return [book.get_snapshot(depth)]

    async def ahistory_reconstructed(
        self,
        symbol: str,
        *,
        start: Timestamp,
        end: Timestamp,
        depth: Optional[int] = None,
        emit_all: bool = True,
        **kwargs,
    ) -> list[ReconstructedOrderBook]:
        """Async version of history_reconstructed(). See history_reconstructed() for details."""
        if emit_all:
            return [
                snapshot
                async for snapshot in self.aiterate_tick_history(
                    symbol, start=start, end=end, depth=depth, **kwargs
                )
            ]
        symbol = self._resolve_symbol(symbol, kwargs)
        path = f"{self._base_path}/orderbook/{self._coin_transform(symbol)}/history"
        params: Optional[dict] = self._tick_page_params(start, end)
        book = OrderBookReconstructor()
        while params:
            response = await self._http.aget(path, params=params)
            deltas, params = self._tick_page(book, response, params)
            for delta in deltas:
                book.apply_delta(delta)
        return [book.get_snapshot(depth)]

    def iterate_reconstructed(
        self,
        symbol: str,
        *,
        start: Timestamp,
        end: Timestamp,
        depth: Optional[int] = None,
        **kwargs,
    ) -> Iterator[ReconstructedOrderBook]:
        """
        Iterate over reconstructed orderbook states (memory-efficient).

        Fetches every page of tick data and yields snapshots one at a time.
        Use this for large time ranges to avoid loading all snapshots into memory.

        Args:
            symbol: The symbol (e.g., 'BTC', 'ETH')
            start: Start timestamp (required)
            end: End timestamp (required)
            depth: Maximum price levels to include

        Yields:
            Reconstructed orderbook snapshots

        Example:
            >>> for snapshot in client.lighter.orderbook.iterate_reconstructed(
            ...     "BTC", start=start, end=end
            ... ):
            ...     process(snapshot)
            ...     if some_condition:
            ...         break  # Early exit if needed
        """
        yield from self.iterate_tick_history(symbol, start=start, end=end, depth=depth, **kwargs)

    def create_reconstructor(self) -> OrderBookReconstructor:
        """
        Create a reconstructor for streaming tick-level data.

        Returns an OrderBookReconstructor instance that you can use
        to process tick data incrementally or with custom logic.

        Returns:
            A new OrderBookReconstructor instance

        Example:
            >>> reconstructor = client.lighter.orderbook.create_reconstructor()
            >>> tick_data = client.lighter.orderbook.history_tick("BTC", start=start, end=end)
            >>>
            >>> # Memory-efficient iteration
            >>> for snapshot in reconstructor.iterate(tick_data.checkpoint, tick_data.deltas):
            ...     # Process each snapshot
            ...     if some_condition(snapshot):
            ...         break  # Early exit if needed
        """
        return OrderBookReconstructor()

    def iterate_tick_history(
        self,
        symbol: str,
        *,
        start: Timestamp,
        end: Timestamp,
        depth: Optional[int] = None,
        **kwargs,
    ) -> Iterator[ReconstructedOrderBook]:
        """
        Iterate over tick-level orderbook history with automatic pagination.

        This generator automatically handles pagination, fetching up to 1,000 deltas
        per API request and yielding reconstructed orderbook snapshots one at a time.
        Memory-efficient for processing large time ranges.

        Args:
            symbol: The symbol (e.g., 'BTC', 'ETH')
            start: Start timestamp (required)
            end: End timestamp (required)
            depth: Maximum price levels to include in output snapshots

        Yields:
            Reconstructed orderbook snapshots

        Example:
            >>> # Process one minute of tick data with automatic pagination
            >>> for snapshot in client.lighter.orderbook.iterate_tick_history(
            ...     "BTC",
            ...     start=datetime.now(timezone.utc) - timedelta(minutes=1),
            ...     end=datetime.now(timezone.utc)
            ... ):
            ...     print(snapshot.timestamp, "Mid:", snapshot.mid_price)
            ...     if some_condition:
            ...         break  # Early exit supported
            >>>
            >>> # Collect all snapshots (caution: memory usage for large ranges)
            >>> snapshots = list(client.lighter.orderbook.iterate_tick_history(
            ...     "BTC", start=start, end=end
            ... ))
        """
        symbol = self._resolve_symbol(symbol, kwargs)
        path = f"{self._base_path}/orderbook/{self._coin_transform(symbol)}/history"
        params: Optional[dict] = self._tick_page_params(start, end)
        if params["start"] >= params["end"]:
            return
        book = OrderBookReconstructor()
        while params:
            response = self._http.get(path, params=params)
            first_page = "cursor" not in params
            deltas, params = self._tick_page(book, response, params)
            if first_page:
                yield book.get_snapshot(depth)
            for delta in deltas:
                book.apply_delta(delta)
                yield book.get_snapshot(depth)

    async def aiterate_tick_history(
        self,
        symbol: str,
        *,
        start: Timestamp,
        end: Timestamp,
        depth: Optional[int] = None,
        **kwargs,
    ) -> AsyncIterator[ReconstructedOrderBook]:
        """
        Async iterate over tick-level orderbook history with automatic pagination.

        This async generator automatically handles pagination, fetching up to 1,000 deltas
        per API request and yielding reconstructed orderbook snapshots one at a time.
        Memory-efficient for processing large time ranges.

        Args:
            symbol: The symbol (e.g., 'BTC', 'ETH')
            start: Start timestamp (required)
            end: End timestamp (required)
            depth: Maximum price levels to include in output snapshots

        Yields:
            Reconstructed orderbook snapshots

        Example:
            >>> # Process one minute of tick data with automatic pagination
            >>> async for snapshot in client.lighter.orderbook.aiterate_tick_history(
            ...     "BTC",
            ...     start=datetime.now(timezone.utc) - timedelta(minutes=1),
            ...     end=datetime.now(timezone.utc)
            ... ):
            ...     print(snapshot.timestamp, "Mid:", snapshot.mid_price)
            ...     if some_condition:
            ...         break  # Early exit supported
        """
        symbol = self._resolve_symbol(symbol, kwargs)
        path = f"{self._base_path}/orderbook/{self._coin_transform(symbol)}/history"
        params: Optional[dict] = self._tick_page_params(start, end)
        if params["start"] >= params["end"]:
            return
        book = OrderBookReconstructor()
        while params:
            response = await self._http.aget(path, params=params)
            first_page = "cursor" not in params
            deltas, params = self._tick_page(book, response, params)
            if first_page:
                yield book.get_snapshot(depth)
            for delta in deltas:
                book.apply_delta(delta)
                yield book.get_snapshot(depth)

    @staticmethod
    def _resolve_symbol(symbol, kwargs):
        import warnings

        if "coin" in kwargs:
            warnings.warn(
                "'coin' is deprecated, use 'symbol' instead",
                DeprecationWarning,
                stacklevel=3,
            )
            if symbol is None:
                symbol = kwargs.pop("coin")
            else:
                kwargs.pop("coin")
        return symbol
