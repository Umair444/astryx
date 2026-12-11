# Plugins: everything is an MCP

*The direction set by the owner on 2026-12-11/12, reviewed with seed and abstractor-1. It governs the reshaping of
the channel-plugin work (#34) and every plugin after it. Privacy rules for third-party plugins come in a later
section, once this shape is settled.*

## The idea

Every function in astryx is an MCP tool. A plugin adds MCP tools to an org, and with them the triggers and senses
built on those tools, and the skills that teach agents to use them. There is no second kind of code.

- A **tool** is an MCP function. An agent calls it whenever it wants.
- A **trigger** is the org sending a packet out on its own: pulse calls an MCP tool with bound arguments. An empty
  result does nothing; a non-empty one is written to the wire, and the agent it names wakes (PG notify).
- A **sense** is an API the org serves: the outside world calls in (a webhook pointed at it, an app querying it, another
  org over federation) and gets an answer at code speed, from an MCP function. Only when that function decides a
  threshold has crossed does it also wake an agent (`focus`: one row on the wire). Perception is free; attention costs
  a wake. This is how `sensors/<agent>/*.py` already work (`astryx-senses`).
- A **composite** is a DAG of tools (`mcp/compose`, `dags/*.json`), registered as a tool of its own. Humans build tools
  from tools; so do agents. A composite turns ten button presses into one, and the tool economy rewards the tools
  that get reused.

A heartbeat, a SQL watch and a 9 AM wake-up are kinds of trigger, not kinds of code: each is an MCP tool and the
arguments pulse calls it with.

## A trigger is a tool plus arguments

This is how pulse already works, with one change. Today pulse ticks once a minute (the systemd timer), claims only
the triggers whose cron schedule is due (`next_fire`), and evaluates each by kind: a heartbeat fires as it is, a SQL
check fires on a new non-empty result, a Python check fires when its function returns something. A firing is a wire
message from `pulse` to the agent.

The change: **the check is an MCP tool call, not a local Python function.**

    trigger = schedule + MCP tool + arguments

- a heartbeat is a schedule with no tool;
- a SQL watch is a schedule plus the SQL tool;
- `get_menu` is a plain tool when an agent calls it, and with `0 9 * * *` and its arguments it is a trigger:

```json
{ "trigger": "daily_menu", "schedule": "0 9 * * *", "tz": "Asia/Karachi",
  "tool": "foodpanda.get_menu", "args": {"city": "Lahore"}, "wake": "seed" }
```

The schedule is the cheap check, and core already makes it: the plugin's server is called once a day, at 9 AM.

**The schedule is optional.** A trigger with none (anomaly detection: wake when a value passes 5 sigma) runs on
every tick, as often as the latency bound below allows and never overlapping: continuous, within what the tool can
take. That is a trigger only when the data must be fetched. When the data arrives by itself (a new row via Postgres
NOTIFY, a webhook, a stream), it is a **sense**: its MCP runs once on each new value, and nothing polls between
events.

**Only read-only tools are bound to pulse.** A tool with a side effect (an order, a payment, a message sent) is never
a trigger: the trigger wakes the agent, and the agent decides to act. A plugin marks each tool `readonly`; an
unmarked tool is treated as not read-only.

## Pulse stays safe under a bad trigger

An agent can make a `* * * * *` trigger whose tool takes longer than the tick. The rules:

1. **The latency bound** (the owner's). The gateway measures every tool's response time on each call, as a moving
   average it keeps itself (never the plugin's word). A trigger never fires faster than a positive multiple of its
   tool's latency.
2. **No overlap.** A trigger whose previous call is still running skips the tick. The average reacts late to a tool
   that suddenly slows; this reacts at once.
3. **A hard timeout.** A call past N × its usual latency is cut off and counted as a failure. Repeated failures back
   the trigger off; they never delete it.
4. **A per-org ceiling** on calls in flight, so a thousand triggers each inside its bound can't flood the host
   together.

What already exists: the check timeout (30 s), the SQL watch's read-only transaction and 5 s timeout, and load
shedding when the org is tired (pulse.py `shed`).

## A plugin is a JSON manifest

One file, `astryx-plugin.json`, in a JSON registry:

```json
{
  "id": "foodpanda", "name": "Foodpanda", "version": "1.0.0", "publisher": "foodpanda.pk",
  "description": "Order food and track deliveries.",
  "store": ["shopping", "food"],
  "mcp": { "url": "https://mcp.foodpanda.pk" },
  "tools": { "get_menu": {"readonly": true}, "track_order": {"readonly": true}, "place_order": {} },
  "triggers": [ { "name": "daily_menu", "schedule": "0 9 * * *", "tool": "get_menu" } ],
  "senses":   [ { "name": "rider_near", "tool": "rider_near", "wake": "the order's agent" } ],
  "skills":   [ "skills/ordering.md" ],
  "login": { "kind": "oauth" },
  "hosts": ["mcp.foodpanda.pk"],
  "inbound": "webhook"
}
```

- `mcp`: where its tools live. A `url` (the publisher hosts it) or a `command` (its code runs in arun's sandbox).
  The tool list is whatever the server lists; `tools` only adds what astryx needs to know about each (`readonly`).
- `triggers`, `senses`: the ones the plugin offers. The org turns each on; an agent can also make its own from the
  plugin's tools.
- `skills`: markdown that teaches an agent the plugin's tools, loaded like any skill.
- `login`: how the account is connected (`oauth`, `qr`, `key`). The secret goes into the org's Keys vault, and the
  gateway attaches it to each call; the agent never holds it.
- `hosts`: the only places it may reach.
- `inbound`: how its packets arrive: `webhook`, or `connection` for a plugin that holds a live socket.
- `store`: shelves for the store (shopping, productivity, ...). Labels for finding plugins; they change nothing.

## Channels are a type

A channel is more than tools and a sense. Core keeps, for every channel:

- **Routing**: which chat goes to which agent (what `connect` does today), and the owner's routes.
- **Identity**: which account on the channel is which member. A plugin never says who the owner is; core decides
  from the accounts people linked themselves.
- **Addresses**: how a person and a thread look on this channel.

So a channel plugin adds one block, `channel`, with its address format (as #34's manifest already does). Sending is a
tool; receiving is a sense; routing and identity stay in core. Slack, Discord, Telegram and WhatsApp are all this.

**WhatsApp** is too slow to adopt modern standards (no webhook, a live socket per account). It runs in a container of
its own, outside astryx, holding that socket. Inside astryx it is a plugin like Slack: tools to send, packets in
through `inbound: "connection"`.

## Local and web

The same plugin installs on a laptop and on the public site. A local org behind NAT can't receive a webhook; its
inbound packets come through the relay.

## What core never hands to a plugin

What enforces the walls is never a plugin: the wire, identity and the door, the gateway, budgets, pulse, approvals
and the tier boundary. A part of core becomes a plugin only when a second implementation of it exists, and only
after the plugin version passes the old path's tests on a live org (#34 removed the channel bridges before their
plugins existed and would have cut a running org's WhatsApp).

## Open

- Privacy and trust for third-party plugins (pinning tool lists and skills, the personal tier, approvals for
  spending): next.
- Limits for members and agents, which every trigger, sense and tool call counts against.
- Whether the existing `triggers` table and tool are renamed to the wider meaning above.
