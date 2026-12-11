import { Fragment, useCallback, useEffect, useState } from 'react'
import { Modal } from '@mantine/core'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { api, apiSend, displayName } from '../api'
import type { ContactMatch } from '../types'
import { BRAND } from '../ui/brands'
import { ChannelMark } from '../ui/glyphs'
import { ANY, arm, DRAG_MIME, dismissToast, homeChat, kindOf, patchChat, refOf, routeChat, unrouteChat, useRoutes, type ChatRef, type Show } from '../ui/routes'
import AgentFace from './AgentFace'
import MyChannels from './MyChannels'
import ChannelConnect, { useChannels, type ChannelState } from './ChannelConnect'

/* THE CHANNEL RAIL (owner 11-15: "the floor is the place for channels: on the side, vertical, scrolling, infinite
   channels; manage channels, wiring and rules from obs"; homes/seed/identity-channels/DESIGN.md "The channel rail").
   The Floor's right edge: every channel the org has (each one connected or with routes, then the built-ins: web chat,
   canvas, the terminal), each with its state, its conversations and their rules. Per conversation: who it reaches
   (drag it onto an agent, or tap it and then the agent), whether it's on, and what it SHOWS of the work (Steps: live
   steps then the reply; Replies: the reply only). Every change is the one routes write (PUT /api/wire/routes, If-Match,
   validated, its diff in the toast, undo). Owner-only, as that write is. It replaces the floor's bottom dock and the
   Wire tab's Wiring. Under each channel, the AGENTS' connections (connect(), the `route` table): who is talking with
   whom, until when and why; the owner ends any. At the foot, "Your channels": the owner's own linked accounts. */

interface Conn { id: number; channel: string; chat: string; agent: string; purpose: 'open' | 'link'; person: string | null; note: string | null; expires_at: string }

function useConnections() {
  const [rows, setRows] = useState<Conn[]>([])
  const load = useCallback(() => { api<Conn[]>('/wire/connections').then(setRows).catch(() => {}) }, [])
  useEffect(() => { load(); const t = setInterval(load, 30_000); return () => clearInterval(t) }, [load])
  return { rows, load }
}

const SHOWS: { v: Show; label: string; hint: string }[] = [
  { v: 'steps', label: 'Steps', hint: 'live steps while it works, then the reply' },
  { v: 'replies', label: 'Replies', hint: 'the reply only' },
]

export default function ChannelRail() {
  const { data, armed } = useRoutes(true)
  const ch = useChannels(true)
  // always starts folded (owner 11-15: "the default view in the floor should have the channels sidebar hidden"; a
  // remembered "open" brought it back the next visit, which he read as the fix undone)
  const [shut, setShutRaw] = useState(true)
  const setShut = (f: (x: boolean) => boolean) => setShutRaw(f)
  const reduce = useReducedMotion()
  const [open, setOpen] = useState<string | null>(null)
  const rows: ChannelState[] = ch.rows ?? []
  const conns = useConnections()
  const [mine, setMine] = useState(false)
  return (
    // it arrives and folds the way the rest of astryx's panels do (owner 11-15: "make the sidebar open with some
    // transition"): it slides in from its edge once, its width eases between folded and open, a channel's chats unfold
    // in place. Still under reduced motion
    <motion.aside aria-label="Channels" data-dock onPointerDown={(e) => e.stopPropagation()} onWheel={(e) => e.stopPropagation()}
      initial={reduce ? false : { opacity: 0, x: 24 }} animate={{ opacity: 1, x: 0 }}
      transition={reduce ? { duration: 0 } : { type: 'spring', damping: 26, stiffness: 260 }}
      className={`absolute z-40 cursor-default flex flex-col overflow-hidden border border-line shadow-xl
        transition-[width,max-height] duration-300 ease-[cubic-bezier(.2,.8,.2,1)] motion-reduce:transition-none
        max-sm:left-2 max-sm:right-2 max-sm:bottom-2 max-sm:rounded-2xl ${shut ? 'max-sm:max-h-12' : 'max-sm:max-h-[62dvh]'}
        sm:right-3 sm:top-3 sm:bottom-3 sm:rounded-2xl ${shut ? 'sm:w-14' : 'sm:w-[320px]'}`}
      style={{ background: 'color-mix(in srgb, var(--t-panel) 94%, transparent)', backdropFilter: 'blur(16px)' }}>
      <div className="flex items-center gap-2 px-3 h-12 shrink-0 border-b border-line">
        {/* a phone folds it to a bar along the bottom: the bar names itself (a lone "‹" there read as broken) */}
        <button type="button" onClick={() => setShut((x) => !x)} tabIndex={-1} aria-hidden
          className={`text-[13px] font-semibold text-ink flex-1 text-left ${shut ? 'sm:hidden' : ''}`}>Channels</button>
        <button onClick={() => setShut((x) => !x)} aria-expanded={!shut} title={shut ? 'Show the channels' : 'Fold the channels away'}
          className="w-7 h-7 grid place-items-center rounded-lg text-ink-mute hover:text-ink hover:bg-deck-3/60" aria-label={shut ? 'show channels' : 'fold channels'}>
          <span className="sm:hidden">{shut ? '▴' : '▾'}</span>
          <span className="max-sm:hidden">{shut ? '‹' : '›'}</span>
        </button>
      </div>
      <div className="flex-1 min-h-0 overflow-y-auto p-2 flex flex-col gap-1.5" style={{ overscrollBehavior: 'contain' }}>
        {ch.rows === null && !shut && <div className="text-[12px] text-ink-mute px-2 py-3">Reading the channels…</div>}
        {ch.rows !== null && !shut && (
          <a href="#/plugins" className="mx-1 mb-1 flex items-center gap-2 rounded-xl border border-dashed border-line px-2.5 py-2 text-[12.5px] text-ink-dim hover:text-ink hover:bg-deck-3/40">
            <span aria-hidden className="w-[26px] h-[26px] grid place-items-center rounded-full bg-deck-3 text-ink">+</span>
            Add a channel
          </a>
        )}
        {rows.map((s) => {
          const table = data?.find((c) => c.channel === s.channel)
          // every route is a row with a chat (a frontend's is its frontend id): one schema, every channel edited alike
          const chats = (table?.routes ?? []).filter((r) => String(r.chat) !== ANY).map((r) => refOf(r, s.channel))
          const on = chats.filter((c) => c.enabled).length
          const title = BRAND[s.channel]?.title ?? s.title ?? s.channel
          // a warning (and the connect steps) only where the state is KNOWN to need a step: another bridge whose health
          // the server can't read ("unknown": no declared port) is not accused of being down; a plugin's unknown still warns
          const needs = !s.fixed && s.state !== 'connected' && !(s.state === 'unknown' && !s.connect)
          if (shut) return (
            <button key={s.channel} onClick={() => { setShut(() => false); setOpen(s.channel) }} title={title} className="relative self-center my-0.5">
              <ChannelMark channel={s.channel} size={26} ring="transparent" />
              {needs && <span className="absolute -right-0.5 -top-0.5 w-2 h-2 rounded-full bg-warn" aria-hidden />}
            </button>
          )
          const isOpen = open === s.channel
          // the built-ins (web chat, canvas, the terminal) are always on and have nothing to set: one quiet heading
          // says so, once, where they begin
          const firstFixed = s.fixed && !rows[rows.indexOf(s) - 1]?.fixed
          return (
            <Fragment key={s.channel}>
            {firstFixed && <div className="px-2 pt-3 pb-0.5 text-[11.5px] text-ink-mute">Always on</div>}
            <section className={`rounded-xl border ${isOpen ? 'border-line bg-deck-3/30' : 'border-transparent'}`}>
              <button onClick={() => { setOpen(isOpen ? null : s.channel); arm(null); dismissToast() }} aria-expanded={isOpen}
                className="w-full flex items-center gap-2.5 px-2 py-2 rounded-xl hover:bg-deck-3/50 text-left">
                <span className="relative">
                  <ChannelMark channel={s.channel} size={26} ring="transparent" />
                  {needs && <span className="absolute -right-0.5 -top-0.5 w-2 h-2 rounded-full bg-warn ring-2 ring-[var(--t-panel)]" title="Needs a step to connect" />}
                </span>
                <span className="flex-1 min-w-0">
                  <span className="block text-[13.5px] font-medium text-ink truncate">{title}</span>
                  <span className="block text-[11.5px] text-ink-mute truncate">
                    {s.fixed ? s.shows : !table ? 'not connected yet'
                      : `${on} chat${on === 1 ? '' : 's'} on${chats.length > on ? `, ${chats.length - on} paused` : ''}`}
                  </span>
                </span>
                {!s.fixed && <span className={`text-ink-mute transition-transform ${isOpen ? 'rotate-90' : ''}`} aria-hidden>›</span>}
              </button>
              <AnimatePresence initial={false}>
              {isOpen && !s.fixed && (
                <motion.div key="chats" className="px-2 pb-2 overflow-hidden"
                  initial={reduce ? false : { height: 0, opacity: 0 }} animate={{ height: 'auto', opacity: 1 }} exit={reduce ? undefined : { height: 0, opacity: 0 }}
                  transition={{ duration: reduce ? 0 : 0.22, ease: [0.2, 0.8, 0.2, 1] }}>
                  {needs && <ChannelConnect s={s} loaded onChanged={ch.reload} />}
                  {!!table?.problems.length && (
                    // the one validator's verdict on the routes as they stand: never shown as healthy
                    <ul className="mb-2 rounded-xl border border-warn/40 bg-warn/10 px-2.5 py-2 text-[12px] text-ink flex flex-col gap-1" role="alert" aria-label={`${title} routing problems`}>
                      {table.problems.map((p, i) => <li key={i}>{p}</li>)}
                    </ul>
                  )}
                  {table && (
                    <>
                      <ul className="flex flex-col gap-1">
                        {chats.map((c) => <ChatRow key={c.chat} c={c} />)}
                        {chats.length === 0 && <li className="text-[12px] text-ink-mute px-1 py-2">No chats routed yet. Find one below.</li>}
                      </ul>
                      <ContactFind channel={s.channel} numbers={!!s.numbers} known={new Map(chats.map((c) => [c.chat, c.agent]))} />
                    </>
                  )}
                </motion.div>
              )}
              </AnimatePresence>
              {isOpen && s.fixed && <p className="px-3 pb-2.5 text-[12px] text-ink-mute">{s.shows}</p>}
              {isOpen && conns.rows.some((c) => c.channel === s.channel) && (
                <ul className="px-2 pb-2 flex flex-col gap-1" aria-label={`${title} connections`}>
                  {conns.rows.filter((c) => c.channel === s.channel).map((c) => (
                    <li key={c.id} className="flex items-center gap-2 rounded-xl px-2 py-1.5 text-[12.5px]" title={c.note ?? undefined}>
                      <AgentFace name={c.agent} size={18} />
                      <span className="flex-1 min-w-0 truncate text-ink">
                        {c.purpose === 'link' ? `asking ${c.chat.split('@')[0]} to link to ${displayName(c.person ?? '')}` : `↔ ${displayName(c.person ?? c.chat)}`}
                        <span className="text-ink-mute"> · until {new Date(c.expires_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}{c.note ? ` · ${c.note}` : ''}</span>
                      </span>
                      <button onClick={() => void apiSend('DELETE', `/wire/connections/${c.id}`).then(conns.load)}
                        className="text-[11.5px] text-ink-mute hover:text-ink underline underline-offset-2" aria-label={`end ${c.agent}'s connection`}>End</button>
                    </li>
                  ))}
                </ul>
              )}
            </section>
            </Fragment>
          )
        })}
      </div>
      {!shut && (
        <button onClick={() => setMine(true)} className="shrink-0 mx-2 mb-2 rounded-xl px-3 py-2 text-left text-[12.5px] text-ink-dim hover:text-ink border border-line">
          Your channels: link your own accounts
        </button>
      )}
      <Modal opened={mine} onClose={() => setMine(false)} title="Your channels" centered radius="lg">{mine && <MyChannels />}</Modal>
      {armed && !shut && (
        <div className="shrink-0 m-2 rounded-xl px-3 py-2 text-[12px] text-ink border border-cyan/40 bg-deck-2 flex items-center gap-2" role="status">
          <span className="flex-1">Tap an agent on the floor to route <b className="font-medium">{armed.label}</b> there</span>
          <button onClick={() => arm(null)} className="text-ink-mute hover:text-ink underline underline-offset-2">Cancel</button>
        </div>
      )}
    </motion.aside>
  )
}

/* one conversation: who it reaches, on or paused, what it shows; a change is one PUT, its words in the toast */
/* `agents`: off the floor (a plugin's own page), the agent is picked from a list instead of tapped on the floor */
function ChatRow({ c, agents }: { c: ChatRef; agents?: string[] }) {
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const act = async (f: () => Promise<void>) => { setBusy(true); setErr(null); try { await f() } catch (e) { setErr((e as Error).message) } setBusy(false) }
  const routed = !!c.agent
  const [more, setMore] = useState(false)
  const [note, setNote] = useState(c.note ?? '')
  const [brief, setBrief] = useState(c.brief ?? '')
  const [pick, setPick] = useState('')
  // a person the owner lets in is introduced first: the agent reads this on every message from them
  const needBrief = c.kind !== 'group'
  return (
    <li draggable onDragStart={(e) => { e.dataTransfer.setData(DRAG_MIME, JSON.stringify(c)); e.dataTransfer.effectAllowed = 'move' }}
      className={`group rounded-xl px-2 py-1.5 border border-transparent hover:border-line hover:bg-deck-3/50 ${c.enabled ? '' : 'opacity-60'}`}>
      <div className="flex items-center gap-2">
        <button onClick={() => { if (!agents) arm(c) }} className={`flex-1 min-w-0 flex items-center gap-2 text-left ${agents ? 'cursor-default' : 'cursor-grab active:cursor-grabbing'}`}
          title={agents ? (routed ? `Goes to ${displayName(c.agent!)}` : 'Pick the agent it reaches') : routed ? `Goes to ${displayName(c.agent!)}. Tap, then tap another agent on the floor to move it` : 'Tap, then tap an agent on the floor'}>
          <span className="w-6 h-6 grid place-items-center rounded-full bg-deck-3 text-[11px] text-ink-dim shrink-0" aria-hidden>
            {c.kind === 'group' ? <GroupIcon /> : <PersonIcon />}
          </span>
          <span className="min-w-0 flex-1">
            <span className="block text-[13px] text-ink truncate">{c.label}</span>
            <span className="block text-[11px] text-ink-mute truncate">
              {routed ? `to ${displayName(c.agent!)}, ${c.show === 'steps' ? 'with steps' : 'replies only'}${c.home ? ', home' : ''}` : agents ? 'not allowed yet: pick the agent it reaches' : 'not routed: tap, then tap an agent'}
            </span>
          </span>
          {routed && !agents && <AgentFace name={c.agent!} size={22} />}
        </button>
        {agents && (
          <select aria-label={`The agent ${c.label} reaches`} value={routed ? c.agent! : pick} disabled={busy}
            onChange={(e) => { const to = e.currentTarget.value; if (!routed) setPick(to); else if (to && to !== c.agent) void act(() => routeChat(c, to)) }}
            className="shrink-0 max-w-[10rem] rounded-lg bg-deck-3/70 border border-line px-1.5 py-1 text-[12px] text-ink">
            {!routed && <option value="">Allow for…</option>}
            {agents.map((a) => <option key={a} value={a}>{displayName(a)}</option>)}
          </select>
        )}
        {routed && (
          <button role="switch" aria-checked={c.enabled} disabled={busy} title={c.enabled ? 'On: messages reach the agent. Click to pause' : 'Paused. Click to turn on'}
            onClick={() => act(() => patchChat(c, { enabled: !c.enabled }, `${c.label} ${c.enabled ? 'is paused' : 'is on again'}`))}
            className="ws-switch shrink-0" data-on={c.enabled || undefined} aria-label={`${c.label} on`}><span /></button>
        )}
        {routed && (
          <button onClick={() => setMore((m) => !m)} aria-expanded={more} aria-label={`${more ? 'Hide' : 'Show'} the settings of ${c.label}`} title={more ? 'Hide its settings' : 'What it shows, and its settings'}
            className="w-6 h-6 grid place-items-center rounded-full text-ink-mute hover:text-ink hover:bg-deck-3/70 shrink-0">
            <span className={`transition-transform ${more ? 'rotate-90' : ''}`} aria-hidden>›</span>
          </button>
        )}
      </div>
      {agents && !routed && pick && (
        <form className="mt-2 ml-8 mb-1 flex flex-col gap-1.5" onSubmit={(e) => {
          e.preventDefault()
          if (needBrief && !brief.trim()) return
          void act(() => routeChat(c, pick, { brief: brief.trim() || undefined, show: 'replies', open: c.kind !== 'group' }))
        }}>
          <label className="text-[11.5px] text-ink-dim" htmlFor={`brief-${c.chat}`}>
            Who is this, and how should {displayName(pick)} treat them?{needBrief ? '' : ' (optional)'}
          </label>
          <textarea id={`brief-${c.chat}`} value={brief} onChange={(e) => setBrief(e.currentTarget.value)} maxLength={800} rows={3}
            placeholder="e.g. Hanzla, my brother. Answer his questions about the company; no money matters; he can't give the team orders."
            className="rounded-lg bg-deck-3/70 border border-line px-2 py-1.5 text-[12.5px] text-ink placeholder:text-ink-mute outline-none focus:border-cyan/60" />
          <div className="flex items-center gap-2">
            <button disabled={busy || (needBrief && !brief.trim())} className="rounded-lg px-3 py-1 text-[12px] text-ink bg-deck-3 border border-line hover:border-line-2 disabled:opacity-40">
              {busy ? 'Allowing…' : `Allow for ${displayName(pick)}`}</button>
            <span className="text-[11px] text-ink-mute">{displayName(pick)} reads this with every message from them; they never see it.</span>
          </div>
        </form>
      )}
      {routed && more && (
        // what a chat shows, then what stays rare: the agent's home chat, who may write, the note, and letting it go.
        // Trusted senders are not edited here: they carry the owner's powers and go away with the identity work
        <div className="mt-2 ml-8 mb-1 flex flex-col gap-2 text-[11.5px] text-ink-dim">
          <div className="flex items-center gap-2" role="radiogroup" aria-label={`What ${c.label} shows`}>
            <span className="text-ink-mute">Shows</span>
            <span className="ws-seg">
              {SHOWS.map((o) => (
                <button key={o.v} role="radio" aria-checked={c.show === o.v} disabled={busy || c.show === o.v || (o.v === 'steps' && !!c.tier)}
                  title={o.v === 'steps' && c.tier ? `A ${c.tier} chat shows replies only: steps would bypass its door` : o.hint}
                  onClick={() => act(() => patchChat(c, { show: o.v, live_steps: undefined }, `${c.label} now shows ${o.hint}`))}>{o.label}</button>
              ))}
            </span>
          </div>
          <label className="flex items-center gap-2">
            <button role="switch" aria-checked={!!c.home} disabled={busy || !!c.home} onClick={() => act(() => homeChat(c))}
              className="ws-switch shrink-0" data-on={c.home || undefined} aria-label={`${c.label} is the home chat`}><span /></button>
            <span>Home chat: {displayName(c.agent!)}'s own messages to you arrive here</span>
          </label>
          <label className="flex items-center gap-2">
            <button role="switch" aria-checked={!!c.open} disabled={busy}
              onClick={() => act(() => patchChat(c, { open: !c.open }, `${c.label}: ${c.open ? 'only the owner reaches the agent' : 'anyone in the chat reaches the agent'}`))}
              className="ws-switch shrink-0" data-on={c.open || undefined} aria-label={`anyone in ${c.label} may write`}><span /></button>
            <span>Anyone in the chat can write to the agent</span>
          </label>
          <form onSubmit={(e) => { e.preventDefault(); if (brief.trim() !== (c.brief ?? '')) void act(() => patchChat(c, { brief: brief.trim() || undefined }, `${c.label}: what ${displayName(c.agent!)} knows about them is saved`)) }}
            className="flex flex-col gap-1">
            <span className="text-ink-mute">Who this is, and how {displayName(c.agent!)} should treat them (it reads this with every message; they never see it)</span>
            <textarea value={brief} onChange={(e) => setBrief(e.currentTarget.value)} maxLength={800} rows={3} aria-label={`brief for ${c.label}`}
              placeholder={c.kind === 'group' ? 'What this group is, who is in it, what the agent should do here' : 'Who they are, what they may ask, what to keep from them'}
              className="rounded-lg bg-deck-3/70 border border-line px-2 py-1 text-[12px] text-ink placeholder:text-ink-mute outline-none focus:border-cyan/60" />
            <button disabled={busy || brief.trim() === (c.brief ?? '')} className="self-start rounded-lg px-2 py-0.5 text-[11.5px] text-ink bg-deck-3 border border-line disabled:opacity-40">Save</button>
          </form>
          <form onSubmit={(e) => { e.preventDefault(); if (note !== (c.note ?? '')) void act(() => patchChat(c, { note }, `${c.label}: note saved`)) }} className="flex gap-1.5">
            <input value={note} onChange={(e) => setNote(e.currentTarget.value)} placeholder="Note: what this chat is" aria-label={`note for ${c.label}`}
              className="flex-1 min-w-0 rounded-lg bg-deck-3/70 border border-line px-2 py-1 text-[12px] text-ink placeholder:text-ink-mute outline-none focus:border-cyan/60" />
            <button disabled={busy || note === (c.note ?? '')} className="rounded-lg px-2 text-[11.5px] text-ink bg-deck-3 border border-line disabled:opacity-40">Save</button>
          </form>
          <button disabled={busy} onClick={() => act(() => unrouteChat(c))} className="self-start text-ink-mute hover:text-bad underline underline-offset-2">
            Stop routing this chat
          </button>
        </div>
      )}
      {err && <div className="text-[11.5px] text-bad mt-1 pl-8" role="alert">{err}</div>}
    </li>
  )
}

function ContactFind({ channel, numbers, known, agents }: { channel: string; numbers: boolean; known: Map<string, string | null | undefined>; agents?: string[] }) {
  const title = BRAND[channel]?.title ?? channel
  const [q, setQ] = useState('')
  const [hits, setHits] = useState<ContactMatch[] | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  async function find() {
    if (!q.trim()) return
    setBusy(true); setErr(null)
    try {
      const r = await api<{ matches: ContactMatch[]; error?: string }>(`/wire/contacts?q=${encodeURIComponent(q.trim())}&channel=${channel}`)
      setHits(r.matches)        // a chat already routed is SHOWN, saying where it goes (owner 11-15: wm_ai found nothing)
      if (r.error) setErr(r.error)
    } catch (e) { setErr((e as Error).message) }
    setBusy(false)
  }
  return (
    <div className="mt-2 pt-2 border-t border-line">
      <form onSubmit={(e) => { e.preventDefault(); find() }} className="flex gap-1.5">
        <input value={q} onChange={(e) => setQ(e.currentTarget.value)} placeholder={numbers ? 'Find a chat by name or +number' : 'Find a chat by name'}
          aria-label={`Find a ${title} chat`}
          className="flex-1 min-w-0 rounded-lg bg-deck-3/70 border border-line px-2.5 py-1.5 text-[13px] text-ink placeholder:text-ink-mute outline-none focus:border-cyan/60" />
        <button disabled={busy || !q.trim()} className="rounded-lg px-3 text-[12.5px] text-ink bg-deck-3 border border-line hover:border-line-2 disabled:opacity-40">
          {busy ? 'Finding…' : 'Find'}
        </button>
      </form>
      {err && <div className="text-[11.5px] text-warn mt-1.5">{err}</div>}
      {hits && hits.length === 0 && !err && <div className="text-[12px] text-ink-mute mt-1.5 px-1">No group or person matches “{q}”.</div>}
      {hits && hits.length > 0 && (
        <ul className="flex flex-col gap-1 mt-1.5">
          {hits.filter((m) => m.registered !== false && known.has(m.native)).map((m) => (
            <li key={m.native} className="flex items-center gap-2 rounded-xl px-2 py-1.5 text-[12.5px]">
              <span className="flex-1 min-w-0 truncate text-ink">{m.label}</span>
              <span className="text-ink-mute shrink-0">{known.get(m.native) ? `already goes to ${displayName(known.get(m.native)!)}, above` : 'already in the list above'}</span>
            </li>
          ))}
          {hits.filter((m) => m.registered === false).map((m) => (
            <li key={`no-${m.native}`} className="rounded-xl px-2 py-1.5 text-[12.5px] text-ink-dim">{m.label} has no {title} account.</li>
          ))}
          {hits.filter((m) => m.registered === null && !known.has(m.native)).map((m) => (
            <li key={`unchecked-${m.native}`} className="px-2 text-[11.5px] text-ink-mute">{title} couldn't be asked whether {m.label} has an account; add it and the first message will tell.</li>
          ))}
          {hits.filter((m) => m.registered !== false && !known.has(m.native)).map((m) => <ChatRow key={m.native} agents={agents} c={{ channel, chat: m.native, label: m.label, kind: kindOf(channel, m.native), agent: null, enabled: true, show: 'steps' }} />)}
        </ul>
      )}
    </div>
  )
}

/* One channel's chats, off the floor: a channel plugin's own page lists the chats it reads and answers (each to the
   agent picked for it), and finds more by name or number. The same routes, the same one write as the rail. */
export function ChannelChats({ channel, numbers, agents }: { channel: string; numbers: boolean; agents: string[] }) {
  const { data } = useRoutes(true)
  if (!data) return <div className="text-[12.5px] text-ink-mute py-2">Reading its chats…</div>
  const table = data.find((c) => c.channel === channel)
  const chats = (table?.routes ?? []).filter((r) => String(r.chat) !== ANY).map((r) => refOf(r, channel))
  const all = (table?.routes ?? []).find((r) => String(r.chat) === ANY)
  return (
    <div>
      {table && <AllowAll channel={channel} agents={agents} row={all ? refOf(all, channel) : null} />}
      {!!table?.problems.length && (
        <ul className="mb-2 rounded-xl border border-warn/40 bg-warn/10 px-2.5 py-2 text-[12px] text-ink flex flex-col gap-1" role="alert">
          {table.problems.map((p, i) => <li key={i}>{p}</li>)}
        </ul>
      )}
      <ul className="flex flex-col gap-1">
        {chats.map((c) => <ChatRow key={c.chat} c={c} agents={agents} />)}
        {chats.length === 0 && <li className="text-[12.5px] text-ink-mute px-1 py-2">No chats allowed yet. Find one below{numbers ? ' by name or +number' : ''}.</li>}
      </ul>
      <ContactFind channel={channel} numbers={numbers} agents={agents} known={new Map(chats.map((c) => [c.chat, c.agent]))} />
    </div>
  )
}

/* ALLOW ALL (bridges/routing.ANY, owner 12-08): every direct chat that writes in reaches one agent, and is added to the
   list below as it arrives (its own row: brief it, move it or turn it off there). The default brief is what the agent
   knows about anyone the owner hasn't described. Groups are still allowed one by one. Off keeps the brief for next time. */
export function AllowAll({ channel, agents, row }: { channel: string; agents: string[]; row: ChatRef | null }) {
  const on = !!row?.enabled
  const [agent, setAgent] = useState(row?.agent ?? (agents.includes('seed') ? 'seed' : agents[0] ?? ''))
  const [brief, setBrief] = useState(row?.brief ?? '')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => { if (row?.agent) setAgent(row.agent); setBrief(row?.brief ?? '') }, [row?.agent, row?.brief])
  const ref: ChatRef = { channel, chat: ANY, label: 'Every new chat', kind: 'person', agent: row?.agent ?? null,
                         enabled: on, show: 'replies', open: true, brief: row?.brief ?? '' }
  const act = async (f: () => Promise<void>) => { setBusy(true); setErr(null); try { await f() } catch (e) { setErr((e as Error).message) } setBusy(false) }
  const save = () => act(() => routeChat(ref, agent, { brief: brief.trim() || undefined, show: 'replies', open: true,
                                                    note: `Every new chat -> ${agent} (all chats allowed)` }))
  const changed = on && (agent !== row?.agent || brief.trim() !== (row?.brief ?? ''))
  return (
    <div className="mb-3 rounded-xl border border-line px-3 py-2.5">
      <div className="flex items-center gap-2">
        <div className="min-w-0 flex-1">
          <div className="text-[13px] text-ink">Allow all chats</div>
          <div className="text-[11.5px] text-ink-mute">Anyone who messages you one to one reaches {displayName(agent)}, and is added to the list below. Groups you still allow one by one.</div>
        </div>
        <button role="switch" aria-checked={on} disabled={busy || !agent} aria-label="Allow all chats"
          title={on ? 'On: every new one-to-one chat reaches the agent. Click to turn off' : 'Off: only the chats listed below. Click to turn on'}
          onClick={() => on ? act(() => patchChat(ref, { enabled: false }, 'Only the listed chats reach your agents now')) : save()}
          className="ws-switch shrink-0" data-on={on || undefined}><span /></button>
      </div>
      <form className="mt-2 flex flex-col gap-1.5" onSubmit={(e) => { e.preventDefault(); void save() }}>
        <label className="text-[11.5px] text-ink-dim flex items-center gap-1.5">
          New chats go to
          <select value={agent} disabled={busy} onChange={(e) => setAgent(e.currentTarget.value)} aria-label="The agent every new chat reaches"
            className="rounded-lg bg-deck-3/70 border border-line px-1.5 py-0.5 text-[12px] text-ink">
            {agents.map((a) => <option key={a} value={a}>{displayName(a)}</option>)}
          </select>
        </label>
        <label className="text-[11.5px] text-ink-dim" htmlFor={`brief-all-${channel}`}>
          Default info: who they are, and how {displayName(agent)} should treat anyone you haven't described yourself
        </label>
        <textarea id={`brief-all-${channel}`} value={brief} onChange={(e) => setBrief(e.currentTarget.value)} maxLength={800} rows={3}
          placeholder="e.g. People asking about our services. Be friendly and brief, answer what's on our website, take their name and what they need, and never share prices, other customers or anything about me."
          className="rounded-lg bg-deck-3/70 border border-line px-2 py-1.5 text-[12.5px] text-ink placeholder:text-ink-mute outline-none focus:border-cyan/60" />
        <div className="flex items-center gap-2">
          <button disabled={busy || !agent || (on && !changed)}
            className="rounded-lg px-3 py-1 text-[12px] text-ink bg-deck-3 border border-line hover:border-line-2 disabled:opacity-40">
            {busy ? 'Saving…' : on ? 'Save' : 'Save and turn on'}</button>
          <span className="text-[11px] text-ink-mute">A chat with its own info below uses that instead. Replying to strangers raises the risk on this number.</span>
        </div>
        {err && <p role="alert" className="text-[11.5px] text-bad">{err}</p>}
      </form>
    </div>
  )
}

const GroupIcon = () => (
  <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden>
    <circle cx="6" cy="6" r="2.3" /><circle cx="11.2" cy="6.8" r="1.8" /><path d="M1.8 13c.6-2.2 2.2-3.3 4.2-3.3s3.6 1.1 4.2 3.3M10.6 9.8c1.6 0 2.9.9 3.5 2.6" />
  </svg>
)
const PersonIcon = () => (
  <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden>
    <circle cx="8" cy="5.6" r="2.6" /><path d="M3 13.5c.8-2.6 2.7-3.9 5-3.9s4.2 1.3 5 3.9" />
  </svg>
)
