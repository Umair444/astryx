import { useCallback, useEffect, useState } from 'react'
import { ApiError, api, apiSend, displayName } from '../api'
import { Modal, ScrollArea, Select } from '@mantine/core'
import { Action, Panel, sheet, ViewHeader } from '../ui/kit'
import { BRAND } from '../ui/brands'
import LinkPhone, { askSignIn, type SignIn } from './LinkPhone'
import { FinishSignIn, signInAt, signOutOf } from './PluginSignIn'
import type { Light } from './harness/model'
import { field, Label, quiet } from './harness/parts'

/* PLUGINS (docs/design/plugins.md §4, §5): what the org's agents can reach beyond itself, and the calls waiting on you.
   A plugin runs only once you've accepted the exact tools it lists, each with a class you chose; when its tools change,
   it waits for you again. A call that needs a person waits below, shown in core's own words, never the plugin's. */

type Row = { id: string; name: string; version: string; enabled: boolean; runtime: string; channel: boolean
  home: boolean; accepted: boolean; light: Light; notice: string; login: string; signed_in: boolean }
type Tool = { name: string; description: string; params: string[]; proposed: string; current: string | null
  changed: boolean; pick: string; money: Record<string, unknown> | null }
type Review = { pin: string; accepted: string; changed: boolean; added: string[]; removed: string[]; tools: Tool[] }
type Approval = { id: number; plugin: string; tool: string; asked_by: string; from: string; card: [string, string][]; expires: string }

const CLASSES: [string, string][] = [
  ['ask', 'Ask me every time'], ['readonly', 'Only reads'], ['send', 'Sends for you'], ['spend', 'Spends money'], ['delete', 'Deletes'],
]
const plain = (name: string) => { const w = name.replace(/_/g, ' '); return w[0].toUpperCase() + w.slice(1) }

/* what a plugin still needs from you, in order; the first one is the card's one action */
type Step = 'signin' | 'review' | 'on' | 'link' | 'ready'
const next = (p: Row, link: SignIn | null): Step => (p.login === 'oauth' && !p.signed_in ? 'signin' : !p.accepted ? 'review' : !p.enabled ? 'on' : link?.state === 'unlinked' || link?.state === 'waiting' ? 'link' : 'ready')
const SAYS: Record<Step, string> = {
  signin: 'Sign in with your account there first',
  review: 'See what it can do, then accept it', on: 'Accepted. Turn it on when you like', link: 'On. Link your phone to finish', ready: '',
}
const LIGHT: Record<Light, [string, string]> = {
  ok: ['bg-good', 'Working'], relogin: ['bg-bad', 'Needs you to sign in again'], limited: ['bg-warn', 'At its limit'], unknown: ['bg-good', 'On'],
}
const asker = (e: string) => (e.startsWith('agent:') ? displayName(e.slice(6)) : e.replace(/^\w+:/, ''))
const message = (e: unknown) => (e instanceof ApiError ? e.message : String(e))

export default function Plugins() {
  const [rows, setRows] = useState<Row[] | null>(null)
  const [waiting, setWaiting] = useState<Approval[]>([])
  const [review, setReview] = useState<Row | null>(null)
  const [link, setLink] = useState<Row | null>(null)
  const [adding, setAdding] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      setRows((await api<{ plugins: Row[] }>('/plugins')).plugins)
      setWaiting((await api<{ approvals: Approval[] }>('/plugins/approvals')).approvals)
    } catch { setRows(null) }
  }, [])
  useEffect(() => { void load() }, [load])

  if (!rows) return null                         // not the owner

  /* A line the action answers with is said above the list, like an error. */
  async function act(fn: () => Promise<unknown>) {
    setErr(null)
    try { const said = await fn(); await load(); if (said && typeof said === 'string') setErr(said) } catch (e) { setErr(message(e)) }
  }

  return (
    <ScrollArea className="h-full">
      <div className="ax-controls mx-auto max-w-[1080px] px-5 pb-24 pt-7 sm:px-8">
      <ViewHeader kicker="reach" title="Plugins" live="The apps and services your agents can use. Nothing runs until you accept it."
        actions={<Action onClick={() => setAdding(true)}><span className="text-base leading-none">+</span> Add a plugin</Action>} />
      {err && <p className="mb-2 text-[12.5px] text-bad">{err}</p>}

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

      {!rows.length && (
        <Panel className="px-5 py-6 text-center">
          <p className="text-[14px] text-ink">Nothing plugged in yet</p>
          <p className="mt-1 text-[12.5px] text-ink-mute">A plugin gives your agents a new reach: a messaging app, a shop, a bank.</p>
        </Panel>
      )}
      <div className="grid gap-3 lg:grid-cols-2">
        {rows.map((p) => (
          <PluginCard key={p.id} p={p} onReview={() => setReview(p)} onLink={() => setLink(p)}
            onSignIn={() => act(() => signInAt(p.id))} onSignOut={() => act(() => signOutOf(p.id))}
            onTurn={(on) => act(() => apiSend('POST', `/plugins/${p.id}/enable`, { on }))} />
        ))}
      </div>

      <Modal {...sheet} opened={!!review} title={`What ${review?.name ?? ''} can do`} size={560} onClose={() => setReview(null)}>
        {review && <ReviewPanel p={review} onDone={async () => { setReview(null); await load() }} />}
      </Modal>
      <Modal {...sheet} opened={adding} title="Add a plugin" onClose={() => setAdding(false)}>
        <AddPlugin onAdded={async () => { setAdding(false); await load() }} />
      </Modal>
      <FinishSignIn onDone={() => void load()} />
      <LinkPhone id={link?.id ?? ''} app={link?.name ?? ''} open={!!link} onClose={() => { setLink(null); void load() }} />
      </div>
    </ScrollArea>
  )
}

function PluginMark({ p }: { p: Row }) {
  const b = BRAND[p.id]
  return (
    <span className="grid h-11 w-11 shrink-0 place-items-center rounded-2xl border border-line bg-ink/[.04] text-[17px] font-semibold text-ink-dim" aria-hidden>
      {b ? <svg width="22" height="22" viewBox="0 0 24 24" fill={b.hex}><path d={b.path} /></svg> : p.name.slice(0, 1)}
    </span>
  )
}

function PluginCard({ p, onReview, onLink, onSignIn, onSignOut, onTurn }: { p: Row; onReview: () => void; onLink: () => void
  onSignIn: () => Promise<void>; onSignOut: () => Promise<void>; onTurn: (on: boolean) => Promise<void> }) {
  const [busy, setBusy] = useState(false)
  const [link, setLink] = useState<SignIn | null>(null)       // the plugin's own word on its phone, asked now
  useEffect(() => {
    setLink(null)
    if (p.login === 'qr' && p.enabled) askSignIn(p.id).then(setLink, () => setLink(null))
  }, [p])
  const step = next(p, link)
  const wait = async (fn: () => Promise<void>) => { setBusy(true); try { await fn() } finally { setBusy(false) } }
  const turn = (on: boolean) => wait(() => onTurn(on))
  const [dot, word] = step !== 'ready' ? ['bg-warn', SAYS[step]] : link?.state === 'unreachable' ? ['bg-bad', "It isn't answering"]
    : link?.account ? ['bg-good', `Linked to the number ending ${link.account}`] : LIGHT[p.light]
  const act = { signin: [busy ? 'Opening…' : 'Sign in', () => wait(onSignIn)], review: ['Review', onReview], on: [busy ? 'Turning on…' : 'Turn on', () => turn(true)], link: ['Link your phone', onLink], ready: null }[step] as [string, () => void] | null
  return (
    <Panel className="flex flex-col p-5">
      <div className="flex items-center gap-3.5">
        <PluginMark p={p} />
        <div className="min-w-0 flex-1">
          <p className="truncate text-[15px] font-medium text-ink">{p.name}{p.home && <span className="ml-2 text-[12px] font-normal text-ink-mute">your home channel</span>}</p>
          <p className="mt-0.5 flex items-center gap-1.5 text-[12.5px] text-ink-dim"><span className={`h-1.5 w-1.5 shrink-0 rounded-full ${dot}`} aria-hidden />{word}</p>
        </div>
        {p.accepted && (
          <button role="switch" aria-checked={p.enabled} aria-label={`${p.name} is ${p.enabled ? 'on' : 'off'}`} title={p.enabled ? 'Turn off' : 'Turn on'}
            disabled={busy} onClick={() => turn(!p.enabled)}
            className={`relative h-6 w-10 shrink-0 rounded-full border transition-colors disabled:opacity-50 ${p.enabled ? 'border-transparent bg-good' : 'border-line bg-ink/[.06]'}`}>
            <span className={`absolute top-[3px] h-4 w-4 rounded-full transition-[left] ${p.enabled ? 'left-[19px] bg-deck' : 'left-[3px] bg-ink-mute'}`} />
          </button>
        )}
      </div>
      {step !== 'ready' && p.notice && <p className="mt-3.5 text-[12.5px] leading-relaxed text-ink-mute">{p.notice}</p>}
      <div className={`mt-4 flex items-center gap-1 ${act ? '' : '-ml-3'}`}>
        {act && <button disabled={busy} onClick={act[1]} className="ax-action h-9 rounded-lg px-4 text-[13px] font-medium disabled:opacity-60">{act[0]}</button>}
        {p.accepted && <button onClick={onReview} className="h-9 rounded-lg px-3 text-[12.5px] text-ink-dim hover:bg-ink/[.06] hover:text-ink">What it can do</button>}
        {p.login === 'oauth' && p.signed_in && <button disabled={busy} onClick={() => wait(onSignOut)} className="h-9 rounded-lg px-3 text-[12.5px] text-ink-dim hover:bg-ink/[.06] hover:text-ink">Sign out</button>}
        <span className="ml-auto text-[11.5px] tabular-nums text-ink-mute">{p.version}</span>
      </div>
    </Panel>
  )
}

function ReviewPanel({ p, onDone }: { p: Row; onDone: () => Promise<void> }) {
  const id = p.id
  const [r, setR] = useState<Review | null>(null)
  const [pick, setPick] = useState<Record<string, string>>({})
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    api<Review>(`/plugins/${id}/review`)
      .then((x) => { setR(x); setPick(Object.fromEntries(x.tools.map((t) => [t.name, t.pick]))) })   // a changed tool starts at "ask", never its old class
      .catch((e) => setErr(message(e)))
  }, [id])

  if (!r) return <p className={`mt-4 text-[13px] ${err ? 'text-bad' : 'text-ink-mute'}`} aria-live="polite">{err ?? 'Asking it what it offers…'}</p>

  async function accept() {
    setErr(null)
    try { await apiSend('POST', `/plugins/${id}/accept`, { pin: r!.pin, classes: pick }); await onDone() }
    catch (e) { setErr(message(e)) }
  }

  return (
    <>
      <p className="mt-2 text-[13px] leading-relaxed text-ink-dim">Choose what your agents may do without asking. “Ask me every time” is the safe choice.</p>
      {r.changed && r.accepted && (
        <p className="mt-3 rounded-xl bg-warn/15 px-3.5 py-2.5 text-[12.5px] text-warn">
          Its tools changed since you accepted them{r.added.length ? ` · new: ${r.added.join(', ')}` : ''}
          {r.removed.length ? ` · gone: ${r.removed.join(', ')}` : ''}. It waits until you accept again.
        </p>
      )}
      <ul className="mt-4 divide-y divide-[var(--t-line)] border-y border-line">
        {r.tools.map((t) => (
          <li key={t.name} className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:gap-4">
            <div className="min-w-0 flex-1" title={t.params.length ? `${t.name}(${t.params.join(', ')})` : t.name}>
              <p className="text-[14px] text-ink">{plain(t.name)}</p>
              {t.description && <p className="text-[12.5px] leading-snug text-ink-mute">{t.description}</p>}
              {t.changed && r.accepted && <p className="mt-0.5 text-[12px] text-warn">Changed{t.current ? `. It was “${CLASSES.find(([v]) => v === t.current)?.[1] ?? t.current}”` : ' (new)'}. Choose again.</p>}
              {t.money && <p className="mt-0.5 text-[12px] text-ink-mute">You see the exact amount before anything is paid.</p>}
            </div>
            <Select aria-label={`${plain(t.name)}: what it may do`} value={pick[t.name]} allowDeselect={false} radius="md" className="shrink-0 sm:w-[12rem]"
              onChange={(v) => v && setPick({ ...pick, [t.name]: v })}
              data={CLASSES.map(([value, label]) => ({ value, label, disabled: value === 'spend' && !t.money }))} />
          </li>
        ))}
      </ul>
      {err && <p className="mt-3 text-[12.5px] text-bad">{err}</p>}
      <button className="ax-action mt-5 h-11 w-full rounded-xl text-[14px] font-medium" onClick={accept}>{p.accepted && !r.changed ? 'Save' : 'Accept'}</button>
    </>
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
      await apiSend('POST', '/plugins/install', { git, commit })
      await onAdded()
    } catch (e) { setSay(message(e)) } finally { setBusy(false) }
  }
  return (
    <form className="mt-2" onSubmit={(e) => { e.preventDefault(); void add() }}>
      <p className="text-[13px] leading-relaxed text-ink-dim">It is installed switched off. You see what it can do before it does anything.</p>
      <label className="mt-5 block"><Label>Its repository</Label>
        <input value={git} onChange={(e) => setGit(e.target.value.trim())} placeholder="https://github.com/…" className={field} /></label>
      <label className="mt-3 block"><Label hint="40 characters">The exact commit</Label>
        <input value={commit} onChange={(e) => setCommit(e.target.value.trim())} spellCheck={false} className={`${field} font-mono`} /></label>
      <p className="mt-1.5 text-[12px] text-ink-mute">One commit, never a branch: a branch can change after you looked at it.</p>
      <button className="ax-action mt-5 h-11 w-full rounded-xl text-[14px] font-medium disabled:opacity-40"
        disabled={busy || !git || !/^[0-9a-f]{40}$/.test(commit)}>{busy ? 'Installing… this can take a few minutes' : 'Install'}</button>
      {say && <p className="mt-3 text-[12.5px] text-bad" aria-live="polite">{say}</p>}
    </form>
  )
}
