import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Modal } from '@mantine/core'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { api, apiPost, apiSend, displayName } from '../api'
import { chosenOrg } from '../cog'
import { useStore } from '../store'
import { openOnboarding, useOnboarding } from '../ui/onboard'
import { loadRoutes, routeChat, useRoutes, ANY, refOf } from '../ui/routes'
import { AllowAll } from './ChannelRail'
import { errText, Monogram, Notice, Pairing, SettingsForm, StatePill } from './PluginsView'
import type { Act, CatalogEntry, Installed } from './PluginsView'

/* A PLUGIN'S GUIDED SETUP (owner 12-08: "each plugin should have its onboarding setup too, a modal step by step, like
   showing the QR code, and adding numbers"). One modal, any plugin, its steps read off the plugin itself:
     1 Before you start   what it is, and the publisher's notice to accept (WhatsApp: use a spare number, never your own)
     2 Settings           only when it has some (WhatsApp: link by QR, or by a code for a number)
     3 Link               turn it on, then its platform's pairing (the QR to scan, the code to type) until it connects
     4 You                a channel of people: your own account, proven by a YES from it (/api/me/channels), then
                          routed to seed and, if you like, where the team rings you
     5 Everyone else      a channel: let every new chat in, with what the agent should know about them (AllowAll)
   Each step can be left: the plugin page keeps everything as it is. Opened by openOnboarding(id). */

type StepId = 'intro' | 'settings' | 'link' | 'you' | 'others'
const TITLES: Record<StepId, string> = { intro: 'Before you start', settings: 'Settings', link: 'Link', you: 'You', others: 'Everyone else' }
interface Mine { who: string; linked: { channel: string; account: string }[]; asked: { channel: string; account: string }[]
  channels: { channel: string; title: string; numbers: boolean; proof: 'reply' | 'code' }[] }
const digits = (s: string) => s.split('@')[0].replace(/\D/g, '')

export default function PluginOnboarding() {
  const id = useOnboarding()
  return (
    <Modal opened={!!id} onClose={() => openOnboarding(null)} centered radius="lg" size={520} withCloseButton={false}
      overlayProps={{ backgroundOpacity: 0.45, blur: 3 }} transitionProps={{ transition: 'pop', duration: 180 }}>
      {id && <Wizard key={id} id={id} />}
    </Modal>
  )
}

function Wizard({ id }: { id: string }) {
  const [inst, setInst] = useState<Installed | null>(null)
  const [entry, setEntry] = useState<CatalogEntry | null>(null)
  const [looked, setLooked] = useState(false)
  const [step, setStep] = useState<StepId>('intro')
  const [dir, setDir] = useState(1)
  const [busy, setBusy] = useState<string | null>(null)
  const [said, setSaid] = useState<string | null>(null)
  const [agreed, setAgreed] = useState(false)
  const reduce = useReducedMotion()

  const load = useCallback(async () => {
    const [m, c] = await Promise.allSettled([
      apiSend<{ plugins: Installed[] }>('GET', '/plugins'),
      apiSend<{ plugins: CatalogEntry[] }>('GET', '/plugins/catalog'),
    ])
    if (m.status === 'fulfilled') setInst(m.value.plugins.find((p) => p.id === id) ?? null)
    if (c.status === 'fulfilled') setEntry(c.value.plugins.find((p) => p.id === id) ?? null)
    setLooked(true)
    return m.status === 'fulfilled' ? m.value.plugins.find((p) => p.id === id) ?? null : null
  }, [id])
  useEffect(() => { load() }, [load])

  const name = inst?.manifest.name ?? entry?.name ?? id
  const channel = (inst?.manifest.kind ?? entry?.kind) === 'channel'
  const numbers = inst?.manifest.channel?.numbers === true
  const notice = (inst?.manifest.notice ?? entry?.notice ?? '').trim()
  const hasSettings = (inst?.manifest.settings ?? entry?.settings ?? []).length > 0
  const ready = !!inst?.enabled && inst.state?.state === 'ready'
  const steps = useMemo<StepId[]>(() => ['intro', ...(hasSettings ? ['settings' as const] : []), 'link',
    ...(channel ? ['you' as const, 'others' as const] : [])], [hasSettings, channel])
  const at = steps.indexOf(step)
  const move = (to: StepId) => { setDir(steps.indexOf(to) >= at ? 1 : -1); setSaid(null); setStep(to) }
  const next = () => { const n = steps[at + 1]; if (n) move(n); else finish() }
  const finish = () => { openOnboarding(null); location.hash = `#/plugins/${encodeURIComponent(id)}` }

  // the pairing changes on its own (a QR, a reconnect, connected): look again while the Link step waits for it
  const settling = step === 'link' && !!inst?.enabled && !ready
  useEffect(() => {
    if (!settling) return
    const t = setInterval(load, 2500)
    return () => clearInterval(t)
  }, [settling, load])

  const act: Act = async (pid, what, fn, done) => {
    setBusy(pid + what); setSaid(null)
    let ok = false
    try { await fn(); ok = true; if (done) setSaid(done); await load() } catch (e) { setSaid(errText(e, "That didn't work.")) }
    setBusy(null)
    return ok
  }

  async function start() {             // step 1's Continue: install it (if it isn't), then on
    if (!inst) {
      if (entry?.blocked) { setSaid(`It can't be installed here: ${entry.blocked}.`); return }
      if (!await act(id, 'install', () => apiSend('POST', '/plugins/install', { id }))) return
    }
    next()
  }

  if (!looked) return <div className="p-6 text-[13px] text-ink-mute">Reading {id}…</div>
  if (!inst && !entry) return (
    <div className="p-6 flex items-center gap-3 text-[13px] text-ink-dim">
      <span className="flex-1">This plugin isn't installed, and the catalog doesn't offer it.</span>
      <button onClick={() => openOnboarding(null)} className="text-ink-mute hover:text-ink">Close</button>
    </div>
  )

  return (
    <div className="flex flex-col">
      <header className="flex items-center gap-3 px-1 pb-3">
        <Monogram name={name} id={id} />
        <div className="min-w-0 flex-1">
          <div className="text-[16px] font-semibold text-ink leading-tight">Set up {name}</div>
          <div className="text-[12px] text-ink-mute">Step {at + 1} of {steps.length} · {TITLES[step]}</div>
        </div>
        {inst && <StatePill s={inst.enabled ? inst.state : { state: 'disabled' }} />}
        <button onClick={() => openOnboarding(null)} aria-label="Close" title="Close: everything stays as it is"
          className="w-7 h-7 grid place-items-center rounded-full text-ink-mute hover:text-ink hover:bg-deck-3/70">✕</button>
      </header>
      <ol className="flex gap-1.5 px-1 pb-4" aria-label="Setup steps">
        {steps.map((s, i) => (
          <li key={s} className="flex-1" aria-current={s === step ? 'step' : undefined}>
            <span className="block h-1 rounded-full transition-colors duration-300"
              style={{ background: i <= at ? 'var(--t-accent)' : 'color-mix(in srgb, var(--t-fg) 12%, transparent)' }} />
            <span className={`mt-1 block truncate text-[10.5px] ${i === at ? 'text-ink' : 'text-ink-mute'}`}>{TITLES[s]}</span>
          </li>
        ))}
      </ol>
      <div className="relative overflow-hidden px-1" style={{ minHeight: 220 }}>
        <AnimatePresence mode="wait" initial={false} custom={dir}>
          <motion.div key={step} custom={dir}
            initial={reduce ? { opacity: 0 } : { opacity: 0, x: 24 * dir }} animate={{ opacity: 1, x: 0 }}
            exit={reduce ? { opacity: 0 } : { opacity: 0, x: -24 * dir }} transition={{ duration: 0.18, ease: [0.2, 0.8, 0.2, 1] }}
            className="flex flex-col gap-3.5">
            {step === 'intro' && (<>
              <p className="text-[13.5px] leading-relaxed text-ink-dim">{inst?.manifest.description ?? entry?.description}</p>
              {channel && (
                <div className="rounded-xl border border-line bg-deck-3/40 p-3.5 text-[13px] leading-relaxed text-ink-dim">
                  <div className="font-medium text-ink mb-1">Use a separate {numbers ? 'number' : 'account'}, not your personal one</div>
                  Your company reads and answers the messages that reach this {name} {numbers ? 'number' : 'account'}.
                  {numbers ? ' Use a spare SIM or a second number with its own ' + name + ' account' : ' Make one just for your company'}, so
                  your own chats stay yours. Next you'll add your personal {numbers ? 'number' : 'account'}, as the one that reaches your
                  agents as you.
                </div>
              )}
              {notice && <Notice text={notice} ask={!inst?.enabled} agreed={agreed} setAgreed={setAgreed} />}
            </>)}

            {step === 'settings' && inst && (<>
              <p className="text-[13px] leading-relaxed text-ink-dim">
                What {name} needs before it turns on. Each field says what it is for.
              </p>
              <SettingsForm inst={inst} busy={busy} act={act} submit="Save and continue" onSaved={next} />
            </>)}

            {step === 'link' && inst && <LinkStep inst={inst} name={name} busy={busy} act={act}
              agreed={agreed || !notice} onBack={() => move('intro')} />}

            {step === 'you' && inst && <YouStep id={id} name={name} numbers={numbers} onDone={next} />}

            {step === 'others' && <OthersStep id={id} name={name} />}

            {said && <p role="status" className="text-[12.5px] text-ink-dim">{said}</p>}
          </motion.div>
        </AnimatePresence>
      </div>
      <footer className="mt-5 flex items-center gap-2 px-1">
        {at > 0 && <button onClick={() => move(steps[at - 1])} className="text-[13px] text-ink-mute hover:text-ink">← Back</button>}
        <span className="flex-1" />
        {step === 'intro' && (
          <button onClick={start} disabled={busy !== null || (!!notice && !agreed && !inst?.enabled)}
            className="ax-action rounded-xl px-4 py-2 text-[13px] font-medium disabled:opacity-40">
            {busy === id + 'install' ? 'Installing…' : 'Continue'}</button>
        )}
        {step === 'settings' && inst && inst.missing.length === 0 && (
          <button onClick={next} className="text-[13px] text-ink-mute hover:text-ink">Skip</button>
        )}
        {step === 'link' && (
          <button onClick={next} disabled={!ready} title={ready ? '' : 'Waiting for it to connect'}
            className="ax-action rounded-xl px-4 py-2 text-[13px] font-medium disabled:opacity-40">{ready ? 'Continue' : 'Waiting to connect…'}</button>
        )}
        {step === 'you' && <button onClick={next} className="text-[13px] text-ink-mute hover:text-ink">Skip for now</button>}
        {step === 'others' && <button onClick={finish} className="ax-action rounded-xl px-4 py-2 text-[13px] font-medium">Done</button>}
        {!channel && step === 'link' && ready && <button onClick={finish} className="text-[13px] text-ink-mute hover:text-ink">Finish</button>}
      </footer>
    </div>
  )
}

/* Step 3: on, then its platform's pairing, until it connects. */
function LinkStep({ inst, name, busy, act, agreed, onBack }: {
  inst: Installed; name: string; busy: string | null; act: Act; agreed: boolean; onBack: () => void
}) {
  const s = inst.state?.state
  if (!inst.enabled) return (
    <div className="flex flex-col items-start gap-3">
      <p className="text-[13px] leading-relaxed text-ink-dim">
        {inst.missing.length ? `It still needs ${inst.missing.join(', ')}.` : `Turn ${name} on. It starts, then shows you how to link your account.`}
      </p>
      {!agreed && <p className="text-[12.5px] text-warn">Accept the notice in step 1 first. <button onClick={onBack} className="underline">Go back</button></p>}
      <button disabled={busy !== null || inst.missing.length > 0 || !agreed}
        onClick={() => act(inst.id, 'enable', () => apiSend('POST', `/plugins/${inst.id}/enable`, { on: true, accepted: agreed }))}
        className="ax-action rounded-xl px-4 py-2 text-[13px] font-medium disabled:opacity-40">
        {busy === inst.id + 'enable' ? 'Turning on…' : `Turn on ${name}`}</button>
    </div>
  )
  if (s === 'ready') return (
    <div className="flex flex-col items-center gap-2 py-6 text-center">
      <motion.div initial={{ scale: 0.6, opacity: 0 }} animate={{ scale: 1, opacity: 1 }} transition={{ type: 'spring', stiffness: 380, damping: 22 }}
        className="grid h-12 w-12 place-items-center rounded-full bg-good/15 text-good text-[22px]" aria-hidden>✓</motion.div>
      <div className="text-[15px] font-medium text-ink">{name} is connected</div>
      <p className="text-[12.5px] text-ink-mute">{inst.state?.detail || 'Messages on it can now reach your agents.'}</p>
    </div>
  )
  return (
    <div className="flex flex-col gap-3">
      {s === 'pairing' && <p className="text-[12.5px] text-ink-mute">Use the phone or account that has your company's {name}, not your personal one.</p>}
      {inst.state && <Pairing s={inst.state} />}
      {(s === 'stopped' || s === 'starting' || s === 'unknown' || !s) && (
        <div className="flex items-center gap-2 py-6 justify-center text-[13px] text-ink-mute">
          <span className="ta-dot" aria-hidden /> Starting {name}…
        </div>
      )}
      {s === 'error' && <p className="text-[12px] text-ink-mute">It often clears in a few seconds while it reconnects. If it stays, turn it off and on from its page.</p>}
    </div>
  )
}

/* Step 4: your own account on this channel. It proves it is yours by a YES from it (/api/me/channels: seed asks it, the
   reply links it); then it is routed to seed (what you write there reaches seed as you) and may be where the team rings. */
function YouStep({ id, name, numbers, onDone }: { id: string; name: string; numbers: boolean; onDone: () => void }) {
  const [mine, setMine] = useState<Mine | null>(null)
  const [account, setAccount] = useState('')
  const [sent, setSent] = useState<string | null>(null)     // the account asked, waiting for its YES
  const [code, setCode] = useState('')
  const [ring, setRing] = useState(true)
  const [busy, setBusy] = useState(false)
  const [said, setSaid] = useState<string | null>(null)
  const [routed, setRouted] = useState(false)
  const read = useCallback(() => api<Mine>('/me/channels').then(setMine).catch(() => setSaid("Couldn't read your accounts.")), [])
  useEffect(() => { read() }, [read])
  const ch = mine?.channels.find((c) => c.channel === id)
  const proof = ch?.proof ?? 'reply'
  const mineHere = mine?.linked.filter((l) => l.channel === id) ?? []
  const done = sent ? mineHere.find((l) => digits(l.account) === digits(sent) || l.account === sent) : mineHere[0]
  // waiting for the YES: look again every few seconds
  useEffect(() => {
    if (!sent || done) return
    const t = setInterval(read, 3000)
    return () => clearInterval(t)
  }, [sent, done, read])
  // linked: route it to seed (as the owner's own chat) and, if asked, ring here. Once.
  const routing = useRef(false)
  useEffect(() => {
    if (!done || routed || routing.current) return
    routing.current = true
    ;(async () => {
      try {
        await loadRoutes(true)
        const chat = done.account.includes('@') ? done.account : (mine?.asked.find((a) => a.channel === id && digits(a.account) === digits(done.account))?.account ?? done.account)
        await routeChat({ channel: id, chat, label: numbers ? `+${digits(chat)}` : chat, kind: 'person', agent: null, enabled: true, show: 'steps' },
          'seed', { brief: 'This is me, the owner. Treat what I write here as coming from me.', show: 'steps', open: true })
        if (ring) await apiSend('PUT', '/plugins/home', { id })
        setRouted(true)
      } catch (e) { setSaid(errText(e, "It's linked, but routing it to seed didn't work. Add it on the plugin page.")); routing.current = false }
    })()
  }, [done, routed, ring, id, numbers, mine])

  async function ask() {
    if (!account.trim() || busy) return
    setBusy(true); setSaid(null)
    try {
      const r = await apiPost<Mine & { ok: boolean; said: string }>('/me/channels', { channel: id, account: account.trim() })
      setMine(r)
      if (r.ok) setSent(r.asked.find((a) => a.channel === id && digits(a.account) === digits(account))?.account ?? account.trim())
      else setSaid(r.said)
    } catch (e) { setSaid(errText(e, "Couldn't send it.")) }
    setBusy(false)
  }
  async function confirm() {
    if (!sent || !code.trim()) return
    setBusy(true); setSaid(null)
    try {
      const r = await apiPost<Mine & { ok: boolean; said: string }>('/me/channels/confirm', { channel: id, account: sent, code: code.trim() })
      setMine(r); if (!r.ok) setSaid(r.said)
    } catch (e) { setSaid(errText(e, "Couldn't check the code.")) }
    setBusy(false)
  }

  if (!mine) return <p className="text-[13px] text-ink-mute">{said ?? 'Reading…'}</p>
  if (!ch) return <p className="text-[13px] text-ink-dim">{name} can't link a personal account. Skip this step.</p>
  if (done) return (
    <div className="flex flex-col items-center gap-2 py-4 text-center">
      <div className="grid h-12 w-12 place-items-center rounded-full bg-good/15 text-good text-[22px]" aria-hidden>✓</div>
      <div className="text-[15px] font-medium text-ink">{numbers ? `+${digits(done.account)}` : done.account} is yours</div>
      <p className="text-[12.5px] leading-relaxed text-ink-mute max-w-sm">
        {routed ? <>What you write from it reaches {displayName('seed')} as you{ring ? `, and the team rings you there when it needs you` : ''}.</> : 'Routing it to seed…'}
      </p>
      {routed && <button onClick={onDone} className="ax-action mt-2 rounded-xl px-4 py-2 text-[13px] font-medium">Continue</button>}
      {said && <p role="status" className="text-[12.5px] text-ink-dim">{said}</p>}
    </div>
  )
  return (
    <div className="flex flex-col gap-3">
      <p className="text-[13px] leading-relaxed text-ink-dim">
        {numbers ? `Your own ${name} number: the one you'll message your company from.` : `Your own ${name} account: the one you'll message your company from.`}{' '}
        {proof === 'reply' ? `Your company's ${name} will message it once, and your "YES" reply proves it's yours.` : 'A code is sent to it; type it back here.'}
      </p>
      {!sent ? (
        <form onSubmit={(e) => { e.preventDefault(); ask() }} className="flex gap-2">
          <input value={account} onChange={(e) => setAccount(e.currentTarget.value)} autoFocus inputMode={numbers ? 'tel' : 'text'}
            placeholder={numbers ? '+92 300 1234567' : 'your account'} aria-label={`Your ${name} ${numbers ? 'number' : 'account'}`}
            className="flex-1 min-w-0 rounded-lg bg-deck-3/70 border border-line px-3 py-2 text-[14px] text-ink placeholder:text-ink-mute outline-none focus:border-cyan/60" />
          <button disabled={busy || !account.trim()} className="ax-action rounded-xl px-4 text-[13px] font-medium disabled:opacity-40">
            {busy ? 'Sending…' : proof === 'reply' ? 'Send me the message' : 'Send me a code'}</button>
        </form>
      ) : proof === 'reply' ? (
        <div className="flex items-center gap-3 rounded-xl border border-line bg-deck-3/40 p-3.5 text-[13px] text-ink-dim">
          <span className="ta-dot" aria-hidden />
          <span className="flex-1">Sent to {numbers ? `+${digits(sent)}` : sent}. Open {name} on your phone and reply <b className="text-ink">YES</b>. This waits for it.</span>
          <button onClick={() => { setSent(null); setSaid(null) }} className="text-[12px] text-ink-mute hover:text-ink">Change</button>
        </div>
      ) : (
        <form onSubmit={(e) => { e.preventDefault(); confirm() }} className="flex gap-2">
          <input value={code} onChange={(e) => setCode(e.currentTarget.value)} inputMode="numeric" autoComplete="one-time-code" maxLength={6}
            placeholder="code" aria-label="The code you were sent"
            className="w-28 rounded-lg bg-deck-3/70 border border-line px-3 py-2 text-[14px] text-ink placeholder:text-ink-mute outline-none focus:border-cyan/60" />
          <button disabled={busy || !code.trim()} className="ax-action rounded-xl px-4 text-[13px] font-medium disabled:opacity-40">Confirm</button>
        </form>
      )}
      <label className="flex items-center gap-2 text-[12.5px] text-ink-dim">
        <input type="checkbox" checked={ring} onChange={(e) => setRing(e.currentTarget.checked)} />
        Ring me on {name} when the team needs a decision from me
      </label>
      {said && <p role="status" className="text-[12.5px] text-warn">{said}</p>}
    </div>
  )
}

/* Step 5: everyone else. Let every new one-to-one chat in, and say who they are (the default brief), or leave it to
   adding people one by one on the plugin page. */
function OthersStep({ id, name }: { id: string; name: string }) {
  const { data } = useRoutes(true)
  const { agents } = useStore()
  const names = useMemo(() => agents.map((a) => a.agent).sort(), [agents])
  const table = data?.find((c) => c.channel === id)
  const row = table?.routes.find((r) => String(r.chat) === ANY)
  return (
    <div className="flex flex-col gap-2">
      <p className="text-[13px] leading-relaxed text-ink-dim">
        Who else should reach your company on {name}? You can let anyone who messages the number in, or add people one by
        one later on the plugin page, each with what the agent should know about them.
      </p>
      {table ? <AllowAll channel={id} agents={names} row={row ? refOf(row, id) : null} />
        : <p className="text-[12.5px] text-ink-mute">Reading its chats…</p>}
    </div>
  )
}

/* THE CHANNEL PROMPT (owner 12-08: "when new user came in, occasionally show him to login with whatsapp, show him the
   market place modal when he opens first time"): for the company's owner with no channel connected, the site's channel
   plugins, each a click from its guided setup. First visit (once the team-arriving modal is gone), then again at most
   twice, two days apart; never once a channel is connected, or after "Don't ask again". */
const PROMPT_EVERY = 2 * 24 * 3600 * 1000
const PROMPT_TIMES = 3
const ls = {
  get: (k: string) => { try { return JSON.parse(localStorage.getItem(k) ?? 'null') } catch { return null } },
  set: (k: string, v: unknown) => { try { localStorage.setItem(k, JSON.stringify(v)) } catch { /* private mode */ } },
}

export function ChannelPrompt() {
  const key = `astryx.chanprompt.${chosenOrg() ?? 'local'}`
  const [list, setList] = useState<CatalogEntry[] | null>(null)
  const [open, setOpen] = useState(false)
  const busy = useOnboarding()
  useEffect(() => {
    const seen = ls.get(key) as { n: number; last: number; never?: boolean } | null
    if (seen?.never || (seen && (seen.n >= PROMPT_TIMES || Date.now() - seen.last < PROMPT_EVERY))) return
    let stop = false
    const t0 = setTimeout(async function look() {
      if (stop) return
      if (document.querySelector('.ta-veil') || busy) { setTimeout(look, 2500); return }   // after the team arrives
      try {
        const [m, c] = await Promise.all([apiSend<{ plugins: Installed[] }>('GET', '/plugins'), apiSend<{ plugins: CatalogEntry[] }>('GET', '/plugins/catalog')])
        if (m.plugins.some((p) => p.manifest.kind === 'channel' && p.enabled && p.state?.state === 'ready')) return
        const chans = c.plugins.filter((p) => p.kind === 'channel' && !p.blocked).sort((a, b) => Number(b.recommended) - Number(a.recommended))
        if (!chans.length || stop) return
        setList(chans); setOpen(true)
        ls.set(key, { n: (seen?.n ?? 0) + 1, last: Date.now() })
      } catch { /* not the owner, or no plugins here: stay quiet */ }
    }, 2500)
    return () => { stop = true; clearTimeout(t0) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
  if (!list) return null
  return (
    <Modal opened={open} onClose={() => setOpen(false)} centered radius="lg" size={480} withCloseButton={false}
      overlayProps={{ backgroundOpacity: 0.4, blur: 2 }} transitionProps={{ transition: 'pop', duration: 180 }}>
      <div className="flex flex-col gap-4 p-1">
        <div>
          <div className="text-[18px] font-semibold text-ink leading-tight">Talk to your company from your phone</div>
          <p className="mt-1.5 text-[13px] leading-relaxed text-ink-dim">
            Connect a messaging app and your agents answer you there, and ring you when they need a decision. It takes
            about two minutes, step by step.
          </p>
        </div>
        <ul className="flex flex-col gap-2">
          {list.slice(0, 4).map((p) => (
            <li key={p.id}>
              <button onClick={() => { setOpen(false); openOnboarding(p.id) }}
                className="w-full flex items-center gap-3 rounded-xl border border-line px-3 py-2.5 text-left hover:border-line-2 hover:bg-deck-3/50 transition-colors">
                <Monogram name={p.name} id={p.id} />
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-2 text-[14px] font-medium text-ink">{p.name}
                    {p.recommended && <span className="rounded-full border border-line px-1.5 text-[10.5px] font-normal text-ink-dim">Recommended</span>}</span>
                  <span className="block truncate text-[12px] text-ink-mute">{p.description}</span>
                </span>
                <span className="text-[12.5px] text-cyan-soft shrink-0">{p.installed ? 'Finish setup' : 'Set up'} →</span>
              </button>
            </li>
          ))}
        </ul>
        <div className="flex items-center gap-3 text-[12.5px]">
          <button onClick={() => { ls.set(key, { n: PROMPT_TIMES, last: Date.now(), never: true }); setOpen(false) }} className="text-ink-mute hover:text-ink">Don't ask again</button>
          <span className="flex-1" />
          <a href="#/plugins" onClick={() => setOpen(false)} className="text-ink-mute hover:text-ink">All plugins</a>
          <button onClick={() => setOpen(false)} className="rounded-lg border border-line bg-deck-3 px-3 py-1.5 text-ink hover:border-line-2">Not now</button>
        </div>
      </div>
    </Modal>
  )
}
