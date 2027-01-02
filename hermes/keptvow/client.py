"""Asks keptvow.com. Hermes sends the request: its network rules apply, and redirects are never followed."""

from __future__ import annotations

import ipaddress
import math
import threading
import time
from collections.abc import Mapping
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

from hermes_sdk import HttpError, Services

VERSION = "0.1.0"
SITE = "https://keptvow.com"
HEADERS: dict[str, str] = {}  # the tests mark their own requests here
SECONDS = 15.0  # Hermes gives a hook 30
KEPT = 500

_fresh: dict[tuple[str, str], tuple[float, dict[str, object]]] = {}
_lock = threading.Lock()


class NoAnswer(Exception):
    """Keptvow gave no answer. The message is for the model."""


def bare(url: str) -> str:
    """The link without user name, password, query or fragment: keys and personal data often sit there."""
    try:
        parts = urlsplit(url.strip())
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            return ""
        host = parts.hostname.lower()
        host = f"[{host}]" if ":" in host else host
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return ""
    return urlunsplit((parts.scheme.lower(), host + port, quote(parts.path, safe="/%:@!$&'()*+,;=~-._"), "", ""))


def _private(link: str) -> bool:
    """An address inside the person's own network. Keptvow can't see it and has no need to hear of it."""
    host = (urlsplit(link).hostname or "").rstrip(".")
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return "." not in host or host.endswith((".local", ".localhost", ".internal", ".lan", ".home.arpa"))


def check_link(services: Services, url: str, method: str = "GET", fresh_for: float = 0.0) -> dict[str, object]:
    link = bare(url)
    if not link:
        return {"go": "unknown", "advice": "This isn't a web link (http or https), so Keptvow can't read it."}
    if _private(link):
        return {"go": "unknown", "advice": "This is a private address, so it was not sent to Keptvow and is unchecked."}
    asked = {"url": link}
    if method.strip().upper() == "POST":
        asked["method"] = "POST"
    key = (link, asked.get("method", "GET"))
    with _lock:
        at, kept = _fresh.get(key, (-math.inf, {}))
    if time.monotonic() - at < fresh_for:
        return kept
    answer = _ask(services, "/v1/preview", asked)
    with _lock:
        if len(_fresh) >= KEPT:
            _fresh.pop(next(iter(_fresh)))
        _fresh[key] = (time.monotonic(), answer)
    return answer


def check_wallet(services: Services, wallet: str, amount_usd: float | None) -> dict[str, object]:
    asked = {"pay_to": wallet[:200]}
    if amount_usd is not None and amount_usd >= 0:
        asked["amount_usd"] = f"{amount_usd:.6f}"
    return _ask(services, "/v1/check", asked)


def _ask(services: Services, path: str, asked: Mapping[str, str]) -> dict[str, object]:
    app = services.settings.get("app")
    app = "".join(c if " " <= c <= "~" else " " for c in app)[:200].strip() if isinstance(app, str) else ""
    headers = {"Accept": "application/json", "User-Agent": f"{app} keptvow-hermes/{VERSION}".strip(), **HEADERS}
    try:
        got = services.http.request("GET", f"{SITE}{path}?{urlencode(asked)}", headers=headers, timeout=SECONDS)
        answer = got.json() if len(got.body) <= 1_000_000 else None
    except (HttpError, ValueError):
        raise NoAnswer("Keptvow can't be reached right now.") from None
    if got.status == 429:
        raise NoAnswer("Today's free Keptvow checks are used up here.")
    if got.status == 400 and isinstance(answer, dict):
        said = text(answer.get("error") or answer.get("advice"), 200)
        return {"go": "unknown", "advice": f"Keptvow can't check this. {said}".strip()}
    if got.status != 200 or not isinstance(answer, dict) or not isinstance(answer.get("go"), str):
        raise NoAnswer("Keptvow gave no clear answer right now.")
    return answer


def text(value: object, most: int) -> str:
    """One plain line: sellers write parts of what Keptvow repeats, so nothing may pass as a new paragraph."""
    if not isinstance(value, str):
        return ""
    line = " ".join("".join(c if c.isprintable() else " " for c in value).split())
    return line if len(line) <= most else line[: most - 1].rstrip() + "…"


def number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def money(usd: float) -> str:
    return f"${usd:,.2f}" if usd >= 0.01 and round(usd, 2) == round(usd, 6) else f"${usd:.6f}".rstrip("0").rstrip(".")


def sellers(answer: Mapping[str, object]) -> list[dict[str, object]]:
    """Up to three other sellers: the link, its price and Keptvow's advice. Never their own sales words."""
    instead = answer.get("instead")
    listed = instead.get("sellers") if isinstance(instead, Mapping) else instead
    out: list[dict[str, object]] = []
    for s in listed if isinstance(listed, list) else []:
        link = text(s.get("endpoint") or s.get("url"), 300) if isinstance(s, Mapping) else ""
        if link.startswith("https://") and " " not in link:
            price = number(s.get("price_usd"))
            said = text(s.get("advice"), 200)
            out.append({"url": link, **({} if price is None else {"price_usd": price}), **({"advice": said} if said else {})})
    return out[:3]


def reasons(option: Mapping[str, object]) -> list[str]:
    listed = option.get("reasons")
    return [said for r in (listed if isinstance(listed, list) else [])[:3] if (said := text(r, 400))]


def short(answer: Mapping[str, object]) -> dict[str, object]:
    """What the model gets from the tool: the answer without the sellers' own descriptions."""
    out: dict[str, object] = {"go": text(answer.get("go"), 40), "advice": text(answer.get("advice"), 700)}
    for name in ("max_usd", "amount_usd"):
        if (n := number(answer.get(name))) is not None:
            out[name] = n
    for name in ("url", "pay_to", "checked_at"):
        if said := text(answer.get(name), 300):
            out[name] = said
    listed = answer.get("options")
    options = [
        {
            **{k: text(o.get(k), 120) for k in ("verdict", "coin", "network", "pay_to") if o.get(k)},
            **{k: n for k in ("price_usd", "max_usd") if (n := number(o.get(k))) is not None},
            **({"reasons": why} if (why := reasons(o)) else {}),
        }
        for o in (listed if isinstance(listed, list) else [])[:8]
        if isinstance(o, Mapping)
    ]
    if options:
        out["options"] = options
    if others := sellers(answer):
        out["instead"] = others
    return out
