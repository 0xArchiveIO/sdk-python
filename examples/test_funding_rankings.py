"""Checks for funding_rankings.py. No API key or network calls.

pip install pytest
pytest test_funding_rankings.py
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from funding_rankings import fetch_observations, rank, rates_at_settlements, window_stats

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)
BASELINE = Decimal("0.0000125")  # 0.00125% an hour, Hyperliquid's rate when the premium is flat


def every_minute(days, rate=BASELINE):
    """One rate a minute, the cadence the archive records Hyperliquid funding at."""
    return [(START + timedelta(minutes=m), rate) for m in range(days * 24 * 60)]


def test_hourly_rate_annualizes_over_8760_hours_not_3_x_365():
    stats = window_stats(rates_at_settlements(every_minute(90), START, START + timedelta(days=90)))
    assert stats["hours"] == 90 * 24
    # At 0.00125% an hour, simple APR is 10.95%. The 8-hour formula gives 1.37%.
    assert stats["simple_apr"] == BASELINE * 24 * 365 == Decimal("0.1095")
    assert stats["simple_apr"] != BASELINE * 3 * 365
    # At 0.00125% an hour, compounded yield rounds to 11.6%; simple APR is 10.95%.
    assert round(stats["compounded"], 3) == Decimal("0.116")


def test_negative_funding_keeps_its_sign():
    rates = rates_at_settlements(every_minute(1, -BASELINE), START, START + timedelta(days=1))
    stats = window_stats(rates)
    assert stats["simple_apr"] == Decimal("-0.1095")
    assert stats["positive_hours"] == 0


def test_compounding_multiplies_each_hourly_factor():
    rates = [Decimal("0.0001"), Decimal("-0.00005"), Decimal("0.0002"), Decimal("0")] * 6
    stats = window_stats(rates)
    growth = (Decimal("1.0001") * Decimal("0.99995") * Decimal("1.0002")) ** 6
    assert abs(stats["compounded"] - (growth ** (Decimal(8760) / 24) - 1)) < Decimal("1e-20")
    assert stats["simple_apr"] == Decimal("0.0000625") * 8760


def test_eight_hour_settlements_leave_hourly_gaps():
    eight_hourly = [(START + k * 8 * HOUR - timedelta(seconds=30), BASELINE) for k in range(1, 7)]
    rates = rates_at_settlements(eight_hourly, START, START + timedelta(days=2))
    assert len(rates) == 48
    assert sum(rate is not None for rate in rates) == 6
    with pytest.raises(ValueError):
        window_stats(rates)


def test_rate_is_the_last_one_recorded_before_the_hour():
    observations = [
        (START + timedelta(minutes=58), Decimal("0.00001")),
        (START + timedelta(minutes=59, seconds=55), Decimal("0.00002")),
        (START + HOUR, Decimal("0.00009")),  # recorded at the hour: excluded from this hour
    ]
    assert rates_at_settlements(observations, START, START + HOUR) == [Decimal("0.00002")]


def test_an_hour_with_no_recent_rate_stays_missing():
    observations = [(START + timedelta(minutes=50), BASELINE)]  # 10 minutes before the hour
    assert rates_at_settlements(observations, START, START + HOUR) == [None]


def test_a_gap_in_the_older_half_withholds_only_the_long_window():
    rates: list = [BASELINE] * (180 * 24)
    rates[10] = None  # 170 days before the end
    ranked, withheld = rank({"AAA": rates, "BBB": [BASELINE * 2] * (180 * 24)}, 90)
    assert [symbol for symbol, _ in ranked] == ["BBB", "AAA"]
    assert withheld == {}
    ranked, withheld = rank({"AAA": rates, "BBB": [BASELINE * 2] * (180 * 24)}, 180)
    assert [symbol for symbol, _ in ranked] == ["BBB"]
    assert withheld == {"AAA": 1}


def test_a_gap_in_the_recent_half_withholds_both_windows():
    rates: list = [BASELINE] * (180 * 24)
    rates[-5] = None
    for days in (90, 180):
        ranked, withheld = rank({"AAA": rates}, days)
        assert ranked == [] and withheld == {"AAA": 1}


def test_a_short_history_is_withheld():
    ranked, withheld = rank({"NEW": [BASELINE] * (100 * 24)}, 180)
    assert ranked == [] and withheld == {"NEW": 80 * 24}


def page(rows, next_cursor):
    return SimpleNamespace(
        data=[SimpleNamespace(timestamp=t, funding_rate=str(r)) for t, r in rows],
        has_more=next_cursor is not None,
        next_cursor=next_cursor,
    )


def client_returning(pages):
    calls = []

    def history(symbol, **params):
        calls.append(params["cursor"])
        return pages[len(calls) - 1]

    funding = SimpleNamespace(history=history)
    return SimpleNamespace(hyperliquid=SimpleNamespace(funding=funding)), calls


def test_paging_follows_the_cursor():
    rows = every_minute(1)[:4]
    client, calls = client_returning([page(rows[:2], "c1"), page(rows[2:], None)])
    assert fetch_observations(client, "BTC", START, START + HOUR) == rows
    assert calls == [None, "c1"]


def test_paging_stops_on_a_repeated_cursor():
    rows = every_minute(1)[:2]
    client, _ = client_returning([page(rows, "c1"), page(rows, "c1")])
    with pytest.raises(RuntimeError):
        fetch_observations(client, "BTC", START, START + HOUR)
