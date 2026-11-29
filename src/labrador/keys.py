"""The key of a web page: its address in one fixed form."""

from urllib.parse import parse_qsl, urlencode, urlsplit

# Parameters that say where a click came from and not which page it is.
TRACKING = {"fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "igshid", "_hsenc", "_hsmi"}


def web_key(address: str) -> str:
    """https, lower-case host, no fragment, no tracking parameters, no last slash."""
    parts = urlsplit(address.strip())
    host = parts.hostname or ""
    if parts.port and parts.port not in (80, 443):
        host = f"{host}:{parts.port}"
    path = parts.path.rstrip("/")
    query = urlencode(
        [
            (name, value)
            for name, value in parse_qsl(parts.query, keep_blank_values=True)
            if name not in TRACKING and not name.startswith("utm_")
        ]
    )
    if not path and not query:
        path = "/"
    return f"https://{host}{path}" + (f"?{query}" if query else "")
