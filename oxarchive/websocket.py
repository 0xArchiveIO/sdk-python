"""
WebSocket client for 0xarchive real-time streaming and historical replay.

For large dataset downloads, use the S3 Parquet bulk export at
https://0xarchive.io/data. The server has discontinued WebSocket bulk
streaming, so the deprecated ``stream()``, ``multi_stream()`` and
``stream_stop()`` methods only return the server's error.

Examples:
    Real-time streaming:
        >>> ws = OxArchiveWs(WsOptions(api_key="ox_..."))
        >>> await ws.connect()
        >>> ws.on_orderbook(lambda coin, ob: print(f"{coin}: {ob.mid_price}"))
        >>> ws.subscribe_orderbook("BTC")

    Every connection selects API version ``2026-10-01`` (the ``version``
    connection parameter): error messages carry ``error_code``, and Lighter
    replay rows have the same shapes as the live messages.

    Live Lighter data (books default to one per second):
        >>> ws.on_lighter_orderbook(lambda coin, ob: print(f"Lighter {coin}: {ob.mid_price}"))
        >>> ws.subscribe_lighter_orderbook("BTC", interval_ms=250)
        >>> ws.subscribe_lighter_trades("BTC")

    Live Lighter on Robinhood Chain data (same message shapes, own handlers):
        >>> ws.on_rh_lighter_orderbook(lambda coin, ob: print(f"RH {coin}: {ob.mid_price}"))
        >>> ws.subscribe_rh_lighter_orderbook("AAPL-USDG")
        >>> ws.subscribe_rh_lighter_trades("BTC")

    Pending Hyperliquid transactions (Pro, Scale and Enterprise plans), served
    only at ``wss://stream.0xarchive.io/ws``:
        >>> mempool = OxArchiveWs(WsOptions(api_key="ox_...", ws_url=STREAM_WS_URL))
        >>> await mempool.connect()
        >>> mempool.on_mempool(lambda symbol, items: print(symbol, len(items)))
        >>> mempool.subscribe_mempool("BTC")

    Historical replay:
        >>> ws = OxArchiveWs(WsOptions(api_key="ox_..."))
        >>> await ws.connect()
        >>> ws.on_historical_data(lambda coin, ts, data: print(f"{ts}: {data}"))
        >>> await ws.replay("orderbook", "BTC", start=time.time()*1000 - 86400000, speed=10)

    Multi-channel replay (synchronized timeline):
        >>> ws = OxArchiveWs(WsOptions(api_key="ox_..."))
        >>> await ws.connect()
        >>> ws.on_replay_snapshot(lambda ch, coin, ts, data: print(f"Initial {ch}: {data}"))
        >>> ws.on_historical_data(lambda coin, ts, data: print(f"{ts}: {data}"))
        >>> await ws.multi_replay(
        ...     ["orderbook", "trades", "funding"], "BTC",
        ...     start=time.time()*1000 - 86400000, speed=10
        ... )
"""

from __future__ import annotations

import asyncio
import json
import logging
import warnings
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Callable, Coroutine, Literal, Mapping, Optional, Set, Union
from urllib.parse import urlencode

try:
    from websockets.asyncio.client import connect as ws_connect, ClientConnection
    from websockets.exceptions import ConnectionClosed
    from websockets.protocol import State as WsState
except ImportError:
    raise ImportError(
        "WebSocket support requires the 'websockets' package (>=14.0). "
        "Install with: pip install oxarchive[websocket]"
    )

from .http import API_VERSION
from .types import (
    LighterLiveTrade,
    LighterMarketContext,
    LighterMarketContextUpdate,
    Liquidation,
    MempoolItem,
    OrderBook,
    OrderbookDelta,
    PriceLevel,
    Trade,
    WsChannel,
    WsConnectionState,
    WsData,
    WsL4Snapshot,
    WsL4Batch,
    WsError,
    WsMempoolData,
    WsOutcomeSettled,
    WsPong,
    WsSubscribed,
    WsUnsubscribed,
    WsReplayStarted,
    WsReplayPaused,
    WsReplayResumed,
    WsReplayCompleted,
    WsReplayStopped,
    WsHistoricalData,
    WsHistoricalTickData,
    WsReplaySnapshot,
    WsStreamStarted,
    WsStreamProgress,
    WsHistoricalBatch,
    WsStreamCompleted,
    WsStreamStopped,
    WsGapDetected,
    TimestampedRecord,
)

logger = logging.getLogger("oxarchive.websocket")

DEFAULT_WS_URL = "wss://api.0xarchive.io/ws"
"""The client default: every channel except ``mempool``, and every replay."""

STREAM_WS_URL = "wss://stream.0xarchive.io/ws"
"""The only endpoint that serves ``mempool``, with the same API key and
protocol as :data:`DEFAULT_WS_URL`. It serves a subset of the live channels;
a channel it does not serve, and every replay, is answered with a
:class:`~oxarchive.types.WsError` naming :data:`DEFAULT_WS_URL`. ``mempool``
has no replay on any endpoint. Use one
client per endpoint: ``WsOptions(api_key=..., ws_url=STREAM_WS_URL)``."""

DEFAULT_PING_INTERVAL = 30
DEFAULT_RECONNECT_DELAY = 1.0
DEFAULT_MAX_RECONNECT_ATTEMPTS = 10


@dataclass(frozen=True)
class WsChannelSpec:
    """What one WebSocket channel offers, as ``GET /v1/capabilities`` lists it.

    Attributes:
        venue: The venue (``"hyperliquid"``, ``"hip3"``, ``"hip4"``,
            ``"spot"``, ``"lighter"`` or ``"rh-lighter"``).
        datatype: The capabilities datatype the channel carries.
        live: A subscription streams it live.
        replay: A replay serves its history.
        bulk_replay: The replay is bulk: single-channel only (not part of a
            multi-channel replay), ``speed`` is ignored and ``replay.seek`` is
            refused. It opens with an ``l4_snapshot`` from the nearest
            checkpoint at or before ``start`` and continues with ordered
            ``l4_batch`` messages.
        ws_endpoint: The WebSocket endpoint that serves the channel, when it
            is not the default endpoint (:data:`STREAM_WS_URL` for
            ``mempool``). ``None`` means the default endpoint,
            ``wss://api.0xarchive.io/ws``.
        plans: The plans that include the channel, when that is not every
            plan (``("pro", "scale", "enterprise")`` for ``mempool``). ``None``
            means every plan, Free included.
    """

    venue: str
    datatype: str
    live: bool
    replay: bool
    bulk_replay: bool = False
    ws_endpoint: Optional[str] = None
    plans: Optional[tuple[str, ...]] = None


def _both(venue: str, datatype: str, *, bulk: bool = False) -> WsChannelSpec:
    return WsChannelSpec(venue, datatype, live=True, replay=True, bulk_replay=bulk)


def _live_only(
    venue: str,
    datatype: str,
    *,
    ws_endpoint: Optional[str] = None,
    plans: Optional[tuple[str, ...]] = None,
) -> WsChannelSpec:
    return WsChannelSpec(
        venue, datatype, live=True, replay=False, ws_endpoint=ws_endpoint, plans=plans
    )


def _replay_only(venue: str, datatype: str) -> WsChannelSpec:
    return WsChannelSpec(venue, datatype, live=False, replay=True)


def _rest_only(venue: str, datatype: str) -> WsChannelSpec:
    return WsChannelSpec(venue, datatype, live=False, replay=False)


WS_CHANNELS: Mapping[str, WsChannelSpec] = MappingProxyType(
    {
        # Hyperliquid core
        "orderbook": _both("hyperliquid", "l2_orderbook"),
        "orderbook_full": _both("hyperliquid", "l2_full_depth", bulk=True),
        "l4_diffs": _both("hyperliquid", "l4_diffs", bulk=True),
        "l4_orders": _both("hyperliquid", "l4_orders", bulk=True),
        "trades": _both("hyperliquid", "trades"),
        "candles": _replay_only("hyperliquid", "candles"),
        "funding": _both("hyperliquid", "funding"),
        "open_interest": _both("hyperliquid", "oi"),
        "liquidations": _both("hyperliquid", "liquidations"),
        "ticker": _live_only("hyperliquid", "ticker"),
        "all_tickers": _live_only("hyperliquid", "ticker"),
        "mempool": _live_only(
            "hyperliquid",
            "mempool",
            ws_endpoint=STREAM_WS_URL,
            plans=("pro", "scale", "enterprise"),
        ),
        # HIP-3
        "hip3_orderbook": _both("hip3", "l2_orderbook"),
        "hip3_orderbook_full": _both("hip3", "l2_full_depth", bulk=True),
        "hip3_l4_diffs": _both("hip3", "l4_diffs", bulk=True),
        "hip3_l4_orders": _both("hip3", "l4_orders", bulk=True),
        "hip3_trades": _both("hip3", "trades"),
        "hip3_candles": _replay_only("hip3", "candles"),
        "hip3_funding": _both("hip3", "funding"),
        "hip3_open_interest": _both("hip3", "oi"),
        "hip3_liquidations": _both("hip3", "liquidations"),
        # HIP-4
        "hip4_orderbook": _replay_only("hip4", "l2_orderbook"),
        "hip4_l4_diffs": _both("hip4", "l4_diffs", bulk=True),
        "hip4_l4_orders": _both("hip4", "l4_orders", bulk=True),
        "hip4_trades": _both("hip4", "trades"),
        "hip4_open_interest": _replay_only("hip4", "oi"),
        # Hyperliquid spot
        "spot_orderbook": _live_only("spot", "l2_orderbook"),
        "spot_l4_diffs": _both("spot", "l4_diffs", bulk=True),
        "spot_l4_orders": _both("spot", "l4_orders", bulk=True),
        "spot_trades": _live_only("spot", "trades"),
        "spot_twap": _rest_only("spot", "twap"),
        # Lighter
        "lighter_orderbook": _both("lighter", "l2_orderbook"),
        "lighter_l3_orderbook": _replay_only("lighter", "l3_orderbook"),
        "lighter_trades": _both("lighter", "trades"),
        "lighter_candles": _replay_only("lighter", "candles"),
        "lighter_funding": _both("lighter", "funding"),
        "lighter_open_interest": _both("lighter", "oi"),
        # Lighter on Robinhood Chain
        "rh_lighter_orderbook": _both("rh-lighter", "l2_orderbook"),
        "rh_lighter_trades": _both("rh-lighter", "trades"),
        "rh_lighter_candles": _replay_only("rh-lighter", "candles"),
        "rh_lighter_funding": _both("rh-lighter", "funding"),
        "rh_lighter_open_interest": _both("rh-lighter", "oi"),
    }
)
"""Every WebSocket channel and what it offers, mirroring ``GET /v1/capabilities``
(``client.capabilities()``, the ``ws_channels``, ``live`` and ``replay`` of
each row). The SDK refuses, before sending, a live subscription to a channel
whose ``live`` is false, a replay of a channel whose ``replay`` is false, and a
bulk-replay channel inside :meth:`OxArchiveWs.multi_replay`. A channel missing
from this table is sent as given and the server decides.

``hip4_orderbook`` and ``hip4_open_interest`` replay but do not stream live.
``spot_twap`` neither streams nor replays: capabilities lists spot TWAP as REST
only (``client.spot.twap``), and it is kept here so that subscribing to it
fails with that explanation instead of waiting for messages that never come.

``mempool`` streams live only, and only at the endpoint in its ``ws_endpoint``
(:data:`STREAM_WS_URL`) with the plans in its ``plans``. The server decides
both: elsewhere a subscribe is answered with a :class:`~oxarchive.types.WsError`
whose ``error_code`` is ``"endpoint_unsupported"``, and on another plan with
``"forbidden"``."""

LIVE_CHANNELS: frozenset[str] = frozenset(c for c, spec in WS_CHANNELS.items() if spec.live)
"""Channels a subscription streams live."""

REPLAY_CHANNELS: frozenset[str] = frozenset(c for c, spec in WS_CHANNELS.items() if spec.replay)
"""Channels a replay serves."""

BULK_REPLAY_CHANNELS: frozenset[str] = frozenset(
    c for c, spec in WS_CHANNELS.items() if spec.bulk_replay
)
"""Channels whose replay is bulk: single-channel only, ``speed`` ignored,
``replay.seek`` refused (every L4 channel and both full-depth L2 channels)."""

LIGHTER_LIVE_CHANNELS: frozenset[str] = frozenset(
    {
        "lighter_orderbook",
        "lighter_trades",
        "lighter_open_interest",
        "lighter_funding",
    }
)
"""Lighter channels that support live subscriptions (and historical replay)."""

LIGHTER_REPLAY_ONLY_CHANNELS: frozenset[str] = frozenset(
    {
        "lighter_candles",
        "lighter_l3_orderbook",
    }
)
"""Lighter channels available through historical replay, not live subscription."""

LIGHTER_REPLAY_CHANNELS: frozenset[str] = LIGHTER_LIVE_CHANNELS | LIGHTER_REPLAY_ONLY_CHANNELS
"""All six Lighter channels; each supports historical replay."""

LIGHTER_SUBSCRIPTION_ERROR = (
    "lighter_candles and lighter_l3_orderbook support replay, not live subscriptions. "
    "Use REST for current data or a replay request for stored history."
)

RH_LIGHTER_LIVE_CHANNELS: frozenset[str] = frozenset(
    {
        "rh_lighter_orderbook",
        "rh_lighter_trades",
        "rh_lighter_open_interest",
        "rh_lighter_funding",
    }
)
"""Lighter on Robinhood Chain channels that support live subscriptions (and
historical replay). Live messages use the same shapes as the mainnet
``lighter_*`` live channels."""

RH_LIGHTER_REPLAY_ONLY_CHANNELS: frozenset[str] = frozenset({"rh_lighter_candles"})
"""Lighter on Robinhood Chain channels available through historical replay only."""

RH_LIGHTER_REPLAY_CHANNELS: frozenset[str] = (
    RH_LIGHTER_LIVE_CHANNELS | RH_LIGHTER_REPLAY_ONLY_CHANNELS
)
"""All five Lighter on Robinhood Chain channels; each supports historical replay."""

RH_LIGHTER_SUBSCRIPTION_ERROR = (
    "rh_lighter_candles supports replay, not live subscriptions. "
    "Use REST for current data or a replay request for stored history."
)

LIGHTER_BOOK_CHANNELS: frozenset[str] = frozenset({"lighter_orderbook", "rh_lighter_orderbook"})
"""Live book channels that accept ``interval_ms``."""

LIGHTER_BOOK_INTERVAL_MIN_MS = 100
"""Smallest ``interval_ms`` accepted on a ``lighter_orderbook`` or
``rh_lighter_orderbook`` subscription."""

LIGHTER_BOOK_INTERVAL_MAX_MS = 5000
"""Largest ``interval_ms`` accepted on a ``lighter_orderbook`` or
``rh_lighter_orderbook`` subscription."""

LIGHTER_BOOK_INTERVAL_DEFAULT_MS = 1000
"""Book interval the server uses when ``interval_ms`` is left out."""

CORE_L4_REPLAY_CHANNELS: frozenset[str] = frozenset({"l4_diffs", "l4_orders"})
"""Hyperliquid core L4 channels. Every L4 channel now replays; see
:data:`L4_REPLAY_CHANNELS`."""

L4_REPLAY_CHANNELS: frozenset[str] = frozenset(
    {
        "l4_diffs",
        "l4_orders",
        "hip3_l4_diffs",
        "hip3_l4_orders",
        "hip4_l4_diffs",
        "hip4_l4_orders",
        "spot_l4_diffs",
        "spot_l4_orders",
    }
)
"""L4 channels (Hyperliquid core, HIP-3, HIP-4 and spot). Each streams live
and replays: a replay opens with one ``l4_snapshot`` and continues with ordered
``l4_batch`` messages."""

L4_LIVE_ONLY_CHANNELS: frozenset[str] = frozenset()
"""Deprecated and empty: every L4 channel now replays (:data:`L4_REPLAY_CHANNELS`)."""

L4_LIVE_ONLY_ERROR = (
    "Deprecated: every L4 channel now supports historical replay. "
    "This message is no longer raised."
)
"""Deprecated: no longer raised."""

FULL_DEPTH_L2_CHANNELS: frozenset[str] = frozenset({"orderbook_full", "hip3_orderbook_full"})
"""Full-depth L2 book channels (Hyperliquid core and HIP-3), aggregated from
the order-level book. A live subscription or a replay opens with an
``l4_snapshot`` of every price level, followed by ``l4_batch`` messages of
changed levels."""

BULK_REPLAY_MULTI_CHANNEL_ERROR = (
    "{channel} replays on its own: L4 and full-depth replay is single-channel only. "
    "Call replay() for it, separately from the other channels."
)
"""Raised by :meth:`OxArchiveWs.multi_replay` for a bulk-replay channel."""

NOT_REPLAYABLE_ERROR = (
    "{channel} does not support historical replay; it streams live only. "
    "client.capabilities() lists what each channel offers."
)
"""Raised by :meth:`OxArchiveWs.replay` for a channel without replay."""

NOT_LIVE_ERROR = (
    "{channel} supports replay, not live subscriptions. "
    "Use REST for current data or a replay request for stored history."
)
"""Raised by :meth:`OxArchiveWs.subscribe` for a replay-only channel."""

REST_ONLY_ERROR = (
    "{channel} does not support historical replay or live subscriptions; its data "
    "is served over REST. client.capabilities() lists what each channel offers."
)
"""Raised by :meth:`OxArchiveWs.subscribe` and :meth:`OxArchiveWs.replay` for a
channel that neither streams nor replays (``spot_twap``)."""


# Large dataset downloads: the S3 Parquet bulk export.
_BULK_EXPORT_URL = "https://0xarchive.io/data"


def _bulk_stream_deprecation(name: str) -> str:
    """Deprecation message for the discontinued WebSocket bulk streaming API."""
    return (
        f"OxArchiveWs.{name}() is deprecated because the server has discontinued "
        "WebSocket bulk streaming. For large dataset downloads, use the S3 Parquet "
        f"bulk export at {_BULK_EXPORT_URL}."
    )


def _validate_replay_channel(channel: WsChannel, *, multi: bool = False) -> None:
    """Reject replays :data:`WS_CHANNELS` says the server refuses, before anything is sent.

    A channel without replay is refused, and so is a bulk-replay channel
    (L4 and full depth) inside a multi-channel replay. A channel the table
    does not list is left to the server.
    """
    spec = WS_CHANNELS.get(channel)
    if spec is None:
        return
    if not spec.replay:
        error = NOT_REPLAYABLE_ERROR if spec.live else REST_ONLY_ERROR
        raise ValueError(error.format(channel=channel))
    if multi and spec.bulk_replay:
        raise ValueError(BULK_REPLAY_MULTI_CHANNEL_ERROR.format(channel=channel))


def _validate_live_subscription(channel: WsChannel, interval_ms: Optional[int] = None) -> None:
    """Reject live subscriptions the server would refuse, before any state changes.

    Channels without live data (:data:`WS_CHANNELS` entries whose ``live`` is
    false: ``candles``, ``hip3_candles``, ``hip4_orderbook``,
    ``hip4_open_interest``, ``lighter_candles``, ``lighter_l3_orderbook``,
    ``rh_lighter_candles`` and ``spot_twap``) are refused, and
    ``interval_ms`` is accepted only on ``lighter_orderbook`` and
    ``rh_lighter_orderbook``, as an integer between
    ``LIGHTER_BOOK_INTERVAL_MIN_MS`` and ``LIGHTER_BOOK_INTERVAL_MAX_MS``.
    """
    if channel in LIGHTER_REPLAY_ONLY_CHANNELS:
        raise ValueError(LIGHTER_SUBSCRIPTION_ERROR)
    if channel in RH_LIGHTER_REPLAY_ONLY_CHANNELS:
        raise ValueError(RH_LIGHTER_SUBSCRIPTION_ERROR)
    spec = WS_CHANNELS.get(channel)
    if spec is not None and not spec.live:
        error = NOT_LIVE_ERROR if spec.replay else REST_ONLY_ERROR
        raise ValueError(error.format(channel=channel))
    if interval_ms is None:
        return
    if channel not in LIGHTER_BOOK_CHANNELS:
        book = (
            "rh_lighter_orderbook"
            if channel in RH_LIGHTER_REPLAY_CHANNELS
            else "lighter_orderbook"
        )
        raise ValueError(f"interval_ms is only supported on {book}.")
    if isinstance(interval_ms, bool) or not isinstance(interval_ms, int):
        raise ValueError(
            f"interval_ms must be an integer number of milliseconds (got {interval_ms!r})."
        )
    if not LIGHTER_BOOK_INTERVAL_MIN_MS <= interval_ms <= LIGHTER_BOOK_INTERVAL_MAX_MS:
        raise ValueError(
            f"interval_ms must be between {LIGHTER_BOOK_INTERVAL_MIN_MS} and "
            f"{LIGHTER_BOOK_INTERVAL_MAX_MS} for {channel} (got {interval_ms!r}). "
            "Leave it out for one book a second."
        )


# Server idle timeout is 60 seconds. The SDK sends pings every 30 seconds
# to keep the connection alive. The websockets library also automatically
# responds to WebSocket protocol-level ping frames from the server.


@dataclass
class WsOptions:
    """WebSocket connection options.

    The server sends WebSocket ping frames every 30 seconds and will disconnect
    idle connections after 60 seconds. This SDK automatically handles keep-alive
    by sending application-level pings at the configured interval.

    Attributes:
        api_key: Your 0xarchive API key
        ws_url: WebSocket server URL (default: wss://api.0xarchive.io/ws). The
            ``mempool`` channel is served only at :data:`STREAM_WS_URL`.
        auto_reconnect: Automatically reconnect on disconnect (default: True)
        reconnect_delay: Initial reconnect delay in seconds (default: 1.0)
        max_reconnect_attempts: Maximum reconnection attempts (default: 10)
        ping_interval: Interval between keep-alive pings in seconds (default: 30)
    """

    api_key: str
    ws_url: str = DEFAULT_WS_URL
    auto_reconnect: bool = True
    reconnect_delay: float = DEFAULT_RECONNECT_DELAY
    max_reconnect_attempts: int = DEFAULT_MAX_RECONNECT_ATTEMPTS
    ping_interval: float = DEFAULT_PING_INTERVAL


MessageHandler = Callable[
    [
        Union[
            WsSubscribed,
            WsUnsubscribed,
            WsPong,
            WsError,
            WsData,
            WsL4Snapshot,
            WsL4Batch,
            WsOutcomeSettled,
            WsMempoolData,
        ]
    ],
    None,
]
OrderbookHandler = Callable[[str, OrderBook], None]
TradesHandler = Callable[[str, list[Trade]], None]
LiquidationsHandler = Callable[[str, list[Liquidation]], None]
MempoolHandler = Callable[[Optional[str], list[MempoolItem]], None]
OutcomeSettledHandler = Callable[[WsOutcomeSettled], None]
LighterMarketContextHandler = Callable[[WsChannel, str, LighterMarketContext], None]
StateHandler = Callable[[WsConnectionState], None]
ErrorHandler = Callable[[Exception], None]

# Replay handlers
HistoricalDataHandler = Callable[[str, int, Any], None]  # coin, timestamp, data
ReplayDataHandler = Callable[[WsChannel, str, int, Any], None]  # channel, coin, timestamp, record
HistoricalTickDataHandler = Callable[[str, dict, list[OrderbookDelta]], None]  # coin, checkpoint, deltas
ReplaySnapshotHandler = Callable[[WsChannel, str, int, dict], None]  # channel, coin, timestamp, data
ReplayStartHandler = Callable[[WsChannel, str, int, int, float], None]  # channel, coin, start, end, speed
ReplayCompleteHandler = Callable[[WsChannel, str, int], None]  # channel, coin, snapshots_sent

# Bulk stream handlers (deprecated: the server has discontinued bulk streaming)
BatchHandler = Callable[[str, list[TimestampedRecord]], None]
StreamStartHandler = Callable[[WsChannel, str, int, int], None]  # channel, coin, start, end
StreamProgressHandler = Callable[[int], None]  # snapshots_sent
StreamCompleteHandler = Callable[[WsChannel, str, int], None]  # channel, coin, snapshots_sent

# Gap detection handler
GapHandler = Callable[[WsChannel, str, int, int, int], None]  # channel, coin, gap_start, gap_end, duration_minutes


def _required_number(raw: dict, *keys: str, what: str) -> str:
    """Return a reported numeric field as a string, or raise when the frame omits it.

    A missing price or size is not a zero: emitting "0" would hand callers a fabricated
    value that is indistinguishable from a reported zero. The message handler logs the
    error and drops the frame, the same way a malformed Lighter frame fails validation.
    """
    for key in keys:
        value = raw.get(key)
        if value is not None and value != "":
            return str(value)
    raise ValueError(f"{what} frame without {'/'.join(keys)}: {raw!r:.200}")


def _transform_trade(coin: str, raw: dict) -> Trade:
    """Transform raw Hyperliquid trade format to SDK Trade type.

    Raw WebSocket format: { coin, side, px, sz, time, hash, tid, users: [maker, taker] }
    Historical replay format: { coin, side, price, size, time, hash, tradeId, userAddress, ... }
    SDK format: { coin, side, price, size, timestamp, tx_hash, trade_id, maker_address, taker_address }
    """
    from datetime import datetime

    # Check if already in SDK format (from REST API or historical replay)
    if "price" in raw and "size" in raw:
        # Map camelCase keys from WebSocket to snake_case for Pydantic
        mapped = {
            "coin": raw.get("coin", coin),
            "side": raw.get("side", "B"),
            "price": raw.get("price"),
            "size": raw.get("size"),
            "timestamp": raw.get("timestamp") or (datetime.utcfromtimestamp(raw.get("time", 0) / 1000).isoformat() + "Z" if raw.get("time") else None),
            "tx_hash": raw.get("tx_hash") or raw.get("hash"),
            "trade_id": raw.get("trade_id") or raw.get("tradeId"),
            "order_id": raw.get("order_id") or raw.get("orderId"),
            "crossed": raw.get("crossed"),
            "fee": raw.get("fee"),
            "fee_token": raw.get("fee_token") or raw.get("feeToken"),
            "closed_pnl": raw.get("closed_pnl") or raw.get("closedPnl"),
            "direction": raw.get("direction"),
            "start_position": raw.get("start_position") or raw.get("startPosition"),
            "user_address": raw.get("user_address") or raw.get("userAddress"),
            "maker_address": raw.get("maker_address"),
            "taker_address": raw.get("taker_address"),
        }
        # Remove None values to let Pydantic use defaults
        mapped = {k: v for k, v in mapped.items() if v is not None}
        return Trade(**mapped)

    # Transform from Hyperliquid raw format
    time_ms = raw.get("time")
    timestamp = datetime.utcfromtimestamp(time_ms / 1000).isoformat() + "Z" if time_ms else None

    # Extract maker/taker addresses from users array
    # WebSocket trades have: users: [maker_address, taker_address]
    users = raw.get("users", [])
    maker_address = users[0] if len(users) > 0 else None
    taker_address = users[1] if len(users) > 1 else None

    return Trade(
        coin=raw.get("coin", coin),
        side=raw.get("side", "B"),
        price=_required_number(raw, "px", what="trade"),
        size=_required_number(raw, "sz", what="trade"),
        timestamp=timestamp,
        tx_hash=raw.get("hash"),
        trade_id=raw.get("tid"),
        maker_address=maker_address,
        taker_address=taker_address,
        # user_address is for fill-level data (REST API), not market-level WebSocket trades
        user_address=raw.get("user_address"),
    )


def _transform_trades(coin: str, raw_data: list) -> list[Trade]:
    """Transform a list of raw trades to SDK Trade types."""
    if not isinstance(raw_data, list):
        return [_transform_trade(coin, raw_data)]
    return [_transform_trade(coin, t) for t in raw_data]


def _transform_lighter_trade(coin: str, raw: dict[str, Any]) -> Trade:
    """Map one live ``lighter_trades`` leg to the SDK Trade type.

    Each leg is one side of a trade: ``users`` holds that side's Lighter
    account index, ``oid`` its order id and ``crossed`` marks the taker leg.
    Lighter's live stream carries no fee, fee token, realized PnL or direction,
    so those stay ``None``.
    """
    from datetime import datetime, timezone

    leg = LighterLiveTrade.model_validate({**raw, "coin": raw.get("coin") or coin})
    return Trade(
        coin=leg.coin,
        side=leg.side,
        price=leg.px,
        size=leg.sz,
        timestamp=datetime.fromtimestamp(leg.time / 1000, tz=timezone.utc),
        tx_hash=leg.hash,
        trade_id=leg.tid,
        order_id=leg.oid,
        crossed=leg.crossed,
        fee=leg.fee,
        fee_token=leg.fee_token,
        closed_pnl=leg.closed_pnl,
        direction=leg.dir,
        start_position=leg.start_position,
        account_index=leg.account_index,
    )


def _transform_lighter_trades(coin: str, raw_data: Any) -> list[Trade]:
    """Map a live ``lighter_trades`` payload (a list of legs) to Trade records."""
    if isinstance(raw_data, dict):
        return [_transform_lighter_trade(coin, raw_data)]
    if not isinstance(raw_data, list):
        return []
    return [_transform_lighter_trade(coin, leg) for leg in raw_data if isinstance(leg, dict)]


def _transform_lighter_market_context(coin: str, raw: Any) -> LighterMarketContextUpdate:
    """Parse a live ``lighter_open_interest`` / ``lighter_funding`` payload."""
    if not isinstance(raw, dict):
        raise ValueError("expected an object with 'coin' and 'ctx'")
    return LighterMarketContextUpdate.model_validate(
        {"coin": raw.get("coin") or coin, "ctx": raw.get("ctx") or {}}
    )


def decode_lighter_payload(channel: str, coin: str, data: Any) -> Any:
    """Decode a Lighter or Lighter on Robinhood Chain payload with the live parsers.

    Live and replayed messages of these channels share one shape, so the same
    decoding applies to ``data`` from a live message, a ``historical_data``
    message and a ``replay_snapshot``:

    - ``lighter_orderbook``, ``rh_lighter_orderbook``: :class:`OrderBook`
    - ``lighter_trades``, ``rh_lighter_trades``: ``list[Trade]``, one per leg
    - ``lighter_open_interest``, ``lighter_funding`` and their
      ``rh_lighter_*`` counterparts: :class:`LighterMarketContextUpdate`

    Any other channel's payload (``lighter_candles``,
    ``lighter_l3_orderbook``, ``rh_lighter_candles`` and every non-Lighter
    channel) is returned unchanged.
    """
    if channel in ("lighter_orderbook", "rh_lighter_orderbook") and isinstance(data, dict):
        return _transform_orderbook(coin, data)
    if channel in ("lighter_trades", "rh_lighter_trades"):
        return _transform_lighter_trades(coin, data)
    if channel in (
        "lighter_open_interest",
        "lighter_funding",
        "rh_lighter_open_interest",
        "rh_lighter_funding",
    ) and isinstance(data, dict):
        return _transform_lighter_market_context(coin, data)
    return data


def _transform_liquidation(coin: str, raw: dict) -> Liquidation:
    """Transform a single liquidation fill row to a Liquidation.

    Liquidations stream over WebSocket as fill rows with ``is_liquidation: true``,
    sharing the trades wire shape. The maker is the liquidated user; the taker
    is the liquidator. We map both naming styles (raw Hyperliquid ``users``
    array; SDK-shaped historical replay payload).
    """
    from datetime import datetime

    # SDK-shaped (REST API or historical replay): already snake_case fields.
    if "liquidated_user" in raw:
        return Liquidation.model_validate({**raw, "coin": raw.get("coin", coin)})

    # Wire shape mirrors trades: { coin, side, px, sz, time, hash, tid, users: [maker, taker], ... }
    time_ms = raw.get("time")
    timestamp = (
        datetime.utcfromtimestamp(time_ms / 1000).isoformat() + "Z" if time_ms else None
    )
    users = raw.get("users") or []
    liquidated = users[0] if len(users) > 0 else (raw.get("liquidated_user") or "")
    liquidator = users[1] if len(users) > 1 else (raw.get("liquidator_user") or "")

    # Liquidation, like Trade, uses the Hyperliquid 'A'/'B' convention on the
    # wire. Default to 'B' (buy) for any unexpected value rather than guessing.
    side: Literal["A", "B"] = "A" if raw.get("side") == "A" else "B"

    return Liquidation(
        coin=raw.get("coin", coin),
        timestamp=timestamp or datetime.utcnow().isoformat() + "Z",
        liquidated_user=liquidated,
        liquidator_user=liquidator,
        price=_required_number(raw, "px", "price", what="liquidation"),
        size=_required_number(raw, "sz", "size", what="liquidation"),
        side=side,
        mark_price=raw.get("mark_price"),
        closed_pnl=raw.get("closedPnl") or raw.get("closed_pnl"),
        direction=raw.get("dir") or raw.get("direction"),
        trade_id=raw.get("tid") or raw.get("trade_id"),
        tx_hash=raw.get("hash") or raw.get("tx_hash"),
    )


def _transform_liquidations(coin: str, raw_data) -> list[Liquidation]:
    """Transform raw liquidation payload(s) into a list of Liquidation."""
    if isinstance(raw_data, list):
        # Some payloads may include non-liquidation fills mixed in. The server
        # already filters but be defensive.
        out: list[Liquidation] = []
        for item in raw_data:
            if not isinstance(item, dict):
                continue
            if item.get("is_liquidation") is False:
                continue
            out.append(_transform_liquidation(coin, item))
        return out
    if isinstance(raw_data, dict):
        return [_transform_liquidation(coin, raw_data)]
    return []


def _transform_orderbook(coin: str, raw: dict) -> OrderBook:
    """Transform raw Hyperliquid orderbook format to SDK OrderBook type.

    Raw format: { coin, levels: [[{px, sz, n}, ...], [{px, sz, n}, ...]], time }
    SDK format: { coin, timestamp, bids: [{px, sz, n}], asks: [{px, sz, n}], mid_price, spread, spread_bps }
    """
    from datetime import datetime

    # Check if already in SDK format (from REST API or historical replay)
    if "bids" in raw and "asks" in raw:
        return OrderBook(**raw)

    # Transform from Hyperliquid raw format
    # levels is [[{px, sz, n}, ...], [{px, sz, n}, ...]] where [0]=bids, [1]=asks
    levels = raw.get("levels", [[], []])
    time_ms = raw.get("time")

    bids = []
    asks = []

    if len(levels) >= 2:
        # levels[0] = bids, levels[1] = asks
        # Each level is already {px, sz, n} object
        for level in levels[0] or []:
            if isinstance(level, dict):
                bids.append(PriceLevel(px=_required_number(level, "px", what="order book level"), sz=_required_number(level, "sz", what="order book level"), n=int(level.get("n", 0))))
        for level in levels[1] or []:
            if isinstance(level, dict):
                asks.append(PriceLevel(px=_required_number(level, "px", what="order book level"), sz=_required_number(level, "sz", what="order book level"), n=int(level.get("n", 0))))

    # Calculate mid price and spread
    mid_price = None
    spread = None
    spread_bps = None

    if bids and asks:
        best_bid = float(bids[0].px)
        best_ask = float(asks[0].px)
        mid = (best_bid + best_ask) / 2
        mid_price = str(mid)
        spread = str(best_ask - best_bid)
        spread_bps = f"{((best_ask - best_bid) / mid * 10000):.2f}"

    # Convert timestamp
    if time_ms:
        timestamp = datetime.utcfromtimestamp(time_ms / 1000).isoformat() + "Z"
    else:
        timestamp = datetime.utcnow().isoformat() + "Z"

    return OrderBook(
        coin=coin,
        timestamp=timestamp,
        bids=bids,
        asks=asks,
        mid_price=mid_price,
        spread=spread,
        spread_bps=spread_bps,
    )


class OxArchiveWs:
    """WebSocket client for supported live data and historical replay."""

    def __init__(self, options: WsOptions):
        """Initialize the WebSocket client.

        Args:
            options: WebSocket connection options
        """
        self.options = options
        self._ws: Optional[ClientConnection] = None
        self._state: WsConnectionState = "disconnected"
        self._subscriptions: Set[str] = set()
        # Per-subscription options re-sent on reconnect (e.g. interval_ms).
        self._subscription_options: dict[str, dict[str, Any]] = {}
        self._reconnect_attempts = 0
        self._running = False
        self._ping_task: Optional[asyncio.Task] = None
        self._receive_task: Optional[asyncio.Task] = None
        # Subscribe and unsubscribe frames sent in the background by the
        # non-async methods; held here because asyncio keeps only weak
        # references to tasks, and flushed by disconnect().
        self._pending_sends: Set[asyncio.Task[None]] = set()

        # Event handlers
        self._on_message: Optional[MessageHandler] = None
        self._on_orderbook: Optional[OrderbookHandler] = None
        self._on_trades: Optional[TradesHandler] = None
        self._on_liquidations: Optional[LiquidationsHandler] = None
        self._on_l4_snapshot: Optional[Callable[[str, str, dict], None]] = None
        self._on_l4_batch: Optional[Callable[[str, str, list], None]] = None
        self._on_outcome_settled: Optional[OutcomeSettledHandler] = None
        self._on_lighter_orderbook: Optional[OrderbookHandler] = None
        self._on_lighter_trades: Optional[TradesHandler] = None
        self._on_lighter_market_context: Optional[LighterMarketContextHandler] = None
        self._on_rh_lighter_orderbook: Optional[OrderbookHandler] = None
        self._on_rh_lighter_trades: Optional[TradesHandler] = None
        self._on_rh_lighter_market_context: Optional[LighterMarketContextHandler] = None
        self._on_mempool: Optional[MempoolHandler] = None
        self._on_state_change: Optional[StateHandler] = None
        self._on_error: Optional[ErrorHandler] = None
        self._on_open: Optional[Callable[[], None]] = None
        self._on_close: Optional[Callable[[int, str], None]] = None

        # Replay handlers (Option B)
        self._on_historical_data: Optional[HistoricalDataHandler] = None
        self._on_replay_data: Optional[ReplayDataHandler] = None
        self._on_historical_tick_data: Optional[HistoricalTickDataHandler] = None
        self._on_replay_snapshot: Optional[ReplaySnapshotHandler] = None
        self._on_replay_start: Optional[ReplayStartHandler] = None
        self._on_replay_complete: Optional[ReplayCompleteHandler] = None

        # Bulk stream handlers (deprecated: the server has discontinued bulk streaming)
        self._on_batch: Optional[BatchHandler] = None
        self._on_stream_start: Optional[StreamStartHandler] = None
        self._on_stream_progress: Optional[StreamProgressHandler] = None
        self._on_stream_complete: Optional[StreamCompleteHandler] = None

        # Gap detection handler
        self._on_gap: Optional[GapHandler] = None

    @property
    def state(self) -> WsConnectionState:
        """Get current connection state."""
        return self._state

    @property
    def is_connected(self) -> bool:
        """Check if connected."""
        return self._ws is not None and self._ws.state == WsState.OPEN

    async def connect(self) -> None:
        """Connect to the WebSocket server."""
        self._running = True
        await self._connect()

    async def _connect(self) -> None:
        """Internal connect method."""
        self._set_state("connecting")

        url = self._connection_url()

        try:
            # Increase max_size to 50MB for large Lighter orderbook data with high granularity
            # Lighter tick data with full depth (~3700 levels) can exceed 14MB per message
            self._ws = await ws_connect(url, max_size=50 * 1024 * 1024)
            self._reconnect_attempts = 0
            self._set_state("connected")

            if self._on_open:
                self._on_open()

            # Resubscribe to all channels
            await self._resubscribe()

            # Start ping and receive tasks
            self._ping_task = asyncio.create_task(self._ping_loop())
            self._receive_task = asyncio.create_task(self._receive_loop())

        except Exception as e:
            logger.error(f"Connection failed: {e}")
            if self._on_error:
                self._on_error(e)
            if self.options.auto_reconnect and self._running:
                await self._schedule_reconnect()
            else:
                self._set_state("disconnected")

    def _connection_url(self) -> str:
        """The connection URL: ``ws_url`` plus the API key and the API version."""
        separator = "&" if "?" in self.options.ws_url else "?"
        query = urlencode({"apiKey": self.options.api_key, "version": API_VERSION})
        return f"{self.options.ws_url}{separator}{query}"

    async def disconnect(self) -> None:
        """Disconnect from the WebSocket server.

        Subscribe and unsubscribe calls made just before are sent first (for
        up to 2 seconds), so an unsubscribe followed by ``disconnect()`` reaches
        the server.
        """
        if self._pending_sends:
            await asyncio.wait(set(self._pending_sends), timeout=2)
        self._running = False
        self._set_state("disconnected")

        if self._ping_task:
            self._ping_task.cancel()
            self._ping_task = None

        if self._receive_task:
            self._receive_task.cancel()
            self._receive_task = None

        if self._ws:
            await self._ws.close(1000, "Client disconnect")
            self._ws = None

    def subscribe(
        self,
        channel: WsChannel,
        coin: Optional[str] = None,
        *,
        interval_ms: Optional[int] = None,
    ) -> None:
        """Subscribe to a supported live channel.

        Args:
            channel: Channel type
            coin: Coin symbol (required for coin-specific channels; optional
                on ``mempool``, where leaving it out subscribes to every
                pending transaction our Hyperliquid node receives)
            interval_ms: ``lighter_orderbook`` and ``rh_lighter_orderbook``
                only. Send the newest book at most once per this many
                milliseconds (100 to 5000). Leave it out for one book a
                second. Each book sent is one metered message.

        Raises:
            ValueError: If ``channel`` has no live data in :data:`WS_CHANNELS`
                (``candles``, ``hip3_candles``, ``hip4_orderbook``,
                ``hip4_open_interest``, ``lighter_candles``,
                ``lighter_l3_orderbook``, ``rh_lighter_candles`` or
                ``spot_twap``), or if
                ``interval_ms`` is passed for another channel than
                ``lighter_orderbook`` or ``rh_lighter_orderbook``, is not an
                integer, or is out of range.
        """
        _validate_live_subscription(channel, interval_ms)
        self._remember_subscription(channel, coin, interval_ms)

        if self.is_connected:
            self._send_in_background(self._send_subscribe(channel, coin, interval_ms))

    async def subscribe_async(
        self,
        channel: WsChannel,
        coin: Optional[str] = None,
        *,
        interval_ms: Optional[int] = None,
    ) -> None:
        """Subscribe asynchronously to a supported live channel.

        Takes the same arguments as :meth:`subscribe` and refuses the same
        channels.
        """
        _validate_live_subscription(channel, interval_ms)
        self._remember_subscription(channel, coin, interval_ms)

        if self.is_connected:
            await self._send_subscribe(channel, coin, interval_ms)

    def subscribe_orderbook(self, coin: str) -> None:
        """Subscribe to order book updates for a coin."""
        self.subscribe("orderbook", coin)

    def subscribe_trades(self, coin: str) -> None:
        """Subscribe to trades for a coin."""
        self.subscribe("trades", coin)

    def subscribe_ticker(self, coin: str) -> None:
        """Subscribe to ticker updates for a coin."""
        self.subscribe("ticker", coin)

    def subscribe_all_tickers(self) -> None:
        """Subscribe to all tickers."""
        self.subscribe("all_tickers")

    def unsubscribe(self, channel: WsChannel, coin: Optional[str] = None) -> None:
        """Unsubscribe from a channel."""
        key = self._subscription_key(channel, coin)
        self._subscriptions.discard(key)
        self._subscription_options.pop(key, None)

        if self.is_connected:
            self._send_in_background(self._send_unsubscribe(channel, coin))

    async def unsubscribe_async(self, channel: WsChannel, coin: Optional[str] = None) -> None:
        """Unsubscribe from a channel (async version)."""
        key = self._subscription_key(channel, coin)
        self._subscriptions.discard(key)
        self._subscription_options.pop(key, None)

        if self.is_connected:
            await self._send_unsubscribe(channel, coin)

    def unsubscribe_orderbook(self, coin: str) -> None:
        """Unsubscribe from order book updates for a coin."""
        self.unsubscribe("orderbook", coin)

    def unsubscribe_trades(self, coin: str) -> None:
        """Unsubscribe from trades for a coin."""
        self.unsubscribe("trades", coin)

    def unsubscribe_ticker(self, coin: str) -> None:
        """Unsubscribe from ticker updates for a coin."""
        self.unsubscribe("ticker", coin)

    def unsubscribe_all_tickers(self) -> None:
        """Unsubscribe from all tickers."""
        self.unsubscribe("all_tickers")

    # -- Liquidations (now realtime + replay) --------------------------------

    def subscribe_liquidations(self, coin: str) -> None:
        """Subscribe to live Hyperliquid liquidations for a coin.

        Each item shares the trades wire shape (a fill row with
        ``is_liquidation: true``). Use :py:meth:`on_liquidations` to receive
        decoded :class:`~oxarchive.types.Liquidation` records.
        """
        self.subscribe("liquidations", coin)

    def unsubscribe_liquidations(self, coin: str) -> None:
        """Unsubscribe from live Hyperliquid liquidations for a coin."""
        self.unsubscribe("liquidations", coin)

    def subscribe_hip3_liquidations(self, coin: str) -> None:
        """Subscribe to live HIP-3 liquidations for a coin (case-sensitive)."""
        self.subscribe("hip3_liquidations", coin)

    def unsubscribe_hip3_liquidations(self, coin: str) -> None:
        """Unsubscribe from live HIP-3 liquidations for a coin."""
        self.unsubscribe("hip3_liquidations", coin)

    # -- Full-depth L2 (Hyperliquid core and HIP-3) --------------------------

    def subscribe_orderbook_full(self, coin: str) -> None:
        """Subscribe to the live full-depth Hyperliquid L2 book for a coin.

        Every price level, not just the top 20. The server first sends an
        ``l4_snapshot`` whose ``data`` holds ``bids`` and ``asks`` (each level
        ``{"px", "sz", "n"}``) with level counts, totals, ``mid_price``,
        ``spread`` and ``spread_bps``, then ``l4_batch`` messages whose items
        are changed levels ``{"side", "px", "sz", "n", "bn"}``; a level whose
        ``sz`` is 0 has been removed. Receive them with :meth:`on_l4_snapshot`
        and :meth:`on_l4_batch`, applying batches in the order received.
        Stored history replays over the same messages
        (``replay("orderbook_full", ...)``) and is also served over REST by
        ``l2_orderbook.history()`` and ``l2_orderbook.diffs()``.
        """
        self.subscribe("orderbook_full", coin)

    def unsubscribe_orderbook_full(self, coin: str) -> None:
        """Unsubscribe from the live full-depth Hyperliquid L2 book."""
        self.unsubscribe("orderbook_full", coin)

    def subscribe_hip3_orderbook_full(self, coin: str) -> None:
        """Subscribe to the live full-depth HIP-3 L2 book (case-sensitive coin).

        Same messages as :meth:`subscribe_orderbook_full`.
        """
        self.subscribe("hip3_orderbook_full", coin)

    def unsubscribe_hip3_orderbook_full(self, coin: str) -> None:
        """Unsubscribe from the live full-depth HIP-3 L2 book."""
        self.unsubscribe("hip3_orderbook_full", coin)

    # -- HIP-4 outcome markets -----------------------------------------------

    def subscribe_hip4_orderbook(self, coin: str) -> None:
        """Subscribe to the live HIP-4 L2 book for a per-side coin.

        The channel does not stream live (``/v1/capabilities``), so this
        raises ``ValueError`` before anything is sent. Replay its stored
        history with ``replay("hip4_orderbook", coin, ...)``, read the current
        book with ``client.hyperliquid.hip4.orderbook.get()``, or follow the
        book live on ``hip4_l4_diffs``.
        """
        self.subscribe("hip4_orderbook", coin)

    def unsubscribe_hip4_orderbook(self, coin: str) -> None:
        """Unsubscribe from the live HIP-4 L2 book for a per-side coin."""
        self.unsubscribe("hip4_orderbook", coin)

    def subscribe_hip4_trades(self, coin: str) -> None:
        """Subscribe to live HIP-4 trades for a per-side coin."""
        self.subscribe("hip4_trades", coin)

    def unsubscribe_hip4_trades(self, coin: str) -> None:
        """Unsubscribe from live HIP-4 trades for a per-side coin."""
        self.unsubscribe("hip4_trades", coin)

    def subscribe_hip4_open_interest(self, coin: str) -> None:
        """Subscribe to live HIP-4 per-side open interest for a coin.

        The channel does not stream live (``/v1/capabilities``), so this
        raises ``ValueError`` before anything is sent. Replay its stored
        history with ``replay("hip4_open_interest", coin, ...)`` or read it
        with ``client.hyperliquid.hip4.open_interest``.
        """
        self.subscribe("hip4_open_interest", coin)

    def unsubscribe_hip4_open_interest(self, coin: str) -> None:
        """Unsubscribe from live HIP-4 per-side open-interest ticks."""
        self.unsubscribe("hip4_open_interest", coin)

    def subscribe_hip4_l4_diffs(self, coin: str) -> None:
        """Subscribe to live HIP-4 L4 orderbook diffs (history replays too).

        On subscribe the server first pushes an ``l4_snapshot`` followed by a
        stream of ``l4_batch`` messages.
        """
        self.subscribe("hip4_l4_diffs", coin)

    def unsubscribe_hip4_l4_diffs(self, coin: str) -> None:
        """Unsubscribe from HIP-4 L4 orderbook diffs."""
        self.unsubscribe("hip4_l4_diffs", coin)

    def subscribe_hip4_l4_orders(self, coin: str) -> None:
        """Subscribe to live HIP-4 L4 order lifecycle events (history replays too)."""
        self.subscribe("hip4_l4_orders", coin)

    def unsubscribe_hip4_l4_orders(self, coin: str) -> None:
        """Unsubscribe from HIP-4 L4 order lifecycle events."""
        self.unsubscribe("hip4_l4_orders", coin)

    # -- Hyperliquid spot ----------------------------------------------------

    def subscribe_spot_orderbook(self, coin: str) -> None:
        """Subscribe to live spot L2 orderbook for a pair.

        ``coin`` is the dashed canonical symbol (e.g. ``"HYPE-USDC"``,
        ``"PURR-USDC"``). The server resolves dashed to wire format internally.
        """
        self.subscribe("spot_orderbook", coin)

    def unsubscribe_spot_orderbook(self, coin: str) -> None:
        """Unsubscribe from live spot L2 orderbook for a pair."""
        self.unsubscribe("spot_orderbook", coin)

    def subscribe_spot_trades(self, coin: str) -> None:
        """Subscribe to live spot trades for a pair."""
        self.subscribe("spot_trades", coin)

    def unsubscribe_spot_trades(self, coin: str) -> None:
        """Unsubscribe from live spot trades for a pair."""
        self.unsubscribe("spot_trades", coin)

    def subscribe_spot_l4_diffs(self, coin: str) -> None:
        """Subscribe to live spot L4 orderbook diffs (history replays too).

        On subscribe the server first pushes an initial L4 snapshot followed
        by a stream of batched diff messages.
        """
        self.subscribe("spot_l4_diffs", coin)

    def unsubscribe_spot_l4_diffs(self, coin: str) -> None:
        """Unsubscribe from spot L4 orderbook diffs."""
        self.unsubscribe("spot_l4_diffs", coin)

    def subscribe_spot_l4_orders(self, coin: str) -> None:
        """Subscribe to live spot L4 order lifecycle events (history replays too)."""
        self.subscribe("spot_l4_orders", coin)

    def unsubscribe_spot_l4_orders(self, coin: str) -> None:
        """Unsubscribe from spot L4 order lifecycle events."""
        self.unsubscribe("spot_l4_orders", coin)

    def subscribe_spot_twap(self, coin: str) -> None:
        """Subscribe to live spot TWAP status updates for a pair.

        Spot TWAP statuses are served over REST only (``/v1/capabilities``),
        so this raises ``ValueError`` before anything is sent. Read them with
        ``client.spot.twap.history()`` or ``client.spot.twap.by_user()``.
        """
        self.subscribe("spot_twap", coin)

    def unsubscribe_spot_twap(self, coin: str) -> None:
        """Unsubscribe from live spot TWAP status updates for a pair."""
        self.unsubscribe("spot_twap", coin)

    # -- Lighter (live) ---------------------------------------------------

    def subscribe_lighter_orderbook(self, coin: str, interval_ms: Optional[int] = None) -> None:
        """Subscribe to live Lighter L2 books for a market.

        Every message is a full top-20 book per side (not a diff), bids and asks
        best first, with ``px``/``sz`` exactly as Lighter publishes them and
        ``n`` always 1 (Lighter does not publish per-level order counts). The
        server sends the newest book at most once per interval: one second by
        default, or ``interval_ms`` between 100 and 5000. Each book sent is one
        metered message. The current book is sent right after subscribing when
        one is available.

        Books arrive on :meth:`on_lighter_orderbook` when it is set, otherwise
        on :meth:`on_orderbook`. Symbols are the Lighter instrument symbols,
        case-insensitive (the server echoes them uppercase).
        """
        self.subscribe("lighter_orderbook", coin, interval_ms=interval_ms)

    def unsubscribe_lighter_orderbook(self, coin: str) -> None:
        """Unsubscribe from live Lighter L2 books for a market."""
        self.unsubscribe("lighter_orderbook", coin)

    def subscribe_lighter_trades(self, coin: str) -> None:
        """Subscribe to live Lighter trades for a market.

        Each trade arrives as two legs (one per side) sharing ``trade_id``;
        ``crossed`` marks the taker leg and ``account_index`` is that side's
        Lighter account. Fee, fee token, realized PnL and direction are ``None``
        in live messages. Live trades are preliminary; the finalized record is
        served by ``client.lighter.trades.list()``.

        Trades arrive on :meth:`on_lighter_trades` when it is set, otherwise on
        :meth:`on_trades`.
        """
        self.subscribe("lighter_trades", coin)

    def unsubscribe_lighter_trades(self, coin: str) -> None:
        """Unsubscribe from live Lighter trades for a market."""
        self.unsubscribe("lighter_trades", coin)

    def subscribe_lighter_open_interest(self, coin: str) -> None:
        """Subscribe to live Lighter market context on ``lighter_open_interest``.

        ``lighter_open_interest`` and ``lighter_funding`` carry the same
        message; subscribe to one of them unless you want each update twice.
        Updates arrive on :meth:`on_lighter_market_context`.
        """
        self.subscribe("lighter_open_interest", coin)

    def unsubscribe_lighter_open_interest(self, coin: str) -> None:
        """Unsubscribe from live Lighter ``lighter_open_interest`` updates."""
        self.unsubscribe("lighter_open_interest", coin)

    def subscribe_lighter_funding(self, coin: str) -> None:
        """Subscribe to live Lighter market context on ``lighter_funding``.

        Carries the same message as ``lighter_open_interest``. Updates arrive
        on :meth:`on_lighter_market_context`.
        """
        self.subscribe("lighter_funding", coin)

    def unsubscribe_lighter_funding(self, coin: str) -> None:
        """Unsubscribe from live Lighter ``lighter_funding`` updates."""
        self.unsubscribe("lighter_funding", coin)

    # -- Lighter on Robinhood Chain (live) -----------------------------------
    #
    # The Robinhood Chain deployment of Lighter has its own channels, with the
    # same live message shapes as the mainnet ``lighter_*`` channels. Its
    # symbols are its own (USDG-quoted; perps like ``BTC``, spot like
    # ``AAPL-USDG``), so these messages have their own handlers. Live
    # Robinhood Chain channels are served at ``wss://api.0xarchive.io/ws``
    # (the client default), not at ``wss://stream.0xarchive.io/ws``.

    def subscribe_rh_lighter_orderbook(self, coin: str, interval_ms: Optional[int] = None) -> None:
        """Subscribe to live Lighter on Robinhood Chain L2 books for a market.

        Same message as ``lighter_orderbook``: a full top-20 book per side,
        the newest one at most once per interval (one second by default, or
        ``interval_ms`` between 100 and 5000). Each book sent is one metered
        message.

        Books arrive on :meth:`on_rh_lighter_orderbook` when it is set,
        otherwise on :meth:`on_orderbook`. Symbols are case-insensitive (the
        server echoes them uppercase).
        """
        self.subscribe("rh_lighter_orderbook", coin, interval_ms=interval_ms)

    def unsubscribe_rh_lighter_orderbook(self, coin: str) -> None:
        """Unsubscribe from live Lighter on Robinhood Chain L2 books for a market."""
        self.unsubscribe("rh_lighter_orderbook", coin)

    def subscribe_rh_lighter_trades(self, coin: str) -> None:
        """Subscribe to live Lighter on Robinhood Chain trades for a market.

        Same message as ``lighter_trades``: two legs per trade sharing
        ``trade_id``. Live trades are preliminary; the finalized record is
        served by ``client.rh_lighter.trades.list()``.

        Trades arrive on :meth:`on_rh_lighter_trades` when it is set, otherwise
        on :meth:`on_trades`.
        """
        self.subscribe("rh_lighter_trades", coin)

    def unsubscribe_rh_lighter_trades(self, coin: str) -> None:
        """Unsubscribe from live Lighter on Robinhood Chain trades for a market."""
        self.unsubscribe("rh_lighter_trades", coin)

    def subscribe_rh_lighter_open_interest(self, coin: str) -> None:
        """Subscribe to live Robinhood Chain market context on ``rh_lighter_open_interest``.

        ``rh_lighter_open_interest`` and ``rh_lighter_funding`` carry the same
        message. Updates arrive on :meth:`on_rh_lighter_market_context`.
        """
        self.subscribe("rh_lighter_open_interest", coin)

    def unsubscribe_rh_lighter_open_interest(self, coin: str) -> None:
        """Unsubscribe from live ``rh_lighter_open_interest`` updates."""
        self.unsubscribe("rh_lighter_open_interest", coin)

    def subscribe_rh_lighter_funding(self, coin: str) -> None:
        """Subscribe to live Robinhood Chain market context on ``rh_lighter_funding``.

        Carries the same message as ``rh_lighter_open_interest``. Updates
        arrive on :meth:`on_rh_lighter_market_context`.
        """
        self.subscribe("rh_lighter_funding", coin)

    def unsubscribe_rh_lighter_funding(self, coin: str) -> None:
        """Unsubscribe from live ``rh_lighter_funding`` updates."""
        self.unsubscribe("rh_lighter_funding", coin)

    # -- Mempool (pending transactions, live only) ---------------------------
    #
    # Served only at ``wss://stream.0xarchive.io/ws`` (:data:`STREAM_WS_URL`),
    # with the Pro, Scale and Enterprise plans. A subscribe sent to the default
    # endpoint is answered with ``endpoint_unsupported``, and one on another
    # plan with ``forbidden``.

    def subscribe_mempool(self, symbol: Optional[str] = None) -> None:
        """Subscribe to pending Hyperliquid transactions, before they are in a block.

        Signed actions (orders, cancels, modifies, TWAPs, leverage changes,
        transfers and every other action type) on every Hyperliquid product,
        as our Hyperliquid node receives them from its peers. Live only: there
        is no replay or history.

        Without ``symbol``, every pending transaction our Hyperliquid node
        receives. With one (``BTC``, ``xyz:TSLA``, ``HYPE-USDC``,
        ``#49720``), only actions that reference that market; an action that
        touches several markets reaches each of their subscriptions whole.
        The unfiltered stream is several megabytes a second before
        compression, and the server limits unfiltered subscriptions: when they
        are at capacity, a subscribe without a symbol is answered with
        ``rate_limited``. Subscribe with a symbol where you can.

        Messages arrive on :meth:`on_mempool` and, as
        :class:`~oxarchive.types.WsMempoolData`, on :meth:`on_message`.
        Connect the client to :data:`STREAM_WS_URL` first.
        """
        self.subscribe("mempool", symbol)

    def unsubscribe_mempool(self, symbol: Optional[str] = None) -> None:
        """Unsubscribe from pending transactions: the unfiltered stream, or one symbol's."""
        self.unsubscribe("mempool", symbol)

    # =========================================================================
    # Historical Replay (Option B) - Like Tardis.dev
    # =========================================================================

    async def replay(
        self,
        channel: WsChannel,
        coin: str,
        start: int,
        end: Optional[int] = None,
        speed: float = 1.0,
        granularity: Optional[str] = None,
        interval: Optional[str] = None,
    ) -> None:
        """Start historical replay with timing preserved.

        Every channel whose :data:`WS_CHANNELS` entry has ``replay`` replays;
        the others (``ticker``, ``all_tickers``, ``spot_orderbook``,
        ``spot_trades``, ``spot_twap`` and ``mempool``) are refused here with
        ``ValueError`` before anything is sent.

        L4 channels (``l4_diffs``, ``l4_orders`` and the ``hip3_``, ``hip4_``
        and ``spot_`` versions) and the full-depth L2 channels
        (``orderbook_full``, ``hip3_orderbook_full``) replay in bulk: one
        ``l4_snapshot`` from the nearest checkpoint at or before ``start``,
        then ordered ``l4_batch`` messages until ``end``, as fast as the
        connection takes them (``speed`` is ignored and :meth:`replay_seek` is
        refused). Full-depth batches carry changed price levels, like the live
        channel. Receive them with :meth:`on_l4_snapshot` and
        :meth:`on_l4_batch`.

        Every other replay arrives on :meth:`on_historical_data` and
        :meth:`on_replay_data`. Lighter and Robinhood Chain replay rows have
        the same shapes as the live messages (a list with one trade leg on the
        trade channels); :meth:`on_replay_data` decodes them.

        Args:
            channel: Data channel to replay
            coin: Trading pair (e.g., 'BTC', 'ETH')
            start: Start timestamp (Unix ms)
            end: End timestamp (Unix ms, defaults to now)
            speed: Playback speed multiplier (1 = real-time, 10 = 10x faster)
            granularity: Data resolution for Lighter orderbook ('checkpoint', '30s', '10s', '1s', 'tick')
            interval: Candle interval for candles channel ('1m', '5m', '15m', '30m', '1h', '4h', '1d', '1w')

        Example:
            >>> await ws.replay("orderbook", "BTC", start=time.time()*1000 - 86400000, speed=10)
            >>> await ws.replay("hip3_l4_diffs", "xyz:TSLA", start=..., end=...)
            >>> await ws.replay("candles", "BTC", start=..., speed=10, interval="15m")

        Raises:
            ValueError: If ``channel`` does not replay (see :data:`WS_CHANNELS`).
        """
        _validate_replay_channel(channel)
        msg = {
            "op": "replay",
            "channel": channel,
            "symbol": coin,
            "start": start,
            "speed": speed,
        }
        if end is not None:
            msg["end"] = end
        if granularity is not None:
            msg["granularity"] = granularity
        if interval is not None:
            msg["interval"] = interval
        await self._send(msg)

    async def replay_pause(self) -> None:
        """Pause the current replay."""
        await self._send({"op": "replay.pause"})

    async def replay_resume(self) -> None:
        """Resume a paused replay."""
        await self._send({"op": "replay.resume"})

    async def replay_seek(self, timestamp: int) -> None:
        """Seek to a specific timestamp in the replay.

        Not available on the bulk L4 and full-depth replays: the server answers
        with a :class:`~oxarchive.types.WsError` whose ``error_code`` is
        ``"unsupported_for_venue"``. Restart the replay at the new start
        instead.

        Args:
            timestamp: Unix timestamp in milliseconds
        """
        await self._send({"op": "replay.seek", "timestamp": timestamp})

    async def replay_stop(self) -> None:
        """Stop the current replay."""
        await self._send({"op": "replay.stop"})

    async def multi_replay(
        self,
        channels: list[WsChannel],
        coin: str,
        start: int,
        end: Optional[int] = None,
        speed: float = 1.0,
    ) -> None:
        """Start a multi-channel historical replay with synchronized timing.

        All channels are replayed in a single interleaved timeline, preserving
        the original timing relationships between different data types. Before
        the timeline begins, the server sends ``replay_snapshot`` messages with
        the initial state for each channel.

        Use ``on_replay_snapshot()`` to receive the initial state snapshots and
        ``on_historical_data()`` to receive the interleaved timeline data. The
        ``channel`` field on each ``historical_data`` message indicates which
        channel the record belongs to.

        All channels must belong to one venue. The bulk L4 and full-depth
        channels replay on their own (see :meth:`replay`) and are refused here.

        Args:
            channels: List of channels to replay together (e.g.,
                ``["orderbook", "trades", "funding"]``).
            coin: Trading pair (e.g., ``'BTC'``, ``'ETH'``, ``'xyz:TSLA'``).
            start: Start timestamp (Unix ms).
            end: End timestamp (Unix ms, defaults to now).
            speed: Playback speed multiplier (1 = real-time, 10 = 10x faster).

        Raises:
            ValueError: If a channel does not replay, or replays only on its
                own (see :data:`WS_CHANNELS`).

        Example:
            >>> await ws.multi_replay(
            ...     ["orderbook", "trades", "funding"],
            ...     "BTC",
            ...     start=int(time.time() * 1000) - 86400000,
            ...     speed=10,
            ... )
        """
        for channel in channels:
            _validate_replay_channel(channel, multi=True)

        msg: dict[str, Any] = {
            "op": "replay",
            "channels": channels,
            "symbol": coin,
            "start": start,
            "speed": speed,
        }
        if end is not None:
            msg["end"] = end
        await self._send(msg)

    # =========================================================================
    # Bulk Streaming (deprecated: the server has discontinued it)
    # =========================================================================

    async def stream(
        self,
        channel: WsChannel,
        coin: str,
        start: int,
        end: int,
        batch_size: int = 1000,
        granularity: Optional[str] = None,
        interval: Optional[str] = None,
    ) -> None:
        """Request a bulk stream. Deprecated: the server has discontinued bulk streaming.

        .. deprecated:: 1.11.0
            The server no longer serves WebSocket bulk streaming. This method
            still sends the request, and the server answers with a
            :class:`~oxarchive.types.WsError` delivered to the ``on_message``
            handler; no data is streamed. For large dataset downloads, use the
            S3 Parquet bulk export at https://0xarchive.io/data. For timed
            playback of history, use :meth:`replay`.

        Calling it emits a :class:`DeprecationWarning`.

        Args:
            channel: Data channel to stream
            coin: Trading pair (e.g., 'BTC', 'ETH')
            start: Start timestamp (Unix ms)
            end: End timestamp (Unix ms)
            batch_size: Records per batch message
            granularity: Data resolution for Lighter orderbook ('checkpoint', '30s', '10s', '1s', 'tick')
            interval: Candle interval for candles channel ('1m', '5m', '15m', '30m', '1h', '4h', '1d', '1w')
        """
        warnings.warn(_bulk_stream_deprecation("stream"), DeprecationWarning, stacklevel=2)
        msg = {
            "op": "stream",
            "channel": channel,
            "symbol": coin,
            "start": start,
            "end": end,
            "batch_size": batch_size,
        }
        if granularity is not None:
            msg["granularity"] = granularity
        if interval is not None:
            msg["interval"] = interval
        await self._send(msg)

    async def stream_stop(self) -> None:
        """Stop a bulk stream. Deprecated: the server has discontinued bulk streaming.

        .. deprecated:: 1.11.0
            No bulk stream can be running, so there is nothing to stop. This
            method still sends the request, and the server answers with a
            :class:`~oxarchive.types.WsError` delivered to the ``on_message``
            handler. For large dataset downloads, use the S3 Parquet bulk
            export at https://0xarchive.io/data.

        Calling it emits a :class:`DeprecationWarning`.
        """
        warnings.warn(_bulk_stream_deprecation("stream_stop"), DeprecationWarning, stacklevel=2)
        await self._send({"op": "stream.stop"})

    async def multi_stream(
        self,
        channels: list[WsChannel],
        coin: str,
        start: int,
        end: int,
        batch_size: int = 1000,
    ) -> None:
        """Request a multi-channel bulk stream. Deprecated: the server has discontinued it.

        .. deprecated:: 1.11.0
            The server no longer serves WebSocket bulk streaming. This method
            still sends the request, and the server answers with a
            :class:`~oxarchive.types.WsError` delivered to the ``on_message``
            handler; no data is streamed. For large dataset downloads, use the
            S3 Parquet bulk export at https://0xarchive.io/data. For timed
            playback of several channels together, use :meth:`multi_replay`.

        Calling it emits a :class:`DeprecationWarning`.

        Args:
            channels: List of channels to stream together (e.g.,
                ``["orderbook", "trades", "open_interest"]``).
            coin: Trading pair (e.g., ``'BTC'``, ``'ETH'``).
            start: Start timestamp (Unix ms).
            end: End timestamp (Unix ms).
            batch_size: Records per batch message.
        """
        warnings.warn(_bulk_stream_deprecation("multi_stream"), DeprecationWarning, stacklevel=2)
        msg: dict[str, Any] = {
            "op": "stream",
            "channels": channels,
            "symbol": coin,
            "start": start,
            "end": end,
            "batch_size": batch_size,
        }
        await self._send(msg)

    # Event handler setters

    def on_message(self, handler: MessageHandler) -> None:
        """Set handler for all messages."""
        self._on_message = handler

    def on_orderbook(self, handler: OrderbookHandler) -> None:
        """Set handler for orderbook data."""
        self._on_orderbook = handler

    def on_trades(self, handler: TradesHandler) -> None:
        """Set handler for trade data."""
        self._on_trades = handler

    def on_liquidations(self, handler: LiquidationsHandler) -> None:
        """Set handler for live liquidation data.

        Fires for both ``liquidations`` (Hyperliquid) and ``hip3_liquidations``
        (HIP-3 nodes). Each callback receives ``(coin, [Liquidation, ...])``.
        """
        self._on_liquidations = handler

    def on_l4_snapshot(self, handler: Callable[[str, str, dict], None]) -> None:
        """Set handler for the initial L4 orderbook snapshot.

        Live L4 subscriptions, live full-depth L2 subscriptions
        (``orderbook_full``, ``hip3_orderbook_full``) and Hyperliquid core L4
        replay emit one ``l4_snapshot`` before any ``l4_batch`` messages; the
        ``channel`` argument tells them apart. The generic
        :meth:`on_message` handler receives a typed :class:`WsL4Snapshot`; this
        dedicated callback keeps the established ``(channel, coin, message)``
        raw-dict shape. ``message["data"]`` holds the book and
        ``message["last_block_number"]`` identifies its applied boundary.
        """
        self._on_l4_snapshot = handler

    def on_l4_batch(self, handler: Callable[[str, str, list], None]) -> None:
        """Set handler for ordered L4 diff/order batches.

        The generic :meth:`on_message` handler receives a typed
        :class:`WsL4Batch`; this dedicated callback keeps the established
        ``(channel, coin, records)`` raw-record shape. Records must be applied
        in the order received. Live batches are emitted in short windows;
        replay batches are delivered in server order. On the full-depth L2
        channels each record is a changed price level, and ``sz`` of 0
        removes the level.
        """
        self._on_l4_batch = handler

    def on_outcome_settled(self, handler: OutcomeSettledHandler) -> None:
        """Set handler for HIP-4 ``outcome_settled`` events.

        The server pushes this once per ``(outcome_id, side)`` and then
        unsubscribes the client from all ``hip4_*`` channels for the settled
        coin. Treat the event as terminal for that coin.
        """
        self._on_outcome_settled = handler

    def on_lighter_orderbook(self, handler: OrderbookHandler) -> None:
        """Set handler for live ``lighter_orderbook`` books.

        Handler receives ``(coin, OrderBook)``. When set, Lighter books go here
        instead of :meth:`on_orderbook`, so a Lighter ``BTC`` book is never
        mixed up with a Hyperliquid ``BTC`` book.
        """
        self._on_lighter_orderbook = handler

    def on_lighter_trades(self, handler: TradesHandler) -> None:
        """Set handler for live ``lighter_trades`` legs.

        Handler receives ``(coin, [Trade, ...])``, two legs per trade sharing
        ``trade_id``. When set, Lighter trades go here instead of
        :meth:`on_trades`. Count trades by distinct ``trade_id``.
        """
        self._on_lighter_trades = handler

    def on_lighter_market_context(self, handler: LighterMarketContextHandler) -> None:
        """Set handler for live ``lighter_open_interest`` / ``lighter_funding`` updates.

        Handler receives ``(channel, coin, LighterMarketContext)``. Both channels
        carry the same message; ``channel`` says which subscription it came from.
        """
        self._on_lighter_market_context = handler

    def on_rh_lighter_orderbook(self, handler: OrderbookHandler) -> None:
        """Set handler for live ``rh_lighter_orderbook`` books (Lighter on Robinhood Chain).

        Handler receives ``(coin, OrderBook)``. When set, Robinhood Chain books
        go here instead of :meth:`on_orderbook`. They never reach
        :meth:`on_lighter_orderbook`, which is for Lighter mainnet only.
        """
        self._on_rh_lighter_orderbook = handler

    def on_rh_lighter_trades(self, handler: TradesHandler) -> None:
        """Set handler for live ``rh_lighter_trades`` legs (Lighter on Robinhood Chain).

        Handler receives ``(coin, [Trade, ...])``, two legs per trade sharing
        ``trade_id``. When set, Robinhood Chain trades go here instead of
        :meth:`on_trades`. They never reach :meth:`on_lighter_trades`.
        """
        self._on_rh_lighter_trades = handler

    def on_rh_lighter_market_context(self, handler: LighterMarketContextHandler) -> None:
        """Set handler for live ``rh_lighter_open_interest`` / ``rh_lighter_funding`` updates.

        Handler receives ``(channel, coin, LighterMarketContext)``, the same
        message shape as the mainnet Lighter channels.
        """
        self._on_rh_lighter_market_context = handler

    def on_mempool(self, handler: MempoolHandler) -> None:
        """Set handler for ``mempool`` messages (pending transactions).

        Handler receives ``(symbol, [MempoolItem, ...])``: the subscription's
        symbol, or ``None`` on the unfiltered stream, and one
        :class:`~oxarchive.types.MempoolItem` per signed action.
        """
        self._on_mempool = handler

    def on_state_change(self, handler: StateHandler) -> None:
        """Set handler for state changes."""
        self._on_state_change = handler

    def on_error(self, handler: ErrorHandler) -> None:
        """Set handler for errors."""
        self._on_error = handler

    def on_open(self, handler: Callable[[], None]) -> None:
        """Set handler for connection open."""
        self._on_open = handler

    def on_close(self, handler: Callable[[int, str], None]) -> None:
        """Set handler for connection close."""
        self._on_close = handler

    # Replay event handlers (Option B)

    def on_historical_data(self, handler: HistoricalDataHandler) -> None:
        """Set handler for historical data points (replay mode).

        Handler receives: (coin, timestamp, data). ``data`` is the record as
        sent, in the channel's live shape: an object, or on ``lighter_trades``
        and ``rh_lighter_trades`` a list with one trade leg. Use
        :meth:`on_replay_data` to also receive the channel and decoded Lighter
        records.
        """
        self._on_historical_data = handler

    def on_replay_data(self, handler: ReplayDataHandler) -> None:
        """Set a handler for replayed records, with the channel they belong to.

        Receives ``(channel, coin, timestamp, record)`` for every
        ``historical_data`` message, alongside :meth:`on_historical_data`.
        Lighter and Robinhood Chain records are decoded with the live parsers
        (see :func:`decode_lighter_payload`): an :class:`OrderBook` on the book
        channels, a ``list[Trade]`` on the trade channels and a
        :class:`LighterMarketContextUpdate` on open interest and funding. Other
        channels' records are passed through as sent.

        Example:
            >>> def on_record(channel, coin, ts, record):
            ...     if channel == "lighter_trades":
            ...         for leg in record:
            ...             print(ts, leg.side, leg.price, leg.account_index)
            >>> ws.on_replay_data(on_record)
        """
        self._on_replay_data = handler

    def on_historical_tick_data(self, handler: HistoricalTickDataHandler) -> None:
        """Set handler for historical tick data (granularity='tick' mode).

        This is for tick-level granularity on Lighter orderbook data.
        Receives a checkpoint (full orderbook) followed by incremental deltas.

        Handler receives: (coin, checkpoint, deltas)
        """
        self._on_historical_tick_data = handler

    def on_replay_snapshot(self, handler: ReplaySnapshotHandler) -> None:
        """Set handler for replay snapshot messages (multi-channel replay).

        In multi-channel replay mode, the server sends a ``replay_snapshot``
        for each channel before the interleaved timeline begins. This provides
        the initial state (e.g., latest orderbook, most recent funding rate,
        current open interest) at the replay start time.

        Handler receives: (channel, coin, timestamp, data)

        Example:
            >>> def handle_snapshot(channel, coin, timestamp, data):
            ...     print(f"Initial {channel} state for {coin} at {timestamp}")
            ...     if channel == "orderbook":
            ...         print(f"  Mid price: {data.get('mid_price')}")
            ...     elif channel == "funding":
            ...         print(f"  Rate: {data.get('funding_rate')}")
            >>> ws.on_replay_snapshot(handle_snapshot)
        """
        self._on_replay_snapshot = handler

    def on_replay_start(self, handler: ReplayStartHandler) -> None:
        """Set handler for replay started event.

        Handler receives: (channel, coin, start, end, speed)
        """
        self._on_replay_start = handler

    def on_replay_complete(self, handler: ReplayCompleteHandler) -> None:
        """Set handler for replay completed event.

        Handler receives: (channel, coin, snapshots_sent)
        """
        self._on_replay_complete = handler

    # Bulk stream event handlers (deprecated: the server has discontinued bulk streaming)

    def on_batch(self, handler: BatchHandler) -> None:
        """Set handler for batched data (bulk stream mode).

        .. deprecated:: 1.11.0
            The server has discontinued bulk streaming, so this handler is
            never called. For large dataset downloads, use the S3 Parquet bulk
            export at https://0xarchive.io/data. Calling it emits a
            :class:`DeprecationWarning`.

        Handler receives: (coin, records) where records is list of TimestampedRecord
        """
        warnings.warn(_bulk_stream_deprecation("on_batch"), DeprecationWarning, stacklevel=2)
        self._on_batch = handler

    def on_stream_start(self, handler: StreamStartHandler) -> None:
        """Set handler for stream started event.

        .. deprecated:: 1.11.0
            The server has discontinued bulk streaming, so this handler is
            never called. Calling it emits a :class:`DeprecationWarning`.

        Handler receives: (channel, coin, start, end)
        """
        warnings.warn(
            _bulk_stream_deprecation("on_stream_start"), DeprecationWarning, stacklevel=2
        )
        self._on_stream_start = handler

    def on_stream_progress(self, handler: StreamProgressHandler) -> None:
        """Set handler for stream progress event.

        .. deprecated:: 1.11.0
            The server has discontinued bulk streaming, so this handler is
            never called. Calling it emits a :class:`DeprecationWarning`.

        Handler receives: (snapshots_sent)
        """
        warnings.warn(
            _bulk_stream_deprecation("on_stream_progress"), DeprecationWarning, stacklevel=2
        )
        self._on_stream_progress = handler

    def on_stream_complete(self, handler: StreamCompleteHandler) -> None:
        """Set handler for stream completed event.

        .. deprecated:: 1.11.0
            The server has discontinued bulk streaming, so this handler is
            never called. Calling it emits a :class:`DeprecationWarning`.

        Handler receives: (channel, coin, snapshots_sent)
        """
        warnings.warn(
            _bulk_stream_deprecation("on_stream_complete"), DeprecationWarning, stacklevel=2
        )
        self._on_stream_complete = handler

    def on_gap(self, handler: GapHandler) -> None:
        """Set handler for gap detected events during replay.

        Called when there's a gap in the historical data exceeding the threshold.
        Thresholds: 2 minutes for orderbook/candles/liquidations, 60 minutes for trades.

        Handler receives: (channel, coin, gap_start, gap_end, duration_minutes)

        Example:
            >>> def handle_gap(channel, coin, gap_start, gap_end, duration_minutes):
            ...     print(f"Gap detected in {channel} {coin}: {duration_minutes} minutes")
            ...     print(f"  From: {datetime.fromtimestamp(gap_start/1000)}")
            ...     print(f"  To:   {datetime.fromtimestamp(gap_end/1000)}")
            >>> ws.on_gap(handle_gap)
        """
        self._on_gap = handler

    # Private methods

    async def _send(self, msg: dict) -> None:
        """Send a message to the server."""
        if self._ws:
            await self._ws.send(json.dumps(msg))

    def _set_state(self, state: WsConnectionState) -> None:
        """Set state and notify handler."""
        self._state = state
        if self._on_state_change:
            self._on_state_change(state)

    def _subscription_key(self, channel: WsChannel, coin: Optional[str]) -> str:
        """Create subscription key.

        Live Lighter symbols (mainnet and Robinhood Chain) are
        case-insensitive on the server, which echoes them uppercase, so their
        keys use the uppercase symbol. ``btc`` and ``BTC`` then name one
        subscription here, as they do on the server.
        """
        if coin and (channel in LIGHTER_LIVE_CHANNELS or channel in RH_LIGHTER_LIVE_CHANNELS):
            coin = coin.upper()
        return f"{channel}:{coin}" if coin else channel

    def _remember_subscription(
        self, channel: WsChannel, coin: Optional[str], interval_ms: Optional[int]
    ) -> None:
        """Record a subscription and its options so a reconnect re-sends them.

        A new subscribe to the same channel and coin replaces the previous one
        on the server, so options left out now are cleared here too.
        """
        key = self._subscription_key(channel, coin)
        self._subscriptions.add(key)
        if interval_ms is not None:
            self._subscription_options[key] = {"interval_ms": interval_ms}
        else:
            self._subscription_options.pop(key, None)

    def _send_in_background(self, send: Coroutine[Any, Any, None]) -> None:
        """Run a subscribe or unsubscribe send without blocking the caller."""
        task = asyncio.create_task(send)
        self._pending_sends.add(task)
        task.add_done_callback(self._send_finished)

    def _send_finished(self, task: asyncio.Task[None]) -> None:
        """Retrieve a background send's outcome. A send that lost the
        connection is dropped: the server forgets a closed connection's
        subscriptions, and a reconnect resubscribes from the remembered set.
        Any other failure goes to the error handler."""
        self._pending_sends.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if not isinstance(exc, Exception) or isinstance(exc, ConnectionClosed):
            return
        if self._on_error:
            self._on_error(exc)
        else:
            logger.warning("WebSocket send failed: %s", exc)

    async def _send_subscribe(
        self,
        channel: WsChannel,
        coin: Optional[str],
        interval_ms: Optional[int] = None,
    ) -> None:
        """Send subscribe message. Wire field is `symbol`; `coin` is the
        deprecated alias kept on the SDK surface for backward compatibility."""
        if self._ws:
            msg: dict[str, Any] = {"op": "subscribe", "channel": channel}
            if coin:
                msg["symbol"] = coin
            if interval_ms is not None:
                msg["interval_ms"] = interval_ms
            await self._ws.send(json.dumps(msg))

    async def _send_unsubscribe(self, channel: WsChannel, coin: Optional[str]) -> None:
        """Send unsubscribe message. Wire field is `symbol`."""
        if self._ws:
            msg = {"op": "unsubscribe", "channel": channel}
            if coin:
                msg["symbol"] = coin
            await self._ws.send(json.dumps(msg))

    async def _resubscribe(self) -> None:
        """Resubscribe to all channels."""
        for key in list(self._subscriptions):
            parts = key.split(":", 1)
            channel = parts[0]
            coin = parts[1] if len(parts) > 1 else None
            options = self._subscription_options.get(key, {})
            await self._send_subscribe(channel, coin, **options)  # type: ignore

    async def _ping_loop(self) -> None:
        """Send periodic pings."""
        try:
            while self._running and self.is_connected:
                await asyncio.sleep(self.options.ping_interval)
                if self._ws:
                    await self._ws.send(json.dumps({"op": "ping"}))
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"Ping error: {e}")

    async def _receive_loop(self) -> None:
        """Receive and process messages."""
        try:
            while self._running and self._ws:
                try:
                    message = await self._ws.recv()
                    self._handle_message(message)
                except ConnectionClosed as e:
                    logger.info(f"Connection closed: {e.code} {e.reason}")
                    if self._on_close:
                        self._on_close(e.code, e.reason)
                    if self.options.auto_reconnect and self._running:
                        await self._schedule_reconnect()
                    else:
                        self._set_state("disconnected")
                    break
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"Receive error: {e}")
            if self._on_error:
                self._on_error(e)

    def _handle_message(self, raw: str) -> None:
        """Handle incoming message."""
        try:
            data = json.loads(raw)
            msg_type = data.get("type")

            if msg_type == "subscribed":
                msg = WsSubscribed(**data)
                if self._on_message:
                    self._on_message(msg)

            elif msg_type == "unsubscribed":
                msg = WsUnsubscribed(**data)
                if self._on_message:
                    self._on_message(msg)

            elif msg_type == "pong":
                msg = WsPong(**data)
                if self._on_message:
                    self._on_message(msg)

            elif msg_type == "error":
                msg = WsError(**data)
                if self._on_message:
                    self._on_message(msg)

            # Pending transactions. The unfiltered stream has no symbol, so
            # these frames have their own model instead of WsData.
            elif msg_type == "data" and data.get("channel") == "mempool":
                mempool = WsMempoolData.model_validate(data)
                if self._on_message:
                    self._on_message(mempool)
                if self._on_mempool:
                    self._on_mempool(mempool.symbol, mempool.data)

            elif msg_type == "data":
                msg = WsData(**data)
                if self._on_message:
                    self._on_message(msg)

                # Call typed handlers
                channel = data.get("channel")
                coin = data.get("coin", "")
                raw_data = data.get("data", {})

                # Live Lighter channels. Books share the Hyperliquid wire shape;
                # trades carry Lighter account indexes; OI and funding carry the
                # same market-context message. The dedicated Lighter handlers take
                # precedence over the generic ones, since a Lighter coin such as
                # "BTC" is otherwise indistinguishable from the Hyperliquid one.
                if channel == "lighter_orderbook" and self._on_lighter_orderbook:
                    self._on_lighter_orderbook(coin, _transform_orderbook(coin, raw_data))

                # Lighter on Robinhood Chain: the same live shapes as mainnet
                # Lighter, delivered to their own handlers (the deployments'
                # symbols collide) and otherwise to the generic ones.
                elif channel == "rh_lighter_orderbook":
                    book_handler = self._on_rh_lighter_orderbook or self._on_orderbook
                    if book_handler:
                        book_handler(coin, _transform_orderbook(coin, raw_data))

                elif channel == "rh_lighter_trades":
                    rh_trades_handler = self._on_rh_lighter_trades or self._on_trades
                    if rh_trades_handler:
                        rh_trades_handler(coin, _transform_lighter_trades(coin, raw_data))

                elif (
                    channel in ("rh_lighter_open_interest", "rh_lighter_funding")
                    and self._on_rh_lighter_market_context
                ):
                    rh_update = _transform_lighter_market_context(coin, raw_data)
                    self._on_rh_lighter_market_context(channel, coin, rh_update.ctx)

                elif channel == "lighter_trades":
                    trades_handler = self._on_lighter_trades or self._on_trades
                    if trades_handler:
                        trades_handler(coin, _transform_lighter_trades(coin, raw_data))

                elif (
                    channel in ("lighter_open_interest", "lighter_funding")
                    and self._on_lighter_market_context
                ):
                    update = _transform_lighter_market_context(coin, raw_data)
                    self._on_lighter_market_context(channel, coin, update.ctx)

                # Map venue-prefixed channel variants to the same typed handler.
                # All orderbook variants (Hyperliquid/HIP-3/HIP-4/Lighter) share
                # the same wire shape; same for trades (Lighter trades are
                # handled above) and liquidations. Users should not have to fall
                # back to on_message just because they subscribed to
                # ``hip4_orderbook`` instead of ``orderbook``.
                elif channel in (
                    "orderbook",
                    "hip3_orderbook",
                    "hip4_orderbook",
                    "lighter_orderbook",
                    "spot_orderbook",
                ) and self._on_orderbook:
                    # Transform raw Hyperliquid format to SDK OrderBook type
                    orderbook = _transform_orderbook(coin, raw_data)
                    self._on_orderbook(coin, orderbook)

                elif channel in (
                    "trades",
                    "hip3_trades",
                    "hip4_trades",
                    "spot_trades",
                ) and self._on_trades:
                    # Transform raw Hyperliquid format to SDK Trade type
                    trades = _transform_trades(coin, raw_data)
                    self._on_trades(coin, trades)

                elif (
                    channel in ("liquidations", "hip3_liquidations")
                    and self._on_liquidations
                ):
                    # Liquidations stream as fill rows with is_liquidation=true,
                    # sharing the trades wire shape.
                    liqs = _transform_liquidations(coin, raw_data)
                    self._on_liquidations(coin, liqs)

            # L4 channel frames: an initial snapshot followed by ordered batches.
            # The generic handler receives typed envelopes; the dedicated handlers
            # retain their established raw payload callback shapes.
            elif msg_type == "l4_snapshot":
                snapshot = WsL4Snapshot.model_validate(data)
                if self._on_message:
                    self._on_message(snapshot)
                if self._on_l4_snapshot:
                    self._on_l4_snapshot(snapshot.channel, snapshot.coin, data)

            elif msg_type == "l4_batch":
                batch = WsL4Batch.model_validate(data)
                if self._on_message:
                    self._on_message(batch)
                if self._on_l4_batch:
                    self._on_l4_batch(batch.channel, batch.coin, batch.data)

            # Replay messages (Option B)
            elif msg_type == "replay_started" and self._on_replay_start:
                # Support both single-channel (channel) and multi-channel (channels)
                channel = data.get("channel") or (data.get("channels", [None])[0])
                self._on_replay_start(
                    channel, data["coin"], data["start"], data["end"], data["speed"]
                )

            elif msg_type == "replay_snapshot" and self._on_replay_snapshot:
                self._on_replay_snapshot(
                    data["channel"], data["coin"], data["timestamp"], data["data"]
                )

            elif msg_type == "historical_data":
                if self._on_historical_data:
                    self._on_historical_data(data["coin"], data["timestamp"], data["data"])
                if self._on_replay_data:
                    channel = data.get("channel")
                    coin = data.get("coin", "")
                    self._on_replay_data(
                        channel,
                        coin,
                        data["timestamp"],
                        decode_lighter_payload(channel, coin, data.get("data")),
                    )

            elif msg_type == "historical_tick_data" and self._on_historical_tick_data:
                msg = WsHistoricalTickData(**data)
                self._on_historical_tick_data(msg.coin, msg.checkpoint, msg.deltas)

            elif msg_type == "replay_completed" and self._on_replay_complete:
                channel = data.get("channel") or (data.get("channels", [None])[0])
                self._on_replay_complete(channel, data["coin"], data["snapshots_sent"])

            # Bulk stream messages (deprecated: the server has discontinued bulk
            # streaming and no longer sends these; kept for compatibility)
            elif msg_type == "stream_started" and self._on_stream_start:
                channel = data.get("channel") or (data.get("channels", [None])[0])
                self._on_stream_start(channel, data["coin"], data["start"], data["end"])

            elif msg_type == "stream_progress" and self._on_stream_progress:
                self._on_stream_progress(data["snapshots_sent"])

            elif msg_type == "historical_batch" and self._on_batch:
                records = [TimestampedRecord(**r) for r in data["data"]]
                self._on_batch(data["coin"], records)

            elif msg_type == "stream_completed" and self._on_stream_complete:
                channel = data.get("channel") or (data.get("channels", [None])[0])
                self._on_stream_complete(channel, data["coin"], data["snapshots_sent"])

            # Gap detection
            elif msg_type == "gap_detected" and self._on_gap:
                self._on_gap(
                    data["channel"],
                    data["coin"],
                    data["gap_start"],
                    data["gap_end"],
                    data["duration_minutes"],
                )

            # HIP-4 outcome settlement (server auto-unsubscribes after sending).
            elif msg_type == "outcome_settled":
                msg = WsOutcomeSettled(**data)
                if self._on_message:
                    self._on_message(msg)
                if self._on_outcome_settled:
                    self._on_outcome_settled(msg)
                # Server auto-unsubscribes; mirror that locally so resubscribes
                # after a reconnect don't try to re-arm a settled market.
                settled_coin = msg.coin
                self._subscriptions = {
                    key
                    for key in self._subscriptions
                    if not (
                        key.startswith("hip4_") and key.endswith(f":{settled_coin}")
                    )
                }

        except Exception as e:
            logger.error(f"Error handling message: {e}")

    async def _schedule_reconnect(self) -> None:
        """Schedule a reconnection attempt."""
        if self._reconnect_attempts >= self.options.max_reconnect_attempts:
            self._set_state("disconnected")
            return

        self._set_state("reconnecting")
        self._reconnect_attempts += 1

        delay = self.options.reconnect_delay * (2 ** (self._reconnect_attempts - 1))
        logger.info(f"Reconnecting in {delay}s (attempt {self._reconnect_attempts})")

        await asyncio.sleep(delay)
        await self._connect()
