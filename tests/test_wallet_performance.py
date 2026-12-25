"""Wallet routes through the public client and recorded API responses."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from _mock_api import mock_client

from oxarchive import OxArchiveError
from oxarchive.resources import WalletsResource

FIXTURES = json.loads((Path(__file__).parent / "fixtures/wallet_performance.json").read_text())
WALLET = "0xAbCd"


@pytest.mark.parametrize(
    ("venue", "method", "suffix", "fixture"),
    [
        ("hyperliquid", "pnl", "pnl", "pnl"),
        ("hyperliquid", "performance", "performance", "perf"),
        ("hyperliquid", "fills", "fills", "fills"),
        ("hyperliquid", "transfers", "transfers", "tr_H"),
        ("hyperliquid", "transfers_summary", "transfers/summary", "trsum_W"),
        ("hip3", "pnl", "pnl", "h3_pnl"),
        ("hip3", "performance", "performance", "h3_perf"),
        ("hip3", "fills", "fills", "h3_fills_dex"),
        ("lighter", "pnl", "pnl", "li_ex_pnl"),
        ("lighter", "performance", "performance", "lighter_perf"),
        ("rh-lighter", "pnl", "pnl", "rh-lighter_pnl"),
        ("rh-lighter", "performance", "performance", "rh-lighter_perf"),
    ],
)
@pytest.mark.asyncio
async def test_wallet_route(venue: str, method: str, suffix: str, fixture: str) -> None:
    body = FIXTURES[fixture]
    client, api = mock_client(lambda *_: body)
    if venue == "hip3":
        resource: Any = client.hyperliquid.hip3.wallets
        root, key, extra = "hyperliquid/hip3/wallets", WALLET, {"dex": "xyz", "symbol": "xyz:TSLA"}
    elif venue == "hyperliquid":
        resource = client.hyperliquid.wallets
        root, key, extra = "hyperliquid/wallets", WALLET, {}
    else:
        resource = getattr(client, venue.replace("-", "_")).accounts
        root, key, extra = f"{venue}/accounts", "7", {}
    if method == "pnl":
        extra["interval"] = "4h"
    if method == "transfers":
        extra["type"] = "send"
    start = "2026-12-20T00:00:00Z"
    for page in (
        getattr(resource, method)(key, start=start, **extra),
        await getattr(resource, "a" + method)(key, start=start, **extra),
    ):
        data = page.data
        original = body["data"]
        if not isinstance(original, list):
            data, original = [data], [original]
        assert len(data) == len(original)
        for row, raw in zip(data, original):
            decoded = row.model_dump(mode="json")
            for field, value in raw.items():
                # Timestamps are native datetimes in this SDK, which can canonicalize .000Z.
                if isinstance(value, str) and "T" in value and value.endswith("Z"):
                    assert getattr(row, field) == datetime.fromisoformat(value[:-1] + "+00:00")
                else:
                    assert decoded[field] == value
        assert page.meta.source == body["meta"]["source"]
        assert page.next_cursor == body["meta"].get("next_cursor")
    assert api.calls == [(f"/v1/{root}/{key}/{suffix}", {"start": "1797724800000", **extra})] * 2
    await client.aclose()
    client.close()


@pytest.mark.parametrize(
    ("route", "fixture", "filters"),
    [
        ("fills", "fills", {"symbol": "BTC"}),
        ("fills", "h3_fills_dex", {"dex": "xyz"}),
        ("transfers", "tr_H", {"type": "send"}),
    ],
)
@pytest.mark.asyncio
async def test_iterators_replay_opaque_cursor(
    route: str, fixture: str, filters: dict[str, Any]
) -> None:
    first = FIXTURES[fixture]
    terminal = {"success": True, "data": [], "meta": {"count": 0, "has_more": False}}
    client, api = mock_client(lambda _, q: terminal if "cursor" in q else first)
    hl = client.hyperliquid
    resource = hl.hip3.wallets if "dex" in filters else hl.wallets
    options = {"start": 1797724800000, "limit": 2, **filters}
    rows = list(getattr(resource, "iterate_" + route)("0x/a", **options))
    async_rows = [r async for r in getattr(resource, "aiterate_" + route)("0x/a", **options)]
    assert len(rows) == len(first["data"])
    assert rows == async_rows
    assert all("0x%2Fa" in raw for raw in api.raw_paths)
    first_query = {k: str(v) for k, v in options.items()}
    assert [q for _, q in api.calls] == [
        first_query,
        {**first_query, "cursor": first["meta"]["next_cursor"]},
    ] * 2
    await client.aclose()
    client.close()


def test_window_refusal_uses_existing_error() -> None:
    client, api = mock_client(lambda *_: httpx.Response(400, json=FIXTURES["1h_84"]))
    with pytest.raises(OxArchiveError, match="more than 2000 buckets"):
        client.hyperliquid.wallets.pnl(WALLET, interval="1h", start=0, end=7257600000)
    assert len(api.calls) == 1
    client.close()


def test_unsupported_wallet_routes_are_not_exposed() -> None:
    client, _ = mock_client(lambda *_: {})
    assert isinstance(client.hyperliquid.wallets, WalletsResource)
    assert isinstance(client.hyperliquid.hip3.wallets, WalletsResource)
    assert callable(client.hyperliquid.wallets.classify)
    assert callable(client.hyperliquid.hip3.wallets.classify)
    assert callable(client.lighter.accounts.by_l1)
    for name, resource in (
        ("transfers", client.hyperliquid.hip3.wallets),
        ("transfers_summary", client.hyperliquid.hip3.wallets),
        ("iterate_transfers", client.hyperliquid.hip3.wallets),
        ("fills", client.lighter.accounts),
        ("fills", client.rh_lighter.accounts),
        ("by_l1", client.rh_lighter.accounts),
    ):
        assert not hasattr(resource, name)
    for resource in (
        client.hyperliquid.wallets,
        client.hyperliquid.hip3.wallets,
        client.lighter.accounts,
        client.rh_lighter.accounts,
    ):
        assert not hasattr(resource, "rankings")
        assert not hasattr(resource, "groups")
    client.close()
