from pathlib import Path

import pytest


@pytest.mark.parametrize("suffix", ["csv", "parquet", "frame"])
def test_collision_and_flip(tmp_path: Path, suffix: str) -> None:
    from oxarchive.quality import check_trades

    path = tmp_path / "trades.csv"
    path.write_text(
        "TID,Time,px,sz,Side,Buyer Address,Seller Address,Taker\n"
        "7,1,11,0.1,B,alice,bob,alice\n"
        "7,1,11.0,.10,A,alice,bob,alice\n"
        "7,1,11,0.1,B,alice,carol,carol\n"
        "7,2,11,0.2,A,alice,bob,bob\n"
    )
    source = path
    if suffix != "csv":
        frame = pytest.importorskip("pandas").read_csv(path)
        before_frame = frame.copy()
        if suffix == "parquet":
            pytest.importorskip("pyarrow")
            source = path.with_suffix(".parquet")
            frame.to_parquet(source)
        else:
            source = frame
    before = source.read_bytes() if isinstance(source, Path) else None
    result = check_trades(source)
    assert result["status"] == "FAIL"
    assert result["rows_read"] == 4
    assert result["distinct_trades"] == 3
    assert result["duplicates"] == 1
    assert result["side_flips"] == 2
    assert result["volume_before"] == "0.5"
    assert result["volume_after"] == "0.4"
    assert result["buy_after"] == "0.1"
    assert result["sell_after"] == "0.3"
    if isinstance(source, Path):
        assert source.read_bytes() == before
    else:
        assert frame.equals(before_frame)


@pytest.mark.parametrize(
    ("body", "status", "flips", "unknown"),
    [
        ("1,1,A,false\n1,1,B,true\n", "PASS", 0, "0"),
        ("1,1,A,false\n1,1,A,true\n", "FAIL", 1, "1"),
        ("1,1,B,\n1,1,A,\n", "FAIL", 1, "1"),
        ("1,1,B,true\n", "PASS", 0, "0"),
    ],
)
def test_maker_legs(tmp_path: Path, body: str, status: str, flips: int, unknown: str) -> None:
    from oxarchive.quality import check_trades

    path = tmp_path / "fills.csv"
    path.write_text(
        "trade_id,timestamp,price,qty,side,crossed\n"
        + "".join("3,4," + line for line in body.splitlines(keepends=True))
    )
    report = check_trades(path)
    assert report["status"] == status
    assert report["side_flips"] == flips
    assert report["unknown_after"] == unknown
    assert report["unpaired_fills"] == int(body.count("\n") == 1)
    assert report["volume_after"] == "1"


@pytest.mark.parametrize("bad", ["", "2,1,1,NaN,B", "2,1,1,1,?", "2,,1,1,B"])
def test_cannot_pass_invalid_file(tmp_path: Path, bad: str) -> None:
    from oxarchive.quality import check_trades

    path = tmp_path / "bad.csv"
    path.write_text("id,ts,p,q,side\n" + bad)
    with pytest.raises(ValueError):
        check_trades(path)
