# Activity: one place that says what is happening and what needs you

Owner, 2026-12-25, after a phone link sat on "Linking…" for five minutes while it was only syncing history: "we need a
notification system in astryx too; like vscode so long term stuff can be tracked".

## 1. The problem

Work that outlives a click has nowhere to live. It holds a window open, or it vanishes. What waits on the owner is spread
over four places (polls, plugin approvals, agents' permission prompts, chat), and the web has two separate toasts plus a
browser notifier for chat replies only. Each new feature invents its own.

## 2. The idea

Three things a person can be told, and they are not alike:

| | what it is | ends when | example |
|---|---|---|---|
| **job** | work under way | it finishes, fails, or goes quiet | WhatsApp is bringing in 400 chats |
| **ask** | something only you can settle | you answer, or it expires | an agent wants to pay Rs 450 |
| **news** | something that happened | you have seen it | a plugin's tools changed, so it stopped |

**One new table, one read.** Asks already have their homes, and those stay the truth. Copying them into a notification
table would make a second copy that drifts. So:

- `jobs` is new, because nothing holds a job today.
- `news` is a finished or failed job, or a job that was born finished. No second table.
- `activity(viewer)` is a READ over jobs, open polls, pending plugin approvals and permission prompts, in one shape:
  `{id, kind, from, title, line, progress, state, link, actions, at}`. An ask's actions post to the route that already
  decides it, with that route's own checks. Activity decides nothing.

## 3. The job

    jobs(tenant, key, source, audience, title, line, done, total, state, link, started, beat, ended, seen_at)
    UNIQUE (tenant, key);  state: running | done | failed | lost

- **`key` names the work, not the run** (`plugin:whatsapp:sync`). Starting it again updates the same row, so a job that
  retries fifty times is one line, never fifty.
- **`beat`**: a running job says it is alive. No beat for its own `quiet` time reads as **lost** ("stopped answering"),
  computed at read time. A dead process can't leave a spinner turning forever.
- **`done`/`total`** only when they are true. Unknown length shows as moving, never as an invented percentage.

The whole writer:

```python
async with jobs.job(conn, "plugin:whatsapp:sync", "Bringing in your WhatsApp messages", link="#/plugins") as j:
    await j.say("94 chats left", done=306, total=400)
# leaving the block ends it; an exception fails it, with the type and never the text
```

## 4. Who may write what

- **Core and bridges** call `jobs.job`.
- **Agents** get no new tool at first. Long background work of theirs already shows in steps; a job is for work a person
  started or waits on.
- **Plugins** use what MCP already has: `notifications/progress` during a call, and for work outside a call one inbound
  event, `{"event": "job", "key", "line", "done", "total", "state"}`. Core prefixes the key with the plugin's id and shows
  the plugin as the source. A plugin's words are plain text: no link of its own, no action, never an ask.
- **`audience`** is `owner` or one member's handle, and row security scopes it to the org.

## 5. What you see

1. **The bell**, in the top bar of every page. A ring fills while something runs; a number counts only what NEEDS you.
2. **The panel** behind it: *Needs you*, *Running*, *Earlier*. Asks are answered in place. Everything opens its page.
3. **A toast**, one kind for the whole app, replacing both of today's.
4. **Away from the page:** the browser's own notification, opt-in as today, titles only (a lock screen isn't private).
   Later, asks can reach the owner's home channel.

**When it may interrupt** (this decides whether people keep it on):

| | bell | toast | away |
|---|---|---|---|
| a job starts or moves | ring | no | no |
| a job you started ends, and you have left its page | yes | yes | if it ran over a minute |
| a job ends while you watch it | no | no | no |
| anything fails or is lost | yes | yes | yes |
| an ask | number | yes | yes |

Quiet hours hold everything except an ask that expires before they end.

## 6. Who should use it, in order of what it fixes

1. **Phone linking and first sync**: "Linked" at once, the sync a job.
2. **Installing a plugin**: a build takes minutes behind a disabled button today.
3. **Asks**: plugin approvals, polls and agents' permission prompts in one list.
4. **Being offline**: the server was cut off for 3.5 days and said nothing on its return. One news line: "Offline 20 Dec
   to 23 Dec. 3 reminders missed."
5. **Creating an org, voice model downloads, DAG runs, backups, deploys.** `dag_runs` stays; its runner writes a job.
6. **Watchers that message the owner** ("Gmail unreadable"): a lasting condition is a job that stays failed until it
   recovers, one line instead of a message a day.
7. Later: `bridges/progress.py`'s live bubble is a job drawn in a chat. It has hard-won rules, so it moves last or never.

Not for it: agents' steps, chat replies, the wire. Those have a page. Activity is for what would otherwise be missed.

## 7. Build order

- **A1** `jobs`, the writer, `activity()`, the event on the existing SSE stream; the bell and panel; phone sync and
  plugin install as the first two users.
- **A2** asks in the panel; one toast for the app; the two old ones removed.
- **A3** browser notifications for asks and failures; quiet hours; the offline line.
- **A4** the remaining users, one at a time.

## 8. Arms

A job whose process is killed reads lost, not running. The same key twice is one row. A plugin's job can't carry a link,
an action, or another plugin's key. A member never reads the owner's rows, nor one org another's. An ask answered in its
own page leaves the panel. A failed job's exception text never reaches the page. A watched job makes no toast.

## 9. Open

- Is one owner on two devices "seen" once? Proposed: yes, `seen_at` is per audience, not per device.
- How long *Earlier* keeps rows. Proposed: 30 days, then deleted.
- Whether a plugin may raise news at all, or only jobs. Proposed: only jobs, until one needs more.
