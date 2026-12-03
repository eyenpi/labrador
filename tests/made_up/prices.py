"""Made-up daily closes in the shape of Yahoo's chart answer: a bar for each session, stamped at the session's open,
the session's hours for the day asked, and closes that can be null, as an index's newest close often is."""

import json
from datetime import date, datetime, time
from urllib.parse import quote
from zoneinfo import ZoneInfo

from tests.made_up import answer

NEW_YORK = "America/New_York"


def chart(symbol: str, closes: dict[date, float | None], *, zone: str = NEW_YORK, opens=time(9, 30),
          shuts=time(16), today: date | None = None) -> str:
    """Yahoo's answer for a symbol with these sessions' closes. The hours are those of today, or of the last session."""
    tz = ZoneInfo(zone)
    days = sorted(closes)
    today = today or days[-1]
    start = int(datetime.combine(today, opens, tz).timestamp())
    end = int(datetime.combine(today, shuts, tz).timestamp())
    offset = int(datetime.combine(today, opens, tz).utcoffset().total_seconds())
    period = {"timezone": "EST", "start": start, "end": end, "gmtoffset": offset}
    stamps = [int(datetime.combine(d, opens, tz).timestamp()) for d in days]
    values = [closes[d] for d in days]
    return json.dumps({"chart": {"result": [{
        "meta": {"currency": "USD", "symbol": symbol, "exchangeName": "NMS", "instrumentType": "EQUITY",
                 "gmtoffset": offset, "timezone": "EST", "exchangeTimezoneName": zone,
                 "regularMarketPrice": values[-1], "dataGranularity": "1d", "range": "",
                 "currentTradingPeriod": {"pre": period | {"start": start - 19800, "end": start},
                                          "regular": period, "post": period | {"start": end, "end": end + 14400}}},
        "timestamp": stamps,
        "indicators": {"quote": [{"open": values, "high": values, "low": values, "close": values,
                                  "volume": [1000] * len(values)}],
                       "adjclose": [{"adjclose": values}]}}], "error": None}})


def not_found() -> str:
    return json.dumps({"chart": {"result": None, "error": {"code": "Not Found",
                                                           "description": "No data found, symbol may be delisted"}}})


def put(net, settings, symbol: str, body: str, *, since: datetime, until: datetime, status: int = 200):
    """The answer to the one request the program makes for a symbol's closes from since to until."""
    address = (settings.calls_prices_url.format(ticker=quote(symbol, safe=""))
               + f"?period1={int(since.timestamp())}&period2={int(until.timestamp())}&interval=1d")
    net.put(address, body, status=status, type="application/json")
