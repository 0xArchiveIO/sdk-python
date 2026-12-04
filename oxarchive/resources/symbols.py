"""Public symbol universe API resource."""

from __future__ import annotations

from typing import Any, Iterable, List, Optional, Union

from ..http import HttpClient
from ..types import SymbolEntry, _body


def _entries(payload: dict[str, Any]) -> list[SymbolEntry]:
    body = _body(payload)
    rows = body if isinstance(body, list) else body.get("symbols") or []
    return [SymbolEntry.model_validate(item) for item in rows]


def _params(exchange: Optional[Union[str, Iterable[str]]]) -> Optional[dict[str, Any]]:
    """The query for ``/symbols``: ``exchange`` with the venues joined by commas.

    Names are sent as given (the API matches them case-insensitively and
    answers an unknown one with HTTP 400). Blank names are skipped. With no
    venue left the request carries no query at all, exactly as before the
    filter existed.
    """
    if exchange is None:
        return None
    venues = [exchange] if isinstance(exchange, str) else list(exchange)
    names: list[str] = []
    for venue in venues:
        if not isinstance(venue, str):
            raise TypeError("exchange must be a venue name or an iterable of venue names")
        if venue.strip():
            names.append(venue.strip())
    return {"exchange": ",".join(names)} if names else None


class SymbolsResource:
    """
    The public symbol universe across every venue family.

    One entry per market with its venue family (``exchange``), the data types
    served for it, coverage dates overall and per data type, and, for HIP-4,
    the slug, outcome pair and display title. Use it to discover symbols
    before choosing a venue-specific route. The route needs no API key.
    Without a filter it returns every venue in one response; pass
    ``exchange`` to fetch only the venues you need.

    Example:
        >>> symbols = client.symbols.list()
        >>> perps = client.symbols.list(exchange="hyperliquid")
        >>> hip3_and_spot = client.symbols.list(exchange=["hip3", "spot"])
    """

    def __init__(self, http: HttpClient, base_path: str = "/v1") -> None:
        self._http = http
        self._base_path = base_path

    def list(
        self, *, exchange: Optional[Union[str, Iterable[str]]] = None
    ) -> list[SymbolEntry]:
        """List public symbols, across all venue families or only some.

        Args:
            exchange: Venue family or families to keep: ``"hyperliquid"``
                (Hyperliquid core perps), ``"hip3"``, ``"hip4"``, ``"spot"``,
                ``"lighter"`` or ``"rh-lighter"`` (Lighter on Robinhood
                Chain); see :data:`~oxarchive.Venue`. Pass one name or an
                iterable of names; several are sent as one comma-separated
                ``exchange`` parameter. Matching is case-insensitive.
                ``None`` (the default) lists every venue. An unknown name
                raises :class:`~oxarchive.OxArchiveError` with
                ``error_code == "invalid_parameter"``, ``param ==
                "exchange"`` and the accepted names in ``valid_values``.

        Example:
            >>> perps = client.symbols.list(exchange="hyperliquid")
            >>> hip3_and_spot = client.symbols.list(exchange=["hip3", "spot"])
        """
        return _entries(
            self._http.get(
                f"{self._base_path}/symbols",
                params=_params(exchange),
            )
        )

    async def alist(
        self, *, exchange: Optional[Union[str, Iterable[str]]] = None
    ) -> List[SymbolEntry]:
        """Async version of :meth:`list`."""
        return _entries(
            await self._http.aget(
                f"{self._base_path}/symbols",
                params=_params(exchange),
            )
        )
