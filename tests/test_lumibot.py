"""Run provider tests with the optional LumiBot dependency installed."""

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from oxarchive.http import HttpClient

START = datetime(2026, 11, 4, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)
END = START + 2 * HOUR


def test_optional_provider_ships_with_sdk():
    root = Path(__file__).resolve().parents[1]
    assert (root / "oxarchive/integrations/lumibot.py").is_file()
    assert "oxarchive.integrations.lumibot" in (root / "README.md").read_text()


@pytest.fixture
def provider(monkeypatch):
    if not importlib.util.find_spec("lumibot"):
        pytest.skip("Install lumibot to run provider tests")
    monkeypatch.setenv("LUMIBOT_DISABLE_DOTENV", "1")
    monkeypatch.setenv("LUMIBOT_DISABLE_DOTENV_LOCAL", "1")
    monkeypatch.setenv("OXARCHIVE_API_KEY", "fixture")
    from oxarchive.integrations.lumibot import ArchiveData

    return ArchiveData


def bar(i):
    return dict(timestamp=START + i * HOUR, open=3, high=5, low=2, close=4 + i, volume=9)


@pytest.mark.parametrize("venue", ["hyperliquid", "lighter"])
def test_two_pages_and_no_lookahead(provider, monkeypatch, venue):
    requests = []

    def get(self, path, params):
        assert "integration/lumibot" in self.user_agent
        assert params["start"] == int(START.timestamp() * 1000)
        assert params["end"] == int(END.timestamp() * 1000) - 1
        assert params["interval"] == "1h"
        requests.append(path)
        if path == f"/v1/{venue}/funding/BTC":
            return {
                "data": [
                    dict(timestamp=START + i * HOUR, coin="BTC", funding_rate="0.001")
                    for i in range(2)
                ]
            }
        assert path == f"/v1/{venue}/candles/BTC"
        if not params["cursor"]:
            return {"data": [bar(0)], "meta": {"has_more": True, "next_cursor": "471"}}
        assert params["cursor"] == "471"
        return {"data": [bar(1)]}

    monkeypatch.setattr(HttpClient, "get", get)
    source = provider(START, END, venue=venue, symbol="BTC", include_funding=True)
    source.load_data()
    assert source.get_timestep() == "hour"
    assert source.get_last_price(source.asset) == 3
    assert source.funding_observations().empty
    source._update_datetime(START + HOUR)
    assert source.funding_observations().tolist() == [0.001]
    assert source.get_funding_events(source.asset, START, END) is None
    assert source.get_historical_prices(source.asset, 1, "hour").df.close.tolist() == [4]
    assert len(requests) == 3


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [bar(0)],
        [bar(0), bar(0)],
        [bar(0), bar(2)],
        [bar(0), dict(bar(1), open=float("nan"))],
        [bar(0), dict(bar(1), volume=-1)],
    ],
)
def test_incomplete_or_invalid_bars_stop(provider, monkeypatch, rows):
    monkeypatch.setattr(HttpClient, "get", lambda *a, **kw: {"data": rows})
    with pytest.raises(ValueError, match="hourly"):
        provider(START, END, venue="hyperliquid", symbol="BTC")


@pytest.mark.parametrize(
    "meta",
    [
        {"has_more": True},
        {"next_cursor": "1"},
        {"has_more": False, "next_cursor": "1"},
        {"venue": "lighter"},
        {"symbol": "ETH"},
    ],
)
def test_reject_bad_page(provider, monkeypatch, meta):
    monkeypatch.setattr(
        HttpClient, "get", lambda *a, **kw: {"data": [bar(0), bar(1)], "meta": meta}
    )
    with pytest.raises(ValueError, match="page"):
        provider(START, END, venue="hyperliquid", symbol="BTC")


def test_reject_invalid_request_before_fetch(provider, monkeypatch):
    monkeypatch.setattr(HttpClient, "get", lambda *a, **kw: pytest.fail("unexpected call"))
    for start, venue, symbol in [
        (END, "lighter", "BTC"),
        (START, "invalid", "BTC"),
        (START, "hyperliquid", "BTC/USDC"),
        (START.replace(tzinfo=None), "lighter", "BTC"),
        (START.replace(minute=1), "lighter", "BTC"),
    ]:
        with pytest.raises(ValueError):
            provider(start, END, venue=venue, symbol=symbol)
