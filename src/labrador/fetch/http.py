"""The request rules. Every request fetch makes goes through here."""

import asyncio
import ipaddress
import socket
import threading
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

from labrador.fetch.robots import Rules

# The name robots rules know us by.
AGENT = "labrador"


class FetchError(Exception):
    """A request that gave no answer we can use."""


class Failed(FetchError):
    """No answer after the tries, or an answer that says no."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class HostLeft(FetchError):
    """A 429 with a long wait, or with none given. The host is left alone for the rest of the run.

    asked says whether this request met the 429 itself. A request made after the host
    was left is not sent at all.
    """

    def __init__(self, message: str, asked: bool):
        super().__init__(message)
        self.asked = asked


class KeyRefused(FetchError):
    """A 401 on a request that carried a key. The key is wrong or expired."""


class Skipped(FetchError):
    """Not requested, or not read, on purpose: another host, a robots rule, too large, an unknown type."""


@dataclass(frozen=True)
class Page:
    address: str
    body: bytes


class Fetcher:
    """Makes the requests of one run, one at a time to any host."""

    def __init__(self, settings, clock, transport=None):
        self.settings = settings
        self.clock = clock
        self.transport = transport
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._left: set[str] = set()
        # Keys a source has refused in this run. They are not sent again.
        self._refused: set[str] = set()
        self._robots: dict[str, Rules | Failed] = {}
        self._last_asked: dict[str, datetime] = {}

    def get(
        self,
        address: str,
        *,
        hosts: set[str],
        robots: bool = False,
        bearer: str | None = None,
        pause: float = 0,
        zipped: bool = False,
    ) -> Page:
        """Read one address.

        hosts are the only hosts the request may go to. robots says whether the site's
        robots rules apply. bearer is the source's key. pause is the least time, in
        seconds, between two requests to the host. zipped lets a zip file through, as
        GDELT's index of the press is.
        """
        # Where robots rules apply, the host is a site. Anywhere else it is an API.
        return self._get(address, hosts, robots, bearer, pause, api=not robots, zipped=zipped)

    def _get(self, address: str, hosts: set[str], robots: bool, bearer: str | None, pause: float, api: bool,
             zipped: bool = False) -> Page:
        allowed = {_host(name) for name in hosts}
        for _ in range(self.settings.redirects + 1):
            host = _host(urlsplit(address).hostname or "")
            if host not in allowed:
                raise Skipped(f"{address} is on {host}, which this channel may not ask")
            if robots and not self._robots_for(address, hosts).allows(address):
                raise Skipped(f"robots.txt of {host} does not allow {address}")
            with self._one_at_a_time(host):
                response, body = self._ask(address, host, bearer, pause, api, zipped)
            if not response.has_redirect_location:
                return Page(address, body)
            address = str(response.next_request.url)
        raise Failed(f"more than {self.settings.redirects} redirects, the last to {address}")

    def _one_at_a_time(self, name: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(name, threading.Lock())

    def _robots_for(self, address: str, hosts: set[str]) -> Rules:
        """The robots rules of the address's site, read once in a run."""
        site = "{0.scheme}://{0.netloc}".format(urlsplit(address))
        with self._one_at_a_time("robots of " + site):
            if site not in self._robots:
                try:
                    page = self._get(site + "/robots.txt", hosts, False, None, 0, api=False)
                    rules = Rules(page.body.decode("utf-8", "replace"), AGENT)
                except HostLeft:
                    # A 429 is not an answer about the rules. The host is left, and nothing is decided.
                    raise
                except FetchError as error:
                    # A 401 or 403 closes the site, another 4xx means it has no rules.
                    # Anything else and the rules are not known, which is a failure.
                    status = getattr(error, "status", None)
                    if status in (401, 403):
                        rules = Rules("User-agent: *\nDisallow: /", AGENT)
                    elif status is not None:
                        rules = Rules("", AGENT)
                    else:
                        rules = Failed(f"robots.txt could not be read: {error}")
                self._robots[site] = rules
            rules = self._robots[site]
        if isinstance(rules, Failed):
            raise Failed(str(rules))
        return rules

    def _ask(
        self, address: str, host: str, bearer: str | None, pause: float, api: bool, zipped: bool = False
    ) -> tuple[httpx.Response, bytes]:
        """One request with its tries. Raises when no try gave an answer to use."""
        for tries, wait in enumerate([*self.settings.retry_waits_seconds, None], start=1):
            if host in self._left:
                raise HostLeft(f"429 earlier in this run, so {host} is left until the next run", asked=False)
            if bearer in self._refused:
                raise KeyRefused(f"the key was refused earlier in this run, so {address} was not asked")
            if pause and host in self._last_asked:
                since_last = (self.clock.now() - self._last_asked[host]).total_seconds()
                if since_last < pause:
                    self.clock.sleep(pause - since_last)
            try:
                response, body = self._once(address, bearer, zipped)
            except httpx.TimeoutException:
                why = "timeout"
            except httpx.InvalidURL as error:
                raise Failed(f"{address} can't be asked: {error}") from None
            except httpx.TransportError as error:
                why = f"connection error ({type(error).__name__})"
            except httpx.RequestError as error:
                # An answer that can't be read, such as a body that is not what it says it is.
                why = f"bad answer ({type(error).__name__})"
            else:
                status = response.status_code
                if status < 300 or response.has_redirect_location:
                    return response, body
                if status == 429 or (api and _rate_limit_403(response)):
                    asked = _retry_after(response, self.clock.now())
                    # The last try, no wait given, or a wait of a minute or more: leave the host.
                    if wait is None or asked is None or asked >= self.settings.rate_limit_wait_seconds:
                        self._left.add(host)
                        raise HostLeft(f"{status} from {address}, so {host} is left until the next run", asked=True)
                    wait = asked
                elif status == 401 and bearer:
                    self._refused.add(bearer)
                    raise KeyRefused(f"401 from {address}: the key is wrong or expired")
                elif status < 500:
                    raise Failed(f"{status} from {address}", status)
                why = str(status)
            finally:
                self._last_asked[host] = self.clock.now()
            if wait is None:
                raise Failed(f"{why} from {address}, after {tries} tries")
            self.clock.sleep(wait)

    def _once(self, address: str, bearer: str | None, zipped: bool = False) -> tuple[httpx.Response, bytes]:
        """One request, under the time cap: connecting, the headers and the body together."""
        try:
            return asyncio.run(asyncio.wait_for(self._read(address, bearer, zipped), self.settings.request_seconds))
        except TimeoutError:
            raise httpx.ReadTimeout(f"{address} took over {self.settings.request_seconds} seconds") from None

    async def _read(self, address: str, bearer: str | None, zipped: bool = False) -> tuple[httpx.Response, bytes]:
        """The request itself, under the size cap. Only a 2xx body is read."""
        cap = int(self.settings.largest_body_mb * 1024 * 1024)
        over = Skipped(f"{address} is over {self.settings.largest_body_mb} MB")
        headers = {"User-Agent": self.settings.client_name}
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        # A client of its own, so that the time cap can end the request by closing it.
        async with httpx.AsyncClient(transport=self.transport, timeout=self.settings.request_seconds) as client:
            async with client.stream("GET", address, headers=headers) as response:
                if not response.is_success:
                    return response, b""
                kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
                if not _known_type(kind) and not (zipped and kind == "application/zip"):
                    raise Skipped(f"{address} is of an unknown type, {kind or 'none given'}")
                if int(response.headers.get("content-length", "0") or 0) > cap:
                    raise over
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > cap:
                        raise over
                return response, bytes(body)


def public(host: str) -> bool:
    """Whether every address a host resolves to is a public one: not private, loopback, link-local or reserved,
    such as a server's metadata address. An address from a source we don't control is asked only then."""
    try:
        found = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        return False
    addresses = {ipaddress.ip_address(info[4][0].split("%")[0]) for info in found}
    return bool(addresses) and all(a.is_global for a in addresses)


def _host(name: str) -> str:
    """One name for a host: www.lab.example and lab.example are the same one."""
    return name.lower().removeprefix("www.")


def _known_type(kind: str) -> bool:
    """Text, in the forms pages, feeds and API answers come in."""
    return (
        kind.startswith("text/")
        or kind in ("application/xml", "application/json")
        or kind.endswith(("+xml", "+json"))
    )


def _rate_limit_403(response: httpx.Response) -> bool:
    """An API such as GitHub's answers 403 where others answer 429: its count for the hour
    is used up, or too many requests came at once and it names a wait.

    On a site, a 403 is a failure like any other, also when it names a wait.
    """
    return response.status_code == 403 and (
        response.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in response.headers
    )


def _retry_after(response: httpx.Response, now: datetime) -> float | None:
    """The wait a 429 asks for, in seconds. None when it gives none."""
    value = response.headers.get("retry-after", "").strip()
    if value.isdigit():
        return float(value)
    try:
        return max((parsedate_to_datetime(value) - now).total_seconds(), 0.0)
    except (TypeError, ValueError):
        return None
