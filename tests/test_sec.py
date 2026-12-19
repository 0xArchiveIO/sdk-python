"""SEC EDGAR filings (client.sec, client.hyperliquid.hip3.filings).

Every call goes through the real ``Client`` into a mocked transport, so the
tests check the exact path and query the SDK sends as well as how it parses
the answer. The response bodies are shaped like the API's JSON for these
routes (version 2026-10-01), field for field. The filings are SEC's own
records (NVIDIA's earnings 8-K for its third quarter of fiscal 2027, and its
10-Qs of 2016, whose third-quarter report revised the first quarter's net
income, a retrospective accounting change); the
HIP-3 reaction is xyz:NVDA's order book mid at each point.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
from typing import Any, Optional

import httpx
import pytest
from _mock_api import envelope, mock_client

import oxarchive
from oxarchive import (
    CursorResponse,
    Hip3Filing,
    OxArchiveError,
    PlanRequiredError,
    ResponseMeta,
    SecCompany,
    SecDocument,
    SecDocumentText,
    SecFact,
    SecFiling,
    SecReaction,
)
from oxarchive.resources.sec import (
    SEC_COMPANIES_MAX_LIMIT,
    SEC_DOCUMENT_TEXT_MAX_LIMIT,
    SEC_DOCUMENT_TEXT_MIN_LIMIT,
    SEC_FACTS_MAX_REPORTS,
    SEC_FILINGS_DEFAULT_LIMIT,
    SEC_FILINGS_MAX_LIMIT,
)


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


ARCHIVE = "https://www.sec.gov/Archives/edgar/data"
ACCEPTED = "2026-11-17T21:20:51.000Z"
ACCEPTED_MS = 1_794_950_451_000

# ---------------------------------------------------------------------------
# Response bodies
# ---------------------------------------------------------------------------

EARNINGS_8K: dict[str, Any] = {
    "accession": "0001045810-26-000088",
    "form": "8-K",
    "items": [
        {"code": "2.02", "title": "Results of Operations and Financial Condition"},
        {"code": "9.01", "title": "Financial Statements and Exhibits"},
    ],
    "accepted_at": ACCEPTED,
    "accepted_at_ms": ACCEPTED_MS,
    "filed_date": "2026-11-17",
    "period_of_report": "2026-11-17",
    "observed_at": None,
    "observed_at_ms": None,
    "companies": [{"cik": 1045810, "name": "NVIDIA CORP"}],
    "primary_document": "nvda-20261117.htm",
    "size_bytes": 1062246,
    "is_xbrl": True,
    "is_inline_xbrl": True,
    "url": f"{ARCHIVE}/1045810/000104581026000088/nvda-20261117.htm",
    "index_url": f"{ARCHIVE}/1045810/000104581026000088/0001045810-26-000088-index.htm",
}

# An insider's Form 3 (the insider's name left out): two filers, no items, a null
# XBRL flag and no observed_at.
FORM_3: dict[str, Any] = {
    "accession": "0001197649-26-000015",
    "form": "3",
    "items": [],
    "accepted_at": "2026-12-03T01:50:05.000Z",
    "accepted_at_ms": 1_796_262_605_000,
    "filed_date": "2026-12-02",
    "period_of_report": "2026-11-22",
    "observed_at": None,
    "observed_at_ms": None,
    "companies": [
        {"cik": 1045810, "name": "NVIDIA CORP"},
        {"cik": 1197649, "name": "REPORTING PERSON"},
    ],
    "primary_document": "xslF345X06/wk-form3_1796262602.xml",
    "size_bytes": 19863,
    "is_xbrl": False,
    "is_inline_xbrl": None,
    "url": f"{ARCHIVE}/1045810/000119764926000015/xslF345X06/wk-form3_1796262602.xml",
    "index_url": f"{ARCHIVE}/1045810/000119764926000015/0001197649-26-000015-index.htm",
}

# A filing seen live before the nightly refresh completes it: no document yet.
LIVE_8K: dict[str, Any] = {
    "accession": "0001193125-26-491101",
    "form": "8-K",
    "items": [
        {"code": "8.01", "title": "Other Events"},
        {"code": "9.01", "title": "Financial Statements and Exhibits"},
    ],
    "accepted_at": "2026-12-08T22:02:47.000Z",
    "accepted_at_ms": 1_796_767_367_000,
    "filed_date": "2026-12-08",
    "period_of_report": "2026-12-07",
    "observed_at": "2026-12-08T22:03:04.000Z",
    "observed_at_ms": 1_796_767_384_000,
    "companies": [{"cik": 853816, "name": "LANDSTAR SYSTEM INC"}],
    "primary_document": None,
    "size_bytes": None,
    "is_xbrl": None,
    "is_inline_xbrl": None,
    "url": None,
    "index_url": f"{ARCHIVE}/853816/000119312526491101/0001193125-26-491101-index.htm",
}


def _point(
    at: str,
    mid: Optional[float],
    book: Optional[str],
    move: Optional[float] = None,
    with_move: bool = True,
) -> dict[str, Any]:
    p: dict[str, Any] = {
        "time": at,
        "time_ms": ms(at),
        "mid": mid,
        "book_time": book,
        "book_time_ms": ms(book) if book else None,
    }
    if with_move:
        p["move_pct"] = move
    return p


REACTION_FINAL: dict[str, Any] = {
    "status": "final",
    "at": _point(ACCEPTED, 160.36, ACCEPTED, with_move=False),
    "5m": _point("2026-11-17T21:25:51.000Z", 158.785, "2026-11-17T21:25:51.000Z", -0.98),
    "1h": _point("2026-11-17T22:20:51.000Z", 157.97, "2026-11-17T22:20:51.000Z", -1.49),
    "24h": _point(
        "2026-11-18T21:20:51.000Z", 151.45499999999998, "2026-11-18T21:20:51.000Z", -5.55
    ),
    "next_open": _point("2026-11-18T14:30:00.000Z", 159.215, "2026-11-18T14:30:00.000Z", -0.71),
    "measured_at": "2026-11-18T21:21:53.000Z",
}

# Measured an hour in: the later points have not passed, so their mids are null, never 0.
REACTION_MEASURING: dict[str, Any] = {
    "status": "measuring",
    "at": _point(ACCEPTED, 160.36, ACCEPTED, with_move=False),
    "5m": _point("2026-11-17T21:25:51.000Z", 158.785, "2026-11-17T21:25:51.000Z", -0.98),
    "1h": _point("2026-11-17T22:20:51.000Z", 157.97, "2026-11-17T22:20:51.000Z", -1.49),
    "24h": _point("2026-11-18T21:20:51.000Z", None, None, None),
    "next_open": _point("2026-11-18T14:30:00.000Z", None, None, None),
    "measured_at": "2026-11-17T22:21:52.000Z",
}

HIP3_8K = {
    **EARNINGS_8K,
    "markets": [{"symbol": "xyz:NVDA", "cik": 1045810, "reaction": REACTION_FINAL}],
}

NVDA_COMPANY: dict[str, Any] = {
    "cik": 1045810,
    "name": "NVIDIA CORP",
    "tickers": ["NVDA"],
    "exchanges": ["Nasdaq"],
    "entity_type": "operating",
    "sic": "3674",
    "sic_description": "Semiconductors & Related Devices",
    "former_names": ["NVIDIA CORP/DE", "NVIDIA CORP/CA"],
    "markets": [{"venue": "hip3", "symbol": "cash:NVDA"}, {"venue": "hip3", "symbol": "xyz:NVDA"}],
}

# NVIDIA's net income for the quarter ended 2016-05-01, first reported in the
# 10-Q of 2016-05-25, revised in the 10-Q of 2016-11-22 (a retrospective
# accounting change).
FIRST_REPORT: dict[str, Any] = {
    "taxonomy": "us-gaap",
    "concept": "NetIncomeLoss",
    "unit": "USD",
    "period_start": "2016-02-01",
    "period_end": "2016-05-01",
    "value": 196000000,
    "accession": "0001045810-16-000275",
    "form": "10-Q",
    "fy": 2017,
    "fp": "Q1",
    "filed_date": "2016-05-25",
    "frame": None,
    "accepted_at": "2016-05-25T20:55:13.000Z",
    "accepted_at_ms": 1_464_209_713_000,
    "reports": 1,
    "first_value": 196000000,
    "first_accession": "0001045810-16-000275",
}

REVISED: dict[str, Any] = {
    **FIRST_REPORT,
    "value": 208000000,
    "accession": "0001045810-16-000353",
    "fp": "Q3",
    "filed_date": "2016-11-22",
    "accepted_at": "2016-11-22T21:29:33.000Z",
    "accepted_at_ms": 1_479_850_173_000,
    "reports": 2,
}

FORBIDDEN = _error(
    403,
    "forbidden",
    "SEC filings are included with the Build, Pro, Scale and Enterprise plans. Upgrade at https://0xarchive.io/pricing.",
    datatype="sec_filings",
    required_plans=["build", "pro", "scale", "enterprise"],
    upgrade_url="https://0xarchive.io/pricing",
)


# ---------------------------------------------------------------------------
# client.sec.filings
# ---------------------------------------------------------------------------


def test_filings_list_sends_the_filters_and_parses_every_field() -> None:
    client, api = mock_client(lambda p, q: _page([EARNINGS_8K, FORM_3, LIVE_8K], next_cursor=None))

    page = client.sec.filings.list(
        ticker="NVDA",
        form=["8-K", "10-Q"],
        items="2.02, 9.01",
        start="2026-11-01T00:00:00Z",
        end=datetime(2026, 12, 1, tzinfo=timezone.utc),
        limit=3,
    )

    assert api.calls == [
        (
            "/v1/sec/filings",
            {
                "ticker": "NVDA",
                "form": "8-K,10-Q",
                "items": "2.02,9.01",
                "start": str(ms("2026-11-01T00:00:00Z")),
                "end": str(ms("2026-12-01T00:00:00Z")),
                "limit": "3",
            },
        )
    ]
    assert isinstance(page, CursorResponse)
    assert page.has_more is False and page.next_cursor is None
    filing = page.data[0]
    assert isinstance(filing, SecFiling)
    assert filing.accession == "0001045810-26-000088"
    assert [(i.code, i.title) for i in filing.items] == [
        ("2.02", "Results of Operations and Financial Condition"),
        ("9.01", "Financial Statements and Exhibits"),
    ]
    assert filing.accepted_at == utc(ACCEPTED) and filing.accepted_at_ms == ACCEPTED_MS
    # Loaded from SEC's archive: the time 0xArchive first held it was not recorded.
    assert filing.observed_at is None and filing.observed_at_ms is None
    assert filing.filed_date == date(2026, 11, 17) and filing.period_of_report == date(2026, 11, 17)
    assert [(c.cik, c.name) for c in filing.companies] == [(1045810, "NVIDIA CORP")]
    assert filing.is_xbrl is True and filing.is_inline_xbrl is True
    assert filing.url == f"{ARCHIVE}/1045810/000104581026000088/nvda-20261117.htm"

    form3 = page.data[1]
    assert form3.items == [] and len(form3.companies) == 2
    assert form3.observed_at is None and form3.observed_at_ms is None
    assert form3.is_xbrl is False and form3.is_inline_xbrl is None

    live = page.data[2]
    assert live.primary_document is None and live.url is None and live.size_bytes is None
    assert live.observed_at_ms - live.accepted_at_ms == 17_000


def test_filings_list_by_cik_and_by_market() -> None:
    client, api = mock_client(lambda p, q: _page([]))

    client.sec.filings.list(cik=1045810)
    client.sec.filings.list(cik="0001045810")
    client.sec.filings.list(market="xyz:NVDA")

    assert [q for _, q in api.calls] == [
        {"cik": "1045810"},
        {"cik": "0001045810"},
        {"market": "xyz:NVDA"},
    ]


def test_filings_list_takes_one_company_filter_only() -> None:
    client, _ = mock_client(_refuse)

    with pytest.raises(ValueError, match="one of cik, ticker and market"):
        client.sec.filings.list(cik=1045810, ticker="NVDA")
    with pytest.raises(ValueError, match="limit must be between 1 and 200"):
        client.sec.filings.list(limit=0)
    with pytest.raises(ValueError, match="limit must be between 1 and 200"):
        client.sec.filings.list(limit=SEC_FILINGS_MAX_LIMIT + 1)
    with pytest.raises(ValueError, match="limit must be between 1 and 200"):
        client.sec.filings.iterate(limit=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="limit must be between 1 and 200"):
        client.hyperliquid.hip3.filings.list(limit=201)
    with pytest.raises(ValueError, match="limit must be between 1 and 100"):
        client.sec.companies.list(limit=SEC_COMPANIES_MAX_LIMIT + 1)
    with pytest.raises(ValueError, match="form"):
        client.sec.filings.list(form=["8-K", 10])  # type: ignore[list-item]


def test_filings_pages_follow_the_cursor_with_the_same_window() -> None:
    cursor = f"{ACCEPTED_MS}_0001045810-26-000088"
    pages = {
        None: _page([LIVE_8K, EARNINGS_8K], next_cursor=cursor),
        cursor: _page([FORM_3]),
    }
    client, api = mock_client(lambda p, q: pages[q.get("cursor")])

    first = client.sec.filings.list(cik=1045810, limit=2)
    assert first.has_more is True and first.next_cursor == cursor

    walked = list(client.sec.filings.iterate(cik=1045810, limit=2))

    assert [f.accession for f in walked] == [
        "0001193125-26-491101",
        "0001045810-26-000088",
        "0001197649-26-000015",
    ]
    # The iterator fixes end before the first request and sends it on every page.
    walk = api.calls[1:]
    assert len(walk) == 2
    assert walk[0][1]["end"] == walk[1][1]["end"]
    assert "cursor" not in walk[0][1] and walk[1][1]["cursor"] == cursor


def test_iterators_keep_going_past_an_empty_page_while_has_more() -> None:
    # A company walk with no start reads one window per page: a window with no
    # filings is an empty page with has_more true, not the end.
    first = f"{ACCEPTED_MS}_0001045810-26-000088"
    second = "1668812451000_9999999999-99-999999"  # an edge cursor: the next window
    pages = {
        None: _page([EARNINGS_8K], next_cursor=first),
        first: _page([], next_cursor=second),
        second: _page([FORM_3]),
    }
    hip3_pages = {
        None: _page([], next_cursor=first),
        first: _page([HIP3_8K]),
    }

    def answer(path: str, query: dict[str, str]) -> dict[str, Any]:
        book = hip3_pages if path.endswith("/hip3/filings") else pages
        return book[query.get("cursor")]

    client, api = mock_client(answer)

    walked = [f.accession for f in client.sec.filings.iterate(ticker="NVDA")]
    hip3 = [f.accession for f in client.hyperliquid.hip3.filings.iterate(symbol="xyz:NVDA")]

    async def run() -> tuple[list[str], list[str]]:
        a = [f.accession async for f in client.sec.filings.aiterate(ticker="NVDA")]
        b = [f.accession async for f in client.hyperliquid.hip3.filings.aiterate(symbol="xyz:NVDA")]
        return a, b

    awalked, ahip3 = asyncio.run(run())

    assert walked == awalked == ["0001045810-26-000088", "0001197649-26-000015"]
    assert hip3 == ahip3 == ["0001045810-26-000088"]
    sec_calls = [q for p, q in api.calls if p == "/v1/sec/filings"]
    assert [q.get("cursor") for q in sec_calls[:3]] == [None, first, second]
    # No start was sent: the server pages back through the company's history.
    assert all("start" not in q for q in sec_calls)


def test_a_company_walk_reads_through_a_run_of_empty_pages() -> None:
    # The shape of NVIDIA's 10-K walk (ticker NVDA, form 10-K, limit 200): twelve
    # windows of up to 1,460 days, the last five empty, and only the twelfth
    # with has_more false.
    sizes = [4, 4, 4, 4, 4, 4, 1, 0, 0, 0, 0, 0]
    cursors = [f"{1_671_565_959_963 - i * 126_144_000_001}_9999999999-99-999999" for i in range(11)]
    pages: dict[Optional[str], dict[str, Any]] = {}
    for i, size in enumerate(sizes):
        sent = None if i == 0 else cursors[i - 1]
        pages[sent] = _page([FORM_3] * size, next_cursor=cursors[i] if i < len(cursors) else None)
    client, api = mock_client(lambda p, q: pages[q.get("cursor")])

    walked = list(client.sec.filings.iterate(ticker="NVDA", form="10-K", limit=200))

    async def run() -> int:
        rows = client.sec.filings.aiterate(ticker="NVDA", form="10-K", limit=200)
        return len([f async for f in rows])

    assert len(walked) == asyncio.run(run()) == 25
    assert len(api.calls) == 24
    assert [q.get("cursor") for _, q in api.calls[:12]] == [None, *cursors]


def test_an_explicit_start_past_the_plan_range_is_historical_range_exceeded() -> None:
    client, _ = mock_client(
        lambda p, q: _error(
            400,
            "historical_range_exceeded",
            "Maximum range is 1460 days per request on your plan. Requested range is 9100 days. "
            "Ask for at most 1460 days at a time and page each window with meta.next_cursor, or "
            "pass cik, ticker or market without start: the filings come newest first and "
            "meta.next_cursor pages back through the whole history.",
            param="start",
        )
    )

    with pytest.raises(OxArchiveError) as e:
        client.sec.filings.list(cik=1045810, start="2001-01-01", end="2026-12-01")

    assert e.value.error_code == "historical_range_exceeded" and e.value.param == "start"


def test_filings_get_and_its_response_meta() -> None:
    client, api = mock_client(lambda p, q: envelope(EARNINGS_8K))

    filing = client.sec.filings.get(" 0001045810-26-000088 ")

    assert api.calls == [("/v1/sec/filings/0001045810-26-000088", {})]
    assert isinstance(filing.response_meta, ResponseMeta)
    assert filing.response_meta.request_id == "req-test"
    assert filing.index_url.endswith("0001045810-26-000088-index.htm")


def test_filings_get_refuses_what_is_not_an_accession_number() -> None:
    client, _ = mock_client(_refuse)

    for bad in ["", "0001045810-26-00008", "../facts", "0001045810_26_000088"]:
        with pytest.raises(ValueError, match="accession"):
            client.sec.filings.get(bad)


def test_a_filing_that_is_not_held_is_not_found() -> None:
    client, _ = mock_client(
        lambda p, q: _error(404, "not_found", "No filing 0001045810-26-999999 is held.")
    )

    with pytest.raises(OxArchiveError) as e:
        client.sec.filings.get("0001045810-26-999999")

    assert e.value.error_code == "not_found" and e.value.status == 404


def test_a_market_that_is_not_a_company_is_not_found() -> None:
    message = (
        "xyz:CL is not a company that files with the SEC (commodities, indexes, currencies, "
        "crypto and ETFs are not; GET /v1/sec/companies lists the markets that are)."
    )
    client, _ = mock_client(lambda p, q: _error(404, "not_found", message, param="market"))

    with pytest.raises(OxArchiveError) as e:
        client.sec.filings.list(market="xyz:CL")

    assert e.value.error_code == "not_found" and e.value.param == "market"


def test_a_free_key_is_refused_with_plan_required() -> None:
    client, _ = mock_client(lambda p, q: FORBIDDEN)

    with pytest.raises(PlanRequiredError) as e:
        client.sec.filings.list()

    assert e.value.datatype == "sec_filings"
    assert e.value.required_plans == ["build", "pro", "scale", "enterprise"]


def test_a_malformed_cursor_is_invalid_cursor() -> None:
    client, _ = mock_client(
        lambda p, q: _error(
            400,
            "invalid_cursor",
            "Invalid cursor. Pass back meta.next_cursor from the previous page unchanged.",
            param="cursor",
        )
    )

    with pytest.raises(OxArchiveError) as e:
        client.sec.filings.list(cursor="x")

    assert e.value.error_code == "invalid_cursor" and e.value.param == "cursor"


def test_async_filings() -> None:
    client, api = mock_client(
        lambda p, q: envelope(EARNINGS_8K) if p.endswith("-000088") else _page([EARNINGS_8K])
    )

    async def run() -> tuple[Any, Any, list[Any]]:
        page = await client.sec.filings.alist(ticker="NVDA")
        one = await client.sec.filings.aget("0001045810-26-000088")
        walked = [f async for f in client.sec.filings.aiterate(ticker="NVDA")]
        return page, one, walked

    page, one, walked = asyncio.run(run())

    assert page.data[0].accession == one.accession == walked[0].accession
    assert api.calls[1][0] == "/v1/sec/filings/0001045810-26-000088"


# ---------------------------------------------------------------------------
# client.sec.facts
# ---------------------------------------------------------------------------


def test_facts_as_of_before_the_revision_is_the_first_report() -> None:
    as_of = "2016-11-22T21:00:00.000Z"
    client, api = mock_client(lambda p, q: envelope([FIRST_REPORT], as_of=as_of))

    facts = client.sec.facts.history(
        ticker="NVDA",
        concept="us-gaap:NetIncomeLoss",
        unit="USD",
        start="2016-04-01",
        end="2016-05-31",
        as_of=as_of,
    )

    assert api.calls == [
        (
            "/v1/sec/facts",
            {
                "ticker": "NVDA",
                "concept": "us-gaap:NetIncomeLoss",
                "unit": "USD",
                "start": str(ms("2016-04-01T00:00:00Z")),
                "end": str(ms("2016-05-31T00:00:00Z")),
                "as_of": str(ms(as_of)),
            },
        )
    ]
    assert facts.next_cursor is None and facts.has_more is False
    assert facts.meta is not None and facts.meta.as_of == utc(as_of)
    fact = facts.data[0]
    assert isinstance(fact, SecFact)
    assert (fact.value, fact.accession, fact.reports) == (196000000, "0001045810-16-000275", 1)
    assert fact.period_start == date(2016, 2, 1) and fact.period_end == date(2016, 5, 1)
    assert fact.frame is None and fact.fy == 2017 and fact.fp == "Q1"


def test_facts_after_the_revision_show_the_first_value() -> None:
    client, _ = mock_client(lambda p, q: envelope([REVISED], as_of="2016-11-23T00:00:00.000Z"))

    fact = client.sec.facts.history(
        cik=1045810, concept="NetIncomeLoss", as_of=ms("2016-11-23T00:00:00Z")
    ).data[0]

    assert fact.value == 208000000 and fact.accession == "0001045810-16-000353"
    assert fact.first_value == 196000000 and fact.first_accession == "0001045810-16-000275"
    assert fact.reports == 2
    assert fact.accepted_at == utc("2016-11-22T21:29:33Z")


def test_facts_need_a_company_and_a_concept_and_take_no_market() -> None:
    client, _ = mock_client(_refuse)

    with pytest.raises(ValueError, match="cik or ticker"):
        client.sec.facts.history(concept="Revenues")
    with pytest.raises(ValueError, match="concept"):
        client.sec.facts.history(ticker="NVDA", concept=" ")
    with pytest.raises(ValueError, match="one of"):
        client.sec.facts.history(cik=1045810, ticker="NVDA", concept="Revenues")
    with pytest.raises(TypeError):
        client.sec.facts.history(market="xyz:NVDA", concept="Revenues")  # type: ignore[call-arg]


def test_facts_over_the_report_cap_are_refused() -> None:
    client, _ = mock_client(
        lambda p, q: _error(
            400,
            "invalid_parameter",
            "More reports than one call returns: pass unit, or narrow start and end.",
            param="start",
        )
    )

    with pytest.raises(OxArchiveError) as e:
        client.sec.facts.history(ticker="NVDA", concept="Revenues")

    assert e.value.error_code == "invalid_parameter" and e.value.param == "start"
    assert SEC_FACTS_MAX_REPORTS == 20_000


def test_async_facts() -> None:
    client, _ = mock_client(lambda p, q: envelope([REVISED]))

    facts = asyncio.run(client.sec.facts.ahistory(ticker="NVDA", concept="NetIncomeLoss"))

    assert facts.data[0].value == 208000000


# ---------------------------------------------------------------------------
# client.sec.companies
# ---------------------------------------------------------------------------


def test_companies_list() -> None:
    client, api = mock_client(lambda p, q: envelope([NVDA_COMPANY]))

    companies = client.sec.companies.list(q="nvidia", limit=5)
    mapped = client.sec.companies.list()

    assert api.calls == [
        ("/v1/sec/companies", {"q": "nvidia", "limit": "5"}),
        ("/v1/sec/companies", {}),
    ]
    company = companies[0]
    assert isinstance(company, SecCompany)
    assert (company.cik, company.tickers, company.sic) == (1045810, ["NVDA"], "3674")
    assert [m.symbol for m in company.markets] == ["cash:NVDA", "xyz:NVDA"]
    assert mapped[0].former_names == ["NVIDIA CORP/DE", "NVIDIA CORP/CA"]


def test_async_companies() -> None:
    client, _ = mock_client(lambda p, q: envelope([NVDA_COMPANY]))

    companies = asyncio.run(client.sec.companies.alist(q="NVDA"))

    assert companies[0].name == "NVIDIA CORP"


# ---------------------------------------------------------------------------
# client.hyperliquid.hip3.filings
# ---------------------------------------------------------------------------


def test_hip3_filings_carry_each_markets_reaction() -> None:
    client, api = mock_client(lambda p, q: _page([HIP3_8K], symbol="xyz:NVDA", venue="hip3"))

    page = client.hyperliquid.hip3.filings.list(
        symbol="xyz:NVDA", items="2.02", start="2026-11-01", end="2026-12-01"
    )

    assert api.calls == [
        (
            "/v1/hyperliquid/hip3/filings",
            {
                "symbol": "xyz:NVDA",
                "items": "2.02",
                "start": str(ms("2026-11-01T00:00:00Z")),
                "end": str(ms("2026-12-01T00:00:00Z")),
            },
        )
    ]
    assert page.meta is not None and (page.meta.symbol, page.meta.venue) == ("xyz:NVDA", "hip3")
    filing = page.data[0]
    assert isinstance(filing, Hip3Filing) and isinstance(filing, SecFiling)
    market = filing.markets[0]
    assert (market.symbol, market.cik) == ("xyz:NVDA", 1045810)
    r = market.reaction
    assert isinstance(r, SecReaction) and r.status == "final"
    assert r.at.mid == 160.36 and r.at.move_pct is None
    assert (r.after_5m.mid, r.after_5m.move_pct) == (158.785, -0.98)
    assert (r.after_1h.mid, r.after_1h.move_pct) == (157.97, -1.49)
    assert (r.after_24h.mid, r.after_24h.move_pct) == (151.45499999999998, -5.55)
    assert r.next_open.time == utc("2026-11-18T14:30:00Z") and r.next_open.move_pct == -0.71
    # The API's keys come back with by_alias.
    dumped = r.model_dump(by_alias=True)
    assert set(dumped) >= {"status", "at", "5m", "1h", "24h", "next_open", "measured_at"}


def test_hip3_reaction_points_not_passed_are_null_never_zero() -> None:
    unmeasured = {
        **EARNINGS_8K,
        "markets": [{"symbol": "cash:NVDA", "cik": 1045810, "reaction": None}],
    }
    measuring = {
        **EARNINGS_8K,
        "markets": [{"symbol": "xyz:NVDA", "cik": 1045810, "reaction": REACTION_MEASURING}],
    }
    client, _ = mock_client(lambda p, q: _page([measuring, unmeasured]))

    page = client.hyperliquid.hip3.filings.list()

    r = page.data[0].markets[0].reaction
    assert r is not None and r.status == "measuring"
    assert (
        r.after_24h.mid is None and r.after_24h.move_pct is None and r.after_24h.book_time is None
    )
    assert r.after_24h.time == utc("2026-11-18T21:20:51Z")
    assert page.data[1].markets[0].reaction is None


def test_hip3_filings_before_the_first_order_book_say_where_coverage_starts() -> None:
    notice = (
        "HIP-3 filings start with the HIP-3 order books; earlier filings of these companies "
        "are at /v1/sec/filings."
    )
    client, _ = mock_client(
        lambda p, q: _page([], coverage_from="2026-02-16T16:57:00.000Z", notice=notice)
    )

    page = client.hyperliquid.hip3.filings.list(start="2026-01-01", end="2026-02-01")

    assert page.data == []
    assert page.meta is not None and page.meta.coverage_from == utc("2026-02-16T16:57:00Z")
    assert page.meta.notice == notice


def test_hip3_filings_iterate_follows_the_cursor() -> None:
    cursor = f"{ACCEPTED_MS}_0001045810-26-000088"
    pages = {None: _page([HIP3_8K], next_cursor=cursor), cursor: _page([])}
    client, api = mock_client(lambda p, q: pages[q.get("cursor")])

    walked = list(client.hyperliquid.hip3.filings.iterate(symbol="xyz:NVDA"))

    assert [f.accession for f in walked] == ["0001045810-26-000088"]
    assert len(api.calls) == 2 and api.calls[0][1]["end"] == api.calls[1][1]["end"]

    async def run() -> list[Any]:
        return [f async for f in client.hyperliquid.hip3.filings.aiterate(symbol="xyz:NVDA")]

    assert [f.accession for f in asyncio.run(run())] == ["0001045810-26-000088"]
    assert (
        asyncio.run(client.hyperliquid.hip3.filings.alist()).data[0].markets[0].symbol == "xyz:NVDA"
    )


# ---------------------------------------------------------------------------
# Constants and exports
# ---------------------------------------------------------------------------


def test_the_largest_limits_are_sent_unchanged() -> None:
    client, api = mock_client(lambda p, q: _page([]))

    client.sec.filings.list(limit=SEC_FILINGS_MAX_LIMIT)
    client.hyperliquid.hip3.filings.list(limit=SEC_FILINGS_MAX_LIMIT)
    client.sec.companies.list(limit=SEC_COMPANIES_MAX_LIMIT)

    assert [q["limit"] for _, q in api.calls] == ["200", "200", "100"]


def test_limits_match_the_api() -> None:
    assert (SEC_FILINGS_DEFAULT_LIMIT, SEC_FILINGS_MAX_LIMIT, SEC_COMPANIES_MAX_LIMIT) == (
        50,
        200,
        100,
    )


def test_the_sec_types_are_exported() -> None:
    for name in [
        "SecFiling",
        "SecItem",
        "SecFilingCompany",
        "SecReaction",
        "SecReactionPoint",
        "SecReactionStatus",
        "Hip3Filing",
        "Hip3FilingMarket",
        "SecFact",
        "SecCompany",
        "SecCompanyMarket",
        "SecDocument",
        "SecDocumentText",
        "SecDocumentFormat",
        "SecDocumentMarkup",
        "SecTextOmitted",
    ]:
        assert name in oxarchive.__all__ and hasattr(oxarchive, name)


# ---------------------------------------------------------------------------
# client.sec.filings documents and text
# ---------------------------------------------------------------------------

# The documents of NVIDIA's 8-K 0001045810-26-000088 as the API lists them.
# Types, file names, markup, sizes, text lengths and the reasons a text is not
# held are the filing's own; original_length is illustrative.
FOLDER = f"{ARCHIVE}/1045810/000104581026000088"
_DOCS = [
    (1, "8-K", "nvda-20261117.htm", "8-K", "html", 26826, 4347, None),
    (2, "EX-99.1", "q3fy27pr.htm", "EX-99.1", "html", 347955, 25330, None),
    (3, "EX-99.2", "q3fy27cfocommentary.htm", "EX-99.2", "html", 251345, 21038, None),
    (4, "EX-99.3", "supplementalfinancialinfor.htm", "EX-99.3", "html", 240440, 12037, None),
    (
        5,
        "EX-101.SCH",
        "nvda-20261117.xsd",
        "XBRL TAXONOMY EXTENSION SCHEMA DOCUMENT",
        None,
        2140,
        0,
        "xbrl",
    ),
    (
        6,
        "EX-101.LAB",
        "nvda-20261117_lab.xml",
        "XBRL TAXONOMY EXTENSION LABEL LINKBASE DOCUMENT",
        None,
        22418,
        0,
        "xbrl",
    ),
    (
        7,
        "EX-101.PRE",
        "nvda-20261117_pre.xml",
        "XBRL TAXONOMY EXTENSION PRESENTATION LINKBASE DOCUMENT",
        None,
        13341,
        0,
        "xbrl",
    ),
    (8, "GRAPHIC", "nvdalogoa19.jpg", "NVDA LOGO", None, 18540, 0, "attachment"),
    (10, "XML", "R1.htm", None, None, 38110, 0, "xbrl"),
    (11, "XML", "report.css", None, None, 2652, 0, "xbrl"),
    (12, "XML", "Show.js", None, None, 973, 0, "xbrl"),
    (14, "XML", "FilingSummary.xml", None, None, 1708, 0, "xbrl"),
    (16, "JSON", "MetaLinks.json", None, None, 17610, 0, "xbrl"),
    (17, "ZIP", "0001045810-26-000088-xbrl.zip", None, None, 72253, 0, "attachment"),
    (18, "XML", "nvda-20261117_htm.xml", "EXTRACTED XBRL INSTANCE DOCUMENT", None, 2724, 0, "xbrl"),
]
DOCUMENTS: list[dict[str, Any]] = [
    {
        "accession": "0001045810-26-000088",
        "seq": seq,
        "type": doc_type,
        "filename": filename,
        "description": description,
        "markup": markup,
        "size": size,
        "text_available": omitted is None,
        "text_length": text_length,
        "original_length": size if omitted is None else 0,
        "text_truncated": False,
        "text_omitted": omitted,
        "url": f"{FOLDER}/{filename}",
    }
    for seq, doc_type, filename, description, markup, size, text_length, omitted in _DOCS
]

# The first 160 characters of the press release's text (EX-99.1). The bodies
# below are shortened to them: nothing past them is reproduced.
RELEASE_START = (
    "NVIDIA Announces Financial Results for Third Quarter Fiscal 2027\n"
    "•Revenue of $115.8 billion, up 103% from a year ago\n"
    "•Data Center revenue of $107.6 billion, up "
)


def _text_body(offset: int, text: str, total: int, fmt: str = "text") -> dict[str, Any]:
    end = offset + len(text)
    data = {
        "accession": "0001045810-26-000088",
        "seq": 2,
        "type": "EX-99.1",
        "filename": "q3fy27pr.htm",
        "description": "EX-99.1",
        "markup": "html",
        "format": fmt,
        "text": text,
        "offset": offset,
        "length": len(text),
        "text_length": total,
        "text_truncated": False,
        "url": f"{FOLDER}/q3fy27pr.htm",
    }
    next_cursor = f"c{end}" if end < total else None
    return _page(data, next_cursor=next_cursor)  # type: ignore[arg-type]


def test_documents_list_every_document_and_why_text_is_not_held() -> None:
    client, api = mock_client(lambda p, q: envelope(DOCUMENTS))

    docs = client.sec.filings.documents("0001045810-26-000088")

    assert api.calls == [("/v1/sec/filings/0001045810-26-000088/documents", {})]
    assert docs.next_cursor is None and docs.has_more is False
    assert [d.seq for d in docs.data] == [1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 12, 14, 16, 17, 18]
    release = docs.data[1]
    assert isinstance(release, SecDocument)
    assert (release.type, release.filename, release.markup) == ("EX-99.1", "q3fy27pr.htm", "html")
    assert (release.text_available, release.text_length, release.text_omitted) == (
        True,
        25330,
        None,
    )
    assert release.url == f"{FOLDER}/q3fy27pr.htm"
    logo = docs.data[7]
    assert (logo.type, logo.text_available, logo.text_omitted, logo.markup) == (
        "GRAPHIC",
        False,
        "attachment",
        None,
    )
    held = [d.seq for d in docs.data if d.text_available]
    assert held == [1, 2, 3, 4]
    assert {d.text_omitted for d in docs.data if not d.text_available} == {"xbrl", "attachment"}
    assert docs.data[8].description is None


def test_a_filing_whose_text_is_not_held_is_an_empty_list_with_a_notice() -> None:
    notice = (
        "The text of this filing is not held. Filing text is being loaded from SEC's daily "
        "feed archive (1995-09-15 onward); coverage grows daily until complete. New filings "
        "are usually readable within a minute of acceptance. The archive has no files for "
        "1996-04-01 to 1996-09-30. SEC's own copy is at the filing's index page."
    )
    client, _ = mock_client(
        lambda p, q: envelope([], notice=notice, coverage_from="2026-12-04T05:00:00.000Z")
    )

    # A filing accepted before the text's current first date.
    docs = client.sec.filings.documents("0001045810-11-000015")

    assert docs.data == []
    assert docs.meta is not None and docs.meta.notice == notice
    assert docs.meta.coverage_from == utc("2026-12-04T05:00:00Z")


def test_document_sends_format_limit_and_cursor() -> None:
    client, api = mock_client(
        lambda p, q: _text_body(int(q.get("cursor", "c0")[1:]), RELEASE_START, 25330)
    )

    page = client.sec.filings.document("0001045810-26-000088", 2, limit=1_000)
    original = client.sec.filings.document(
        "0001045810-26-000088", 2, format="original", cursor="c1000"
    )

    assert api.calls == [
        ("/v1/sec/filings/0001045810-26-000088/documents/2", {"format": "text", "limit": "1000"}),
        (
            "/v1/sec/filings/0001045810-26-000088/documents/2",
            {"format": "original", "cursor": "c1000"},
        ),
    ]
    assert isinstance(page, CursorResponse)
    text = page.data
    assert isinstance(text, SecDocumentText)
    assert text.text.startswith(
        "NVIDIA Announces Financial Results for Third Quarter Fiscal 2027\n"
    )
    assert (text.offset, text.length, text.text_length) == (0, 160, 25330)
    assert page.has_more is True and page.next_cursor == "c160"
    assert original.data.offset == 1000


def test_document_checks_format_limit_and_seq_before_sending() -> None:
    client, _ = mock_client(_refuse)

    with pytest.raises(ValueError, match="format must be one of original, text"):
        client.sec.filings.document("0001045810-26-000088", 2, format="html")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="limit must be between 1000 and 1000000"):
        client.sec.filings.document("0001045810-26-000088", 2, limit=999)
    with pytest.raises(ValueError, match="limit must be between 1000 and 1000000"):
        client.sec.filings.document_text("0001045810-26-000088", 2, limit=1_000_001)
    with pytest.raises(ValueError, match="seq"):
        client.sec.filings.document("0001045810-26-000088", 0)
    with pytest.raises(ValueError, match="seq"):
        client.sec.filings.document("0001045810-26-000088", True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="accession"):
        client.sec.filings.documents("q3fy27pr.htm")
    assert (SEC_DOCUMENT_TEXT_MIN_LIMIT, SEC_DOCUMENT_TEXT_MAX_LIMIT) == (1_000, 1_000_000)


def test_document_text_joins_every_page() -> None:
    # Three pages of the shortened text, to walk the cursor.
    total = len(RELEASE_START)
    cuts = [0, 64, 120, total]
    pages = {
        f"c{start}" if start else None: _text_body(start, RELEASE_START[start:end], total)
        for start, end in zip(cuts, cuts[1:])
    }
    client, api = mock_client(lambda p, q: pages[q.get("cursor")])

    whole = client.sec.filings.document_text("0001045810-26-000088", 2)

    assert whole == RELEASE_START
    assert [q.get("cursor") for _, q in api.calls] == [None, "c64", "c120"]
    assert all(q["format"] == "text" for _, q in api.calls)

    walked = list(client.sec.filings.iterate_document("0001045810-26-000088", 2))
    assert [p.offset for p in walked] == [0, 64, 120]

    async def run() -> tuple[str, list[int], Any]:
        joined = await client.sec.filings.adocument_text("0001045810-26-000088", 2)
        offsets = [
            p.offset async for p in client.sec.filings.aiterate_document("0001045810-26-000088", 2)
        ]
        one = await client.sec.filings.adocument("0001045810-26-000088", 2, cursor="c64")
        return joined, offsets, one

    joined, offsets, one = asyncio.run(run())
    assert joined == RELEASE_START and offsets == [0, 64, 120]
    assert one.data.offset == 64 and one.next_cursor == "c120"


def test_document_text_stops_on_a_repeated_cursor() -> None:
    client, _ = mock_client(lambda p, q: _text_body(0, RELEASE_START[:64], 25330))

    with pytest.raises(OxArchiveError) as e:
        client.sec.filings.document_text("0001045810-26-000088", 2)

    assert e.value.error_code == "internal_error"


def test_a_document_without_text_is_not_found_naming_secs_copy() -> None:
    message = (
        "Document 8 of filing 0001045810-26-000088 has no text held (attachment: an image, PDF, "
        f"spreadsheet or archive). SEC's copy: {FOLDER}/nvdalogoa19.jpg"
    )
    client, _ = mock_client(lambda p, q: _error(404, "not_found", message))

    with pytest.raises(OxArchiveError) as e:
        client.sec.filings.document_text("0001045810-26-000088", 8)

    assert e.value.error_code == "not_found" and "nvdalogoa19.jpg" in e.value.message


def test_async_documents() -> None:
    client, _ = mock_client(lambda p, q: envelope(DOCUMENTS))

    docs = asyncio.run(client.sec.filings.adocuments("0001045810-26-000088"))

    assert len(docs.data) == 15
