# Public astryx: one codebase, local and on the web

*The direction set on 2026-12-04. It governs goals 12849 (the cog core), 12850 (arun's sandbox pool and tool
gateway), 12851 (harnesses and keys) and 12852 (faces), and the plugin work after them.*

## The idea

The open-source astryx you run on your own machine and the astryx on the public web are the same code. A local
install is a cog of one or a few orgs. The public site is a cog of many, on one Postgres server.

**The motto: minimum resources for maximum agents, as far as is theoretically possible.** Hosted agent platforms
keep a suspended container per agent. Astryx does not.

## An agent is three things, and only one of them costs anything

| Part | What it is | Cost while asleep | Where it lives |
|---|---|---|---|
| Identity and memory | charter, wire, steps | one row | the shared database, under row-level security |
| Thinking | the model's turn loop | nothing | arun, which keeps it dormant and wakes it per turn |
| Acting | tool calls, MCP servers, code | nothing | a sandbox borrowed from a warm pool for ONE turn, wiped and returned |

A million sleeping agents are a million rows. Only agents in the middle of a turn hold a sandbox.

## The rule that keeps tenants apart

You can't stop a model from being fooled by injected text. So the goal is a fooled agent that still can only do
what its own owner could already do to their own org. **An agent's identity and powers come from the runtime,
never from anything the agent says.** This is capability security: old, proven, and applied here to a client that
writes its own requests.

**And the walls are invisible to an honest user.** An org's agents keep full read access to their own org's wire,
steps and history, because agents read the past to do their work. Security limits what a hijacked agent can reach.
It never slows down a clean one.

## Five walls, each holding even if the one above it fails

1. **The sandbox pool (arun).** A turn's tools run in a gVisor sandbox borrowed from the pool. Each loan gets its
   own Unix user, no network, a read-only image, a scratch directory for the org, and cgroup limits on memory,
   CPU and process count. A harness's shell and file writes happen inside the loan, so "MCP tools only" is a wall,
   not a setting the agent could edit. `harness/cell` already proves containment and egress.
2. **The tool gateway (arun).** The sandbox's only way out is one Unix socket to the gateway. The gateway asks
   the kernel who is calling and never takes the agent's word for it. The identity is keyed on something that
   never repeats across loans (the sandbox's own cgroup, read on every request), not on a Unix user that the
   next loan reuses. A returned sandbox is destroyed and a fresh one warmed, so nothing a turn left running can
   speak for the next org. What gVisor actually reports to the host must be measured before this leans on it. A tool name is looked up only in that org's own registry. MCP servers that users write run in
   their own pooled sandboxes, reachable only through the gateway. Publishing a tool is a gateway call that
   writes under that org's path.
3. **The database.** No agent, MCP server or browser holds a database connection. The gateway and the backend
   share one pool, under a role that cannot bypass row-level security, has no DDL rights and owns nothing. A bare
   session setting can't name the tenant: any SQL can set any setting, so `SET LOCAL astryx.tenant = '<victim>'`
   would be an escape in one statement ([cog-tenancy.md](cog-tenancy.md) §2). Instead every transaction carries a
   **signed tenant token** (the tenant, a nonce, an expiry, a MAC). The gateway mints it after it has verified the
   caller (the kernel's word for an agent, the signed session for a person). The policy reads
   `tenant = (SELECT cog.tenant())`, where `cog.tenant()` is a security-definer function that checks the MAC with
   a key the pool role cannot read. Raw SQL can read its own token back but cannot mint another org's, and a
   missing or invalid token sees nothing. The initplan form means one check per statement, not one per row. The
   surfaces row-level security doesn't cover (NOTIFY/LISTEN, advisory locks, other sessions' query text, table
   ownership) are each closed by the gateway or a security-definer verb, since one pooled role no longer
   separates orgs by ownership. An agent that needs a table of its own asks the gateway for one
   (`create_table`). The gateway checks the request, charges the org's quota, and creates the table under the
   org's name prefix. Each org also has its own statement timeout, row and byte quotas, and request rate, all
   kept in the gateway and keyed by the verified tenant. The only thing that grows with orgs is rows.
   Point-in-time recovery and soft deletes are the floor.
4. **The front.** Pages that agents make (canvases, artifacts) are served from a separate origin per org,
   sandboxed and under a content security policy. Such a page can never read the cog's session cookie or call
   the API as the person viewing it.
5. **People.** Irreversible acts (deleting data, sending outside the org, spending) become approval rows the
   owner confirms in the app. Messages from other orgs are untrusted input. Outbound traffic goes through an
   allowlist per org, which breaks the dangerous combination of private data, untrusted input and a way to send
   things out.

## Sign-up and ownership

- Sign-up is one setting per cog. **Open**: anyone may create an org, with a daily cap; this is the public site.
  **Approval**: an admin approves each new org. **Closed**: no new orgs.
- Whoever signs up owns the new org and invites members, using the existing one-time links and roles (owner,
  admin, member, viewer; a role can cover the whole org or one branch of the agent tree).
- **An org is a row, not a server.** It is one `cog.orgs` row, an arun tenant, and starter charters stored as
  rows. There is no per-org home directory, database, set of services or root tool. One shared backend serves
  every org, by the org named in the signed identity.
- Sign-in methods are password, Google and an emailed code, each a switch on the cog's settings page.

## Harnesses and keys

A **harness** is a CLI an agent runs in: Claude Code, Codex, OpenCode, a DeepSeek harness and Pi. A **key** is a
provider plus a secret, working like a bring-your-own OpenRouter key, and a harness login counts as a key too.
So four Claude Code logins are four keys, spread across agents. Each agent is a connection: harness, then key,
then model, with a daily cap. On the public cog, key values are sealed per org in the database. They are never
returned, printed or logged.

## How it is proven

Each wall has a hostile test that drives a hijacked agent at it: read another org's rows, edit your own MCP
config, drop a table, send data out. The test passes when the wall stops the attempt. Whether the model refused
proves nothing.
