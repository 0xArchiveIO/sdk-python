"""Sports odds API resource: leagues, venues, coverage, events and odds."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any, AsyncIterator, Awaitable, Callable, Iterator, List, Optional, Union
from urllib.parse import quote

from .._time import to_unix_ms
from ..http import HttpClient
from ..types import (
    CursorResponse,
    SportsEvent,
    SportsEventDetail,
    SportsEventStatus,
    SportsLeague,
    SportsLines,
    SportsMarketFilter,
    SportsOdds,
    SportsOddsChange,
    SportsOutcomes,
    SportsVenue,
    SportsVenueCoverage,
    Timestamp,
    _record,
)
from ._paging import Params, afollow, fixed_end, follow, now_ms, page_of

SPORTS_PATH = "/v1/sports"
"""Where the sports routes live."""

SPORTS_EVENTS_MAX_LIMIT = 1000
"""Largest page ``client.sports.events.list()`` accepts."""

SPORTS_HISTORY_MAX_LIMIT = 5000
"""Largest page ``client.sports.odds.history()`` accepts."""

SPORTS_MARKETS = frozenset({"moneyline", "spread", "total"})
"""Values ``market`` accepts (see :data:`~oxarchive.SportsMarketFilter`)."""

SPORTS_LINES = frozenset({"main", "all"})
"""Values ``lines`` accepts (see :data:`~oxarchive.SportsLines`)."""

SPORTS_OUTCOMES = frozenset({"canonical", "all"})
"""Values ``outcomes`` accepts (see :data:`~oxarchive.SportsOutcomes`)."""

SPORTS_EVENT_STATUSES = frozenset({"scheduled", "live", "final", "postponed", "cancelled"})
"""Values ``status`` accepts (see :data:`~oxarchive.SportsEventStatus`)."""

_DAY_MS = 86_400_000

VenuesArg = Union[str, Sequence[str], None]
"""One venue slug, several (sent comma-separated), or ``None`` for every served venue."""


def _choice(name: str, value: Optional[str], choices: frozenset[str]) -> Optional[str]:
    if value is not None and value not in choices:
        raise ValueError(f"{name} must be one of {', '.join(sorted(choices))}")
    return value


def _limit(limit: Optional[int], largest: int) -> Optional[int]:
    if limit is not None and (isinstance(limit, bool) or not 1 <= limit <= largest):
        raise ValueError(f"limit must be between 1 and {largest}")
    return limit


def _venue(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError("venue must be a venue slug from client.sports.venues.list()")
    return value.strip()


def _venues(value: VenuesArg) -> Optional[str]:
    """``venues`` as the API takes it: slugs joined by commas, blanks skipped."""
    if value is None:
        return None
    items = [value] if isinstance(value, str) else list(value)
    if not all(isinstance(v, str) for v in items):
        raise ValueError("venues must be a venue slug or a list of venue slugs")
    slugs = [v.strip() for v in items if v.strip()]
    return ",".join(slugs) if slugs else None


def _event_path(event_id: Union[str, uuid.UUID]) -> str:
    """The ``{event_id}`` path segment, percent-encoded."""
    text = str(event_id).strip() if isinstance(event_id, (str, uuid.UUID)) else ""
    if not text:
        raise ValueError("event_id must be a sports event id from client.sports.events.list()")
    return quote(text, safe="")


class SportsLeaguesResource:
    """The leagues at least one served venue lists, as ``client.sports.leagues``.

    Example:
        >>> for league in client.sports.leagues.list():
        ...     print(league.league, league.name, league.venues)
    """

    def __init__(self, http: HttpClient, base_path: str = SPORTS_PATH) -> None:
        self._http = http
        self._path = f"{base_path}/leagues"

    def list(self) -> List[SportsLeague]:
        """List the leagues, each with the served venues that list it."""
        data = self._http.get(self._path)
        return [SportsLeague.model_validate(item) for item in data["data"]]

    async def alist(self) -> List[SportsLeague]:
        """Async version of :meth:`list`."""
        data = await self._http.aget(self._path)
        return [SportsLeague.model_validate(item) for item in data["data"]]


class SportsVenuesResource:
    """The served sports venues, as ``client.sports.venues``.

    Each venue says how it quotes and clocks prices, whether it quotes a bid,
    the fee schedule its ``fee_adjusted`` prices use, and the first instant it
    is served (``available_from``).

    Example:
        >>> for venue in client.sports.venues.list():
        ...     print(venue.venue, venue.price_format, venue.available_from)
    """

    def __init__(self, http: HttpClient, base_path: str = SPORTS_PATH) -> None:
        self._http = http
        self._path = f"{base_path}/venues"

    def list(self) -> List[SportsVenue]:
        """List the served venues."""
        data = self._http.get(self._path)
        return [SportsVenue.model_validate(item) for item in data["data"]]

    async def alist(self) -> List[SportsVenue]:
        """Async version of :meth:`list`."""
        data = await self._http.aget(self._path)
        return [SportsVenue.model_validate(item) for item in data["data"]]


class SportsCoverageResource:
    """Each venue's first served instant and its coverage gaps, as
    ``client.sports.coverage``.

    A gap is an interval when a venue's prices were not collected
    (``not_collected``) or were collected with a known loss (``incomplete``).

    Example:
        >>> for venue in client.sports.coverage.get(venues="kalshi"):
        ...     print(venue.venue, venue.available_from, len(venue.gaps))
    """

    def __init__(self, http: HttpClient, base_path: str = SPORTS_PATH) -> None:
        self._http = http
        self._path = f"{base_path}/coverage"

    @staticmethod
    def _params(venues: VenuesArg, start: Optional[Timestamp], end: Optional[Timestamp]) -> Params:
        return {
            "venues": _venues(venues),
            "start": to_unix_ms(start, "start"),
            "end": to_unix_ms(end, "end"),
        }

    def get(
        self,
        *,
        venues: VenuesArg = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
    ) -> list[SportsVenueCoverage]:
        """Get each venue's first served instant and the gaps in a window.

        Args:
            venues: One venue slug or several (default: every served venue).
            start: Window start (default: 30 days before ``end``). A time
                without a time zone is UTC.
            end: Window end (default: now).
        """
        data = self._http.get(self._path, params=self._params(venues, start, end))
        return [SportsVenueCoverage.model_validate(item) for item in data["data"]]

    async def aget(
        self,
        *,
        venues: VenuesArg = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
    ) -> list[SportsVenueCoverage]:
        """Async version of :meth:`get`."""
        data = await self._http.aget(self._path, params=self._params(venues, start, end))
        return [SportsVenueCoverage.model_validate(item) for item in data["data"]]


class SportsEventsResource:
    """Canonical sports events (games) matched across venues, as
    ``client.sports.events``.

    ``list()`` pages events by scheduled start, then event id. Only events
    that at least one served venue lists are returned. ``get()`` returns one
    event with each venue listing and the current main line of every market
    on every venue.

    Example:
        >>> page = client.sports.events.list(league="nfl", status="scheduled")
        >>> event = client.sports.events.get(page.data[0].event_id)
        >>> for venue in event.odds.venues:
        ...     print(venue.venue, [m.market_type for m in venue.markets])
    """

    def __init__(self, http: HttpClient, base_path: str = SPORTS_PATH) -> None:
        self._http = http
        self._base_path = base_path
        self._list_path = f"{base_path}/events"

    @staticmethod
    def _params(
        league: Optional[str],
        status: Optional[SportsEventStatus],
        venue: Optional[str],
        start: Optional[Timestamp],
        end: Optional[Timestamp],
        cursor: Optional[str],
        limit: Optional[int],
    ) -> Params:
        # A cursor carries its window, so a continuation can leave out start and end.
        return {
            "league": league,
            "status": _choice("status", status, SPORTS_EVENT_STATUSES),
            "venue": _venue(venue),
            "start": to_unix_ms(start, "start"),
            "end": to_unix_ms(end, "end"),
            "cursor": cursor,
            "limit": _limit(limit, SPORTS_EVENTS_MAX_LIMIT),
        }

    def _fetch(self, params: Params) -> CursorResponse[List[Any]]:
        return page_of(self._http.get(self._list_path, params=params), SportsEvent)

    async def _afetch(self, params: Params) -> CursorResponse[List[Any]]:
        return page_of(await self._http.aget(self._list_path, params=params), SportsEvent)

    def list(
        self,
        *,
        league: Optional[str] = None,
        status: Optional[SportsEventStatus] = None,
        venue: Optional[str] = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        cursor: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> CursorResponse[List[SportsEvent]]:
        """Get one page of events by scheduled start.

        While ``has_more`` is ``True``, pass ``next_cursor`` back as
        ``cursor`` with the same filters. ``start`` and ``end`` can be left
        out on those pages, because the cursor carries the window; a
        different window sent with a cursor is refused with
        ``invalid_cursor``. :meth:`iterate` follows every page for you.

        Args:
            league: A league id from ``client.sports.leagues.list()``, for
                example ``"nfl"``.
            status: ``"scheduled"``, ``"live"``, ``"final"``, ``"postponed"``
                or ``"cancelled"``.
            venue: Only events this venue lists (a slug from
                ``client.sports.venues.list()``).
            start: Earliest scheduled start (default: 24 hours ago). A time
                without a time zone is UTC.
            end: Latest scheduled start (default: 8 days after ``start``).
            cursor: The previous page's ``next_cursor``, passed back unchanged
                with the same filters. It carries the window.
            limit: Events per page, 1 to 1000 (default 100).
        """
        params = self._params(league, status, venue, start, end, cursor, limit)
        return self._fetch(params)

    async def alist(
        self,
        *,
        league: Optional[str] = None,
        status: Optional[SportsEventStatus] = None,
        venue: Optional[str] = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        cursor: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> CursorResponse[List[SportsEvent]]:
        """Async version of :meth:`list`."""
        params = self._params(league, status, venue, start, end, cursor, limit)
        return await self._afetch(params)

    def _iterate_params(
        self,
        league: Optional[str],
        status: Optional[SportsEventStatus],
        venue: Optional[str],
        start: Optional[Timestamp],
        end: Optional[Timestamp],
        limit: Optional[int],
    ) -> Params:
        start_ms = to_unix_ms(start, "start")
        if start_ms is None:
            start_ms = max(now_ms() - _DAY_MS, 0)
        return self._params(league, status, venue, start_ms, end, None, limit)

    def iterate(
        self,
        *,
        league: Optional[str] = None,
        status: Optional[SportsEventStatus] = None,
        venue: Optional[str] = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        limit: Optional[int] = None,
    ) -> Iterator[SportsEvent]:
        """Yield every event in the window, following ``next_cursor``.

        When ``start`` is omitted it is fixed to 24 hours before now, before
        the first request, and the same window is sent on every page. It
        stops only when a page has no cursor.
        """
        params = self._iterate_params(league, status, venue, start, end, limit)
        return follow(self._fetch, params)

    def aiterate(
        self,
        *,
        league: Optional[str] = None,
        status: Optional[SportsEventStatus] = None,
        venue: Optional[str] = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        limit: Optional[int] = None,
    ) -> AsyncIterator[SportsEvent]:
        """Async version of :meth:`iterate`."""
        params = self._iterate_params(league, status, venue, start, end, limit)
        return afollow(self._afetch, params)

    def get(self, event_id: Union[str, uuid.UUID]) -> SportsEventDetail:
        """Get one event: its teams, scheduled start and status, each venue
        listing matched to it, and the current main line of every market on
        every venue (``odds``).

        ``response_meta.as_of`` is the instant the prices describe. An
        unknown id raises :class:`~oxarchive.OxArchiveError` with
        ``error_code`` ``"not_found"``; for an event that was merged into
        another, the error's ``merged_into`` is the id to use.

        Args:
            event_id: The event's id, from :meth:`list`.
        """
        data = self._http.get(f"{self._base_path}/events/{_event_path(event_id)}")
        return _record(SportsEventDetail, data)

    async def aget(self, event_id: Union[str, uuid.UUID]) -> SportsEventDetail:
        """Async version of :meth:`get`."""
        data = await self._http.aget(f"{self._base_path}/events/{_event_path(event_id)}")
        return _record(SportsEventDetail, data)


class SportsOddsResource:
    """Each venue's prices for an event, now (``current()``), at an instant
    (``get()``), or every recorded change over a window (``history()``), as
    ``client.sports.odds``.

    Each outcome carries the takeable price as the venue quotes it
    (``price_native`` in ``price_format``) with its implied probability,
    decimal and American odds, the exchange bid where there is one, and
    ``fee_adjusted`` with its ``basis``. Fees are applied when you read, from
    the schedule in force at the price's time. Spread lines are keyed by the
    home team's handicap.

    Example:
        >>> odds = client.sports.odds.current(event_id, market="moneyline")
        >>> for venue in odds.venues:
        ...     for market in venue.markets:
        ...         print(venue.venue, [(o.side, o.prob) for o in market.outcomes])
        >>> changes = client.sports.odds.history(event_id, venues=["kalshi", "polymarket"])
    """

    def __init__(self, http: HttpClient, base_path: str = SPORTS_PATH) -> None:
        self._http = http
        self._base_path = base_path

    def _current_path(self, event_id: Union[str, uuid.UUID]) -> str:
        return f"{self._base_path}/odds/{_event_path(event_id)}"

    def _history_path(self, event_id: Union[str, uuid.UUID]) -> str:
        return f"{self._base_path}/odds/{_event_path(event_id)}/history"

    @staticmethod
    def _current_params(
        market: Optional[SportsMarketFilter],
        venues: VenuesArg,
        lines: Optional[SportsLines],
        outcomes: Optional[SportsOutcomes],
        timestamp: Optional[Timestamp],
    ) -> Params:
        return {
            "market": _choice("market", market, SPORTS_MARKETS),
            "venues": _venues(venues),
            "lines": _choice("lines", lines, SPORTS_LINES),
            "outcomes": _choice("outcomes", outcomes, SPORTS_OUTCOMES),
            "timestamp": to_unix_ms(timestamp, "timestamp"),
        }

    @staticmethod
    def _history_params(
        market: Optional[SportsMarketFilter],
        venues: VenuesArg,
        outcomes: Optional[SportsOutcomes],
        start: Optional[Timestamp],
        end: Optional[Timestamp],
        cursor: Optional[str],
        limit: Optional[int],
    ) -> Params:
        # A cursor carries its window, so a continuation can leave out start and end.
        return {
            "market": _choice("market", market, SPORTS_MARKETS),
            "venues": _venues(venues),
            "outcomes": _choice("outcomes", outcomes, SPORTS_OUTCOMES),
            "start": to_unix_ms(start, "start"),
            "end": to_unix_ms(end, "end"),
            "cursor": cursor,
            "limit": _limit(limit, SPORTS_HISTORY_MAX_LIMIT),
        }

    def _fetch(self, path: str) -> Callable[[Params], CursorResponse[list[Any]]]:
        return lambda params: page_of(self._http.get(path, params=params), SportsOddsChange)

    def _afetch(self, path: str) -> Callable[[Params], Awaitable[CursorResponse[list[Any]]]]:
        async def fetch(params: Params) -> CursorResponse[list[Any]]:
            return page_of(await self._http.aget(path, params=params), SportsOddsChange)

        return fetch

    def current(
        self,
        event_id: Union[str, uuid.UUID],
        *,
        market: Optional[SportsMarketFilter] = None,
        venues: VenuesArg = None,
        lines: Optional[SportsLines] = None,
        outcomes: Optional[SportsOutcomes] = None,
    ) -> SportsOdds:
        """Get each venue's prices for the event now.

        Per market and line, each outcome's takeable price. A venue that is
        not collecting has ``collected`` ``False`` and no prices, and
        ``response_meta.notice`` says why. ``response_meta.as_of`` is the
        instant the prices describe. For the prices at another instant, use
        :meth:`get`.

        Args:
            event_id: The event's id, from ``client.sports.events.list()``.
            market: Only this market: ``"moneyline"`` (2-way and 3-way game
                winner), ``"spread"`` or ``"total"``.
            venues: One venue slug or several (default: every served venue).
            lines: ``"main"`` (default): each market's main line only;
                ``"all"``: every line, each marked ``main`` or not.
            outcomes: ``"canonical"`` (default) or ``"all"``, which also
                returns the outcomes that are not on a canonical line in each
                venue's ``other_outcomes``.
        """
        params = self._current_params(market, venues, lines, outcomes, None)
        return _record(SportsOdds, self._http.get(self._current_path(event_id), params=params))

    async def acurrent(
        self,
        event_id: Union[str, uuid.UUID],
        *,
        market: Optional[SportsMarketFilter] = None,
        venues: VenuesArg = None,
        lines: Optional[SportsLines] = None,
        outcomes: Optional[SportsOutcomes] = None,
    ) -> SportsOdds:
        """Async version of :meth:`current`."""
        params = self._current_params(market, venues, lines, outcomes, None)
        data = await self._http.aget(self._current_path(event_id), params=params)
        return _record(SportsOdds, data)

    def get(
        self,
        event_id: Union[str, uuid.UUID],
        *,
        timestamp: Optional[Timestamp] = None,
        market: Optional[SportsMarketFilter] = None,
        venues: VenuesArg = None,
        lines: Optional[SportsLines] = None,
        outcomes: Optional[SportsOutcomes] = None,
    ) -> SportsOdds:
        """Get each venue's prices for the event at ``timestamp`` (default
        now), in the same shape as :meth:`current`.

        ``response_meta.as_of`` is the instant the prices describe. A venue
        that was not collecting at that instant has ``collected`` ``False``
        and no prices, and ``response_meta.notice`` says why. An instant
        before every venue's coverage sets ``response_meta.coverage_from``.

        Args:
            event_id: The event's id, from ``client.sports.events.list()``.
            timestamp: The instant (default: now). A time without a time zone
                is UTC.
            market: Only this market: ``"moneyline"``, ``"spread"`` or ``"total"``.
            venues: One venue slug or several (default: every served venue).
            lines: ``"main"`` (default) or ``"all"``.
            outcomes: ``"canonical"`` (default) or ``"all"``.
        """
        params = self._current_params(market, venues, lines, outcomes, timestamp)
        return _record(SportsOdds, self._http.get(self._current_path(event_id), params=params))

    async def aget(
        self,
        event_id: Union[str, uuid.UUID],
        *,
        timestamp: Optional[Timestamp] = None,
        market: Optional[SportsMarketFilter] = None,
        venues: VenuesArg = None,
        lines: Optional[SportsLines] = None,
        outcomes: Optional[SportsOutcomes] = None,
    ) -> SportsOdds:
        """Async version of :meth:`get`."""
        params = self._current_params(market, venues, lines, outcomes, timestamp)
        data = await self._http.aget(self._current_path(event_id), params=params)
        return _record(SportsOdds, data)

    def history(
        self,
        event_id: Union[str, uuid.UUID],
        *,
        market: Optional[SportsMarketFilter] = None,
        venues: VenuesArg = None,
        outcomes: Optional[SportsOutcomes] = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        cursor: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> CursorResponse[list[SportsOddsChange]]:
        """Get one page of every recorded change of every outcome's price,
        status or line over a window, in time order (then venue, market,
        outcome).

        Each row is the outcome's full state after the change. HIP-4 and
        Polymarket prices are recorded on every venue update; Kalshi and
        Polymarket US are polled, about every minute near game time and
        otherwise every 10 minutes, so their rows are the prices seen at each
        poll. Coverage gaps
        that overlap the window are named in ``meta.notice``. While
        ``has_more`` is ``True``, pass ``next_cursor`` back as ``cursor`` with
        the same filters. ``start`` and ``end`` can be left out on those
        pages, because the cursor carries the window; a different window sent
        with a cursor is refused with ``invalid_cursor``.
        :meth:`iterate_history` follows every page for you.

        Args:
            event_id: The event's id, from ``client.sports.events.list()``.
            market: Only this market: ``"moneyline"``, ``"spread"`` or ``"total"``.
            venues: One venue slug or several (default: every served venue).
            outcomes: ``"canonical"`` (default) or ``"all"``, which also
                returns rows for the outcomes that are not on a canonical line.
            start: Window start (default: 24 hours before ``end``). A time
                without a time zone is UTC.
            end: Window end (default: now).
            cursor: The previous page's ``next_cursor``, passed back unchanged
                with the same filters. It carries the window.
            limit: Rows per page, 1 to 5000 (default 1000).
        """
        params = self._history_params(market, venues, outcomes, start, end, cursor, limit)
        return self._fetch(self._history_path(event_id))(params)

    async def ahistory(
        self,
        event_id: Union[str, uuid.UUID],
        *,
        market: Optional[SportsMarketFilter] = None,
        venues: VenuesArg = None,
        outcomes: Optional[SportsOutcomes] = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        cursor: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> CursorResponse[list[SportsOddsChange]]:
        """Async version of :meth:`history`."""
        params = self._history_params(market, venues, outcomes, start, end, cursor, limit)
        return await self._afetch(self._history_path(event_id))(params)

    def iterate_history(
        self,
        event_id: Union[str, uuid.UUID],
        *,
        market: Optional[SportsMarketFilter] = None,
        venues: VenuesArg = None,
        outcomes: Optional[SportsOutcomes] = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        limit: Optional[int] = None,
    ) -> Iterator[SportsOddsChange]:
        """Yield every recorded change in the window, following ``next_cursor``.

        When ``end`` is omitted it is fixed to the current time before the
        first request, and the same window is sent on every page. It stops
        only when a page has no cursor.
        """
        params = self._history_params(market, venues, outcomes, start, fixed_end(end), None, limit)
        return follow(self._fetch(self._history_path(event_id)), params)

    def aiterate_history(
        self,
        event_id: Union[str, uuid.UUID],
        *,
        market: Optional[SportsMarketFilter] = None,
        venues: VenuesArg = None,
        outcomes: Optional[SportsOutcomes] = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        limit: Optional[int] = None,
    ) -> AsyncIterator[SportsOddsChange]:
        """Async version of :meth:`iterate_history`."""
        params = self._history_params(market, venues, outcomes, start, fixed_end(end), None, limit)
        return afollow(self._afetch(self._history_path(event_id)), params)


class SportsResource:
    """Sports odds matched across venues, as ``client.sports``.

    - ``leagues``: the leagues at least one served venue lists.
    - ``venues``: the served venues, how each quotes and clocks prices, its
      fee schedule and the first instant it is served.
    - ``coverage``: each venue's coverage gaps in a window.
    - ``events``: canonical events (games), with the venue listings matched
      to each.
    - ``odds``: each venue's prices for an event, now, at an instant, or
      every recorded change over a window.

    Markets are the main game lines: moneyline (game winner), spread and
    total. Prices are the venue's own, with the implied probability, decimal
    and American odds derived from them, and fees applied when you read.
    HIP-4 and Polymarket prices are recorded on every venue update; Kalshi
    and Polymarket US are polled, about every minute near game time and
    otherwise every 10 minutes.

    Prices come from each venue's public market data. 0xArchive is not
    affiliated with or endorsed by Kalshi, Polymarket, Polymarket US or
    Hyperliquid; their names and marks belong to their owners. Odds are
    recorded market data, not betting or investment advice.

    Example:
        >>> page = client.sports.events.list(league="nba")
        >>> event_id = page.data[0].event_id
        >>> odds = client.sports.odds.current(event_id)
        >>> history = client.sports.odds.history(event_id, market="spread")
    """

    def __init__(self, http: HttpClient, base_path: str = SPORTS_PATH) -> None:
        self.leagues = SportsLeaguesResource(http, base_path)
        """The leagues at least one served venue lists."""

        self.venues = SportsVenuesResource(http, base_path)
        """The served venues and the first instant each is served."""

        self.coverage = SportsCoverageResource(http, base_path)
        """Each venue's coverage gaps in a window."""

        self.events = SportsEventsResource(http, base_path)
        """Canonical sports events matched across venues."""

        self.odds = SportsOddsResource(http, base_path)
        """Each venue's prices for an event, current or over a window."""


__all__ = [
    "SportsResource",
    "SportsLeaguesResource",
    "SportsVenuesResource",
    "SportsCoverageResource",
    "SportsEventsResource",
    "SportsOddsResource",
    "SPORTS_EVENTS_MAX_LIMIT",
    "SPORTS_HISTORY_MAX_LIMIT",
]
