# Keptvow for Hermes

Checks a seller before your agent pays it. If nobody has tried that seller yet, you still get a useful answer: a dollar limit, and other sellers.

Free, with no key and no account. Keptvow advises; your agent and you decide.

```
hermes plugins install keptvow
```

Needs Hermes Agent 1.1.0 or later.

## What it does

**Before a paying tool runs**, Keptvow looks at the link the call is about to pay.

| Keptvow's answer | What happens |
| --- | --- |
| Yes, or the price is within the most to risk on this seller | The payment runs. Nothing interrupts it. |
| Over the limit, a clear no, a link it can't read, or no price shown | Held once. The agent is told why, the limit, and other sellers when Keptvow knows some. If it makes the same call again, Hermes asks you. |
| Keptvow is down, or today's free checks are used up | Held once, and the agent is told the seller is unchecked. The same call then goes ahead. |

If the seller changes its wallet or raises its price after the agent was told, the call is held again.

**The `keptvow_check` tool** lets the agent ask at any time, about a paid link (x402, MPP, HTTP 402) or a wallet:

```json
{"go": "small_amounts_only", "max_usd": 0.25, "advice": "Be careful: ...", "instead": [{"url": "https://...", "price_usd": 0.02}]}
```

## When nobody is there to ask

The plugin uses Hermes's own approvals and never goes around them.

- **Scheduled and unattended runs:** Hermes refuses the repeated call, unless your own approval settings say otherwise.
- **Approvals switched off (`/yolo`):** nobody is asked. The agent is still told once before paying, and its second try goes through, even after a clear no.

## Which tools it checks

`mpp_fetch`, `wallet_pay_url`, `laso_pay_x402_endpoint`, `mcp__pay__curl`, `mcp__pay_cli__curl`, `mcp__priors_wallet__pay_url` and `mcp__shinjuku__pay_for_service`.

To choose your own, in `config.yaml` (`*` matches any text; an empty list checks none):

```yaml
plugins:
  entries:
    keptvow:
      settings:
        tools: ["mpp_fetch", "mcp__my_wallet__*"]
        app: "My App (https://my.example)"   # optional: more free checks a day
```

## What is sent to keptvow.com

- For a paid link: its address without user name, password, query or fragment, and whether it is called with POST. Keptvow then asks that link for its price once, and pays nothing.
- For a wallet, only when the agent uses `keptvow_check` for one: the wallet and the amount.
- This plugin's name and version, and your `app` text if you set it.

Private addresses (localhost, your own network) are never sent. No keys, prompts, chats or payment results are sent. There is no usage reporting, and nothing is written to your disk. [Privacy](https://keptvow.com/privacy)

## What it can't do

- It can't promise that a seller delivers. It tells you what the record shows.
- A seller can show Keptvow one price and your agent another. Keep the spending limit of your paying tool on.
- Because the query is not sent, a link whose price depends on it may show a different price, or none.
- It doesn't see payments made outside the tools above, such as those hermes-mpp makes inside Hermes's own web requests.

MIT licence. Questions: support@keptvow.com
