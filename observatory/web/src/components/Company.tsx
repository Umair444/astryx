import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { company, dollars, readMethods } from '../auth'
import type { Company, Me } from '../auth'
import { chooseOrg, chosenOrg } from '../cog'

/* YOUR COMPANY (playground mode: src/astryx/cog_life.py, front.py /auth/org/*). Two screens:
     CompanyGate     after sign-in, on a playground site: into your company. Being set up: a progress bar; paused or
                     shut down: woken first; none (deleted, or setup failed): make one. Then straight to its chat.
     CompanyScreen   #/company: its state, its free tokens, pause, delete, and your own Claude login. */

const fmt = (n: number) => n.toLocaleString()

/* the one "Sign in first" / gate look (#/company, #/cog): serif title, a line, one primary action */
export function Frame({ title, lede, children }: { title: string; lede?: ReactNode; children?: ReactNode }) {
  return (
    <main className="min-h-dvh bg-deck text-ink grid place-items-center px-4 py-12">
      <div className="w-full max-w-[26rem]">
        <h1 className="auth-display text-center">{title}</h1>
        {lede && <p className="mt-6 text-center text-[15px] leading-relaxed text-ink-dim">{lede}</p>}
        <div className="mt-8">{children}</div>
      </div>
    </main>
  )
}

function enter(c: Company) {
  if (!c.key) return
  if (!location.hash.startsWith('#/chat')) location.hash = '#/chat'
  if (chosenOrg() === c.key) location.reload()
  else chooseOrg(c.key)
}

export function CompanyGate({ me, fallback }: { me: Me; fallback: ReactNode }) {
  const [play, setPlay] = useState<boolean | null>(null)
  const [c, setC] = useState<Company | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [mission, setMission] = useState('')
  const [busy, setBusy] = useState(false)
  const shown = useRef(Date.now())

  useEffect(() => { readMethods().then((m) => setPlay(m.playground)) }, [])
  useEffect(() => {
    if (!play) return
    let live = true
    let t: ReturnType<typeof setTimeout>
    const tick = async () => {
      const r = await company()
      if (!live) return
      if (r.status === 404) { setPlay(false); return }
      if (!r.data) { t = setTimeout(tick, 3000); return }
      setC(r.data)
      if (r.data.state === 'paused' || r.data.state === 'stopped') {
        // out of free tokens: a paused company's pages are still up and its chat says what to do; a shut-down one has no
        // chat to open (entering it only reloads back here, a loop), so this screen says it and points to the way on
        if (r.data.tokens_out) { if (r.data.pages) enter(r.data); return }
        const w = await company('wake')
        if (!live) return
        if (w.data?.refused === 'full') { setError('The site is full right now: every seat is taken. Try again in a few minutes.'); t = setTimeout(tick, 15000); return }
        if (w.data) setC(w.data)
        t = setTimeout(tick, 500)
        return
      }
      if (r.data.state === 'running' && r.data.pages) { enter(r.data); return }
      if (r.data.state === 'creating' || r.data.state === 'running') t = setTimeout(tick, 700)
    }
    tick()
    return () => { live = false; clearTimeout(t) }
  }, [play])

  if (play === false) return <>{fallback}</>
  if (play === null || c === null) return <main className="min-h-dvh bg-deck" aria-busy="true" />
  if (c.state === 'none' || c.state === 'failed') return (
    <Frame title={c.state === 'failed' ? 'Setup didn’t finish' : 'Your company'}
      lede={c.state === 'failed' ? 'Something went wrong setting up your company. Try again; nothing you made is lost.'
        : <>You're signed in as <span className="text-ink">{me.user}</span>. Make your company: its staff get to work on their own.</>}>
      <form className="space-y-4" onSubmit={async (e) => {
        e.preventDefault()
        if (busy) return
        setBusy(true); setError(null)
        const r = await company('create', { mission })
        setBusy(false)
        if (r.data) { setC(r.data); location.reload() } else setError(r.error ?? "Couldn't start it. Try again.")
      }}>
        <label htmlFor="co-mission" className="block text-[13px] font-medium text-ink-dim">What should it work on? <span className="text-ink-mute">(optional)</span></label>
        <textarea id="co-mission" rows={3} maxLength={2000} value={mission} onChange={(e) => setMission(e.currentTarget.value)}
          className="cog-input w-full h-auto py-2.5" placeholder="A one-line mission: a product, a goal, a problem" />
        {error && <p role="alert" className="text-[13px] text-bad">{error}</p>}
        <button type="submit" disabled={busy} className="auth-primary w-full">{busy ? 'Starting…' : 'Make my company'}</button>
      </form>
    </Frame>
  )
  if (c.tokens_out && !c.pages) return (
    <Frame title="Its free tokens are used up"
      lede={<>Your company used its {c.cap ? fmt(c.cap) : ''} free tokens and was shut down. Nothing it made is lost.
        Add your own Claude login and it wakes on your subscription.</>}>
      <button className="auth-primary w-full" onClick={() => { location.hash = '#/company'; location.reload() }}>Add my Claude login</button>
    </Frame>
  )
  const pct = c.state === 'creating' ? Math.max(4, c.pct ?? 0) : 96
  const waking = c.state !== 'creating'
  return (
    <Frame title={waking ? 'Waking your team' : 'Setting up your company'}
      lede={waking ? 'Your company was resting. It opens in a few seconds.'
        : 'Its staff, desks and database are being made. The chat opens in a few seconds.'}>
      <div className="h-1.5 rounded-full bg-deck-3 overflow-hidden" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct}>
        <div className="h-full bg-cyan transition-[width] duration-700 ease-out" style={{ width: `${pct}%` }} />
      </div>
      <p className="mt-3 text-center text-[13px] text-ink-mute" aria-live="polite">
        {error ?? (Date.now() - shown.current > 30000 ? 'Taking longer than usual…' : '')}
      </p>
    </Frame>
  )
}

const WHY: Record<string, string> = {
  idle: 'It paused because nobody was using it.', tokens: 'Its free use is used up.',
  owner: 'You paused it.', admin: 'The site’s admin paused it.', signed_out: 'It paused when you signed out.',
}

export default function CompanyScreen() {
  const [c, setC] = useState<Company | null>(null)
  const [missing, setMissing] = useState<'out' | 'none' | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const [token, setToken] = useState('')
  const [confirm, setConfirm] = useState('')
  const [deleting, setDeleting] = useState(false)
  const load = async () => {
    const r = await company()
    if (r.status === 401) setMissing('out')
    else if (r.status === 404 || r.data?.state === 'none') setMissing('none')
    else if (r.data) setC(r.data)
  }
  useEffect(() => { load() }, [])

  async function act(path: string, body?: unknown, done?: string) {
    setBusy(path); setMsg(null)
    const r = await company(path, body ?? {})
    setBusy(null)
    if (r.status >= 400 && !(path === 'wake' && r.data)) { setMsg(r.error ?? "That didn't work. Try again."); return false }
    if (r.data) setC(r.data)
    if (path === 'wake' && r.data?.refused) {
      setMsg(r.data.refused === 'full' ? 'The site is full right now. Try again in a few minutes.' : 'Its free use is used up: add your own Claude login below.')
      return false
    }
    if (done) setMsg(done)
    return true
  }

  if (missing) return (
    <Frame title={missing === 'out' ? 'Sign in first' : 'No company here'}
      lede={missing === 'out' ? 'Your company is behind your sign-in.' : "This account has no company on this site."}>
      <a href={missing === 'out' ? '#/sign-in?next=%2Fcompany' : '#/'} className="auth-primary w-full">{missing === 'out' ? 'Sign in' : 'Back'}</a>
    </Frame>
  )
  if (!c) return <main className="min-h-dvh bg-deck" aria-busy="true" />
  const used = c.tokens ?? 0, cap = c.cap ?? 0, usd = c.usd ?? 0
  const byUsd = c.cap_kind === 'dollars', usdCap = byUsd ? c.usd_cap ?? 0 : 0
  return (
    <main className="min-h-dvh bg-deck text-ink">
      <div className="mx-auto max-w-2xl px-4 sm:px-6 py-8 sm:py-12">
        <a href="#/chat" className="text-[13px] text-ink-mute hover:text-ink" onClick={(e) => { e.preventDefault(); enter(c) }}>← Back to the chat</a>
        <h1 className="mt-4 text-[28px] sm:text-[32px] font-semibold tracking-[-0.02em]">{c.name || 'Your company'}</h1>
        <p className="mt-1.5 text-[14px] text-ink-dim">
          {c.state === 'running' ? `Awake${c.agents ? ` · ${c.live ?? 0} of ${c.agents} at their desks${c.awake !== undefined && c.awake < (c.live ?? 0) ? `, ${(c.live ?? 0) - c.awake} resting until there\u2019s work` : ''}` : ''}.`
            : c.state === 'creating' ? 'Being set up.' : `${c.state === 'paused' ? 'Paused' : 'Shut down'}. ${WHY[c.stop_reason ?? ''] ?? ''}`}
          {c.state === 'running' && c.idle_min ? ` It pauses after ${c.idle_min} minutes without you, and wakes when you open it.` : ''}
        </p>
        <div className="mt-5 flex flex-wrap gap-3">
          {c.state === 'running'
            ? <button className="ax-action px-4 py-2 rounded-xl text-[13px]" disabled={!!busy} onClick={() => act('pause', {}, 'Paused. Open the chat to wake it.')}>{busy === 'pause' ? 'Pausing…' : 'Pause it'}</button>
            : (c.state === 'paused' || c.state === 'stopped') && <button className="ax-action px-4 py-2 rounded-xl text-[13px]" disabled={!!busy}
                onClick={async () => { if (await act('wake')) enter(c) }}>{busy === 'wake' ? 'Waking…' : 'Wake it'}</button>}
          <button className="px-4 py-2 rounded-xl text-[13px] text-ink-dim hover:text-ink" onClick={() => enter(c)}>Open the chat</button>
        </div>
        {msg && <p role="status" className="mt-3 text-[13px] text-ink-dim">{msg}</p>}

        <section className="mt-10">
          <h2 className="text-[12px] font-semibold uppercase tracking-[0.14em] text-ink-dim">Free use</h2>
          {c.login === 'own' ? (
            <p className="mt-2 text-[14px] text-ink-dim">It runs on your own Claude login, with no limit here.</p>
          ) : (<>
            {byUsd && usdCap > 0 && <>
              <div className="mt-3 h-2 rounded-full bg-deck-3 overflow-hidden" role="progressbar" aria-valuemin={0} aria-valuemax={usdCap} aria-valuenow={usd}
                aria-label="Free dollars used">
                <div className={`h-full ${c.tokens_out ? 'bg-bad' : 'bg-cyan'}`} style={{ width: `${Math.min(100, 100 * usd / usdCap)}%` }} />
              </div>
              <p className="mt-2 text-[13px] text-ink-mute">${dollars(usd)} of ${dollars(usdCap)} free use spent (Claude's own estimate).
                {c.tokens_out && <span className="text-bad"> Used up: add your own Claude login to keep going.</span>}</p>
            </>}
            {!byUsd && <><div className="mt-3 h-2 rounded-full bg-deck-3 overflow-hidden" role="progressbar" aria-valuemin={0} aria-valuemax={cap || 1} aria-valuenow={used}
              aria-label="Free tokens used">
              <div className={`h-full ${c.tokens_out ? 'bg-bad' : 'bg-cyan'}`} style={{ width: `${cap ? Math.min(100, 100 * used / cap) : 0}%` }} />
            </div>
            <p className="mt-2 text-[13px] text-ink-mute">{fmt(used)} of {cap ? fmt(cap) : 'unlimited'} free tokens used.
              {c.tokens_out && <span className="text-bad"> Used up: add your own Claude login to keep going.</span>}</p></>}
          </>)}
        </section>

        <section className="mt-10">
          <h2 className="text-[12px] font-semibold uppercase tracking-[0.14em] text-ink-dim">Your Claude login</h2>
          <p className="mt-2 text-[13.5px] text-ink-dim">With a Claude subscription, run <code className="font-mono text-ink">claude setup-token</code> in
            Claude Code and paste the token here. Your company then runs on your own subscription. It is stored encrypted and used only by your company.</p>
          <form className="mt-3 flex gap-2" onSubmit={async (e) => {
            e.preventDefault()
            if (!token.trim()) return
            if (await act('claude-login', { token }, 'Saved. Your company runs on your login now.')) setToken('')
          }}>
            <label htmlFor="co-token" className="sr-only">Claude login token</label>
            <input id="co-token" type="password" autoComplete="off" className="cog-input flex-1" value={token}
              placeholder={c.login === 'own' ? 'saved · paste a new one to replace it' : 'sk-ant-oat01-…'} onChange={(e) => setToken(e.currentTarget.value)} />
            <button className="ax-action px-4 rounded-xl text-[13px]" disabled={!!busy || !token.trim()}>Save</button>
          </form>
          {c.login === 'own' && <button className="mt-2 text-[12.5px] text-ink-mute hover:text-bad" disabled={!!busy}
            onClick={() => act('claude-login/remove', {}, 'Removed. It runs on the free allowance again.')}>Remove my login</button>}
        </section>

        <section className="mt-12 pt-6 border-t border-line">
          <h2 className="text-[12px] font-semibold uppercase tracking-[0.14em] text-bad">Delete the company</h2>
          {!deleting ? (
            <button className="mt-3 text-[13px] text-ink-dim hover:text-bad" onClick={() => setDeleting(true)}>Delete it…</button>
          ) : (
            <form className="mt-3 space-y-2" onSubmit={async (e) => {
              e.preventDefault()
              if (await act('delete', { confirm }, '')) { location.hash = '#/'; location.reload() }
            }}>
              <p className="text-[13.5px] text-ink-dim">Its staff, their work and its database are removed for good. Type <b className="text-ink">{c.name}</b> to confirm.</p>
              <div className="flex gap-2">
                <label htmlFor="co-del" className="sr-only">Company name</label>
                <input id="co-del" className="cog-input flex-1" value={confirm} onChange={(e) => setConfirm(e.currentTarget.value)} autoComplete="off" />
                <button className="px-4 rounded-xl text-[13px] border border-bad text-bad disabled:opacity-40" disabled={confirm !== c.name || !!busy}>
                  {busy === 'delete' ? 'Deleting…' : 'Delete'}</button>
              </div>
            </form>
          )}
        </section>
      </div>
    </main>
  )
}
