"""The look of every page: one stylesheet, the top bar, and the small parts pages share. Text from a source is
always escaped here too, and only an http or https address becomes a link."""

import hashlib
import hmac
import re
from datetime import datetime
from html import escape

STYLE = """
:root{--bg:#f5f6f8;--card:#fff;--ink:#1b2230;--muted:#5f6b7d;--line:#e3e6eb;--accent:#2952cc;--up:#0f7a43;
--down:#c2361f;--alert:#b54708;--alert-bg:#fff7ed;--inv:#2952cc;--ai:#7a3fd1;--ok:#0f7a43}
@media (prefers-color-scheme:dark){:root{--bg:#0e1117;--card:#161b24;--ink:#e7eaf0;--muted:#9aa4b5;--line:#283041;
--accent:#7d9cff;--up:#4ade80;--down:#f87171;--alert:#fdba74;--alert-bg:#2a1c10;--inv:#7d9cff;--ai:#c3a6ff;--ok:#4ade80}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
.top{background:var(--card);border-bottom:1px solid var(--line);position:sticky;top:0;z-index:5}
.top .in{max-width:1240px;margin:0 auto;padding:10px 20px;display:flex;gap:18px;align-items:center;flex-wrap:wrap}
.brand{font-weight:700;font-size:17px;color:var(--ink)}
.top nav{display:flex;gap:2px;flex-wrap:wrap}
.top nav a{color:var(--muted);padding:6px 10px;border-radius:8px}
.top nav a.on{color:var(--ink);background:var(--bg);font-weight:600}
main{max-width:1240px;margin:0 auto;padding:22px 20px 60px}
h1{font-size:24px;line-height:1.25;margin:2px 0 6px}
h2{font-size:18px;margin:26px 0 12px}
h3{font-size:12px;margin:22px 0 8px;color:var(--muted);text-transform:uppercase;letter-spacing:.06em}
.sub,.muted{color:var(--muted)}.small{font-size:13px}
.crumbs{font-size:13px;color:var(--muted);margin-bottom:6px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:22px;align-items:start}
@media (max-width:880px){.grid2{grid-template-columns:1fr}}
.team>h2{display:flex;align-items:center;gap:8px;margin-top:6px;padding-bottom:8px;border-bottom:3px solid var(--inv)}
.team.ai>h2{border-color:var(--ai)}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin:0 0 12px}
.card p{margin:6px 0}
.card.alert{border-left:4px solid var(--alert);background:var(--alert-bg)}
.card .head{font-size:16px;font-weight:600;margin:2px 0 6px}
.chip{display:inline-flex;align-items:center;gap:5px;padding:2px 9px;border-radius:999px;font-size:13px;
border:1px solid var(--line);margin:2px 4px 2px 0;background:var(--card);white-space:nowrap}
.chip.up{color:var(--up);border-color:var(--up)}.chip.down{color:var(--down);border-color:var(--down)}
.chip b{font-weight:600}
.badge{display:inline-block;padding:1px 9px;border-radius:999px;font-size:12px;font-weight:600;
border:1px solid var(--line);color:var(--muted);background:var(--card);white-space:nowrap}
.badge.alert{color:var(--alert);border-color:var(--alert)}.badge.ok{color:var(--ok);border-color:var(--ok)}
.badge.run{color:var(--accent);border-color:var(--accent)}.badge.bad{color:var(--down);border-color:var(--down)}
.strip{display:flex;gap:6px;overflow-x:auto;padding:2px 0 12px}
.strip a{flex:0 0 auto;padding:6px 11px;border:1px solid var(--line);border-radius:9px;background:var(--card);
color:var(--ink);font-size:13px;text-align:center;line-height:1.3}
.strip a.on{border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent);font-weight:600}
.strip small{display:block;color:var(--muted);font-weight:400}.strip small.hot{color:var(--alert);font-weight:600}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{text-align:left;padding:9px 12px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em;font-weight:600}
tr:last-child td{border-bottom:0}
ul.plain{list-style:none;padding:0;margin:0}ul.plain li{padding:7px 0;border-bottom:1px solid var(--line)}
ul.plain li:last-child{border-bottom:0}
blockquote{margin:6px 0;padding:7px 12px;border-left:3px solid var(--line);color:var(--ink);background:var(--bg);
border-radius:0 8px 8px 0}
.text{white-space:pre-wrap;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
form.inline{display:inline}
button,.btn{font:inherit;font-size:14px;padding:6px 13px;border-radius:8px;border:1px solid var(--line);
background:var(--card);color:var(--ink);cursor:pointer;display:inline-block}
button:hover,.btn:hover{border-color:var(--accent);text-decoration:none}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:600}
button.small{font-size:12px;padding:3px 9px}
input,select{font:inherit;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--ink)}
label{display:flex;flex-direction:column;gap:4px;font-size:13px;color:var(--muted)}
.row{display:flex;gap:12px;flex-wrap:wrap;align-items:flex-end}
.empty{color:var(--muted);padding:6px 0 12px}
details{margin:10px 0}details summary{cursor:pointer;color:var(--muted)}
.bar{margin-top:8px;height:7px;background:var(--line);border-radius:99px;overflow:hidden;min-width:120px}
.bar span{display:block;height:100%;background:var(--accent)}
.note{background:var(--card);border:1px dashed var(--line);border-radius:10px;padding:10px 14px;color:var(--muted);font-size:14px}
.error{background:var(--alert-bg);border:1px solid var(--alert);border-radius:10px;padding:10px 14px;margin:10px 0}
.red{color:var(--down)}
.tag{display:inline-block;min-width:44px;text-align:center;padding:2px 8px;border-radius:6px;font-size:12px;
font-weight:700;letter-spacing:.04em;color:#fff;background:var(--muted)}
.tag.buy{background:var(--up)}.tag.sell{background:var(--down)}.tag.adopt,.tag.try{background:var(--ai)}
.tag.none{background:var(--line);color:var(--muted)}
.ticker{font-weight:700;margin-left:4px}.name{color:var(--muted)}
.held{font-size:12px;color:var(--alert);white-space:nowrap}
.dayhead{display:flex;align-items:center;gap:12px}.dayhead a{font-size:22px;padding:0 6px;color:var(--muted)}
.reports{display:grid;grid-template-columns:1fr 1fr;gap:28px;align-items:start}
@media (max-width:880px){.reports{grid-template-columns:1fr}}
.report>h2{margin:6px 0 4px;padding-bottom:8px;border-bottom:3px solid var(--inv)}
.report.dev>h2{border-color:var(--ai)}
.report .headline{font-size:20px;font-weight:650;line-height:1.35;margin:12px 0 16px}
.story{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 18px;margin:0 0 14px}
.story h3{font-size:17px;color:var(--ink);text-transform:none;letter-spacing:0;margin:2px 0 6px}
.story p{margin:6px 0}
.story.highlight{border-left:5px solid var(--alert);background:var(--alert-bg)}
.story .flag{font-size:12px;font-weight:700;color:var(--alert);text-transform:uppercase;letter-spacing:.08em;margin:0}
.story ul{list-style:none;padding:0;margin:8px 0 0}.story ul.calls li{padding:3px 0}
.story ul.sources{margin-top:10px;padding-top:8px;border-top:1px solid var(--line);font-size:13px}
.story ul.sources li{padding:2px 0}
.story .step{font-size:14px}
.ticker{font-weight:700;margin-left:4px}.name{color:var(--muted)}
.held{font-size:12px;color:var(--alert);white-space:nowrap}
.report h4{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.06em;margin:20px 0 6px}
ul.watching{margin:0;padding-left:18px}ul.watching li{padding:3px 0}
.hl{color:var(--alert);font-weight:600;font-size:14px}td.mail{text-align:center;font-size:18px}
@media (max-width:600px){main{padding:16px 16px 48px}.top .in{padding:10px 16px;gap:10px}
th,td{padding:8px 7px}table{display:block;overflow-x:auto}.story{padding:12px 14px}}
"""

NAV = [("/", "Today"), ("/days", "Past days"), ("/sims", "Simulations")]
# How much of a company's value the news bears on, as a reader says it.
IMPACT = {"small": "small", "some": "medium", "large": "big"}
TAGS = {"up": ("BUY", "buy"), "down": ("SELL", "sell"), "adopt": ("ADOPT", "adopt"), "try": ("TRY", "try"),
        "watch": ("WATCH", "none"), "nothing": ("NOTHING", "none")}


def a(href: str, text) -> str:
    return f'<a href="{escape(href)}">{escape(str(text))}</a>'


def source_link(address) -> str:
    """A stored address as a link when it is a web address, else as text."""
    if address and re.match(r"https?://", address):
        return a(address, address)
    return escape(address or "")


def signed(password: str, message: str) -> str:
    """The token a form or a button carries for message: only a page served behind the password can make it."""
    return hmac.new(password.encode(), message.encode(), hashlib.sha256).hexdigest()[:32]


def page(title: str, body: list[str], *, active: str | None = None, refresh: int | None = None,
         heading: bool = True) -> str:
    """A whole page: the top bar, the title and the body. A page that refreshes itself names the seconds."""
    nav = "".join(f'<a href="{href}"{" class=\"on\"" if href == active else ""}>{escape(text)}</a>' for href, text in NAV)
    meta = f'<meta http-equiv="refresh" content="{refresh}">' if refresh else ""
    return "\n".join([
        "<!doctype html>",
        f'<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f"{meta}<title>{escape(title)} · Labrador</title><style>{STYLE}</style></head><body>",
        f'<header class="top"><div class="in"><a class="brand" href="/">Labrador</a><nav>{nav}</nav></div></header>',
        "<main>", *([f"<h1>{escape(title)}</h1>"] if heading else []), *body, "</main></body></html>"])


def day_name(on) -> str:
    """A day as a reader says it: Mon 28 Sep 2026."""
    on = on.date() if isinstance(on, datetime) else on
    return f"{on:%a} {on.day} {on:%b %Y}"


def short_day(on) -> str:
    on = on.date() if isinstance(on, datetime) else on
    return f"{on:%a} {on.day} {on:%b}"


def spent(cost) -> str:
    """What a run or a session has cost so far."""
    return f"${cost:.2f}" if cost is not None else "no cost yet"


def lean(c: dict) -> str:
    """A company the news leans on: which way, how surely, and how much of it the news touches."""
    way = c.get("direction")
    arrow = {"up": "▲", "down": "▼"}.get(way, "?")
    sure = f" {float(c['probability']):.2f}" if c.get("probability") is not None else ""
    size = f" · {escape(c['size'])}" if c.get("size") else ""
    held = " ★" if c.get("holding") else ""
    ticker = f" {escape(c['ticker'])}" if c.get("ticker") else ""
    kind = way if way in ("up", "down") else ""
    return (f'<span class="chip {kind}" title="{escape(c.get("tie") or "")}">{arrow} <b>{escape(c["name"])}</b>'
            f"{ticker}{sure}{size}{held}</span>")


def tag(way: str) -> str:
    """A call or a to-do as one word: BUY, SELL, ADOPT, TRY. A company with no clear way gets a dash."""
    text, kind = TAGS.get(way, ("—", "none"))
    return f'<span class="tag {kind}">{text}</span>'


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def pct(p) -> str:
    return f"{float(p):.0%}"


def badge(text: str, kind: str = "") -> str:
    return f'<span class="badge {kind}">{escape(text)}</span>'


def from_this_site(headers) -> bool:
    """Whether a request that changes something came from this site's own pages, by what the browser says."""
    site, origin = headers.get("Sec-Fetch-Site"), headers.get("Origin")
    return site in (None, "same-origin") and not (origin and re.sub(r"^https?://", "", origin) != headers.get("Host"))
