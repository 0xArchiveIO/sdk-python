"""SEC EDGAR filings and XBRL financial facts. Build and above.

``client.sec`` lists SEC EDGAR filings from 1980, each with its acceptance
time to the second, reads a company's reported XBRL values as they were known
at any past time, and finds companies by CIK, ticker or name.
``client.hyperliquid.hip3.filings`` lists the filings of companies with a
HIP-3 market, each with what the perp did after it. Source: SEC EDGAR.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, AsyncIterator, Iterator, List, Optional, Union, cast

from .._time import to_unix_ms
from ..http import HttpClient
from ..types import (
    CursorResponse,
    Hip3Filing,
    SecCompany,
    SecDocument,
    SecDocumentFormat,
    SecDocumentText,
    SecFact,
    SecFiling,
    Timestamp,
    _record,
)
from ._paging import Params, _repeated, afollow, fixed_end, follow, page_of

SEC_PATH = "/v1/sec"
"""Where the SEC routes live."""

SEC_FILINGS_DEFAULT_LIMIT = 50
"""Filings per page when ``limit`` is omitted."""

SEC_FILINGS_MAX_LIMIT = 200
"""Largest page the filings lists accept (``limit`` 1 to 200)."""

SEC_COMPANIES_DEFAULT_LIMIT = 20
"""Companies returned when ``limit`` is omitted."""

SEC_COMPANIES_MAX_LIMIT = 100
"""Most companies one call returns (``limit`` 1 to 100)."""

SEC_FACTS_MAX_REPORTS = 20_000
"""Most reports one facts call reads. More is refused with
``invalid_parameter``: pass ``unit``, or narrow ``start`` and ``end``."""

SEC_DOCUMENT_TEXT_MIN_LIMIT = 1_000
"""Fewest characters of a document's text one call returns (``limit``)."""

SEC_DOCUMENT_TEXT_MAX_LIMIT = 1_000_000
"""Most characters of a document's text one call returns, and the default."""

SEC_DOCUMENT_FORMATS = frozenset({"text", "original"})
"""Values ``format`` accepts (see :data:`~oxarchive.SecDocumentFormat`)."""

_ACCESSION = re.compile(r"^\d{10}-\d{2}-\d{6}$")

ListArg = Union[str, Sequence[str], None]
"""One value, several (sent comma-separated), or ``None``."""

Cik = Union[int, str]
"""A CIK as a number or a string of up to 10 digits (leading zeros allowed)."""


def _csv(name: str, value: ListArg) -> Optional[str]:
    """``value`` as the API takes it: values joined by commas, blanks skipped."""
    if value is None:
        return None
    items = [value] if isinstance(value, str) else list(value)
    if not all(isinstance(v, str) for v in items):
        raise ValueError(f"{name} must be a string or a list of strings")
    parts = [p.strip() for v in items for p in v.split(",") if p.strip()]
    return ",".join(parts) if parts else None


def _limit(limit: Optional[int], largest: int) -> Optional[int]:
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= largest
    ):
        raise ValueError(f"limit must be between 1 and {largest}")
    return limit


def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError("cik must be a number or a string of digits")
    text = str(value).strip()
    return text or None


def _seq(seq: int) -> int:
    if isinstance(seq, bool) or not isinstance(seq, int) or not 1 <= seq <= 999_999:
        raise ValueError(
            "seq must be a document's sequence number (1, 2, ...) "
            "from client.sec.filings.documents()"
        )
    return seq


def _text_params(format: SecDocumentFormat, limit: Optional[int], cursor: Optional[str]) -> Params:
    if format not in SEC_DOCUMENT_FORMATS:
        raise ValueError("format must be one of original, text")
    if limit is not None and (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not SEC_DOCUMENT_TEXT_MIN_LIMIT <= limit <= SEC_DOCUMENT_TEXT_MAX_LIMIT
    ):
        raise ValueError(
            f"limit must be between {SEC_DOCUMENT_TEXT_MIN_LIMIT} and {SEC_DOCUMENT_TEXT_MAX_LIMIT}"
        )
    return {"format": format, "limit": limit, "cursor": cursor}


def _text_page(envelope: dict[str, Any]) -> CursorResponse[SecDocumentText]:
    page = CursorResponse.from_envelope(envelope, SecDocumentText.model_validate(envelope["data"]))
    return cast("CursorResponse[SecDocumentText]", page)


def _company(cik: Optional[Cik], ticker: Optional[str], market: Optional[str]) -> Params:
    """The company filter: at most one of ``cik``, ``ticker`` and ``market``."""
    given = {
        "cik": _text(cik),
        "ticker": ticker.strip() if isinstance(ticker, str) and ticker.strip() else None,
        "market": market.strip() if isinstance(market, str) and market.strip() else None,
    }
    named = [k for k, v in given.items() if v is not None]
    if len(named) > 1:
        raise ValueError(f"pass one of cik, ticker and market, not {' and '.join(named)}")
    return given


def _accession(accession: str) -> str:
    text = accession.strip() if isinstance(accession, str) else ""
    if not _ACCESSION.match(text):
        raise ValueError(
            "accession must be an accession number such as 0001045810-26-000088 "
            "(from client.sec.filings.list())"
        )
    return text


def _filings_params(
    company: Params,
    form: ListArg,
    items: ListArg,
    start: Optional[Timestamp],
    end: Optional[Timestamp],
    cursor: Optional[str],
    limit: Optional[int],
) -> Params:
    return {
        **company,
        "form": _csv("form", form),
        "items": _csv("items", items),
        "start": to_unix_ms(start, "start"),
        "end": to_unix_ms(end, "end"),
        "cursor": cursor,
        "limit": _limit(limit, SEC_FILINGS_MAX_LIMIT),
    }


class SecFilingsResource:
    """SEC EDGAR filings from 1980, each with its acceptance time to the
    second, as ``client.sec.filings``.

    One record per filing with its filers, its form, its Form 8-K items, its
    acceptance time to the second (UTC) and ``observed_at``, newest first by
    acceptance time. Filings from 1980-01-02 05:00 UTC, the first acceptance
    time in SEC's archive; most filings accepted before 2002-04-29 carry
    SEC's placeholder acceptance time, midnight Eastern.

    Example:
        >>> page = client.sec.filings.list(ticker="NVDA", form="8-K", items="2.02")
        >>> for filing in page.data:
        ...     print(filing.accepted_at, filing.form, [i.code for i in filing.items])
        >>> filing = client.sec.filings.get("0001045810-26-000088")
        >>> docs = client.sec.filings.documents("0001045810-26-000088")
        >>> release = client.sec.filings.document_text("0001045810-26-000088", 2)
    """

    def __init__(self, http: HttpClient, base_path: str = SEC_PATH) -> None:
        self._http = http
        self._base_path = base_path
        self._list_path = f"{base_path}/filings"

    def _documents_path(self, accession: str) -> str:
        return f"{self._base_path}/filings/{_accession(accession)}/documents"

    def _document_path(self, accession: str, seq: int) -> str:
        return f"{self._documents_path(accession)}/{_seq(seq)}"

    def _fetch(self, params: Params) -> CursorResponse[List[Any]]:
        return page_of(self._http.get(self._list_path, params=params), SecFiling)

    async def _afetch(self, params: Params) -> CursorResponse[List[Any]]:
        return page_of(await self._http.aget(self._list_path, params=params), SecFiling)

    def list(
        self,
        *,
        cik: Optional[Cik] = None,
        ticker: Optional[str] = None,
        market: Optional[str] = None,
        form: ListArg = None,
        items: ListArg = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        cursor: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> CursorResponse[List[SecFiling]]:
        """Get one page of filings, newest first by acceptance time.

        While ``has_more`` is ``True``, pass ``next_cursor`` back as
        ``cursor`` with the same arguments, ``start`` and ``end`` included.
        A page can hold fewer filings than ``limit``, or none, while
        ``has_more`` is ``True``: page until it is ``False``, never stop on a
        short or empty page. :meth:`iterate` follows every page for you.

        Args:
            cik: Only this company's filings (its CIK). One of ``cik``,
                ``ticker`` and ``market``.
            ticker: A stock ticker as SEC lists it (``"NVDA"``), resolved to
                the company's CIK. An unknown ticker raises ``not_found``.
            market: A Hyperliquid market (``"xyz:NVDA"``, case-sensitive),
                resolved to its company through 0xArchive's curated company
                map. A market that is not a company (``"xyz:CL"`` is crude
                oil) raises ``not_found``.
            form: Form types as SEC writes them, one or several
                (``"8-K"``, ``["10-Q", "10-K"]``), up to 20.
            items: Form 8-K item codes, one or several (``"2.02"`` for
                results), up to 20: filings carrying any of them.
            start: Earliest acceptance time. Default 30 days before
                ``end``; with a company and no ``start``, newest first, paged
                back to 1980-01-02 through ``next_cursor`` (one window of up
                to 1,460 days per page). An explicit ``start`` more than 1,460
                days before ``end`` raises ``historical_range_exceeded``. A
                time without a time zone is UTC.
            end: Latest acceptance time (default: now). With a company and
                no ``start``, the pages go back from ``end``.
            cursor: The previous page's ``next_cursor``, passed back
                unchanged with the same arguments.
            limit: Filings per page, 1 to 200 (default 50).

        Raises:
            PlanRequiredError: The key's plan does not include SEC filings.
        """
        company = _company(cik, ticker, market)
        return self._fetch(_filings_params(company, form, items, start, end, cursor, limit))

    async def alist(
        self,
        *,
        cik: Optional[Cik] = None,
        ticker: Optional[str] = None,
        market: Optional[str] = None,
        form: ListArg = None,
        items: ListArg = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        cursor: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> CursorResponse[List[SecFiling]]:
        """Async version of :meth:`list`."""
        company = _company(cik, ticker, market)
        return await self._afetch(_filings_params(company, form, items, start, end, cursor, limit))

    def iterate(
        self,
        *,
        cik: Optional[Cik] = None,
        ticker: Optional[str] = None,
        market: Optional[str] = None,
        form: ListArg = None,
        items: ListArg = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        limit: Optional[int] = None,
    ) -> Iterator[SecFiling]:
        """Yield the filings in the window, newest first, following
        ``next_cursor``.

        When ``end`` is omitted it is fixed to the current time before the
        first request, and the same window is sent on every page. With a
        company and no ``start``, it walks back through the company's whole
        history. It stops only when ``has_more`` is ``False`` (no
        ``next_cursor``), never on a short or empty page.
        """
        company = _company(cik, ticker, market)
        params = _filings_params(company, form, items, start, fixed_end(end), None, limit)
        return follow(self._fetch, params)

    def aiterate(
        self,
        *,
        cik: Optional[Cik] = None,
        ticker: Optional[str] = None,
        market: Optional[str] = None,
        form: ListArg = None,
        items: ListArg = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        limit: Optional[int] = None,
    ) -> AsyncIterator[SecFiling]:
        """Async version of :meth:`iterate`."""
        company = _company(cik, ticker, market)
        params = _filings_params(company, form, items, start, fixed_end(end), None, limit)
        return afollow(self._afetch, params)

    def get(self, accession: str) -> SecFiling:
        """Get one filing by accession number, with every filer.

        A filing that is not held raises :class:`~oxarchive.OxArchiveError`
        with ``error_code`` ``"not_found"``.

        Args:
            accession: The accession number, for example
                ``"0001045810-26-000088"``.
        """
        data = self._http.get(f"{self._base_path}/filings/{_accession(accession)}")
        return _record(SecFiling, data)

    async def aget(self, accession: str) -> SecFiling:
        """Async version of :meth:`get`."""
        data = await self._http.aget(f"{self._base_path}/filings/{_accession(accession)}")
        return _record(SecFiling, data)

    # -----------------------------------------------------------------
    # Documents: the filing's own text
    # -----------------------------------------------------------------

    def documents(self, accession: str) -> CursorResponse[List[SecDocument]]:
        """List every document of a filing by sequence: the filing itself,
        its exhibits and its attachments.

        Each says whether its text is held (``text_available``), its length
        in characters, and SEC's own copy (``url``). Text is held for HTML,
        XML and plain-text documents; attachments (images, PDFs,
        spreadsheets, archives), raw XBRL and asset-level data are listed
        with ``text_omitted`` saying why. New filings are usually readable
        within a minute of acceptance. Filing text is being loaded from SEC's
        daily feed archive (1995-09-15 onward); coverage grows daily until
        complete. The current first date is ``available_from`` on the
        ``sec_documents`` row of ``client.capabilities()``. The archive has no
        files for 1996-04-01 to 1996-09-30.

        The response is never paged (``next_cursor`` is ``None``). A known
        filing whose text is not held is an empty ``data`` with
        ``meta.notice`` saying why (and ``meta.coverage_from`` for a filing
        accepted before the current first date). A filing that is not held
        raises :class:`~oxarchive.OxArchiveError` with ``error_code``
        ``"not_found"``.

        Args:
            accession: The accession number, for example
                ``"0001045810-26-000088"``.

        Raises:
            PlanRequiredError: The key's plan does not include SEC documents.
        """
        return page_of(self._http.get(self._documents_path(accession)), SecDocument)

    async def adocuments(self, accession: str) -> CursorResponse[List[SecDocument]]:
        """Async version of :meth:`documents`."""
        return page_of(await self._http.aget(self._documents_path(accession)), SecDocument)

    def document(
        self,
        accession: str,
        seq: int,
        *,
        format: SecDocumentFormat = "text",
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
    ) -> CursorResponse[SecDocumentText]:
        """Get one page of a document's text.

        ``format="text"`` (the default) is the text with the markup taken
        out: HTML as lines with table cells separated by tabs, XML (ownership
        forms, 13F tables, fund reports) as ``path: value`` lines, plain-text
        filings as filed. ``format="original"`` is the document as filed: its
        HTML, XML or plain text. While ``has_more`` is ``True``, pass
        ``next_cursor`` back as ``cursor`` with the same ``format``;
        :meth:`document_text` joins every page for you.

        A document whose text is not held (an attachment, raw XBRL,
        asset-level data, an empty document) raises
        :class:`~oxarchive.OxArchiveError` with ``error_code``
        ``"not_found"``, naming SEC's copy.

        Args:
            accession: The accession number.
            seq: The document's sequence number, from :meth:`documents`
                (1 is the filing itself).
            format: ``"text"`` (default) or ``"original"``.
            limit: Characters per call, 1,000 to 1,000,000 (default
                1,000,000).
            cursor: The previous page's ``next_cursor``, passed back
                unchanged.

        Raises:
            PlanRequiredError: The key's plan does not include SEC documents.
        """
        params = _text_params(format, limit, cursor)
        return _text_page(self._http.get(self._document_path(accession, seq), params=params))

    async def adocument(
        self,
        accession: str,
        seq: int,
        *,
        format: SecDocumentFormat = "text",
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
    ) -> CursorResponse[SecDocumentText]:
        """Async version of :meth:`document`."""
        params = _text_params(format, limit, cursor)
        data = await self._http.aget(self._document_path(accession, seq), params=params)
        return _text_page(data)

    def iterate_document(
        self,
        accession: str,
        seq: int,
        *,
        format: SecDocumentFormat = "text",
        limit: Optional[int] = None,
    ) -> Iterator[SecDocumentText]:
        """Yield every page of a document's text, following ``next_cursor``.

        Each page is a :class:`~oxarchive.SecDocumentText`; its ``text``
        starts at ``offset``. It stops only when a page has no cursor.
        """
        path = self._document_path(accession, seq)
        query = _text_params(format, limit, None)

        def pages() -> Iterator[SecDocumentText]:
            params = dict(query)
            while True:
                page = _text_page(self._http.get(path, params=params))
                yield page.data
                cursor = page.next_cursor
                if not cursor:
                    return
                if cursor == params.get("cursor"):
                    raise _repeated(cursor, page)
                params = {**params, "cursor": cursor}

        return pages()

    def aiterate_document(
        self,
        accession: str,
        seq: int,
        *,
        format: SecDocumentFormat = "text",
        limit: Optional[int] = None,
    ) -> AsyncIterator[SecDocumentText]:
        """Async version of :meth:`iterate_document`."""
        path = self._document_path(accession, seq)
        query = _text_params(format, limit, None)

        async def pages() -> AsyncIterator[SecDocumentText]:
            params = dict(query)
            while True:
                page = _text_page(await self._http.aget(path, params=params))
                yield page.data
                cursor = page.next_cursor
                if not cursor:
                    return
                if cursor == params.get("cursor"):
                    raise _repeated(cursor, page)
                params = {**params, "cursor": cursor}

        return pages()

    def document_text(
        self,
        accession: str,
        seq: int,
        *,
        format: SecDocumentFormat = "text",
        limit: Optional[int] = None,
    ) -> str:
        """Get a document's whole text: every page of :meth:`document`,
        joined.

        Each call costs 1 credit, and a call returns up to ``limit``
        characters (default and largest 1,000,000), so a longer document
        takes one call per million characters.

        Args:
            accession: The accession number.
            seq: The document's sequence number, from :meth:`documents`.
            format: ``"text"`` (default) or ``"original"``.
            limit: Characters per call, 1,000 to 1,000,000 (default
                1,000,000).
        """
        return "".join(
            p.text for p in self.iterate_document(accession, seq, format=format, limit=limit)
        )

    async def adocument_text(
        self,
        accession: str,
        seq: int,
        *,
        format: SecDocumentFormat = "text",
        limit: Optional[int] = None,
    ) -> str:
        """Async version of :meth:`document_text`."""
        parts = [
            p.text async for p in self.aiterate_document(accession, seq, format=format, limit=limit)
        ]
        return "".join(parts)


class SecFactsResource:
    """A company's reported XBRL values, as ``client.sec.facts``.

    One value per period (taxonomy, unit, period start and end) of one
    concept. With ``as_of``, only values from filings accepted by then, the
    latest per period: before a later filing restates or revises a value,
    the first-reported value; after, the new one, so a backtest sees what was
    known. Facts from
    2009-04-15, the first filing date in SEC's XBRL archive; the values
    reported cover earlier periods too.

    Example:
        >>> facts = client.sec.facts.history(
        ...     ticker="NVDA", concept="us-gaap:NetIncomeLoss", unit="USD",
        ...     start="2016-04-01", end="2016-05-31", as_of="2016-11-22T21:00:00Z",
        ... )
        >>> for fact in facts.data:
        ...     print(fact.period_end, fact.value, fact.first_value, fact.reports)
    """

    def __init__(self, http: HttpClient, base_path: str = SEC_PATH) -> None:
        self._http = http
        self._path = f"{base_path}/facts"

    @staticmethod
    def _params(
        cik: Optional[Cik],
        ticker: Optional[str],
        concept: str,
        unit: Optional[str],
        start: Optional[Timestamp],
        end: Optional[Timestamp],
        as_of: Optional[Timestamp],
    ) -> Params:
        company = _company(cik, ticker, None)
        if company["cik"] is None and company["ticker"] is None:
            raise ValueError("cik or ticker is required")
        if not isinstance(concept, str) or not concept.strip():
            raise ValueError(
                "concept is required: an XBRL concept such as Revenues or us-gaap:Revenues"
            )
        return {
            "cik": company["cik"],
            "ticker": company["ticker"],
            "concept": concept.strip(),
            "unit": unit.strip() if isinstance(unit, str) and unit.strip() else None,
            "start": to_unix_ms(start, "start"),
            "end": to_unix_ms(end, "end"),
            "as_of": to_unix_ms(as_of, "as_of"),
        }

    def history(
        self,
        *,
        concept: str,
        cik: Optional[Cik] = None,
        ticker: Optional[str] = None,
        unit: Optional[str] = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        as_of: Optional[Timestamp] = None,
    ) -> CursorResponse[List[SecFact]]:
        """Get one value per period of a company's XBRL concept, ordered by
        period end.

        The response is never paged (``next_cursor`` is ``None``);
        ``meta.as_of`` echoes ``as_of`` when it is given. A call that would
        read more than 20,000 reports is refused with ``invalid_parameter``:
        pass ``unit``, or narrow ``start`` and ``end``.

        Args:
            concept: The XBRL concept (``"Revenues"``, ``"NetIncomeLoss"``),
                optionally with its taxonomy (``"us-gaap:Revenues"``).
                Required.
            cik: The company's CIK. One of ``cik`` and ``ticker`` is required.
            ticker: A stock ticker as SEC lists it, resolved to the CIK.
            unit: Only this unit (``"USD"``, ``"USD/shares"``, ``"shares"``).
            start: Earliest period end (the UTC date counts; default: all).
            end: Latest period end (the UTC date counts; default: all).
            as_of: What was known at this time: only filings accepted by
                then. A time after now is read as now.

        Raises:
            PlanRequiredError: The key's plan does not include SEC facts.
        """
        params = self._params(cik, ticker, concept, unit, start, end, as_of)
        return page_of(self._http.get(self._path, params=params), SecFact)

    async def ahistory(
        self,
        *,
        concept: str,
        cik: Optional[Cik] = None,
        ticker: Optional[str] = None,
        unit: Optional[str] = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        as_of: Optional[Timestamp] = None,
    ) -> CursorResponse[List[SecFact]]:
        """Async version of :meth:`history`."""
        params = self._params(cik, ticker, concept, unit, start, end, as_of)
        return page_of(await self._http.aget(self._path, params=params), SecFact)


class SecCompaniesResource:
    """SEC filers by CIK, ticker or name, as ``client.sec.companies``.

    Each company comes with its tickers, exchanges, SIC code, former names
    and its Hyperliquid markets from 0xArchive's curated company map.

    Example:
        >>> for company in client.sec.companies.list(q="nvidia"):
        ...     print(company.cik, company.name, [m.symbol for m in company.markets])
        >>> mapped = client.sec.companies.list(limit=100)  # companies with a market
    """

    def __init__(self, http: HttpClient, base_path: str = SEC_PATH) -> None:
        self._http = http
        self._path = f"{base_path}/companies"

    @staticmethod
    def _params(q: Optional[str], limit: Optional[int]) -> Params:
        return {
            "q": q.strip() if isinstance(q, str) and q.strip() else None,
            "limit": _limit(limit, SEC_COMPANIES_MAX_LIMIT),
        }

    def list(self, *, q: Optional[str] = None, limit: Optional[int] = None) -> List[SecCompany]:
        """Find companies.

        Args:
            q: A CIK, a ticker or part of a company name (at most 100
                characters). Without it, the companies that have a
                Hyperliquid market.
            limit: Companies to return, 1 to 100 (default 20).
        """
        data = self._http.get(self._path, params=self._params(q, limit))
        return [SecCompany.model_validate(item) for item in data.get("data") or []]

    async def alist(
        self, *, q: Optional[str] = None, limit: Optional[int] = None
    ) -> List[SecCompany]:
        """Async version of :meth:`list`."""
        data = await self._http.aget(self._path, params=self._params(q, limit))
        return [SecCompany.model_validate(item) for item in data.get("data") or []]


class SecResource:
    """SEC EDGAR filings and XBRL financial facts, as ``client.sec``.

    - ``filings``: SEC EDGAR filings from 1980, each with its acceptance
      time to the second, newest first; one filing by accession number.
    - ``facts``: a company's reported XBRL values, one per period, as known
      at any past time (``as_of``).
    - ``companies``: companies by CIK, ticker or name, with their Hyperliquid
      markets.

    For the filings of companies with a HIP-3 market and what each perp did
    after them, see ``client.hyperliquid.hip3.filings``.

    Included with the Build, Pro, Scale and Enterprise plans; a Free key
    raises :class:`~oxarchive.PlanRequiredError`. Each call costs 1 credit.
    Source: SEC EDGAR. 0xArchive is not affiliated with or endorsed by the
    SEC. For information only; not investment advice.
    """

    def __init__(self, http: HttpClient, base_path: str = SEC_PATH) -> None:
        self.filings = SecFilingsResource(http, base_path)
        """SEC EDGAR filings, one filing by accession number, and each
        filing's documents and their text."""

        self.facts = SecFactsResource(http, base_path)
        """A company's reported XBRL values, as known at any past time."""

        self.companies = SecCompaniesResource(http, base_path)
        """Companies by CIK, ticker or name, with their Hyperliquid markets."""


class Hip3FilingsResource:
    """SEC filings of companies with a HIP-3 market, as
    ``client.hyperliquid.hip3.filings``.

    Each filing comes with its companies' HIP-3 markets and each market's
    reaction: the perp's order book mid at acceptance and at +5 minutes,
    +1 hour, +24 hours and the next 09:30 ET open, with the move from
    acceptance. A price is ``None``, never 0, where the book had no mid
    within 15 minutes before the point or the point has not passed yet;
    ``reaction`` is ``None`` until it has been measured. From the first
    HIP-3 order book, 2026-02-16 16:57 UTC; earlier filings of these
    companies are on ``client.sec.filings``. Companies map to markets through
    0xArchive's curated company map, by CIK.

    Included with the Build, Pro, Scale and Enterprise plans; each call costs
    1 credit. Source: SEC EDGAR. Reactions are recorded order book data, for
    information only and not investment advice.

    Example:
        >>> page = client.hyperliquid.hip3.filings.list(symbol="xyz:NVDA", items="2.02")
        >>> for filing in page.data:
        ...     for market in filing.markets:
        ...         r = market.reaction
        ...         if r is not None:
        ...             print(filing.accepted_at, market.symbol, r.after_5m.move_pct, r.status)
    """

    def __init__(self, http: HttpClient, base_path: str = "/v1/hyperliquid/hip3") -> None:
        self._http = http
        self._path = f"{base_path}/filings"

    @staticmethod
    def _params(
        symbol: Optional[str],
        form: ListArg,
        items: ListArg,
        start: Optional[Timestamp],
        end: Optional[Timestamp],
        cursor: Optional[str],
        limit: Optional[int],
    ) -> Params:
        return {
            "symbol": symbol.strip() if isinstance(symbol, str) and symbol.strip() else None,
            "form": _csv("form", form),
            "items": _csv("items", items),
            "start": to_unix_ms(start, "start"),
            "end": to_unix_ms(end, "end"),
            "cursor": cursor,
            "limit": _limit(limit, SEC_FILINGS_MAX_LIMIT),
        }

    def _fetch(self, params: Params) -> CursorResponse[List[Any]]:
        return page_of(self._http.get(self._path, params=params), Hip3Filing)

    async def _afetch(self, params: Params) -> CursorResponse[List[Any]]:
        return page_of(await self._http.aget(self._path, params=params), Hip3Filing)

    def list(
        self,
        *,
        symbol: Optional[str] = None,
        form: ListArg = None,
        items: ListArg = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        cursor: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> CursorResponse[List[Hip3Filing]]:
        """Get one page of filings, newest first by acceptance time.

        While ``has_more`` is ``True``, pass ``next_cursor`` back as
        ``cursor`` with the same arguments. A page can hold fewer filings
        than ``limit``, or none, while ``has_more`` is ``True``: page until it
        is ``False``. A window that starts before the first HIP-3 order book
        sets ``meta.coverage_from`` and ``meta.notice``. :meth:`iterate`
        follows every page for you.

        Args:
            symbol: A HIP-3 market (``"xyz:NVDA"``, case-sensitive): only its
                company's filings and only this market's reaction. A market
                that is not a company raises ``not_found``.
            form: Form types as SEC writes them, one or several, up to 20.
            items: Form 8-K item codes, one or several (``"2.02"`` for
                results), up to 20.
            start: Earliest acceptance time. Default 30 days before
                ``end``; with ``symbol`` and no ``start``, from the first HIP-3
                order book (2026-02-16 16:57 UTC), paged the same way (stop
                when ``has_more`` is ``False``). A time without a time zone is
                UTC.
            end: Latest acceptance time (default: now).
            cursor: The previous page's ``next_cursor``, passed back
                unchanged with the same arguments.
            limit: Filings per page, 1 to 200 (default 50).

        Raises:
            PlanRequiredError: The key's plan does not include SEC filings.
        """
        return self._fetch(self._params(symbol, form, items, start, end, cursor, limit))

    async def alist(
        self,
        *,
        symbol: Optional[str] = None,
        form: ListArg = None,
        items: ListArg = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        cursor: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> CursorResponse[List[Hip3Filing]]:
        """Async version of :meth:`list`."""
        return await self._afetch(self._params(symbol, form, items, start, end, cursor, limit))

    def iterate(
        self,
        *,
        symbol: Optional[str] = None,
        form: ListArg = None,
        items: ListArg = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        limit: Optional[int] = None,
    ) -> Iterator[Hip3Filing]:
        """Yield the filings in the window, newest first, following
        ``next_cursor``.

        When ``end`` is omitted it is fixed to the current time before the
        first request, and the same window is sent on every page. It stops
        only when ``has_more`` is ``False`` (no ``next_cursor``), never on a
        short or empty page.
        """
        return follow(
            self._fetch, self._params(symbol, form, items, start, fixed_end(end), None, limit)
        )

    def aiterate(
        self,
        *,
        symbol: Optional[str] = None,
        form: ListArg = None,
        items: ListArg = None,
        start: Optional[Timestamp] = None,
        end: Optional[Timestamp] = None,
        limit: Optional[int] = None,
    ) -> AsyncIterator[Hip3Filing]:
        """Async version of :meth:`iterate`."""
        return afollow(
            self._afetch, self._params(symbol, form, items, start, fixed_end(end), None, limit)
        )


__all__ = [
    "SecResource",
    "SecFilingsResource",
    "SecFactsResource",
    "SecCompaniesResource",
    "Hip3FilingsResource",
    "SEC_FILINGS_DEFAULT_LIMIT",
    "SEC_FILINGS_MAX_LIMIT",
    "SEC_COMPANIES_DEFAULT_LIMIT",
    "SEC_COMPANIES_MAX_LIMIT",
    "SEC_FACTS_MAX_REPORTS",
    "SEC_DOCUMENT_TEXT_MIN_LIMIT",
    "SEC_DOCUMENT_TEXT_MAX_LIMIT",
    "SEC_DOCUMENT_FORMATS",
]
