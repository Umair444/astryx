import { useCallback, useEffect, useState } from 'react'
import { Panel, SectionHead } from '../ui/kit'
import { cogApi, dollars } from '../auth'

/* THE COMPANIES on this site (playground mode, src/astryx/cog_life.py): every account's company, its state and why it
   stopped, its free tokens against its cap, and the super admin's acts on it. From /auth/cog/orgs. */
interface Org {
  key: string; name: string; email: string; state: string; stop_reason: string | null; note: string | null
  created: string | null; last_seen: string | null; tokens: number; own_tokens: number; cap: number
  tokens_out: boolean; login: 'own' | 'shared'; cog_admin: boolean; usd: number; usd_cap: number; cap_kind: 'tokens' | 'dollars'
}

const STATE: Record<string, string> = {
  creating: 'Setting up', running: 'Awake', paused: 'Paused', stopped: 'Shut down', failed: 'Setup failed',
}
const WHY: Record<string, string> = {
  idle: 'idle', tokens: 'out of free use', owner: 'by its owner', admin: 'by a super admin', signed_out: 'owner signed out',
  died: 'its services stopped', create: 'setup failed',
}

function ago(iso: string | null): string {
  if (!iso) return ''
  const s = (Date.now() - Date.parse(iso)) / 1000
  if (s < 90) return 'just now'
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400 * 2) return `${Math.round(s / 3600)} h ago`
  return `${Math.round(s / 86400)} days ago`
}
const fmt = (n: number) => n >= 1e6 ? `${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)}M` : n >= 1e3 ? `${Math.round(n / 1e3)}k` : String(n)

type Capacity = { host: number | null; agents: number | null; more: number | null; fits: boolean }

/* How many companies are awake and what the memory still holds: the limit is the server's free memory, with the
   admin's ceiling on top when one is set. */
function roomLine(awake: number, ceiling: number, c?: Capacity): string {
  const head = ceiling ? `${awake} of at most ${ceiling} awake` : `${awake} awake`
  if (!c || c.more === null) return head
  const gb = (mb: number | null) => mb === null ? '' : `${(Math.max(0, mb) / 1024).toFixed(1)} GB`
  const free = [c.host !== null && `${gb(c.host)} free`, c.agents !== null && `${gb(c.agents)} for agents`].filter(Boolean).join(', ')
  return `${head} · ${c.fits ? `room for about ${c.more} more` : 'full: new ones wait'} (${free})`
}

export default function CogCompanies() {
  const [orgs, setOrgs] = useState<Org[] | null>(null)
  const [meta, setMeta] = useState<{ playground: boolean; max_awake: number; capacity?: Capacity } | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [confirm, setConfirm] = useState<string | null>(null)
  const load = useCallback(async () => {
    try {
      const r = await cogApi<{ orgs: Org[]; playground: boolean; max_awake: number; capacity?: Capacity }>('orgs')
      if (!r.ok) { setError("Couldn't read the companies."); return }
      const j = r.data
      setOrgs(j.orgs); setMeta({ playground: j.playground, max_awake: j.max_awake, capacity: j.capacity })
    } catch { setError("Couldn't read the companies.") }
  }, [])
  useEffect(() => {
    load()
    const t = setInterval(load, 10000)
    return () => clearInterval(t)
  }, [load])

  async function act(o: Org, what: 'pause' | 'wake' | 'stop' | 'delete' | 'tokens' | 'cap-tokens' | 'cap-dollars') {
    setBusy(o.key); setError(null)
    try {
      const r = await cogApi<Record<string, unknown>>(`orgs/${encodeURIComponent(o.key)}/${what}`, 'POST', {})
      const j = r.data as { refused?: string; error?: string }
      if (!r.ok) setError(j.refused === 'full' ? 'The site already has as many companies awake as it allows.'
        : j.refused === 'tokens_out' ? 'That company is out of free use: give it more first.' : (j.error ?? "That didn't work."))
    } catch { setError("That didn't work.") }
    setBusy(null); setConfirm(null); load()
  }

  const awake = (orgs ?? []).filter((o) => o.state === 'running' || o.state === 'creating').length
  return (
    <section>
      <SectionHead title="Companies" count={orgs?.length}
        right={meta && <span className="text-[11.5px] text-ink-mute">{meta.playground ? roomLine(awake, meta.max_awake, meta.capacity) : 'Playground mode is off'}</span>} />
      {error && <p role="alert" className="mb-3 text-[13px] text-bad">{error}</p>}
      <Panel>
        {orgs === null && !error && <div className="px-4 py-6 text-[13px] text-ink-mute">Reading companies…</div>}
        {orgs?.length === 0 && <div className="px-4 py-6 text-[13px] text-ink-mute">No companies yet. Each new account gets one while playground mode is on.</div>}
        <ul className="divide-y divide-line">
          {(orgs ?? []).map((o) => (
            <li key={o.key} className="px-4 py-3.5">
              <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                <span className="text-[14px] text-ink">{o.name}</span>
                <span className="text-[12.5px] text-ink-dim">{o.email}</span>
                <span className="font-mono text-[11.5px] text-ink-mute">{o.key}</span>
                <span className={`ml-auto text-[12px] ${o.state === 'running' ? 'text-good' : o.state === 'failed' ? 'text-bad' : 'text-ink-mute'}`}>
                  {STATE[o.state] ?? o.state}{o.stop_reason && o.state !== 'running' ? ` · ${WHY[o.stop_reason] ?? o.stop_reason}` : ''}
                </span>
              </div>
              <div className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-[12px] text-ink-mute">
                <span>{o.login === 'own' ? 'own Claude login' : <>{o.cap_kind === 'dollars'
                  ? <>${dollars(o.usd)} of {o.usd_cap ? `$${dollars(o.usd_cap)}` : '∞'} free</>
                  : <>{fmt(Math.max(0, o.tokens - o.own_tokens))} of {o.cap ? fmt(o.cap) : '∞'} free tokens</>}
                  {o.tokens_out && <span className="text-bad"> · used up</span>}
                  <button disabled={busy === o.key} className="ml-2 underline decoration-dotted hover:text-ink"
                    title={o.cap_kind === 'dollars' ? `Limit it by tokens instead (${fmt(Math.max(0, o.tokens - o.own_tokens))} used)` : `Limit it by dollars instead ($${dollars(o.usd)} spent)`}
                    onClick={() => act(o, o.cap_kind === 'dollars' ? 'cap-tokens' : 'cap-dollars')}>
                    {o.cap_kind === 'dollars' ? 'use token cap' : 'use dollar cap'}</button></>}</span>
                <span>seen {ago(o.last_seen)}</span>
                {o.note && o.state === 'failed' && <span className="text-bad truncate max-w-full">{o.note}</span>}
                <span className="ml-auto flex gap-3">
                  {o.state === 'running' && <button disabled={busy === o.key} className="hover:text-ink" onClick={() => act(o, 'pause')}>Pause</button>}
                  {(o.state === 'paused' || o.state === 'stopped') && <button disabled={busy === o.key} className="hover:text-ink" onClick={() => act(o, 'wake')}>Wake</button>}
                  {o.state === 'paused' && <button disabled={busy === o.key} className="hover:text-ink" onClick={() => act(o, 'stop')}>Shut down</button>}
                  {o.login === 'shared' && <button disabled={busy === o.key} className="hover:text-ink" onClick={() => act(o, 'tokens')}>+ free use</button>}
                  {confirm === o.key
                    ? <><button disabled={busy === o.key} className="text-bad" onClick={() => act(o, 'delete')}>Delete for good</button>
                        <button className="hover:text-ink" onClick={() => setConfirm(null)}>Keep</button></>
                    : <button disabled={busy === o.key} className="hover:text-bad" onClick={() => setConfirm(o.key)}>Delete</button>}
                </span>
              </div>
            </li>
          ))}
        </ul>
      </Panel>
    </section>
  )
}
