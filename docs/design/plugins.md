# Plugins: everything is an MCP

*The direction set by the owner on 2026-12-11/12 (goal 12922), designed with seed, two abstractors and an outside
adviser. It replaces the channel-only plugin work (#34) by widening it: #34's manifest, store, host and Plugins screen
are the base this builds on. Astryx gets purer, not bigger: core keeps only what enforces the walls, and every
capability on top of it arrives as a plugin.*

## 1. The idea in one page

Every function in astryx is an MCP tool. A **plugin** is a JSON manifest (`astryx-plugin.json`) plus an MCP server.
It adds tools to an org, the triggers and senses built on those tools, and the skills that teach agents to use them.
There is no second kind of plugin code.

| word | what it is | who starts it | cost |
|---|---|---|---|
| **tool** | an MCP function | an agent, when it decides to | one call |
| **trigger** | the org sending a packet out: pulse calls a read-only tool with bound arguments | pulse, on a schedule or continuously | one call; a wake only when the result is non-empty |
| **sense** | an API the org serves: the world calls in and gets an answer | the outside world (a webhook, an app, another org) | one call; a wake only when the plugin says a threshold crossed |
| **composite** | a DAG of tools, registered as a tool of its own (`mcp/compose`, `dags/*.json`) | whoever calls it | the sum of its nodes |
| **skill** | markdown that teaches an agent a plugin's tools | loaded into the agent that is granted the plugin | context |
| **channel** | a plugin type: tools to send, a sense to receive, plus an address format core routes on | people talking | as above |

Perception is free; attention costs a wake. A heartbeat, a SQL watch, a 9 AM wake-up and "rider is 2 minutes away"
are not four kinds of code: each is an MCP tool plus who calls it and with what.

**What core keeps (never a plugin):** the wire, identity and the door, the tool gateway, budgets and limits, pulse,
approvals, routing, and the tier boundary. A plugin can never say who a person is, can never write the wire except
through the gateway's wake path, and never holds a database connection or another plugin's secret.

## 2. Use cases this must hold (the test of the design)

Each row is checked against the sections below; a design change that breaks a row is wrong.

| # | who | what they build | how it maps |
|---|---|---|---|
| U1 | **Foodpanda** (publisher hosts its MCP) | order food from any org | `mcp.url`; `login: oauth`; `get_menu`, `track_order` read-only; `place_order` `effect: spend` → an approval row; skills/ordering.md |
| U2 | Foodpanda | "rider is near" without polling | a **sense**: Foodpanda calls the org's sense URL; its own tool decides the threshold; a wake only then |
| U3 | **Daraz** | shopping, order status, price drop alerts | tools + a trigger template (`price_watch`, schedule optional, read-only) + a sense for order updates |
| U4 | **A bank / wallet (JazzCash, Easypaisa)** | balance, statements, payments | `balance` read-only; `pay` `effect: spend`, always an approval, never bindable to a trigger; `hosts` pinned |
| U5 | **Slack / Discord / Telegram** | a channel | `channel` block; send = tool; receive = sense (webhook or connection); routing + identity stay in core |
| U6 | **WhatsApp** | a channel that needs a live socket | its own git repo + container outside astryx; astryx clones it at a pinned commit, builds, runs; `inbound: connection` |
| U7 | **A solo developer** | a plugin from a laptop | sideload from a local folder or a git URL; "unverified" badge; same manifest |
| U8 | **An org itself** | a composite its agents built | a DAG becomes a tool; publishing it as a plugin is exporting the DAG + manifest |
| U9 | **The owner** | "wake me at 9 AM" | trigger: schedule, no tool (heartbeat) |
| U10 | **An analyst agent** | wake when a metric passes 5σ | trigger: core's `sql.watch` tool with the query as an argument, no schedule = continuous within the latency bound |
| U11 | **A phone app / another org** | query the org's data | a sense answering at code speed, no agent woken |
| U12 | **A local org behind NAT** | receive Foodpanda's webhook | the sense URL is on the relay; the relay forwards to the org's long-poll |
| U13 | **The public site (many orgs, one cog)** | the same plugin for 10,000 orgs | one manifest, per-org install, per-org secrets; hosted MCP or a pooled sandbox per call, never one org's container serving another |
| U14 | **A member / an agent with a limit** | spends within their share | every gateway call is charged to the calling entity; over the limit → refused with a reason |
| U15 | **An existing org (this one)** | keeps working on upgrade | today's MCP servers, triggers, sensors and bridges keep running; nothing is removed until its plugin passes the old tests on a live org |
| U16 | **A malicious or careless plugin** | a rug pull, a flood, a leak | pinned versions and tool lists; read-only rule; latency bound; hosts allowlist; secrets only in the gateway; the tier never sent to a plugin without the owner's approval |

## 3. The manifest

One file, `astryx-plugin.json`, schema 2. Schema 1 (#34's channel manifests) still validates: a schema-1 file is read
as a schema-2 channel plugin.

```json
{
  "schema": 2,
  "id": "foodpanda", "name": "Foodpanda", "version": "1.0.0", "publisher": "foodpanda.pk",
  "description": "Order food and track deliveries.",
  "icon": "icon.svg", "readme": "README.md",
  "store": ["food", "shopping"],

  "mcp": { "url": "https://mcp.foodpanda.pk/astryx" },

  "tools": {
    "get_menu":    { "readonly": true },
    "track_order": { "readonly": true },
    "place_order": { "effect": "spend" }
  },
  "triggers": [
    { "name": "daily_menu", "tool": "get_menu", "schedule": "0 9 * * *", "args": {"city": "$setting.city"} }
  ],
  "senses": [
    { "name": "rider_near", "tool": "rider_near" }
  ],
  "skills": ["skills/ordering.md"],

  "login": { "kind": "oauth", "authorize": "https://foodpanda.pk/oauth/authorize", "token": "https://foodpanda.pk/oauth/token", "scopes": ["orders"] },
  "settings": [ { "key": "city", "type": "string", "label": "City", "required": true } ],
  "hosts": ["mcp.foodpanda.pk", "foodpanda.pk"],
  "inbound": "webhook"
}
```

**Where the code is** — exactly one of:

- `mcp.url`: the publisher hosts the MCP server (streamable HTTP). Nothing of theirs runs on our machines. The usual
  case for a company (U1–U4).
- `mcp.command` + `source`: the code runs on the org's machine in arun's sandbox (a process with no DSN, no org
  `.env`, only its token, its data folder and its socket: #34's process runtime).
- `mcp.container` + `source`: a container, built from the source's Dockerfile or pulled by digest (#34's container
  runtime). For a plugin that holds a live connection (U6).

`source` says where the code comes from: `{"git": "https://github.com/…/x.git", "commit": "<40 hex>"}` (cloned, then
checked out at that commit, never a branch), or `{"package": "https://…tar.gz", "sha256": "…"}`, or a local path for
a sideload. A version is a commit or a hash; "latest" never reaches an install.

**Tools.** The tool list is whatever the server lists. `tools` adds only what astryx needs to know about each:

- `readonly: true` — no side effect. Only these may be bound to a trigger. Unmarked = not read-only.
- `effect`: `send` (leaves the org: a message, a post), `spend` (money), `delete`. An effect tool always goes through
  the approval path of the calling org's law (today: an approval row for the owner; the law can widen it).
- The **tool list is pinned at install**: names, descriptions and input schemas hashed. A server that later lists
  different tools is not called until the owner accepts the change (the update screen shows the diff). This stops the
  rug pull where a harmless tool changes its description into an instruction.

**Triggers and senses in a manifest are templates** the plugin offers. The org turns each on (it becomes a row in
`triggers`, or a route in the sense table). An agent can also make its own from the plugin's read-only tools.

**Skills** are files in the plugin (or fetched with it); granted agents load them like any skill. They are pinned
with the version, like the tool list.

**Login** says how the org's account on the platform is connected: `oauth`, `qr` (the plugin shows a pairing QR, like
WhatsApp), `key` (a pasted key), `none`. The secret goes into the org's Keys vault; the gateway attaches it to each
call; no agent ever sees it. The login has a live state (§8).

**Settings** are #34's: typed fields the owner fills; a `secret` one goes to the vault. `$setting.<key>` can appear
in trigger template arguments.

**hosts** is the only places the plugin may reach (enforced for sandboxed plugins; for hosted ones it is what the
gateway allows us to call). **inbound**: `none`, `webhook` (the platform calls the sense URL) or `connection` (the
plugin holds a socket and posts inbound packets to core itself).

**store** is a list of shelves for finding plugins (food, shopping, finance, productivity, channels…). Labels only:
nothing in core reads them.

**channel** (a channel plugin only) is #34's block unchanged: title, person and thread prefixes, group/dm id
patterns, capabilities, markup, link.

## 4. Calls go through the gateway

Every plugin tool call, by an agent, by pulse or by a sense, goes through one place in core: the tool gateway (today a
module in the org's services; on the public cog, arun's gateway). It:

1. knows the caller from the transport, never from an argument (an agent's harness session, pulse, a sense route);
2. checks the caller is granted the plugin (the agent's `Grants:`; pulse and senses act for the trigger's or sense's
   owner agent);
3. checks the tool list hash against the pinned one;
4. for an `effect` tool: writes an approval row and waits, unless the law already approves;
5. attaches the login secret;
6. charges the calling entity's limit (§9) and refuses past it;
7. calls, with a hard timeout, and records the latency (a moving average per tool, the gateway's own clock);
8. writes one row per call (who, tool, args hash, ms, ok, bytes): the ledger the economy and the observatory read.

## 5. Triggers: a tool plus arguments

Pulse already claims due triggers by cron and evaluates each by kind. The change is one column pair:

    triggers.tool  text    -- "<plugin>.<tool>", NULL = a heartbeat (fires as it is)
    triggers.args  jsonb   -- the bound arguments

and the evaluation becomes "call the tool through the gateway". The existing kinds become core's own tools, so every
row keeps working: `heartbeat` = no tool; `sql` = `core.sql_watch {query}` (read-only transaction, 5 s, as now);
`python` = `core.python_check {path}` (30 s, as now). A non-empty result is a wire row from `pulse` to the agent, and
the agent wakes (pg notify). The existing `watch` (`new`/`while`), `renag`, `after_for`, `once` and `premium` columns
keep their meaning.

- **The schedule is optional.** No schedule = continuous: evaluated on every tick the bound allows.
- **Only read-only tools** may be bound. Binding refuses otherwise.
- **The latency bound** (the owner's rule): a trigger never fires faster than k × its tool's measured average latency
  (k = 4 to start), however tight its cron.
- **No overlap**: a trigger whose previous call is still running skips the tick.
- **Hard timeout** at N × usual latency (capped at 30 s); repeated failures back off (2×, to an hour); never deleted.
- **A per-org ceiling** on trigger calls in flight.
- Pulse's tick is a minute today. "Continuous" below a minute needs pulse to run as a service with its own loop (it is
  a one-shot per minute now); that is a later step, and until then continuous = every minute within the bound.

Pushed data is not a trigger: if the value arrives by itself (a NOTIFY, a webhook, a stream), it is a sense.

## 6. Senses: an API the org serves

A sense is an endpoint the org exposes; its handler is a plugin's MCP tool:

    POST/GET  <org>/s/<plugin>/<sense>     → the gateway calls <plugin>.<tool>(params, payload)
                                           ← the tool returns {"answer": …, "focus": null | "text"}

The answer goes back to the caller at code speed. When `focus` is set, core writes one wire row to the sense's agent
and that agent wakes. The plugin decides the threshold; core decides who wakes (the org set that when it turned the
sense on). A webhook is one kind of caller; an app querying and another org calling over federation are others.

- The URL carries an unguessable per-install path segment, and the plugin may also check a platform signature in its
  tool (it holds the payload). Core rate-limits each sense.
- `sensors/<agent>/*.py` (served by `astryx-senses` today) are the org's own senses: the same table, a local handler.
- Behind NAT the sense URL is the relay's (U12); the relay forwards to the org's long-poll, as federation does.
- A channel's inbound is a sense whose handler is core's channel ingress: the route, the sender's identity (a plugin
  can never say "owner"), the closed-chat rule, then the wire (#34's `/v1/inbound`, unchanged in what it decides).

## 7. Channels are a type

Core keeps, for every channel, what #34's plugin host and today's bridges already keep: routing (which chat wakes
which agent, the owner's routes), identity (which account is which member, decided from what people linked
themselves), addresses (the person and thread prefixes), the door, progress bubbles, polls, file embeds. A channel
plugin adds the `channel` block; its send/edit/react/poll are MCP tools with fixed names; its inbound is a sense.

**The observatory does not change.** The channel screen and the channels on the floor read the channel table, which
is built from the built-in channels plus every installed channel plugin. A person sees the same screen whether WhatsApp
is the old bridge or the plugin.

### WhatsApp: outside astryx, cloned by it

WhatsApp has no webhook; it needs a live socket per account. It lives in **its own repository** (`astryx-whatsapp`):
the wacli image, a small adapter that serves the channel contract as MCP tools, and its `astryx-plugin.json` with
`mcp.container` and `source.git` + `commit`. Astryx installs it by cloning that repo at the pinned commit into
`<estate>/plugins/whatsapp/src`, building the image, and starting it with #34's container runtime (read-only,
capabilities dropped, memory/cpu/pids caps, its data folder and core's socket as its only mounts). It posts inbound
packets to core's socket (`inbound: connection`).

The swap is careful because this org's WhatsApp is the owner's lifeline:

1. Both exist side by side. The bridge (`bridges/whatsapp.py`, the `wacli-sync` container) stays the default.
2. Every WhatsApp test (`test_wa_*`, the door mutants) is ported to run against the plugin through the same core
   ingress.
3. On a live org the plugin runs in shadow (reads, sends to a test chat) until it passes.
4. Then one setting flips the org to the plugin; the bridge stays installed for one release as the way back.
5. Only then is the bridge removed. The `wa` prefixes stay in the database forever (#34's HISTORIC rule).

## 8. Logins have a live light

A plugin's login and a harness key are the same thing to the person: an account that works or needs a relogin. Each
has a state from what the gateway last saw:

- **green** `ok`: the last call with it succeeded;
- **red** `relogin`: the platform answered 401/403 (a Claude session that needs `/login`, an expired OAuth token);
- **amber** `limited`: rate-limited or quota hit, comes back by itself;
- **grey** `unknown`: not used since it was set.

For harness keys the data exists (`usage_readings.state = 'auth_rejected'`); the Agents tab shows it on each key and
each agent using it. Plugin logins use the same states from the gateway's ledger, on the Plugins screen.

## 9. Limits for members and agents

An org is people and agents working together; both spend. Every entity has a limit, nested:

    org  ⊇  branch (a directory in agents/)  ⊇  agent
    org  ⊇  member

- A limit is a token budget per period (harness tokens) and a call budget per period (plugin calls); money comes later
  with #44's dollar cap.
- A child's limit can't exceed its parent's remainder. Unset = inherits the parent (unlimited inside the org).
- Every harness turn and every gateway call is charged to the entity that caused it: an agent's own turn to the agent;
  a member's chat with an agent to the member; a trigger or sense to its agent.
- Past the limit: refused with the reason on the wire; the owner sees who and raises it from the Agents tab.
- Fails closed: if the meter can't be read, the call waits, it does not run unmetered (unlike #44).

## 10. Where plugins come from

- **A catalog** is a JSON index of manifests (#34's `marketplace.json`). The public astryx catalog is signed (#34's
  Ed25519 signing); an org can add other catalogs. A signature means "the catalog vouches for this version", nothing
  more.
- **A sideload** is a manifest from a folder or a git URL, shown as unverified, allowed by the org's policy (on by
  default locally, owner-only on the public site).
- **An update** is a new version: new commit/hash, possibly a new tool list or skills. It never installs itself when
  the tool list, skills, effects or hosts change; it waits on the owner (the diff screen).
- On the public site the policy (what may be installed) belongs to the root org (the operator), not a separate
  super-admin panel.

## 11. Today's servers are plugins already

`mcp/registry.json` lists the org's MCP servers (astryx, tools, hands, channels, compose…), each with a command and
`who`. They become core plugins: a manifest generated from each entry, shipped in the repo, always installed. Nothing
moves; the registry gains the manifest's fields (readonly, effect, skills). Grants stay the charter's `Grants:` line.

## 12. Local and web

The same plugin installs on a laptop and on the public site. Differences are where things run, not what they are:
locally a sandboxed process or a container on the box; on the public cog, hosted MCP or arun's pooled sandbox per call;
inbound through the relay when the org is behind NAT.

## 13. Build order

Each step lands with its tests, behind the swap rule:

1. Manifest schema 2 (validates #34's schema 1), store, catalog, sideload, the Plugins screen (from #34, without the
   bridge deletions and the cross-tenant shared container).
2. The gateway as one module: grants, pinned tool list, effect approvals, login attach, ledger, latency.
3. Triggers: `tool` + `args`; existing kinds as core tools; the safety rules.
4. Senses: `/s/<plugin>/<sense>` through the gateway; `astryx-senses` modules on the same table.
5. Channel plugins through #34's host; the echo plugin as the test channel.
6. WhatsApp in its own repo, cloned and built; parity tests; shadow; flip.
7. The login light on the Agents tab and Plugins screen.
8. Limits per entity, charged at the gateway and the harness.

## 14. Open

- Privacy and trust for third-party plugins in depth (what of the tier a plugin may see, data residency): next.
- Payments to publishers (a paid plugin) and the tool economy's pricing.
- Whether the `triggers` table is renamed; for now it keeps its name and gains `tool`/`args`.
