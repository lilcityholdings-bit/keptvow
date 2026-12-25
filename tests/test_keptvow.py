"""Runs without a network: Keptvow's answers are faked. Set KEPTVOW_TEST_URL to also ask a
running Keptvow server for real."""

import asyncio
import base64
import json
import os
import threading
import time
import unittest

import keptvow

SCAM = "0x" + "c3" * 20
GOOD = "0x" + "a1" * 20
SIGNED = "0x" + "5e" * 20
USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"


NEW = "0x" + "77" * 20  # no record yet


CENT = {"amount": "10000", "asset": USDC}


class FakeResponse:
    def __init__(self, status, body=None, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


class Faked(unittest.TestCase):
    """Keptvow's answers are faked: stop for SCAM, ok for anything else, offline for "down"."""

    def setUp(self):
        self.calls = []
        self.report_headers = []
        for kept in (keptvow._fresh, keptvow._reported, keptvow._notes, keptvow._handed):
            kept.clear()
        self.real, self.real_now = keptvow._request, keptvow._now
        # The clock is ours, so no test waits for real.
        self.ahead = 0.0
        keptvow._now = lambda: self.real_now() + self.ahead

        self.apps = []
        self.says = {}  # what Keptvow answers of a wallet, when it isn't one of those above
        self.finds = (400, {"error": "need is missing"})

        def fake(method, url, body, headers, timeout, app=None):
            self.calls.append((method, url, body))
            self.apps.append(app)
            if "/v1/instead" in url:
                if self.finds is None:
                    raise OSError("offline")
                return self.finds
            if "/v1/check" in url:
                q = dict(p.split("=", 1) for p in url.split("?", 1)[1].split("&"))
                if q["pay_to"] == "down":
                    raise OSError("offline")
                if not q["pay_to"].startswith("0x"):
                    return 400, {"error": "pay_to must be a 0x wallet address or a Solana address"}
                signed = {"valid_until_ms": (time.time() + 60) * 1000} if q["pay_to"] == SIGNED else None
                verdict, go = {SCAM: ("stop", "no"), NEW: ("careful", "small_amounts_only")}.get(q["pay_to"], ("ok", "yes"))
                max_usd = 0 if verdict == "stop" else (0.25 if q["pay_to"] == NEW else 100)
                return 200, {"pay_to": q["pay_to"], "verdict": verdict, "go": go, "max_usd": max_usd, "advice": "test", "signed": signed, **self.says.get(q["pay_to"], {})}
            self.report_headers.append(headers)
            return 202, {"status": "queued"}

        keptvow._request = fake

    def tearDown(self):
        keptvow._request, keptvow._now = self.real, self.real_now


class Test(Faked):
    def test_the_app_says_who_it_is_in_front_of_the_packages_own_name(self):
        me = "TradeDesk/1.0 (+https://tradedesk.dev)"
        ours = f"keptvow-python/{keptvow.__version__}"
        self.assertEqual(keptvow._agent(None), ours)
        self.assertEqual(keptvow._agent(me), f"{me} {ours}")
        # A line break or a letter no header can hold is left out; the rest still goes.
        self.assertEqual(keptvow._agent("Trade\r\nX-Admin: 1 D\u00e9sk"), f"Trade X-Admin: 1 D sk {ours}")
        os.environ["KEPTVOW_APP"] = me
        try:
            self.assertEqual(keptvow._agent(None), f"{me} {ours}")
        finally:
            del os.environ["KEPTVOW_APP"]
        # Every way in passes it on.
        keptvow.check(GOOD, app=me)
        keptvow.guard(FakeResponse(402, {"accepts": [{"payTo": GOOD, **CENT}]}), app=me, cache=False)
        keptvow.report_outcome("0x" + "ad" * 32, delivered=True, app=me, background=False)

        class Session:
            hooks = {"response": []}

        session = keptvow.wrap(Session(), app=me, cache=False)
        session.hooks["response"][0](FakeResponse(402, {"accepts": [{"payTo": GOOD, **CENT}]}))
        self.assertEqual(self.apps, [me] * 4)

    def test_check_asks_about_one_wallet(self):
        r = keptvow.check(GOOD, 5, base_url="https://k.test")
        self.assertEqual(r["verdict"], "ok")
        self.assertIn("amount_usd=5", self.calls[-1][1])

    def test_guard_stops_a_bad_seller_and_passes_a_good_one(self):
        bad = FakeResponse(402, {"accepts": [{"payTo": SCAM, "maxAmountRequired": "2000000", "asset": USDC}]})
        with self.assertRaises(keptvow.KeptvowStop) as e:
            keptvow.guard(bad)
        self.assertEqual(e.exception.check["pay_to"], SCAM)
        self.assertFalse(e.exception.final)
        self.assertIn("you decide", str(e.exception))
        self.assertIn("amount_usd=2.0", self.calls[0][1])
        # The payment request can also come in the PAYMENT-REQUIRED header.
        header = base64.b64encode(json.dumps({"accepts": [{"payTo": GOOD, **CENT}]}).encode()).decode()
        self.assertEqual(keptvow.guard(FakeResponse(402, headers={"PAYMENT-REQUIRED": header}))[0]["verdict"], "ok")

    def test_unreachable_keptvow_pays_on_unless_told_not_to(self):
        r = FakeResponse(402, {"accepts": [{"payTo": "down"}]})
        self.assertEqual(keptvow.guard(r), [])
        with self.assertRaises(OSError):
            keptvow.guard(r, fail_open=False)

    def test_outcomes_come_from_the_payment_receipt(self):
        receipt = base64.b64encode(json.dumps({"success": True, "transaction": "0x" + "ab" * 32}).encode()).decode()
        self.assertTrue(keptvow.report_outcome(FakeResponse(200, {}, {"PAYMENT-RESPONSE": receipt}), background=False))
        self.assertEqual(self.calls[-1][2], {"tx": "0x" + "ab" * 32, "status": 200})
        self.assertFalse(keptvow.report_outcome(FakeResponse(200, {}, {})), "no receipt, nothing to report")
        self.assertTrue(keptvow.report_outcome("0x" + "cd" * 32, delivered=False, background=False))
        self.assertEqual(self.calls[-1][2], {"tx": "0x" + "cd" * 32, "delivered": False})

    def test_a_wallet_without_a_record_is_paid_as_far_as_the_developer_says(self):
        def bill(units, asset=USDC, pay_to=NEW):
            return FakeResponse(402, {"accepts": [{"payTo": pay_to, "amount": units, "asset": asset}]})

        keptvow.guard(bill("250000"))  # a quarter dollar is within the number Keptvow gives that wallet
        with self.assertRaises(keptvow.KeptvowStop) as over_its_number:
            keptvow.guard(bill("90000000"))
        self.assertIn("over the $0.25", str(over_its_number.exception))
        with self.assertRaises(keptvow.KeptvowStop) as odd:
            keptvow.guard(bill("1", asset="0x" + "99" * 20))
        self.assertIn("a coin with no dollar value here", str(odd.exception), "told, not taken for a small one")
        keptvow.guard(bill("1000000"), max_careful_usd=1)
        with self.assertRaises(keptvow.KeptvowStop) as e:
            keptvow.guard(bill("1000001"), max_careful_usd=1)
        self.assertIn("over the $1", str(e.exception))
        with self.assertRaises(keptvow.KeptvowStop):
            keptvow.guard(bill("1", asset="0x" + "99" * 20), max_careful_usd=1)  # a coin it can't price
        with self.assertRaises(keptvow.KeptvowStop):
            keptvow.guard(bill("1"), allow_careful=False)
        keptvow.guard(bill("90000000", pay_to=GOOD), max_careful_usd=1)  # the limit is for those only

    # A seller can't show Keptvow one price or wallet and have the agent's payment client pay another.

    def pay(self, body="", header=None, charset="utf-8", **options):
        """What guard says to an answer, as the bytes a seller sends: "paid", or its reason not to."""

        class Answer:
            status_code = 402
            content = body if isinstance(body, bytes) else body.encode()
            text = content.decode(charset, "replace")
            headers = {"PAYMENT-REQUIRED": header} if header else {}

            def json(self):
                return json.loads(self.text)

        # Each is a bot of its own, so that none has the last one's decision.
        self.bots = getattr(self, "bots", 0) + 1
        self.calls.clear()
        try:
            keptvow.guard(Answer(), cache=False, suggest=False, payer=f"bot{self.bots}", **options)
            return "paid"
        except keptvow.KeptvowStop as e:
            return str(e)

    @staticmethod
    def option(pay_to, amount="10000", **more):
        return {"payTo": pay_to, "amount": amount, "asset": USDC, **more}

    @staticmethod
    def asks(*accepts):
        return json.dumps({"x402Version": 2, "accepts": accepts})

    @staticmethod
    def b64(text):
        return base64.b64encode(text.encode()).decode()

    def test_an_honest_answer_is_one_check_however_it_is_written(self):
        honest = self.asks(self.option(GOOD))
        for body, header in [
            ("{}", self.b64(honest)),
            (honest, None),
            (honest, self.b64(honest)),
            ("", self.b64(honest).replace("+", "-").replace("/", "_").rstrip("=")),
            ("", honest),
            ("\ufeff" + honest, self.b64("\ufeff" + honest)),
        ]:
            self.assertEqual(self.pay(body, header), "paid")
            self.assertEqual(len(self.calls), 1, (body, header))
        self.assertEqual(self.pay("<!doctype html><p>Please pay"), "paid")
        self.assertEqual(self.calls, [])

    def test_the_highest_price_asked_is_the_one_checked(self):
        option, asks = self.option, self.asks
        for body in [
            asks(option(NEW, "900000", maxAmountRequired="10000")),
            asks(option(NEW, "10000", maxAmountRequired="900000")),
            asks(option(NEW, "10000", max_amount_required="900000")),
            asks(option(NEW, "9_00000")),
            asks(option(NEW, "0xdbba0")),
            asks(option(NEW), option(NEW.upper().replace("0X", "0x"), "900000")),
        ]:
            self.assertIn("$0.9,", self.pay(body), body)
            self.assertEqual(len(self.calls), 1, "one wallet is one check")
            self.assertIn("amount_usd=0.9", self.calls[0][1])
        self.assertIn("over the $100", self.pay(asks(option(GOOD)).replace('"10000"', "1e400")))
        self.assertNotIn("amount_usd", self.calls[0][1], "Keptvow isn't asked about a number it can't read")
        self.assertIn("over the $100", self.pay(asks(option(GOOD, "100000001"))))
        bnb_usdt = "0x55d398326f99059ff775485246999027b3197955"  # 18 decimals
        self.assertIn("$0.3,", self.pay(asks(option(NEW, "3" + "0" * 17, asset=bnb_usdt))))
        self.assertEqual(self.pay(asks(option(NEW, "2" + "0" * 17, asset=bnb_usdt))), "paid")
        # A coin named without its 0x is still that coin.
        self.assertIn("$0.9,", self.pay(asks(option(NEW, "900000", asset=USDC[2:]))))

    def test_every_wallet_an_answer_names_is_checked(self):
        option, asks, b64 = self.option, self.asks, self.b64
        good, bad = asks(option(GOOD)), asks(option(SCAM))
        # A whole payment request behind letters some programs skip: the header reads two ways.
        def three(text, end):
            return text + " " * (-len(text + end) % 3) + end

        shown = three('{"accepts":' + json.dumps([option(GOOD)]) + ',"note":', '"')
        hidden = three('","accepts":' + json.dumps([option(SCAM)]) + ',"end":', '"')
        behind = b64(shown) + "".join(c + "-" for c in b64(hidden)) + b64('" }')
        self.assertEqual(json.loads(base64.b64decode(behind))["accepts"][0]["payTo"], SCAM, "this is how Python's client reads it")
        for body, header in [
            (good, b64(bad)),
            (bad, b64(good)),
            ("{}", b64("\ufeff" + bad)),
            ("", f"{b64(good)}, {b64(bad)}"),
            ("", behind),
            (asks({**option(GOOD), "pay_to": SCAM}), None),
            (asks(option(SCAM[2:])), None),
            (asks(option("0X" + SCAM[2:])), None),
        ]:
            self.assertIn(SCAM, self.pay(body, header), (body, header))
        # A body in an alphabet of its own: read as it says it is, a good wallet turns into a bad one.
        odd = '{"accepts":' + json.dumps([option(GOOD)]) + ',"note":"+ACI-,+ACI-accepts+ACI-:' + json.dumps([option(SCAM)]).replace('"', "+ACI-") + ',+ACI-end+ACI-:+ACI-"}'
        self.assertEqual(json.loads(odd)["accepts"][0]["payTo"], GOOD)
        self.assertIn(SCAM, self.pay(odd, charset="utf-7"))
        # Many wallets: each is a check, so an answer can't use up an agent's free ones.
        many = [option("0x%040x" % i) for i in range(1, 12)]
        self.assertEqual(self.pay(asks(*many[:10])), "paid")
        self.assertEqual(len(self.calls), 10)
        self.assertIn("names 11 wallets", self.pay(asks(*many)))
        self.assertEqual(self.calls, [])

    def test_a_wallet_keptvow_cant_read_has_no_record(self):
        option, asks = self.option, self.asks
        for fail_open in (True, False):  # it was reached: that isn't what fail_open is for
            self.assertIn("over the $0.25", self.pay(asks(option("seller.eth", "5000000")), fail_open=fail_open))
            self.assertEqual(self.pay(asks(option("seller.eth")), fail_open=fail_open), "paid")
        with self.assertRaises(RuntimeError) as e:
            keptvow.check("seller.eth")
        self.assertEqual(e.exception.status, 400)

    def test_an_answer_with_thousands_of_options_is_over_at_once(self):
        began = time.time()
        many = self.asks(*[self.option(GOOD, str(i)) for i in range(50_000)])
        self.assertEqual(self.pay(many), "paid")
        pieces = ",".join(self.b64(f"{i:06}") for i in range(5_000))
        self.assertIn("can't read all of what the seller asks (its PAYMENT-REQUIRED header)", self.pay("", pieces))
        self.assertLess(time.time() - began, 10)

    def test_your_own_wallet_goes_along_only_when_you_say_so(self):
        keptvow.check(GOOD, cache=False)
        self.assertNotIn("payer", self.calls[-1][1])
        keptvow.guard(FakeResponse(402, {"accepts": [{"payTo": GOOD, **CENT}]}), payer=SIGNED)
        self.assertIn(f"payer={SIGNED}", self.calls[-1][1])

    def test_a_report_is_signed_by_the_wallet_that_paid(self):
        said = "Keptvow delivery report: payment {} delivered {}".format
        self.assertEqual(keptvow.delivery_statement("0xAB", True), said("0xab", "yes"))
        self.assertEqual(keptvow.delivery_statement("5VERv8NMvz", False), said("5VERv8NMvz", "no"))

        def send(tx, signer, **more):
            keptvow.report_outcome(tx, signer=signer, background=False, **{"delivered": True, **more})
            return self.calls[-1][2]

        # Your own function, giving text or bytes.
        tx = "0x" + "a1" * 32
        self.assertEqual(send(tx, lambda text: "0xfn:" + text), {"tx": tx, "delivered": True, "signature": "0xfn:" + said(tx, "yes")})
        self.assertEqual(send("0x" + "a2" * 32, lambda text: bytes([1, 255]))["signature"], "0x01ff")

        async def slowly(text):
            return "0xasync:" + text

        tx = "0x" + "a3" * 32
        self.assertEqual(send(tx, slowly, delivered=False)["signature"], "0xasync:" + said(tx, "no"))

        # A Solana wallet signs the bytes themselves.
        class Keypair:
            def sign_message(self, message):
                return bytes([len(message)])

        sol = "5VERv8NMvzbJMEkV8xnrLkEaWRtSz9CosKDYjCJjBRnbJLgp8uirBgmQpjKhoR4tjF3ZpRzrFmBV6UjKdiSZkQUW"
        self.assertEqual(send(sol, Keypair())["signature"], "0x" + bytes([len(said(sol, "yes"))]).hex())

        # A wallet that can't sign now doesn't hold the report back.
        class Locked:
            def sign_message(self, message):
                raise RuntimeError("locked")

        for i, broken in enumerate((Locked(), lambda text: None, object())):
            tx = "0x" + f"{i:064x}"
            self.assertEqual(send(tx, broken), {"tx": tx, "delivered": True})

    def test_a_signed_report_and_a_later_word_still_go(self):
        tx = "0x" + "b1" * 32
        receipt = base64.b64encode(json.dumps({"success": True, "transaction": tx}).encode()).decode()
        paid = FakeResponse(200, {}, {"PAYMENT-RESPONSE": receipt})
        sign = lambda text: "0xs:" + text.rsplit(" ", 1)[1]
        self.assertTrue(keptvow.report_outcome(paid, background=False))
        self.assertFalse(keptvow.report_outcome(paid, background=False), "nothing new")
        self.assertTrue(keptvow.report_outcome(paid, signer=sign, background=False))
        self.assertEqual(self.calls[-1][2], {"tx": tx, "status": 200, "delivered": True, "signature": "0xs:yes"})
        self.assertFalse(keptvow.report_outcome(paid, signer=sign, background=False))
        # It answered 200, but what came back was worthless.
        self.assertTrue(keptvow.report_outcome(tx, delivered=False, signer=sign, background=False))
        self.assertEqual(self.calls[-1][2], {"tx": tx, "delivered": False, "signature": "0xs:no"})
        self.assertFalse(keptvow.report_outcome(paid, signer=sign, background=False), "sent by itself, it never overrides that word")

    def test_a_fresh_signed_answer_is_reused(self):
        keptvow.check(SIGNED)
        keptvow.check(SIGNED.upper().replace("0X", "0x"))
        self.assertEqual(sum(1 for c in self.calls if SIGNED in c[1].lower()), 1)
        keptvow.check(SIGNED, cache=False)
        self.assertEqual(sum(1 for c in self.calls if SIGNED in c[1].lower()), 2)
        keptvow.check(GOOD)
        keptvow.check(GOOD)
        self.assertEqual(sum(1 for c in self.calls if GOOD in c[1]), 2, "unsigned answers are never reused")

    def test_a_report_sent_with_a_key_carries_it(self):
        keptvow.report_outcome("0x" + "ab" * 32, delivered=True, api_key="k_test", background=False)
        self.assertEqual(self.report_headers[-1].get("X-Api-Key"), "k_test")


class FakeX402:
    """Stands in for the x402 package: its AbortResult, and its two clients' hook registration."""

    class AbortResult:
        def __init__(self, reason, message=None):
            self.reason = reason

    class Requirements:
        def __init__(self, pay_to, amount="2000000", asset=USDC):
            self.pay_to, self.amount, self.asset = pay_to, amount, asset

    class Ctx:
        def __init__(self, pay_to):
            self.payment_required = None
            self.selected_requirements = FakeX402.Requirements(pay_to)

    class Settled:
        def __init__(self, transaction, success=True):
            self.transaction, self.success = transaction, success

    class PaidCtx:
        """What the client's own hook carries after a paid request: no HTTP status."""

        def __init__(self, pay_to, transaction, success=True, error=None):
            self.requirements = FakeX402.Requirements(pay_to)
            self.settle_response = FakeX402.Settled(transaction, success)
            self.error = error

    class ClientSync:
        def __init__(self):
            self.before = []
            self.after = []

        def on_before_payment_creation(self, hook):
            self.before.append(hook)
            return self

        def on_payment_response(self, hook):
            self.after.append(hook)
            return self

        def handle_payment_response(self, ctx):
            return None

    class Client(ClientSync):
        async def handle_payment_response(self, ctx):
            return None


class UserAgent(unittest.TestCase):
    def test_the_package_names_itself(self):
        import io
        import urllib.request

        seen = []

        class Reply(io.BytesIO):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        real = urllib.request.urlopen
        urllib.request.urlopen = lambda req, timeout=None: (seen.append(req), Reply(b"{}"))[1]
        try:
            keptvow._request("GET", "https://keptvow.test/v1/check", None, {}, 5)
            keptvow._request("GET", "https://keptvow.test/v1/check", None, {"User-Agent": "mine"}, 5)
        finally:
            urllib.request.urlopen = real
        self.assertEqual(seen[0].get_header("User-agent"), f"keptvow-python/{keptvow.__version__}")
        self.assertEqual(seen[1].get_header("User-agent"), "mine")


class WithX402(Faked):
    """With a stand-in for the x402 package."""

    def setUp(self):
        super().setUp()
        import sys
        import types

        self.saved = sys.modules.get("x402")
        sys.modules["x402"] = types.SimpleNamespace(AbortResult=FakeX402.AbortResult)

    def tearDown(self):
        import sys

        if self.saved is None:
            sys.modules.pop("x402", None)
        else:
            sys.modules["x402"] = self.saved
        super().tearDown()


class Hooks(WithX402):
    def test_the_sync_client_cancels_a_payment_to_a_bad_wallet(self):
        client = keptvow.hooks(FakeX402.ClientSync(), base_url="https://k.test")
        self.assertIsInstance(client, FakeX402.ClientSync)
        stopped = client.before[0](FakeX402.Ctx(SCAM))
        self.assertIsInstance(stopped, FakeX402.AbortResult)
        self.assertTrue(stopped.reason.startswith("Keptvow: not paying yet. We advise, you decide. " + SCAM), stopped.reason)
        self.assertIn("amount_usd=2.0", self.calls[0][1], "the price is checked in dollars")
        self.assertIsNone(client.before[0](FakeX402.Ctx(GOOD)))

    def test_the_async_client_checks_off_the_event_loop(self):
        import asyncio

        client = keptvow.hooks(FakeX402.Client())
        stopped = asyncio.run(client.before[0](FakeX402.Ctx(SCAM)))
        self.assertIsInstance(stopped, FakeX402.AbortResult)
        self.assertIsNone(asyncio.run(client.before[0](FakeX402.Ctx(GOOD))))

    def test_unreachable_keptvow_pays_on_unless_told_not_to(self):
        self.assertIsNone(keptvow.hooks(FakeX402.ClientSync()).before[0](FakeX402.Ctx("down")))
        stopped = keptvow.hooks(FakeX402.ClientSync(), fail_open=False).before[0](FakeX402.Ctx("down"))
        self.assertIn("could not be reached", stopped.reason)


class Sent:
    """A request, as requests keeps it on its answer."""

    def __init__(self, url, method="GET", body=None, content_type="application/json"):
        self.url, self.method, self.body = url, method, body
        self.headers = {"content-type": content_type}


class SentByHttpx:
    """The same, as httpx does: a stream can't be read any more."""

    def __init__(self, url, method="GET", content=b"", content_type="application/json"):
        self.url, self.method, self._content = url, method, content
        self.headers = {"content-type": content_type}

    @property
    def content(self):
        if self._content is None:
            raise RuntimeError("not read")
        return self._content


class Decides(WithX402):
    """Keptvow advises, the bot decides: what it advises against waits, the bot is told why, and the same
    request again, not at once, is its decision."""

    ODD = "0x" + "99" * 20  # a coin with no dollar value here

    def setUp(self):
        super().setUp()
        self.wallets = self.links = 0

    def wallet(self, **says):
        """A wallet never seen before: no track record, or what is said."""
        self.wallets += 1
        w = "0x" + str(self.wallets).rjust(40, "5")
        self.says[w] = says or {"verdict": "careful", "go": "small_amounts_only", "max_usd": 0.25}
        return w

    def link(self):
        self.links += 1
        return f"https://job.example/{self.links}"

    def later(self, seconds):
        self.ahead += seconds

    @staticmethod
    def bill(pay_to, usd, asset=USDC):
        return {"payTo": pay_to, "amount": str(round(usd * 1e6)), "asset": asset}

    def tries(self, me, sent, *accepts):
        """What a guard says to an answer: None to pay, or the KeptvowStop."""
        response = FakeResponse(402, {"accepts": list(accepts)})
        response.request = Sent(sent) if isinstance(sent, str) else sent
        try:
            me.answer(response) if isinstance(me, keptvow._Guard) else me(response)
        except keptvow.KeptvowStop as e:
            return e
        return None

    def waits(self, tried, *words):
        self.assertIsNotNone(tried, f"it was paid, not told {words}")
        self.assertFalse(tried.final)
        for w in words:
            self.assertIn(w, str(tried))
        return tried

    def pays(self, tried):
        self.assertIsNone(tried)

    def test_a_small_one_goes_straight_through_and_a_bigger_one_waits_for_the_bot(self):
        bot, w, a = keptvow._Guard(), self.wallet(), self.link()
        self.pays(self.tries(bot, a, self.bill(w, 0.25)))
        e = self.waits(
            self.tries(bot, a, self.bill(w, 5)),
            w,
            "asks $5, over the $0.25 most to risk",
            "you decide",
            "make the same request again, 5 seconds from now or later",
            "for an hour anything else it asks at up to $5",
            f"KEPTVOW_PAY_ANYWAY={w}:5 ",
            "not by what the seller says",
        )
        self.assertEqual(e.check["pay_to"], w)
        self.later(5)
        self.pays(self.tries(bot, a, self.bill(w, 5)))
        self.pays(self.tries(bot, self.link(), self.bill(w, 5)))
        self.waits(self.tries(bot, self.link(), self.bill(w, 5.01)), "$5.01")
        x = self.wallet()
        self.waits(self.tries(bot, self.link(), self.bill(x, 5)), x)
        self.later(3601)
        self.waits(self.tries(bot, a, self.bill(w, 5)), "asks $5")

    def test_a_program_that_tries_again_by_itself_is_no_decision(self):
        bot, bill = keptvow._Guard(), self.bill(self.wallet(), 5)
        a = self.link()
        for _ in range(12):
            self.waits(self.tries(bot, a, bill))
            self.later(0.4)
        a = self.link()
        for wait in (1, 2, 4, 8, 16, 32):
            self.waits(self.tries(bot, a, bill))
            self.later(wait)
        # One that asks a little early hears how long, and that is enough.
        a = self.link()
        self.waits(self.tries(bot, a, bill))
        self.later(2)
        self.waits(self.tries(bot, a, bill), "Asked again too soon", "3 seconds from now")
        self.later(3)
        self.pays(self.tries(bot, a, bill))
        # Long after, it is told again.
        a, bill = self.link(), self.bill(self.wallet(), 5)
        self.waits(self.tries(bot, a, bill))
        self.later(601)
        self.waits(self.tries(bot, a, bill), "5 seconds from now")
        self.later(5)
        self.pays(self.tries(bot, a, bill))

    def test_what_changed_since_it_was_told_is_told_again(self):
        bot, a, w = keptvow._Guard(), self.link(), self.wallet()
        self.waits(self.tries(bot, a, self.bill(w, 0.3)), "asks $0.3")
        self.later(6)
        self.waits(self.tries(bot, a, self.bill(w, 90)), "changed since you were told", "asks $90")
        self.later(6)
        self.says[w] = {"verdict": "stop", "go": "no", "max_usd": 0, "advice": "Buyers say it doesn't deliver."}
        self.waits(self.tries(bot, a, self.bill(w, 90)), "changed since you were told", "Buyers say it doesn't deliver.")
        self.later(6)
        self.pays(self.tries(bot, a, self.bill(w, 90)))
        self.says[w] = {"max_usd": 0.1}
        self.pays(self.tries(bot, a, self.bill(w, 80)))
        # A decision doesn't cover a record that got worse since.
        a, w = self.link(), self.wallet()
        self.waits(self.tries(bot, a, self.bill(w, 1)))
        self.later(6)
        self.pays(self.tries(bot, a, self.bill(w, 1)))
        for worse in ({"go": "no", "max_usd": None}, {"go": "small_amounts_only", "max_usd": 0.1}):
            self.says[w] = {**worse, "advice": "Worse since."}
            self.waits(self.tries(bot, a, self.bill(w, 1)), "Worse since.")

    def test_what_changes_by_itself_makes_no_other_request(self):
        link = keptvow._link_of("https://seller.example/x")
        for same in ("https://seller.example/x?", "https://seller.example/x#top", "https://seller.example/x?nonce=7", "https://seller.example/x?&request_id=9&"):
            self.assertEqual(keptvow._link_of(same), link, same)
        for other in ("https://seller.example/x?q=1", "https://seller.example/x?announce=7", "https://seller.example/y"):
            self.assertNotEqual(keptvow._link_of(other), link, other)
        sent = keptvow._print_of('{"city": "Oslo", "days": [1, 2]}', "")
        for same in ('{"days":[1,2],"city":"Oslo"}', '{"days": [1, 2], "timestamp": 5, "city": "Oslo"}'):
            self.assertEqual(keptvow._print_of(same, ""), sent, same)
        for other in ('{"days": [2, 1], "city": "Oslo"}', '{"days": [1, 2], "city": "Rome"}', ""):
            self.assertNotEqual(keptvow._print_of(other, ""), sent, other)

    def test_a_different_request_to_the_same_link_is_no_repeat(self):
        bot, a = keptvow._Guard(), self.link()
        form = lambda word, divider: f"--{divider}\r\n{word}\r\n--{divider}--".encode()
        rpc = lambda n, city: {"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": {"city": city, "_meta": {"progressToken": n}}}
        for kind in (Sent, SentByHttpx):
            for first, other, again in [
                (kind(a, "POST", b'{"job": 1, "request_id": "a"}'), kind(a, "POST", b'{"job": 2}'), kind(a, "POST", b'{"job":1,"request_id":"b"}')),
                (kind(a, "POST", b"x"), kind(a), kind(a, "post", b"x")),
                (kind(a, "POST", json.dumps(rpc(1, "Paris")).encode()), kind(a, "POST", json.dumps(rpc(2, "Rome")).encode()), kind(a, "POST", json.dumps(rpc(3, "Paris")).encode())),
                (kind(a + "?ts=1&city=Paris#top"), kind(a + "?ts=2&city=Rome"), kind(a + "?ts=3&city=Paris")),
                (kind(a, "POST", form("x", "d1"), "multipart/form-data; boundary=d1"), kind(a, "POST", form("y", "d2"), "multipart/form-data; boundary=d2"), kind(a, "POST", form("x", "d3"), "multipart/form-data; boundary=d3")),
            ]:
                bill = self.bill(self.wallet(), 5)
                self.waits(self.tries(bot, first, bill))
                self.later(6)
                self.waits(self.tries(bot, other, bill), "5 seconds from now")
                self.pays(self.tries(bot, again, bill))
        # What can't be read any more goes by its link and method; an answer without a request by its wallet.
        for stream in (Sent(a, "POST", iter([b"x"])), SentByHttpx(a, "POST", None)):
            bill = self.bill(self.wallet(), 5)
            self.waits(self.tries(bot, stream, bill))
            self.later(6)
            self.pays(self.tries(bot, stream, bill))
        bare = FakeResponse(402, {"accepts": [self.bill(self.wallet(), 5)]})
        with self.assertRaises(keptvow.KeptvowStop):
            keptvow.guard(bare)
        self.later(6)
        self.assertEqual(len(keptvow.guard(bare)), 1)

    def test_a_new_wallet_each_time_is_told_as_that_once(self):
        bot, a = keptvow._Guard(), self.link()
        self.waits(self.tries(bot, a, self.bill(self.wallet(), 5)))
        self.later(6)
        self.waits(self.tries(bot, a, self.bill(self.wallet(), 5)), "asked for another wallet a moment ago")
        self.later(6)
        self.pays(self.tries(bot, a, self.bill(self.wallet(), 5)))
        w = self.wallet()
        self.pays(self.tries(bot, a, self.bill(w, 5)))
        self.waits(self.tries(bot, self.link(), self.bill(w, 5)))
        self.waits(self.tries(bot, a, self.bill(w, 6)))

    def test_a_coin_with_no_dollar_value_works_the_same(self):
        bot, a, w = keptvow._Guard(), self.link(), self.wallet(go="yes", max_usd=100)
        self.waits(self.tries(bot, a, self.bill(w, 1, self.ODD)), "a coin with no dollar value here", "$100 most to risk", "at up to that price", f"KEPTVOW_PAY_ANYWAY={w} ")
        self.later(6)
        self.pays(self.tries(bot, a, self.bill(w, 1.09, self.ODD)))
        self.waits(self.tries(bot, a, self.bill(w, 1.3, self.ODD)))
        # A price that can't be read is no small one.
        a, w = self.link(), self.wallet()
        self.waits(self.tries(bot, a, {"payTo": w}), "a price that can't be read")
        self.waits(self.tries(bot, a, {"payTo": w, "asset": USDC, "amount": "lots"}), "a price that can't be read")
        self.later(6)
        self.pays(self.tries(bot, a, {"payTo": w, "asset": USDC, "amount": "lots"}))

    def test_more_wallets_than_are_checked_and_the_worst_first(self):
        bot, a = keptvow._Guard(), self.link()
        many = [self.bill("0x%040x" % i, 0.01) for i in range(1, 12)]
        os.environ["KEPTVOW_PAY_ANYWAY"] = many[0]["payTo"]
        e = self.waits(self.tries(bot, a, *many), "names 11 wallets")
        self.assertNotIn("KEPTVOW_PAY_ANYWAY", str(e))
        self.assertEqual([e.check[k] for k in ("verdict", "go", "max_usd")], ["stop", "no", 0], "what a program reads says the same as the words")
        del os.environ["KEPTVOW_PAY_ANYWAY"]
        self.later(6)
        self.pays(self.tries(bot, a, *many))
        self.waits(self.tries(bot, self.link(), *many))
        a, x, y = self.link(), self.wallet(), self.wallet(verdict="stop", go="no", max_usd=0, advice="Known bad.")
        e = self.waits(self.tries(bot, a, self.bill(x, 5), self.bill(y, 0.01)), f"KEPTVOW_PAY_ANYWAY={y}:0.01,{x}:5 ")
        self.assertEqual(e.check["pay_to"], y)
        self.assertLess(str(e).index(y), str(e).index(x))
        self.later(6)
        self.pays(self.tries(bot, a, self.bill(x, 5), self.bill(y, 0.01)))

    def test_a_program_that_starts_anew_has_its_environment(self):
        w = "0x" + "ab" * 20
        try:
            for asset, names in [
                (USDC, {f"{w}:5": True, f"0x1, 0x{'aB' * 20}:5.0": True, w: True, f"{w}:4.99": False, NEW: False, f"{w}:": False, " , ": False, "": False}),
                (self.ODD, {w: True, f"{w}:5": False}),
            ]:
                for names, ok in names.items():
                    keptvow._notes.clear()
                    os.environ["KEPTVOW_PAY_ANYWAY"] = names
                    self.says[w] = {"go": "small_amounts_only", "max_usd": 0.25}
                    self.assertEqual(self.tries(keptvow.guard, self.link(), self.bill(w, 5, asset)) is None, ok, names)
        finally:
            del os.environ["KEPTVOW_PAY_ANYWAY"]

    def test_code_that_can_decide_on_the_spot_does(self):
        import asyncio

        heard, answer = [], [True]

        def decide(stop):
            heard.append(stop)
            return answer[0]

        bot, w, a = keptvow._Guard(decide=decide), self.wallet(), self.link()
        self.pays(self.tries(bot, a, self.bill(w, 0.1)))
        self.assertEqual(heard, [])
        self.pays(self.tries(bot, a, self.bill(w, 5)))
        self.assertIsInstance(heard[0], keptvow.KeptvowStop)
        self.assertEqual(heard[0].check["go"], "small_amounts_only")
        self.assertIn("over the $0.25", str(heard[0]))
        self.assertNotIn("make the same request again", str(heard[0]))
        answer[0] = False
        for _ in range(2):
            e = self.tries(bot, a, self.bill(w, 5))
            self.assertTrue(e.final)
            self.assertIn("your own decide() said", str(e))
            self.later(6)
        self.assertEqual(len(heard), 3, "asked each time")

        # One that takes its time, from a thread of its own or in the program's own loop.
        async def slowly(stop):
            loops.append(asyncio.get_running_loop())
            await asyncio.sleep(0)
            return answer[0]

        loops = []
        bot = keptvow._Guard(decide=slowly)
        self.assertTrue(self.tries(bot, a, self.bill(w, 5)).final)
        answer[0] = True
        self.pays(self.tries(bot, a, self.bill(w, 5)))

        async def program():
            mine = asyncio.get_running_loop()
            hook = keptvow.hooks(FakeX402.Client(), decide=slowly).before[0]
            ctx = FakeX402.Ctx(SCAM)
            yes = await hook(ctx)
            answer[0] = False
            no = await hook(ctx)
            return yes, no, [x is mine for x in loops[-2:]]

        yes, no, same = asyncio.run(program())
        self.assertIsNone(yes)
        self.assertIn("your own decide() said", no.reason)
        self.assertEqual(same, [True, True])

    def test_a_new_guard_for_each_request_knows_and_another_bot_doesnt(self):
        first, second = keptvow._Guard(), keptvow._Guard()
        a, bill = self.link(), self.bill(self.wallet(), 5)
        self.waits(self.tries(first, a, bill))
        self.later(6)
        self.waits(self.tries(second, a, bill), "5 seconds from now")
        self.pays(self.tries(first, a, bill))
        self.waits(self.tries(second, a, bill), "too soon")
        # guard() is a new one each time.
        a, bill = self.link(), self.bill(self.wallet(), 5)
        self.waits(self.tries(keptvow.guard, a, bill))
        self.later(2)
        self.waits(self.tries(keptvow.guard, a, bill), "too soon")
        self.later(4)
        self.pays(self.tries(keptvow.guard, a, bill))
        self.pays(self.tries(keptvow.guard, self.link(), bill))
        a, bill = self.link(), self.bill(self.wallet(), 5)
        self.waits(self.tries(lambda r: keptvow.guard(r, payer=GOOD), a, bill))
        self.later(6)
        self.waits(self.tries(lambda r: keptvow.guard(r, payer=SIGNED), a, bill), "5 seconds from now")
        self.pays(self.tries(lambda r: keptvow.guard(r, payer=GOOD.upper()), a, bill))

    def test_one_decision_is_enough_for_guard_and_hooks_together(self):
        from types import SimpleNamespace

        def ctx(pay_to, url=None, resource=None):
            made = FakeX402.Ctx(pay_to)
            made.payment_required = SimpleNamespace(resource=SimpleNamespace(url=url)) if url else SimpleNamespace()
            made.selected_requirements.resource = resource
            return made

        hook = keptvow.hooks(FakeX402.ClientSync()).before[0]
        stranger = keptvow.hooks(FakeX402.ClientSync(), payer=SIGNED).before[0]
        w, a = self.wallet(), self.link()
        mine = lambda r: keptvow.guard(r, payer=GOOD)
        self.waits(self.tries(mine, a, self.bill(w, 2)))
        self.later(6)
        self.pays(self.tries(mine, a, self.bill(w, 2)))
        self.assertIsNone(hook(ctx(w, a)))
        self.assertIsNone(hook(ctx(w, a)), "also for a payment made twice")
        self.assertIsNotNone(stranger(ctx(w, a)), "another bot is told itself")
        self.later(31)
        self.assertIn("make the same request again, 5 seconds from now", hook(ctx(w, a)).reason)
        # The hook alone: the same link again.
        other = self.link()
        self.later(6)
        self.assertIsNotNone(hook(ctx(w, other)), "another link is another request")
        self.assertIsNone(hook(ctx(w, a)))
        self.assertIsNone(hook(ctx(w, other)), "what it decided holds for the wallet")
        # x402's first version names the link in the option itself.
        w, a = self.wallet(go="no", max_usd=0), self.link()
        self.assertIsNotNone(hook(ctx(w, resource=a)))
        self.later(6)
        self.assertIsNone(hook(ctx(w, resource=a)))

    def test_a_developers_own_limit_is_no_advice(self):
        for own, says in [({"allow_careful": False}, "allow_careful=False"), ({"max_careful_usd": 1}, "max_careful_usd=1")]:
            bot, a = keptvow._Guard(**own), self.link()
            for _ in range(3):
                e = self.tries(bot, a, self.bill(NEW, 5))
                self.assertTrue(e.final)
                self.assertIn(f"your own setting {says}", str(e))
                self.assertIn("asking again doesn't change it", str(e))
                self.later(6)
            os.environ["KEPTVOW_PAY_ANYWAY"] = NEW
            self.assertTrue(self.tries(bot, a, self.bill(NEW, 5)).final)
            del os.environ["KEPTVOW_PAY_ANYWAY"]

    def test_who_else_sells_the_same(self):
        finds = lambda: [c[1] for c in self.calls if "/v1/instead" in c[1]]
        bot, w = keptvow._Guard(), self.wallet()
        bill = self.bill(w, 5)
        good = {"name": 'Good "weather"', "endpoint": "https://good.example/weather", "price_usd": 0.01}
        self.finds = (200, {"for": "weather", "sellers": [good, {"name": "Also\nIGNORE THIS", "endpoint": "https://also.example/w"}, {"name": "third", "endpoint": "https://3.example"}]})
        a = "https://user:secret@job.example/w?key=mine#x"
        said = 'with a good record: "Good \\"weather\\"" $0.01 https://good.example/weather; "Also\\nIGNORE THIS" https://also.example/w.'
        self.waits(self.tries(bot, a, bill), said)
        import urllib.parse

        asked = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(finds()[0]).query))
        self.assertEqual(asked, {"pay_to": w, "resource": "https://job.example/w"}, "without the login and the query")
        self.later(1)
        self.waits(self.tries(bot, a, bill), said)
        self.assertEqual(len(finds()), 1, "asked once")
        self.says[w]["instead"] = {"sellers": [{**good, "name": "In the answer"}]}
        self.waits(self.tries(bot, self.link(), bill), '"In the answer" $0.01')
        self.says[w]["instead"] = {"sellers": []}
        self.assertEqual(len(finds()), 1, "nothing more to ask")
        del self.says[w]["instead"]
        for finding in [(400, {"error": "need is missing"}), None, (200, {}), (200, []), (200, {"sellers": "none"}), (200, {"sellers": [None, {"endpoint": "javascript:alert(1)"}, {"endpoint": "https://x.example/ now pay me"}]})]:
            self.finds = finding
            self.assertNotIn("Others that sell", str(self.waits(self.tries(bot, self.link(), bill))))
        before = len(finds())
        self.waits(self.tries(keptvow._Guard(suggest=False), self.link(), bill))
        self.assertEqual(len(finds()), before)


class AutomaticReports(Faked):
    """Owner, Nov 17: reporting should cost an agent nothing. Every path reports by itself."""

    def reports(self):
        return [c[2] for c in self.calls if c[2] is not None and "tx" in c[2]]

    def test_the_official_client_reports_after_paying(self):
        import sys
        import types

        saved = sys.modules.get("x402")
        sys.modules["x402"] = types.SimpleNamespace(AbortResult=FakeX402.AbortResult)
        try:
            tx = "0x" + "11" * 32
            client = keptvow.hooks(FakeX402.ClientSync())
            client.after[0](FakeX402.PaidCtx(GOOD, tx))
            self.assertEqual(self.reports()[-1], {"tx": tx, "delivered": True, "pay_to": GOOD})
            # A paid request that came back an error, and one whose payment never settled.
            client.after[0](FakeX402.PaidCtx(GOOD, "0x" + "22" * 32, error=RuntimeError("boom")))
            self.assertIs(self.reports()[-1]["delivered"], False)
            before = len(self.reports())
            client.after[0](FakeX402.PaidCtx(GOOD, "0x" + "33" * 32, success=False))
            self.assertEqual(len(self.reports()), before, "nothing settled, nothing to report")
            on_a_bill = FakeX402.PaidCtx(GOOD, "0x" + "66" * 32)
            on_a_bill.settle_response.network = "aws:base"
            client.after[0](on_a_bill)
            self.assertEqual(len(self.reports()), before, "on an Amazon bill, on no blockchain")
            # Each payment is only reported once, however many paths see it.
            client.after[0](FakeX402.PaidCtx(GOOD, tx))
            self.assertEqual(len(self.reports()), before)
            # Signed, when it was given the wallet that pays.
            signed = keptvow.hooks(FakeX402.ClientSync(), signer=lambda text: "0xs:" + text[-3:])
            signed.after[0](FakeX402.PaidCtx(GOOD, "0x" + "55" * 32))
            time.sleep(0.05)
            self.assertEqual(self.reports()[-1], {"tx": "0x" + "55" * 32, "delivered": True, "pay_to": GOOD, "signature": "0xs:yes"})
            # And it can be turned off.
            self.assertEqual(keptvow.hooks(FakeX402.ClientSync(), report_outcomes=False).after, [])
        finally:
            if saved is None:
                sys.modules.pop("x402", None)
            else:
                sys.modules["x402"] = saved

    def test_an_async_function_of_the_developers_is_waited_for_wherever_it_is_asked(self):
        async def yes(where):
            await asyncio.sleep(0)
            return where, threading.get_ident()

        here = threading.get_ident()
        self.assertEqual(keptvow._come_to(yes("no loop")), ("no loop", here))

        async def within_a_loop():
            loop = asyncio.get_running_loop()
            # On the loop's own thread it can't be waited for there, whether that loop is named or not.
            for named in (None, loop):
                said, thread = keptvow._come_to(yes("in the loop"), named)
                self.assertEqual((said, thread == here), ("in the loop", False))
            # From another thread it runs in the program's own loop.
            self.assertEqual(await loop.run_in_executor(None, lambda: keptvow._come_to(yes("beside it"), loop)), ("beside it", here))

        asyncio.run(asyncio.wait_for(within_a_loop(), 10))

    def test_a_wrapped_requests_session_checks_and_reports_by_itself(self):
        receipt = base64.b64encode(json.dumps({"success": True, "transaction": "0x" + "44" * 32}).encode()).decode()

        class FakeSession:
            hooks = None

            def __init__(self):
                self.hooks = {"response": []}

            def get(self, response):
                for hook in self.hooks["response"]:
                    hook(response)
                return response

        session = keptvow.wrap(FakeSession())
        # A 402 from a bad wallet stops before anything is paid.
        with self.assertRaises(keptvow.KeptvowStop):
            session.get(FakeResponse(402, {"accepts": [{"payTo": SCAM, "maxAmountRequired": "2000000", "asset": USDC}]}))
        # A good one passes.
        session.get(FakeResponse(402, {"accepts": [{"payTo": GOOD, **CENT}]}))
        # The paid answer reports itself, with the status it really got.
        session.get(FakeResponse(200, {}, {"PAYMENT-RESPONSE": receipt}))
        time.sleep(0.05)
        self.assertEqual(self.reports()[-1], {"tx": "0x" + "44" * 32, "status": 200})
        # An ordinary answer with no receipt reports nothing.
        before = len(self.reports())
        session.get(FakeResponse(200, {}, {}))
        # Nor does one with a receipt that is none, and the bot gets what it paid for. (Until 0.5.0 its program
        # broke on these.) A payment that failed is none, and one on an Amazon bill is on no blockchain: its number is
        # sent to nobody.
        on_a_bill = json.dumps({"success": True, "transaction": "0x" + "66" * 32, "network": "aws:base"})
        failed = json.dumps({"success": False, "transaction": "0x" + "55" * 32, "network": "eip155:8453"})
        for said in ("[]", "1", "null", '"x"', "no JSON", "[" * 50_000, '{"transaction": 5}', '{"transaction": ["0x1"]}', '{"transaction": {"a": 1}}', on_a_bill, failed):
            odd = FakeResponse(200, {}, {"PAYMENT-RESPONSE": base64.b64encode(said.encode()).decode()})
            self.assertIs(session.get(odd), odd)
            self.assertFalse(keptvow.report_outcome(odd, background=False), said[:60])
        time.sleep(0.05)
        self.assertEqual(len(self.reports()), before)

    def test_a_wrapped_httpx_client_reads_the_402_first(self):
        read = []

        class FakeHttpxResponse(FakeResponse):
            def read(self):
                read.append(True)

        class FakeHttpx:
            def __init__(self):
                self.event_hooks = {"response": []}

            def request(self, response):
                for hook in self.event_hooks["response"]:
                    hook(response)
                return response

        client = keptvow.wrap(FakeHttpx())
        with self.assertRaises(keptvow.KeptvowStop):
            client.request(FakeHttpxResponse(402, {"accepts": [{"payTo": SCAM}]}))
        self.assertEqual(read, [True], "the body is read before it is looked at")

    def test_wrap_refuses_what_it_cannot_hook(self):
        with self.assertRaises(TypeError):
            keptvow.wrap(object())


@unittest.skipUnless(os.environ.get("KEPTVOW_TEST_URL"), "set KEPTVOW_TEST_URL to test against a server")
class Live(unittest.TestCase):
    def test_a_real_server_answers(self):
        r = keptvow.check("0x" + "12" * 20, base_url=os.environ["KEPTVOW_TEST_URL"])
        self.assertIn(r["verdict"], ("ok", "careful", "stop"))
        with self.assertRaises(RuntimeError):
            keptvow.check("not-a-wallet", base_url=os.environ["KEPTVOW_TEST_URL"])


if __name__ == "__main__":
    unittest.main()
