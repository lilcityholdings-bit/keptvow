"""What a 402 Payment Required answer asks for, read in every way a program that pays may read it.

A seller can write an answer that two programs read differently, to show Keptvow one wallet or price and
have a payment client pay another. So nothing here picks a reading: every wallet any of them finds is
checked, at the most any of them is asked for, and what none of them can read is told.
"""

from __future__ import annotations

import base64
import inspect
import json
import math
import re
from typing import Any, Iterable, NamedTuple, Optional

# Dollar coins (USDC, USDT, DAI and the like) on the chains Keptvow reads and those x402's own client
# pays on, test networks included, by the decimals their amounts are written in: 10000 units of one
# with 6 are a cent. A server test keeps this the same as the coins Keptvow itself knows.
_DOLLAR_COINS = (
    (6, """
        0x833589fcd6edb6e08f4c7c32d4f71b54bda02913 0xfde4c96c8593536e31f229ea8f37b2ada2699bb2
        0xd9aaec86b65d86f6a7b5b1b0c42ffa531710b6ca 0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48
        0xdac17f958d2ee523a2206206994597c13d831ec7 0xaf88d065e77c8cc2239327c5edb3a432268e5831
        0xff970a61a04b1ca14834a43f5de4533ebddb5cc8 0xfd086bc7cd5c481dcc9c85ebe478a1c0b69fcbb9
        0x0b2c639c533813f4aa9d7837caf62653d097ff85 0x7f5c764cbc14f9669b88837ca1490cca17c31607
        0x94b008aa00579c1307b0ef2c499ad98a8ce58e58 0x3c499c542cef5e3811e1192ce70d8cc03d5c3359
        0x2791bca1f2de4661ed88a30c99a7a9449aa84174 0xc2132d05d31c914a87c6611c10748aeb04b58e8f
        0xb97ef9ef8734c71904d8002f8b6bc66dd9c48a6e 0x9702230a8ea53601f5cd2dc00fdbc13d4df4a8c7
        0xceba9300f2b948710d2653dd7b07f33a8b32118c 0x48065fbbe25f71c9282ddf5e1cd6d6a887483d5e
        0x2a22f9c3b484c3629090feed35f17ff8f88f76f0 0xddafbb505ad214d7b80b1f830fccc89b60fb7a83
        0x176211869ca2b568f2a7d4ee941e073a821ee1ff 0xa219439258ca9da29e9cc4ce5596924745e12b93
        0x06efdbff2a14a7c8e15944d1f4a48f9f95f663a4 0xf55bec9cafdbe8730f096aa55dad6d22d44099df
        0x09bc4e0d864854c6afb6eb9a9cdf58ac190d0df9 0x201eba5cc46d216ce6dc03f6a759e8e766e956ae
        0x84a71ccd554cc1b02749b35d22f684cc8ec987e1 0x0709f39376deee2a2dfc94a58edeb2eb9df012bd
        0x1e4a5963abfd975d8c9021ce480b42188849d41d 0x74b7f16337b8972027f6196a17a631ac6de26d22
        0xba9986d2381edf1da03b0b9c1f8b00dc4aacc369 0x07d83526730c7438048d55a4fc0b850e2aab6f0b
        0x2def195713cf4a606b49d07e520e22c17899a736 0xea32a96608495e54156ae48931a7c20f0dcc1a21
        0xbb06dca3ae6887fabf931640f67cab3e3a16f4dc 0x754704bc059f8c67012fed69bc8a327a5aafb603
        0xe15fc38f6d8c56af07bbcbe3baf5708a2bf42392 0x79a02482a880bce3f13e09da970dc34db4cd24d1
        0x2d270e6886d130d724215a266106e6832161eaed 0xb88339cb7199b77e23db6e890353e22632ba630f
        0x3600000000000000000000000000000000000000 0x20c0000000000000000000000000000000000000
        0x20c0000000000000000000006a37da5c996874be 0x20c000000000000000000000b9537d11c60e8b50
        0x5fc5360d0400a0fd4f2af552add042d716f1d168 0x036cbd53842c5426634e7929541ec2318f3dcf7e
        0x1c7d4b196cb0c7b01d743fbc6116a902379c7238 0x5425890298aed601595a70ab815c96711a31bc65
        0x534b2f3a21130d7a60830c2df862319e593943a3 0x779ded0c9e1022225f8e0630b35a9b54be713736
        0x78cf24370174180738c5b8e352b6d14c83a6c9a9 0x41e94eb019c0762f9bfcf9fb1e58725bfb0e7582
        0x75faf114eafb1bdbe2f0316df893fd58ce46aa4d 0x33ad9e4bd16b69b5bfded37d8b5d9ff9aba014fb
        0x9cb8142aebbcdc60af7c97af897a67a8f3ca71c2 0x401ecb1d350407f13ba348573e5630b83638e30d
        0xfa2958cb79b0491cc627c1557f441ef849ca8eb1 0xb5ab69f7bbada22b28e79c8ffaece55ef1c771d4
        0xa5b8bf902b2844da17d4506cc827f7f1681735e7 0xe7cd86e13ac4309349f30b3435a9d337750fc82d
        0xd2ab3c9a02dbbab236bfec45d1d755df4267f771 0x01c5c0122039549ad1493b8220cabedd739bc44e
        0x4fcf1784b31630811181f670aea7a7bef803eaed 0xa00c59ff5a080d2b954d0c75e46e22a0c371235a
        0x0c382e685bbeefe5d3d9c29e29e341fee8e84c5d 0xad11a8beb98bbf61dbb1aa0f6d6f2ecd87b35afa
        0xd47971c7f5b1067d25cd45d30b2c9eb60de96443 0x66145f38cbac35ca6f1dfb4914df98f1614aea88
        0x5fd84259d66cd46123540766be93dfe6d43130d7 0x078d782b760474a361dda0af3839290b0ef57ad6
        0x29219dd400f2bf60e5a23d13be72b486d4038894 0xd996633a415985dbd7d6d12f4a4343e31f5037cf
        0x222365ef19f7947e5484218551b56bb3965aa7af 0x85889c8c714505e0c94b30fcfcf64fe3ac8fcb20
        0x16e43840d8d79896a389a3de85ab0b0210c05685 EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v
        Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB 4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU
    """),
    (18, """
        0x50c5725949a6f0c72e6c4a641f24049a917db0cb 0x820c137fa70c8691f0e44dc420a5e53c168921dc
        0x5d3a1ff2b6bab83b63cd9ad0787074081a52ef34 0x6b175474e89094c44da98b954eedeac495271d0f
        0xdc035d45d973e3ec169d2276ddab16f1e407384f 0x4c9edd5852cd905f086c759e8383e09bff1e68b3
        0xda10009cbd5d07dd0cecc66161fc93d7c9000da1 0x8f3cf7ad23cd3cadbd9735aff958023239c6a063
        0x55d398326f99059ff775485246999027b3197955 0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d
        0x1af3f329e8be154074d8769d1ffa4ee058b1dbc3 0x4af15ec2a0bd43db75dd04e62faa3b8ef36b00d5
        0xca77eb3fefe3725dc33bccb54edefc3d9f764f97 0xfafddbb3fc7688494971a79cc65dca3ef82079e7
        0xd74f5255d557944cf7dd0e45ff521520002d5748 0xdd468a1ddc392dcdbef6db6e34e89aa338f9f186
        0x118917a40faf1cd7a13db0ef56c86de7973ac503
    """),
)
DOLLARS = {coin: decimals for decimals, coins in _DOLLAR_COINS for coin in coins.split()}

# The headers of one name that are read, when several come as one with commas between. No seller needs more.
_HEADERS_MAX = 8
# How often one name in a JSON object may say something new. More than ten wallets are told as that.
_AGAIN_MAX = 12


class Ask(NamedTuple):
    """What a wallet asks for in one coin."""

    amount: Optional[float]  # dollars, or units of a coin with no dollar value here; None when it can't be read
    deposit: bool = False  # it is put down first: calls are charged from it, and the rest can be taken back

    def and_(self, other: "Ask") -> "Ask":
        """The two together: one that can't be read counts before any other, then the larger."""
        if self.amount is None or other.amount is None:
            return self if self.amount is None else other
        return max(self, other, key=lambda a: (a.amount, not a.deposit))


def add(prices: dict, coin: str, ask: Ask) -> None:
    """Adds one ask to a wallet's, by coin."""
    prices[coin] = prices[coin].and_(ask) if coin in prices else ask


def plain(address: Any) -> str:
    """An address as Keptvow writes it: a 0x one in small letters, any other as it is (a Solana one's case matters)."""
    a = str(address).strip()
    bare = re.fullmatch(r"(?:0[xX])?([0-9a-fA-F]{40})", a)
    return "0x" + bare.group(1).lower() if bare else a


# What payment clients' own models call the things read here.
_ATTRIBUTES = ("payTo", "pay_to", "maxAmountRequired", "max_amount_required", "amount", "asset", "scheme", "network", "extra")


def fields(said: Any) -> dict:
    """Everything a payment option says, by name in small letters: a dict's, or an x402 model's.

    payTo, pay_to and PAYTO are one name: some programs take any of them. null says nothing.
    """
    given = said if isinstance(said, dict) else {a: getattr(said, a, None) for a in _ATTRIBUTES}
    found: dict = {}
    for name, value in given.items():
        if value is not None:
            found.setdefault(str(name).replace("_", "").replace("-", "").casefold(), []).append(value)
    return found


def _is_wallet(text: Any) -> bool:
    """Whether a text has the form of a wallet's address: Ethereum's kind or Solana's."""
    return isinstance(text, str) and bool(re.fullmatch(r"0x[0-9a-f]{40}|[1-9A-HJ-NP-Za-km-z]{32,44}", plain(text)))


def is_aws(network: Any) -> bool:
    """Whether a network is Amazon's ("aws:base"): what is asked there goes on the payer's Amazon (AWS) bill."""
    return str(network).strip().casefold().startswith("aws:")


def wallets_of(option: Any) -> list[str]:
    """The wallets a payment option names: one, unless it says two things at once."""
    said = fields(option)
    own = [plain(w) for w in said.get("payto", [])]
    if own:
        # Some sellers add it in the word of a second kind of program.
        own += [plain(w) for w in said.get("recipient", []) if _is_wallet(w)]
    networks = said.get("network", [])
    if networks and all(is_aws(n) for n in networks):
        # An Amazon bill pays no wallet: sellers there write a mark in its place. What may be an address still counts.
        own = [w for w in own if re.search(r"[A-Za-z0-9]{32}", w)]
    return [w for w in dict.fromkeys(own) if w]


def _number(value: Any) -> Optional[float]:
    """An amount as payment clients read it; None when none can."""
    for read in (int, lambda v: int(str(v), 0), float):
        try:
            number = float(read(value))
        except OverflowError:
            return math.inf
        except (TypeError, ValueError):
            continue
        return number if number >= 0 else None
    return None


def prices_of(option: Any) -> dict:
    """What a payment option asks, an `Ask` by coin: "usd" when that is a dollar coin Keptvow knows, else the
    coin it names ("none" when it names none).

    x402's first version calls the price maxAmountRequired, the second amount, and a client pays the one its
    version names: the larger counts, so a seller can't show one and charge the other. Where calls are
    charged from a deposit, the deposit counts: it is what leaves the wallet. An MPP session suggests one. In
    x402's "batch-settlement" the seller names it, or its own clients put down five times the price; they
    take no notice of one that is less than the price. (The newest of them put down $5 at most, unless a
    developer allows more; older ones, whatever is named.)
    """
    said = fields(option)
    amounts = [_number(n) for n in said.get("maxamountrequired", []) + said.get("amount", [])]
    amount = None if None in amounts else max(amounts, default=None)
    by_deposit = any(str(s).strip().casefold() == "batch-settlement" for s in said.get("scheme", []))
    named = said.get("suggesteddeposit", []) + [d for e in said.get("extra", []) if by_deposit and isinstance(e, dict) for d in fields(e).get("mindeposit", [])]
    put_down = [_number(d) for d in named]
    ask = Ask(amount)
    if amount is not None and None in put_down:
        ask = Ask(None, True)
    elif amount is not None and put_down and max(put_down) >= amount:
        ask = Ask(max(put_down), True)
    elif amount is not None and by_deposit:
        ask = Ask(amount * 5, True)
    prices: dict = {}
    for coin in [plain(a) for a in said.get("asset", [])] or [""]:
        decimals = DOLLARS.get(coin)
        if decimals is None or ask.amount is None:
            add(prices, coin or "none" if decimals is None else "usd", ask)
        else:
            add(prices, "usd", Ask(ask.amount / 10**decimals, ask.deposit))
    return prices


def _both(pairs: Iterable) -> dict:
    """A JSON object that says one name twice keeps both: the last one as Python's own reader does, the ones
    before it as name_, name__ and so on, which `fields` takes for the same name."""
    kept: dict = {}
    again: dict = {}
    for name, value in pairs:
        if name in kept and kept[name] != value:
            again[name] = min(again.get(name, 0) + 1, _AGAIN_MAX)
            kept[name + "_" * again[name]] = kept[name]
        kept[name] = value
    return kept


def _loads(text: Any) -> Any:
    """JSON as payment programs read it, whatever its alphabet."""
    if not isinstance(text, str):
        try:
            return json.loads(text, object_pairs_hook=_both)
        except UnicodeDecodeError:
            text = bytes(text).decode("utf-8", "replace")
    return json.loads(text.lstrip("\ufeff"), object_pairs_hook=_both)


def _decoded(text: str) -> list[bytes]:
    """Every text that programs read in a base64 one.

    Plain base64 reads one way. With something else in it, that depends on the program: some take "-" and
    "_" for two of base64's letters and some skip them, and at a "=" in the middle some stop, some stop when
    it completes a group of four letters (Python up to 3.12), some after two letters of one (Ruby), and
    others go on (Python from 3.13). On December 24, 2026, 62 readers in seven languages were given 12,019
    such texts: each read every one of them in the same one of these eight ways, or refused it. What the very
    Python this runs on reads is among them in any case.
    """
    found: dict = {}
    for letters in dict.fromkeys([re.sub("[-_]", "", text), text.replace("-", "+").replace("_", "/")]):
        letters = re.sub(r"[^A-Za-z0-9+/=]", "", letters)
        own, at = letters.replace("=", ""), 0
        ends: dict = {"never": len(own)}
        for run in re.findall(r"=+|[^=]+", letters):
            if run[0] != "=":
                at += len(run)
                continue
            ends.setdefault("at any", at)
            if at % 4 >= 2:
                ends.setdefault("after two", at)
                if at % 4 + len(run) >= 4:
                    ends.setdefault("group", at)
        for end in set(ends.values()):
            part = own[: end - (end % 4 == 1)]
            found[base64.b64decode(part + "=" * (-len(part) % 4))] = None
    raw = text.encode("utf-8", "replace")
    for read in (base64.b64decode, base64.urlsafe_b64decode):
        for padded in (raw, raw + b"=" * (-len(raw) % 4)):
            try:
                found[read(padded)] = None
            except ValueError:
                pass
    return list(found)


def header_values(headers: Any, name: str) -> list[str]:
    """Everything the headers of an answer say under a name, in whatever letters it is written there."""

    def text(value: Any) -> str:
        return value.decode("latin-1") if isinstance(value, bytes) else str(value)

    found: list = []
    for pair in headers.items() if hasattr(headers, "items") else headers or ():
        try:
            key, value = pair
        except (TypeError, ValueError):
            continue
        if text(key).strip().casefold() == name:
            found += [text(v) for v in (value if isinstance(value, (list, tuple)) else [value]) if v is not None]
    return found


# In a WWW-Authenticate header: a name with what it says, in quotes or without; a scheme's name; or a text in
# quotes with no name.
_WORDS = re.compile(r"""([^\s=,"]+)(?:\s*=\s*(?:"((?:[^"\\]|\\.)*)"?|([^\s,"]*)))?|"(?:[^"\\]|\\.)*"?""", re.S)


def _challenges(header: str) -> list[dict]:
    """The Payment challenges (MPP's) in a WWW-Authenticate header: all that each says, by name."""
    found: list = []
    ours: Optional[dict] = None
    for m in _WORDS.finditer(header):
        name, quoted, bare = m.groups()
        if name is None:
            continue
        if quoted is None and bare is None:
            # Not a thing it says but the name of a scheme, whose challenge begins.
            ours = {} if name.casefold() == "payment" else None
            if ours is not None:
                found.append(ours)
        elif ours is not None:
            ours.setdefault(name.casefold(), []).append(bare if quoted is None else re.sub(r"\\(.)", r"\1", quoted, flags=re.S))
    # A simpler reader may find one where there is none, in the quotes of another thing.
    taken = {r for c in found for r in c.get("request", [])}
    stray = [r for r in re.findall(r"request\s*=\s*[\"']?([^\s,\"'\\]+)", header, re.I) if r not in taken]
    return [*found, {"request": stray, "stray": [True]}] if found and stray else found


def _by_mpp(challenge: dict) -> tuple[list[dict], bool]:
    """The ways to pay a Payment challenge offers, in x402's words, and whether that is all there is to it."""
    options: list = []
    methods = {m.strip().casefold() for m in challenge.get("method", [])}
    # A card payment names no wallet: there is nothing for Keptvow to check.
    by_card = bool(methods) and methods <= {"stripe", "card"}
    # A subscription takes its price again and again, and that isn't weighed here.
    whole = {i.strip().casefold() for i in challenge.get("intent", [])} <= {"", "charge", "session"}
    for request in challenge.get("request", []) or [""]:
        read = False
        for text in _decoded(request):
            try:
                asks = _loads(text)
            except Exception:
                continue
            if not isinstance(asks, dict):
                continue
            read = True
            said = fields(asks)
            details = [d for d in said.get("methoddetails", []) if isinstance(d, dict)]
            shares = [s for d in details for list_ in fields(d).get("splits", []) for s in (list_ if isinstance(list_, list) else [list_])]
            for way in [asks, *shares]:
                own = fields(way) if isinstance(way, dict) else {}
                paid = [w for w in own.get("recipient", []) if isinstance(w, str) and w.strip() and (_is_wallet(w) or not by_card)]
                whole = whole and (by_card or bool(paid))
                if paid:
                    network = [f"eip155:{c}" for d in details for c in fields(d).get("chainid", [])] or [n for d in details for n in fields(d).get("network", [])]
                    option = [("protocol", "mpp"), *(("method", m) for m in sorted(methods)), *(("network", n) for n in network[:1])]
                    option += [("payTo", w) for w in paid] + [("asset", c) for c in said.get("currency", [])] + [("amount", a) for a in own.get("amount", [])]
                    option += [("suggestedDeposit", d) for d in said.get("suggesteddeposit", [])] if way is asks else [("share", True)]
                    options.append(_both(option))
        whole = whole and read
    # What was found in another thing's quotes counts when it can be read, and is nothing when it can't.
    return options, whole or "stray" in challenge


def _begins_an_object(body: Any) -> bool:
    """Whether a body looks like JSON that asks for something, not like a page for people."""
    text = body if isinstance(body, str) else bytes(body[:400]).decode("utf-8", "replace")
    return bool(re.match(r"[\ufeff\s\0]*\{", text))


def read(headers: Any, bodies: Iterable[Any]) -> tuple[list[dict], list[str]]:
    """Every payment option a 402 answer names, and the parts of it that can't be read, in words for the bot.

    `bodies` is its body in every form the program can get it in: bytes, a text, JSON, or a function that
    gives one of these.
    """
    lists: list = []
    unread: dict = {}

    def take(answer: Any) -> bool:
        """Takes in the payment options of one x402 answer; whether it lists any."""
        given = [a for a in fields(answer).get("accepts", []) if isinstance(a, (list, dict))] if isinstance(answer, dict) else []
        for ways in given:
            ways = ways if isinstance(ways, list) else [ways]
            if ways not in lists:
                lists.append(ways)
        return bool(given)

    for header in header_values(headers, "payment-required"):
        if not header.strip():
            continue
        parts = header.split(",")
        asks = 0
        for n, text in enumerate([header, *(d for part in dict.fromkeys([header, *parts[:_HEADERS_MAX]]) for d in _decoded(part))]):
            try:
                asks += take(_loads(text))
            except Exception:
                continue
            if n == 0:
                parts = []  # JSON as it is, commas and all
        if not asks or len(parts) > _HEADERS_MAX:
            unread["its PAYMENT-REQUIRED header"] = None

    seen, looks = False, False
    for body in bodies:
        if body is None or isinstance(body, (str, bytes, bytearray)) and not body:
            continue
        try:
            answer = body() if callable(body) else body if isinstance(body, (dict, list)) else _loads(body)
            if inspect.iscoroutine(answer):
                answer.close()  # a kind of response that gives its body only later: it can't be read here
                looks = True
                continue
            take(answer)
            seen = True
        except Exception:
            looks = looks or isinstance(body, (str, bytes, bytearray)) and _begins_an_object(body)
    if looks and not seen:
        unread["its body"] = None

    by_mpp: list = []
    for header in header_values(headers, "www-authenticate"):
        for challenge in _challenges(header):
            options, whole = _by_mpp(challenge)
            by_mpp += options
            if not whole:
                unread["an offer in its WWW-Authenticate header"] = None
    return [way for ways in [*lists, by_mpp] for way in ways if isinstance(way, dict)], list(unread)
