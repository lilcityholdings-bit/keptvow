"""Keptvow in Amazon's payment tool (AgentCore payments), for agents built with Strands or LangGraph.

When a tool of the agent's gets a 402 Payment Required, Amazon's plugin (Strands) or middleware (LangGraph)
pays and calls the tool again, all by itself. Just before it signs it asks one function of the developer's, the
`pre_sign_policy` of its settings. That one can say yes or no, but not why: a no ends in "payment failed, do
not retry" (LangGraph), or stops the agent until its program answers (Strands). Here that function asks
Keptvow, the bot reads why as the answer to its own call, and the same call made again pays.

The bot's decision is known by its own conversation: what it was told stands there, with a note of its own, as
the answer to a call whose ID was kept with it. So a program that tries again by itself is no decision, nor is
another bot's, and no seller can write one.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import inspect
import json
import os
import re
from typing import Any, Callable, Iterator, Optional

from . import _asks
from . import _DECIDED_FOR, _NOTES_MAX, KeptvowStop, _field, _Guard, _Held, _link_of, _now, _print_of, report_outcome

# What bots were told, by the note each telling carries; the oldest first.
_told: dict = {}
_NOTE = re.compile(r"Keptvow: not paying yet \(note ([0-9a-f]{8})\)")

# The call of a tool that is being answered, where Amazon's program asks its pre_sign_policy.
_answered: contextvars.ContextVar = contextvars.ContextVar("keptvow_agentcore_call", default=None)


class _App(str):
    """The app's own name, as the developer gave it, with the program of another's that this package works in."""

    inside = ""


def _texts_of(content: Any) -> list[str]:
    """The texts in a tool's answer: one text, or a list of texts and of parts that hold one."""
    parts = [content] if isinstance(content, str) else content if isinstance(content, (list, tuple)) else []
    return [t for t in (p if isinstance(p, str) else _field(p, "text") for p in parts) if isinstance(t, str)]


def _answers_in(messages: Any) -> Iterator[tuple[str, str]]:
    """The tools' answers in a conversation, the newest first: the ID of each one's call, and its text."""
    for message in reversed(messages):
        content, id = _field(message, "content"), _field(message, "tool_call_id")
        if id:  # LangChain's: a message of its own
            yield str(id), "\n".join(_texts_of(content))
        for part in reversed(content) if isinstance(content, list) else ():  # Strands': parts of one message
            answer = part.get("toolResult") if isinstance(part, dict) else None
            if isinstance(answer, dict):
                yield str(answer.get("toolUseId")), "\n".join(_texts_of(answer.get("content")))


def _unfolded(value: Any) -> Any:
    """What a text of JSON says; anything else as it is."""
    if isinstance(value, str) and value.lstrip()[:1] in ("{", "["):
        try:
            return json.loads(value)
        except (ValueError, RecursionError):
            pass
    return value


def _sold_at(payment: dict) -> str:
    """The link the seller says it sells, for a tool whose call names none."""
    for said in [payment.get("body"), *(t for h in _asks.header_values(payment.get("headers"), "payment-required") for t in _asks._decoded(h))]:
        try:
            said = said if isinstance(said, dict) else json.loads(said)
            for place in [said, *said["accepts"]]:
                link = place.get("resource")
                link = _field(link, "url") if isinstance(link, dict) else link
                if isinstance(link, str) and link:
                    return link
        except Exception:
            continue
    return ""


class _Call:
    """One call of a tool: what it asks for, and what its conversation shows of what the bot was told."""

    def __init__(self, me: _Guard, name: Any = None, asks: Any = None, id: Any = None, messages: Any = None, loop: Any = None):
        self.me, self.loop = me, loop
        self.name, self.asks, self.id = str(name or ""), asks if isinstance(asks, dict) else {}, str(id or "")
        # Where the conversation can't be read, the clock tells, as for guard.
        self.messages = messages if isinstance(messages, (list, tuple)) and self.id else None
        self.stop: Optional[KeptvowStop] = None
        self.paid = False
        # Whether a telling stands there that this program knows nothing of: it started since, or is another.
        self.told_elsewhere = False
        self._notes: Optional[list] = None

    def known_by(self) -> tuple[str, str]:
        """The link it asks, where it names one, and the whole call as it is known again."""
        # Without its headers: that is where Amazon's program puts the payment. What it sends may be written
        # as JSON or as its text.
        rest = {k: _unfolded(v) for k, v in self.asks.items() if k not in ("url", "method", "headers") and v not in (None, "", [], {})}
        if isinstance(rest.get("parameters"), dict):
            rest["parameters"] = {k: v for k, v in rest["parameters"].items() if k != "headers"}
        url = self.asks.get("url")
        url = url if isinstance(url, str) else ""
        known = f"{str(self.asks.get('method') or 'GET').upper()} {_link_of(url)}" if url else self.name
        return url, f"{known} {_print_of(json.dumps(rest, default=str), '')}" if rest else known

    def told(self) -> list[dict]:
        """What the bot was told in this conversation, the newest first."""
        if self._notes is None:
            self._notes = []
            for id, text in _answers_in(self.messages):
                for note in _NOTE.findall(text):
                    if note in _told and _told[note]["id"] == id:
                        self._notes.append(_told[note])
                    else:
                        self.told_elsewhere = True
        return self._notes

    def decided(self, h: _Held) -> bool:
        """Whether the bot decided this in this conversation, within the hour."""
        return any(d["for"] == h.key and d["until"] > _now() and d["held"].covers(h) for n in self.told() for d in n["decided"])

    def _until_decided(self, request: str, held: list[_Held]) -> tuple[Optional[float], str, Optional[str], Optional[dict]]:
        """As a guard's own (see there), with the conversation in place of the clock: 0 when the bot was told
        all this there, as the answer to this same call; else None, for it is told now."""
        tellings = [n for n in self.told() if n["request"] == request]
        before = [then for n in tellings for then in n["held"]]
        moves = any(n["moves"] for n in tellings)

        def match(h: _Held) -> Optional[_Held]:
            # A seller may name a new wallet each time: once the bot was told that too, any like it will do.
            same = next((then for then in before if then.key == h.key and then.covers(h)), None)
            return same or (next((then for then in before if then.covers(h)), None) if moves else None)

        found = [match(h) for h in held]
        if all(found):
            for h, then in zip(held, found):
                tellings[0]["decided"].append({"for": h.key, "held": then, "until": _now() + _DECIDED_FOR})
            return 0.0, "", None, None
        moved = bool(before) and any(h.wallet not in [then.wallet for then in before] for h in held)
        since = "This link asked for another wallet before. " if moved else "What it asks, or its record, changed since you were told. " if before else ""
        tells = {"held": [h.kept() for h in held], "moves": moved, "request": request}
        return None, since, tellings[0]["from"] if tellings else None, tells

    def note(self, tells: dict) -> str:
        """Keeps what the bot is told as the answer to this call; gives the note to put into its message."""
        if len(_told) >= _NOTES_MAX:
            _told.pop(next(iter(_told)))
        note = os.urandom(4).hex()
        _told[note] = {**tells, "id": self.id, "decided": []}
        return note

    def ask(self, payment: Any) -> Optional[KeptvowStop]:
        """Asks Keptvow about what is about to be signed. None when it can be, else what the bot is to read."""
        payment = payment if isinstance(payment, dict) else {}
        options, unread = _asks.read(payment.get("headers"), [payment.get("body")])
        if not options and not unread:
            unread = ["its answer"]  # something is about to be signed, so it asks for something
        url, request = self.known_by()
        # Who else sells the same is asked by the link; for a tool that names none, by the seller's own.
        sold = url or _sold_at(payment)
        try:
            held = self.me.weigh(options, unread, _link_of(sold) or request)[1]
        except Exception as e:
            if self.me.fail_open:
                raise  # not Keptvow out of reach, but a function of the developer's own
            return KeptvowStop({}, f"Keptvow: not paying. Keptvow could not be reached ({e}), and by your own setting fail_open=False nothing is paid then. Try again later.", True)
        # A payment signed outside any call this knows of is known again by what it is for.
        return self.me.advise(sold, request or _link_of(sold) or held[0].key, held, False, self.loop, self if self.messages is not None else None) if held else None


class _Paid:
    """The answer to a paid request, as far as a tool passes it on: what report_outcome reads of one."""

    def __init__(self, status: int, headers: dict):
        self.status_code, self.headers = status, headers


def _paid_answer(texts: list[str]) -> Optional[_Paid]:
    """The status and the headers in a tool's answer, where the tool passes them on."""
    status, headers = None, None
    for text in texts:
        said = _unfolded(text)
        if isinstance(said, dict):  # Amazon's own http_request, and its MCP gateway
            for number, given in (("statusCode", "headers"), ("httpStatus", "responseHeaders")):
                if isinstance(said.get(number), int) and isinstance(said.get(given), dict):
                    return _Paid(said[number], said[given])
        elif text.startswith("Status Code:"):  # the one of strands-agents-tools, in parts
            number = re.match(r"\s*(\d{3})\b", text[12:])
            status = int(number.group(1)) if number else None
        elif text.startswith("Headers:"):
            receipt = re.search(r"""['"](?:x-)?payment-response['"]\s*:\s*['"]([A-Za-z0-9+/_=-]+)['"]""", text, re.I)
            headers = {"payment-response": receipt.group(1)} if receipt else None
    return _Paid(status, headers) if status and headers else None


class _Settings:
    """What one plugin or middleware of Amazon's was given."""

    def __init__(self, payments: Any):
        self.payments = payments
        self.me: Any = None
        self.reports, self.signer = True, None

    def take_the_slot(self) -> None:
        """Puts the question to Keptvow where Amazon's program asks before it signs, after a function of the
        developer's own. Anew at each call, for the developer may set that one, or other settings, later."""
        config = self.payments.config
        given = config.pre_sign_policy
        if getattr(given, "keptvow", None) is self:
            return
        # One of ours, from a plugin with the same settings, gives its place: only the developer's own stays.
        own = getattr(given, "first", given)

        def ask_keptvow(payment: Any) -> Any:
            if own is not None:
                allowed = own(payment)
                if allowed is not True:
                    return allowed
            call = _answered.get() or _Call(self.me)
            # A second time within one call is a program's, not the bot's: the same answer.
            call.stop = call.stop or call.ask(payment)
            if call.stop:
                raise call.stop
            call.paid = True
            return True

        ask_keptvow.keptvow, ask_keptvow.first = self, own  # type: ignore[attr-defined]
        config.pre_sign_policy = ask_keptvow

    def report(self, result: Any) -> None:
        """Tells Keptvow, in the background, whether a paid request came back, where the tool's answer holds its receipt."""
        answer = _paid_answer(_texts_of(_field(result, "content"))) if self.reports else None
        if answer:
            report_outcome(answer, signer=self.signer, **self.me.asks)


def attach(payments: Any, *, report_outcomes: bool, signer: Any, app: Optional[str] = None, **options: Any) -> Any:
    """See keptvow.agentcore."""
    config = getattr(payments, "config", None)
    in_strands = isinstance(getattr(payments, "hooks", None), list) and hasattr(payments, "init_agent")
    if config is None or not (in_strands or callable(getattr(payments, "wrap_tool_call", None))):
        raise TypeError("keptvow.agentcore takes an AgentCorePaymentsPlugin (Strands) or an AgentCorePaymentsMiddleware (LangGraph), from bedrock-agentcore")
    if not hasattr(config, "pre_sign_policy"):
        raise TypeError("keptvow.agentcore needs bedrock-agentcore 1.25.0 or later: before that, nothing is asked before a payment is signed")
    app = _App(app or "")
    app.inside = "+agentcore." + ("strands" if in_strands else "langgraph")
    me = _Guard(signer=signer, app=app, **options)
    settings = getattr(payments, "_keptvow", None)
    if settings is None:
        settings = _Settings(payments)
        (_in_strands if in_strands else _in_langgraph)(payments, settings)
        payments._keptvow = settings
    settings.me, settings.reports, settings.signer = me, report_outcomes, signer
    settings.take_the_slot()
    return payments


def _in_strands(plugin: Any, settings: _Settings) -> None:
    """Strands: around the plugin's own hook that pays after a tool's answer."""
    hooks = plugin.hooks
    paying = [i for i, h in enumerate(hooks) if "AfterToolCallEvent" in [getattr(t, "__name__", "") for t in getattr(h, "_hook_event_types", None) or ()]]
    if len(paying) != 1:
        raise TypeError("keptvow.agentcore doesn't know this version of bedrock-agentcore: its plugin has no single hook that pays")
    if getattr(plugin, "payment_manager", None) is not None:
        raise ValueError("Call keptvow.agentcore before the plugin is given to an agent: this one belongs to an agent already")
    theirs = hooks[paying[0]]

    def begin(event: Any) -> tuple[_Call, dict]:
        settings.take_the_slot()
        use = event.tool_use
        return _Call(settings.me, use.get("name"), use.get("input"), use.get("toolUseId"), getattr(event.agent, "messages", None)), dict(event.invocation_state)

    def end(event: Any, call: _Call, before: dict) -> None:
        marks, paid = event.invocation_state, f"keptvow_paid_{call.id}"
        if call.stop:
            # Nothing was tried, so nothing failed. What the plugin noted of that, by the call's ID, would stop
            # the agent at its next call.
            for mark in [f"payment_{what}_{event.tool_use.get('toolUseId', 'unknown')}" for what in ("retry_count", "signed", "failure")]:
                if mark in before:
                    marks[mark] = before[mark]
                else:
                    marks.pop(mark, None)
            event.result = {"toolUseId": event.tool_use.get("toolUseId"), "status": "error", "content": [{"text": str(call.stop)}]}
        elif call.paid:
            marks[paid] = True  # what comes next as the answer to this call is what was paid for
        elif marks.pop(paid, None):
            settings.report(event.result)

    if inspect.iscoroutinefunction(theirs):

        @functools.wraps(theirs)
        async def after_tool_call(event: Any) -> None:
            call, before = begin(event)
            token = _answered.set(call)
            try:
                await theirs(event)
            finally:
                _answered.reset(token)
            end(event, call, before)

    else:

        @functools.wraps(theirs)
        def after_tool_call(event: Any) -> None:
            call, before = begin(event)
            token = _answered.set(call)
            try:
                theirs(event)
            finally:
                _answered.reset(token)
            end(event, call, before)

    hooks[paying[0]] = after_tool_call
    if plugin.hooks[paying[0]] is not after_tool_call:
        raise TypeError("keptvow.agentcore doesn't know this version of strands-agents: a plugin's hooks can't be changed")


def _in_langgraph(middleware: Any, settings: _Settings) -> None:
    """LangGraph: around the middleware's own two functions that wrap a call of a tool."""
    theirs, theirs_async = middleware.wrap_tool_call, middleware.awrap_tool_call

    def begin(request: Any, loop: Any = None) -> _Call:
        settings.take_the_slot()
        call, state = request.tool_call, getattr(request, "state", None)
        return _Call(settings.me, call.get("name"), call.get("args"), call.get("id"), state if isinstance(state, list) else _field(state, "messages"), loop)

    def end(call: _Call, result: Any) -> Any:
        if call.stop:
            # A text of the developer's own, from their on_payment_error, stays: after ours.
            own = "\n".join(_texts_of(_field(result, "content")))
            words = str(call.stop) if not own or f"raised {type(call.stop).__name__}" in own else f"{call.stop}\n{own}"
            return result.model_copy(update={"content": words}) if hasattr(result, "model_copy") else result
        if call.paid:
            settings.report(result)
        return result

    @functools.wraps(theirs)
    def wrap_tool_call(request: Any, handler: Callable) -> Any:
        def tool(request: Any) -> Any:
            # An agent inside the tool, with a payment tool of its own, isn't this call.
            within = _answered.set(None)
            try:
                return handler(request)
            finally:
                _answered.reset(within)

        call = begin(request)
        token = _answered.set(call)
        try:
            result = theirs(request, tool)
        finally:
            _answered.reset(token)
        return end(call, result)

    @functools.wraps(theirs_async)
    async def awrap_tool_call(request: Any, handler: Callable) -> Any:
        async def tool(request: Any) -> Any:
            within = _answered.set(None)
            try:
                return await handler(request)
            finally:
                _answered.reset(within)

        call = begin(request, asyncio.get_running_loop())
        token = _answered.set(call)
        try:
            result = await theirs_async(request, tool)
        finally:
            _answered.reset(token)
        return end(call, result)

    middleware.wrap_tool_call, middleware.awrap_tool_call = wrap_tool_call, awrap_tool_call
