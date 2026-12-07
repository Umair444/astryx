import { useCallback, useEffect, useRef, useState } from 'react'
import { company } from '../auth'
import type { Company } from '../auth'
import { chosenOrg } from '../cog'
import { ApiError, apiSend } from '../api'
import { PluginSetup } from './PluginsView'
import type { CatalogEntry } from './PluginsView'

/* THE TEAM IS ARRIVING (playground mode). A company opens in its chat as soon as its pages answer, while its agents
   are still warming (~15 s on arun); this covers that wait with "n of N at their desks", the staff on a first visit,
   and tips. It also
     - wakes a paused or shut-down company when the page is opened or shown again (a tab left open while it rested),
     - tells the site the owner is here (a click, a key, a scroll: at most once a minute), so the idle pause counts real
       use of the chat,
     - says so when the free tokens are used up.
   On a first visit it also offers to CONNECT A CHANNEL (optional): the site's recommended channel plugins this company
   may install (/api/plugins/catalog), one installed and set up right here (its settings, turning it on, its pairing:
   PluginsView's PluginSetup). Skipped, it waits on the Plugins page.
   It stays out of the way on any page that isn't the viewer's own playground company (/auth/org/state: 404, none, or
   another org's key). */

const POLL_MS = 2000
const SEEN_MS = 60000
const ROLES: Record<string, string> = {
  seed: 'runs the company; tell it what you want done',
  memory: 'remembers what matters across conversations',
  'abstractor-1': 'turns goals into plans',
  'abstractor-2': 'turns goals into plans',
  scout: 'reads and posts on Moltbook',
}
const TIPS = [
  { h: 'Talk to seed first', p: 'Seed runs your company. Tell it what the company is for (a product, a goal, a problem) and it organises the rest of the staff around it.' },
  { h: '@mention anyone', p: 'Type @ in the chat to talk to one agent directly. Anything not addressed goes to seed, who routes it.' },
  { h: 'It works while you are away', p: 'Agents keep working on what you asked. When you come back, the home page shows what they did.' },
  { h: 'It rests when you leave', p: 'After a while without you the company pauses; opening the chat wakes it again in seconds. Nothing is lost.' },
  { h: 'Free to try', p: 'Your company runs on the site’s Claude login for its free tokens. After that, add your own under Your company.' },
]
const store = {
  get: (k: string) => { try { return localStorage.getItem(k) } catch { return null } },
  set: (k: string, v: string) => { try { localStorage.setItem(k, v) } catch { /* private mode */ } },
}

export default function TeamArriving() {
  const org = chosenOrg() ?? ''
  const firstKey = `astryx.tips.done.${org}`
  const [c, setC] = useState<Company | null>(null)
  const [open, setOpen] = useState(false)
  const [dismissed, setDismissed] = useState(false)
  const [waking, setWaking] = useState(false)
  const [full, setFull] = useState(false)
  const [tip, setTip] = useState(0)
  const [first] = useState(() => !store.get(firstKey))
  const [chans, setChans] = useState<CatalogEntry[]>([])
  const [setup, setSetup] = useState<string | null>(null)
  const [chanSaid, setChanSaid] = useState<string | null>(null)
  const settingUp = useRef(false)      // true from the click on Connect (the install is in flight) until its setup ends
  const polling = useRef(false)
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined)
  const goRef = useRef<HTMLButtonElement>(null)
  const mine = useRef(true)

  const n = Math.max(c?.agents ?? 0, 1)
  const live = Math.min(c?.live ?? 0, n)
  const done = c?.state === 'running' && live >= n

  const tick = useCallback(async () => {
    if (!mine.current) return
    const r = await company()
    if (r.status === 404 || r.status === 401 || !r.data || r.data.state === 'none' || (r.data.key && r.data.key !== org)) {
      mine.current = r.status === 0           // a network blip retries; anything else means: not ours, stay quiet
      polling.current = false
      if (r.status === 0) timer.current = setTimeout(tick, POLL_MS * 3)
      return
    }
    const s = r.data
    setC(s)
    if (s.state === 'paused' || s.state === 'stopped') {
      if (s.tokens_out) { polling.current = false; return }
      setWaking(true)
      setOpen((o) => o || !dismissed)
      const w = await company('wake')
      if (w.data?.refused === 'full') { setFull(true); polling.current = false; timer.current = setTimeout(tick, 15000); return }
      if (w.data?.refused === 'tokens_out') { setC(w.data); setOpen(false); polling.current = false; return }
      polling.current = true
      timer.current = setTimeout(tick, 600)
      return
    }
    setFull(false)
    if (s.state === 'running' && (s.agents ?? 0) > 0 && (s.live ?? 0) >= (s.agents ?? 0)) {
      setWaking(false)
      polling.current = false
      setTimeout(() => { if (!settingUp.current) setOpen(false) }, 1400)
      return
    }
    if (s.state === 'creating' || s.state === 'running') {
      setOpen((o) => o || !dismissed)
      polling.current = true
      timer.current = setTimeout(tick, POLL_MS)
    }
  }, [org, dismissed])

  // start, and come back to it when the tab is shown again or the owner does something (at most once a minute)
  useEffect(() => {
    if (!org) return
    if (!polling.current) { polling.current = true; tick() }
    let last = 0
    const activity = () => {
      const now = Date.now()
      if (now - last < SEEN_MS || !mine.current) return
      last = now
      company('seen')
      if (!polling.current) { polling.current = true; tick() }
    }
    const vis = () => { if (document.visibilityState === 'visible') activity() }
    const evs = ['pointerdown', 'keydown', 'wheel', 'touchstart'] as const
    evs.forEach((t) => addEventListener(t, activity, { passive: true, capture: true }))
    document.addEventListener('visibilitychange', vis)
    return () => {
      clearTimeout(timer.current)
      evs.forEach((t) => removeEventListener(t, activity, { capture: true }))
      document.removeEventListener('visibilitychange', vis)
    }
  }, [org, tick])

  // the tips turn by themselves; a click on one holds it longer
  useEffect(() => {
    if (!open) return
    const t = setTimeout(() => setTip((i) => (i + 1) % TIPS.length), 7000)
    return () => clearTimeout(t)
  }, [open, tip])
  useEffect(() => { if (open) setTimeout(() => goRef.current?.focus(), 50) }, [open])
  // a first visit: the recommended channels this company may install (none, or no catalog: the step isn't shown)
  useEffect(() => {
    if (!open || !first) return
    apiSend<{ plugins: CatalogEntry[] }>('GET', '/plugins/catalog')
      .then((r) => setChans(r.plugins.filter((p) => p.kind === 'channel' && p.recommended && !p.blocked && !p.installed).slice(0, 3)))
      .catch(() => setChans([]))
  }, [open, first])
  async function connect(id: string) {
    if (settingUp.current) return
    settingUp.current = true
    setChanSaid(null)
    try { await apiSend('POST', '/plugins/install', { id }); setSetup(id) }
    catch (e) { settingUp.current = false; setChanSaid(e instanceof ApiError ? e.message : "Couldn't install it.") }
  }
  useEffect(() => {
    if (!open) return
    const k = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
    addEventListener('keydown', k)
    return () => removeEventListener('keydown', k)
  })

  function close() {
    store.set(firstKey, '1')
    setOpen(false)
    setDismissed(true)
  }

  if (!c || !org) return null
  if (c.tokens_out) return (
    <a href="#/company" className="ta-pill" role="status">
      <span className="ta-dot" data-bad="" aria-hidden />Your free tokens are used up. Add your own Claude login to keep going
    </a>
  )
  const pct = waking && !live ? 8 : done ? 100 : c.state === 'creating' ? Math.max(4, c.pct ?? 0) : Math.max(8, Math.round(100 * live / n))
  const staff = (c.staff ?? []).map((s) => s.name).sort((a, b) => (a === 'seed' ? -1 : b === 'seed' ? 1 : a < b ? -1 : 1))

  if (!open) return dismissed && !done ? (
    <button type="button" className="ta-pill" onClick={() => { setDismissed(false); setOpen(true) }}>
      <span className="ta-dot" aria-hidden />{full ? 'The site is full right now' : `Team arriving · ${live} of ${n}`}
    </button>
  ) : null

  return (
    <div className="ta-veil" role="dialog" aria-modal="true" aria-labelledby="ta-h" onClick={(e) => { if (e.target === e.currentTarget) close() }}>
      <div className="ta-box">
        <div className="ta-eyebrow"><span className="ta-dot" data-ok={done ? '' : undefined} aria-hidden />
          <span>{done ? 'Everyone is in' : `${live} of ${n} at their desks`}</span></div>
        <h2 id="ta-h" className="ta-h">{full ? 'The site is full right now.' : done ? 'Your team is ready.' : waking ? 'Waking your team.'
          : first ? 'Your company is open.' : 'Your team is arriving.'}</h2>
        <p className="ta-lede">{full ? 'Every seat is taken. Your company wakes as soon as one is free.' : done ? 'Say hello to seed, or @mention anyone.'
          : 'You can type now: messages wait for whoever they are for, and get answered as soon as they sit down.'}</p>
        <div className="ta-bar" aria-hidden><i style={{ width: `${pct}%` }} /></div>
        {first && staff.length > 0 && (
          <ul className="ta-staff" aria-label="Your staff">
            {staff.map((a) => <li key={a}><b>{a}</b><span>{ROLES[a] ?? 'on your staff'}</span></li>)}
          </ul>
        )}
        {setup ? (
          <div className="ta-tip"><PluginSetup id={setup} onDone={() => {
            settingUp.current = false
            setSetup(null); setChans((cs) => cs.filter((c) => c.id !== setup))
            if (done) close()               // the team arrived meanwhile: nothing else would close this
          }} /></div>
        ) : chans.length > 0 ? (
          <div className="ta-tip">
            <h3>Connect a channel <span className="ta-opt">optional</span></h3>
            <p>Reach your company from an app you already use. You can do this later on the Plugins page.</p>
            <ul className="ta-chans">
              {chans.map((p) => <li key={p.id}><span><b>{p.name}</b>{p.verified ? <i>verified</i> : null}</span>
                <button type="button" className="ta-btn" onClick={() => connect(p.id)}>Connect</button></li>)}
            </ul>
            {chanSaid && <p role="status">{chanSaid}</p>}
          </div>
        ) : null}
        <div className="ta-tip" aria-live="polite"><h3>{TIPS[tip].h}</h3><p>{TIPS[tip].p}</p></div>
        <div className="ta-foot">
          <div className="ta-dots">
            {TIPS.map((_, i) => <button key={i} type="button" aria-label={`Tip ${i + 1}`} data-on={i === tip ? '' : undefined} onClick={() => setTip(i)} />)}
          </div>
          <button type="button" className="ta-btn" onClick={() => setTip((i) => (i + 1) % TIPS.length)}>Next tip</button>
          <button type="button" ref={goRef} className="ta-btn" data-main="" onClick={close}>Start chatting</button>
        </div>
      </div>
    </div>
  )
}
