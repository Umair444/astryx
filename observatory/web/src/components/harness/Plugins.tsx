import { useCallback, useEffect, useState } from 'react'
import { ApiError, api, apiSend, displayName } from '../../api'
import { Panel, SectionHead } from '../../ui/kit'
import PairQr from '../PairQr'
import type { Light } from './model'
import { LightDot, quiet } from './parts'

/* PLUGINS (docs/design/plugins.md §4, §5): what the org's agents can reach beyond itself, and the calls waiting on you.
   A plugin runs only once you've accepted the exact tools it lists, each with a class you chose; when its tools change,
   it waits for you again. A call that needs a person waits below, shown in core's own words, never the plugin's. */

type Row = { id: string; name: string; version: string; enabled: boolean; runtime: string; channel: boolean
  home: boolean; accepted: boolean; light: Light; notice: string; login: string }
type Tool = { name: string; description: string; params: string[]; proposed: string; current: string | null
  changed: boolean; pick: string; money: Record<string, unknown> | null }
type Review = { pin: string; accepted: string; changed: boolean; added: string[]; removed: string[]; tools: Tool[] }
type Approval = { id: number; plugin: string; tool: string; asked_by: string; from: string; card: [string, string][]; expires: string }

const CLASSES: [string, string][] = [
  ['readonly', 'Only reads'], ['send', 'Sends for you'], ['spend', 'Spends money'], ['delete', 'Deletes'],
  ['ask', 'Ask me every time'],
]
const asker = (e: string) => (e.startsWith('agent:') ? displayName(e.slice(6)) : e.replace(/^\w+:/, ''))
const message = (e: unknown) => (e instanceof ApiError ? e.message : String(e))

export default function Plugins() {
  const [rows, setRows] = useState<Row[] | null>(null)
  const [waiting, setWaiting] = useState<Approval[]>([])
  const [open, setOpen] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      setRows((await api<{ plugins: Row[] }>('/plugins')).plugins)
      setWaiting((await api<{ approvals: Approval[] }>('/plugins/approvals')).approvals)
    } catch { setRows(null) }
  }, [])
  useEffect(() => { void load() }, [load])

  if (!rows) return null                         // not the owner

  async function act(fn: () => Promise<unknown>) {
    setErr(null)
    try { await fn(); await load() } catch (e) { setErr(message(e)) }
  }

  return (
    <section className="mb-9 ax-controls">
      <SectionHead title="Plugins" count={rows.length || undefined} />
      {err && <p className="mb-2 text-[12.5px] text-bad">{err}</p>}
      <AddPlugin onAdded={load} />

      {waiting.length > 0 && (
        <Panel className="p-0 mb-3 overflow-hidden">
          <p className="px-5 pt-3.5 pb-1 text-[12px] text-ink-mute">Waiting for you</p>
          <ul className="divide-y divide-[var(--t-line)]">
            {waiting.map((a) => (
              <li key={a.id} className="px-5 py-3">
                <p className="text-[13px] text-ink">{a.asked_by.startsWith('card:') ? a.from : asker(a.asked_by)} wants to use <b>{a.plugin}</b> · {a.tool}</p>
                <dl className="mt-1.5 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-[12.5px]">
                  {a.card.map(([k, v], i) => (
                    <div key={i} className="contents">
                      <dt className="text-ink-mute">{k}</dt><dd className="text-ink break-all">{v}</dd>
                    </div>
                  ))}
                </dl>
                <div className="mt-2 flex gap-2">
                  <button className={quiet} onClick={() => act(() => apiSend('POST', `/plugins/approvals/${a.id}`, { approve: true }))}>Approve once</button>
                  <button className={quiet} onClick={() => act(() => apiSend('POST', `/plugins/approvals/${a.id}`, { approve: false }))}>Decline</button>
                </div>
              </li>
            ))}
          </ul>
        </Panel>
      )}

      {rows.length > 0 && (
        <Panel className="p-0 overflow-hidden">
          <ul className="divide-y divide-[var(--t-line)]">
            {rows.map((p) => (
              <li key={p.id} className="px-5 py-3">
                <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
                  <div className="min-w-0 flex-1">
                    <p className="text-[13.5px] text-ink">{p.name} <span className="text-ink-mute text-[12px]">{p.version}</span></p>
                    <p className="text-[12px] text-ink-dim">
                      {p.channel ? 'A channel' : 'Tools'} · {p.runtime === 'hosted' ? 'hosted by its publisher' : `runs here (${p.runtime})`}
                      {p.home ? ' · your home channel' : ''}
                    </p>
                  </div>
                  {p.accepted ? <LightDot light={p.light} /> : <span className="text-[12px] text-warn">Needs your review</span>}
                  <button className={quiet} onClick={() => setOpen(open === p.id ? null : p.id)}>{open === p.id ? 'Close' : 'Review tools'}</button>
                  <button className={quiet} disabled={!p.accepted}
                    title={p.accepted ? undefined : 'Review its tools first'}
                    onClick={() => act(() => apiSend('POST', `/plugins/${p.id}/enable`, { on: !p.enabled }))}>
                    {p.enabled ? 'Turn off' : 'Turn on'}
                  </button>
                </div>
                {p.notice && <p className="mt-1 text-[12px] text-ink-mute">{p.notice}</p>}
                {p.login === 'qr' && p.enabled && <PairQr path={`/plugins/${p.id}/pair`} onDone={() => void load()} />}
                {open === p.id && <ReviewPanel id={p.id} onDone={async () => { setOpen(null); await load() }} />}
              </li>
            ))}
          </ul>
        </Panel>
      )}
    </section>
  )
}

function ReviewPanel({ id, onDone }: { id: string; onDone: () => Promise<void> }) {
  const [r, setR] = useState<Review | null>(null)
  const [pick, setPick] = useState<Record<string, string>>({})
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    api<Review>(`/plugins/${id}/review`)
      .then((x) => { setR(x); setPick(Object.fromEntries(x.tools.map((t) => [t.name, t.pick]))) })   // a changed tool starts at "ask", never its old class
      .catch((e) => setErr(message(e)))
  }, [id])

  if (err) return <p className="mt-2 text-[12.5px] text-bad">{err}</p>
  if (!r) return <p className="mt-2 text-[12.5px] text-ink-mute">Asking the plugin what it offers…</p>

  async function accept() {
    setErr(null)
    try { await apiSend('POST', `/plugins/${id}/accept`, { pin: r!.pin, classes: pick }); await onDone() }
    catch (e) { setErr(message(e)) }
  }

  return (
    <div className="mt-3 rounded-xl border border-line p-3">
      {r.changed && r.accepted && (
        <p className="mb-2 text-[12.5px] text-warn">
          Its tools changed since you accepted them{r.added.length ? ` · new: ${r.added.join(', ')}` : ''}
          {r.removed.length ? ` · gone: ${r.removed.join(', ')}` : ''}. It waits until you accept again.
        </p>
      )}
      <ul className="space-y-2">
        {r.tools.map((t) => (
          <li key={t.name} className="flex flex-wrap items-start gap-x-3 gap-y-1">
            <div className="min-w-0 flex-1">
              <p className="text-[13px] text-ink">{t.name}{t.params.length ? <span className="text-ink-mute"> ({t.params.join(', ')})</span> : null}</p>
              {t.description && <p className="text-[12px] text-ink-dim">{t.description}</p>}
              {t.changed && <p className="text-[12px] text-warn">Changed since you accepted it{t.current ? ` (it was: ${CLASSES.find(([v]) => v === t.current)?.[1] ?? t.current})` : ' (new)'}. Choose again.</p>}
              {t.money && <p className="text-[12px] text-ink-mute">Declares what it spends, so a payment can be shown to you exactly</p>}
            </div>
            <select value={pick[t.name]} onChange={(e) => setPick({ ...pick, [t.name]: e.target.value })}
              className="rounded-lg border border-line bg-deck-2 px-2 py-1 text-[12.5px] text-ink">
              {CLASSES.map(([v, label]) => <option key={v} value={v} disabled={v === 'spend' && !t.money}>{label}</option>)}
            </select>
          </li>
        ))}
      </ul>
      <div className="mt-3 flex items-center gap-2">
        <button className={quiet} onClick={accept}>Accept these tools</button>
        <span className="text-[12px] text-ink-mute">Anything that sends, spends or deletes asks you first unless you allow it.</span>
      </div>
      {err && <p className="mt-2 text-[12.5px] text-bad">{err}</p>}
    </div>
  )
}


function AddPlugin({ onAdded }: { onAdded: () => Promise<void> }) {
  const [git, setGit] = useState('')
  const [commit, setCommit] = useState('')
  const [busy, setBusy] = useState(false)
  const [say, setSay] = useState<string | null>(null)
  async function add() {
    setBusy(true); setSay(null)
    try {
      const r = await apiSend<{ installed: string; warnings: string[] }>('POST', '/plugins/install', { git, commit })
      setSay(`Installed ${r.installed}. Review its tools below, then turn it on.${r.warnings?.length ? ' ' + r.warnings.join(' ') : ''}`)
      setGit(''); setCommit(''); await onAdded()
    } catch (e) { setSay(message(e)) } finally { setBusy(false) }
  }
  return (
    <Panel className="mb-3 px-5 py-3">
      <p className="text-[12px] text-ink-mute mb-2">Add a plugin from its git repository, pinned to one commit (never a branch: a branch can change under you)</p>
      <div className="flex flex-wrap gap-2">
        <input value={git} onChange={(e) => setGit(e.target.value)} placeholder="https://github.com/…"
          className="min-w-[16rem] flex-1 rounded-lg border border-line bg-deck-2 px-2.5 py-1.5 text-[12.5px] text-ink" />
        <input value={commit} onChange={(e) => setCommit(e.target.value.trim())} placeholder="commit (40 characters)"
          className="w-[22rem] max-w-full rounded-lg border border-line bg-deck-2 px-2.5 py-1.5 font-mono text-[12px] text-ink" />
        <button className={quiet} disabled={busy || !git || !/^[0-9a-f]{40}$/.test(commit)} onClick={add}>{busy ? 'Installing…' : 'Install'}</button>
      </div>
      {say && <p className="mt-2 text-[12.5px] text-ink-dim">{say}</p>}
    </Panel>
  )
}
