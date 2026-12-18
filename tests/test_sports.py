"""Sports odds (client.sports): leagues, venues, coverage, events and odds.

Every call goes through the real ``Client`` into a mocked transport, so the
tests check the exact path and query the SDK sends as well as how it parses
the answer. The response bodies are shaped like the API's JSON for these
routes (version 2026-10-01), field for field.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import date, datetime, timezone
from typing import Any, Callable, Optional

import httpx
import pytest
from _mock_api import envelope, mock_client

from oxarchive import (
    CursorResponse,
    OxArchiveError,
    ResponseMeta,
    SportsEvent,
    SportsEventDetail,
    SportsGap,
    SportsLeague,
    SportsOdds,
    SportsOddsChange,
    SportsVenue,
    SportsVenueCoverage,
)
from oxarchive.resources.sports import SPORTS_EVENTS_MAX_LIMIT, SPORTS_HISTORY_MAX_LIMIT

EVENT_ID = "0b9f6c1e-4d7a-4c55-9a43-2f1d8e6b7a10"


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def ms(text: str) -> int:
    return int(utc(text).timestamp() * 1000)


def _page(data: list[Any], next_cursor: Optional[str] = None, **meta: Any) -> dict[str, Any]:
    body = envelope(data, next_cursor=next_cursor, **meta)
    body["meta"]["has_more"] = next_cursor is not None
    return body


def _error(status: int, error_code: str, error: str, **extra: Any) -> httpx.Response:
    body = {
        "success": False,
        "code": status,
        "error_code": error_code,
        "error": error,
        "request_id": "req-err",
        **extra,
    }
    return httpx.Response(status, json=body)


def _refuse(path: str, query: dict[str, str]) -> Any:
    raise AssertionError(f"no request expected, got {path} {query}")


# ---------------------------------------------------------------------------
# Response bodies
# ---------------------------------------------------------------------------

LEAGUES = [
    {
        "league": "nfl",
        "name": "NFL",
        "sport": "american_football",
        "way": 2,
        "venues": ["hip4", "kalshi", "polymarket", "polymarket_us"],
    },
    {"league": "epl", "name": "Premier League", "sport": "soccer", "way": 3, "venues": ["kalshi"]},
]

VENUES = [
    {
        "venue": "hip4",
        "name": "HIP-4",
        "kind": "prediction_market",
        "price_format": "probability",
        "clock": "block",
        "has_bid": True,
        "fee_schedule": None,
        "available_from": "2026-09-04T13:47:00.000Z",
        "available_from_ms": ms("2026-09-04T13:47:00Z"),
    },
    {
        "venue": "kalshi",
        "name": "Kalshi",
        "kind": "prediction_market",
        "price_format": "probability",
        "clock": "observed",
        "has_bid": True,
        "fee_schedule": {
            "schedule": "kalshi-2026-10-24",
            "effective_from": "2026-10-24",
            "source": "Kalshi fee schedule",
        },
        "available_from": "2026-12-04T17:12:00.000Z",
        "available_from_ms": ms("2026-12-04T17:12:00Z"),
    },
]

COVERAGE = [
    {
        "venue": "kalshi",
        "name": "Kalshi",
        "available_from": "2026-12-04T17:12:00.000Z",
        "available_from_ms": ms("2026-12-04T17:12:00Z"),
        "gaps": [
            {
                "from": "2026-12-05T03:10:00.000Z",
                "from_ms": ms("2026-12-05T03:10:00Z"),
                "to": "2026-12-05T03:40:00.000Z",
                "to_ms": ms("2026-12-05T03:40:00Z"),
                "reason": "not_collected",
            },
            {
                "from": "2026-12-06T09:00:00.000Z",
                "from_ms": ms("2026-12-06T09:00:00Z"),
                "to": None,
                "to_ms": None,
                "reason": "incomplete",
            },
        ],
    },
    {
        "venue": "polymarket",
        "name": "Polymarket",
        "available_from": "2026-12-01T17:05:00.000Z",
        "available_from_ms": ms("2026-12-01T17:05:00Z"),
        "gaps": [],
    },
]


def _team(team_id: str, name: str, abbr: str) -> dict[str, Any]:
    return {"team_id": team_id, "name": name, "short": None, "abbr": abbr}


def _event(event_id: str = EVENT_ID, start: str = "2026-12-08T01:15:00Z") -> dict[str, Any]:
    return {
        "event_id": event_id,
        "slug": "nfl-2026-12-08-buf-at-kc",
        "league": "nfl",
        "league_name": "NFL",
        "sport": "american_football",
        "home": _team("nfl:kc", "Kansas City Chiefs", "KC"),
        "away": _team("nfl:buf", "Buffalo Bills", "BUF"),
        "home_known": True,
        "neutral_site": None,
        "scheduled_start": start.replace("Z", ".000Z"),
        "scheduled_start_ms": ms(start),
        "status": "scheduled",
        "venues": [
            {
                "venue": "kalshi",
                "venue_event_id": "KXNFLGAME-26DEC07BUFKC",
                "method": "structured",
                "confidence": 0.98,
            },
            {
                "venue": "polymarket",
                "venue_event_id": "nfl-buf-kc-2026-12-07",
                "method": "external_id",
                "confidence": 1.0,
            },
        ],
    }


def _price(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "status": "open",
        "phase": "pre",
        "prob": 0.62,
        "decimal": 1.6129,
        "american": -163,
        "bid_prob": 0.61,
        "price_native": 0.62,
        "price_format": "probability",
        "fee_adjusted": None,
        "time": None,
        "time_ms": None,
        "observed_at": "2026-12-07T15:00:01.250Z",
        "observed_at_ms": ms("2026-12-07T15:00:01.250Z"),
    }
    base.update(over)
    return base


def _outcome(
    side: str, line: Optional[float], market_id: str, outcome_id: str, **over: Any
) -> dict[str, Any]:
    return {
        "side": side,
        "line": line,
        "negated": False,
        "market_id": market_id,
        "outcome_id": outcome_id,
        **_price(**over),
    }


KALSHI_FEE = {
    "prob": 0.6366,
    "decimal": 1.5708,
    "basis": "published",
    "schedule": "kalshi-2026-10-24",
}

ODDS: dict[str, Any] = {
    "event_id": EVENT_ID,
    "venues": [
        {
            "venue": "hip4",
            "venue_name": "HIP-4",
            "venue_event_ids": ["#4120"],
            "collected": True,
            "markets": [
                {
                    "market_type": "moneyline",
                    "line": None,
                    "main": True,
                    "outcomes": [
                        _outcome(
                            "home",
                            None,
                            "4120",
                            "0",
                            time="2026-12-07T15:00:00.412Z",
                            time_ms=ms("2026-12-07T15:00:00.412Z"),
                            observed_at=None,
                            observed_at_ms=None,
                            bn=812345678,
                            block_time="2026-12-07T15:00:00.412Z",
                            block_time_ms=ms("2026-12-07T15:00:00.412Z"),
                        ),
                    ],
                }
            ],
        },
        {
            "venue": "kalshi",
            "venue_name": "Kalshi",
            "venue_event_ids": ["KXNFLGAME-26DEC07BUFKC"],
            "collected": True,
            "markets": [
                {
                    "market_type": "spread",
                    "line": -2.5,
                    "main": True,
                    "outcomes": [
                        _outcome("home", -2.5, "KXNFLSPREAD-KC2", "yes", fee_adjusted=KALSHI_FEE),
                        _outcome(
                            "away", 2.5, "KXNFLSPREAD-KC2", "no", prob=0.39, fee_adjusted=KALSHI_FEE
                        ),
                    ],
                }
            ],
        },
        {
            "venue": "polymarket",
            "venue_name": "Polymarket",
            "venue_event_ids": ["nfl-buf-kc-2026-12-07"],
            "collected": False,
            "markets": [],
        },
    ],
}

NOTICE = "Polymarket was not collecting at 2026-12-07T15:00:00.000Z; no prices are shown for it."


def _change(kind: str, at: str, prob: Optional[float], venue: str = "kalshi") -> dict[str, Any]:
    return {
        "venue": venue,
        "market_type": "moneyline",
        "side": "home",
        "line": None,
        "negated": False,
        "market_id": "KXNFLGAME-26DEC07BUFKC-KC",
        "outcome_id": "yes",
        "kind": kind,
        **_price(
            prob=prob,
            status="removed" if kind == "removed" else "open",
            observed_at=at.replace("Z", ".000Z"),
            observed_at_ms=ms(at),
        ),
    }


# ---------------------------------------------------------------------------
# Leagues, venues, coverage
# ---------------------------------------------------------------------------


def test_leagues_list_sends_no_query_and_parses_each_league() -> None:
    client, api = mock_client(lambda path, q: envelope(LEAGUES))

    leagues = client.sports.leagues.list()

    assert api.calls == [("/v1/sports/leagues", {})]
    assert all(isinstance(lg, SportsLeague) for lg in leagues)
    assert [(lg.league, lg.way) for lg in leagues] == [("nfl", 2), ("epl", 3)]
    assert leagues[0].venues == ["hip4", "kalshi", "polymarket", "polymarket_us"]
    assert leagues[1].sport == "soccer"


def test_venues_list_parses_the_floor_and_the_fee_schedule() -> None:
    client, api = mock_client(lambda path, q: envelope(VENUES))

    venues = client.sports.venues.list()

    assert api.calls == [("/v1/sports/venues", {})]
    assert all(isinstance(v, SportsVenue) for v in venues)
    hip4, kalshi = venues
    assert (hip4.clock, hip4.fee_schedule) == ("block", None)
    assert hip4.available_from == utc("2026-09-04T13:47:00Z")
    assert hip4.available_from_ms == ms("2026-09-04T13:47:00Z")
    assert kalshi.fee_schedule is not None
    assert kalshi.fee_schedule.schedule == "kalshi-2026-10-24"
    assert kalshi.fee_schedule.effective_from == date(2026, 10, 24)
    assert (kalshi.kind, kalshi.price_format, kalshi.has_bid) == (
        "prediction_market",
        "probability",
        True,
    )


def test_a_venue_without_a_measured_floor_parses_with_none() -> None:
    row = {**VENUES[1], "available_from": None, "available_from_ms": None}
    client, _ = mock_client(lambda path, q: envelope([row]))

    (venue,) = client.sports.venues.list()

    assert venue.available_from is None and venue.available_from_ms is None


def test_coverage_joins_venues_sends_the_window_and_parses_gaps() -> None:
    client, api = mock_client(lambda path, q: envelope(COVERAGE))

    rows = client.sports.coverage.get(
        venues=["kalshi", " polymarket "], start="2026-12-01", end=datetime(2026, 12, 7)
    )

    assert api.calls == [
        (
            "/v1/sports/coverage",
            {
                "venues": "kalshi,polymarket",
                "start": str(ms("2026-12-01T00:00:00Z")),
                "end": str(ms("2026-12-07T00:00:00Z")),
            },
        )
    ]
    assert all(isinstance(r, SportsVenueCoverage) for r in rows)
    closed, still_open = rows[0].gaps
    assert isinstance(closed, SportsGap)
    assert closed.from_ == utc("2026-12-05T03:10:00Z") and closed.from_ms == ms(
        "2026-12-05T03:10:00Z"
    )
    assert closed.to == utc("2026-12-05T03:40:00Z") and closed.reason == "not_collected"
    assert still_open.to is None and still_open.to_ms is None and still_open.reason == "incomplete"
    assert rows[1].gaps == []


def test_coverage_without_arguments_and_with_one_venue() -> None:
    client, api = mock_client(lambda path, q: envelope([]))

    client.sports.coverage.get()
    client.sports.coverage.get(venues="hip4")

    assert api.calls == [("/v1/sports/coverage", {}), ("/v1/sports/coverage", {"venues": "hip4"})]


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


def test_events_list_sends_every_filter_and_parses_the_page() -> None:
    client, api = mock_client(lambda path, q: _page([_event()], next_cursor="se1.abc"))

    page = client.sports.events.list(
        league="nfl",
        status="scheduled",
        venue="kalshi",
        start="2026-12-07T00:00:00Z",
        end=ms("2026-12-14T00:00:00Z"),
        limit=50,
    )

    assert api.calls == [
        (
            "/v1/sports/events",
            {
                "league": "nfl",
                "status": "scheduled",
                "venue": "kalshi",
                "start": str(ms("2026-12-07T00:00:00Z")),
                "end": str(ms("2026-12-14T00:00:00Z")),
                "limit": "50",
            },
        )
    ]
    assert isinstance(page, CursorResponse)
    assert page.has_more is True and page.next_cursor == "se1.abc"
    (event,) = page.data
    assert isinstance(event, SportsEvent)
    assert event.event_id == EVENT_ID
    assert (event.home.team_id, event.home.name, event.away.abbr) == (
        "nfl:kc",
        "Kansas City Chiefs",
        "BUF",
    )
    assert event.home.short is None and event.neutral_site is None and event.home_known is True
    assert event.scheduled_start == utc("2026-12-08T01:15:00Z")
    assert event.scheduled_start_ms == ms("2026-12-08T01:15:00Z")
    assert [(v.venue, v.method, v.confidence) for v in event.venues] == [
        ("kalshi", "structured", 0.98),
        ("polymarket", "external_id", 1.0),
    ]
    assert event.response_meta is None


def test_events_list_defaults_send_no_query() -> None:
    client, api = mock_client(lambda path, q: _page([]))

    page = client.sports.events.list()

    assert api.calls == [("/v1/sports/events", {})]
    assert page.has_more is False and page.next_cursor is None and page.data == []


def test_events_cursor_alone_is_sent_unchanged_without_a_window() -> None:
    client, api = mock_client(lambda path, q: _page([]))

    client.sports.events.list(league="nfl", cursor="se1.abc")

    assert api.calls == [("/v1/sports/events", {"league": "nfl", "cursor": "se1.abc"})]


def test_events_cursor_is_passed_back_unchanged_with_the_window() -> None:
    client, api = mock_client(lambda path, q: _page([]))

    client.sports.events.list(start=1_796_601_600_000, cursor="se1.abc")

    assert api.calls == [("/v1/sports/events", {"start": "1796601600000", "cursor": "se1.abc"})]


def test_events_iterate_fixes_the_window_and_follows_every_cursor() -> None:
    pages = {
        None: _page([_event("e0000000-0000-4000-8000-000000000001")], next_cursor="se1.p2"),
        "se1.p2": _page([], next_cursor="se1.p3"),
        "se1.p3": _page([_event("e0000000-0000-4000-8000-000000000003")]),
    }
    client, api = mock_client(lambda path, q: pages[q.get("cursor")])

    events = list(client.sports.events.iterate(league="nba", limit=1))

    assert [e.event_id[-1] for e in events] == ["1", "3"]
    starts = {q["start"] for _, q in api.calls}
    assert len(starts) == 1, "every page must send the same start"
    assert [q.get("cursor") for _, q in api.calls] == [None, "se1.p2", "se1.p3"]
    assert all(q["league"] == "nba" and q["limit"] == "1" for _, q in api.calls)


def test_events_aiterate_follows_cursors_with_the_given_start() -> None:
    pages = {None: _page([_event()], next_cursor="se1.p2"), "se1.p2": _page([_event()])}
    client, api = mock_client(lambda path, q: pages[q.get("cursor")])

    async def run() -> list[SportsEvent]:
        return [e async for e in client.sports.events.aiterate(start="2026-12-01")]

    events = asyncio.run(run())

    assert len(events) == 2
    assert {q["start"] for _, q in api.calls} == {str(ms("2026-12-01T00:00:00Z"))}


def test_event_get_parses_listings_odds_and_meta() -> None:
    detail = {
        **_event(),
        "venues": [
            {
                "venue": "kalshi",
                "venue_event_id": "KXNFLGAME-26DEC07BUFKC",
                "method": "structured",
                "confidence": 0.98,
                "venue_name": "Kalshi",
                "title": "Buffalo at Kansas City",
                "participant_a": "Kansas City",
                "participant_b": "Buffalo",
                "participant_a_is_home": True,
                "scheduled_start": "2026-12-08T01:15:00.000Z",
                "scheduled_start_ms": ms("2026-12-08T01:15:00Z"),
                "start_precision": "exact",
                "status": "scheduled",
            }
        ],
        "odds": {"venues": ODDS["venues"]},
    }
    body = envelope(detail, event_id=EVENT_ID, as_of="2026-12-07T15:00:00.000Z", notice=NOTICE)
    client, api = mock_client(lambda path, q: body)

    event = client.sports.events.get(uuid.UUID(EVENT_ID))

    assert api.calls == [(f"/v1/sports/events/{EVENT_ID}", {})]
    assert isinstance(event, SportsEventDetail)
    (listing,) = event.venues
    assert (listing.title, listing.participant_a_is_home, listing.start_precision) == (
        "Buffalo at Kansas City",
        True,
        "exact",
    )
    assert listing.scheduled_start == utc("2026-12-08T01:15:00Z")
    assert [v.venue for v in event.odds.venues] == ["hip4", "kalshi", "polymarket"]
    meta = event.response_meta
    assert isinstance(meta, ResponseMeta)
    assert meta.event_id == EVENT_ID
    assert meta.as_of == utc("2026-12-07T15:00:00Z")
    assert meta.notice == NOTICE


def test_event_get_encodes_the_path_segment() -> None:
    client, api = mock_client(
        lambda path, q: _error(
            404, "not_found", "No sports event 'a/b'. Event ids come from /v1/sports/events."
        )
    )

    with pytest.raises(OxArchiveError):
        client.sports.events.get(" a/b ")

    assert api.raw_paths == ["/v1/sports/events/a%2Fb"]


def test_an_unknown_event_raises_not_found() -> None:
    client, _ = mock_client(
        lambda path, q: _error(
            404, "not_found", "No sports event 'nope'. Event ids come from /v1/sports/events."
        )
    )

    with pytest.raises(OxArchiveError) as caught:
        client.sports.events.get("nope")

    err = caught.value
    assert (err.status, err.error_code, err.request_id) == (404, "not_found", "req-err")
    assert "Event ids come from /v1/sports/events" in err.message


MERGED_FROM = "0b9f6c1e-4d7a-4c55-9a43-2f1d8e6b7a11"
MERGED_TO = "0b9f6c1e-4d7a-4c55-9a43-2f1d8e6b7a12"


@pytest.mark.parametrize(
    "call",
    [
        lambda c: c.sports.events.get(MERGED_FROM),
        lambda c: c.sports.odds.current(MERGED_FROM),
        lambda c: c.sports.odds.get(MERGED_FROM, timestamp=1_765_000_000_000),
        lambda c: c.sports.odds.history(MERGED_FROM),
    ],
)
def test_a_merged_event_names_the_event_to_use(call: Callable[[Any], Any]) -> None:
    client, _ = mock_client(
        lambda path, q: _error(
            404,
            "not_found",
            f"Sports event {MERGED_FROM} was merged into {MERGED_TO}; use that id.",
            merged_into=MERGED_TO,
        )
    )

    with pytest.raises(OxArchiveError) as caught:
        call(client)

    err = caught.value
    assert (err.status, err.error_code) == (404, "not_found")
    assert err.merged_into == MERGED_TO
    assert err.details["merged_into"] == MERGED_TO


def test_merged_into_is_none_on_other_errors() -> None:
    client, _ = mock_client(
        lambda path, q: _error(
            404, "not_found", "No sports event 'nope'. Event ids come from /v1/sports/events."
        )
    )

    with pytest.raises(OxArchiveError) as caught:
        client.sports.events.get("nope")

    assert caught.value.merged_into is None


@pytest.mark.parametrize("bad", ["", "   ", None, 7])
def test_event_methods_refuse_an_empty_id_before_sending(bad: Any) -> None:
    client, api = mock_client(_refuse)

    for call in (
        lambda: client.sports.events.get(bad),
        lambda: client.sports.odds.current(bad),
        lambda: client.sports.odds.get(bad),
        lambda: client.sports.odds.history(bad),
    ):
        with pytest.raises(ValueError, match="event_id"):
            call()
    assert api.requests == []


# ---------------------------------------------------------------------------
# Odds
# ---------------------------------------------------------------------------


def test_odds_get_and_current_send_every_filter() -> None:
    client, api = mock_client(lambda path, q: envelope(ODDS, event_id=EVENT_ID))

    client.sports.odds.get(
        EVENT_ID,
        market="spread",
        venues=("kalshi", "hip4"),
        lines="all",
        outcomes="all",
        timestamp="2026-12-07T15:00:00Z",
    )
    client.sports.odds.current(EVENT_ID)
    client.sports.odds.current(EVENT_ID, market="total", venues="kalshi")

    assert api.calls == [
        (
            f"/v1/sports/odds/{EVENT_ID}",
            {
                "market": "spread",
                "venues": "kalshi,hip4",
                "lines": "all",
                "outcomes": "all",
                "timestamp": str(ms("2026-12-07T15:00:00Z")),
            },
        ),
        (f"/v1/sports/odds/{EVENT_ID}", {}),
        (f"/v1/sports/odds/{EVENT_ID}", {"market": "total", "venues": "kalshi"}),
    ]


def test_odds_current_parses_markets_prices_clocks_and_meta() -> None:
    body = envelope(ODDS, event_id=EVENT_ID, as_of="2026-12-07T15:00:00.000Z", notice=NOTICE)
    client, _ = mock_client(lambda path, q: body)

    odds = client.sports.odds.current(EVENT_ID)

    assert isinstance(odds, SportsOdds)
    assert odds.event_id == EVENT_ID
    hip4, kalshi, polymarket = odds.venues

    (moneyline,) = hip4.markets
    assert (moneyline.market_type, moneyline.line, moneyline.main) == ("moneyline", None, True)
    (yes,) = moneyline.outcomes
    assert yes.bn == 812345678
    assert yes.block_time == utc("2026-12-07T15:00:00.412Z") == yes.time
    assert yes.observed_at is None and yes.observed_at_ms is None
    assert yes.fee_adjusted is None
    assert hip4.other_outcomes is None

    (spread,) = kalshi.markets
    assert spread.line == -2.5
    home, away = spread.outcomes
    assert (home.side, home.line, away.side, away.line) == ("home", -2.5, "away", 2.5)
    assert (home.prob, home.decimal, home.american, home.bid_prob) == (0.62, 1.6129, -163, 0.61)
    assert (home.price_native, home.price_format) == (0.62, "probability")
    assert home.fee_adjusted is not None
    assert (home.fee_adjusted.basis, home.fee_adjusted.schedule) == (
        "published",
        "kalshi-2026-10-24",
    )
    assert home.time is None and home.bn is None and home.block_time is None
    assert home.observed_at_ms == ms("2026-12-07T15:00:01.250Z")

    assert polymarket.collected is False and polymarket.markets == []

    meta = odds.response_meta
    assert meta is not None
    assert meta.event_id == EVENT_ID and meta.as_of == utc("2026-12-07T15:00:00Z")
    assert meta.notice == NOTICE


def test_odds_current_with_all_outcomes_parses_other_outcomes() -> None:
    no_side = {
        **_outcome("home", None, "KXNFLGAME-26DEC07BUFKC-KC", "no", prob=0.4),
        "negated": True,
        "market_type": "moneyline",
    }
    venue = {**ODDS["venues"][1], "other_outcomes": [no_side]}
    client, _ = mock_client(lambda path, q: envelope({"event_id": EVENT_ID, "venues": [venue]}))

    odds = client.sports.odds.current(EVENT_ID, outcomes="all")

    (other,) = odds.venues[0].other_outcomes or []
    assert (other.negated, other.market_type, other.prob) == (True, "moneyline", 0.4)


def test_odds_before_coverage_carries_coverage_from() -> None:
    body = envelope(
        {"event_id": EVENT_ID, "venues": []},
        event_id=EVENT_ID,
        as_of="2026-08-01T00:00:00.000Z",
        coverage_from="2026-09-04T13:47:00.000Z",
        notice="No data in the requested range.",
    )
    client, _ = mock_client(lambda path, q: body)

    odds = client.sports.odds.get(EVENT_ID, timestamp="2026-08-01")

    assert odds.venues == []
    assert odds.response_meta is not None
    assert odds.response_meta.coverage_from == utc("2026-09-04T13:47:00Z")


def test_odds_history_sends_the_window_and_parses_rows() -> None:
    rows = [
        _change("new", "2026-12-07T12:00:00Z", 0.6),
        _change("change", "2026-12-07T12:00:05Z", 0.61),
        _change("removed", "2026-12-07T12:30:00Z", None),
    ]
    client, api = mock_client(lambda path, q: _page(rows, next_cursor="sh1.xyz", event_id=EVENT_ID))

    page = client.sports.odds.history(
        EVENT_ID,
        market="moneyline",
        venues="kalshi",
        outcomes="canonical",
        start="2026-12-07T12:00:00Z",
        end="2026-12-07T13:00:00Z",
        limit=3,
    )

    assert api.calls == [
        (
            f"/v1/sports/odds/{EVENT_ID}/history",
            {
                "market": "moneyline",
                "venues": "kalshi",
                "outcomes": "canonical",
                "start": str(ms("2026-12-07T12:00:00Z")),
                "end": str(ms("2026-12-07T13:00:00Z")),
                "limit": "3",
            },
        )
    ]
    assert page.has_more is True and page.next_cursor == "sh1.xyz"
    assert page.meta is not None and page.meta.event_id == EVENT_ID
    assert all(isinstance(r, SportsOddsChange) for r in page.data)
    assert [(r.kind, r.prob, r.status) for r in page.data] == [
        ("new", 0.6, "open"),
        ("change", 0.61, "open"),
        ("removed", None, "removed"),
    ]
    first = page.data[0]
    assert (first.venue, first.market_type, first.side) == ("kalshi", "moneyline", "home")
    assert first.observed_at == utc("2026-12-07T12:00:00Z")


def test_odds_history_cursor_alone_is_sent_unchanged_without_a_window() -> None:
    client, api = mock_client(lambda path, q: _page([]))

    client.sports.odds.history(EVENT_ID, cursor="sh1.xyz")
    client.sports.odds.history(EVENT_ID, market="spread", venues=["kalshi"], cursor="sh1.xyz")

    path = f"/v1/sports/odds/{EVENT_ID}/history"
    assert api.calls == [
        (path, {"cursor": "sh1.xyz"}),
        (path, {"market": "spread", "venues": "kalshi", "cursor": "sh1.xyz"}),
    ]


def test_odds_history_iterate_fixes_end_and_follows_every_cursor() -> None:
    pages = {
        None: _page([_change("new", "2026-12-07T12:00:00Z", 0.6)], next_cursor="sh1.p2"),
        "sh1.p2": _page([], next_cursor="sh1.p3"),
        "sh1.p3": _page([_change("change", "2026-12-07T12:00:05Z", 0.61)]),
    }
    client, api = mock_client(lambda path, q: pages[q.get("cursor")])

    rows = list(client.sports.odds.iterate_history(EVENT_ID, venues=["kalshi"]))

    assert [r.kind for r in rows] == ["new", "change"]
    assert len({q["end"] for _, q in api.calls}) == 1, "every page must send the same end"
    assert all("start" not in q and q["venues"] == "kalshi" for _, q in api.calls)
    assert [q.get("cursor") for _, q in api.calls] == [None, "sh1.p2", "sh1.p3"]


def test_odds_history_aiterate_keeps_an_explicit_window() -> None:
    pages = {
        None: _page([_change("new", "2026-12-07T12:00:00Z", 0.6)], next_cursor="sh1.p2"),
        "sh1.p2": _page([]),
    }
    client, api = mock_client(lambda path, q: pages[q.get("cursor")])

    async def run() -> list[SportsOddsChange]:
        it = client.sports.odds.aiterate_history(
            EVENT_ID, start="2026-12-07T12:00:00Z", end="2026-12-07T13:00:00Z"
        )
        return [r async for r in it]

    rows = asyncio.run(run())

    assert len(rows) == 1
    assert {(q["start"], q["end"]) for _, q in api.calls} == {
        (str(ms("2026-12-07T12:00:00Z")), str(ms("2026-12-07T13:00:00Z")))
    }


# ---------------------------------------------------------------------------
# Validation and API errors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "call, message",
    [
        (lambda c: c.sports.odds.current(EVENT_ID, market="props"), "market must be one of"),
        (lambda c: c.sports.odds.current(EVENT_ID, lines="alt"), "lines must be one of"),
        (lambda c: c.sports.odds.current(EVENT_ID, outcomes="raw"), "outcomes must be one of"),
        (lambda c: c.sports.odds.history(EVENT_ID, market="Moneyline"), "market must be one of"),
        (lambda c: c.sports.events.list(status="in_play"), "status must be one of"),
        (lambda c: c.sports.events.list(limit=0), f"between 1 and {SPORTS_EVENTS_MAX_LIMIT}"),
        (lambda c: c.sports.events.list(limit=SPORTS_EVENTS_MAX_LIMIT + 1), "between 1 and 1000"),
        (
            lambda c: c.sports.odds.history(EVENT_ID, limit=SPORTS_HISTORY_MAX_LIMIT + 1),
            "between 1 and 5000",
        ),
        (lambda c: c.sports.events.list(venue=" "), "venue must be a venue slug"),
        (lambda c: c.sports.coverage.get(venues=["kalshi", 3]), "venues must be"),
        (lambda c: c.sports.odds.get(EVENT_ID, timestamp="yesterday"), "timestamp must be"),
    ],
)
def test_bad_arguments_raise_before_sending(call: Callable[[Any], Any], message: str) -> None:
    client, api = mock_client(_refuse)

    with pytest.raises(ValueError, match=message):
        call(client)
    assert api.requests == []


def test_an_unknown_venue_raises_the_typed_error_with_valid_values() -> None:
    client, _ = mock_client(
        lambda path, q: _error(
            400,
            "invalid_parameter",
            "'nowhere' is not a sports venue here. "
            "Use one of: hip4, kalshi, polymarket, polymarket_us.",
            param="venues",
            valid_values=["hip4", "kalshi", "polymarket", "polymarket_us"],
        )
    )

    with pytest.raises(OxArchiveError) as caught:
        client.sports.odds.current(EVENT_ID, venues="nowhere")

    err = caught.value
    assert (err.status, err.error_code, err.param) == (400, "invalid_parameter", "venues")
    assert err.valid_values == ["hip4", "kalshi", "polymarket", "polymarket_us"]


def test_a_refused_cursor_raises_invalid_cursor() -> None:
    client, _ = mock_client(
        lambda path, q: _error(
            400,
            "invalid_cursor",
            "Invalid cursor. Pass back meta.next_cursor from the previous page unchanged, "
            "with the same filters.",
            param="cursor",
        )
    )

    with pytest.raises(OxArchiveError) as caught:
        client.sports.odds.history(EVENT_ID, end="2026-12-07T13:00:00Z", cursor="sh1.stale")

    assert (caught.value.error_code, caught.value.param) == ("invalid_cursor", "cursor")


def test_routes_that_are_not_on_yet_answer_route_not_found() -> None:
    client, _ = mock_client(
        lambda path, q: _error(404, "route_not_found", "No route for GET /v1/sports/leagues")
    )

    with pytest.raises(OxArchiveError) as caught:
        client.sports.leagues.list()

    assert caught.value.error_code == "route_not_found"


# ---------------------------------------------------------------------------
# Async twins
# ---------------------------------------------------------------------------


def _router(path: str, query: dict[str, str]) -> Any:
    if path == "/v1/sports/leagues":
        return envelope(LEAGUES)
    if path == "/v1/sports/venues":
        return envelope(VENUES)
    if path == "/v1/sports/coverage":
        return envelope(COVERAGE)
    if path == "/v1/sports/events":
        return _page([_event()])
    if path == f"/v1/sports/events/{EVENT_ID}":
        return envelope({**_event(), "venues": [], "odds": {"venues": []}}, event_id=EVENT_ID)
    if path == f"/v1/sports/odds/{EVENT_ID}":
        return envelope(ODDS, event_id=EVENT_ID)
    if path == f"/v1/sports/odds/{EVENT_ID}/history":
        return _page([_change("new", "2026-12-07T12:00:00Z", 0.6)])
    raise AssertionError(f"unexpected {path}")


def test_async_methods_send_the_same_requests_and_return_the_same_records() -> None:
    client, api = mock_client(_router)
    start, end = "2026-12-07", "2026-12-08"

    sync = [
        client.sports.leagues.list(),
        client.sports.venues.list(),
        client.sports.coverage.get(venues="kalshi", start=start, end=end),
        client.sports.events.list(league="nfl", start=start, end=end),
        client.sports.events.get(EVENT_ID),
        client.sports.odds.current(EVENT_ID, market="moneyline"),
        client.sports.odds.get(EVENT_ID, timestamp="2026-12-07T15:00:00Z"),
        client.sports.odds.history(EVENT_ID, venues=["kalshi"], start=start, end=end),
    ]

    async def run() -> list[Any]:
        return [
            await client.sports.leagues.alist(),
            await client.sports.venues.alist(),
            await client.sports.coverage.aget(venues="kalshi", start=start, end=end),
            await client.sports.events.alist(league="nfl", start=start, end=end),
            await client.sports.events.aget(EVENT_ID),
            await client.sports.odds.acurrent(EVENT_ID, market="moneyline"),
            await client.sports.odds.aget(EVENT_ID, timestamp="2026-12-07T15:00:00Z"),
            await client.sports.odds.ahistory(EVENT_ID, venues=["kalshi"], start=start, end=end),
        ]

    asyn = asyncio.run(run())

    half = len(api.calls) // 2
    assert api.calls[:half] == api.calls[half:]
    assert sync == asyn
