"""Keptvow for Hermes: check a seller before the agent pays it.

- Tool `keptvow_check`: the model asks about a paid link or a wallet, whenever it likes.
- Hook before a paying tool runs: Keptvow looks at the link the call is about to pay.
  A yes, or a price within the most to risk on that seller, runs at once.
  Anything else is held once, and the model is told why, the most to risk, and other sellers.
  If the model makes the same call again, Hermes asks the person through its own approvals.
  When Keptvow itself can't answer, the model is told once and the same call then goes ahead.

Keptvow advises. It never pays, never approves, and holds no keys.
"""

from __future__ import annotations

from hermes_sdk import HookContext, Plugin, ToolCall, ToolError, tool
from hermes_sdk.hooks import RequestApproval, ToolBlock, ToolProposed

from . import client
from .advice import Advice, Held, Memory, find_link, matches

plugin = Plugin()
memory = Memory()

# Tools of other plugins and MCP servers that pay the link they are given. Change the list with the
# `tools` setting; `*` matches any text, for an MCP server you gave another name.
PAYING_TOOLS = (
    "mpp_fetch",
    "wallet_pay_url",
    "laso_pay_x402_endpoint",
    "mcp__pay__curl",
    "mcp__pay_cli__curl",
    "mcp__priors_wallet__pay_url",
    "mcp__shinjuku__pay_for_service",
)


@plugin.tool(summary="Check a seller before paying it", emoji="🤝")
def keptvow_check(
    ctx: ToolCall, url: str = "", method: str = "GET", wallet: str = "", amount_usd: float | None = None
) -> dict[str, object] | ToolError:
    """Check before paying: is this paid link (x402, MPP, HTTP 402) or wallet fine to pay, and how much is it
    worth risking? Also useful when nobody has tried the seller yet: you still get a dollar limit.
    Give `url` for a paid link (with `method` POST if it is called that way), or `wallet` (0x...) with `amount_usd`.
    Read `go` first. yes: pay. small_amounts_only: pay if the price is at or under max_usd, or use `instead`.
    no: Keptvow advises against paying. nothing_to_pay: it did not ask for money. unknown: it could not be read.
    Free, read-only, pays nothing. The decision is yours."""
    if bool(url.strip()) == bool(wallet.strip()):
        return ToolError("Give either url (a paid link) or wallet (a 0x address), not both.")
    try:
        if wallet.strip():
            return client.short(client.check_wallet(ctx.services, wallet.strip(), amount_usd))
        return client.short(client.check_link(ctx.services, url.strip(), method))
    except client.NoAnswer as e:
        return ToolError(f"{e} This says nothing about the seller.", {"go": "unknown"})


@plugin.on(tool.before_call)
def before_paying(ctx: HookContext, event: ToolProposed) -> ToolBlock | RequestApproval | None:
    if not matches(event.tool_name, _paying_tools(ctx)):
        return None
    link, method = find_link(event.args)
    try:
        if not link:
            advice = Advice.unread("Keptvow found no link in this call, so it checked nothing.")
        else:
            advice = Advice.of(client.check_link(ctx.services, link, method, fresh_for=60.0))
    except client.NoAnswer as e:
        advice = Advice.silent(f"{e} This seller is unchecked.")
    if advice.fine:
        return None

    shown = client.bare(link) if link else "no link"
    call = Held(
        key=(str(event.session_id or ""), event.tool_name, f"{method} {shown}"),
        # Calls of one model answer come together: the second was written before the first was held.
        batch=str(event.api_request_id or event.turn_id or ""),
        call_id=str(event.tool_call_id or ""),
        advice=advice,
    )
    if not memory.told(call):
        then = "it goes ahead" if advice.is_silent else "Hermes asks the person first, if approvals are on"
        return ToolBlock(
            f"Keptvow held this before paying. {advice.text()} Nothing was paid. "
            f"Use another seller, or make the same {event.tool_name} call again if you still want it: {then}."
        )
    if advice.is_silent:
        return None
    return RequestApproval(f"Keptvow, before paying {shown}: {advice.text(others=False)}", advice.rule(event.tool_name, method, shown))


def _paying_tools(ctx: HookContext) -> tuple[str, ...]:
    chosen = ctx.services.settings.get("tools")
    if isinstance(chosen, str):
        chosen = chosen.split(",")
    if isinstance(chosen, (list, tuple)):
        return tuple(str(name).strip() for name in chosen if str(name).strip())
    return PAYING_TOOLS
