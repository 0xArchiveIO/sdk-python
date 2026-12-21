"""Offline checks for trade tapes and maker/taker fill files."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from os import PathLike
from pathlib import Path
from typing import Any, Iterator, Union


def _records(source: Any) -> Iterator[dict[str, Any]]:
    if not isinstance(source, (str, PathLike)):
        if not source.columns.is_unique:
            raise ValueError("Duplicate column names")
        yield from source.to_dict(orient="records")
        return
    path = Path(source)
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream, strict=True)
            names = reader.fieldnames or []
            if len(names) != len(set(names)):
                raise ValueError("Duplicate column names")
            for row in reader:
                if None in row or None in row.values():
                    raise ValueError(f"Wrong column count at line {reader.line_num}")
                yield row
    elif path.suffix.lower() in (".parquet", ".pq"):
        try:
            from pyarrow.parquet import ParquetFile  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ImportError("Install pyarrow to check Parquet files") from exc
        with path.open("rb") as stream:
            parquet = ParquetFile(stream)
            for batch in parquet.iter_batches():
                yield from batch.to_pylist()
    else:
        raise ValueError("Expected a CSV or Parquet file")


def _side(value: str) -> int:
    if value.lower() in ("buy", "buyer", "b", "bid", "1", "+1"):
        return 1
    if value.lower() in ("sell", "seller", "s", "ask", "a", "-1"):
        return -1
    raise ValueError("Expected a buy or sell side")


def _boolean(value: str) -> bool:
    if value.lower() in ("true", "1", "yes"):
        return True
    if value.lower() in ("false", "0", "no"):
        return False
    raise ValueError("Expected a boolean flag")


def _amount(value: str) -> Decimal:
    if not re.fullmatch(r"\+?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value):
        raise ValueError("Expected a positive decimal price and size")
    amount = Decimal(value)
    if not amount or amount.adjusted() > 100 or int(amount.as_tuple().exponent) < -100:
        raise ValueError("Price or size is zero or out of range")
    return amount


@dataclass
class _Trade:
    size: Decimal
    roles: set[str] = field(default_factory=set)
    sides: set[int] = field(default_factory=set)
    evidence: set[int] = field(default_factory=set)


def _check(source: Any) -> dict[str, Union[str, int]]:
    trades: dict[tuple[Any, ...], _Trade] = {}
    before = {1: Decimal(0), -1: Decimal(0)}
    after = {1: Decimal(0), -1: Decimal(0), 0: Decimal(0)}
    rows = duplicates = flips = pairs = unpaired = 0
    for rows, record in enumerate(_records(source), 1):
        row = {re.sub("[^a-z0-9]", "", str(k).lower()): str(v).strip() for k, v in record.items()}
        if len(row) != len(record):
            raise ValueError("Ambiguous column names")

        def get(*names: str) -> str:
            for name in names:
                value = row.get(name, "")
                if value and value.lower() not in ("none", "nan", "<na>", "nat", "null"):
                    return value
            return ""

        tid = get("tradeid", "tid", "matchid", "id", "eventid", "txhash", "hash")
        time = get("timestamp", "time", "ts", "timestampms", "timems", "datetime", "tradetime")
        if not tid or not time:
            raise ValueError(f"Missing trade ID or timestamp in record {rows}")
        price = _amount(get("price", "px", "p", "rate"))
        size = _amount(get("size", "sz", "quantity", "qty", "amount", "volume", "q"))
        aggressor = get("aggressorside", "takerside", "aggressor")
        side = _side(get("side", "tradeside", "buysell") or aggressor)
        before[side] += size
        crossed = get("crossed", "istaker")
        role = ("taker" if _boolean(crossed) else "maker") if crossed else "trade"
        if role == "maker":
            side = -side  # A passive buy fill belongs to an aggressive sell.

        evidence = set()
        if aggressor:
            evidence.add(_side(aggressor))
        buyer_maker = get("isbuyermaker", "buyermaker")
        if buyer_maker:
            evidence.add(-1 if _boolean(buyer_maker) else 1)
        key: tuple[Any, ...] = (
            get("venue", "exchange"),
            get("symbol", "coin", "market", "instrument", "pair"),
            tid,
            get("tid"),
            get("eventid"),
            get("txhash", "hash"),
            time,
            price,
            size,
        )
        # Keep participants in the key, but not their side assignment.
        for suffix in ("", "tid"):

            def party(name: str) -> str:
                if suffix:
                    return get(name + suffix)
                value = get(name + "address", name + "addr", name + "id", name)
                return value.lower() if value.startswith("0x") else value

            buyer, seller = party("buyer"), party("seller")
            maker, taker = party("maker"), party("taker")
            key += (tuple(sorted((buyer, seller))), tuple(sorted((maker, taker))))
            if buyer != seller:
                for participant, direction in ((taker, 1), (maker, -1)):
                    if participant and participant in (buyer, seller):
                        evidence.add(direction if participant == buyer else -direction)
        if key not in trades:
            trades[key] = _Trade(size)
        trade = trades[key]
        duplicates += role in trade.roles
        trade.roles.add(role)
        trade.sides.add(side)
        trade.evidence.update(evidence)

    if not rows:
        raise ValueError("No trade rows")
    for trade in trades.values():
        pairs += {"maker", "taker"} <= trade.roles
        unpaired += len(trade.roles & {"maker", "taker"}) == 1
        flips += len(trade.sides | trade.evidence) > 1
        directions = trade.evidence or trade.sides
        after[next(iter(directions)) if len(directions) == 1 else 0] += trade.size

    def text(value: Decimal) -> str:
        return format(value.normalize(), "f")

    return {
        "status": "FAIL" if duplicates or flips else "PASS",
        "rows_read": rows,
        "distinct_trades": len(trades),
        "duplicates": duplicates,
        "side_flips": flips,
        "paired_fills": pairs,
        "unpaired_fills": unpaired,
        "volume_before": text(sum(before.values(), Decimal(0))),
        "volume_after": text(sum(after.values(), Decimal(0))),
        "buy_before": text(before[1]),
        "sell_before": text(before[-1]),
        "buy_after": text(after[1]),
        "sell_after": text(after[-1]),
        "unknown_after": text(after[0]),
    }


def check_trades(path_or_dataframe: Any) -> dict[str, Union[str, int]]:
    """Check a local CSV, Parquet file (pyarrow) or pandas DataFrame without editing it.

    Returns counts and base-size volumes as decimal strings. PASS means no repeated
    legs or contradictory taker sides were observed, not that the tape is complete.
    Opposing maker/taker fills with a crossed flag count once. A single observed leg
    does not prove its counterpart exists. Unresolved direction goes to unknown_after.
    """
    with localcontext() as ctx:
        ctx.prec = 240
        return _check(path_or_dataframe)
