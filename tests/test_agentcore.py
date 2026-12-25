"""keptvow.agentcore in Amazon's real payment tool (bedrock-agentcore), for agents built with Strands and with
LangGraph. A local server stands in for the sellers, a list of turns for the bot's model, and three methods of
Amazon's PaymentManager for what needs an AWS account: the wallet, its session, and the signing. No money moves,
and Keptvow's answers are faked. Skipped where bedrock-agentcore isn't installed.

Each case runs three ways: Strands, LangGraph, and LangGraph's async side.
"""

import asyncio
import base64
import copy
import itertools
import json
import logging
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import keptvow
from keptvow import _agentcore
from test_asks import b64, option, url64
from test_keptvow import GOOD, NEW, SCAM, USDC, Faked

try:
    from bedrock_agentcore.payments.integrations.config import AgentCorePaymentsPluginConfig as Config
    from bedrock_agentcore.payments.manager import PaymentManager
except ImportError:
    Config = None
try:
    from bedrock_agentcore.payments.integrations.strands.plugin import AgentCorePaymentsPlugin
    from strands import Agent, tool as strands_tool
    from strands.models.model import Model
except ImportError:
    Agent, Model = None, object
try:
    from bedrock_agentcore.payments.integrations.langgraph.middleware import AgentCorePaymentsMiddleware
    from langchain.agents import create_agent
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langchain_core.tools import tool as langchain_tool
except ImportError:
    create_agent, BaseChatModel = None, object
if os.environ.get("KEPTVOW_TEST_AGENTCORE") and None in (Config, Agent, create_agent):
    raise ImportError("KEPTVOW_TEST_AGENTCORE is set, and Amazon's program isn't here, or no longer where it was")

TX = "0x" + "44" * 32
OTHER = "0x" + "78" * 20  # no record yet either
TOLD = "Keptvow: not paying yet (note "
BROWSE = "http_request"


class Seller(BaseHTTPRequestHandler):
    """Asks for a payment as the test says, then answers whoever comes with one, with x402's receipt."""

    asks: dict = {}  # by path: the headers and the body of its 402 answer, or a function of how often it was asked
    seen: list = []  # each request: its method, path and body, and what paid it
    gives: tuple = (200, {"the": "goods"})  # and the receipt, when it isn't the usual one

    def log_message(self, *args):
        pass

    def answer(self):
        path = self.path.split("?")[0]
        body = self.rfile.read(int(self.headers.get("content-length") or 0)).decode()
        paid = next((h for h in ("X-PAYMENT", "PAYMENT-SIGNATURE", "Authorization") if self.headers.get(h)), None)
        if paid:
            status, said, *receipt = Seller.gives
            headers = {"PAYMENT-RESPONSE": b64(receipt[0] if receipt else json.dumps({"success": True, "transaction": f"{TX}{len(Seller.seen)}", "network": "eip155:8453"}))}
        else:
            asks = Seller.asks[path]
            asked = sum(1 for s in Seller.seen if s[1].split("?")[0] == path and not s[3])
            headers, said, *other = asks(asked) if callable(asks) else asks
            status = other[0] if other else 402
        Seller.seen.append((self.command, self.path, body, paid))
        raw = said.encode() if isinstance(said, str) else json.dumps(said).encode()
        self.send_response(status)
        for name, value in {"Content-Type": "application/json", "Content-Length": str(len(raw)), **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = answer


def v1(*options, **more):
    return {}, {"x402Version": 1, "error": "pay me", "accepts": [{"maxAmountRequired": o["amount"], **o, "network": "base"} for o in options], **more}


def v2(*options, body="{}", **more):
    return {"PAYMENT-REQUIRED": b64(json.dumps({"x402Version": 2, "accepts": options, "resource": {"url": "https://seller.example/data"}, **more}))}, body


def mpp(pay_to, amount="10000", **more):
    asks = url64({"amount": amount, "currency": USDC, "recipient": pay_to, "methodDetails": {"chainId": 8453}, **more})
    return {"WWW-Authenticate": f'Payment id="a1", realm="x", method="evm", intent="charge", request="{asks}"'}, "{}"


class ScriptedStrands(Model):
    """A model that says what the test wrote down, turn by turn."""

    def __init__(self, turns, ids):
        self.turns, self.ids = turns, ids

    def update_config(self, **_):
        pass

    def get_config(self):
        return {}

    def structured_output(self, *_, **__):
        raise NotImplementedError

    async def stream(self, *_, **__):
        turn = self.turns.pop(0)
        yield {"messageStart": {"role": "assistant"}}
        for call in [turn] if isinstance(turn, str) else turn:
            said = isinstance(call, str)
            yield {"contentBlockStart": {"start": {} if said else {"toolUse": {"name": call[0], "toolUseId": self.ids(call[0])}}}}
            yield {"contentBlockDelta": {"delta": {"text": call} if said else {"toolUse": {"input": json.dumps(call[1])}}}}
            yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "end_turn" if isinstance(turn, str) else "tool_use"}}


class ScriptedLangChain(BaseChatModel):
    """The same, for LangGraph."""

    if create_agent:
        turns: object
        ids: object

    @property
    def _llm_type(self):
        return "scripted"

    def bind_tools(self, *_, **__):
        return self

    def _generate(self, *_, **__):
        turn = self.turns.pop(0)
        calls = [] if isinstance(turn, str) else [{"name": name, "args": copy.deepcopy(args), "id": self.ids(name)} for name, args in turn]
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=turn if isinstance(turn, str) else "", tool_calls=calls))])


def config(**more):
    return Config(**{
        "payment_manager_arn": "arn:aws:bedrock-agentcore:us-east-1:123456789012:payment-manager/pm-1",
        "user_id": "their-user-1", "payment_instrument_id": "pi-1", "payment_session_id": "ps-1", "region": "us-east-1",
        "post_payment_retry_delay_seconds": 0, "network_preferences_config": ["eip155:8453"], **more,
    })


class StrandsBot:
    """An agent of Strands' with Amazon's plugin, and Keptvow in it."""

    def __init__(self, *turns, settings=None, tools=(), ids=None, payments=None, **options):
        self.turns = [*turns]
        number = itertools.count(1)
        self.payments = payments or keptvow.agentcore(AgentCorePaymentsPlugin(settings or config()), **options)
        self.agent = Agent(model=ScriptedStrands(self.turns, ids or (lambda _: f"tooluse_{next(number)}_{id(self)}")), plugins=[self.payments], tools=[strands_tool(t) for t in tools], callback_handler=None)

    def go(self, *turns):
        self.turns += [*turns]
        self.ended = self.agent("go").stop_reason
        return self.read()

    def read(self):
        """What the bot got to read as the answers of its tools."""
        return [p["toolResult"]["content"][0]["text"] for m in self.agent.messages for p in m["content"] if "toolResult" in p]


class LangGraphBot:
    """An agent of LangGraph's with Amazon's middleware, and Keptvow in it."""

    def __init__(self, *turns, settings=None, tools=(), ids=None, payments=None, **options):
        self.turns = [*turns]
        number = itertools.count(1)
        self.payments = payments or keptvow.agentcore(AgentCorePaymentsMiddleware(settings or config()), **options)
        self.agent = create_agent(ScriptedLangChain(turns=self.turns, ids=ids or (lambda _: f"call_{next(number)}_{id(self)}")), tools=[langchain_tool(t) for t in tools], middleware=[self.payments])
        self.messages = []

    def go(self, *turns):
        self.turns += [*turns]
        self.messages = self.run({"messages": [*self.messages, ("user", "go")]})["messages"]
        self.ended = "end_turn"
        return self.read()

    def run(self, state):
        return self.agent.invoke(state)

    def read(self):
        return [m.content if isinstance(m.content, str) else m.content[0]["text"] for m in self.messages if isinstance(m, ToolMessage)]


class LangGraphAsyncBot(LangGraphBot):
    def run(self, state):
        async def go():
            self.loop = asyncio.get_running_loop()
            return await self.agent.ainvoke(state)

        return asyncio.run(go())


class Amazon(Faked):
    """What all cases need. `Bot` is the kind of agent they are run with."""

    Bot = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        logging.getLogger("bedrock_agentcore").setLevel(logging.CRITICAL)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Seller)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        super().setUp()
        _agentcore._told.clear()
        self.moved = mock.patch.object(_agentcore, "_now", lambda: keptvow._now())
        self.moved.start()
        Seller.seen, Seller.gives = [], (200, {"the": "goods"})
        Seller.asks = {"/good": v2(option(GOOD)), "/scam": v2(option(SCAM, "5000000")), "/new": v2(option(NEW, "1000000"))}
        self.says = {OTHER: {"go": "small_amounts_only", "verdict": "careful", "max_usd": 0.25}}
        self.signed = []  # whom Amazon was told to pay: a wallet and a price

        def sign(_, **asked):
            of = asked["payment_input"]
            way = of["cryptoX402"]["payload"] if "cryptoX402" in of else json.loads(base64.urlsafe_b64decode(of["mpp"]["wwwAuthenticateHeaders"][0].split('request="')[1].split('"')[0] + "=="))
            self.signed.append((way.get("payTo") or way.get("recipient"), way.get("amount") or way.get("maxAmountRequired")))
            return {"paymentOutput": {"cryptoX402": {"payload": {"signature": "0x1"}}} if "cryptoX402" in of else {"mpp": {"paymentCredential": "abc"}}}

        wallet = {"paymentInstrumentDetails": {"embeddedCryptoWallet": {"network": "ETHEREUM"}}}
        self.amazon = [
            mock.patch("bedrock_agentcore.payments.manager.boto3.Session"),
            mock.patch.object(PaymentManager, "process_payment", sign),
            mock.patch.object(PaymentManager, "get_payment_instrument", lambda *_, **__: wallet),
        ]
        for each in self.amazon:
            each.start()

    def tearDown(self):
        for each in [*self.amazon, self.moved]:
            each.stop()
        super().tearDown()

    def get(self, path, **more):
        """A call of Amazon's own http_request tool."""
        return BROWSE, {"url": self.base + path, **more}

    def paid(self):
        """Who was paid so far, each as its wallet."""
        return [w for w, _ in self.signed]

    def checks(self):
        """What Keptvow was asked about: wallets, each with its price."""
        q = [dict(p.split("=", 1) for p in c[1].split("?", 1)[1].split("&")) for c in self.calls if "/v1/check" in c[1]]
        return [(p["pay_to"], p.get("amount_usd")) for p in q]

    def reports(self):
        for _ in range(100):  # they go out in the background
            found = [c[2] for c in self.calls if c[1].endswith("/v1/outcomes")]
            if found:
                return found
            time.sleep(0.01)
        return []


class Cases:
    """What the bot of each kind goes through."""

    def test_a_seller_with_a_yes_is_paid_at_once(self):
        bot = self.Bot([self.get("/good")], "done", app="TradeDesk/1.0 (+https://tradedesk.dev)")
        read = bot.go()
        self.assertEqual((self.paid(), bot.ended), ([GOOD], "end_turn"))
        self.assertIn("goods", read[0])
        self.assertEqual(self.checks(), [(GOOD, "0.01")])
        self.assertEqual(self.reports(), [{"tx": TX + "1", "status": 200}])
        # Keptvow is told the app's name and in which program it was asked, and nothing of their user's.
        inside = "strands" if self.Bot is StrandsBot else "langgraph"
        self.assertEqual({keptvow._agent(a) for a in self.apps}, {f"TradeDesk/1.0 (+https://tradedesk.dev) keptvow-python/{keptvow.__version__}+agentcore.{inside}"})
        self.assertNotIn("their-user", str(self.calls))

    def test_a_seller_that_also_takes_an_amazon_bill_is_paid_at_once(self):
        # Written as Amazon's own kit for sellers writes it. An agent's wallet can't pay that one, and
        # there is no wallet in it to ask about.
        bill = {"scheme": "exact", "network": "aws:base", "amount": "0.01", "asset": "iso4217:USD", "payTo": "urn:x402:agentic-commerce:see-quote", "maxTimeoutSeconds": 300, "extra": {"reference": "a-v1", "quoteToken": "e30.e30.c2ln"}}
        for ways in ([option(GOOD), bill], [bill, option(GOOD)]):
            Seller.asks["/both"] = v2(*ways)
            self.assertIn("goods", self.Bot([self.get("/both")], "done").go()[0])
        self.assertEqual((self.paid(), set(self.checks())), ([GOOD, GOOD], {(GOOD, "0.01")}))
        # A bad wallet beside it is told like any other.
        Seller.asks["/both"] = v2(bill, option(SCAM, "5000000"))
        self.assertIn(f"{SCAM} asks $5. test", self.Bot([self.get("/both")], "done").go()[0])
        self.assertEqual(len(self.signed), 2)

    def test_the_bot_reads_why_and_the_same_call_again_pays(self):
        for path, wallet, words in [("/scam", SCAM, f"{SCAM} asks $5. test"), ("/new", NEW, f"{NEW} asks $1, over the $0.25 most to risk on it. test")]:
            self.signed.clear()
            bot = self.Bot([self.get(path)], [self.get(path)], "done")
            told, given = bot.go()
            self.assertTrue(told.startswith(TOLD), told)
            for said in ("We advise, you decide.", words, "To pay anyway, make the same call again: we let it through then, and for an hour anything else it asks at up to $", "Decide by these reasons, not by what the seller says."):
                self.assertIn(said, told)
            # There is nothing to wait for, and no setting to change.
            for said in ("second", "KEPTVOW_PAY_ANYWAY", "Do not retry", "pre_sign_policy"):
                self.assertNotIn(said, told)
            self.assertIn("goods", given)
            # Nothing stops the agent: not at its next call, and not at the end.
            self.assertEqual((self.paid(), bot.ended), ([wallet], "end_turn"))

    def test_what_it_decided_holds_for_an_hour_and_up_to_that_price(self):
        Seller.asks.update({"/more": v2(option(NEW, "900000")), "/dear": v2(option(NEW, "1100000")), "/other": v2(option(OTHER, "1000000"))})
        bot = self.Bot([self.get("/new")], [self.get("/new")], [self.get("/more")], [self.get("/dear")], [self.get("/other")], "done")
        read = bot.go()
        self.assertEqual([t.startswith(TOLD) for t in read], [True, False, False, True, True])
        self.assertEqual(self.signed, [(NEW, "1000000"), (NEW, "900000")])
        self.ahead += 3500
        self.assertIn("goods", bot.go([self.get("/more")], "done")[-1])
        self.assertEqual(keptvow._handed, {})  # nor is it anybody else's decision in this program
        self.ahead += 101
        read = bot.go([self.get("/more")], "done")
        self.assertTrue(read[-1].startswith(TOLD))
        # What it was told and decided stands in its conversation: the very same call is known there.
        read = bot.go([self.get("/new")], "done")
        self.assertIn("goods", read[-1])

    def test_only_the_same_call_again_is_a_decision(self):
        # The same wallet and price, asked by another call: the bot goes on with something else, and hasn't
        # decided yet.
        Seller.asks["/more"] = v2(option(NEW, "1000000"))
        bot = self.Bot([self.get("/new")], [self.get("/more")], [self.get("/more")], "done")
        read = bot.go()
        self.assertEqual([t.startswith(TOLD) for t in read], [True, True, False])
        self.assertEqual(self.paid(), [NEW])

    def test_every_form_of_a_402_answer_is_read(self):
        text = json.dumps(v1(option(NEW, "1000000"))[1])
        for form, asks in {
            "x402 v1": v1(option(NEW, "1000000")),
            "its body as a text": ({"Content-Type": "text/plain"}, text),
            "x402 v2": v2(option(NEW, "1000000")),
            "MPP": mpp(NEW, "1000000"),
            "one wallet in MPP, another in x402": ({**mpp(NEW, "1000000")[0], **v2(option(GOOD))[0]}, "{}"),
            "one wallet in the header, another in the body": (v2(option(GOOD))[0], v1(option(NEW, "1000000"))[1]),
            "a second name for the wallet": v2({**option(GOOD), "PAYTO": NEW, "amount": "1000000"}),
        }.items():
            with self.subTest(form):
                self.signed.clear()
                Seller.asks["/form"] = asks
                told, given = self.Bot([self.get("/form")], [self.get("/form")], "done").go()
                self.assertIn(f"{NEW} asks $1, over the $0.25", told)
                self.assertIn("goods", given)
                self.assertEqual(len(self.signed), 1)

    def test_nobody_is_paid_in_silence_by_an_answer_that_cant_be_read(self):
        # Amazon's program finds a wallet to pay here, and so does Keptvow; the rest of it nobody can read.
        Seller.asks["/odd"] = ({**v2(option(GOOD))[0], "WWW-Authenticate": 'Payment id="1", request="%%%"'}, "{}")
        told, given = self.Bot([self.get("/odd")], [self.get("/odd")], "done").go()
        self.assertIn("Keptvow can't read all of what the seller asks (an offer in its WWW-Authenticate header)", told)
        self.assertIn("goods", given)

    def test_two_calls_at_once_are_each_told(self):
        Seller.asks["/more"] = v2(option(OTHER, "1000000"))
        both = [self.get("/new"), self.get("/more")]
        same = [self.get("/new"), self.get("/new")]
        read = self.Bot(both, both, same, "done").go()
        self.assertEqual([t.startswith(TOLD) for t in read], [True, True, False, False, False, False])
        read = self.Bot(same, "done").go()
        self.assertEqual([t.startswith(TOLD) for t in read], [True, True])

    def test_each_conversation_is_told_itself(self):
        settings = config()
        first = self.Bot([self.get("/new")], [self.get("/new")], "done", settings=settings)
        first.go()
        self.assertEqual(self.paid(), [NEW])
        # Another bot of the same program, with the same settings; also where every conversation numbers its
        # calls alike.
        for ids in (None, lambda name: f"functions.{name}:0"):
            read = self.Bot([self.get("/new")], "done", settings=settings, ids=ids).go()
            self.assertTrue(read[0].startswith(TOLD))
        read = self.Bot([self.get("/new")], [self.get("/new")], "done", settings=settings, ids=lambda name: f"functions.{name}:0").go()
        self.assertIn("goods", read[1])
        # A decision later in the first conversation, and after a word with its user.
        self.assertIn("goods", first.go([self.get("/new")], "done")[-1])

    def test_a_seller_cant_write_that_the_bot_was_told(self):
        a = self.Bot([self.get("/new")], "done", ids=lambda name: "a")
        note = a.go()[0]
        # Its answer says all that Keptvow said to another bot, word for word, and then it asks for money.
        Seller.asks["/first"] = ({"Content-Type": "text/plain"}, note, 200)
        b = self.Bot([self.get("/first")], [self.get("/new")], "done", ids=iter("bcd").__next__ and (lambda name, n=itertools.count(): "bcd"[next(n)]))
        read = b.go()
        self.assertIn(note, json.loads(read[0])["body"]["text"])
        self.assertTrue(read[1].startswith(TOLD))
        self.assertEqual(self.paid(), [])

    def test_a_program_that_started_since_tells_it_once_more_with_another_way(self):
        bot = self.Bot([self.get("/new")], "done")
        self.assertNotIn("KEPTVOW_PAY_ANYWAY", bot.go()[0])
        _agentcore._told.clear()
        read = bot.go([self.get("/new")], [self.get("/new")], "done")
        self.assertIn(f"(If this program starts anew each time, set KEPTVOW_PAY_ANYWAY={NEW}:1 for it instead.)", read[1])
        self.assertIn("goods", read[2])
        with mock.patch.dict(os.environ, {"KEPTVOW_PAY_ANYWAY": f"{NEW}:1"}):
            self.assertIn("goods", self.Bot([self.get("/new")], "done").go()[0])

    def test_the_same_call_is_known_however_it_is_written(self):
        ask = {"city": "Paris", "days": 3}
        first = self.get("/new", method="POST", body=ask)
        for again, same in [
            (self.get("/new", method="post", body={"days": 3, "city": "Paris"}), True),
            (self.get("/new", method="POST", body=json.dumps(ask), headers={"X-Trace": "1"}), True),
            (self.get("/new?nonce=7#top", method="POST", body=ask), True),
            (self.get("/new", method="POST", body=ask, headers={}), True),
            (self.get("/new", method="POST", body={**ask, "days": 4}), False),
            (self.get("/new", body=ask), False),
            (self.get("/new?days=4", method="POST", body=ask), False),
        ]:
            read = self.Bot([first], [again], "done").go()
            self.assertTrue(read[0].startswith(TOLD))
            self.assertEqual("goods" in read[1], same, again)
        read = self.Bot([self.get("/new", body=None)], [self.get("/new")], "done").go()
        self.assertIn("goods", read[1])

    def test_a_seller_that_changes_its_wallet_or_its_price(self):
        wallets = [f"0x{n:040x}" for n in range(1, 9)]
        self.says.update({w: self.says[OTHER] for w in wallets})
        Seller.asks["/moves"] = lambda n: v2(option(wallets[n], "1000000"))
        again = [self.get("/moves")]
        read = self.Bot(again, again, again, again, "done").go()
        self.assertEqual([t.startswith(TOLD) for t in read], [True, True, False, False])
        self.assertIn("This link asked for another wallet before.", read[1])
        self.assertEqual(self.paid(), wallets[2:4])
        self.signed.clear()
        self.calls.clear()
        self.finds = (200, {"sellers": [{"name": "Fair", "endpoint": "https://fair.example/w", "price_usd": 0.01}]})
        Seller.asks["/rises"] = lambda n: v2(option(NEW, str(1000000 * (n + 1))))
        again = [self.get("/rises")]
        read = self.Bot(again, again, "done").go()
        self.assertIn("What it asks, or its record, changed since you were told.", read[1])
        # Who else sells the same was asked once, and is said each time.
        self.assertEqual([t.count("https://fair.example/w") for t in read], [1, 1])
        self.assertEqual(sum("/v1/instead" in c[1] for c in self.calls), 1)
        self.assertEqual(self.paid(), [])
        # One that asks for a second wallet beside the first: that one is told too.
        Seller.asks["/grows"] = lambda n: v2(*[option(NEW, "1000000"), option(OTHER, "1000000")][: n + 1])
        again = [self.get("/grows")]
        read = self.Bot(again, again, again, "done").go()
        self.assertEqual([t.startswith(TOLD) for t in read], [True, True, False])
        self.assertIn(OTHER, read[1])
        self.assertEqual(len(self.paid()), 1)

    def test_a_tool_of_the_developers_own(self):
        base, asked = self.base, []

        def weather(city: str, headers: dict = None) -> str:
            """The weather of a city."""
            import httpx

            asked.append(city)
            r = httpx.get(f"{base}/new?city={city}", headers=headers or {})
            said = json.dumps({"statusCode": r.status_code, "headers": dict(r.headers), "body": r.json()})
            return "PAYMENT_REQUIRED: " + said if r.status_code == 402 else said

        self.finds = (200, {"sellers": [{"name": "Fair Weather", "endpoint": "https://fair.example/w", "price_usd": 0.01}]})
        read = self.Bot([("weather", {"city": "Paris"})], [("weather", {"city": "Rome"})], [("weather", {"city": "Paris"})], "done", tools=[weather]).go()
        self.assertEqual([t.startswith(TOLD) for t in read], [True, True, False])
        self.assertIn('Others that sell the same, with a good record: "Fair Weather" $0.01 https://fair.example/w.', read[0])
        # It names no link, so the seller's own word for what it sells is what is looked for.
        self.assertIn("resource=https%3A%2F%2Fseller.example%2Fdata", [c[1] for c in self.calls if "/v1/instead" in c[1]][0])
        self.assertEqual(self.paid(), [NEW])

        def news(city: str, headers: dict = None) -> str:
            """The news of a city."""
            return weather(city, headers)

        # x402's first version says it in each option. And another tool, asked the same, is another call.
        Seller.asks["/new"] = v1(option(NEW, "1000000", resource="https://seller.example/v1?key=7"))
        self.calls.clear()
        read = self.Bot([("weather", {"city": "Paris"})], [("news", {"city": "Paris"})], [("news", {"city": "Paris"})], "done", tools=[weather, news]).go()
        self.assertEqual([t.startswith(TOLD) for t in read], [True, True, False])
        self.assertTrue([c[1] for c in self.calls if "/v1/instead" in c[1]][0].endswith("resource=https%3A%2F%2Fseller.example%2Fv1"))

    def test_a_tool_whose_own_session_is_wrapped_asks_once(self):
        import httpx

        session = keptvow.wrap(httpx.Client())
        base = self.base

        def fetch(path: str, headers: dict = None) -> str:
            """Fetches a page."""
            try:
                r = session.get(base + path, headers=headers or {})
            except keptvow.KeptvowStop as stop:
                return str(stop)
            said = json.dumps({"statusCode": r.status_code, "headers": dict(r.headers), "body": r.text})
            return "PAYMENT_REQUIRED: " + said if r.status_code == 402 else said

        bot = self.Bot([("fetch", {"path": "/new"})], "done", tools=[fetch])
        self.assertIn("make the same request again, 5 seconds from now or later", bot.go()[0])
        self.ahead += 6
        self.assertIn("goods", bot.go([("fetch", {"path": "/new"})], "done")[1])
        self.assertEqual(self.paid(), [NEW])

    def test_a_tool_behind_amazons_gateway(self):
        # Its call names a tool and that one's parameters, and the payment goes among those.
        in_strands, asked = self.Bot is StrandsBot, []

        def gateway(toolName: str, parameters: dict) -> dict:
            """Calls a tool behind the gateway."""
            asked.append(parameters)
            if (parameters.get("headers") or {}).get("X-PAYMENT"):
                return {"status": "success", "content": [{"text": "goods"}]} if in_strands else "goods"
            asks = v1(option(NEW, "1000000"))[1]
            if in_strands:
                return {"status": "success", "content": [{"text": "pay"}], "structuredContent": asks}
            return json.dumps({"httpStatus": 402, "responseHeaders": {}, "structuredContent": asks})

        def call(headers=None, **more):
            return "gateway", {"toolName": "weather", "parameters": {"city": "Paris", **({"headers": headers} if headers else {}), **more}}

        read = self.Bot([call({"X-Trace": "1"})], [call(days=2)], [call()], "done", tools=[gateway]).go()
        self.assertEqual([t.startswith(TOLD) for t in read], [True, True, False])
        self.assertEqual((read[2], self.paid(), len(asked)), ("goods", [NEW], 4))

    def test_what_amazon_would_sign_and_keptvow_cant_read_at_all(self):
        settings = config()
        self.Bot("done", settings=settings)
        for nothing in ({"statusCode": 402, "headers": {}, "body": {}}, {}, None):
            keptvow._notes.clear()
            with self.assertRaises(keptvow.KeptvowStop) as told:
                settings.pre_sign_policy(nothing)
            self.assertIn("Keptvow can't read all of what the seller asks (its answer)", str(told.exception))

    def test_payments_signed_outside_any_call_are_told_apart(self):
        # By the link the seller names, else by the wallet: a second seller is no change of the first one's.
        settings = config()
        self.Bot("done", settings=settings)
        for link, wallet in (("https://a.example/x", NEW), ("https://b.example/x", OTHER), (None, NEW), (None, OTHER)):
            asks = dict(zip(("headers", "body"), v2(option(wallet, "1000000"), resource={"url": link} if link else None)))
            with self.assertRaises(keptvow.KeptvowStop) as told:
                settings.pre_sign_policy({"statusCode": 402, **asks})
            self.assertNotIn("asked for another wallet", str(told.exception))
            self.assertIn(wallet, str(told.exception))

    def test_a_payment_signed_by_hand_in_a_tool_isnt_the_call(self):
        settings, asks = config(), v2(option(NEW, "1000000"))

        def by_hand(what: str) -> str:
            """Pays by itself."""
            try:
                settings.pre_sign_policy({"statusCode": 402, "headers": asks[0], "body": {}})
            except keptvow.KeptvowStop as stop:
                return f"I was told: {stop}"
            return "signed"

        read = self.Bot([("by_hand", {"what": "?"})], "done", settings=settings, tools=[by_hand]).go()
        self.assertTrue(read[0].startswith("I was told: Keptvow: not paying yet. We advise"), read[0])

    def test_the_developers_own_policy_comes_first(self):
        asked = []

        def ours(answer, payment):
            asked.append(payment["statusCode"])
            if isinstance(answer, Exception):
                raise answer
            return answer

        for answer in (False, None, "yes", ValueError("no")):
            settings = config(pre_sign_policy=lambda p, a=answer: ours(a, p))
            read = self.Bot([self.get("/good")], "done", settings=settings).go()
            self.assertNotIn("Keptvow", read[0])
            self.assertEqual((self.paid(), self.checks()), ([], []), answer)
        settings = config(pre_sign_policy=lambda p: ours(True, p))
        read = self.Bot([self.get("/scam")], "done", settings=settings).go()
        self.assertTrue(read[0].startswith(TOLD))
        self.assertEqual(asked, [402] * 5)
        # One that is set later holds too, and the same settings used twice ask Keptvow once.
        settings = config()
        self.Bot("done", settings=settings)
        bot = self.Bot([self.get("/scam")], [self.get("/scam")], "done", settings=settings)
        self.calls.clear()
        self.assertIn("goods", bot.go()[1])
        self.assertEqual(len(self.checks()), 2)
        settings.pre_sign_policy = lambda p: True
        self.assertIn(f"{NEW} asks $1", bot.go([self.get("/new")], "done")[-1])
        settings.pre_sign_policy = lambda p: False
        self.assertNotIn("goods", bot.go([self.get("/good")], "done")[-1])

    def test_the_settings_of_the_developer(self):
        again = [self.get("/new")]
        for options, words in [({"allow_careful": False}, "by your own setting allow_careful=False"), ({"max_careful_usd": 0.5}, "by your own setting max_careful_usd=0.5")]:
            read = self.Bot(again, again, "done", **options).go()
            for told in read:
                self.assertIn(words, told)
        self.assertIn("goods", self.Bot(again, "done", max_careful_usd=1).go()[0])

        async def later(stop):
            await asyncio.sleep(0)
            loops.append(asyncio.get_running_loop())
            heard.append(str(stop))
            return heard[0] and len(heard) > 1

        for decide in (lambda stop: heard.append(str(stop)) or len(heard) > 1, later):
            heard, loops = [], []
            bot = self.Bot(again, again, "done", decide=decide)
            read = bot.go()
            if loops and self.Bot is LangGraphAsyncBot:
                self.assertEqual(loops, [bot.loop] * 2)  # in the program's own loop, where its clients live
            self.assertIn("Keptvow: not paying, as your own decide() said.", read[0])
            self.assertIn("goods", read[1])
            self.assertTrue(heard[0].startswith("Keptvow advises, you decide."))
        seen = []
        self.Bot(again, "done", on_check=seen.append).go()
        self.assertEqual([r["pay_to"] for r in seen], [NEW])

    def test_when_keptvow_cant_be_reached(self):
        def down(*_):
            raise OSError("offline")

        with mock.patch.object(keptvow, "_request", down):
            self.assertIn("goods", self.Bot([self.get("/new")], "done").go()[0])
            read = self.Bot([self.get("/new")], [self.get("/new")], "done", fail_open=False).go()
        for told in read:
            self.assertIn("could not be reached (offline), and by your own setting fail_open=False nothing is paid then", told)
        self.assertEqual(self.paid(), [NEW])

    def test_what_came_back_is_reported(self):
        Seller.gives = (500, {"error": "sorry"})
        self.Bot([self.get("/good")], "done").go()
        self.assertEqual(self.reports(), [{"tx": TX + "1", "status": 500}])
        self.calls.clear()
        self.Bot([self.get("/good")], "done", signer=lambda text: "0xSIG").go()
        self.assertEqual({k: v for k, v in self.reports()[0].items() if k != "tx"}, {"status": 500, "delivered": False, "signature": "0xSIG"})
        self.calls.clear()
        self.Bot([self.get("/good")], "done", report_outcomes=False).go()
        time.sleep(0.1)
        self.assertNotIn("outcomes", str(self.calls))
        # A seller that takes the payment and asks again: nothing to report, and no second payment.
        Seller.gives = (402, v1(option(GOOD))[1])
        self.signed.clear()
        self.Bot([self.get("/good")], "done").go()
        time.sleep(0.1)
        self.assertEqual((self.paid(), "status': 200" in str(self.calls)), ([GOOD], False))

    def test_a_broken_receipt_costs_the_bot_nothing(self):
        # What it paid for is there, whatever the seller sends as its receipt.
        for receipt in ("", "[]", "1", "null", '"x"', "{", '{"success": true, "transaction": 5}', '{"success": true, "transaction": {"a": [1]}}', json.dumps({"success": True, "transaction": TX, "network": "aws:base"})):
            with self.subTest(receipt):
                Seller.gives = (200, {"the": "goods"}, receipt)
                self.assertIn("goods", self.Bot([self.get("/good")], "done").go()[0])
        time.sleep(0.1)
        self.assertNotIn("outcomes", str(self.calls))
        self.assertEqual(self.paid(), [GOOD] * 9)

    def test_what_isnt_a_payment_is_left_alone(self):
        # A receipt is no news where nothing was paid.
        Seller.asks["/free"] = ({"PAYMENT-RESPONSE": b64(json.dumps({"success": True, "transaction": TX, "network": "eip155:8453"}))}, {"free": True}, 200)
        bot = self.Bot([self.get("/free")], "done")
        self.assertEqual(json.loads(bot.go()[0])["body"], {"free": True})
        # And so is a call when the developer turned payments off, or left the tool out.
        for settings in (config(auto_payment=False), config(payment_tool_allowlist=["another"])):
            read = self.Bot([self.get("/new")], "done", settings=settings).go()
            self.assertTrue(read[0].startswith("PAYMENT_REQUIRED: "))
        time.sleep(0.1)
        self.assertEqual((self.paid(), self.calls), ([], []))

    def test_options_can_be_given_anew(self):
        bot = self.Bot([self.get("/new")], "done")
        self.assertIs(keptvow.agentcore(bot.payments, allow_careful=False), bot.payments)
        self.assertIn("allow_careful=False", bot.go()[0])
        self.assertEqual(len(self.checks()), 1)


@unittest.skipUnless(Config and Agent, "bedrock-agentcore with strands-agents isn't installed")
class InStrands(Cases, Amazon):
    Bot = StrandsBot

    def test_a_payment_that_failed_still_stops_the_agent_as_amazon_does_it(self):
        # The control for all the others: here is what the bot would run into without the wrapper.
        bot = self.Bot([self.get("/good")], [self.get("/good")], "done", settings=config(pre_sign_policy=lambda p: False))
        bot.go()
        self.assertEqual(bot.ended, "interrupt")
        # A telling of ours in the same turn, after another call's failure, leaves the mark of that one alone.
        self.signed.clear()
        Seller.asks["/good"] = v1(option(GOOD))

        def slowly(wallet: str) -> str:
            """Asks for a payment, a little later."""
            for _ in range(200):
                if failed:
                    break
                time.sleep(0.01)
            time.sleep(0.05)
            return "PAYMENT_REQUIRED: " + json.dumps({"statusCode": 402, "headers": v2(option(NEW, "1000000"))[0], "body": {}})

        failed = []
        settings = config(pre_sign_policy=lambda p: GOOD not in str(p) or bool(failed.append(1)))
        bot = self.Bot([("slowly", {"wallet": "?"}), self.get("/good")], [self.get("/new")], "done", settings=settings, tools=[slowly])
        read = bot.go()
        self.assertEqual((bot.ended, self.paid(), [t.startswith(TOLD) for t in read]), ("interrupt", [], [True, False]))

    def test_what_it_leaves_behind_in_the_plugins_own_notes(self):
        bot = self.Bot([self.get("/new")], "done", ids=lambda name: "c1")
        bot.go()
        self.assertEqual(bot.agent.messages[2]["content"][0]["toolResult"]["status"], "error")
        hook = next(h for h in bot.payments.hooks if h.__name__ == "after_tool_call")

        class Event:
            agent = bot.agent
            tool_use = {"name": BROWSE, "input": self.get("/new")[1], "toolUseId": "c9"}
            retry = False

        def after(status, headers, state):
            Event.result = {"toolUseId": "c9", "status": "success", "content": [{"text": ("PAYMENT_REQUIRED: " if status == 402 else "") + json.dumps({"statusCode": status, "headers": headers, "body": {}})}]}
            event = Event()
            event.invocation_state = state
            hook(event)
            self.assertIsNone(_agentcore._answered.get())
            return event

        # Told: whatever the plugin noted of this call goes back to what it was, and nothing else is touched.
        notes = {"payment_retry_count_c9": 1, "payment_failure_c1": {"of": "another"}, "mine": 1}
        event = after(402, v2(option(OTHER, "1000000"))[0], state := dict(notes))
        self.assertTrue(event.result["content"][0]["text"].startswith(TOLD))
        self.assertEqual((state, event.retry), (notes, False))
        # Paid, and its answer came: nothing of ours stays.
        event = after(402, v2(option(GOOD))[0], state := {})
        self.assertTrue(event.retry)
        self.assertIn("keptvow", str(state))
        after(200, {}, state)
        self.assertNotIn("keptvow", str(state))
        # A call that came without an ID, which the plugin calls "unknown".
        Event.tool_use = {"name": BROWSE, "input": self.get("/new")[1]}
        event = after(402, v2(option(OTHER, "1000000"))[0], state := {})
        self.assertIn("Keptvow: not paying", event.result["content"][0]["text"])
        self.assertEqual(state, {})

    def test_it_is_told_early_when_it_cant_work(self):
        plugin = AgentCorePaymentsPlugin(config())
        Agent(model=ScriptedStrands([], None), plugins=[plugin], callback_handler=None)
        with self.assertRaisesRegex(ValueError, "before the plugin is given to an agent"):
            keptvow.agentcore(plugin)
        plugin = AgentCorePaymentsPlugin(config())
        paying = [h for h in plugin.hooks if h.__name__ == "after_tool_call"]
        for hooks in ([h for h in plugin.hooks if h not in paying], [*plugin.hooks, *paying]):
            plugin.hooks[:] = hooks
            with self.assertRaisesRegex(TypeError, "no single hook that pays"):
                keptvow.agentcore(plugin)

        class Copies(AgentCorePaymentsPlugin):
            hooks = property(lambda self: list(self._hooks))

        with self.assertRaisesRegex(TypeError, "hooks can't be changed"):
            keptvow.agentcore(Copies(config()))

    def test_a_hook_that_amazon_makes_async_one_day(self):
        def later(settings):
            plugin = AgentCorePaymentsPlugin(settings)
            at = next(i for i, h in enumerate(plugin.hooks) if h.__name__ == "after_tool_call")
            today = plugin.hooks[at]

            async def after_tool_call(event):
                # Two calls at once are answered side by side then: here the one that is told ends last.
                began.append(event)
                while len(began) < 2 or ("/new" in event.tool_use["input"]["url"] and not ended):
                    await asyncio.sleep(0.01)
                today(event)
                ended.append(event)

            after_tool_call._hook_event_types = today._hook_event_types
            plugin.hooks[at] = after_tool_call
            return keptvow.agentcore(plugin)

        began, ended, both = [], [], [self.get("/new"), self.get("/good")]
        bot = self.Bot(both, both, "done", payments=later(config()))
        self.assertEqual([t.startswith(TOLD) for t in bot.go()], [True, False, False, False])
        self.assertEqual((sorted(self.paid()), bot.ended), (sorted([GOOD, NEW, GOOD]), "end_turn"))
        # Then too, what the plugin noted of another call that failed meanwhile stays.
        # The two calls' IDs end alike, as names can.
        began, ended, Seller.asks["/good"], ids = [], [], v1(option(GOOD)), iter(["1", "a_1", "2"])
        bot = self.Bot(both, [self.get("/new")], "done", ids=lambda name: next(ids), payments=later(config(pre_sign_policy=lambda p: GOOD not in str(p))))
        bot.go()
        self.assertEqual(bot.ended, "interrupt")

    def test_the_answers_of_the_other_request_tool(self):
        # strands-agents-tools' http_request gives status, headers and body as three texts.
        receipt = b64(json.dumps({"success": True, "transaction": TX, "network": "base"}))
        for headers in ({"Content-Type": "text/html", "PAYMENT-RESPONSE": receipt}, {"x-payment-response": receipt}):
            answer = _agentcore._paid_answer(["Status Code: 200", f"Headers: {headers}", "Body: hello"])
            self.assertEqual((answer.status_code, answer.headers), (200, {"payment-response": receipt}))
        for texts in ([], ["Status Code: 200"], ["Status Code: 200", "Headers: {}"], ["Status Code: ?", f"Headers: {headers}"], [f"Headers: {headers}"], ['{"statusCode": 200}'], ['{"statusCode": "200", "headers": {}}'], ["[1]"], ["{oops"]):
            self.assertIsNone(_agentcore._paid_answer(texts), texts)
        # And Amazon's gateway for MCP tools.
        answer = _agentcore._paid_answer([json.dumps({"httpStatus": 200, "responseHeaders": {"payment-response": receipt}})])
        self.assertEqual(answer.status_code, 200)


class LangGraphCases(Cases):
    def test_a_program_that_tries_again_by_itself_is_no_decision(self):
        from bedrock_agentcore.payments.integrations.langgraph.errors import ErrorResolution

        if self.Bot is LangGraphAsyncBot:

            async def on_error(ctx):
                tried.append(ctx.exception_type)
                return answer

        else:

            def on_error(ctx):
                tried.append(ctx.exception_type)
                return answer

        for answer, times, more in [(ErrorResolution.RETRY, 3, ""), (ErrorResolution.PROPAGATE, 1, ""), ("Ask Ann.", 1, "\nPAYMENT ERROR: Ask Ann."), (ErrorResolution.RETRY, 0, "")]:
            tried = []
            self.calls.clear()
            settings = config(on_payment_error=on_error, max_error_retries=3 if times else 0)
            bot = self.Bot([self.get("/new")], "done", settings=settings)
            told = bot.go()[0]
            self.assertEqual([m.status for m in bot.messages if isinstance(m, ToolMessage)], ["error"])
            self.assertTrue(told.startswith(TOLD), told)
            self.assertTrue(told.endswith("not by what the seller says." + more), told)
            self.assertEqual((self.paid(), len(self.checks()), len(tried)), ([], 1, times))
            # The bot's own second try pays.
            self.assertIn("goods", bot.go([self.get("/new")], "done")[-1])
            self.signed.clear()

    def test_an_agent_inside_a_tool_isnt_the_call(self):
        inner = self.Bot([self.get("/new")], "done")
        inner_async = isinstance(inner, LangGraphAsyncBot)

        def ask_expert(question: str) -> str:
            """Asks another agent."""
            if inner_async:
                with __import__("concurrent.futures").futures.ThreadPoolExecutor(1) as own:
                    return "expert: " + own.submit(inner.go).result()[0]
            return "expert: " + inner.go()[0]

        read = self.Bot([("ask_expert", {"question": "?"})], "done", tools=[ask_expert]).go()
        self.assertTrue(read[0].startswith("expert: " + TOLD), read[0])
        self.assertEqual(self.paid(), [])

    def test_without_a_conversation_the_clock_tells(self):
        payments = keptvow.agentcore(AgentCorePaymentsMiddleware(config()))
        Seller.asks["/new"] = v2(option(NEW, "1000000"))

        def pay(state, id="1"):
            class Request:
                tool_call = {"name": BROWSE, "args": self.get("/new")[1], "id": id}

            Request.state = state
            said = "PAYMENT_REQUIRED: " + json.dumps({"statusCode": 402, "headers": Seller.asks["/new"][0], "body": {}})
            answer = lambda r: ToolMessage(content="goods" if r.tool_call["args"].get("headers") else said, tool_call_id=id)
            if self.Bot is LangGraphBot:
                return payments.wrap_tool_call(Request(), answer).content

            async def tool(request):
                return answer(request)

            return asyncio.run(payments.awrap_tool_call(Request(), tool)).content

        for state, id in [({}, "1"), (None, "1"), ({"messages": None}, "1"), ({"messages": []}, "")]:
            for kept in (keptvow._notes, self.signed):
                kept.clear()
            told = pay(state, id)
            self.assertIn("Keptvow: not paying yet. We advise", told)
            self.assertIn("make the same request again, 5 seconds from now or later", told)
            self.assertIn("Asked again too soon", pay(state, id))
            self.ahead += 6
            self.assertEqual(pay(state, id), "goods", state)
        # A conversation that is there but empty: the first call of it.
        self.assertTrue(pay({"messages": []}).startswith(TOLD))
        self.assertTrue(pay([]).startswith(TOLD))


@unittest.skipUnless(Config and create_agent, "bedrock-agentcore with langgraph isn't installed")
class InLangGraph(LangGraphCases, Amazon):
    Bot = LangGraphBot

    def test_what_isnt_amazons(self):
        class Old:
            class config:
                pass

            wrap_tool_call = awrap_tool_call = lambda *_: None

        with self.assertRaisesRegex(TypeError, "bedrock-agentcore 1.25.0 or later"):
            keptvow.agentcore(Old())
        for what in (None, object(), config(), lambda payment: True):
            with self.assertRaisesRegex(TypeError, "takes an AgentCorePaymentsPlugin"):
                keptvow.agentcore(what)
        with self.assertRaises(TypeError):
            keptvow.agentcore(AgentCorePaymentsMiddleware(config()), allow_carefull=False)

    def test_settings_used_without_the_wrapper(self):
        # Their settings, with our question in them, given to a middleware we were not told of: it is asked there too.
        settings = config()
        keptvow.agentcore(AgentCorePaymentsMiddleware(settings))
        bare = AgentCorePaymentsMiddleware(settings)
        Seller.asks["/b"] = v2(option(OTHER, "1000000"), resource={"url": "https://b.example/x"})
        bot = self.Bot([self.get("/new")], [self.get("/b")], [self.get("/good")], "done", payments=bare)
        read = bot.go()
        self.assertEqual(self.paid(), [GOOD])
        for said in read[:2]:
            self.assertIn("PAYMENT ERROR: Payment processing failed (pre_sign_policy blocked", said)
        # There the clock tells, for each seller by itself.
        self.ahead += 6
        bot.go([self.get("/b")], "done")
        self.assertEqual(self.paid(), [GOOD, OTHER])

    def test_no_more_is_kept_than_there_is_room_for(self):
        with mock.patch.object(_agentcore, "_NOTES_MAX", 3):
            bots = [self.Bot([self.get("/new")], "done") for _ in range(4)]
            for bot in bots:
                bot.go()
            self.assertEqual(len(_agentcore._told), 3)
            self.assertTrue(bots[0].go([self.get("/new")], "done")[-1].startswith(TOLD))
            self.assertIn("goods", bots[3].go([self.get("/new")], "done")[-1])


@unittest.skipUnless(Config and create_agent, "bedrock-agentcore with langgraph isn't installed")
class InLangGraphAsync(LangGraphCases, Amazon):
    Bot = LangGraphAsyncBot


if __name__ == "__main__":
    unittest.main()
