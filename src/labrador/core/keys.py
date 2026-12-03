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


# The start of the DOI arXiv gives each of its papers.
ARXIV_DOI = "10.48550/arxiv."


def forms(key: str) -> list[str]:
    """A key as written, and the other key the same thing can be stored under.

    The key of a web page keeps www., and a list of ours may write an address either way.
    """
    if key.startswith("arxiv:"):
        # A paper that OpenAlex knows only by the DOI arXiv gave it is keyed by that DOI.
        return [key, "doi:" + ARXIV_DOI + key.removeprefix("arxiv:").lower()]
    if key.startswith("https://www."):
        return [key, "https://" + key.removeprefix("https://www.")]
    if key.startswith("https://"):
        return [key, "https://www." + key.removeprefix("https://")]
    return [key]


def _is_the_thing(path: list[str], inside: tuple[str, ...]) -> bool:
    """Whether a path names a repository or a model: owner and name, or a folder or file inside it."""
    return len(path) == 2 or (len(path) > 2 and path[2] in inside)


def item_key(address: str) -> str:
    """The key of the item at an address, whichever connector finds it.

    A paper, a repository or a release on GitHub, a model on Hugging Face and a post on X
    are keyed by their connectors. Every other address is a web page.
    """
    parts = urlsplit(address.strip())
    host = (parts.hostname or "").lower().removeprefix("www.")
    path = [part for part in parts.path.split("/") if part]
    if host == "arxiv.org" and len(path) == 2 and path[0] in ("abs", "pdf", "html"):
        # A paper keeps its key through its versions.
        return "arxiv:" + path[1].removesuffix(".pdf").split("v")[0]
    if host in ("doi.org", "dx.doi.org") and path:
        # A DOI reads the same in any case, and OpenAlex gives it in lower case.
        doi = "/".join(path).lower()
        # arXiv gives each paper a DOI of its own, and the paper is keyed as arXiv's.
        if doi.startswith(ARXIV_DOI):
            return "arxiv:" + doi.removeprefix(ARXIV_DOI)
        return "doi:" + doi
    if host == "openalex.org" and path and path[-1].startswith("W"):
        return "openalex:" + path[-1]
    if host == "github.com" and _is_the_thing(path, ("tree", "blob")):
        return f"gh:repo:{path[0]}/{path[1]}"
    if host == "github.com" and len(path) == 5 and path[2:4] == ["releases", "tag"]:
        return f"gh:release:{path[0]}/{path[1]}@{path[4]}"
    not_a_model = ("blog", "docs", "spaces", "datasets", "papers")
    if host == "huggingface.co" and _is_the_thing(path, ("tree", "blob", "resolve")) and path[0] not in not_a_model:
        return f"hf:{path[0]}/{path[1]}"
    if host in ("x.com", "twitter.com") and len(path) == 3 and path[1] == "status":
        return "x:post:" + path[2]
    return web_key(address)
