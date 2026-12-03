"""The record of live calls: each company a reading leaned on, up or down with a probability, when the reading was
written on its run's day, and what the company's share did next beside its market.

A move is the share's return less its benchmark's, from the last close before the call to the close a number of
sessions later. Its noise is the spread of the share's daily moves beside its market over the sessions before the
call, grown with the square root of the sessions. A move at least its noise is right or wrong by the call's
direction. A smaller one is inside the noise. Prices are Yahoo's daily closes, read when the record is asked for
and kept a while."""

import math
import statistics
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
import psycopg
from psycopg.rows import dict_row

from labrador.core.clock import Clock

VERDICTS = ("right", "wrong", "inside noise", "not yet", "no price")


class PricesFailed(Exception):
    """Yahoo did not answer, or answered with what the record can't read."""


@dataclass(frozen=True)
class Closes:
    """A share's closed sessions in its market's time, oldest first, and its market's hours."""
    zone: ZoneInfo
    opens: time
    shuts: time
    sessions: list[tuple[date, float]]


class Yahoo:
    def __init__(self, settings, clock=None, transport=None):
        self.settings = settings
        self.clock = clock or Clock()
        # Yahoo refuses the HTTP library's own name, and answers one of ours.
        self.http = httpx.Client(transport=transport, timeout=settings.request_seconds, follow_redirects=False,
                                 headers={"User-Agent": "labrador"})
        self._kept: dict[tuple[str, datetime], tuple[datetime, Closes | None]] = {}

    def closes(self, ticker: str, since: datetime) -> Closes | None:
        """A share's closes from since to now. None when Yahoo has no share by that ticker."""
        now = self.clock.now()
        kept = self._kept.get((ticker, since))
        if kept and now - kept[0] < timedelta(minutes=self.settings.calls_cache_minutes):
            return kept[1]
        found = self._ask(ticker, since, now)
        self._kept[(ticker, since)] = (now, found)
        return found

    def _ask(self, ticker: str, since: datetime, now: datetime) -> Closes | None:
        address = self.settings.calls_prices_url.format(ticker=quote(ticker, safe=""))
        try:
            response = self.http.get(address, params={"period1": int(since.timestamp()),
                                                      "period2": int(now.timestamp()), "interval": "1d"})
        except httpx.HTTPError as error:
            raise PricesFailed(f"Yahoo did not answer: {type(error).__name__}.") from None
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise PricesFailed(f"Yahoo answered {response.status_code} for {ticker}.")
        try:
            result = response.json()["chart"]["result"][0]
            meta = result["meta"]
            zone = ZoneInfo(meta["exchangeTimezoneName"])
            regular = meta["currentTradingPeriod"]["regular"]
            opens = datetime.fromtimestamp(regular["start"], zone).time()
            shuts = datetime.fromtimestamp(regular["end"], zone).time()
            adjusted = result["indicators"].get("adjclose")
            values = adjusted[0]["adjclose"] if adjusted else result["indicators"]["quote"][0]["close"]
            stamps = result.get("timestamp") or []
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise PricesFailed(f"Yahoo's answer for {ticker} could not be read: {type(error).__name__}.") from None
        sessions = []
        for stamp, value in zip(stamps, values):
            on = datetime.fromtimestamp(stamp, zone).date()
            # A session still open has a price, not a close. An index's newest close is often null.
            if value is not None and datetime.combine(on, shuts, zone) <= now:
                sessions.append((on, float(value)))
        return Closes(zone, opens, shuts, sessions)


def live_calls(conn, settings) -> list[dict]:
    """Each company a reading leaned on up or down with a probability, when the reading was written at most
    calls_live_hours after its run's time, oldest first."""
    out = []
    for row in conn.execute(
            "SELECT g.id AS reading, g.run_id AS run, g.written_at, g.companies,"
            " (SELECT s.title FROM thread_state s WHERE s.thread_id = g.thread_id ORDER BY s.id DESC LIMIT 1) AS title"
            " FROM reading g JOIN day_run r ON r.id = g.run_id"
            " WHERE g.written_at >= r.at AND g.written_at <= r.at + make_interval(secs => %s)"
            " ORDER BY g.written_at, g.id", (settings.calls_live_hours * 3600,)):
        for company in row["companies"]:
            if company.get("probability") is None or company.get("direction") not in ("up", "down"):
                continue
            if not (company.get("ticker") or "").strip():
                continue
            out.append({"reading": row["reading"], "run": row["run"], "title": row["title"],
                        "written_at": row["written_at"], "name": company["name"], "ticker": company["ticker"].strip(),
                        "direction": company["direction"], "probability": float(company["probability"]),
                        "size": company.get("size"), "holding": bool(company.get("holding"))})
    return out


def score(written: datetime, direction: str, stock: Closes, market: Closes, settings) -> list[dict]:
    """The call's move beside its market after each number of sessions in calls_after_sessions."""
    local = written.astimezone(stock.zone)
    days = [on for on, _ in stock.sessions]
    price, beside = dict(stock.sessions), dict(market.sessions)
    # The last close before the call: the session before its day, or its day's when it came after the close.
    before = [i for i, on in enumerate(days) if on < local.date() or (on == local.date() and local.time() >= stock.shuts)]
    base = before[-1] if before else None
    out = []
    for sessions in settings.calls_after_sessions:
        entry = {"sessions": sessions, "on": None, "excess": None, "noise": None, "times": None, "way_right": None}
        if base is None:
            out.append(entry | {"verdict": "no price"})
            continue
        if base + sessions >= len(days) or days[base + sessions] not in beside or days[base] not in beside:
            out.append(entry | {"verdict": "not yet"})
            continue
        start, end = days[base], days[base + sessions]
        excess = price[end] / price[start] - beside[end] / beside[start]
        moves = [price[days[i]] / price[days[i - 1]] - beside[days[i]] / beside[days[i - 1]]
                 for i in range(max(1, base - settings.calls_noise_sessions + 1), base + 1)
                 if days[i] in beside and days[i - 1] in beside]
        if len(moves) < 2:
            out.append(entry | {"verdict": "no price"})
            continue
        noise = statistics.stdev(moves) * math.sqrt(sessions)
        way_right = excess != 0 and (excess > 0) == (direction == "up")
        verdict = "inside noise" if abs(excess) < noise else "right" if way_right else "wrong"
        out.append(entry | {"on": end, "excess": excess, "noise": noise, "times": excess / noise if noise else None,
                            "way_right": way_right, "verdict": verdict})
    return out


def summary(found: list[dict], settings) -> list[dict]:
    """For each number of sessions: how many calls had each verdict, and how many went the called way."""
    out = []
    for n, sessions in enumerate(settings.calls_after_sessions):
        verdicts = [call["after"][n]["verdict"] for call in found]
        counts = {"sessions": sessions} | {v: verdicts.count(v) for v in VERDICTS}
        counts["way right"] = sum(1 for call in found if call["after"][n]["way_right"])
        counts["scored"] = counts["right"] + counts["wrong"] + counts["inside noise"]
        out.append(counts)
    return out


def record(dsn: str, settings, prices: Yahoo) -> dict:
    """The live calls, each scored, a summary of all of them and of the strong ones the report shows, and what
    kept prices from being read."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        found = live_calls(conn, settings)
    failed = None
    if found:
        first = min(call["written_at"] for call in found) - timedelta(days=settings.calls_history_days)
        since = datetime.combine(first.astimezone(timezone.utc).date(), time(), timezone.utc)
    for call in found:
        call |= {"benchmark": None, "after_open": False, "why": None}
        unpriced = [{"sessions": s, "on": None, "excess": None, "noise": None, "times": None, "way_right": None,
                     "verdict": "no price"} for s in settings.calls_after_sessions]
        if failed:
            call |= {"after": unpriced, "why": failed}
            continue
        try:
            stock = prices.closes(call["ticker"], since)
            benchmark = settings.calls_benchmarks.get(stock.zone.key) if stock else None
            market = prices.closes(benchmark, since) if benchmark else None
        except PricesFailed as error:
            failed = str(error)
            call |= {"after": unpriced, "why": failed}
            continue
        if stock is None:
            call |= {"after": unpriced, "why": "Yahoo has no share by this ticker."}
        elif benchmark is None:
            call |= {"after": unpriced, "why": f"No benchmark is set for its market, {stock.zone.key}."}
        elif market is None:
            call |= {"after": unpriced, "why": f"Yahoo has no closes of its benchmark, {benchmark}."}
        else:
            local = call["written_at"].astimezone(stock.zone)
            call |= {"benchmark": benchmark, "after": score(call["written_at"], call["direction"], stock, market, settings),
                     "after_open": local.weekday() < 5 and stock.opens <= local.time() < stock.shuts}
    strong = [call for call in found if call["probability"] >= settings.report_call_probability]
    return {"calls": found, "summary": summary(found, settings), "strong": summary(strong, settings), "failed": failed}
