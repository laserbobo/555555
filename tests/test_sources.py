import asyncio

import httpx
import pytest

from app.sources.base import SourceError, get_json
from app.sources.binance import parse_klines
from app.sources.bybit import parse_kline
from app.sources.okx import parse_candles


def test_parse_binance():
    payload = [[1700000000000, "1", "2", "0.5", "1.5", "10", 1700014399999, "0", 1, "0", "0", "0"]]
    c = parse_klines(payload)[0]
    assert (c.ts, c.open, c.high, c.low, c.close, c.volume) == (1700000000, 1, 2, 0.5, 1.5, 10)


def test_parse_okx_newest_first_and_invalid_dropped():
    payload = {"code": "0", "msg": "", "data": [
        ["1700014400000", "2", "3", "1", "2.5", "5", "0", "0", "1"],
        ["1700000000000", "1", "2", "0.5", "1.5", "10", "0", "0", "1"],
        ["1699985600000", "1", "0.5", "0.4", "1", "1", "0", "0", "1"],  # high < open：不合理
    ]}
    cs = parse_candles(payload)
    assert [c.ts for c in cs] == [1700000000, 1700014400]


def test_parse_okx_error():
    with pytest.raises(SourceError):
        parse_candles({"code": "51001", "msg": "Instrument ID does not exist", "data": []})


def test_parse_bybit():
    payload = {"retCode": 0, "result": {"list": [["1700000000000", "1", "2", "0.5", "1.5", "10", "0"]]}}
    assert parse_kline(payload)[0].close == 1.5
    with pytest.raises(SourceError):
        parse_kline({"retCode": 10001, "retMsg": "bad"})


def test_http_451_is_blocked():
    transport = httpx.MockTransport(lambda req: httpx.Response(451, text="restricted"))

    async def run():
        async with httpx.AsyncClient(transport=transport) as cl:
            await get_json(cl, "https://example.test/x")

    with pytest.raises(SourceError) as e:
        asyncio.run(run())
    assert e.value.blocked and e.value.status == 451
