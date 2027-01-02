# Plugins: everything is an MCP

*The direction set by the owner on 2026-12-11/12 (goal 12922), designed with seed, abstractor-1, abstractor-2 and an
outside adviser. It widens the channel-only plugin work (#34): #34's manifest, store, catalog signing and Plugins
screen are the base. Astryx gets purer, not bigger: core keeps only what enforces the walls, and every capability on
top of it arrives as a plugin. The owner's first rule for the code: simple, general, pure functions in the middle,
effects only at the edge.*

## 1. The idea

Every function in astryx is an MCP tool. A **plugin** is a manifest (`astryx-plugin.json`) plus an MCP server that
holds no database connection. It adds tools to an org, the triggers and senses built on them, and the skills that
teach agents to use them.

| word | what it is | who starts it |
|---|---|---|
| **tool** | an MCP function | an agent, when it decides to |
| **trigger** | the org sending a packet out: pulse calls a tool with bound arguments; a non-empty result wakes an agent | pulse, on a schedule or continuously |
| **sense** | an API the org serves: the world calls in, the plugin's tool answers, and wakes an agent only when it says a threshold crossed | the outside world: a webhook, an app, a platform |
| **composite** | a DAG of tools registered as a tool (`mcp/compose`, `dags/*.json`) | whoever calls it |
| **channel** | a plugin with a `channel` block: send/edit/react/poll tools, inbound as a sense, an address format core routes on | people talking |

Perception is free; attention costs a wake. A heartbeat, a SQL watch, a 9 AM wake-up and "the rider is 2 minutes away"
are not four kinds of code: each is a tool plus who calls it and with what.

**Core** keeps the wire, identity and the door, the gateway, limits, pulse, approvals, routing and the tier. Core's own
MCP servers (`mcp/registry.json`: astryx, org, memory, channels, compose…) speak the same MCP and carry the same
per-tool facts (`readonly`, `effect`) in `registry.json` itself, but they are core: they hold the DSN, are never
uninstalled and are not sandboxed. **A plugin is exactly what holds no DSN.**

## 2. The whole system is seven pure functions

Everything a plugin touches passes through these. Each is a pure function of its inputs, tested with fixtures; the
effects are only the three at the bottom.

```
plan(manifest, policy, installed)            -> InstallPlan | Refused         §4  what to fetch, build, pin, write
admit(caller, tool, grants, pins, law,
      usage, tree)                           -> Call | Approve | Deny(why)    §5  every tool call, any caller
due(trigger, now, stats)                     -> bool                          §6  schedule, latency bound, no overlap, backoff
wake(trigger_state, result)                  -> ([Wake], trigger_state)       §6  sql and plugin tools: watch's fold; python: its own
ingress(event, routes, identities)           -> WireRow | Reply | Drop        §7  a sense or a channel's inbound; a plugin never says "owner"
egress(row, routes, caps)                    -> [PluginCall]                  §8  a reply out to a channel: sign, split files and polls
light(recent_calls)                          -> ok | relogin | limited | unknown   §9

effects: the MCP call (through the gateway, one ledger row each) · a wire insert · starting a process (systemd / arun)
         · redeem: consume an approval row, or reserve an allowance charge, in ONE conditional statement with the
           call's ledger row (`… WHERE used_at IS NULL`, `… WHERE spent + $amount <= cap`, under a row lock);
           no row returned, no call
```

One rule binds the pure layer to the edge: **whatever `admit` allows against a budget is redeemed atomically at the
edge.** `admit` decides from a snapshot; two calls on one snapshot must not both spend the same rupee. Its arm runs on a
real Postgres (two concurrent spends against one allowance, exactly one succeeds), because no fixture can show a race.

The host that runs plugins only moves bytes between these and the effects. Target size: `ingress` and `egress` about
150 lines each, the host under 150.

## 3. Use cases this must hold

A design change that breaks a row is wrong. "Grade" says whether the wall is prevention or detection where it differs.

| # | who | what | how |
|---|---|---|---|
| U1 | **Foodpanda** (hosts its MCP) | order food from any org | `mcp.url`; `login: oauth`; `get_menu` read-only; `place_order` needs approval or a standing allowance (§5) |
| U2 | Foodpanda | "rider is near" with no polling | a sense: Foodpanda calls the org's sense URL; its tool decides the threshold and wakes the order's agent |
| U3 | **Daraz** | shopping, order status, price drops | tools; a trigger template `price_watch` (read-only, schedule optional); a sense for order updates |
| U4 | **A bank / wallet** | balance, statements, payments | `balance` read-only; `pay` always approval or allowance, never bindable to a trigger |
| U5 | **Slack / Discord / Telegram** | a channel | `channel` block; send/edit/react/poll tools with names and schemas core fixes; inbound a sense into core's ingress |
| U6 | **WhatsApp** | a channel that needs a live socket | its own repo and container outside astryx, cloned at a pinned commit (§10) |
| U7 | **A solo developer** | a plugin from a laptop | sideload a folder or a git URL; unverified badge; same manifest |
| U8 | **An org** | a composite its agents built | a DAG is a tool of the org; publishing one as a plugin is §15 |
| U9 | **The owner** | "wake me at 9 AM" | a trigger with a schedule and no tool (a heartbeat) |
| U10 | **An analyst agent** | wake when a metric passes 5σ | a trigger on core's `sql.watch` with the query as its argument; no schedule = continuous within the bound |
| U11 | **A phone app / a platform** | ask the org something at code speed | a sense whose tool answers from what the plugin itself holds; the org's own data goes out only through the federation door |
| U12 | **A local org behind NAT** | receive a webhook | the sense URL is on the relay, which forwards to the org's long-poll |
| U13 | **The public site** | one plugin, 10,000 orgs | one manifest, per-org install and secrets; hosted MCP, or arun's pooled sandbox per call; a connection plugin (WhatsApp) is one container per linked org, metered against that org |
| U14 | **A member / an agent with a limit** | spends within its share | every call charged to the entity that caused it; refused past the limit, fails closed (§11) |
| U15 | **This org on upgrade** | keeps working | today's servers, triggers, sensors and bridges keep running; nothing is removed until its plugin passes the old path's tests on a live org |
| U17 | **Daraz / a wallet** | a branded payment confirmation for its customers | a card (§8b): their page; core's Approve with core's text of the call's `shows`; the viewer's own grants; a signed, expiring link on WhatsApp |
| U16 | **A hostile or careless plugin** | rug pull, flood, leak, injection | pinned hash; owner-classified effects; latency bound; plugin text never under a trusted name; unattended doors read-only; secrets only in the gateway (on the cog; locally, reconciled detection, §5); the tier gate (§5) |

## 4. The manifest, and `plan`

One file, `astryx-plugin.json`, schema 2. A schema-1 file (#34's channel manifests) is read as a schema-2 channel
plugin.

```json
{
  "schema": 2,
  "id": "foodpanda", "name": "Foodpanda", "version": "1.0.0", "publisher": "foodpanda.pk",
  "description": "Order food and track deliveries.", "icon": "icon.svg", "readme": "README.md",
  "shelves": ["food", "shopping"],

  "mcp": { "url": "https://mcp.foodpanda.pk/astryx" },

  "tools": { "get_menu": {"readonly": true}, "track_order": {"readonly": true}, "place_order": {"effect": "spend"} },
  "triggers": [ { "name": "daily_menu", "tool": "get_menu", "schedule": "0 9 * * *", "args": {"city": "$setting.city"} } ],
  "senses":   [ { "name": "rider_near", "tool": "rider_near" } ],
  "skills":   [ "skills/ordering.md" ],

  "login":    { "kind": "oauth", "scopes": ["orders"] },
  "settings": [ { "key": "city", "type": "string", "label": "City", "required": true } ],
  "hosts":    [ "mcp.foodpanda.pk", "foodpanda.pk" ]
}
```

**Where the code is**, exactly one of:

- `mcp.url`: the publisher hosts its MCP server (streamable HTTP). Nothing of theirs runs on our machines.
- `mcp.command` + `source`: a process in a sandbox.
- `mcp.container` + `source`: a container, built from the source's Dockerfile or pulled by digest (#34's container
  flags: read-only, capabilities dropped, memory/cpu/pids caps, its data folder and core's socket its only mounts).

`source` is `{"git": url, "commit": "<40 hex>"}`, `{"package": url, "sha256": hex}`, or a local path (a sideload). A
version is a commit or a hash; "latest" never reaches an install.

**tools** adds what astryx needs to know about each tool the server lists: `readonly`, `effect` (`send`, `spend`,
`delete`), for an effect, `shows`: the arguments core's Approve shows first (§8b), and for a spend, `money`:
`{"amount": <arg>, "currency": <arg> | "PKR", "minor_units": 2}`, which arguments are the money and in what units. **These are the publisher's proposal, never the authority.** At install the owner sees them and accepts or
changes them; that classification is what `admit` reads. For a plugin not shipped in the repo, a tool the owner has
not classified needs approval on every call. On a hosted `mcp.url`, "read-only" can't be verified (we can't see their
server): binding such a tool to an unattended trigger is trust in the publisher, and the install screen says so.

**triggers** and **senses** are templates the plugin offers; the org turns each on, and an agent can make its own from
the plugin's read-only tools. `$setting.<key>` may be a whole argument value, nothing else.

**skills** are markdown files in the plugin, loaded by agents granted it. **cards** (`ui://` pages, §8b) are listed by
the server like tools and pinned with them.

**login**: `oauth`, `qr`, `key`, or `none`. A key goes into the plugin's secrets. A `qr` plugin owns its sign-in, because
only it knows its session: core asks (`astryx_sign_in`), draws the code, and remembers nothing.

**settings**: #34's typed fields; a `secret` one goes to the vault.

**hosts**: the only places it may reach. Enforced for sandboxed processes. For a container it is a declaration until a
filtering egress proxy exists, and the install screen says so.

**inbound**: `webhook` (a platform calls the sense URL) or `connection` (the plugin holds a socket and posts to core).

**shelves**: labels for browsing the store (food, shopping, finance, channels…). Core reads nothing from them.

**channel**: #34's block unchanged: title, person and thread prefixes, group/dm id patterns, capabilities, markup,
link.

`plan(manifest, policy, installed)` validates the manifest, checks the site policy (§12) and the names and prefixes
already taken, and returns what to fetch, what to build, the **pin** (one hash over the tool list, with names,
descriptions and input schemas, plus the skills' bytes) and the rows to write; or a refusal in words. The effects that
follow (clone, build, write the store) are dumb.

## 5. Every call, and `admit`

Every plugin tool call, by an agent, by pulse or by a sense, goes through one gateway. Today that is a module in the
org's services; on the public cog it is arun's gateway, with the same `admit`.

`admit` answers Call, Approve or Deny, from:

Today none of this exists on main: agents call the servers in `mcp/registry.json` directly over stdio. `decide.py` is
the pure half; the gateway module is build step 3, and the advisory grading below is what it will be locally.

- **the caller**, known from the transport and never from an argument (an agent's harness session, pulse acting for a
  trigger's agent, a sense acting for its agent, a person pressing a card's button);
- **the door**: `agent` and `card` are attended (their approvals reach a human); `pulse` and `sense` are unattended and
  reach only read-only tools; any other door is denied, so a new one fails closed until it is placed;
- **grants**: the agent's `Grants:`, extended to plugins;
- **pins**: the server's current tool list must hash to the pinned one, or nothing is called until the owner accepts
  the diff;
- **the law**: an effect tool needs an approval row for **this exact call** (the row stores a hash of the tool and
  its arguments; a changed argument is a new call). An approval is single-use: the gateway consumes the row
  atomically with the call, so an approved message or payment can't be replayed. Unless a standing allowance covers it ("Foodpanda may spend up
  to Rs 3,000 a day"): one approval for a budget, not one per order. An allowance raises the law's external-spend
  line, so only the owner sets one, recorded as a row; no agent or member role can. An allowance names the entities
  it covers: by default `agents` (§11's agents root), never members (a member spending the org's money is an owner
  act under local.md too). An allowance is used only by an agent under a covered node, or by a member it names; a
  person never, and no other kind of entity either. This is decided by the caller's own kind, never by node names, so
  a new grouping (a team of members) or a customer charged under the agent that serves it can't reach the owner's
  money. A caller outside them, a member or a customer viewing a card, never spends it and gets the approval
  path instead. A money allowance is summed in
  the tool's declared `money` units and currency; a spend tool without a `money` block gets no allowance, so every
  call is denied: core can't show what it spends, so there is nothing honest to approve. When the owner classifies a
  tool as a spend, the install screen asks for its money block;
- **the tier**: granting a third-party plugin to an agent that can reach the human-personal tier is an owner-only act,
  recorded as a row. The gateway can't read meaning in arguments, so this is detection-grade: the grant is the gate;
- **the schema**: an argument the pinned input schema doesn't declare is denied, so a key the plugin ignores can't
  ride into the approval's hash or the card;
- **usage and the entity tree**: the caller and each of its ancestors must have room (§11).

**Locally, the gateway is advisory.** An agent at the org's uid with Bash can skip `admit`: call a plugin's socket
directly, or a hosted server with the login it can read. Such a call writes no ledger row, so the ledger alone isn't
even detection. Detection needs a source the gateway doesn't feed: a container plugin's own call log (outside the
agent's reach), or a hosted publisher's own history (its orders, its payments) read by a read-only tool. Steward
reconciles both against the ledger, and a plugin call with no ledger row is a flag. The reconciler ships with the
gateway. Its source must be one the agent can't edit: the publisher's history, or a log shipped off the container as it
is written to a sink the org's uid can't write. A container's own log is not: an org user in the `docker` group can
`docker exec` into it, which is root-equivalent. Where neither exists, local detection is best-effort, and the install
screen says so. On the cog, agents can reach plugins only through the gateway, so there it is the wall.

**How strong the rows are.** Approval and allowance rows are prevention on the cog, where agents hold no database
connection. On a local org an agent at the org's uid with the DSN could insert either: detection there, like the
secrets below.

On Call, the gateway attaches the org's own login secret for that plugin, calls with a hard timeout, strips that
secret from whatever comes back, measures the latency (its own clock), and writes one ledger row (who, tool, args
hash, ms, ok, bytes).

**Secrets, honestly graded.** On the public cog plugins run in arun's sandbox and secrets live only in the gateway:
prevention. On a local org a process plugin runs as the same Unix user as the org, so an env without secrets is
detection-grade (the filesystem is readable). Locally, a sideloaded process plugin therefore runs as a container or
its own user. Only plugins shipped in the repo, or written by the org itself, run as plain processes.

**The agent's door (as built).** `mcp/plugins/server.py`, held by every resident (mcp/registry.json, who: every). It
lists only the plugins the agent's `Grants:` line names, the owner accepted and turned on, each tool as
`<plugin>__<tool>` with the plugin's own description and schema. Every call goes through `G.run` as
`{entity: agent:<ASTRYX_AGENT>, via: agent}`, the caller from the spawn's environment, never an argument. A call that
needs the owner returns at once ("waiting for the owner's approval (#id)" with core's card); the agent's turn ends, the
owner decides on the Plugins page, the answer arrives on the wire, and the SAME call then runs once. A plugin id on a
`Grants:` line is a plugin grant, not an unknown server. Locally an agent at the org's uid could start the server under
another name (detection, as the rest of §5); on the cog the gateway is a service of its own.

**The owner's page (as built).** `observatory/api/plugins.py`: list, review (what the server lists now against the
accepted pin: `decide.review`), accept (`decide.acceptable`: only the pin just shown, every tool classified, a spend
only with its money block), enable, and the waiting approvals. Every DECISION needs the owner signed in, never the
machine key: any process at the org's uid, agents included, can read that key from `.env`. The asker never approves
its own call; an approval is the same single-use, pin-bound, expiring row the gateway consumes, refused once its
plugin's tools have moved; a decline is terminal, and the asking agent hears either way as a wire row. Locally a
same-uid process could still forge a session or write the row itself, so approvals are detection-grade here. The
reconciler (H3, as built) is ONE instrument of that detection, and its domain is the ledger: every ledger row says what
let it run (`plugin_calls.class` and `basis`:
read, approval, allowance, channel, written by redeem), and the view `plugin_unexplained` lists every effect whose
basis doesn't hold (none; an approval row not approved and consumed for exactly that call; an allowance basis with no
allowance; an effect claiming to be a read) and every approval consumed with no call. It detects ledger rows that
contradict the approvals; it is BLIND to a forgery written consistently (a call row and a matching approved, used
approval written together) and to a call that never reaches the ledger (an agent at the org's uid speaking to a
plugin's socket directly, §8: detection-grade). Open (abstractor-1 R2): a second instrument that counts what the PLUGIN
served (tools/call served == plugin_calls rows over a window; a bypass shows as served > ledger); not cheap while the
socket is reachable at the org's uid, so not claimed. The watch (armed at deploy): its alarm goes to the owner's
surface with steward beside it, never only the gateway's builder, and it reports how many calls it examined with the
count it found ("0 of 412", never a bare 0). On the cog the gateway's own database role is the wall. A standalone org (no `cog` block) has no
signed-in owner, so nobody there can accept, enable or approve: it fails closed, and the key door is not reopened for
it. Its owner's path is to seat the org on a cog (a cog of one is enough); this org is seated (measured 12-12).

**Install (as built).** `astryx.plugins.install`: fetch (a git repository at its pinned commit, the HEAD checked, or a
folder), then `plan` judges, then the store, the code folder (regular files only, no link out) and, for a container,
the build. The pin recorded is where it was fetched from, never what the manifest says of itself. An installed plugin
is off and not accepted. A container starts in review mode, with no network at all, so the owner's review can ask what
tools it offers and nothing else; turning it on restarts it on the org's network, and off sends it back to review.
Building from source runs the publisher's Dockerfile steps inside docker's build sandbox before anyone accepts
anything: that is what building someone's code is, and why a catalog may ship a digest-pinned image instead. A process
plugin (the repo's or the org's own only) is never built and is started by systemd. The owner's page installs from a
git URL and a 40-hex commit; the CLI is `python -m astryx.plugins.install`.

## 6. Triggers, `due` and `wake`

Pulse already claims due triggers by cron and evaluates each by kind. The change is one column pair:

    triggers.tool  text    -- "<plugin>.<tool>" or "core.<tool>"; NULL = a heartbeat
    triggers.args  jsonb   -- the bound arguments

Every existing row keeps working: `heartbeat` is a schedule with no tool; `sql` is core's SQL watch (read-only
transaction, 5 s, as now); `python` is core's python check (30 s, as now). A plugin tool's row has `kind = 'tool'`.

**Core trigger tools are core, not plugin tools.** `core.*` never passes through `admit`, and the plugin rules below
(read-only binding, unattended doors, backoff, silent errors) don't apply to them. A python check acts while it is
evaluated (run_check, run_backup, econ_rollup, its own `ctx.say`), so applying them would stop the org's guards. A
crashing python check keeps today's behaviour: it wakes its agent with "check crashed: …" on every fire and still
delivers its durable wakes. A broken guard must stay loud.

**For a plugin tool**, `due(trigger, now, stats)` decides whether to call now:

- **The schedule is optional.** None means continuous: every tick the bound allows.
- **The latency bound** (the owner's rule): never faster than k × the tool's measured average latency (k = 4 to start),
  whatever the cron says.
- **No overlap**: a call still running skips the tick. "Running" is the gateway ledger's open call for the trigger,
  with a timeout, so a crash can't leave it stuck.
- **Backoff**: repeated failures double the interval, up to an hour. A trigger is never deleted. A tool that answers
  with an error (MCP's `isError`) has failed: it counts toward the backoff and wakes no one with its error text.
- **A per-org ceiling** on trigger calls in flight.
- Only tools the owner classified read-only may be bound.
- A wake from a plugin tool's result is written as from `plugin:<id>`, never `pulse`. The body is the plugin's text,
  marked as data, never instructions.

`wake(trigger_state, result)` returns the wakes and the next state. SQL watches and plugin tools share one fold:
today's `watch.step` (`new`/`while`, `renag`, `after_for`, `once`), over the result's rows (`rows_of`). Python checks
keep their own: a check returns `(fire, state, wakes[])`, each wake with its own recipient, thread, intent and
`supersede`, through `hold()`. That passes through untouched.

Pulse ticks once a minute today; "continuous" means every minute within the bound until pulse runs its own loop.
Pushed data is not a trigger: if a value arrives by itself (a NOTIFY, a webhook, a stream), it is a sense.

**The land, as built.** Simpler than a backfill: the core kinds name no tool (their kind IS their core tool), so every
existing row and every writer that predates plugins stays valid without a change. One CHECK, added at once (every row
already satisfies it): `kind IN (heartbeat, sql, python) ⇒ tool IS NULL AND args IS NULL`, and
`kind = 'tool' ⇒ tool IS NOT NULL, a <plugin>.<tool> name, never core.*, args an object`. The set of core trigger
tools is therefore closed by construction: no row can reach a core tool through `tool`. `schedule` stays NOT NULL;
a tool trigger with no schedule given is written as `* * * * *`, which is continuous at pulse's one-minute tick and
still never faster than the latency bound. One ordering still holds: pulse code from before this land raises `unknown kind` on a tool
row, so no tool row may exist before this pulse runs. It holds because only the trigger tool and the `trigger` MCP
schema, landing in the same commit, can write one. When goal 12238 adds `triggers_kind_known`, its list includes
`tool`.

A tool trigger's call has its own short timeout (5 s), and one tick spends at most 20 s on tool calls in all; past
that, the rest wait for the next tick, so a hanging plugin can't make the org's guards late. A trigger that can't run
(its plugin gone, a deny, a tool list that moved) wakes its agent once per new reason, in core's text; a moved tool
list also reaches seed for the owner's queue.

## 7. Senses and channel inbound, `ingress`

A sense is an endpoint the org serves; its handler is a plugin's tool:

    POST/GET  /s/<install id>/<sense>   -> admit -> <plugin>.<tool>(params, payload)
                                        <- {"answer": …, "wake": null | "text"}

- The install id is random and unguessable, never an agent's or org's name. Core maps it to the org and the agent the
  org chose when it turned the sense on. Core rate-limits each install id. The plugin can check its platform's
  signature in its tool, since it holds the payload.
- The answer goes back to the caller at code speed. It is made only from what the plugin holds. `core.*` tools are
  never sense handlers, so a sense can't become a door to the org's data; that is the federation gateway's job,
  introduction-first and signed.
- **Who may answer.** A handler that holds a DSN (every `sensors/<agent>/*.py`, any core code) may only acknowledge:
  core replaces what it returns with `{"ok", "woke"}`. So does a plugin that is a channel, or that is granted to an
  agent that can reach the tier (it may hold what that agent sent it). Such a sense answers in full only with its own
  owner-only row, which is detection-grade for the same reason as §5. A hosted plugin answers in full: what it holds
  is already on its publisher's side. `ingress` decides this from the handler's kind and the rows, a pure check. The rule is on the new door,
  `/s/<install id>/`. Core code that calls a sensor function in-process (the ear calling `hear`) is core and reads
  the full return.
- **Reading the org's own store is a tool, not a sense.** The world calls a sense; an in-org reader calls a tool.
  Today one in-org script reads a sense's answer over loopback (a login helper reads `GET :8460/seed/notifications`
  for an OTP). It moves to a core tool (`core.notifications.read`, tier-scoped like the store it reads). The legacy
  loopback route `/{agent}/{name}` keeps answering in full until the census of its callers is empty. The census is
  `command grep -rn '8460' --include=*.{py,sh,mjs,ts,tsx,service}`, estate included.
- A non-null `wake` is one wire row from `plugin:<id>` to the sense's agent (data, never instructions).
- `sensors/<agent>/*.py` (served by `astryx-senses` today) are the org's own senses, written by its agents: the same
  route table with a local handler.
- Behind NAT the sense URL is the relay's, which forwards to the org's long-poll and signs the forward as federation
  does.

A channel's inbound is the same path with core's `ingress` as the handler: `ingress(event, routes, identities)`
decides the route, the sender's identity (from what people linked themselves; a plugin can never say "owner"), the
closed-chat rule, and returns the wire row, a reply, or a drop. This is #34's `/v1/inbound` logic as a pure function.

## 8. Channels and `egress`

Core keeps, for every channel, what today's bridges and #34's host keep: routing, identity, addresses, the door,
progress bubbles, polls, file embeds. A channel plugin adds the `channel` block. Its `send`, `edit`, `react`, `poll`,
`typing` and `unsend` are MCP tools whose names and input schemas core fixes, so every channel answers the same calls.
`egress(row, routes, caps)` turns a pending wire row into those calls: the door check, the sender's signature, files
and polls split out, a bubble edit when the channel can edit.

**As built (step 6).** `astryx.plugins.channel` is the pure half: `parse` (a plugin's event: its kind, the chat, the
account that wrote; a plugin never names a sender), `ingress`, `tally` (a vote), `chat_of`, `egress`, `result_of`.
`bridges/channels.py` (unit `astryx-channels`, written by init once a channel plugin is installed) is the one host for
every channel plugin; it moves bytes between those and the effects every chat bridge already shares (`common.py`: the
route book, `identity_of`, `link_reply`, the doors, `wire_chat`, the receipt, `progress.py`'s bubble).

- **The calls and their arguments**, the same on every channel: `send(chat, text)`, `send(chat, file={name, data})`,
  `edit(chat, message_id, text)`, `unsend(chat, message_id)`, `typing(chat)`, `react(chat, message_id, emoji)`,
  `poll(chat, question, options, multi)`; each answers `{"message_id"}` (`poll` also `{"poll_id"}`).
- **Core's channel door.** The host calls through the gateway as `{entity: "core:channel", via: "channel",
  channel_of: <plugin>}`. `admit` lets that door reach only its own channel's fixed calls, without an approval (the
  wire's door already decided the reply may go); the pin, the declared-arguments check and the ledger still apply,
  so a channel whose tools moved stops delivering and every send is a `plugin_calls` row.
- **Inbound** is a POST of `/in` on `<plugins>/<id>/core/inbound.sock`, core's own folder (a container sees it
  read-only at `/astryx/inbound.sock`: it can connect, never replace the socket), with the install's token. The socket
  names the plugin; the same token over the host's loopback port is refused. Each lane binds its socket in its own try:
  a broken path is that lane down, loudly, on `/health`, never the host down for every channel. The socket-to-plugin
  binding is prevention for a container; a process plugin runs at the org's uid and can reach any lane's socket and
  token, so for it this is detection-grade, as §5 grades it.
- A local plugin's own MCP socket takes any client at the org's uid: the same grade as today's `docker exec
  wacli-sync`, detection only (§5).
- **Prefixes.** A channel plugin takes no prefix a channel row holds and none of the wire's own (`manifest.WIRE_OWN`:
  obs, chat, room, arun, tier, plan, each with the module that mints it). The oracle checks each minter still mints
  its prefix, and that every 2-4 letter prefix on the live wire is a channel's or the wire's own.
- **Where a row goes** (`target`): its thread's chat, else its person's (un-threaded or an auto-minted `t-`) when the name is a chat id, else, on the home channel, the doorbell (an unclear destination lands with the owner, never a third party; one known
  difference from the bridge: a typed `wa-<x>@s.whatsapp.net` on a `t-` thread goes to that chat, which core never mints); a thread chat id
  that fits neither of the channel's shapes is refused, the row dead with the reason (2026-07-25: a name reached a
  stranger); a named thread of another surface is left pending; the HOME channel alone rings the owner's doorbell
  (un-threaded or `t-` rows to the owner: the sender's home route, else seed's, never a guess).
- **Inbound rules** beyond §7: a mention-only route (`"wake": "tagged"`) takes only what the plugin marks `addressed`
  (it tags our account or replies to ours), decided before any media is fetched; a reaction is the owner's signal only,
  on a message an agent sent. As in the built-in bridges, a vote has no closed-chat check, and a stranger writing on a
  closed connection still renews it.
- **Channel fields** for the platform's quirks: `edit_window` (seconds a message stays editable: the bubble is posted
  anew before it ages out) and `tombstones` (an unsend leaves a trace, so a finished bubble is closed with one line).
- Not yet: a hosted channel's inbound (it can't reach the socket; it will come through its sense, §7). The host is
  about 290 lines against a target of 150: the receipt, the doorbell and the poll's loud failure are kept whole rather
  than split out.

**The observatory does not change.** The channel screen and the channels on the floor read the channel table, built
from the built-in channels plus every installed channel plugin. A person sees the same screen whether WhatsApp is the
old bridge or the plugin.

## 8b. Cards: a plugin's own UI in the chat

A tool can answer with a card as well as text: a payment confirmation, an order with the rider on a map, a receipt.
This is MCP's own extension for UI (MCP Apps): the tool's result names a `ui://` resource, an HTML page the plugin
serves, plus the data to draw. Nothing new is invented, and any MCP host that speaks MCP Apps draws the same card.

- **Where it is drawn.** In the chat, beside the run that produced it, from the org's separate front origin
  (public-astryx wall 4): a sandboxed frame under a content security policy. It can never read the session or call
  the API as the person viewing it.
- **What it may do.** Show. A card can ask for a tool call (a "Track order" button) through the host. That call is
  admitted as the **person viewing the card** (the front's signed session, with that person's role, grants and
  limits), never as the agent that produced it. A viewer with no grant is denied, whatever the card asks for. A card
  asks only for **its own plugin's** tools: the host knows which frame asked and stamps it, so Daraz's card can't read
  the person's bank balance and pass it to Daraz. A card's script can ask on load, with no gesture, so its reads are
  the page's, not the person's; only its approvals reach the human.
- **What it may never do.** Approve, or say what is being approved. When a card is about an effect (Daraz's "Pay
  Rs 4,500"), the Approve and Decline buttons are core's, drawn outside the frame, and their text is core's too. An
  effect tool names the arguments a human must see before approving (`shows` in its manifest entry: payee, amount,
  currency), and core's button renders the actual call ("Approve Rs 45,000 to X"), never what the frame draws. It
  renders **every** argument: `shows` only orders them, and the rest sit under "details", so a publisher can't hide
  one by leaving it out. Money is formatted from the declared `minor_units` and currency, never the raw number (45000
  paisa is Rs 450.00). A page that shows Rs 450 can't get Rs 45,000 approved. For a spend, core's money line always comes first, then the payee;
  any string an argument carries is shown quoted, as data, with control and bidi characters removed. A spend whose
  amount isn't a whole number in minor units is refused: there is nothing honest to show.
- **Money (arun's client pattern).** arun's client guide sets the shape: the model is not the authority for money. A
  payment plugin splits it into `payment_confirm` (stores a pending form, returns its id, moves nothing) and
  `payment_execute`, which takes the form id **and the payee and amount again** (its `shows`). The plugin refuses an
  execute whose payee or amount differ from its form, so what core showed is what moves. No turn waits on the human:
  the agent's turn ends after `payment_confirm`, and the approval arrives on the wire as a reply that wakes it.
- **How strong, honestly.** Core's approval is ONE key. The gateway carries it to the plugin as a token it signs and
  the plugin verifies: one key checked twice. It is prevention on the cog (agents hold no database connection or
  signing key) and detection on a local org (an agent at the org's own uid can reach both). A real second key is the
  publisher's own check of the human: a wallet PIN, an OTP in their app. It needs nothing of ours. Payment plugins
  should require one, and the install screen shows whether a plugin does.
- **Whose approval.** A person other than the owner may approve an effect only when they are its payer, paying from
  their own account with the publisher (a customer confirming their own order). An effect paid with the org's money
  or the org's keys stays the owner's (local.md's external-spend line).
- **On a channel.** WhatsApp and Telegram can't draw HTML. The card arrives as its text fallback (every card carries
  one) plus a link to the same card on the org's front. The link is signed for that one recipient and expires; it is
  never a plain id. The approval comes as a poll or a reply whose text is core's, with the same `shows` values.
- **For an org's own customers.** When Daraz runs an org whose agents talk to Daraz's customers, the cards are how
  those customers see a confirmation: the same card, the same front origin, the same rules above.
- **Who a card's call is (settled with abstractor-1, 70048).** The VIEWER: `member:<x>` from the signed session, or
  `person:<id>` from a card token minted at delivery that binds {the call, the plugin, the viewer, an expiry}, so a
  forwarded link carries one card and no more. Grants are the producing agent's grants ∩ the card's own plugin ∩ its
  app-visible tools, never the agent's alone (a stranger must not be the agent's deputy). A member is an attended door
  (approval for anything not read-only). A person reaches read-only tools directly and anything else only through an
  owner allowance that names that tool for `person:*` (default closed, never inherited from the agent); the payer's
  own order is that allowance's case. Limits roll up person → the route's agent → org, so each stranger is capped
  first and the agent's limit still caps them all. What a card does reaches the agent as a wire row (data). The proxy
  origin differs from the front's, and on a cog from every other org's.
- **MCP Apps, as the spec binds us** (stable 2026-01-26): a tool's `_meta.ui.resourceUri` (`ui://`); the page is read
  with `resources/read`, mimeType `text/html;profile=mcp-app`, its `_meta.ui.csp` and `permissions`; JSON-RPC over
  postMessage (`ui/initialize`, `ui/notifications/tool-input` and `tool-result`, `tools/call` from the view); a tool's
  `visibility` without "app" is never callable from a card; a web host uses a sandbox proxy (two frames, two origins)
  and builds the CSP from the declared domains only (default `connect-src 'none'`).
- **As built (cards 1-5).** `gateway.pin_now` is the one pin: card pages read with `resources/read` (ui:// only, the
  exact mimeType, at most 512 KB, within the call timeout; anything else fails the plugin closed), each tool's card uri
  and visibility in its pin and hash, a card-less plugin pinned exactly as before. An agent's call of a card tool
  records a `plugin_cards` row keyed by a random capability (never its id), and the agent embeds `[[card:<key>]]`. The
  chat draws it (`chat/card/CardEmbed.tsx`) from the page the server serves only while the plugin still serves the
  SAME bytes under the SAME accepted pin, with core's CSP as the first child of `<head>` (no network at all).
- **Why srcdoc meets the spec's sandbox-proxy MUST.** The proxy exists so the page and the host are different origins.
  A `srcdoc` frame with `sandbox="allow-scripts"` and no `allow-same-origin` has an OPAQUE origin, different from every
  origin: no cookie, no storage, no session, no parent DOM. Keep it so in both directions: adding allow-same-origin
  hands the page the observatory's origin, and a proxy domain buys nothing an opaque origin lacks.
- **Measured in a real browser (12-12, `devtools/card_browser_proof.py`, headless Chromium over CDP).** The observatory
  serves no CSP of its own, so a srcdoc frame inherits none (curl -I, 12-12: the cog's front :8090, its org route
  /o/astryx/ and the org's own backend :8190 send no Content-Security-Policy; a tunnel in front of them is the one place
  left that could add one). A framed card completes the MCP Apps handshake and gets its
  result; it can't use storage (opaque origin); its fetch is blocked, and the control (the same page without core's
  CSP) reaches the network, so the block is core's CSP. If the front ever sends a CSP without inline scripts, cards go
  dead: the fix then is the spec's own separate card origin, never loosening the front's CSP.
- **A card's own calls (step 6, settled 70061):** the caller is `card:<id>/<viewer entity>` (the id, never the key: an
  entity lands in ledgers members read), rolling up card+viewer → viewer → the drawing agent → org, per call, so two
  viewers of one card charge two viewer nodes. Its approval reads "asked by a card's page (drawn by <agent>), viewed by
  <viewer>" in core's text outside the frame; the asker rule stays as it is for agents.
- **A person's link (as built).** A channel can't draw a card: the channel host turns `[[card:<key>]]` into the card's
  text (`card.summary`, the plugin's words, marked and bounded) and, when the org names its front (`ASTRYX_FRONT_URL`)
  and the card's agent doesn't reach the tier, a link `<front>/card/<token>`. The token is signed with the org's
  release key under its own domain and names ONE card id, ONE viewer (`person:<the row's recipient>`) and an expiry
  (6 h); it never carries the card's key. The link's GET is core's own page that reads nothing until a click in a
  browser (a platform's preview crawler is every link's first viewer: it reads no card and spends no read); the click
  POSTs the token (`/api/cards/open`, `/api/cards/call`, public, the token their only key). A person reads only: an
  effect is refused outright (an owner allowance for people is not built), and nothing is asked of the owner. A card
  whose agent reaches the tier, or whose label can't be read, never opens for a person and its channel text carries no
  link. Residue: an allowance-covered effect runs with no approval, so it notifies its agent on every call, bounded by
  the card's 30 a minute and the allowance's own limit (the owner's opt-in; abstractor-1 70076).
- **No card key leaves the org.** Every surface that renders a body outward calls `common.cards_for` first (the
  channel host and the six bridges: discord, email, frontends, sms, telegram, whatsapp; an oracle arm censuses every
  `split_files(` in bridges/): a card becomes its text and, where allowed, a person's link. The canvas web chat and the
  federation envelope (sync paths) put a mark in its place. Not outward, so not censused: bridges/arun.py (our own
  agents). Two layers strip an unknown card (the per-card replace and a final strip): either alone keeps the key in.
- **A customer pays their own order (the Daraz case; settled with abstractor-1, 70086; built, v1: the payer pays).**
  `plugin_allowances` gains `for_people` and `tool`. For v1 it is allowed only for a SPEND tool whose money block
  declares a `payer`; reads stay as they are, and nothing else lets a stranger act. One pure `may_decide(row, decider,
  tool)` says who decides an approval: the owner decides any; `person:x` decides only one asked by `card:<id>/person:x`
  for such a tool; nobody else (the asker rule is untouched: `card:17/person:x` is never `person:x`). A `for_people`
  call carries NO org secret. Core does NOT authenticate the payer (corrected 12-13, abstractor-1 G1): the card has no
  network or storage, so the customer signs in nowhere in this flow; the person's Approve proves only a click on core's
  button by whoever holds the link, and `payer` is a claim. The publisher must confirm it with the account holder out of
  band (an OTP to that account, an approval in its own app) before moving money: that confirmation is the
  authentication. A publisher that charges the payer's own account needs none of ours; one that can't work
  without the org's credential would charge the org, so its row must carry a money cap from the org's allowance and the
  owner's text says "can charge THIS org's account, up to <cap> a day". The payer approves on core's buttons on the
  link's page, through the same conditional UPDATE (first decision wins). As built: `POST /api/plugins/{id}/people`
  (signed owner; `D.payer_tool` refuses anything but a spend naming its payer); `POST /api/cards/decide` (the token,
  bound to its own card: another card's link can't decide it, even the same person's); the link's page draws core's
  Approve/Decline outside the frame with `decide.render`'s text and then runs the SAME call once. A `for_people` row is
  never an allowance in `law()`: it spends nothing of the org's. The org-pays variant (a capped row) is not offered yet.
- **Who reads a card now:** the owner; a signed-in member who can SEE a message embedding it, by the same predicate
  every wire read of theirs passes (`observatory.api.scope`: the agents they reach, and of people's own chats only
  theirs), so a card reaches exactly whoever its message reaches and a key alone opens nothing; their calls run as
  `card:<id>/member:<them>` (an attended door: anything but a read waits for the owner); a person, only with a token
  bound to that one card, and a card drawn by an agent that reaches the tier
  (`sense.holds_tier`'s rule) is never given a person token, like any release of the tier. Until then both are refused.
  A card's own calls (step 6, as built): `POST /api/plugins/cards/{key}/call` runs a page's `tools/call` as
  `card:<id>/<viewer>` through the `card` door, only for its own plugin's app-visible tools that the drawing agent is
  still granted; anything but a read waits for the owner on core's card ("a card's page (drawn by X), viewed by Y"),
  and the drawing agent hears only what it must act on (an effect that ran, or one waiting on the owner), as a wire row
  (data); a read or a refusal is the ledger's alone, and a card makes at most 30 calls a minute before anything runs
  (a page can call with no gesture: it must never become the agent's wakes; abstractor-1 C1).
- **Pinned like tools.** The `ui://` pages are hashed into the plugin's pin (§4, `pin(tools, skills, ui_pages)`), so a
  card can't quietly change into something else after the owner accepted it. For a hosted plugin the pin covers what
  its server served when checked; it could serve other bytes later, so there the pin is detection.

## 9. Logins and `light`

A plugin login and a harness key are the same thing to a person: an account that works, or one that needs a relogin.
`light(recent_calls)` reads the last calls that used it:

- **green** `ok`: the last call succeeded;
- **red** `relogin`: the platform answered 401/403 (a Claude session that needs `/login`, an expired OAuth token);
- **amber** `limited`: rate-limited or quota hit; it clears by itself;
- **grey** `unknown`: not used since it was set.

Harness keys already record this (`usage_readings.state = 'auth_rejected'`). The Agents tab shows the light on each
key and on each agent using it. Plugin logins read the gateway's ledger and show on the Plugins screen.

## 10. WhatsApp: outside astryx, cloned by it

WhatsApp has no webhook; it needs a live socket per account. It lives in its own repository (`astryx-whatsapp`, under
the project's GitHub account). The repo holds:

- the wacli image, with its base pinned by digest and wacli pinned by commit;
- a small adapter that serves the channel tools over MCP and posts inbound to core;
- its `astryx-plugin.json`: `mcp.container`, `source.git` + `commit`, `inbound: connection`, `login: qr`.

Astryx installs it by cloning the repo at that commit into `<estate>/plugins/whatsapp/src`, building, and starting
it.

The swap is careful: this org's WhatsApp is the owner's lifeline.

1. **Both side by side.** The bridge (`bridges/whatsapp.py` and the `wacli-sync` container) stays the default.
2. **The census.** Every consumer of WhatsApp outside tests and docs either reads the plugin or is listed as retired.
   The domain: `git grep -lE 'WA_CLI|wacli-sync|bridges\.whatsapp|providers\.whatsapp' -- ':!tests' ':!docs'`. Today
   that is about 15 files, including people.py (the people graph reads WA_CLI), config, orgenv, cli,
   address, secretset, the sqlguard ledger, observatory/api/main.py, ChannelConnect.tsx, init.sh and resume.sh.
3. **Parity.** Every WhatsApp test (`test_wa_*`, the door mutants) runs against the plugin through the same core
   ingress and egress.
4. **Shadow.** The plugin is a second linked device: the owner scans a new QR. Both clients receive every message, so
   the shadow's inbound goes to a shadow table, never the wire; its sends go only to a test chat.
   The shadow list, the differences known before it runs (anything else it finds is a bug):
   - **Who the linked account is.** A FromMe reaction or vote comes as the plugin's own account. That account becomes
     `owner` only when the owner confirms the number core shows on the login card (or it is the account already
     linked to the owner): the scan authorises a link, never the jid a plugin reports (abstractor-1 W3).
   - **Mentions.** The plugin matches `@<our number>` (read from wacli before sync starts); the bridge matched nothing
     here (WA_SELF_IDS unset), and neither matches our LID yet.
   - **Polls posted before the flip** are stored with a bare chat; `tally` reads that form as `wa:<chat>` (W4).
   - The pulse witness leaves with the bridge, to its own unit (§14 step 2); `presence paused` after a send is not
     kept (cosmetic); a typed `wa-<x>@s.whatsapp.net` on a `t-` thread goes to that chat (§8).
5. **The flip.** One setting moves the org to the plugin. The bridge stays installed for one release as the way back.
6. **Removal.** Only then is the bridge removed. The `wa` prefixes stay in the database forever (#34's HISTORIC rule).

## 11. Limits for members and agents

An org is people and agents working together, and both spend. Every entity can have a limit:

    org ⊇ agents ⊇ branch (a directory in agents/) ⊇ agent        org ⊇ members ⊇ member

- A limit is tokens per period (harness turns) and calls per period (plugin calls). Money comes later with #44's
  dollar cap.
- Today's per-key daily cap (`runtime_env.key_cap`, checked at spawn, already fail-closed: unknown spend is never
  under the cap) is this walk's first node, `limit(key)`. It is generalized into the walk, not joined by a second
  limiter beside it.
- A turn's tokens are known only after the turn, so a token limit gates at the turn's start and can overshoot by at
  most one turn. Charging a member's chat to the member needs the turn to record who caused it, a column turns don't
  have yet.
- `admit` walks the caller's ancestors: each must have room. No remainders are stored; usage is summed from the ledger.
  Unset means inherit the parent's.
- A call is charged to the entity that caused it: an agent's own turn to the agent; a member's chat with an agent to
  the member; a trigger or a sense to its agent. On the public cog, the calling org pays, never the called one.
- Token and call limits are summed from the ledger, so calls already in flight can overshoot a limit by at most what
  they spend: tolerable for tokens and calls, never for money, which is redeemed atomically (§2).
- Past the limit the call is refused, with the reason on the wire. The owner sees who hit it and raises it from the
  Agents tab.
- It fails closed: if usage can't be read, the call waits. Nothing runs unmetered (the correction to #44).
- That is a spend limit. Pulse's quota pressure (`held_now`, "unknown delivers") is the opposite polarity on purpose:
  a survival brake on wakes that fails open. The two stay separate.

**As built (step 9, part A).** `astryx.core.limits` is the walk: `tree_of` (the org as a DAG: an agent under its branch
chain and under the key it runs on), `ancestors`, `rollup` (a leaf's usage counted once at each ancestor, however many
routes reach it), `over` (the first node with no room, per dimension; a limited node with no reading waits). The
`limits` table holds the owner's rows (`calls_day`, `tokens_day`; a key named by its vault id, a member by their wire
name, never a value or an address). A row on an entity the tree doesn't know still binds, under its kind's root.

- **Calls are limited now.** The gateway reads one snapshot per call (`gateway.limits_now`: the rows, the tree, today's
  `plugin_calls` per caller rolled up; no rows, nothing more is read). A channel's reply is charged to the agent whose
  words it carries, never to core, so a chatty agent's cost can't hide.
- **The per-key daily cap is the walk's `key:<id>` node** (`runtime_env.key_cap` builds it and asks `over`): one
  limiter.
- **Tokens are not limited yet, and nothing says otherwise.** An arun resident's turns are not in astryx's `turns`
  table (measured 12-12: 88 rows in 7 days, all from the hook harness), so they can't be summed here, and a turn's
  start is arun's. This also means the key cap above is blind to an arun resident's spend today: a pre-existing
  fail-open of #44's class, with no live exposure (no key in this org is metered, measured 12-12).
- **Part B, arun's side (a contract, built there):** arun reads `limits` and the tree (or astryx hands them over), sums
  its own turns' tokens per agent, and refuses a turn's start when `over(agent, usage, tree, "tokens")` names a node,
  fail-closed. Its arm: a turn of an agent at its limit is refused at start. Until it lands, the Agents tab says
  "tokens: not limited".
- Later: the Agents tab editor (the owner raises a limit), `/model` checked against limits, member roles for
  /terminal.

## 12. Where plugins come from

- **A catalog** is a JSON index of manifests (#34's `marketplace.json`), signed (#34's Ed25519). The public astryx
  catalog is one; an org can add others. A signature means "this catalog vouches for this version", nothing more.
- **A sideload** is a manifest from a folder or a git URL, shown as unverified. Allowed by the org's policy: on by
  default locally, owner-only on the public site.
- **An update** never installs itself. Every version change waits on the owner (the diff screen: tools, skills,
  effects, hosts), and the previous version stays installable as the way back.
- **The policy** on the public site (what may be installed, which hosts a sideload may reach) belongs to the root org,
  the operator. There is no separate super-admin panel.

## 13. /terminal under the hierarchy

The chat's `/` commands type into an agent's Claude Code pane (observatory/api/workspace.py, the terminal route). It
already allows only a list of built-ins plus the agent's own commands, blocks `!` lines, and logs each send. Under the
permission hierarchy:

- **Only the org's owner role** may use it, never a member, on the public site or local. Today that is the existing
  owner-only check; members' roles arrive with the limits (step 9), and nothing here grants them access before then.
- **An agent's own command** is allowed only when its file runs no shell (no `` !` `` line, no `allowed-tools` that
  grants Bash). An agent writes its own home, so otherwise the route would run its bash on the owner's word.
- **A permission question** may be declined from the browser, never approved. Approving runs whatever the agent asked
  for; that is done at the terminal. Because one can open between a look and a send, a key that confirms (Enter, y, a
  digit) goes only when the pane positively shows a picker that isn't a permission question, and a typed line's Enter
  waits for a second look. Narrowed, not closed: the window is the milliseconds between that look and the key.
- **`/model`** is checked against the agent's limit (§11), so a costlier model can't get around it.

## 14. Build order

Each step lands with its tests and keeps the swap rule. Nothing lands on main before the plan's quorum.

1. The seven pure functions as modules with fixture tests, and manifest schema 2 (which validates #34's schema 1).
2. Store, catalog and sideload from #34, folded into one module. Dropped from #34: auto-update, the cross-tenant
   shared container, process supervision (systemd or arun's job), allow-all routes, and the watchdogs in the channel
   host (the pulse witness and disk guard ring the owner through the channel that may be failing; they go to their
   own unit).
3. The gateway module: `admit`, the pin check, allowances, login attach, the ledger.
4. Triggers: `tool` + `args`; the existing kinds as core tools; `due` and `wake` in pulse.
5. Senses: `/s/<install id>/<sense>` through `admit`; `astryx-senses` on the same route table.
6. Channel plugins: a host that only moves bytes between `ingress`/`egress` and the plugin; the echo plugin as the
   test channel.
7. WhatsApp: its repo, the census, parity, shadow; the flip is the owner's call.
8. The login light on the Agents tab and the Plugins screen.
9. Limits per entity, charged at the gateway and the harness.
10. /terminal under the hierarchy (§13).

## 15. Open

- **Login (org → publisher credential), so hosted effects are real.** Built (`src/astryx/plugins/login.py`, and
  `publisher.py` for the road there; their docstrings hold the reasons). One record in the plugin's 0600 secrets file, for the url it was obtained for: a key the owner pasted
  (12-13), or a sign-in at a hosted plugin's publisher (OAuth 2.1, 2027-01). The manifest says only `"login": {"kind":
  "oauth", "scopes": […]}`: where the owner signs in and where tokens go is derived, never declared, because a manifest is
  written by the party to guard against. Every address is on the plugin url's own registrable domain, by the public suffix
  list with its private section; `GET /api/plugins` gives the list's date (`domains_as_of`). Carried only by the org itself
  (`decide.carries_login`, an allowlist: agents, the owner, core's channel door, a card the owner or a member views); a
  person's call carries nothing (a card they open does make core itself list that plugin's tools as the org). A call never signs in: it renews, or is refused as `login`. Signing in comes before the
  review, because such a server lists nothing to a stranger.
  Checked 2027-01-02: Linear, Notion, Sentry, Stripe, Atlassian, PayPal, Cloudflare and Vercel describe a sign-in this
  can use.
  Grade: prevention against an outsider, and against a malicious publisher where everything under its domain is its own;
  none against a process of our own user. Trips, each its own change when somebody needs it: a publisher whose sign-in is
  on another domain or takes only apps registered by hand (GitHub is both); one that lets strangers publish by path on the
  domain it signs people in at; a shared domain newer than the list (take a newer list, never a second one by hand); a
  container plugin that signs in this way; members signing in as themselves.
- **Org-pays checkout:** a capped for_people row charging the org's allowance; after login.
- **The plugin-served count** (H3's second instrument): after the plugin's socket is core-only.

- Privacy and trust for third-party plugins in depth (data residency, what a plugin may log): next.
- Publishing an org's composite as a plugin; payments to publishers; the tool economy's prices.
- A filtering egress proxy so `hosts` binds containers too.
- Whether the `triggers` table is renamed. For now it keeps its name and gains `tool` and `args`.
