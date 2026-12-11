"""Offline checks: python -m pytest examples/test_check_symbol.py from the root."""

from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import cast

import check_symbol as example
import pytest
from check_symbol import CheckError, check_symbol

from oxarchive import Client, OxArchiveError
from oxarchive.types import Instrument, LighterInstrument

START = datetime(2026, 12, 1, tzinfo=timezone.utc)
END = START + timedelta(days=1)
MS = timedelta(milliseconds=1)


def fake_client(trades=(), *, watermark=None, venue="hyperliquid", catalog=None):
    calls = []

    def list_instruments():
        calls.append(("instruments",))
        if catalog is not None:
            return catalog
        if venue == "lighter":
            return [
                LighterInstrument.model_construct(
                    symbol="BTC", status="inactive", market_id=1
                )
            ]
        return [Instrument(name="kPEPE", szDecimals=1, maxLeverage=10)]

    def history(symbol, **params):
        calls.append(("trades", symbol, params))
        meta = SimpleNamespace(finalized_through=watermark)
        return SimpleNamespace(data=list(trades), meta=meta, has_more=False)

    resources = SimpleNamespace(
        instruments=SimpleNamespace(list=list_instruments),
        trades=SimpleNamespace(history=history),
    )
    return cast(Client, SimpleNamespace(**{venue: resources})), calls


def trade(timestamp, coin="kPEPE"):
    return SimpleNamespace(
        coin=coin,
        timestamp=timestamp,
        price="1.25",
        size="2",
        trade_id=42,
        side="B",
        crossed=True,
    )


@pytest.mark.parametrize(
    "venue,symbol,suggestions",
    [
        ("hyperliquid", "KPEPE", ["kPEPE"]),
        ("hyperliquid", "kpepe", ["kPEPE"]),
        ("hyperliquid", "BTC-PERP", []),
        ("lighter", "btc", ["BTC"]),
    ],
)
def test_catalog_miss_never_requests_trades(venue, symbol, suggestions):
    client, calls = fake_client(venue=venue)
    result = check_symbol(client, venue, symbol, START, END)
    assert result.status == "not_found"
    assert calls == [("instruments",)]
    assert result.suggestions == suggestions


def test_suggestions_prioritize_case_match_and_stop_at_three():
    catalog = [
        Instrument(name=name, szDecimals=1)
        for name in ("KPEPER", "PEPE", "KPEPE123", "kPEPE", "DOGE")
    ]
    client, calls = fake_client(catalog=catalog)
    result = check_symbol(client, "hyperliquid", "KPEPE", START, END)
    assert result.status == "not_found"
    assert calls == [("instruments",)]
    assert result.suggestions == ["kPEPE", "KPEPER", "PEPE"]


@pytest.mark.parametrize("symbol", ["KPEPE", "BTC-PERP"])
def test_cli_prints_suggestions_only_when_available(monkeypatch, capsys, symbol):
    catalog = [Instrument(name=name, szDecimals=1) for name in ("kPEPE", "PEOPLE")]
    client, calls = fake_client(catalog=catalog)
    monkeypatch.setenv("OXARCHIVE_API_KEY", "synthetic-offline")
    monkeypatch.setattr(example, "Client", lambda **_: nullcontext(client))
    assert example.main(["hyperliquid", symbol]) == 2
    stdout = capsys.readouterr().out
    assert f"{symbol} not found" in stdout
    prefix = "Listed symbols with a similar spelling:"
    if symbol == "KPEPE":
        assert f"{prefix} kPEPE" in stdout.splitlines()
    else:
        assert prefix not in stdout
    assert calls == [("instruments",)]


def test_listed_symbol_without_trades():
    client, calls = fake_client()
    result = check_symbol(client, "hyperliquid", "kPEPE", START, END)
    assert result.status == "no_trades"
    assert calls == [
        ("instruments",),
        ("trades", "kPEPE", {"start": START, "end": END - MS, "limit": 1}),
    ]


def test_verified_returns_catalog_and_first_trade():
    client, calls = fake_client([trade(START)])
    result = check_symbol(client, "hyperliquid", "kPEPE", START, END)
    assert result.status == "verified"
    assert result.instrument.name == "kPEPE"
    assert result.trade_timestamp == START
    assert result.trade_price == "1.25"
    assert len(calls) == 2


def test_two_matching_legs_can_prove_one_trade():
    left, right = trade(START), trade(START)
    right.side, right.crossed = "A", False
    client, _ = fake_client([left, right])
    result = check_symbol(client, "hyperliquid", "kPEPE", START, END)
    assert result.status == "verified"


@pytest.mark.parametrize(
    "change",
    [{"trade_id": 43}, {"side": "B"}, {"crossed": True}, {"price": "2"}],
)
def test_inconsistent_legs_cannot_prove_one_trade(change):
    left, right = trade(START), trade(START)
    right.side, right.crossed = "A", False
    vars(right).update(change)
    client, _ = fake_client([left, right])
    with pytest.raises(CheckError, match="inconsistent legs"):
        check_symbol(client, "hyperliquid", "kPEPE", START, END)


@pytest.mark.parametrize("timestamp", [START - MS, END])
def test_trade_outside_half_open_window_is_not_counted(timestamp):
    client, _ = fake_client([trade(timestamp)])
    result = check_symbol(client, "hyperliquid", "kPEPE", START, END)
    assert result.status == "no_trades"


def test_lighter_marks_empty_window_past_watermark_as_incomplete():
    watermark = START - MS
    client, _ = fake_client(watermark=watermark, venue="lighter")
    result = check_symbol(client, "lighter", "BTC", START, END)
    assert result.status == "no_trades"
    assert result.finalized_through == watermark


def test_lighter_can_verify_a_trade_in_the_finalized_portion():
    timestamp = START + MS
    watermark = START + timedelta(hours=12)
    client, _ = fake_client(
        [trade(timestamp, "BTC")], watermark=watermark, venue="lighter"
    )
    result = check_symbol(client, "lighter", "BTC", START, END)
    assert result.status == "verified"
    assert result.finalized_through == watermark
    assert result.trade_timestamp == timestamp


def test_missing_lighter_watermark_is_not_an_empty_window():
    client, _ = fake_client(venue="lighter")
    with pytest.raises(CheckError, match="finalization watermark"):
        check_symbol(client, "lighter", "BTC", START, END)


@pytest.mark.parametrize(
    "venue,symbol,watermark,listed_info,checked_window",
    [
        ("hyperliquid", "AI", None, "active: False", "recorded between"),
        ("lighter", "BTC", END, "market ID 1, status inactive", "recorded between"),
        (
            "lighter",
            "BTC",
            START + timedelta(hours=12),
            "market ID 1, status inactive",
            "recorded in the finalized portion",
        ),
        (
            "lighter",
            "BTC",
            START - MS,
            "market ID 1, status inactive",
            "none of the requested window is finalized",
        ),
    ],
)
def test_no_trades_cli_includes_catalog_status(
    monkeypatch, capsys, venue, symbol, watermark, listed_info, checked_window
):
    catalog = (
        [Instrument(name=symbol, szDecimals=1, isActive=False)]
        if venue == "hyperliquid"
        else None
    )
    client, _ = fake_client(catalog=catalog, watermark=watermark, venue=venue)
    monkeypatch.setenv("OXARCHIVE_API_KEY", "synthetic-offline")
    monkeypatch.setattr(example, "Client", lambda **_: nullcontext(client))
    args = [venue, symbol, "--start", START.isoformat(), "--end", END.isoformat()]
    assert example.main(args) == 3
    stdout = capsys.readouterr().out
    assert f"{venue} {symbol}: listed ({listed_info})" in stdout
    assert checked_window in stdout
    if watermark is not None and watermark < END:
        assert "after finalized_through" in stdout
        assert "no trades recorded between" not in stdout


@pytest.mark.parametrize(
    "status,message",
    [(401, "authentication failed"), (403, "plan"), (429, "17 seconds")],
)
def test_cli_reports_safe_api_error(monkeypatch, capsys, status, message):
    def refused(**_):
        raise OxArchiveError("private-body", status, details={"retry_after": 17})

    monkeypatch.setenv("OXARCHIVE_API_KEY", "synthetic-offline")
    monkeypatch.setattr(example, "Client", refused)
    assert example.main(["hyperliquid", "BTC"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert message in output.err
    assert "private-body" not in output.err
