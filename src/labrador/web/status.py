"""The status as a page: the same list as the status command. What is wrong is in red, at the top.

Every piece of text is escaped: an error may hold words that came from a source.
"""

from html import escape

from labrador.core.text import plural
from labrador.ops.status import read
from labrador.web.ui import page


def status_page(dsn: str, settings, commit: str, now) -> str:
    status = read(dsn, settings, now)
    parts = []
    if status.late:
        parts.append(f'<section class="red">{escape(status.late)}</section>')
    if status.problems:
        parts.append(f'<section class="red"><h2>{plural(len(status.problems), "open problem")}</h2>')
        for where, *rest in status.problems:
            parts.append(f"<article><h3>{escape(where)}</h3>" + "".join(f"<p>{escape(line)}</p>" for line in rest) + "</article>")
        parts.append("</section>")
    else:
        parts.append("<p>No open problems.</p>")
    parts.append("<ul>" + "".join(f"<li>{escape(line)}</li>" for line in status.counts) + "</ul>")
    return page(f"labrador {commit}", parts, active="/status")
