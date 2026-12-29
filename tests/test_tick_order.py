"""Lighter tick deltas are applied in the API's (timestamp, sequence) order."""

import asyncio

import pytest

from oxarchive.orderbook_reconstructor import OrderBookReconstructor, OrderbookDelta, ReconstructOptions
from oxarchive.types import OrderBook

from _mock_api import mock_client

CHECKPOINT = OrderBook.model_validate(
    {
        "coin": "WTI",
        "timestamp": "2026-12-15T01:26:00Z",
        "bids": [{"px": "76.797", "sz": "1", "n": 1}],
        "asks": [{"px": "76.805", "sz": "1", "n": 1}],
    }
)


def delta(timestamp, side, price, size, sequence):
    return OrderbookDelta(timestamp=timestamp, side=side, price=price, size=size, sequence=sequence)


# `sequence` restarts between the second and the third delta.
DELTAS = [
    delta(1000, "bid", 76.798, 2.0, 1279889068),
    delta(1000, "bid", 76.798, 3.0, 1279889069),
    delta(2000, "ask", 76.805, 0.0, 43977),
    delta(2000, "ask", 76.88, 4.0, 43978),
    delta(2000, "bid", 76.798, 0.0, 43979),
    delta(2000, "bid", 76.872, 5.0, 43980),
]


def final_books():
    book = OrderBookReconstructor
    shuffled = DELTAS[::-1]
    yield "final", book().reconstruct_final(CHECKPOINT, shuffled)
    yield "all", book().reconstruct_all(CHECKPOINT, shuffled)[-1]
    yield "last only", book().reconstruct_all(CHECKPOINT, shuffled, ReconstructOptions(emit_all=False))[-1]
    yield "iterate", list(book().iterate(CHECKPOINT, shuffled))[-1]


@pytest.mark.parametrize("name", ["final", "all", "last only", "iterate"])
def test_a_sequence_restart_keeps_time_order(name):
    snapshot = dict(final_books())[name]
    assert [(level.px, level.sz) for level in snapshot.bids] == [("76.872", "5.0"), ("76.797", "1.0")]
    assert [(level.px, level.sz) for level in snapshot.asks] == [("76.88", "4.0")]
    assert snapshot.sequence == 43980


def tick_api(pages):
    """Serves `pages` in turn; each says where the next one starts."""

    def respond(path, query):
        n = 0 if "cursor" not in query else int(query["cursor_seq"]) % 10
        last = n == len(pages) - 1
        rows = [vars(d) for d in pages[n]]
        data = {
            "checkpoint": CHECKPOINT.model_dump(mode="json") if n == 0 else None,
            "deltas": rows,
            "next_cursor": None if last else str(rows[-1]["timestamp"]),
            "next_cursor_seq": None if last else n + 1,
        }
        return {"success": True, "data": data, "meta": {}}

    return respond


# Short pages, a page end inside one millisecond, and the restart on page two.
PAGES = [DELTAS[:1], DELTAS[1:4], DELTAS[4:]]


def check_paging(books, api):
    assert [b.sequence for b in books] == [0] + [d.sequence for d in DELTAS]
    assert [(level.px, level.sz) for level in books[-1].bids] == [("76.872", "5.0"), ("76.797", "1.0")]
    queries = [query for _, query in api.calls]
    assert [q["limit"] for q in queries] == ["1000"] * 3
    assert {(q["start"], q["end"]) for q in queries} == {("500", "3000")}
    assert [(q.get("cursor"), q.get("cursor_seq")) for q in queries] == [(None, None), ("1000", "1"), ("2000", "2")]


def test_iterate_tick_history_reads_every_page():
    client, api = mock_client(tick_api(PAGES))
    check_paging(list(client.lighter.orderbook.iterate_tick_history("WTI", start=500, end=3000)), api)


def test_aiterate_tick_history_reads_every_page():
    client, api = mock_client(tick_api(PAGES))

    async def collect():
        return [b async for b in client.lighter.orderbook.aiterate_tick_history("WTI", start=500, end=3000)]

    check_paging(asyncio.run(collect()), api)


def test_iterate_tick_history_without_updates_yields_the_checkpoint():
    client, api = mock_client(lambda path, query: {
        "success": True,
        "data": {"checkpoint": CHECKPOINT.model_dump(mode="json"), "deltas": [], "next_cursor": None},
        "meta": {},
    })
    books = list(client.lighter.orderbook.iterate_tick_history("WTI", start=500, end=3000))
    assert len(books) == 1 and len(api.calls) == 1


@pytest.mark.parametrize("method", ["iterate_tick_history", "iterate_reconstructed", "history_reconstructed"])
def test_depth_trims_the_output_not_the_book(method):
    deltas = [delta(1000, "ask", 76.804, 2.0, 1), delta(2000, "ask", 76.804, 0.0, 2), delta(2001, "ask", 76.805, 0.0, 3)]
    client, api = mock_client(tick_api([deltas]))
    books = list(getattr(client.lighter.orderbook, method)("WTI", start=500, end=3000, depth=1))
    assert [[level.px for level in b.asks] for b in books] == [["76.805"], ["76.804"], ["76.805"], []]
    assert "depth" not in api.calls[0][1]


def test_reconstructed_history_reads_every_page():
    client, api = mock_client(tick_api(PAGES))
    check_paging(client.lighter.orderbook.history_reconstructed("WTI", start=500, end=3000), api)
    client, api = mock_client(tick_api(PAGES))
    check_paging(list(client.lighter.orderbook.iterate_reconstructed("WTI", start=500, end=3000)), api)
    client, api = mock_client(tick_api(PAGES))
    check_paging(asyncio.run(client.lighter.orderbook.ahistory_reconstructed("WTI", start=500, end=3000)), api)


def test_reconstructed_final_book_reads_every_page():
    client, api = mock_client(tick_api(PAGES))
    [last] = client.lighter.orderbook.history_reconstructed("WTI", start=500, end=3000, emit_all=False)
    assert (last.sequence, len(api.calls)) == (43980, 3)
    client, api = mock_client(tick_api(PAGES))
    [last] = asyncio.run(
        client.lighter.orderbook.ahistory_reconstructed("WTI", start=500, end=3000, emit_all=False)
    )
    assert (last.sequence, len(api.calls)) == (43980, 3)
