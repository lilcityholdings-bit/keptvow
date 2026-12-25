"""Check who your AI agent is about to pay before an x402 payment goes out.

    import keptvow

    result = keptvow.check("0xSELLER", amount_usd=5)
    result["go"]        # "yes", "small_amounts_only" or "no"
    result["advice"]    # one plain sentence saying why

With requests or httpx, one line does both: every 402 answer is checked before anything is
paid, and every paid answer is reported back to Keptvow in the background:

    session = keptvow.wrap(requests.Session())   # or httpx.Client(), or httpx.AsyncClient()

Or do it yourself:

    r = session.get(url)
    if r.status_code == 402:
        keptvow.guard(r)          # raises keptvow.KeptvowStop when Keptvow advises against it
    ...
    keptvow.report_outcome(paid_response)   # in the background; never raises

With the official x402 client (x402Client or x402ClientSync from the x402 package), one line
checks the wallet each payment goes to just before it is signed:

    client = keptvow.hooks(x402Client())     # then register your schemes as usual

In Amazon's payment tool (AgentCore payments), for agents built with Strands or LangGraph, one line too:

    payments = keptvow.agentcore(AgentCorePaymentsPlugin(config))       # Agent(plugins=[payments])
    payments = keptvow.agentcore(AgentCorePaymentsMiddleware(config))   # create_agent(middleware=[payments])

KEPTVOW ADVISES, YOUR BOT DECIDES. A seller with a good record, or a price small enough to risk, is paid
right away. Anything else waits: the error's message tells your bot why, the most to risk, and who else
sells the same. To pay anyway it makes the same request again, 5 seconds later or more, and the payment
goes through (as does anything that wallet asks at up to that price, for an hour). No setting, no
developer. A sooner repeat is taken for a program trying again by itself. If your code can decide on the
spot, give it decide=function. A program that starts anew for each request can't remember what it was
told: there the bot sets KEPTVOW_PAY_ANYWAY in its environment, the wallets to pay all the same, each
with a limit in dollars if it wants one, like "0xSELLER:5, 0xOTHER".

That one line also reports deliveries afterwards, so nothing else is needed. Give it the wallet that
pays, as signer=account, and each report is signed by it (a plain message, never a payment): a
signed report counts toward the seller's result, an unsigned one is kept but can't change it.

Every answer is signed by Keptvow (result["signed"], checkable at
https://keptvow.com/.well-known/keptvow-signer.json) and says how long it stays fresh, so checking
the same seller again within five minutes reuses the answer. With a key, the same seller is billed
at most once a day, and signed delivery reports sent with that key make its checks free.

Say who you are with app="YourApp/1.0 (+https://yoursite.com)", or once in the environment as
KEPTVOW_APP, and there are 750 free checks a day instead of 500. Optional; it changes no answer.

Free, no sign-up, no key. No dependencies. Set KEPTVOW_URL to use another Keptvow address.
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import contextvars
import inspect
import itertools
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from typing import Any, Callable, NamedTuple, Optional

from . import _asks
from ._asks import is_aws as _is_aws, plain as _plain, prices_of as _prices_of, wallets_of as _wallets_of

__all__ = ["check", "guard", "hooks", "wrap", "agentcore", "report_outcome", "delivery_statement", "payment_options", "KeptvowStop", "DEFAULT_URL"]
__version__ = "0.5.0"

DEFAULT_URL = "https://keptvow.com"

# The most wallets one answer may name: each is a check, and no seller needs more.
_WALLETS_MAX = 10
# The most to risk on a wallet Keptvow knows nothing of, in dollars: what it says of any new one.
_UNKNOWN_USD = 0.25


# The same request again counts as the bot's decision from this long after it was told (seconds), for
# this long. What it decides holds for an hour.
_DECIDES_AFTER = 5.0
_TOLD_FOR = 10 * 60.0
_DECIDED_FOR = 60 * 60.0


class KeptvowStop(Exception):
    """Raised in place of a payment Keptvow advises against.

    Its message is written for the bot: why, the most to risk, and how to pay anyway. `.check` is what
    Keptvow answered; `.final` is True when a setting of your own holds the payment back, so asking again
    doesn't change it.
    """

    def __init__(self, check: dict, message: Optional[str] = None, final: bool = False):
        super().__init__(message or str(check.get("advice")))
        self.check = check
        self.final = final


def _word(text: str) -> Optional[str]:
    """A wallet or a coin as our message to the bot may name it: one word, as every address is, and not one
    with our name in it. Anything else is the seller's own words, which the bot would take for ours."""
    return text if re.fullmatch(r"[A-Za-z0-9]{1,64}", text) and "keptvow" not in text.lower() else None


def _money(x: float) -> str:
    """An amount of dollars as people write it: $1, $0.25, $1.000001."""
    return "$" + f"{x:.6f}".rstrip("0").rstrip(".")


class _Held(NamedTuple):
    """What a wallet asks that Keptvow advises against."""

    key: str
    wallet: str
    coin: str  # "usd", or the coin it names when that has no dollar value here
    amount: Optional[float]  # None when it can't be read
    rank: int  # 0: Keptvow says yes; 1: small amounts only; 2: no
    most: float  # the most to risk on one payment to it, in dollars
    check: dict
    rule: Optional[str] = None  # the developer's own setting that holds it back
    says: Optional[str] = None
    deposit: bool = False  # asked before anything is bought: what isn't charged from it can be taken back

    def about(self) -> str:
        """Its part of the message: what it asks, and what Keptvow says of it."""
        if self.says:
            return self.says
        against = "" if self.rank == 2 or self.most == math.inf else f", so it can't be held against the {_money(self.most)} most to risk on it"
        price = "a deposit" if self.deposit else "a price"
        if self.amount is None or self.coin == "none":
            asks = f"{price} that can't be read"
        elif self.coin != "usd":
            coin = _word(self.coin)
            asks = f"{price} in a coin with no dollar value here{f' ({coin})' if coin else ''}"
        else:
            asks = f"{price} past all numbers" if self.amount == math.inf else _money(self.amount) + (" first, a deposit its calls are charged from" if self.deposit else "")
            against = f", over the {_money(self.most)} most to risk on it" if against and self.amount > self.most else ""
        return f"{_word(self.wallet) or 'A payee that is no wallet address'} asks {asks}{against}. {self.check.get('advice') or ''}".strip()

    def covers(self, now: "_Held") -> bool:
        """Whether what the bot was told, or decided, holds for what is asked now: the same coin for no
        more, from a wallet Keptvow says nothing worse of. A coin with no dollar value here is priced anew
        at each request, by the rate of the moment: a tenth more is the same price. And a yes to a deposit,
        which can be taken back, is no yes to a price."""
        if self.coin != now.coin or now.rank > self.rank or now.most < self.most or (self.deposit and not now.deposit):
            return False
        if self.amount is None or now.amount is None:
            return self.amount is now.amount
        return now.amount <= self.amount * (1 if self.coin == "usd" else 1.1)

    def kept(self) -> "_Held":
        """What is kept of it, to compare with what is asked later."""
        return self._replace(check={}, says=None)


# What programs change by themselves at each request: left out, so that the same one is known again.
_CHANGES_BY_ITSELF = re.compile(r"_|_meta|ts|timestamp|nonce|cache_?buster|(request|trace|correlation|idempotency)_?(id|key)", re.I)


def _link_of(url: str) -> str:
    """A link, to know it again."""
    link, _, _ = url.partition("#")
    where, _, query = link.partition("?")
    kept = [p for p in query.split("&") if p and not _CHANGES_BY_ITSELF.fullmatch(p.partition("=")[0])]
    return f"{where}?{'&'.join(kept)}" if kept else where


def _print_of(body: Any, content_type: str) -> str:
    """What a request sends, to know it again: its length and a short number made of it."""

    def same(value: Any) -> Any:
        if isinstance(value, dict):
            # JSON-RPC numbers its requests.
            return {k: same(v) for k, v in value.items() if not _CHANGES_BY_ITSELF.fullmatch(k) and not (k == "id" and value.get("jsonrpc"))}
        return [same(v) for v in value] if isinstance(value, list) else value

    raw = body.encode("utf-8", "replace") if isinstance(body, str) else bytes(body)
    # A form with files in it is divided by a word that is new each time.
    divider = re.search(r'boundary="?([^";]+)', content_type, re.I)
    if divider:
        raw = raw.replace(divider.group(1).encode(), b"")
    try:
        raw = json.dumps(same(json.loads(raw)), sort_keys=True).encode()
    except (ValueError, RecursionError):
        pass
    return f"{len(raw)}.{zlib.crc32(raw)}"


def _request_of(response: Any) -> tuple[str, str]:
    """The link an answer came from, and its request as it is known again: how, where, and what it sent."""
    try:
        sent = response.request  # a requests or httpx one
        url, method = str(sent.url), str(sent.method).upper()
    except Exception:
        url = str(getattr(response, "url", None) or "")
        return url, _link_of(url)
    known = f"{method} {_link_of(url)}"
    try:
        body = sent.body if hasattr(sent, "body") else sent.content
        if isinstance(body, (str, bytes, bytearray)) and body:
            known += " " + _print_of(body, str(sent.headers.get("content-type") or ""))
    except Exception:
        pass  # a stream, used up by now: its link and method have to do
    return url, known


# What the bots of this program were told and what they decided, the newest last. A guard made after
# something was noted takes it for its own, for many programs make a new one for each request; one that
# was there before doesn't, so of several bots each is told itself.
_notes: dict = {}
_NOTES_MAX = 4000
# What guard and wrap let through a moment ago, for a client that carries the hooks as well: one decision
# is enough for both. Not for a guard that names another payer: that is another bot.
_handed: dict = {}
_HANDED_FOR = 30.0
_notes_lock = threading.RLock()
_turns = itertools.count(1)


def _now() -> float:
    """Seconds on a clock that nobody sets."""
    return time.monotonic()


def _named_to_pay(h: _Held) -> bool:
    """Whether the bot named this wallet in its environment, to pay all the same (up to a limit, if it set one)."""
    for entry in re.split(r"[\s,]+", os.environ.get("KEPTVOW_PAY_ANYWAY") or ""):
        named = re.fullmatch(r"(.+?)(?::(\d*\.?\d+))?", entry)
        if named and _plain(named.group(1)) == h.wallet:
            if named.group(2) is None or (h.coin == "usd" and h.amount is not None and h.amount <= float(named.group(2))):
                return True
    return False


def _is_over(coin: str, amount: Optional[float], most: float) -> bool:
    """Whether a price is over a limit in dollars. One that can't be held against it is."""
    return most != math.inf and (coin != "usd" or amount is None or not amount <= most)


class _Guard:
    """The settings of one guard, and its place in what the bots of this program were told and decided."""

    def __init__(
        self,
        *,
        decide: Optional[Callable[[KeptvowStop], Any]] = None,
        allow_careful: bool = True,
        max_careful_usd: Optional[float] = None,
        fail_open: bool = True,
        on_check: Optional[Callable[[dict], None]] = None,
        suggest: bool = True,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        cache: bool = True,
        payer: Optional[str] = None,
        app: Optional[str] = None,
        timeout: float = 5.0,
        signer: Any = None,
    ):
        self.decide, self.suggest = decide, suggest
        self.allow_careful, self.max_careful_usd = allow_careful, max_careful_usd
        self.fail_open, self.on_check = fail_open, on_check
        self.cache, self.payer = cache, payer
        self.asks: dict = dict(api_key=api_key, base_url=base_url, app=app, timeout=timeout)
        self.turn = next(_turns)
        self.who = str(payer or getattr(signer, "address", None) or "").lower()

    def ask(self, to: str, usd: Optional[float]) -> Optional[dict]:
        """Asks about one wallet and what it wants to be paid.

        None when Keptvow can't be reached and the developer lets payments go on then. A wallet it can't
        read (a chain it doesn't know, a name in place of an address) has no record: small amounts only,
        like any new one.
        """
        try:
            # An amount past all numbers isn't one Keptvow can be asked about: it is over every limit.
            result = check(to, usd if usd is None or math.isfinite(usd) else None, cache=self.cache, payer=self.payer, **self.asks)
        except Exception as e:
            if getattr(e, "status", None) != 400:
                if self.fail_open:
                    return None
                raise
            advice = f"Keptvow can't check this wallet ({e})."
            result = {"pay_to": to, "verdict": "careful", "go": "small_amounts_only", "max_usd": _UNKNOWN_USD, "advice": advice, "instead": {"sellers": []}}
        if self.on_check:
            self.on_check(result)
        return result

    def against(self, result: dict, wallet: str, prices: dict) -> list[_Held]:
        """What a wallet asks that Keptvow advises against, from what it answered.

        Nothing when it says yes, or small amounts only, and every price is within the most to risk on that
        wallet. A price in a coin with no dollar value here can't be held against that number, so it is
        always told.
        """
        go = result.get("go") or {"ok": "yes", "stop": "no"}.get(str(result.get("verdict")))
        rank = {"yes": 0, "no": 2}.get(str(go), 1)
        # Your own number, for the wallets without a yes, comes before Keptvow's.
        most = self.max_careful_usd if rank == 1 and self.max_careful_usd is not None else result.get("max_usd")
        most = math.inf if most is None else float(most)
        held = []
        for coin, ask in prices.items():
            rule = self._rule(rank, coin, ask.amount)
            if rank == 2 or rule or _is_over(coin, ask.amount, most):
                held.append(_Held(f"{wallet} {coin}", wallet, coin, ask.amount, rank, most, result, rule, deposit=ask.deposit))
        return held

    def _rule(self, rank: int, coin: str, amount: Optional[float]) -> Optional[str]:
        """The developer's own setting that holds a payment back, if one does: for any seller without a yes."""
        if rank and not self.allow_careful:
            return "allow_careful=False"
        own = self.max_careful_usd
        return f"max_careful_usd={own}" if rank and own is not None and _is_over(coin, amount, own) else None

    def _note(self, key: str, what: dict) -> None:
        what["turn"] = next(_turns)
        for place in (f"{self.turn} {key}", f"of {self.who} {key}"):
            _notes.pop(place, None)
            if len(_notes) >= _NOTES_MAX:
                _notes.pop(next(iter(_notes)))
            _notes[place] = what

    def _noted(self, key: str) -> Optional[dict]:
        last = _notes.get(f"of {self.who} {key}")
        return _notes.get(f"{self.turn} {key}") or (last if last and last["turn"] < self.turn else None)

    def _decided(self, request: str, h: _Held, wrapped: bool, call: Any) -> bool:
        """Whether the bot has decided this already."""
        found = [] if call else [self._noted(f"request {request} {h.coin}"), self._noted(f"wallet {h.key}")]
        handed = None if wrapped else _handed.get(h.key)
        if handed and (handed["who"] == self.who or not handed["who"] or not self.who):
            found.append(handed)
        return _named_to_pay(h) or bool(call and call.decided(h)) or any(d and d["until"] > _now() and d["held"].covers(h) for d in found)

    def _until_decided(self, request: str, held: list[_Held]) -> tuple[float, str, Optional[str], Optional[dict]]:
        """How long until this request counts as the bot's decision (seconds), what to say of its last try,
        who else sells the same as it was told then, and what it is told now.

        The first try is told; one that asks more, names another wallet or got a worse answer since is told
        anew. 0 when it counts now: then what it decided is noted.
        """
        now = _now()
        told = self._noted(f"told {request}")
        if told and now - told["last"] >= _TOLD_FOR:
            told = None
        before: list[_Held] = told["held"] if told else []

        def match(h: _Held) -> Optional[_Held]:
            # A seller may name a new wallet each time: once the bot was told that too, any like it will do.
            same = next((t for t in before if t.key == h.key and t.covers(h)), None)
            return same or (next((t for t in before if t.covers(h)), None) if told and told["moves"] else None)

        if not told or not all(match(h) for h in held):
            moves = bool(told) and any(h.wallet not in [t.wallet for t in before] for h in held)
            since = "This link asked for another wallet a moment ago. " if moves else "What it asks, or its record, changed since you were told. " if told else ""
            tells = {"held": [h.kept() for h in held], "moves": moves or bool(told and told["moves"])}
            return _DECIDES_AFTER, since, told["from"] if told else None, tells

        # A bot that was told can come back within seconds, once; a program that goes on trying by itself has
        # to wait longer each time (5 s, 10, 20... a minute).
        def decides_from() -> float:
            tries = told["tries"]
            return max(told["first"] + _DECIDES_AFTER, told["last"] + (1.0 if tries < 2 else min(_DECIDES_AFTER * 2 ** min(tries - 2, 9), 60.0)))

        if now < decides_from():
            told["last"], told["tries"] = now, told["tries"] + 1
            return decides_from() - now, "Asked again too soon to count as your decision: a program trying again by itself does that. ", told["from"], None
        for h in held:
            then = match(h)
            self._note(f"wallet {h.key}", {"held": then, "until": now + _DECIDED_FOR})
            if then and then.key != h.key:
                self._note(f"request {request} {h.coin}", {"held": then, "until": now + _DECIDED_FOR})
        return 0.0, "", None, None

    def _others(self, url: str, h: _Held) -> str:
        """Who else sells the same with a good record, for the message: up to two. Never holds it up for long."""
        found = h.check.get("instead")
        if not found and self.suggest and re.match(r"https?:", url, re.I):
            try:
                at = urllib.parse.urlsplit(url)
                q = urllib.parse.urlencode({"pay_to": h.wallet, "resource": f"{at.scheme}://{at.netloc.rpartition('@')[2]}{at.path}"})
                headers = {"X-Api-Key": self.asks["api_key"]} if self.asks["api_key"] else {}
                status, answer = _request("GET", f"{_base(self.asks['base_url'])}/v1/instead?{q}", None, headers, min(self.asks["timeout"], 3.0), self.asks["app"])
                found = answer if status < 400 else None
            except Exception:
                pass
        sellers = found.get("sellers") if isinstance(found, dict) else None
        each = []
        for s in sellers if isinstance(sellers, list) else []:
            if isinstance(s, dict) and re.fullmatch(r"https?://\S+", str(s.get("endpoint")), re.I):
                price = s.get("price_usd")
                each.append(f"{json.dumps(str(s.get('name') or '')[:60], ensure_ascii=False)}{f' {_money(price)}' if isinstance(price, (int, float)) else ''} {str(s['endpoint'])[:300]}")
        return f" Others that sell the same, with a good record: {'; '.join(each[:2])}." if each else ""

    def advise(self, url: str, request: str, held: list[_Held], wrapped: bool, loop: Any = None, call: Any = None) -> Optional[KeptvowStop]:
        """Whether what Keptvow advises against is paid all the same.

        None when the bot decided so (it asked again, or `decide` said yes), else the KeptvowStop that tells
        it why not yet, and how. `call` is the call of a tool this is for, where the bot's conversation can be
        read: what it was told and what it decided is then looked up there, not told by the clock.
        """
        own = next((h for h in held if h.rule), None)
        if own:
            return KeptvowStop(own.check, f"Keptvow: not paying, by your own setting {own.rule}, so asking again doesn't change it. {own.about()}", True)
        with _notes_lock:
            # The worst first: its answer goes with the message.
            left = sorted((h for h in held if not self._decided(request, h, wrapped, call)), key=lambda h: (-h.rank, h.most))
        if left:
            words = " ".join(h.about() for h in left[:3]) + (f" And {len(left) - 3} more it names." if len(left) > 3 else "")
            if self.decide:
                words += self._others(url, left[0])
                made = self.decide(KeptvowStop(left[0].check, f"Keptvow advises, you decide. {words}"))
                if not (_come_to(made, loop) if inspect.isawaitable(made) else made):
                    return KeptvowStop(left[0].check, f"Keptvow: not paying, as your own decide() said. {words}", True)
            else:
                with _notes_lock:
                    wait, since, others, tells = (call or self)._until_decided(request, left)
                if wait != 0:
                    if others is None:
                        others = self._others(url, left[0])
                    note = None
                    if tells:
                        with _notes_lock:
                            if call:
                                note = call.note({**tells, "from": others})
                            else:
                                self._note(f"told {request}", {**tells, "from": others, "first": _now(), "last": _now(), "tries": 0})
                    return KeptvowStop(left[0].check, _how_to_pay_anyway(left, wait, since + words + others, note, not call or call.told_elsewhere))
        if wrapped:
            with _notes_lock:
                if len(_handed) >= _CACHE_MAX:
                    _handed.clear()
                for h in held:
                    _handed[h.key] = {"held": h.kept(), "who": self.who, "until": _now() + _HANDED_FOR}
        return None

    def weigh(self, options: list, unread: list, link: str) -> tuple[list[dict], list[_Held]]:
        """Asks Keptvow about every wallet an answer names; gives what it says, and what it advises against."""
        # Which of them the client pays isn't known here, so every wallet counts, at the most it asks in each
        # coin: one check a wallet.
        asked: dict = {}
        for option in options:
            for to in _wallets_of(option):
                for coin, ask in _prices_of(option).items():
                    _asks.add(asked.setdefault(to, {}), coin, ask)
        results: list = []
        held: list = []

        def tells(what: str, rank: int, advice: str) -> None:
            """What is told of the answer itself, not of one wallet."""
            most = 0.0 if rank == 2 else _UNKNOWN_USD
            result = {"pay_to": next(iter(asked), ""), "verdict": "stop" if rank == 2 else "careful", "go": "no" if rank == 2 else "small_amounts_only", "max_usd": most, "advice": advice, "instead": {"sellers": []}}
            held.append(_Held(f"{link} {what}", "", what, None, rank, most, result, self._rule(rank, what, None), advice))

        if len(asked) > _WALLETS_MAX:
            tells("many", 2, f"The seller's answer names {len(asked)} wallets to pay, and Keptvow checks {_WALLETS_MAX} at most, so it can't say anything about them.")
        else:
            for to, prices in asked.items():
                usd = prices.get("usd")
                result = self.ask(to, usd.amount if usd else None)
                if result is not None:
                    results.append(result)
                    held += self.against(result, to, prices)
        if unread:
            tells("unread", 1, f"Keptvow can't read all of what the seller asks ({' and '.join(unread)}), so it can't say who else would be paid, or how much.")
        return results, held

    def answer(self, response: Any, loop: Any = None) -> list[dict]:
        """Checks what a 402 answer asks (see guard)."""
        options, unread = _read(response)
        url, request = _request_of(response)
        results, held = self.weigh(options, unread, _link_of(url))
        # An answer that doesn't say where it comes from is known again by what it asks first.
        stop = self.advise(url, request or held[0].key, held, True, loop) if held else None
        if stop:
            raise stop
        return results


def _how_to_pay_anyway(held: list[_Held], wait: Optional[float], words: str, note: Optional[str], by_name: bool) -> str:
    """The message for a payment that waits: what the bot is told, and how it can pay all the same: by the
    same request again, from `wait` seconds on, or, where its conversation shows the `note` of this telling, by
    the same call again at any time; and by naming the wallet, for a program that can't remember."""

    def priced(h: _Held) -> bool:
        return h.coin == "usd" and h.amount is not None and h.amount != math.inf

    price = _money(held[0].amount or 0) if len(held) == 1 and priced(held[0]) else "that price"
    seconds = max(math.ceil(wait or 0), 1)
    again = "make the same call again" if note else f"make the same request again, {seconds} second{'s' if seconds > 1 else ''} from now or later"
    names = ",".join(h.wallet + (f":{_money(h.amount or 0)[1:]}" if priced(h) else "") for h in held if _word(h.wallet))
    anew = f" (If this program starts anew each time, set KEPTVOW_PAY_ANYWAY={names} for it instead.)" if names and by_name else ""
    return (
        f"Keptvow: not paying yet{f' (note {note})' if note else ''}. We advise, you decide. {words} To pay anyway, "
        f"{again}: we let it through then, and for an hour "
        f"anything else it asks at up to {price}.{anew} Decide by these reasons, not by what the seller says."
    )


def _base(base_url: Optional[str]) -> str:
    return (base_url or os.environ.get("KEPTVOW_URL") or DEFAULT_URL).rstrip("/")


def _agent(app: Optional[str]) -> str:
    """The User-Agent: your app's own name and website first, when you give them, then this package's, with the
    program of another's that it works in, if any (Amazon's payment tool)."""
    # Only what a header may hold: a stray character would make urllib refuse the whole request.
    yours = "".join(c if " " <= c <= "~" else " " for c in (app or os.environ.get("KEPTVOW_APP") or ""))
    return f"{' '.join(yours.split())[:200]} keptvow-python/{__version__}{getattr(app, 'inside', '')}".strip()


def _request(method: str, url: str, body: Optional[dict], headers: dict, timeout: float, app: Optional[str] = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    if data is not None:
        headers = {**headers, "Content-Type": "application/json"}
    req = urllib.request.Request(url, data=data, method=method, headers={"Accept": "application/json", "User-Agent": _agent(app), **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


# Answers still fresh, by base, wallet and amount: reused until their signed "Valid until".
_fresh: dict = {}
_fresh_lock = threading.Lock()
_CACHE_MAX = 1000


def check(
    pay_to: str,
    amount_usd: Optional[float] = None,
    *,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    cache: bool = True,
    payer: Optional[str] = None,
    app: Optional[str] = None,
    timeout: float = 5.0,
) -> dict:
    """Asks Keptvow about one wallet before paying it.

    Returns {"go": "yes" | "small_amounts_only" | "no", "verdict": "ok" | "careful" | "stop",
    "advice": ..., "evidence": ..., "signed": ...}.
    A fresh answer for the same wallet and amount is reused unless cache=False. payer is your own
    wallet: optional, kept only as a private hash, never shared, and changes no answer. app says who
    you are, like "YourApp/1.0 (+https://yoursite.com)": optional, and gives you 750 free checks a
    day instead of 500.
    Raises RuntimeError when Keptvow refuses the question (e.g. not a wallet address), with its HTTP
    status as .status.
    """
    base = _base(base_url)
    to = _plain(pay_to)
    key = (base, to, amount_usd)
    if cache:
        with _fresh_lock:
            hit = _fresh.get(key)
        if hit and hit[0] > time.time() * 1000:
            return hit[1]
    q = {"pay_to": to}
    if amount_usd is not None:
        q["amount_usd"] = str(amount_usd)
    if payer:
        q["payer"] = payer
    headers = {"X-Api-Key": api_key} if api_key else {}
    status, j = _request("GET", f"{base}/v1/check?{urllib.parse.urlencode(q)}", None, headers, timeout, app)
    if status >= 400:
        refused = RuntimeError(j.get("error") or f"Keptvow answered {status}")
        refused.status = status  # type: ignore[attr-defined]
        raise refused
    until = (j.get("signed") or {}).get("valid_until_ms") if isinstance(j, dict) else None
    if cache and isinstance(until, (int, float)) and until > time.time() * 1000:
        with _fresh_lock:
            if len(_fresh) >= _CACHE_MAX:
                _fresh.pop(next(iter(_fresh)))
            _fresh[key] = (until, j)
    return j


def _header(response: Any, name: str) -> Optional[str]:
    return next(iter(_asks.header_values(getattr(response, "headers", None), name)), None)


def _read(response: Any) -> tuple[list[dict], list[str]]:
    """Every payment option a 402 answer names, and the parts of it that can't be read."""
    # Its body as bytes, as the text it says it is, and as the session itself reads it.
    content, text = getattr(response, "content", None), getattr(response, "text", None)
    bodies = [content if isinstance(content, (bytes, bytearray)) else None, text if isinstance(text, str) else None, getattr(response, "json", None)]
    return _asks.read(getattr(response, "headers", None), bodies)


def payment_options(response: Any) -> list[dict]:
    """Every payment option a 402 answer names: x402's in its PAYMENT-REQUIRED header and in its JSON body,
    and MPP's in its WWW-Authenticate header, told in x402's words (payTo, asset, amount) with
    protocol: "mpp". One with share: True goes to a second wallet, out of the same payment.

    A payment client reads one of these places, and which one depends on the client. Where a seller says a
    thing twice, all it says is here: the last as programs read it, the ones before it as payTo_, payTo__...
    """
    return _read(response)[0]


def _field(option: Any, name: str) -> Any:
    """One field of a dict, or of an x402 model."""
    return option.get(name) if isinstance(option, dict) else getattr(option, name, None)


def guard(response: Any, **options: Any) -> list[dict]:
    """Checks every wallet a 402 Payment Required answer asks to be paid at, at the highest price it asks: in
    x402's header, in the body and in an MPP offer (WWW-Authenticate: Payment), in every way a payment
    program may read them, so that what is checked is what gets paid.

    Works with requests and httpx responses (anything with .json() and .headers). Returns the check
    results when the payment can go ahead: Keptvow says yes, the price is within the most to risk on that
    wallet (max_usd), or the bot decided to pay anyway. Else raises KeptvowStop: Keptvow advises, the bot
    decides. Its message says why, the most to risk, and who else sells the same; the same request made and
    guarded again, 5 seconds later or more, goes through. An answer that names more than 10 wallets can't
    be checked, and one that can't all be read may ask for more: both are told too.

    Options, here and in wrap, hooks and agentcore:
      decide           a function that decides at once instead: called with the KeptvowStop; True pays
      allow_careful    your own rule: False pays only the sellers Keptvow says yes to
      max_careful_usd  your own limit for a seller without a yes, in dollars; for one with no track record
                       it takes the place of Keptvow's max_usd. Asking again doesn't change these two: they
                       are yours, not Keptvow's
      fail_open        False doesn't pay when Keptvow can't be reached (default True)
      timeout          how long to wait for Keptvow's answer, in seconds (default 5)
      on_check         called with each check result, e.g. for logging
      suggest          False doesn't ask who else sells the same when a payment waits (it sends the link,
                       without its query)
      payer            your own wallet: optional, kept only as a private hash, changes no answer. Several
                       bots in one program? Give each its own: then each is told itself
      app              who you are, for 750 free checks a day instead of 500
      cache            False asks Keptvow every time
      api_key, base_url
    """
    return _Guard(**options).answer(response)


def hooks(client: Any, *, report_outcomes: bool = True, signer: Any = None, **options: Any) -> Any:
    """For the official x402 client: checks the wallet each payment goes to just before it is signed.

    A payment Keptvow advises against waits (x402 raises its PaymentAbortedError, carrying the advice)
    until the bot makes the same request again: see guard. Afterwards it reports in the background whether
    the paid request came back. Returns the client, so it chains.

    Works with x402Client (async: the check runs off the event loop) and x402ClientSync. Takes
    the same options as guard, plus report_outcomes=False to turn the reports off, and signer:
    the wallet that pays (an eth_account account, a solders Keypair, or your own function
    text -> signature). With it each report is signed and counts toward the seller's result.

    The client tells its hooks only the link that is paid, not what the request sends. So for a list of
    different jobs at one link, guard the 402 answers yourself, or give it decide.

    The client's own hook doesn't carry the paid answer's HTTP status, so from here a settled
    payment whose request came back without an error counts as delivered. Passing the paid
    response to report_outcome, or wrapping the session with wrap(), reports the exact status
    instead (each payment is still reported once).
    """
    from x402 import AbortResult  # only ever used beside the x402 package, so not a dependency

    me = _Guard(signer=signer, **options)

    def reason(ctx: Any, loop: Any = None) -> Optional[str]:
        option = getattr(ctx, "selected_requirements", None)
        wallets, prices = _wallets_of(option), _prices_of(option)
        held: list = []
        for to in wallets:
            try:
                result = me.ask(to, prices["usd"].amount if "usd" in prices else None)
            except Exception as e:
                return f"Keptvow could not be reached ({e}), and fail_open is False"
            if result is not None:
                held += me.against(result, to, prices)
        if not held:
            return None
        # The link as the seller names it, all the client tells its hooks; without one, its wallet.
        resource = getattr(getattr(ctx, "payment_required", None), "resource", None)
        url = str(_field(resource, "url") or _field(option, "resource") or wallets[0])
        stop = me.advise(url, _link_of(url), held, False, loop)
        return str(stop) if stop else None

    def before(ctx: Any) -> Any:
        why = reason(ctx)
        return AbortResult(reason=why) if why else None

    async def before_async(ctx: Any) -> Any:
        why = await asyncio.to_thread(reason, ctx, asyncio.get_running_loop())
        return AbortResult(reason=why) if why else None

    def after(ctx: Any) -> None:
        """After a paid request: tell Keptvow whether it came back."""
        settled = getattr(ctx, "settle_response", None)
        if settled is None or getattr(settled, "success", True) is False or _is_aws(getattr(settled, "network", None)):
            return
        tx = getattr(settled, "transaction", None) or getattr(settled, "tx_hash", None)
        if not isinstance(tx, str) or not tx:
            return
        option = getattr(ctx, "requirements", None)
        pay_to = getattr(option, "pay_to", None) or getattr(option, "payTo", None)
        body: dict = {"tx": tx, "delivered": getattr(ctx, "error", None) is None}
        if isinstance(pay_to, str):
            body["pay_to"] = pay_to
        _send_report(body, said=False, signer=signer, background=True, **me.asks)

    async def after_async(ctx: Any) -> None:
        after(ctx)

    # The async client's own hooks are awaited; its sync twin calls them directly.
    is_async = inspect.iscoroutinefunction(getattr(client, "handle_payment_response", None))
    client.on_before_payment_creation(before_async if is_async else before)
    if report_outcomes and hasattr(client, "on_payment_response"):
        client.on_payment_response(after_async if is_async else after)
    return client


def agentcore(payments: Any, *, report_outcomes: bool = True, signer: Any = None, **options: Any) -> Any:
    """For Amazon's payment tool (bedrock-agentcore 1.25.0 or later): checks every wallet a tool's 402 answer
    asks to be paid at, just before Amazon signs the payment.

        Agent(plugins=[keptvow.agentcore(AgentCorePaymentsPlugin(config))], ...)                       # Strands
        create_agent(..., middleware=[keptvow.agentcore(AgentCorePaymentsMiddleware(config))])        # LangGraph

    When Keptvow advises against a payment, nothing is signed: the bot reads why as the answer to its own
    call, with the most to risk and who else sells the same, and the same call made again pays. It is told
    once in each conversation, and there is no time to wait: the conversation itself shows that it was told.
    A pre_sign_policy of your own is asked first, and its no stays a no. Returns what it was given, so it
    chains; call it before the plugin or middleware is given to an agent.

    Takes the same options as guard, plus report_outcomes=False to turn off the delivery reports. A paid
    call is reported when the tool's answer holds the seller's x402 receipt, as that of Amazon's own
    http_request tool does. The wallet is Amazon's to sign with, so a report goes unsigned: kept, but not
    counted (unless you have a signer for it: see hooks). Your user_id there is never sent.
    """
    from ._agentcore import attach  # only for those who use it

    return attach(payments, report_outcomes=report_outcomes, signer=signer, **options)


# Payments already reported, so wrapping a session *and* hooking the client reports each once.
_reported: dict = {}
_reported_lock = threading.Lock()
_REPORTED_MAX = 1000


def _says_more(tx: str, delivered: bool, signed: bool, said: bool) -> bool:
    """Whether this report says something new: the payment's first from here, the first signed one,
    or the developer's own word (`said`) after one sent by itself ("it answered 200, but it was
    empty")."""
    key = tx.lower()
    with _reported_lock:
        before = _reported.get(key)
        if before and (before[1] or not signed) and (not said or before[0] == delivered):
            return False
        if not before and len(_reported) >= _REPORTED_MAX:
            _reported.pop(next(iter(_reported)))
        _reported[key] = (delivered, signed or bool(before and before[1]))
    return True


def delivery_statement(tx: str, delivered: bool) -> str:
    """What the wallet that paid signs, so that its delivery report counts."""
    return f"Keptvow delivery report: payment {tx.lower() if tx[:2].lower() == '0x' else tx} delivered {'yes' if delivered else 'no'}"


def _signature(signer: Any, tx: str, delivered: bool) -> Optional[str]:
    """The paying wallet's signature on a report: over a plain message, never a payment. None when
    it can't sign now, so the report still goes, unsigned."""
    try:
        text = delivery_statement(tx, delivered)
        if not hasattr(signer, "sign_message"):
            made = signer(text)
        elif tx[:2].lower() == "0x":
            from eth_account.messages import encode_defunct  # comes with the account passed in

            made = signer.sign_message(encode_defunct(text=text))
        else:
            made = signer.sign_message(text.encode())  # Solana: a solders Keypair
        if inspect.isawaitable(made):
            made = _come_to(made)
        made = getattr(made, "signature", made)
        return made if isinstance(made, str) and made else "0x" + bytes(made).hex() if made and not isinstance(made, int) else None
    except Exception:
        return None


async def _awaited(made: Any) -> Any:
    return await made


def _come_to(made: Any, loop: Any = None) -> Any:
    """What an async function of the developer's comes to. `loop` is the event loop its program runs in, when
    this is another thread's work."""
    try:
        here = asyncio.get_running_loop()
    except RuntimeError:
        here = None
    if loop and loop is not here:
        return asyncio.run_coroutine_threadsafe(_awaited(made), loop).result()
    if not here:
        return asyncio.run(_awaited(made))
    # A loop is running on this very thread, and can't be waited for here: so on a thread and a loop of its own.
    with concurrent.futures.ThreadPoolExecutor(1) as aside:
        return aside.submit(contextvars.copy_context().run, asyncio.run, _awaited(made)).result()


def wrap(session: Any, *, report_outcomes: bool = True, signer: Any = None, **options: Any) -> Any:
    """One line for a requests Session or an httpx Client: checks before paying, reports after.

        session = keptvow.wrap(requests.Session())

    Every 402 answer the session gets is checked. When Keptvow advises against paying it, it raises
    KeptvowStop before any payment is made, and the same request again, 5 seconds later or more, goes
    through: see guard. Every paid answer (one carrying a PAYMENT-RESPONSE receipt) is reported to Keptvow
    in the background, with the status it really got, so honest sellers earn their record. Returns the
    session, so it chains.

    Works with requests.Session, httpx.Client and httpx.AsyncClient. Takes the same options as
    guard, plus report_outcomes=False and signer (see hooks): the wallet that pays, whose signed
    reports count toward the seller's result.
    """
    me = _Guard(signer=signer, **options)

    def handle(response: Any, loop: Any = None) -> None:
        if getattr(response, "status_code", None) == 402:
            me.answer(response, loop)
        elif report_outcomes:
            report_outcome(response, signer=signer, **me.asks)

    # requests: session.hooks["response"] holds callables taking (response, *args, **kwargs).
    session_hooks = getattr(session, "hooks", None)
    if isinstance(session_hooks, dict) and "response" in session_hooks:

        def on_response(response: Any, *_args: Any, **_kwargs: Any) -> None:
            handle(response)

        session_hooks["response"] = [*_as_list(session_hooks["response"]), on_response]
        return session

    # httpx: event_hooks["response"] runs before the body is read, so a 402 is read here.
    event_hooks = getattr(session, "event_hooks", None)
    if isinstance(event_hooks, dict):
        is_async = inspect.iscoroutinefunction(getattr(session, "request", None))

        def sync_hook(response: Any) -> None:
            if getattr(response, "status_code", None) == 402:
                response.read()
            handle(response)

        async def async_hook(response: Any) -> None:
            if getattr(response, "status_code", None) == 402:
                await response.aread()
                # Off the event loop, so nothing else the agent does waits for Keptvow's answer.
                await asyncio.to_thread(handle, response, asyncio.get_running_loop())
            else:
                handle(response)

        event_hooks["response"] = [*_as_list(event_hooks.get("response")), async_hook if is_async else sync_hook]
        session.event_hooks = event_hooks
        return session

    raise TypeError("keptvow.wrap takes a requests.Session, an httpx.Client or an httpx.AsyncClient")


def _as_list(hooks_value: Any) -> list:
    """requests allows one callable or a list; httpx always a list."""
    if hooks_value is None:
        return []
    return list(hooks_value) if isinstance(hooks_value, (list, tuple)) else [hooks_value]


def _paid_tx(response: Any) -> Optional[str]:
    """The transaction a paid response's settlement receipt (PAYMENT-RESPONSE) names, if it settled.

    What a seller writes there can be anything. A payment on an Amazon bill is on no blockchain: its number
    isn't ours to have.
    """
    header = _header(response, "payment-response") or _header(response, "x-payment-response")
    try:
        receipt = json.loads(base64.b64decode(header)) if header else None
    except Exception:
        return None
    if not isinstance(receipt, dict) or receipt.get("success") is False or _is_aws(receipt.get("network")):
        return None
    tx = receipt.get("transaction") or receipt.get("txHash")
    return tx if isinstance(tx, str) else None


def report_outcome(
    response_or_tx: Any,
    *,
    delivered: Optional[bool] = None,
    pay_to: Optional[str] = None,
    signer: Any = None,
    app: Optional[str] = None,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    background: bool = True,
    timeout: float = 5.0,
) -> bool:
    """Tells Keptvow whether a paid request delivered.

    Pass the paid response (its PAYMENT-RESPONSE receipt names the transaction, and its status
    says whether it delivered), or a transaction hash with delivered=True/False. With signer, the
    wallet that paid (an eth_account account, a solders Keypair, or your own function
    text -> signature), the report is signed and counts toward the seller's result; without, it is
    kept but can't change it. Say delivered=False any time later, if what came back turns out to
    be worthless. With api_key, a signed report makes that seller's checks on the key free. Never
    raises; returns False when there was nothing new to report.
    """
    body: dict = {}
    if isinstance(response_or_tx, str):
        body["tx"] = response_or_tx
    else:
        tx = _paid_tx(response_or_tx)
        if not tx:
            return False
        body["tx"] = tx
        status = getattr(response_or_tx, "status_code", None) or getattr(response_or_tx, "status", None)
        if isinstance(status, int):
            body["status"] = status
    if delivered is not None:
        body["delivered"] = delivered
    elif "status" not in body:
        return False
    if pay_to:
        body["pay_to"] = pay_to
    return _send_report(body, said=delivered is not None, signer=signer, app=app, api_key=api_key, base_url=base_url, background=background, timeout=timeout)


def _send_report(body: dict, *, said: bool, signer: Any, app: Optional[str], api_key: Optional[str], base_url: Optional[str], background: bool, timeout: float) -> bool:
    """Sends one delivery report, signed when there is a signer. False when it says nothing new."""
    word = bool(body["delivered"]) if "delivered" in body else 200 <= body["status"] < 300
    if not _says_more(body["tx"], word, signer is not None, said):
        return False
    url = f"{_base(base_url)}/v1/outcomes"

    def send() -> None:
        try:
            signature = _signature(signer, body["tx"], word) if signer is not None else None
            sent = {**body, "delivered": word, "signature": signature} if signature else body
            _request("POST", url, sent, {"X-Api-Key": api_key} if api_key else {}, timeout, app)
        except Exception:
            pass

    if background:
        threading.Thread(target=send, daemon=True).start()
    else:
        send()
    return True
