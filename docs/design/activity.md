# Activity: what is still happening, on every page

Owner, 2026-12-25, after a phone link sat on "Linking…" for five minutes: "we need a notification system in astryx too;
like vscode so long term stuff can be tracked... think hard on design bcz it would be core". And: "the design comes first;
features comes later".

## 1. The problem and the one idea

Work that outlives a click has nowhere to live. It holds a window open, or it vanishes.

**A job is work someone started and may walk away from.** It has one row, the row says whether it still lives, and every
page shows it. That is the whole core. Everything else in §6 is a reader added later, or is not built.

## 2. The row

    jobs (tenant, source, name)  UNIQUE
      title    text         what a person calls it: "Installing Foodpanda"
      line     text         its latest word, or null
      done, total  int      only when both are true counts; null shows as moving, never as an invented percentage
      link     text         the page it belongs to, one of ours
      state    running | done | failed
      quiet    interval     how long this job may be silent and still be alive; its writer knows, and must say
      started, beat, ended

Everything is NOT NULL but `line`, `done`, `total` and `ended`: against a null `quiet` a dead job would never read lost.

- **`name` is the work, not the run.** Fifty retries are one row.
- **`lost` is read, never written:** running, and `now() - beat > quiet`. A killed process can't leave a spinner turning,
  and nothing has to sweep. The reader computes it in SQL, so every page gives the same answer.
- **`source` is stamped by the boundary, never passed:** `core`, or `plugin:<the id core verified>`. So a plugin can't
  write another's row. Against core's own uid this is convention, as everywhere.
- **Old rows go when anything is written:** each start deletes the tenant's rows over for 30 days, whoever wrote them:
  `coalesce(ended, beat + quiet) < now() - 30 days`, so a lost job goes too. No daemon, and a source that stops writing
  leaves nothing behind.

## 3. Writing one

```python
async with jobs.job(pool, "install:foodpanda", "Installing Foodpanda", link="#/plugins", quiet=minutes(10)) as j:
    await j.say("Building", done=2, total=4)
```

Leaving the block ends it. An exception fails it with a line of the caller's own; the exception's text goes to the log and
never to the row. `say` also beats.

## 4. Reading them

`GET /api/activity`, the signed owner's in this version: jobs still running or lost, then those ended lately. A write rings
the existing NOTIFY and SSE stream with `{"type": "job"}`; the page reads again. Nothing polls.

**The bell** sits in the top bar of every page. A ring turns while something runs, and a dot shows when something failed or
was lost since the bell was last opened (kept in the browser: a convenience, not a fact). Opening it lists *Running* and
*Earlier*; a row opens its page. No sound, no pop-up, no number.

## 5. Its first two users

1. **Installing a plugin.** Today a request hangs for minutes behind a disabled button. It answers at once, and the build is
   a job.
2. **A phone's first sync.** The plugin says so: one more inbound event on the channel host's socket, `{"event": "job",
   "name", "title", "line", "done", "total", "state"}`. Core stamps the source, allows no link but the plugin's own card,
   and shows the words as text. Its author is outside the org, so core also sets the `quiet` (10 minutes, not the plugin's
   to say), cuts `title` at 80 characters and `line` at 140, and keeps at most 5 of a source's jobs alive (running and not lost); one more is logged, not
   written. It can't come through `sign_in`: that is asked only while the link window is open, so the
   job would read lost the moment the window closed.

The second needs the channel host running, so **A1 is built after WhatsApp moves to its plugin**. A core with one user is a
guess.

## 6. What is not here, and why

- **Presence stays as it is.** The reviews proposed folding it in. But presence says where an agent IS, one row each,
  overwritten by the next thing it touches; a job is work that ENDS. Merged, they need a column whose only purpose is to
  tell them apart, a view that undoes the merge, and a change in every reader. Two things that need a marker to be told
  apart are two things. Its client-side staleness clock is a real flaw, and its own small fix (goal 14530).
- **What waits on you** (approvals, polls, permission prompts). Each has a table and a page that decides it. A later reader
  can list them beside jobs, through each one's own reader, as links. It needs no change to `jobs`.
- **Pop-ups, browser notifications, quiet hours, reaching you on WhatsApp.** Readers of the same rows, added when the bell
  alone proves too quiet.
- **"The server was offline."** The detector would share the outage it reports.
- **News.** A finished job under *Earlier* is all it was.
- **dag_runs and leases.** One is a ledger of steps, the other a lock.

## 7. Arms

A writer that is killed reads lost after its own `quiet`, and not before. A row without a `quiet` is refused. The same name twice is one row. A job that lost
its beat and then speaks again is running again. An exception's text is nowhere in the row. A plugin's event lands under
its own source whatever it claims, and its link is ignored. A member and another org read nothing. Rows over for 31
days, lost ones too, are gone after any start; those of 29 days are not. A plugin's sixth live job makes no row, while
another source still writes; five lost ones don't block a sixth. A write reaches an open page without polling.
