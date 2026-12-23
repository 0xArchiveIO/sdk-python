"""Typed fields of refused requests. Bodies as the API builds them."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from _mock_api import mock_client

from oxarchive import OxArchiveError, PlanRequiredError

FIELDS = (
    "minimum_plan",
    "earliest_start_ms",
    "latest_end_ms",
    "max_range_ms",
    "retry_query",
    "hint",
    "data_catalog_url",
)
LINK = "https://0xarchive.io/pricing"
PLANS = ["build", "pro", "scale", "enterprise"]


def refusal(status: int, error_code: str, error: str, **extra: Any) -> dict[str, Any]:
    return {
        "success": False,
        "code": status,
        "error_code": error_code,
        "error": error,
        "request_id": "req-1",
        **extra,
    }


def raised(body: dict[str, Any]) -> OxArchiveError:
    client, api = mock_client(lambda path, q: httpx.Response(body["code"], json=body))
    with pytest.raises(OxArchiveError) as caught:
        client.hyperliquid.trades.list("BTC", start=1, end=2)
    path, query = api.calls[0]
    assert path == "/v1/hyperliquid/trades/BTC"
    assert (query["start"], query["end"]) == ("1", "2")
    return caught.value


def typed(error: OxArchiveError) -> dict[str, Any]:
    return {f: getattr(error, f) for f in FIELDS if getattr(error, f) is not None}


def test_today_refusal() -> None:
    end = 1_797_983_999_999
    retry = {"start": end - 3_600_000, "end": end}
    error = raised(
        refusal(
            403,
            "forbidden",
            "Free data runs through yesterday.",
            reason="today_needs_build",
            data_ends_on="2026-12-22",
            required_plans=PLANS,
            upgrade_url=LINK,
            minimum_plan="build",
            latest_end_ms=end,
            retry_query=retry,
        )
    )
    assert isinstance(error, PlanRequiredError)
    assert typed(error) == {"minimum_plan": "build", "latest_end_ms": end, "retry_query": retry}


def test_depth_refusal() -> None:
    error = raised(
        refusal(
            403,
            "historical_depth_exceeded",
            "Your plan includes the most recent 30 days of history.",
            upgrade_url=LINK,
            required_plans=PLANS,
            minimum_plan="build",
            earliest_start_ms=1_795_392_000_001,
        )
    )
    assert typed(error) == {"minimum_plan": "build", "earliest_start_ms": 1_795_392_000_001}


def test_span_refusal() -> None:
    retry = {"start": 1_797_980_399_999, "end": 1_797_983_999_999}
    error = raised(
        refusal(
            403,
            "historical_range_exceeded",
            "Maximum range is 30 days per request on your plan.",
            upgrade_url=LINK,
            required_plans=PLANS,
            minimum_plan="build",
            max_range_ms=2_592_000_000,
            retry_query=retry,
            build_reach={"available_from_ms": 1_681_862_400_000},
        )
    )
    assert typed(error) == {
        "minimum_plan": "build",
        "max_range_ms": 2_592_000_000,
        "retry_query": retry,
    }


def test_rate_limited_with_hint() -> None:
    error = raised(
        refusal(
            429,
            "rate_limited",
            "Rate limit exceeded. Please slow down.",
            retry_after=1,
            hint="For large date ranges, consider a bulk export.",
            data_catalog_url="https://0xarchive.io/data",
        )
    )
    assert typed(error) == {
        "hint": "For large date ranges, consider a bulk export.",
        "data_catalog_url": "https://0xarchive.io/data",
    }


def test_none_of_the_fields() -> None:
    error = raised(refusal(400, "invalid_parameter", "Invalid side."))
    assert typed(error) == {}


@pytest.mark.parametrize(
    "retry_query", ["soon", {}, {"later": 1}, {"start": 1, "end": "2"}, {"at": True}]
)
def test_wrong_types_read_as_absent(retry_query: Any) -> None:
    error = raised(
        refusal(
            403,
            "historical_depth_exceeded",
            "Too old.",
            minimum_plan=7,
            earliest_start_ms="1795392000001",
            latest_end_ms=1.5,
            max_range_ms=True,
            retry_query=retry_query,
            hint=["x"],
            data_catalog_url=None,
        )
    )
    assert error.error_code == "historical_depth_exceeded"
    assert error.message == "Too old."
    assert typed(error) == {}


@pytest.mark.parametrize("key", ["timestamp", "hour", "at"])
def test_single_time_retries(key: str) -> None:
    retry = {key: 1_797_980_400_000}
    error = raised(refusal(403, "forbidden", "No.", minimum_plan="build", retry_query=retry))
    assert typed(error) == {"minimum_plan": "build", "retry_query": retry}


def test_latest_end_without_a_retry() -> None:
    body = refusal(403, "forbidden", "No.", minimum_plan="build", latest_end_ms=1_797_983_999_999)
    assert typed(raised(body)) == {"minimum_plan": "build", "latest_end_ms": 1_797_983_999_999}


def test_unknown_retry_keys_are_ignored() -> None:
    error = raised(refusal(403, "forbidden", "No.", retry_query={"hour": 3_600_000, "new": "x"}))
    assert error.retry_query == {"hour": 3_600_000}
