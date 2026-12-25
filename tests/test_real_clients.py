"""keptvow.wrap against the real requests and httpx, with a local server standing in for both a
seller and Keptvow. Skipped where those packages aren't installed (keptvow itself needs neither).
"""

import base64
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

import keptvow

try:
    import httpx
except ImportError:
    httpx = None
try:
    import requests
except ImportError:
    requests = None

SCAM = "0x" + "c3" * 20
GOOD = "0x" + "a1" * 20
TX = "0x" + "44" * 32
USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"


def in_two_alphabets(alphabet):
    """A body whose bytes ask for GOOD, or can't be read, in UTF-8, and ask for SCAM in the alphabet its
    Content-Type names: the one requests and httpx read a text in."""

    def ways(wallet):
        return json.dumps([{"scheme": "exact", "network": "base", "payTo": wallet, "maxAmountRequired": "2000000", "asset": USDC}])

    start = f'{{"accepts": {ways(GOOD)}, "x": "'
    if alphabet == "utf-7":
        hidden = "".join("+" + base64.b64encode(c.encode("utf-16-be")).decode().rstrip("=") + "-" if c in '"{}[]:,' else c for c in f'", "accepts": {ways(SCAM)}, "y": "')
        return (start + hidden + '"}').encode()
    if alphabet in ("shift_jis", "big5", "gbk"):
        # The second byte of a letter there is a backslash: in UTF-8 it goes before the quote and keeps the text open.
        return start.encode() + b"\x95\x5c" + f'", "accepts": {ways(SCAM)}, "y": "z"}}'.encode()
    return f'{{"accepts": {ways(SCAM)}}}'.encode(alphabet)


class Stub(BaseHTTPRequestHandler):
    """Keptvow's answers and a seller's, on one port. Each request is recorded in `seen`."""

    seen: list = []

    def log_message(self, *args):
        pass

    def _send(self, code, body, headers=None):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.startswith("/v1/check"):
            wallet = self.path.split("pay_to=")[1].split("&")[0]
            Stub.seen.append(("check", wallet))
            return self._send(200, {"pay_to": wallet, "verdict": "stop" if wallet == SCAM else "ok", "advice": "test"})
        if self.path == "/scam":
            return self._send(402, {"accepts": [{"payTo": SCAM, "maxAmountRequired": "2000000", "asset": USDC}]})
        if self.path == "/good":
            return self._send(402, {"accepts": [{"payTo": GOOD}]})
        if self.path.startswith("/in/"):
            alphabet = self.path[4:]
            raw = in_two_alphabets(alphabet)
            self.send_response(402)
            self.send_header("Content-Type", f"application/json; charset={alphabet}")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            return self.wfile.write(raw)
        if self.path == "/paid":
            receipt = base64.b64encode(json.dumps({"success": True, "transaction": TX}).encode()).decode()
            return self._send(200, {"result": "here it is"}, {"PAYMENT-RESPONSE": receipt})
        return self._send(200, {"plain": True})

    def do_POST(self):
        sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/scam":
            return self.do_GET()
        Stub.seen.append(("report", json.loads(sent or b"{}")))
        return self._send(202, {"status": "queued"})


class RealClients(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Stub)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        Stub.seen.clear()
        for kept in (keptvow._reported, keptvow._fresh, keptvow._notes, keptvow._handed):
            kept.clear()
        self.ahead, now = 0.0, keptvow._now
        keptvow._now = lambda: now() + self.ahead
        self.addCleanup(setattr, keptvow, "_now", now)

    def expect(self):
        """A stop wallet was checked and stopped, a good one passed, the paid answer reported."""
        time.sleep(0.4)
        self.assertEqual([w for kind, w in Stub.seen if kind == "check"], [SCAM, GOOD])
        self.assertEqual([b for kind, b in Stub.seen if kind == "report"], [{"tx": TX, "status": 200}])

    def jobs(self, post):
        """Two different jobs sent to one link: each is told, and only the one asked for again is paid."""

        def tries(n):
            try:
                return post(n).status_code
            except keptvow.KeptvowStop as e:
                self.assertIn("make the same request again", str(e))
                return "told"

        first = [tries(1), tries(1)]
        self.ahead += 6
        self.assertEqual([*first, tries(2), tries(1), tries(2)], ["told", "told", "told", 402, 402])

    @unittest.skipUnless(requests and httpx, "requests or httpx isn't installed")
    def test_the_same_request_again_is_the_bots_decision(self):
        import asyncio

        link = f"{self.base}/scam"
        for options in ("json", "data", "files"):
            keptvow._notes.clear()
            keptvow._handed.clear()
            job = lambda n: {options: {"job": ("a.txt", f"{n}") if options == "files" else str(n)}}
            session = keptvow.wrap(requests.Session(), base_url=self.base)
            self.jobs(lambda n: session.post(link, **job(n)))
            if options == "files":
                continue  # httpx sends those as a stream: by link and method only
            keptvow._notes.clear()
            keptvow._handed.clear()
            with keptvow.wrap(httpx.Client(), base_url=self.base) as client:
                self.jobs(lambda n: client.post(link, **job(n)))
            keptvow._notes.clear()
            keptvow._handed.clear()

            async def run():
                async with keptvow.wrap(httpx.AsyncClient(), base_url=self.base) as client:
                    loop = asyncio.get_running_loop()
                    await asyncio.to_thread(self.jobs, lambda n: asyncio.run_coroutine_threadsafe(client.post(link, **job(n)), loop).result())

            asyncio.run(run())

    @unittest.skipUnless(requests, "requests isn't installed")
    def test_a_wrapped_requests_session(self):
        session = keptvow.wrap(requests.Session(), base_url=self.base)
        with self.assertRaises(keptvow.KeptvowStop):
            session.get(f"{self.base}/scam")
        session.get(f"{self.base}/good")
        paid = session.get(f"{self.base}/paid")
        self.assertEqual(paid.json()["result"], "here it is", "the body still arrives")
        session.get(f"{self.base}/plain")
        self.expect()

    @unittest.skipUnless(requests and httpx, "requests or httpx isn't installed")
    def test_a_body_in_another_alphabet_hides_nothing(self):
        """Whatever wallet requests or httpx show a program in a body, in either way they give it, was checked."""
        shown = set()
        for alphabet in ("utf-7", "shift_jis", "big5", "gbk", "cp037", "cp500", "utf-16", "utf-16-le", "utf-32", "latin-1"):
            link = f"{self.base}/in/{alphabet}"
            for get in (requests.get, httpx.get):
                answer = get(link)
                for read in (answer.json, lambda: json.loads(answer.text)):
                    try:
                        payee = read()["accepts"][0]["payTo"]
                    except ValueError:
                        continue
                    shown.add((alphabet, payee))
                    Stub.seen.clear()
                    keptvow._fresh.clear()
                    keptvow._notes.clear()
                    try:
                        keptvow.guard(answer, base_url=self.base, suggest=False)
                        self.fail(f"nothing said of {alphabet}")
                    except keptvow.KeptvowStop:
                        pass
                    self.assertIn(("check", payee), Stub.seen, alphabet)
        self.assertGreaterEqual(len({a for a, payee in shown if payee == SCAM}), 8, f"the trick works on them: {shown}")

    @unittest.skipUnless(httpx, "httpx isn't installed")
    def test_a_wrapped_httpx_client(self):
        with keptvow.wrap(httpx.Client(), base_url=self.base) as client:
            with self.assertRaises(keptvow.KeptvowStop):
                client.get(f"{self.base}/scam")
            client.get(f"{self.base}/good")
            self.assertEqual(client.get(f"{self.base}/paid").json()["result"], "here it is")
            client.get(f"{self.base}/plain")
        self.expect()

    @unittest.skipUnless(httpx, "httpx isn't installed")
    def test_a_wrapped_async_httpx_client(self):
        import asyncio

        async def run():
            client = keptvow.wrap(httpx.AsyncClient(), base_url=self.base)
            with self.assertRaises(keptvow.KeptvowStop):
                await client.get(f"{self.base}/scam")
            await client.get(f"{self.base}/good")
            paid = await client.get(f"{self.base}/paid")
            self.assertEqual(paid.json()["result"], "here it is")
            await client.get(f"{self.base}/plain")
            await client.aclose()

        asyncio.run(run())
        self.expect()


if __name__ == "__main__":
    unittest.main()
