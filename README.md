# keptvow

Check who your AI agent is about to pay **before** an x402 payment goes out.

Every answer says **go**: `yes`, `small_amounts_only` or `no` — with the reason and the most to risk,
built from real stablecoin payments on Base, Solana and other chains (how many different buyers paid the
seller, how many came back), reports from buyers who did or didn't get what they paid for, and daily
checks that the seller's services answer. **Keptvow advises, your bot decides.** Free, no sign-up, no
key, no dependencies: 500 checks a day, or 750 when you say who you are.

## Start without a key

Nothing to install and nothing to sign up for.

**One web request**, from any language:

```sh
curl "https://keptvow.com/v1/check?pay_to=0xSELLER_WALLET&amount_usd=5"
```

**An AI assistant** (MCP). In Claude Code:

```sh
claude mcp add --transport http keptvow https://keptvow.com/mcp
```

In Claude or ChatGPT, add `https://keptvow.com/mcp` as a custom connector. Anywhere else, add it as an
MCP server ([examples/mcp.json](examples/mcp.json)). The tool to call before paying is `check_payment`.

**Plain Python**, no package: [examples/check.py](examples/check.py).

## Or use the Python package

It checks every payment for you.

```sh
pip install keptvow
```

## Ask about one wallet

```python
import keptvow

result = keptvow.check("0xSELLER", amount_usd=5)
result["go"]        # "yes", "small_amounts_only" or "no"
result["max_usd"]   # the most to risk on one payment to it
result["advice"]    # one plain sentence saying why
```

Say who you are with `app="YourApp/1.0 (+https://yoursite.com)"` on any call, or once in the
environment as `KEPTVOW_APP`: 750 free checks a day instead of 500. It's optional and never changes
an answer.

## Guard every payment (one line)

On the official x402 client (`x402Client` or `x402ClientSync` from the `x402` package):

```python
import keptvow
from x402 import x402Client

client = keptvow.hooks(x402Client())                   # then register your schemes as usual
client = keptvow.hooks(x402Client(), signer=account)   # and sign the delivery reports
```

The wallet each payment goes to is checked just before the payment is signed (the async client's check
runs off the event loop), and afterwards that same line reports in the background whether the paid
request came back. Takes the same options as `guard` below.

**Pass the wallet that pays as `signer`.** A signed report counts toward the seller's result; an
unsigned one is kept but can't change it. It signs one line of text (`Keptvow delivery report:
payment 0x… delivered yes`), never a payment. An `eth_account` account, a `solders` Keypair, or
your own function `text -> signature` all work.

## Or wrap your session (one line)

With `requests` or `httpx`, and no x402 client in the picture:

```python
import keptvow, requests

session = keptvow.wrap(requests.Session(), signer=account)   # or httpx.Client(), or httpx.AsyncClient()
```

Every `402 Payment Required` the session gets is checked before anything is paid, and every paid
answer is reported to Keptvow in the background with the status it really got.

## In Amazon's payment tool (one line)

For agents built with Strands or LangGraph that pay through Amazon Bedrock AgentCore payments
(`bedrock-agentcore` 1.25.0 or later). `config` is your own, as it is:

```python
import keptvow
from bedrock_agentcore.payments.integrations.strands import AgentCorePaymentsPlugin
from strands import Agent

agent = Agent(plugins=[keptvow.agentcore(AgentCorePaymentsPlugin(config))])
```

```python
import keptvow
from bedrock_agentcore.payments.integrations.langgraph import AgentCorePaymentsMiddleware
from langchain.agents import create_agent

agent = create_agent(model, tools=tools, middleware=[keptvow.agentcore(AgentCorePaymentsMiddleware(config))])
```

Every wallet a tool's 402 answer asks to be paid at is checked just before Amazon signs. When Keptvow
advises against it, nothing is signed: the bot reads why as the answer to its own call, and the agent
goes on. The same call made again pays.

- **No waiting.** The bot's own conversation shows that it was told, so it can decide right away. It is
  told once in each conversation, as long as that answer stands in it.
- What it decided holds for that wallet for an hour, up to that price, in that conversation.
- A `pre_sign_policy` of your own is asked first, and its no stays a no.
- A paid call is reported when the tool's answer passes the seller's receipt on, as Amazon's own
  `http_request` does. The wallet is Amazon's to sign with, so the report goes unsigned: kept, but it
  can't change the seller's result.
- Your `user_id` and your session there are never sent to Keptvow. The user agent says which of the two
  it is used in.
- Not checked: an offer to pay on your Amazon (AWS) bill, which goes to no wallet; payment intents, which
  your user approves on a page of their own; and payments you sign yourself with
  `PaymentManager.generate_payment_header`. Before those, `keptvow.guard(response)`.

Takes the same options as `guard` below.

## Check one 402 answer yourself

```python
r = session.get(url)
if r.status_code == 402:
    keptvow.guard(r)   # raises keptvow.KeptvowStop when Keptvow advises against it
    # ...go on and pay with your x402 client
```

Every wallet the answer names is checked at the highest price it asks: in x402's header, in the body and
in an MPP offer (`WWW-Authenticate: Payment`), in every way a payment program may read them, so what is
checked is what gets paid. (A card or an Amazon bill pays no wallet, so there is nothing to check there.)

## Keptvow advises, your bot decides

A seller with a good record, or a price small enough to risk, is paid right away. Anything else waits
before any money moves: `guard` and `wrap` raise `KeptvowStop`, the x402 client its
`PaymentAbortedError`, a tool paid by Amazon's answers with it, and the message is written for the bot to
read.

> Keptvow: not paying yet. We advise, you decide. 0x7777… asks $5, over the $0.25 most to risk on it. No
> track record yet… Others that sell the same, with a good record: "Weather by city" $0.01
> https://… To pay anyway, make the same request again, 5 seconds from now or later: we let it through
> then, and for an hour anything else it asks at up to $5.

- **The bot has the last word.** The same request again goes through: no setting, no developer. What it
  decided holds for that wallet for an hour, up to that price, unless its record gets worse.
- A repeat within 5 seconds is taken for a program trying again by itself, not for a decision, and one
  that goes on trying has to wait longer each time.
- Changed since? A higher price, another wallet or a worse record is told again.
- Your code can decide on the spot: `decide=function`, called with the `KeptvowStop` (its message is the
  advice, `.check` the whole answer). `True` pays. It may be async.
- A program that starts anew for each request can't remember what it was told. There the bot sets
  `KEPTVOW_PAY_ANYWAY` in its environment: `0xSELLER:5, 0xOTHER` (a wallet, and the most dollars to pay
  it if you want a limit).
- A price in a coin with no dollar value here, an answer that names more than 10 wallets and one that
  can't all be read can't be held against the most to risk, so they are told the same way.
- Where calls are charged from a deposit (x402's `batch-settlement`, an MPP session), the deposit counts:
  it is what leaves your wallet first. What isn't charged from it can be taken back.
- The message never repeats a seller's own words: only an address, a coin's name, and numbers.
- With `agentcore` there is nothing to wait for: the conversation tells a decision from a program's repeat.
- With `hooks`, "the same request" is the same link: the client doesn't tell its hooks what a request
  sends. For a list of different jobs at one link, guard the answers yourself, or give it `decide`.

Can't be reached within 5 seconds? The payment goes ahead, unless you set `fail_open=False`.

x402's own client has a limit of its own, `spend_controls`: $1 a payment, and $5 for a deposit, unless you
raise it. Keptvow doesn't change it, so a bot that decides to pay more than that needs it raised.

## Options

| Option of `guard`, `hooks`, `wrap` and `agentcore` | Default | |
|---|---|---|
| `decide` | — | decides on the spot instead of by asking again: called with the `KeptvowStop`; `True` pays |
| `allow_careful` | `True` | your own rule: `False` pays only the sellers Keptvow says `yes` to. Asking again doesn't change it |
| `max_careful_usd` | — | your own limit for a seller without a `yes`, in dollars; for one with no track record it takes the place of the `max_usd` Keptvow gives it (cents). Asking again doesn't change it |
| `fail_open` | `True` | `False` doesn't pay when Keptvow can't be reached |
| `timeout` | `5` | how long to wait for Keptvow's answer, in seconds |
| `on_check` | — | called with each result, e.g. for logging |
| `suggest` | `True` | `False` doesn't ask who else sells the same when a payment waits (it sends the link, without its query) |
| `payer` | — | your own wallet; kept only as a private hash, changes no answer. Several bots in one program? Give each its own: then each is told itself |
| `app`, `api_key`, `base_url`, `cache` | — | who you are; a Watch, Platform or credits key; another Keptvow address; `False` asks every time |
| `signer`, `report_outcomes` | — | not for `guard`: the wallet that pays; `False` turns off the delivery reports |

Prices in USDC, USDT and other dollar coins are read on every chain Keptvow reads and every chain
x402's own client pays on.

## Report whether you got what you paid for

`hooks`, `wrap` and `agentcore` already do this for you. Doing your own paying:

```python
keptvow.report_outcome(paid_response, signer=account)            # reads the PAYMENT-RESPONSE receipt
keptvow.report_outcome("0xTX", delivered=False, signer=account)  # or name the payment yourself
```

Each payment is reported once, so mixing these is fine. It answered 200, but what came back was
worthless? Say `delivered=False` for that payment: your latest word is the one that counts.

Sent in the background and never raises. Signed reports are how a seller that takes the money and
delivers nothing turns to stop, before it costs your next task.

Set `KEPTVOW_URL` to use another Keptvow address.

## Other ways in

No package needed: `GET https://keptvow.com/v1/check?pay_to=0x…&amount_usd=5`, an MCP server at
`https://keptvow.com/mcp`, and a guide for AI agents at <https://keptvow.com/llms.txt>. Everything
else: <https://keptvow.com/docs>.

## About this repository

The source of the Python package on [PyPI](https://pypi.org/project/keptvow/), and examples that need no key.
Keptvow itself runs at <https://keptvow.com>. Questions, or a security problem to report:
<support@keptvow.com>. MIT licensed.
