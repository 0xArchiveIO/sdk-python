"""0xarchive API client."""

from __future__ import annotations

import os
from typing import Optional

from .http import HttpClient
from .exchanges import HyperliquidClient, LighterClient, RhLighterClient, SpotClient
from .types import Capability
from .resources import (
    OrderBookResource,
    TradesResource,
    InstrumentsResource,
    FundingResource,
    OpenInterestResource,
    DataQualityResource,
    SecResource,
    SportsResource,
    SymbolsResource,
    Web3Resource,
    WebhooksResource,
)

DEFAULT_BASE_URL = "https://api.0xarchive.io"
DEFAULT_TIMEOUT = 30.0
API_KEY_ENV_VAR = "OXARCHIVE_API_KEY"


class Client:
    """
    0xarchive API client.

    Two venues: Hyperliquid and Lighter. Lighter has two deployments: mainnet
    and Robinhood Chain.

    - `client.hyperliquid` - Hyperliquid perpetuals (order book from 2023-04-15)
      - `client.hyperliquid.hip3` - Hyperliquid HIP-3 builder perps under the Hyperliquid namespace
      - `client.hyperliquid.hip4` - Hyperliquid HIP-4 outcome markets under the Hyperliquid namespace
    - `client.spot` - Hyperliquid spot pairs (trades and candles from 2025-03-22,
      order events and L4 diffs from 2026-03-10; order book and L4 book from
      2026-05-05; no funding, OI, or liquidations)
    - `client.lighter` - Lighter mainnet
    - `client.rh_lighter` - Lighter on Robinhood Chain (USDG-quoted perps and
      spot; trades and liquidations from 2026-06-26; order book, OI and
      funding from 2026-08-22)

    Account positions: `client.hyperliquid.positions`,
    `client.hyperliquid.hip3.positions`, `client.lighter.positions` and
    `client.rh_lighter.positions`.

    Cross-venue: `client.capabilities()` (what each venue serves, per
    datatype), `client.symbols` (the public symbol universe),
    `client.data_quality`, and `client.webhooks` (push delivery; verify
    deliveries with :class:`~oxarchive.WebhookVerifier`).

    Sports odds: `client.sports` (leagues, venues, coverage, events matched
    across venues, and each venue's odds for an event, current or over a
    window).

    SEC EDGAR: `client.sec` (filings with acceptance times to the second and
    the text of their documents, XBRL financial facts as known at any past
    time, and companies), and
    `client.hyperliquid.hip3.filings` (filings of companies with a HIP-3
    market, with each perp's reaction). Build and above.

    Every request sends the API version this SDK is written against
    (``0xArchive-Version: 2026-10-01``). Errors raise
    :class:`~oxarchive.OxArchiveError`, whose ``error_code`` is the stable code
    to branch on.

    Example:
        >>> from oxarchive import Client
        >>>
        >>> client = Client(api_key="0xa_your_api_key")
        >>>
        >>> # Hyperliquid data
        >>> hl_orderbook = client.hyperliquid.orderbook.get("BTC")
        >>> print(f"BTC mid price: {hl_orderbook.mid_price}")
        >>>
        >>> # Lighter data
        >>> lighter_orderbook = client.lighter.orderbook.get("BTC")
        >>>
        >>> # Lighter on Robinhood Chain
        >>> rh_orderbook = client.rh_lighter.orderbook.get("AAPL-USDG")
        >>>
        >>> # Account positions
        >>> positions = client.hyperliquid.positions.get("0x...")
        >>>
        >>> # Hyperliquid HIP-3 data
        >>> hip3_orderbook = client.hyperliquid.hip3.orderbook.get("xyz:TSLA")
        >>>
        >>> # Order book history for the last hour
        >>> from datetime import datetime, timedelta, timezone
        >>> now = datetime.now(timezone.utc)
        >>> history = client.hyperliquid.orderbook.history(
        ...     "ETH", start=now - timedelta(hours=1), end=now
        ... )
        >>>
        >>> # List all instruments
        >>> instruments = client.hyperliquid.instruments.list()

    Async example:
        >>> import asyncio
        >>> from oxarchive import Client
        >>>
        >>> async def main():
        ...     client = Client(api_key="0xa_your_api_key")
        ...     orderbook = await client.hyperliquid.orderbook.aget("BTC")
        ...     print(f"BTC mid price: {orderbook.mid_price}")
        ...     await client.aclose()
        >>>
        >>> asyncio.run(main())

    Legacy usage (deprecated, will be removed in v2.0):
        >>> # These still work but use client.hyperliquid.* instead
        >>> orderbook = client.orderbook.get("BTC")  # deprecated
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        *,
        base_url: Optional[str] = None,
        timeout: Optional[float] = None,
        integration: Optional[str] = None,
        user_agent: Optional[str] = None,
    ):
        """
        Create a new 0xarchive client.

        Args:
            api_key: Your 0xarchive API key. Falls back to the
                ``OXARCHIVE_API_KEY`` environment variable when not provided.
            base_url: Base URL for the API (defaults to https://api.0xarchive.io)
            timeout: Request timeout in seconds (defaults to 30.0)
            integration: Optional integration tag (defaults to OXARCHIVE_INTEGRATION).
            user_agent: Replace the entire generated REST User-Agent.
        """
        resolved_key = api_key or os.getenv(API_KEY_ENV_VAR)
        if not resolved_key:
            raise ValueError(
                "API key is required. Pass api_key=... or set the "
                f"{API_KEY_ENV_VAR} environment variable. "
                "Get a key at https://0xarchive.io/signup"
            )

        self._http = HttpClient(
            base_url=base_url or DEFAULT_BASE_URL,
            api_key=resolved_key,
            timeout=timeout or DEFAULT_TIMEOUT,
            integration=integration,
            user_agent=user_agent,
        )

        # Exchange-specific clients (recommended)
        self.hyperliquid = HyperliquidClient(self._http)
        """Hyperliquid exchange data. Order book from 2023-04-15, every core trade
        from 2025-03-22 10:48 UTC, plus some earlier trades back to 2023-04-15
        03:31 UTC (capped per wallet), funding and open interest from 2023-05-20
        02:50 UTC;
        ``client.capabilities()`` lists every dataset's first instant."""

        self.spot = SpotClient(self._http)
        """Hyperliquid spot pairs. Trades and candles from 2025-03-22; order events
        and L4 diffs from 2026-03-10; order book and L4 book from 2026-05-05
        (PURR-USDC L4 book from 2026-03-11). No funding, OI, or liquidations."""

        self.lighter = LighterClient(self._http)
        """Lighter mainnet data. Trades from 2025-01-17; exact starts vary by
        market and data type (``client.symbols.list()``)."""

        self.rh_lighter = RhLighterClient(self._http)
        """Lighter on Robinhood Chain data (``/v1/rh-lighter``). Trades and
        liquidations from 2026-06-26 20:10:26 UTC; candles from 2026-06-26
        20:10 UTC; order book, open interest and funding from 2026-08-22
        18:43 UTC. Same resources as ``client.lighter``
        except the L3 order book and the L1 account resolver."""

        # Data quality monitoring (cross-exchange)
        self.data_quality = DataQualityResource(self._http)
        """Data quality metrics: status, coverage, incidents, latency, SLA"""

        # Web3 wallet-based authentication
        self.web3 = Web3Resource(self._http)
        """Wallet-based auth: get API keys via SIWE signature"""

        # Public symbol universe (cross-venue discovery)
        self.symbols = SymbolsResource(self._http)
        """Every public symbol across venue families, with coverage dates"""

        # Sports odds matched across venues
        self.sports = SportsResource(self._http)
        """Sports odds: leagues, venues, coverage, events and each venue's
        prices for an event (``client.sports.venues.list()`` gives each
        venue's first served instant)"""

        # SEC EDGAR filings and XBRL financial facts (Build and above)
        self.sec = SecResource(self._http)
        """SEC EDGAR filings (from 1980-01-02) and the text of their documents
        (being loaded: the first date is ``available_from`` on the
        ``sec_documents`` row of :meth:`capabilities`), XBRL financial facts
        as known at any past time (from 2009-04-15), and companies with their
        Hyperliquid markets. Build and above. Source: SEC EDGAR."""

        # Webhooks (push delivery). Delivery needs a paid plan; the estimate
        # and dry-run previews are available on every plan.
        self.webhooks = WebhooksResource(self._http)
        """Webhook endpoints, subscriptions, watched wallets, deliveries and limits"""

        # Legacy resource namespaces (deprecated - use client.hyperliquid.* instead)
        # These will be removed in v2.0
        # Note: Using /v1/hyperliquid base path for backward compatibility
        legacy_base = "/v1/hyperliquid"
        self.orderbook = OrderBookResource(self._http, legacy_base)
        """[DEPRECATED] Use client.hyperliquid.orderbook instead"""

        # Legacy Hyperliquid namespace; same endpoint path as
        # ``client.hyperliquid.trades`` so ``recent()`` is also unavailable here.
        self.trades = TradesResource(self._http, legacy_base, allow_recent=False)
        """[DEPRECATED] Use client.hyperliquid.trades instead"""

        self.instruments = InstrumentsResource(self._http, legacy_base)
        """[DEPRECATED] Use client.hyperliquid.instruments instead"""

        self.funding = FundingResource(self._http, legacy_base)
        """[DEPRECATED] Use client.hyperliquid.funding instead"""

        self.open_interest = OpenInterestResource(self._http, legacy_base)
        """[DEPRECATED] Use client.hyperliquid.open_interest instead"""

    def capabilities(self) -> list[Capability]:
        """
        List what every venue serves, one row per venue and datatype.

        Each :class:`~oxarchive.Capability` names the REST routes and
        WebSocket channels for the datatype, whether it streams live and
        replays, the first served instant (``available_from``), its cadence,
        the largest page and the accepted intervals. The route needs no API
        key and costs no credits. Per-symbol coverage is on
        ``client.symbols.list()``.

        Example:
            >>> rows = client.capabilities()
            >>> replayable = {c for row in rows if row.replay for c in row.ws_channels}
            >>> [row.datatype for row in rows if row.venue == "spot"]
        """
        data = self._http.get("/v1/capabilities")
        return [Capability.model_validate(row) for row in data["data"]]

    async def acapabilities(self) -> list[Capability]:
        """Async version of :meth:`capabilities`."""
        data = await self._http.aget("/v1/capabilities")
        return [Capability.model_validate(row) for row in data["data"]]

    def close(self) -> None:
        """Close the HTTP client and release resources."""
        self._http.close()

    async def aclose(self) -> None:
        """Close the async HTTP client and release resources."""
        await self._http.aclose()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *args) -> None:
        self.close()

    async def __aenter__(self) -> "Client":
        return self

    async def __aexit__(self, *args) -> None:
        await self.aclose()
