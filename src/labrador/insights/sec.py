"""SEC EDGAR, as of a run's time: its full-text search, a filing's time of acceptance, and its documents.

The SEC asks a client to name a contact in its User-Agent and to send at most ten requests a second.
A filing's time is when the SEC accepted it, which its SGML header gives in New York time. The SEC has
that header for old filings too, where it has no index headers.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
import lxml.html

from labrador.core.clock import Clock

SEARCH = "https://efts.sec.gov/LATEST/search-index"
HOSTS = {"efts.sec.gov", "www.sec.gov"}
ARCHIVE = re.compile(r"^https://www\.sec\.gov/Archives/edgar/data/(\d+)/(\d{18})/([^/?#]+)$")
ACCEPTED = re.compile(r"<ACCEPTANCE-DATETIME>(\d{14})")
TYPE = re.compile(r"<TYPE>([^\s<]+)")
NEW_YORK = ZoneInfo("America/New_York")
# Where a block of text ends, so that its words do not run into the next block's.
BLOCKS = ("p", "div", "br", "tr", "li", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "table")


class SecFailed(Exception):
    """The SEC refused, did not answer, or answered with what the tool can't read."""


@dataclass(frozen=True)
class Filing:
    cik: str
    adsh: str
    file: str

    @property
    def address(self) -> str:
        return f"https://www.sec.gov/Archives/edgar/data/{int(self.cik)}/{self.adsh.replace('-', '')}/{self.file}"


def filing_at(address: str) -> Filing | None:
    """The filing a document's address on the SEC's archive belongs to. None for any other address."""
    match = ARCHIVE.match(address.strip())
    if not match:
        return None
    cik, digits, file = match.groups()
    return Filing(cik, f"{digits[:10]}-{digits[10:12]}-{digits[12:]}", file)


def document_text(body: bytes) -> str:
    """A filing's document as text: what a reader sees, without the hidden XBRL facts."""
    if not body.lstrip()[:200].lower().count(b"<"):
        return body.decode("utf-8", errors="replace")
    root = lxml.html.document_fromstring(body)
    for hidden in root.xpath("//*[local-name()='header'] | //*[contains(translate(@style, ' ', ''), 'display:none')]"):
        hidden.drop_tree()
    for block in root.iter(*BLOCKS):
        block.tail = "\n" + (block.tail or "")
    lines = (" ".join(line.split()) for line in root.text_content().splitlines())
    return "\n".join(line for line in lines if line)


class Sec:
    def __init__(self, settings, contact: str, clock=None, transport=None):
        self.settings = settings
        self.clock = clock or Clock()
        self.http = httpx.Client(
            transport=transport, timeout=settings.request_seconds, follow_redirects=False,
            headers={"User-Agent": f"labrador {contact}"},
        )
        self._last: datetime | None = None
        self._accepted: dict[str, tuple[datetime, str]] = {}

    def get(self, address: str, params: dict | None = None) -> httpx.Response:
        if urlsplit(address).hostname not in HOSTS:
            raise SecFailed(f"{address} is not on the SEC's hosts.")
        # An error of the SEC's own is asked again after each wait of the setting, as its search fails now and then.
        for wait in [*self.settings.sec_retry_seconds, None]:
            response = self._get_once(address, params)
            if response.status_code < 500 or wait is None:
                break
            self.clock.sleep(wait)
        if response.status_code != 200:
            raise SecFailed(f"The SEC answered {response.status_code} for {address}.")
        if len(response.content) > self.settings.largest_body_mb * 1_000_000:
            raise SecFailed(f"{address} is larger than {self.settings.largest_body_mb:g} MB.")
        return response

    def _get_once(self, address: str, params: dict | None) -> httpx.Response:
        if self._last is not None:
            wait = (self._last - self.clock.now()).total_seconds() + 1 / self.settings.sec_per_second
            if wait > 0:
                self.clock.sleep(wait)
        self._last = self.clock.now()
        try:
            return self.http.get(address, params=params)
        except httpx.HTTPError as error:
            raise SecFailed(f"The SEC did not answer: {type(error).__name__}.") from None

    def accepted(self, filing: Filing) -> tuple[datetime, str]:
        """When the SEC accepted a filing, in UTC, and its form."""
        if filing.adsh not in self._accepted:
            header = f"https://www.sec.gov/Archives/edgar/data/{int(filing.cik)}/{filing.adsh.replace('-', '')}/{filing.adsh}.hdr.sgml"
            text = self.get(header).text
            found = ACCEPTED.search(text)
            if not found:
                raise SecFailed(f"The header of {filing.adsh} gives no time of acceptance.")
            time = datetime.strptime(found.group(1), "%Y%m%d%H%M%S").replace(tzinfo=NEW_YORK).astimezone(timezone.utc)
            form = TYPE.search(text)
            self._accepted[filing.adsh] = (time, form.group(1) if form else "")
        return self._accepted[filing.adsh]

    def search(self, words: str, company: str | None, forms: list[str], start: date, end: date) -> list[dict]:
        """The documents EDGAR's full-text search finds, newest first, as it gives them."""
        params = {"q": words, "dateRange": "custom", "startdt": start.isoformat(), "enddt": end.isoformat()}
        if forms:
            params["forms"] = ",".join(forms)
        if company:
            params["ciks" if company.strip().isdigit() else "entityName"] = (
                company.strip().zfill(10) if company.strip().isdigit() else company.strip())
        try:
            hits = self.get(SEARCH, params).json()["hits"]["hits"]
        except (ValueError, KeyError, TypeError):
            raise SecFailed("The SEC's search answered with what the tool can't read.") from None
        found = []
        for hit in hits:
            source = hit.get("_source", {})
            adsh, _, file = hit.get("_id", "").partition(":")
            ciks = source.get("ciks") or []
            if not (adsh and file and ciks):
                continue
            found.append({
                "filing": Filing(ciks[0], adsh, file), "company": (source.get("display_names") or [""])[0],
                "form": source.get("form"), "document": source.get("file_type"), "items": source.get("items") or [],
                "file_date": source.get("file_date"),
            })
        return found
