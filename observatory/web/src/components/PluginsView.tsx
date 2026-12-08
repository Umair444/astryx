import { useCallback, useEffect, useMemo, useState } from 'react'
import { ScrollArea } from '@mantine/core'
import type { ReactNode } from 'react'
import { ApiError, apiSend } from '../api'
import { useStore } from '../store'
import { ChannelChats } from './ChannelRail'
import RouteToast from './RouteToast'
import { Action, Empty, Panel, SectionHead, Skeleton, Tabs, ViewHeader } from '../ui/kit'

/* PLUGINS (ui-review/2026-12-04/PLUGINS-PLAN.md phase 5): the company's channels, VS Code style. Browse the site's
   catalog, install (a plugin arrives off), fill its settings, turn it on, pair it when its platform asks, update it,
   remove it. What may be installed is the site's policy (its super admin's, Site settings → Plugins); a card that can't
   be installed here says why. Secrets are write-only: the page shows "set · …last4", never a value.
   Server: observatory/api/plugins.py. #/plugins, #/plugins/<id> opens one. */

type SettingType = 'string' | 'secret' | 'bool' | 'number' | 'choice' | 'url'
interface Setting { key: string; type: SettingType; label: string; help?: string; required?: boolean; options?: (string | number)[] }
interface Manifest {
  id: string; name: string; version: string; publisher: string; description: string; kind: string
  channel?: { title: string; numbers?: boolean }; settings?: Setting[]; setup?: string
  runtime: { type: 'container' | 'process'; memory?: string; cpus?: number; shared?: boolean }
  notice?: string; auto_update?: boolean
  permissions?: { hosts?: string[]; webhook?: boolean }
}
interface SetupState { state: string; detail?: string; qr?: string; code?: string; url?: string }
interface Installed {
  id: string; version: string; enabled: boolean; source: string; verified?: boolean; manifest: Manifest
  settings: Record<string, unknown>; secrets: Record<string, { set: boolean; last4: string }>; missing: string[]
  state?: SetupState
}
export interface CatalogEntry {
  id: string; kind: string; name: string; publisher: string; description: string; runtime: string; verified: boolean
  recommended: boolean; latest: string; channel: string; settings: Setting[]; setup: string
  permissions: { hosts?: string[]; webhook?: boolean }; installed: string | null; update: boolean; blocked: string | null
  notice?: string; shared?: boolean
}
interface Policy { catalog: boolean; allowed: string[]; unverified: boolean; memory_mb: number; cpus: number }

type Tab = 'browse' | 'installed' | 'updates'
type Act = (id: string, what: string, fn: () => Promise<unknown>, done?: string) => Promise<boolean>

const STATE: Record<string, { label: string; tone: string }> = {
  ready: { label: 'Connected', tone: 'text-good border-good/30 bg-good/10' },
  needs_config: { label: 'Needs settings', tone: 'text-warn border-warn/30 bg-warn/10' },
  pairing: { label: 'Waiting to pair', tone: 'text-cyan-soft border-cyan/30 bg-cyan/10' },
  error: { label: 'Error', tone: 'text-bad border-bad/30 bg-bad/10' },
  stopped: { label: 'Starting…', tone: 'text-ink-dim border-line bg-deck-3/50' },
  disabled: { label: 'Off', tone: 'text-ink-mute border-line bg-deck-3/40' },
  unknown: { label: 'Unknown', tone: 'text-ink-mute border-line bg-deck-3/40' },
}

function Pill({ children, className = '' }: { children: ReactNode; className?: string }) {
  return <span className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] leading-none whitespace-nowrap ${className}`}>{children}</span>
}

function StatePill({ s }: { s?: SetupState }) {
  const st = STATE[s?.state ?? 'unknown'] ?? STATE.unknown
  return <Pill className={st.tone}>{st.label}</Pill>
}

function Verified({ on }: { on: boolean }) {
  return on
    ? <Pill className="text-cyan-soft border-cyan/30 bg-cyan/10" ><span aria-hidden>✓</span> Verified</Pill>
    : <Pill className="text-ink-mute border-line">Unverified</Pill>
}

function Monogram({ name }: { name: string }) {
  return (
    <div aria-hidden className="grid h-10 w-10 shrink-0 place-items-center rounded-xl text-[15px] font-semibold text-ink"
      style={{ background: 'color-mix(in srgb, var(--t-accent) 14%, var(--t-panel2))', boxShadow: 'inset 0 0 0 1px color-mix(in srgb, var(--t-accent) 28%, transparent)' }}>
      {name.slice(0, 1).toUpperCase()}
    </div>
  )
}

function routeId(): string | null {
  const [tab, id] = location.hash.replace(/^#\/?/, '').split('/')
  return tab === 'plugins' && id ? decodeURIComponent(id) : null
}

function errText(e: unknown, fallback: string): string {
  return e instanceof ApiError ? e.message : fallback
}

export default function PluginsView() {
  const [tab, setTab] = useState<Tab>('browse')
  const [mine, setMine] = useState<{ plugins: Installed[]; home: string; policy: Policy } | null>(null)
  const [cat, setCat] = useState<{ plugins: CatalogEntry[]; error?: string } | null>(null)
  const [open, setOpen] = useState<string | null>(routeId())
  const [busy, setBusy] = useState<string | null>(null)
  const [said, setSaid] = useState<string | null>(null)

  const load = useCallback(async (fresh = false) => {
    const [m, c] = await Promise.allSettled([
      apiSend<{ plugins: Installed[]; home: string; policy: Policy }>('GET', '/plugins'),
      apiSend<{ plugins: CatalogEntry[]; error?: string }>('GET', '/plugins/catalog' + (fresh ? '?fresh=1' : '')),
    ])
    if (m.status === 'fulfilled') setMine(m.value)
    else setSaid(errText(m.reason, "Couldn't read your plugins."))
    if (c.status === 'fulfilled') setCat(c.value)
    else setCat({ plugins: [], error: errText(c.reason, "Couldn't read the catalog.") })
  }, [])

  const loadMine = useCallback(async () => {
    try { setMine(await apiSend<{ plugins: Installed[]; home: string; policy: Policy }>('GET', '/plugins')) } catch { /* the next tick */ }
  }, [])

  useEffect(() => { load() }, [load])
  useEffect(() => {
    const f = () => setOpen(routeId())
    window.addEventListener('hashchange', f)
    return () => window.removeEventListener('hashchange', f)
  }, [])
  // a plugin that is starting, pairing or retrying changes on its own: look again while one is (the installed list
  // only, never the catalog: that is an outbound fetch). An error is looked at again too: WhatsApp's reconnect right
  // after a link reads as one for a few seconds, and the page stayed on it after the plugin was connected
  const waiting = mine?.plugins.some((p) => p.enabled && ['starting', 'stopped', 'pairing', 'unknown', 'error'].includes(p.state?.state ?? ''))
  useEffect(() => {
    if (!waiting) return
    const t = setInterval(loadMine, 4000)
    return () => clearInterval(t)
  }, [waiting, loadMine])

  const go = (id: string | null) => { location.hash = id ? `#/plugins/${encodeURIComponent(id)}` : '#/plugins' }

  async function act(id: string, what: string, fn: () => Promise<unknown>, done?: string): Promise<boolean> {
    setBusy(id + what); setSaid(null)
    let ok = false
    try { await fn(); ok = true; if (done) setSaid(done); await load() } catch (e) { setSaid(errText(e, 'That didn\'t work.')) }
    setBusy(null)
    return ok
  }

  const installed = mine?.plugins ?? []
  const updates = cat?.plugins.filter((p) => p.update) ?? []
  const byId = useMemo(() => Object.fromEntries(installed.map((p) => [p.id, p])), [installed])

  if (open) {
    const inst = byId[open]
    const entry = cat?.plugins.find((p) => p.id === open) ?? null
    return (
      <ScrollArea className="h-full"><div className="mx-auto w-full max-w-3xl px-5 sm:px-8 py-7">
        <button onClick={() => go(null)} className="mb-4 text-[12.5px] text-ink-mute hover:text-ink">← Plugins</button>
        {!mine || !cat ? <Skeleton className="h-64" /> : !inst && !entry
          ? <Empty title="No such plugin" hint="It isn't installed, and the catalog doesn't offer it." />
          : <Detail key={open} inst={inst} entry={entry} home={mine.home} busy={busy} said={said} act={act} onRemoved={() => go(null)} />}
      </div></ScrollArea>
    )
  }

  return (
    <ScrollArea className="h-full"><div className="mx-auto w-full max-w-5xl px-5 sm:px-8 py-7">
      <ViewHeader title="Plugins" kicker="Channels"
        live={mine ? <span>{installed.length ? `${installed.filter((p) => p.enabled).length} of ${installed.length} on` : 'Nothing installed yet'}
          {mine.home ? <> · your messages ring on <span className="text-ink">{byId[mine.home]?.manifest.name ?? mine.home}</span></> : <> · your messages stay in the web chat</>}</span> : undefined}
        actions={<button onClick={() => act('', 'refresh', () => load(true))} className="text-[12.5px] text-ink-mute hover:text-ink">Refresh</button>} />
      <div className="mb-5">
        <Tabs id="plugins" value={tab} onChange={setTab} items={[
          { id: 'browse', label: 'Browse' },
          { id: 'installed', label: <>Installed{installed.length ? <span className="ml-1.5 font-mono text-[11px] text-ink-mute">{installed.length}</span> : null}</> },
          { id: 'updates', label: <>Updates{updates.length ? <span className="ml-1.5 font-mono text-[11px] text-cyan-soft">{updates.length}</span> : null}</> },
        ] as const} />
      </div>
      {said && <p role="status" className="mb-4 text-[13px] text-ink-dim">{said}</p>}

      {tab === 'browse' && (!cat ? <Grid>{[0, 1, 2].map((i) => <Skeleton key={i} className="h-40" />)}</Grid>
        : cat.error ? <Empty title="The catalog isn't available" hint={cat.error} />
        : !cat.plugins.length ? <Empty title="The catalog is empty" hint="Nothing is published in it yet." />
        : <Grid>{[...cat.plugins].sort((a, b) => Number(b.recommended) - Number(a.recommended)).map((p) => (
            <Card key={p.id} p={p} onOpen={() => go(p.id)}
              action={p.installed ? <span className="text-[12px] text-ink-mute">Installed · {p.installed}</span>
                : p.blocked ? <span className="text-[12px] text-ink-mute" title={p.blocked}>Not allowed here</span>
                : <Action disabled={busy !== null} onClick={() => act(p.id, 'install', () => apiSend('POST', '/plugins/install', { id: p.id }), `${p.name} installed. Fill in its settings, then turn it on.`).then((ok) => { if (ok) go(p.id) })}>
                    {busy === p.id + 'install' ? 'Installing…' : 'Install'}</Action>} />
          ))}</Grid>)}

      {tab === 'installed' && (!mine ? <Skeleton className="h-40" /> : (
        <div className="flex flex-col gap-2">
          {!installed.length && <Empty title="No plugins installed" hint="Browse the catalog to connect a channel: messages there reach your agents." />}
          {installed.map((p) => (
            <Panel key={p.id} interactive onClick={() => go(p.id)} className="flex items-center gap-3 p-3.5">
              <Monogram name={p.manifest.name} />
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-[14px] font-medium text-ink">{p.manifest.name}</span>
                  <span className="font-mono text-[11px] text-ink-mute">{p.version}</span>
                  {mine.home === p.id && <Pill className="text-ink-dim border-line">Home</Pill>}
                </div>
                <div className="truncate text-[12.5px] text-ink-mute">{p.missing.length ? `Set ${p.missing.join(', ')} to turn it on` : p.state?.detail || p.manifest.description}</div>
              </div>
              <StatePill s={p.enabled ? p.state : { state: 'disabled' }} />
            </Panel>
          ))}
          {mine.policy.unverified && <Sideload busy={busy} act={act} />}
        </div>
      ))}

      {tab === 'updates' && (!cat ? <Skeleton className="h-40" /> : !updates.length ? <Empty title="Everything is up to date" />
        : <div className="flex flex-col gap-2">{updates.map((p) => (
            <Panel key={p.id} className="flex items-center gap-3 p-3.5">
              <Monogram name={p.name} />
              <div className="min-w-0 flex-1">
                <div className="text-[14px] font-medium text-ink">{p.name}</div>
                <div className="text-[12.5px] text-ink-mute"><span className="font-mono">{p.installed}</span> → <span className="font-mono text-ink-dim">{p.latest}</span></div>
              </div>
              <Action disabled={busy !== null} onClick={() => act(p.id, 'update', () => apiSend('POST', `/plugins/${p.id}/update`), `${p.name} updated to ${p.latest}.`)}>
                {busy === p.id + 'update' ? 'Updating…' : 'Update'}</Action>
            </Panel>
          ))}</div>)}
    </div></ScrollArea>
  )
}

function Grid({ children }: { children: ReactNode }) {
  return <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">{children}</div>
}

function Card({ p, onOpen, action }: { p: CatalogEntry; onOpen: () => void; action: ReactNode }) {
  return (
    <Panel className="flex flex-col gap-3 p-4">
      <button onClick={onOpen} className="flex items-start gap-3 text-left">
        <Monogram name={p.name} />
        <div className="min-w-0">
          <div className="text-[14px] font-medium text-ink">{p.name}</div>
          <div className="text-[12px] text-ink-mute">{p.publisher}</div>
        </div>
        {p.recommended && <Pill className="ml-auto text-ink-dim border-line">Recommended</Pill>}
      </button>
      <p className="line-clamp-3 text-[12.5px] leading-relaxed text-ink-dim">{p.description}</p>
      <div className="mt-auto flex items-center gap-2">
        <Verified on={p.verified} />
        <div className="ml-auto">{action}</div>
      </div>
    </Panel>
  )
}

function Permissions({ m }: { m: { runtime?: { type: string; shared?: boolean } | string; shared?: boolean; auto_update?: boolean; permissions?: { hosts?: string[]; webhook?: boolean } } }) {
  const rt = typeof m.runtime === 'string' ? m.runtime : m.runtime?.type
  const shared = typeof m.runtime === 'string' ? m.shared === true : m.runtime?.shared === true
  const hosts = m.permissions?.hosts ?? []
  return (
    <ul className="flex flex-col gap-1.5 text-[12.5px] text-ink-dim">
      <li>{shared ? 'Runs in one container that every company on this server shares. Each company\'s session is kept apart, and it has no access to your company\'s files or database.' : rt === 'container' ? 'Runs in its own container, with no access to your company\'s files or database.' : 'Runs as a process on this server, as your company\'s own user, with no access to its database.'}</li>
      <li>{hosts.length ? <>Talks to <span className="font-mono text-ink">{hosts.join(', ')}</span></> : 'Talks to no outside host.'}</li>
      {m.permissions?.webhook && <li>Receives its platform's webhooks at your company's public address.</li>}
      {m.auto_update && <li>Updates itself when its publisher releases a new version.</li>}
      <li>Sees only the messages of the chats you route to it. It never acts as you.</li>
    </ul>
  )
}

/* What a plugin's publisher says the owner must know first (manifest.notice: a risk its platform carries). Turning
   the plugin on waits for the tick. */
function Notice({ text, ask, agreed, setAgreed }: { text: string; ask: boolean; agreed: boolean; setAgreed: (v: boolean) => void }) {
  return (
    <div role="note" className="flex flex-col gap-2.5 rounded-xl border border-warn/50 bg-warn/10 p-3.5 text-[13px]">
      <div className="font-medium text-ink">Before you turn this on</div>
      <p className="whitespace-pre-line leading-relaxed text-ink-dim">{text}</p>
      {ask && (
        <label className="flex items-center gap-2 text-ink">
          <input type="checkbox" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />
          I understand, and I accept this risk
        </label>
      )}
    </div>
  )
}

function Detail({ inst, entry, home, busy, said, act, onRemoved }: {
  inst?: Installed; entry: CatalogEntry | null; home: string; busy: string | null; said: string | null
  act: Act; onRemoved: () => void
}) {
  const m = inst?.manifest
  const name = m?.name ?? entry!.name
  const id = inst?.id ?? entry!.id
  const [confirm, setConfirm] = useState(false)
  const [agreed, setAgreed] = useState(false)
  const notice = (m?.notice ?? entry?.notice ?? '').trim()
  const { agents } = useStore()
  const agentNames = useMemo(() => agents.map((a) => a.agent).sort(), [agents])
  const mustAgree = !!inst && !inst.enabled && notice !== '' && !agreed
  return (
    <div className="flex flex-col gap-5">
      <div className="flex items-start gap-4">
        <Monogram name={name} />
        <div className="min-w-0 flex-1">
          <h1 className="text-[24px] font-semibold tracking-[-0.02em] text-ink leading-tight">{name}</h1>
          <div className="mt-1 flex flex-wrap items-center gap-2 text-[12.5px] text-ink-mute">
            <span>{m?.publisher ?? entry!.publisher}</span>
            <span className="font-mono">{inst?.version ?? entry!.latest}</span>
            <Verified on={inst ? inst.verified === true : entry!.verified} />
            {inst?.source === 'sideload' && <Pill className="text-ink-mute border-line">Sideloaded</Pill>}
            {inst && <StatePill s={inst.enabled ? inst.state : { state: 'disabled' }} />}
          </div>
        </div>
        {!inst && entry && !entry.blocked && (
          <Action disabled={busy !== null} onClick={() => act(id, 'install', () => apiSend('POST', '/plugins/install', { id }), `${name} installed. Fill in its settings, then turn it on.`)}>
            {busy === id + 'install' ? 'Installing…' : 'Install'}</Action>
        )}
        {inst && (
          <Action disabled={busy !== null || mustAgree || (!inst.enabled && inst.missing.length > 0)}
            onClick={() => act(id, 'enable', () => apiSend('POST', `/plugins/${id}/enable`, { on: !inst.enabled, accepted: agreed }), inst.enabled ? `${name} is off.` : `${name} is on.`)}>
            {busy === id + 'enable' ? '…' : inst.enabled ? 'Turn off' : 'Turn on'}</Action>
        )}
      </div>
      {said && <p role="status" className="text-[13px] text-ink-dim">{said}</p>}
      {!inst && entry?.blocked && <Panel className="p-3.5 text-[13px] text-ink-dim">This plugin can't be installed here: {entry.blocked}.</Panel>}
      {entry?.update && inst && (
        <Panel className="flex items-center gap-3 p-3.5 text-[13px]">
          <span className="text-ink-dim">Version <span className="font-mono text-ink">{entry.latest}</span> is available.</span>
          <button disabled={busy !== null} onClick={() => act(id, 'update', () => apiSend('POST', `/plugins/${id}/update`), `${name} updated.`)}
            className="ml-auto rounded-lg border border-line bg-deck-3 px-3 py-1.5 text-ink hover:border-line-2 disabled:opacity-40">Update</button>
        </Panel>
      )}

      <p className="text-[13.5px] leading-relaxed text-ink-dim">{m?.description ?? entry!.description}</p>

      {notice && <Notice text={notice} ask={!!inst && !inst.enabled} agreed={agreed} setAgreed={setAgreed} />}

      {inst?.enabled && inst.state && <Pairing s={inst.state} />}

      {inst?.enabled && m?.kind === 'channel' && inst.state?.state === 'ready' && (
        <section className="relative">
          <SectionHead title="Chats it reads and answers" />
          <p className="mb-2 text-[12.5px] leading-relaxed text-ink-dim">
            Only the chats listed here reach your company, each to the agent you pick; every other chat is ignored, unless you allow all chats. When you
            add someone, tell the agent who they are and how to treat them: it reads that with every message from them.
            In a group only you can write to the agent, until you turn on "Anyone in the chat can write".
          </p>
          <ChannelChats channel={id} numbers={m.channel?.numbers === true} agents={agentNames} />
          <RouteToast />
        </section>
      )}

      {inst && (m?.settings?.length ?? 0) > 0 && (
        <section>
          <SectionHead title="Settings" />
          <SettingsForm inst={inst} busy={busy} act={act} />
        </section>
      )}

      <section>
        <SectionHead title="What it can do" />
        <Permissions m={m ?? entry!} />
      </section>

      {inst && m?.kind === 'channel' && (
        <section>
          <SectionHead title="Your messages" />
          <div className="flex flex-wrap items-center gap-3 text-[13px] text-ink-dim">
            <span>{home === id ? `Escalations, decisions and permission prompts ring you on ${name}.` : `Escalations, decisions and permission prompts ring you ${home ? 'on another channel' : 'in the web chat'}.`}</span>
            <button disabled={busy !== null} onClick={() => act(id, 'home', () => apiSend('PUT', '/plugins/home', { id: home === id ? '' : id }))}
              className="rounded-lg border border-line bg-deck-3 px-3 py-1.5 text-ink hover:border-line-2 disabled:opacity-40">
              {home === id ? 'Use the web chat instead' : `Ring me on ${name}`}</button>
          </div>
        </section>
      )}

      {inst && (
        <section>
          <SectionHead title="Remove" />
          {!confirm ? (
            <button onClick={() => setConfirm(true)} className="text-[13px] text-bad/90 hover:text-bad">Uninstall {name}…</button>
          ) : (
            <div className="flex flex-wrap items-center gap-2 text-[13px]">
              <span className="text-ink-dim">Its settings and token go. Old conversations stay readable.</span>
              <button disabled={busy !== null} onClick={() => act(id, 'remove', () => apiSend('DELETE', `/plugins/${id}`), `${name} uninstalled.`).then((ok) => { if (ok) onRemoved() })}
                className="rounded-lg border border-bad/40 bg-bad/10 px-3 py-1.5 text-bad hover:bg-bad/20 disabled:opacity-40">Uninstall</button>
              <button disabled={busy !== null} onClick={() => act(id, 'remove', () => apiSend('DELETE', `/plugins/${id}?purge=1`), `${name} and its data removed.`).then((ok) => { if (ok) onRemoved() })}
                className="rounded-lg border border-line px-3 py-1.5 text-ink-dim hover:text-ink disabled:opacity-40">Uninstall and delete its data</button>
              <button onClick={() => setConfirm(false)} className="px-2 text-ink-mute hover:text-ink">Cancel</button>
            </div>
          )}
        </section>
      )}
    </div>
  )
}

/* A plugin pairing with its platform shows what the platform needs: a QR to scan (an image the plugin made, data: only),
   a code to type, or a link to open (https only). */
function Pairing({ s }: { s: SetupState }) {
  if (s.state === 'error') return <Panel className="p-3.5 text-[13px] text-bad/90">{s.detail || 'The plugin reports an error.'}</Panel>
  if (s.state !== 'pairing') return null
  const qr = s.qr && /^data:image\/(png|svg\+xml|jpeg);base64,[A-Za-z0-9+/=]+$/.test(s.qr) ? s.qr : null
  const url = s.url && /^https:\/\//.test(s.url) ? s.url : null
  return (
    <Panel live className="flex flex-col items-center gap-3 p-5 text-center">
      <div className="text-[13.5px] text-ink">{s.detail || 'Link your account'}</div>
      {qr && <img src={qr} alt="Scan this code with the app" className="h-52 w-52 rounded-xl bg-white p-2" />}
      {s.code && <div className="font-mono text-[22px] tracking-[0.2em] text-ink">{s.code}</div>}
      {url && <a href={url} target="_blank" rel="noreferrer noopener" className="text-[13px] text-cyan-soft underline underline-offset-2">Open the link to connect</a>}
    </Panel>
  )
}

function SettingsForm({ inst, busy, act }: { inst: Installed; busy: string | null; act: Act }) {
  const spec = inst.manifest.settings ?? []
  const [vals, setVals] = useState<Record<string, unknown>>(() => Object.fromEntries(spec.map((s) => [s.key, s.type === 'secret' ? '' : inst.settings[s.key] ?? (s.type === 'bool' ? false : '')])))
  const set = (k: string, v: unknown) => setVals((o) => ({ ...o, [k]: v }))
  const field = 'w-full rounded-lg bg-deck-3/70 border border-line px-2.5 py-1.5 text-[13px] text-ink placeholder:text-ink-mute outline-none focus:border-cyan/60'
  function save() {
    const out: Record<string, unknown> = {}
    for (const s of spec) {
      const v = vals[s.key]
      if (s.type === 'secret' && v === '') continue                       // empty: keep what is set
      if (s.type === 'choice' && v === '') continue                       // nothing chosen: nothing to save
      out[s.key] = s.type === 'number' ? (v === '' ? null : Number(v)) : v
    }
    for (const k of Object.keys(out)) if (out[k] === null) delete out[k]
    act(inst.id, 'save', () => apiSend('PUT', `/plugins/${inst.id}/settings`, { values: out }), 'Saved.').then((ok) => {
      if (ok) setVals((o) => ({ ...o, ...Object.fromEntries(spec.filter((s) => s.type === 'secret').map((s) => [s.key, ''])) }))
    })
  }
  return (
    <form onSubmit={(e) => { e.preventDefault(); save() }} className="flex flex-col gap-3.5">
      {spec.map((s) => (
        <label key={s.key} className="flex flex-col gap-1">
          <span className="text-[12.5px] text-ink">{s.label}{s.required && <span className="text-ink-mute"> · required</span>}</span>
          {s.type === 'bool' ? (
            <input type="checkbox" checked={Boolean(vals[s.key])} onChange={(e) => set(s.key, e.currentTarget.checked)} className="h-4 w-4 accent-cyan" />
          ) : s.type === 'choice' ? (
            <select value={String(vals[s.key] ?? '')} onChange={(e) => set(s.key, s.options?.find((o) => String(o) === e.currentTarget.value) ?? e.currentTarget.value)} className={field}>
              <option value="" disabled>Choose…</option>
              {s.options?.map((o) => <option key={String(o)} value={String(o)}>{String(o)}</option>)}
            </select>
          ) : (
            <input type={s.type === 'secret' ? 'password' : s.type === 'number' ? 'number' : s.type === 'url' ? 'url' : 'text'}
              autoComplete={s.type === 'secret' ? 'new-password' : 'off'} value={String(vals[s.key] ?? '')}
              onChange={(e) => set(s.key, e.currentTarget.value)} className={field}
              placeholder={s.type === 'secret' && inst.secrets[s.key]?.set ? `set · …${inst.secrets[s.key].last4}` : ''} />
          )}
          {s.help && <span className="text-[11.5px] text-ink-mute">{s.help}</span>}
        </label>
      ))}
      <div><button disabled={busy !== null} className="rounded-lg border border-line bg-deck-3 px-3.5 py-1.5 text-[13px] text-ink hover:border-line-2 disabled:opacity-40">
        {busy === inst.id + 'save' ? 'Saving…' : 'Save settings'}</button></div>
    </form>
  )
}

/* Where the site allows unverified plugins: bring a container plugin's astryx-plugin.json yourself. */
function Sideload({ busy, act }: { busy: string | null; act: Act }) {
  const [text, setText] = useState('')
  const [bad, setBad] = useState<string | null>(null)
  function go() {
    let m: unknown
    try { m = JSON.parse(text) } catch { setBad('That isn\'t JSON.'); return }
    setBad(null)
    act('', 'sideload', () => apiSend('POST', '/plugins/sideload', { manifest: m }), 'Installed from its manifest.').then((ok) => { if (ok) setText('') })
  }
  return (
    <details className="mt-4 text-[13px]">
      <summary className="cursor-pointer text-ink-mute hover:text-ink">Install from a manifest (unverified)</summary>
      <div className="mt-3 flex flex-col gap-2">
        <p className="text-ink-mute">Paste a container plugin's <span className="font-mono">astryx-plugin.json</span>. Its image is pinned by digest; nobody has reviewed it.</p>
        <textarea value={text} onChange={(e) => setText(e.currentTarget.value)} rows={8} spellCheck={false}
          className="w-full rounded-lg bg-deck-3/70 border border-line p-2.5 font-mono text-[12px] text-ink outline-none focus:border-cyan/60" />
        {bad && <p className="text-bad/90">{bad}</p>}
        <div><button disabled={busy !== null || !text.trim()} onClick={go}
          className="rounded-lg border border-line bg-deck-3 px-3.5 py-1.5 text-ink hover:border-line-2 disabled:opacity-40">Install</button></div>
      </div>
    </details>
  )
}

/* ONE PLUGIN'S SETUP, on its own: its settings, turning it on, and its pairing, for a place outside this page (the
   team-arriving modal's "Connect a channel" step). The same parts the detail page uses. */
export function PluginSetup({ id, onDone }: { id: string; onDone: () => void }) {
  const [inst, setInst] = useState<Installed | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [said, setSaid] = useState<string | null>(null)
  const load = useCallback(async () => {
    try {
      const m = await apiSend<{ plugins: Installed[] }>('GET', '/plugins')
      setInst(m.plugins.find((p) => p.id === id) ?? null)
    } catch (e) { setSaid(errText(e, "Couldn't read the plugin.")) }
  }, [id])
  const settling = inst?.enabled && inst.state?.state !== 'ready'
  useEffect(() => {
    if (!settling) return
    const t = setInterval(load, 3000)
    return () => clearInterval(t)
  }, [settling, load])
  const act: Act = async (pid, what, fn, done) => {
    setBusy(pid + what); setSaid(null)
    let ok = false
    try { await fn(); ok = true; if (done) setSaid(done); await load() } catch (e) { setSaid(errText(e, 'That didn\'t work.')) }
    setBusy(null)
    return ok
  }
  const [looked, setLooked] = useState(false)
  useEffect(() => { load().then(() => setLooked(true)) }, [load])
  const [agreed, setAgreed] = useState(false)
  if (!inst) return (
    <div className="flex items-center gap-2 text-[13px] text-ink-mute">
      <span>{said ?? (looked ? "It isn't installed." : 'Installing…')}</span>
      {(said || looked) && <button type="button" onClick={onDone} className="ml-auto hover:text-ink">Close</button>}
    </div>
  )
  const ready = inst.enabled && inst.state?.state === 'ready'
  const notice = (inst.manifest.notice ?? '').trim()
  return (
    <div className="flex flex-col gap-3 text-left">
      <div className="flex items-center gap-2.5">
        <Monogram name={inst.manifest.name} />
        <div className="min-w-0 flex-1 text-[14px] font-medium text-ink">{inst.manifest.name}</div>
        <StatePill s={inst.enabled ? inst.state : { state: 'disabled' }} />
      </div>
      {!inst.enabled && notice && <Notice text={notice} ask agreed={agreed} setAgreed={setAgreed} />}
      {!inst.enabled && (inst.manifest.settings?.length ?? 0) > 0 && <SettingsForm inst={inst} busy={busy} act={act} />}
      {inst.enabled && inst.state && <Pairing s={inst.state} />}
      {said && <p role="status" className="text-[12.5px] text-ink-dim">{said}</p>}
      <div className="flex items-center gap-2">
        {!inst.enabled && (
          <Action disabled={busy !== null || inst.missing.length > 0 || (notice !== '' && !agreed)}
            onClick={() => act(id, 'enable', () => apiSend('POST', `/plugins/${id}/enable`, { on: true }))}>
            {busy === id + 'enable' ? 'Turning on…' : 'Turn on'}</Action>
        )}
        <button type="button" onClick={onDone} className="ml-auto text-[13px] text-ink-mute hover:text-ink">
          {ready ? 'Done' : 'Finish later on the Plugins page'}</button>
      </div>
    </div>
  )
}
