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


def fake_client(
    trades=(),
    *,
    watermark=None,
    venue="hyperliquid",
    catalog=None,
    has_more=False,
    next_cursor=None,
):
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
        return SimpleNamespace(
            data=list(trades), meta=meta, has_more=has_more, next_cursor=next_cursor
        )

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


@pytest.mark.parametrize("venue,symbol", [("hyperliquid", "kPEPE"), ("lighter", "BTC")])
def test_duplicate_exact_symbol_is_ambiguous(venue, symbol):
    original, _ = fake_client(venue=venue)
    catalog = getattr(original, venue).instruments.list() * 2
    client, calls = fake_client(venue=venue, catalog=catalog)
    with pytest.raises(CheckError, match="ambiguous"):
        check_symbol(client, venue, symbol, START, END)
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


@pytest.mark.parametrize("crossed", [[1], [True, 0], [1, False], [True, False]])
def test_sdk_history_does_not_coerce_wire_crossed(monkeypatch, crossed):
    calls = []
    rows = [
        vars(trade(START)) | {"crossed": value, "side": "BA"[i]}
        for i, value in enumerate(crossed)
    ]

    def get(path, params=None):
        calls.append(path)
        if path.endswith("/instruments"):
            return {"data": [{"name": "kPEPE", "szDecimals": 1}]}
        return {"data": rows, "meta": {"has_more": False}}

    with Client(api_key="synthetic-offline") as client:
        monkeypatch.setattr(client._http, "get", get)
        if all(type(value) is bool for value in crossed):
            assert (
                check_symbol(client, "hyperliquid", "kPEPE", START, END).status
                == "verified"
            )
        else:
            with pytest.raises(CheckError, match="invalid trade leg"):
                check_symbol(client, "hyperliquid", "kPEPE", START, END)
    assert calls == ["/v1/hyperliquid/instruments", "/v1/hyperliquid/trades/KPEPE"]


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


@pytest.mark.parametrize(
    "change",
    [
        {"trade_id": None},
        {"trade_id": ""},
        {"timestamp": None},
        {"timestamp": START.replace(tzinfo=None)},
        {"timestamp": START + timedelta(microseconds=1)},
        {"price": "bad"},
        {"price": "NaN"},
        {"price": "0"},
        {"size": "Infinity"},
        {"size": "-1"},
        {"side": "X"},
        {"crossed": 0},
        {"crossed": 1},
    ],
)
def test_malformed_single_leg_cannot_prove_one_trade(change):
    row = trade(START)
    vars(row).update(change)
    client, _ = fake_client([row])
    with pytest.raises(CheckError, match="invalid trade leg"):
        check_symbol(client, "hyperliquid", "kPEPE", START, END)


@pytest.mark.parametrize("venue,symbol", [("hyperliquid", "kPEPE"), ("lighter", "BTC")])
@pytest.mark.parametrize("timestamp", [START - MS, END])
def test_trade_outside_wire_window_is_an_inconsistent_response(
    venue, symbol, timestamp
):
    client, _ = fake_client(
        [trade(timestamp, symbol)], venue=venue, watermark=START - MS
    )
    with pytest.raises(CheckError, match="outside the requested wire bounds"):
        check_symbol(client, venue, symbol, START, END)


@pytest.mark.parametrize(
    "start,watermark,timestamp,status",
    [
        (START, START - MS, None, "incomplete"),
        (START + MS, START - MS, None, "incomplete"),
        (START, START, None, "incomplete"),
        (START, START, START, "verified"),
        (START, START, START + MS, "incomplete"),
        (START, END - MS, None, "no_trades"),
        (START, END - MS, END - MS, "verified"),
        (START, END - 2 * MS, END - 2 * MS, "verified"),
    ],
)
def test_lighter_coverage_uses_inclusive_watermark(start, watermark, timestamp, status):
    rows = [] if timestamp is None else [trade(timestamp, "BTC")]
    client, calls = fake_client(rows, watermark=watermark, venue="lighter")
    result = check_symbol(client, "lighter", "BTC", start, END)
    assert result.status == status
    assert result.finalized_through == watermark
    assert result.trade_timestamp == (timestamp if status == "verified" else None)
    assert calls[-1] == ("trades", "BTC", {"start": start, "end": END - MS, "limit": 1})


@pytest.mark.parametrize("watermark", [None, START - MS, START])
@pytest.mark.parametrize(
    "has_more,next_cursor,message",
    [
        (False, "extra", "without more trades"),
        (True, None, "without a new cursor"),
        (True, "", "without a new cursor"),
    ],
)
def test_contradictory_page_cannot_prove_absence(
    watermark, has_more, next_cursor, message
):
    venue, symbol = (
        ("hyperliquid", "kPEPE") if watermark is None else ("lighter", "BTC")
    )
    client, calls = fake_client(
        venue=venue, watermark=watermark, has_more=has_more, next_cursor=next_cursor
    )
    with pytest.raises(CheckError, match=message):
        check_symbol(client, venue, symbol, START, END)
    assert len(calls) == 2


@pytest.mark.parametrize("flag", ["--start", "--end"])
@pytest.mark.parametrize("suffix", [".0000001Z", ".1230+00:00"])
def test_cli_rejects_submillisecond_timestamp_before_api(
    monkeypatch, capsys, flag, suffix
):
    monkeypatch.setenv("OXARCHIVE_API_KEY", "synthetic-offline")
    monkeypatch.setattr(
        example, "Client", lambda **_: pytest.fail("must not call the API")
    )
    assert (
        example.main(["hyperliquid", "BTC", flag, "2026-12-10T00:00:00" + suffix]) == 1
    )
    assert "millisecond precision" in capsys.readouterr().err


@pytest.mark.parametrize("suffix", [".123Z", ".123+00:00"])
def test_iso_parser_accepts_milliseconds(suffix):
    assert example.parse_iso("2026-12-01T00:00:00" + suffix) == START + 123 * MS


def test_lighter_follows_cursor_after_in_window_unfinalized_leg(monkeypatch):
    watermark = START + MS
    client, calls = fake_client(venue="lighter", watermark=watermark)

    def next_page(symbol, **params):
        calls.append(("trades", symbol, params))
        has_more = "cursor" not in params
        return SimpleNamespace(
            data=[trade(watermark + MS if has_more else watermark, "BTC")],
            meta=SimpleNamespace(finalized_through=watermark),
            has_more=has_more,
            next_cursor="next" if has_more else None,
        )

    monkeypatch.setattr(client.lighter.trades, "history", next_page)
    result = check_symbol(client, "lighter", "BTC", START, END)
    assert result.status == "verified"
    assert result.trade_timestamp == watermark
    assert len(calls) == 3
    assert calls[2] == ("trades", "BTC", {**calls[1][2], "cursor": "next"})


def test_missing_lighter_watermark_is_not_an_empty_window():
    client, _ = fake_client(venue="lighter")
    with pytest.raises(CheckError, match="finalization watermark"):
        check_symbol(client, "lighter", "BTC", START, END)


@pytest.mark.parametrize(
    "venue,symbol,watermark,listed_info,checked_window,exit_code",
    [
        ("hyperliquid", "AI", None, "active: False", "recorded between", 3),
        (
            "lighter",
            "BTC",
            END - MS,
            "market ID 1, status inactive",
            "recorded between",
            3,
        ),
        (
            "lighter",
            "BTC",
            START,
            "market ID 1, status inactive",
            f"[{START.isoformat()}, {(START + MS).isoformat()})",
            4,
        ),
        (
            "lighter",
            "BTC",
            START - MS,
            "market ID 1, status inactive",
            "none of the requested window is finalized",
            4,
        ),
    ],
)
def test_negative_cli_includes_catalog_status_and_coverage(
    monkeypatch,
    capsys,
    venue,
    symbol,
    watermark,
    listed_info,
    checked_window,
    exit_code,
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
    assert example.main(args) == exit_code
    stdout = capsys.readouterr().out
    assert f"{venue} {symbol}: listed ({listed_info})" in stdout
    assert checked_window in stdout
    if exit_code == 4:
        assert "incomplete" in stdout
        assert "no trades recorded between" not in stdout
    else:
        assert "incomplete" not in stdout


@pytest.mark.parametrize(
    "status,error_code,message",
    [
        (401, None, "authentication failed"),
        (403, None, "plan"),
        (402, None, "insufficient credits"),
        (403, "insufficient_credits", "insufficient credits"),
        (429, "insufficient_credits", "insufficient credits"),
        (429, "rate_limited", "17 seconds"),
    ],
)
def test_cli_reports_safe_api_error(monkeypatch, capsys, status, error_code, message):
    def refused(**_):
        raise OxArchiveError(
            "private-body", status, error_code=error_code, details={"retry_after": 17}
        )

    monkeypatch.setenv("OXARCHIVE_API_KEY", "synthetic-offline")
    monkeypatch.setattr(example, "Client", refused)
    assert example.main(["hyperliquid", "BTC"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert message in output.err
    assert "private-body" not in output.err
    if "insufficient credits" in message:
        assert "retry" not in output.err
