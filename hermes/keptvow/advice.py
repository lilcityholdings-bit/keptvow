"""What to do with an answer, and what the model was already told."""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import NamedTuple

from . import client

KEEP_SECONDS = 1800.0
KEEP_CALLS = 1000
_LINK_NAMES = ("url", "uri", "endpoint", "endpoint_url", "resource", "link", "href")
_NOT_THE_LINK = {"headers", "body", "json", "data", "input"}


def matches(name: str, tools: Iterable[str]) -> bool:
    return any(name == t or fnmatchcase(name, t) for t in tools)


def find_link(args: Mapping[str, object]) -> tuple[str, str]:
    """The link a paying call names, and its method. An empty link when there is none, or more than one."""
    method = args.get("method")
    method = "POST" if isinstance(method, str) and method.strip().upper() == "POST" else "GET"
    for name in _LINK_NAMES:
        value = args.get(name)
        if isinstance(value, str) and client.bare(value):
            return value.strip(), method
    found: list[str] = []
    for name, value in args.items():
        if str(name).lower() not in _NOT_THE_LINK:
            for word in value if isinstance(value, (list, tuple)) else [value]:
                if isinstance(word, str) and client.bare(word):
                    found.append(word.strip())
    return (found[0] if len(set(found)) == 1 else ""), method


@dataclass(frozen=True)
class Advice:
    go: str
    why: str
    price: float | None = None
    most: float | None = None
    wallets: frozenset[str] = frozenset()
    others: tuple[str, ...] = ()
    fine: bool = False
    is_silent: bool = False

    @classmethod
    def unread(cls, why: str) -> Advice:
        return cls("unknown", why)

    @classmethod
    def silent(cls, why: str) -> Advice:
        return cls("unknown", why, is_silent=True)

    @classmethod
    def of(cls, answer: Mapping[str, object]) -> Advice:
        go = client.text(answer.get("go"), 40)
        why = client.text(answer.get("advice"), 600)
        listed = answer.get("options")
        options = [o for o in listed if isinstance(o, Mapping)] if isinstance(listed, list) else []
        prices = [p for o in options if (p := client.number(o.get("price_usd"))) is not None]
        # The paying tool picks which of the seller's ways to pay it uses, so each one has to be fine.
        bad = [o for o in options if not _fine(o)]
        fine = go in ("yes", "small_amounts_only") and bool(options) and not bad
        if go == "yes" and bad:
            why += f" But it also takes payment another way that Keptvow would not use: {client.text(bad[0].get('network'), 40) or 'unnamed'}, to {client.text(bad[0].get('pay_to'), 100) or 'no wallet'}."
        elif bad and (said := client.reasons(bad[0])) and said[0] not in why:
            why += f" {said[0]}"
        elif go == "nothing_to_pay":
            why += " If this call does ask for money, it is unchecked. For a free page, use an ordinary web tool."
        return cls(
            go=go,
            why=why or "Keptvow gave no reason.",
            price=max(prices, default=None),
            most=client.number(answer.get("max_usd")),
            wallets=frozenset(client.text(o.get("pay_to"), 120).lower() for o in options),
            others=tuple(
                f"{s['url']} ({client.money(float(str(s['price_usd'])))})" if "price_usd" in s else str(s["url"])
                for s in client.sellers(answer)
            ),
            fine=fine,
        )

    def text(self, others: bool = True) -> str:
        said = [self.why]
        if self.price is not None and self.most is not None and self.price > self.most:
            said.append(f"It asks {client.money(self.price)}; the most Keptvow would risk here is {client.money(self.most)}.")
        elif self.price is not None:
            said.append(f"It asks {client.money(self.price)}.")
        if others and self.others:
            said.append(f"Other sellers Keptvow found: {', '.join(self.others)}.")
        return " ".join(said)

    def worse_than(self, before: Advice) -> bool:
        """The seller changed since the model was told: a new wallet, a higher price, or harder advice."""
        rank = {"yes": 0, "small_amounts_only": 1, "nothing_to_pay": 1, "unknown": 1}
        return (
            rank.get(self.go, 2) > rank.get(before.go, 2)
            or self.is_silent != before.is_silent
            or not self.wallets <= before.wallets
            or (self.price is not None and (before.price is None or self.price > before.price))
        )

    def rule(self, *what: str) -> str:
        """What an "always" answer covers: this tool and link, at this price, to these wallets, with this advice."""
        told = "\n".join([*what, self.go, str(self.price), *sorted(self.wallets)])
        return "keptvow:" + hashlib.sha256(told.encode()).hexdigest()[:24]


def _fine(option: Mapping[str, object]) -> bool:
    verdict, price, most = option.get("verdict"), client.number(option.get("price_usd")), client.number(option.get("max_usd"))
    if verdict not in ("pay", "ok", "careful") or not option.get("pay_to"):
        return False
    if price is None or most is None:
        return verdict != "careful" and most is None
    return price <= most


class Held(NamedTuple):
    key: tuple[str, str, str]
    batch: str
    call_id: str
    advice: Advice


class Memory:
    """Which calls the model was told about, in this process only. Nothing is written to disk."""

    def __init__(self) -> None:
        self._held: dict[tuple[str, str, str], tuple[float, Held]] = {}
        self._lock = threading.Lock()

    def told(self, now: Held) -> bool:
        """True when the model made this call before, was told why it was held, and nothing got worse since."""
        with self._lock:
            at, before = self._held.get(now.key, (0.0, now))
            again = (
                now.key in self._held
                and time.monotonic() - at < KEEP_SECONDS
                and not (now.batch and now.batch == before.batch)
                and not (now.call_id and now.call_id == before.call_id)
                and not now.advice.worse_than(before.advice)
            )
            if not again:
                self._held.pop(now.key, None)
                while len(self._held) >= KEEP_CALLS:
                    self._held.pop(next(iter(self._held)))
                self._held[now.key] = (time.monotonic(), now)
            return again
