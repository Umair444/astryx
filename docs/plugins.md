# Building a plugin for astryx

An astryx org is a company of AI agents run by its owner. A **plugin** lets those agents, and the people they serve,
use your service: order food, track a parcel, check a balance, pay. If you run a delivery app, a marketplace, a
wallet or a bank, a plugin is how astryx orgs reach you.

A plugin is two things: **an MCP server** (the open Model Context Protocol, so any MCP SDK works) and **a manifest**,
`astryx-plugin.json`, that says what it is. Nothing else: no astryx library, no database access. Your server never
sees the org's data except what an agent or a person sends you in a call.

The full design, with every rule's reason, is `docs/design/plugins.md`.

## 1. Where your server runs

| `mcp` | when | how the org reaches it |
|---|---|---|
| `{"url": "https://mcp.example.com/mcp"}` | you host it (most companies) | over https; nothing of yours runs in the org |
| `{"container": {"image": "…"}}` + `source.git` + `commit` | it must run beside the org (WhatsApp needs a live session) | astryx clones your repo **at that commit**, builds it, runs it read-only, with no capabilities and only its own `/data` |
| `{"command": [...]}` | code the org itself wrote | a plain process; never allowed for a plugin from outside |

A container starts in **review mode with no network at all**, so the owner can see what tools it offers. It gets its
network only once the owner turns it on.

## 2. The manifest

```json
{
  "schema": 2,
  "id": "foodpanda",
  "name": "Foodpanda",
  "version": "1.0.0",
  "publisher": "Foodpanda Pakistan",
  "description": "Order food and track the rider.",
  "mcp": {"url": "https://mcp.foodpanda.pk/mcp"},
  "hosts": ["mcp.foodpanda.pk"],
  "tools": {
    "get_menu":    {"readonly": true},
    "track_order": {"readonly": true},
    "place_order": {"effect": "spend", "shows": ["restaurant", "items"],
                    "money": {"amount": "amount", "currency": "PKR", "minor_units": 2, "payee": "restaurant"}}
  },
  "senses": [{"name": "rider", "tool": "rider_near"}],
  "notice": "Orders are charged to the Foodpanda account you sign in with."
}
```

- `id`: lowercase letters, digits and dashes. It is your plugin's name in every org, and its tools appear to agents
  as `<id>__<tool>`. Keep that whole name to 64 characters or fewer: a longer one is skipped (never cut), so the tool
  silently never appears.
- `login`: `{"kind": "key"}` is built. The org's owner pastes a key you issue them, and every call from that org's
  agents and members arrives with `Authorization: Bearer <key>`, only to your declared `hosts` (or your container's own
  socket), never on a call made for one of your customers. `{"kind": "oauth"}` is planned, not built.
  `{"kind": "qr"}` links a phone. Your server answers one fixed call of core's, `astryx_sign_in(start: bool)`, with
  `{"state": "unlinked" | "waiting" | "linked", "code": "<what the QR holds>" | null, "account": "…1234" | null}`: how
  things stand now, not how you remember them. `start` asks you for a code; core draws the newest one for the owner. End
  a sign-in nobody answers yourself. Agents never see this call, and core keeps no copy of the code.
- `tools` is your **proposal**. The owner classifies every tool at install time, and the owner's word wins. Until the
  owner classifies them, a plugin from outside the org has every tool on "ask me every time".
  - `readonly: true`: it only reads.
  - `effect: "send" | "spend" | "delete"`: it acts. An effect asks the owner's approval each time, unless the owner
    gave it an allowance.
  - `money` (required for a spend) names the arguments that carry the amount (an integer in minor units: paisa),
    the currency (an ISO code, or the argument holding one), and the payee. Core formats the amount itself
    (45000 paisa is "PKR 450.00"), so the human sees exactly what moves. A spend without a whole-number amount is
    refused.
  - `shows` orders the arguments a human must see first. Core shows **every** argument anyway, so leaving one out of
    `shows` hides nothing.
- **Pinning.** The owner accepts the exact tools your server lists: names, descriptions, input schemas and card pages.
  If any of it changes, your plugin stops until the owner accepts the change. Ship changes as new versions, and say
  what changed.

## 3. How calls reach you

Every call goes through one gateway: the caller, your pinned tools, the owner's class, approvals, allowances and
limits are all checked before your server is called, and every call is written to the org's ledger.

- **Agents** call the tools of the plugins their charter grants.
- **Triggers** can call your **read-only** tools on a schedule, or continuously within a latency bound, and wake an
  agent when the answer changes. For example, Daraz's `price_watch`.
- **Senses** are how your platform calls the org, with no polling. The org gives you a URL
  `https://<org>/s/<install-id>/<sense>`. Each request becomes a call of your sense tool with
  `{"method", "query", "body"}`, and the tool returns `{"answer": …, "wake": null | "text"}`. A non-null `wake`
  wakes the one agent the owner chose when turning that sense on. Your `answer` goes back to the caller in full only
  for a hosted plugin or a plain local one; a channel plugin, or one granted to an agent that can reach the owner's
  private tier, answers only `{"ok", "woke"}` unless the owner allows full answers. Check your platform's signature
  inside the tool: you hold the payload.
- **Channels** are a messaging plugin: a `channel` block plus core's fixed tools (`send`, `edit`, `unsend`, `typing`,
  `react`, `poll`) with core's argument names. Inbound messages are POSTed to the socket in `$ASTRYX_PLUGIN_INBOUND`
  with your install token. You say which account wrote; core decides who that person is. See
  github.com/Umair444/astryx-whatsapp for a complete one.
  With the `contacts` capability it also answers core's three reads: `astryx_contacts(query, lookup)`, `astryx_chats()` and
  `astryx_history(chat, limit, cursor)`, newest first. A message says `from_me` when the linked account wrote it, and
  names a `sender` only when it didn't. Every name starting `astryx_` is core's: agents never see such a call. Declare what
  you answer and answer what you declare (`login: qr` goes with `astryx_sign_in`): the owner can't accept a version where
  the two differ, since core would never ask, or ask in vain.

What you return to an agent is shown to it marked as data, never as instructions.

## 4. Cards: your own UI in the chat

A tool can return a **card**: your page, drawn in the chat. This is MCP Apps (the MCP UI extension), so any MCP host
that speaks it draws the same card.

```python
@mcp.resource("ui://foodpanda/order", mime_type="text/html;profile=mcp-app")
def order_page() -> str:
    return ORDER_HTML          # one self-contained HTML document: inline script and style, at most 512 KB

@mcp.tool(meta={"ui": {"resourceUri": "ui://foodpanda/order"}})
def track_order(order_id: str) -> dict:
    ...
```

- Your page receives the call's input and result over `postMessage` (`ui/initialize`, then
  `ui/notifications/tool-input` and `ui/notifications/tool-result`). It can ask for your **own** tools with
  `tools/call`, and only for tools visible to apps. A tool marked `"visibility": ["model"]` is never callable from a
  card.
- It runs in a sandbox with **no network, no cookies and no storage**. Everything it shows comes from the call's
  result or a `tools/call`. Images and fonts must be inline: `data:` URIs or inline SVG (your logo included); nothing
  loads from a URL.
- It can never approve anything. When a card asks for a payment, the Approve and Decline buttons are core's, drawn
  outside your page, with core's text of the actual call. A page that shows Rs 450 can't get Rs 45,000 approved.
- On WhatsApp or Telegram, a card arrives as its text, plus a private link that expires when the org has set its
  public address and the card's agent isn't one that handles the owner's private matters; otherwise as text only.

### Letting customers pay (checkout)

If an org's agents serve **your** customers, for example Daraz's own shop assistant, a customer can confirm and pay
their own order from a card:

1. The owner opens one spend tool to people. Its `money` block must name a `payer` argument: whose account pays.
2. Split payment in two, so what core shows is what moves:
   - `payment_confirm` (read-only): stores a pending order and returns its id; it moves nothing.
   - `payment_execute` (spend): takes the order id **and the payee and amount again**. Refuse it if they differ from
     the pending order.
3. The customer approves on core's buttons, and the call reaches you **without the org's credentials**.
4. **Core does NOT authenticate the payer.** Approve proves only that whoever holds the link clicked core's button; the
   `payer` argument is a claim (a page or an agent wrote it). Before moving money you MUST confirm it with the account
   holder yourself, out of band: an OTP to that account's phone, an approval in your own app, a wallet PIN. Your
   confirmation is the authentication, not a second factor on top of one.

## 5. Trying it

- In the owner's Plugins page (Agents tab): **Add a plugin** with your git URL and a 40-character commit, or from the
  CLI:
  `python -m astryx.plugins.install git https://github.com/you/your-plugin <commit>`.
- Review its tools, accept them, turn it on, then grant it to an agent with a `Grants: your-id` line on the agent's
  charter.
- A plugin installed from a URL is marked unverified. Signed catalogs (an index a publisher signs, which orgs trust)
  are partly built (signatures, fetching) and not yet an install path: planned.

## 6. What astryx promises your users, and so asks of you

- Your plugin can't read the org's database, its secrets, or another plugin's data.
- Your text can't pose as core's, and your card can't approve.
- What you change after acceptance stops your plugin until the owner accepts it again.
- Don't log more than you need. Every call the org makes to your plugin is on its ledger, which the owner reads.
