import { useCallback, useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import { Panel, SectionHead, Tabs, Action } from '../ui/kit'
import { cogApi, readMe } from '../auth'
import { CogSection } from './AdminView'
import CogCompanies from './CogCompanies'
import { Frame } from './Company'

/* THE COG'S SETTINGS (#/cog): the super admin's page (a cog_admin, cog_grants), outside any one org, so it opens even
   to a super admin who belongs to no org. Everything here is the front's /auth/cog/* (observatory/front.py), and every
   value is a setting in the cog's store (src/astryx/cogsettings.py) that overrides the cog .env key of the same name.
   A secret is write-only: the page shows whether it is set and its last four characters, never the value. */

type Setting = { source: 'settings' | 'env' | 'default'; value?: unknown; set?: boolean; hint?: string }
interface View {
  settings: Record<string, Setting>; allowed: string[]; redirect_uris: string[]
  methods: { password: boolean; code: boolean; google: boolean }
}
interface User { id: number; email: string; created: string | null; disabled: string | null; cog_admin: boolean; sessions: number; last_sign_in: string | null }

const api = <T,>(path: string, method = 'GET', body?: unknown) => cogApi<T>(path.replace(/^\/auth\/cog\//, ''), method, body)

const SECTIONS = [
  { id: 'playground', label: 'Playground' },
  { id: 'companies', label: 'Companies' },
  { id: 'signin', label: 'Sign-in' },
  { id: 'allowed', label: 'Allowed emails' },
  { id: 'connections', label: 'Connections' },
  { id: 'people', label: 'People' },
  { id: 'requests', label: 'Org requests' },
] as const
type Section = typeof SECTIONS[number]['id']

export default function CogAdminView() {
  const [state, setState] = useState<'loading' | 'in' | 'out' | 'denied'>('loading')
  const [view, setView] = useState<View | null>(null)
  const fromHash = () => {
    const s = location.hash.match(/^#\/cog\/([a-z]+)/)?.[1]
    return (SECTIONS.find((x) => x.id === s)?.id ?? 'playground') as Section
  }
  const [section, setSection] = useState<Section>(fromHash)
  useEffect(() => {
    const on = () => setSection(fromHash())
    addEventListener('hashchange', on)
    return () => removeEventListener('hashchange', on)
  }, [])
  const load = useCallback(async () => {
    const r = await api<View>('settings')
    if (r.ok) { setView(r.data); setState('in') } else setState(r.status === 401 ? 'out' : 'denied')
  }, [])
  useEffect(() => { readMe().then((m) => { if (m.state === 'out') setState('out'); else load() }) }, [load])
  const pick = (s: Section) => { setSection(s); history.replaceState(null, '', `#/cog/${s}`) }

  if (state === 'loading') return <div className="min-h-dvh bg-deck" />
  if (state !== 'in' || !view) return (
    <Frame title={state === 'out' ? 'Sign in first' : 'Super admins only'}
      lede={state === 'out' ? 'These settings are for the people who run this site.' : "Your account doesn't run this site."}>
      <a href={state === 'out' ? '#/sign-in?next=%2Fcog' : '#/'} className="auth-primary w-full">{state === 'out' ? 'Sign in' : 'Back'}</a>
    </Frame>
  )
  return (
    <main className="min-h-dvh bg-deck text-ink">
      <div className="mx-auto max-w-4xl px-4 sm:px-6 py-8 sm:py-12">
        <a href="#/" className="text-[13px] text-ink-mute hover:text-ink">← Back to astryx</a>
        <h1 className="mt-4 text-[28px] sm:text-[32px] font-semibold tracking-[-0.02em]">Site settings</h1>
        <p className="mt-1.5 text-[14px] text-ink-dim">How people get in, what the playground allows, and who is here.</p>
        <div className="mt-7 mb-6"><Tabs id="cog-tabs" items={SECTIONS} value={section} onChange={pick} /></div>
        {section === 'playground' && <PlaygroundSection view={view} onSaved={setView} />}
        {section === 'companies' && <CogCompanies />}
        {section === 'signin' && <SignInSection view={view} onSaved={setView} />}
        {section === 'allowed' && <AllowedSection view={view} onChanged={load} />}
        {section === 'connections' && <ConnectionsSection view={view} onSaved={setView} />}
        {section === 'people' && <PeopleSection />}
        {section === 'requests' && <CogSection />}
      </div>
    </main>
  )
}

/* ---------------------------------------------------------------- a form of settings, saved together */
type Field =
  | { key: string; label: string; kind: 'bool'; help?: ReactNode }
  | { key: string; label: string; kind: 'int'; help?: ReactNode; unit?: string }
  | { key: string; label: string; kind: 'usd'; help?: ReactNode }
  | { key: string; label: string; kind: 'text'; help?: ReactNode; placeholder?: string }
  | { key: string; label: string; kind: 'secret'; help?: ReactNode }
  | { key: string; label: string; kind: 'choice'; help?: ReactNode; options: { value: string; label: string }[] }

function SettingsForm({ view, fields, onSaved, title, intro }: {
  view: View; fields: Field[]; onSaved: (v: View) => void; title: string; intro?: ReactNode
}) {
  const [draft, setDraft] = useState<Record<string, unknown>>({})
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(false)
  const val = (f: Field) => (f.key in draft ? draft[f.key] : view.settings[f.key]?.value)
  const set = (k: string, v: unknown) => { setDraft((d) => ({ ...d, [k]: v })); setSaved(false); setErrors((e) => ({ ...e, [k]: '' })) }
  const dirty = Object.keys(draft).length > 0

  async function save() {
    setBusy(true)
    const body: Record<string, unknown> = {}
    for (const [k, v] of Object.entries(draft)) body[k] = v
    const r = await api<View>('settings', 'PUT', body)
    setBusy(false)
    if (r.ok) { onSaved(r.data); setDraft({}); setErrors({}); setSaved(true); return }
    setErrors((r.data.errors as Record<string, string>) ?? { _: r.status === 401 ? 'Your session has ended. Sign in again.' : "Couldn't save. Try again." })
  }

  return (
    <section>
      <SectionHead title={title} />
      {intro && <p className="mb-4 text-[13.5px] text-ink-dim max-w-2xl">{intro}</p>}
      <Panel className="divide-y divide-line">
        {fields.map((f) => {
          const s = view.settings[f.key]
          const err = errors[f.key]
          return (
            <div key={f.key} className="px-4 sm:px-5 py-4 flex flex-col sm:flex-row sm:items-center gap-2 sm:gap-6">
              <div className="sm:w-1/2 min-w-0">
                <label htmlFor={`set-${f.key}`} className="text-[14px] text-ink">{f.label}</label>
                {f.help && <div className="text-[12.5px] text-ink-mute mt-0.5">{f.help}</div>}
                {s?.source === 'env' && !(f.key in draft) && <div className="text-[11.5px] text-ink-mute mt-0.5">from the server's .env</div>}
              </div>
              <div className="sm:w-1/2 min-w-0">
                {f.kind === 'bool' && (
                  <button id={`set-${f.key}`} type="button" role="switch" aria-checked={!!val(f)}
                    onClick={() => set(f.key, !val(f))} className="cog-switch" data-on={val(f) ? '' : undefined}>
                    <span /></button>
                )}
                {f.kind === 'int' && (
                  <div className="flex items-center gap-2">
                    <input id={`set-${f.key}`} inputMode="numeric" className="cog-input w-40"
                      value={String(val(f) ?? '')} onChange={(e) => set(f.key, e.currentTarget.value.replace(/[^\d]/g, ''))} />
                    {f.unit && <span className="text-[13px] text-ink-mute">{f.unit}</span>}
                  </div>
                )}
                {f.kind === 'usd' && (
                  <div className="flex items-center gap-2">
                    <span className="text-[13px] text-ink-mute">$</span>
                    <input id={`set-${f.key}`} inputMode="decimal" className="cog-input w-32"
                      value={String(val(f) ?? '')} onChange={(e) => set(f.key, e.currentTarget.value.replace(/[^\d.]/g, ''))} />
                    <span className="text-[13px] text-ink-mute">per company</span>
                  </div>
                )}
                {f.kind === 'choice' && (
                  <select id={`set-${f.key}`} className="cog-input w-full sm:w-64"
                    value={String(val(f) ?? '')} onChange={(e) => set(f.key, e.currentTarget.value)}>
                    {f.options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
                  </select>
                )}
                {f.kind === 'text' && (
                  <input id={`set-${f.key}`} className="cog-input w-full" placeholder={f.placeholder} spellCheck={false}
                    value={String(val(f) ?? '')} onChange={(e) => set(f.key, e.currentTarget.value)} />
                )}
                {f.kind === 'secret' && (
                  <div className="flex items-center gap-2">
                    <input id={`set-${f.key}`} type="password" autoComplete="off" className="cog-input w-full"
                      placeholder={s?.set ? `set${s.hint ? ` · ends ${s.hint}` : ''} · type to replace` : 'not set'}
                      value={String(draft[f.key] ?? '')} onChange={(e) => set(f.key, e.currentTarget.value)} />
                    {s?.set && s.source === 'settings' && (
                      <button type="button" className="text-[12.5px] text-ink-mute hover:text-bad shrink-0"
                        onClick={() => set(f.key, null)}>Clear</button>
                    )}
                  </div>
                )}
                {err && <p role="alert" className="mt-1.5 text-[12.5px] text-bad">{err}</p>}
              </div>
            </div>
          )
        })}
      </Panel>
      <div className="mt-4 flex items-center gap-3">
        <Action onClick={save} disabled={!dirty || busy}>{busy ? 'Saving…' : 'Save'}</Action>
        {dirty && <button className="text-[13px] text-ink-mute hover:text-ink" onClick={() => { setDraft({}); setErrors({}) }}>Discard</button>}
        {saved && !dirty && <span className="text-[13px] text-good" role="status">Saved. It applies within a few seconds.</span>}
        {errors._ && <span className="text-[13px] text-bad" role="alert">{errors._}</span>}
      </div>
    </section>
  )
}

function PlaygroundSection({ view, onSaved }: { view: View; onSaved: (v: View) => void }) {
  return (<>
    <SettingsForm view={view} onSaved={onSaved} title="Playground mode"
      intro="With playground mode on, a new account gets its own company straight away (no approval), idle companies are paused to save the server, and each account runs on a free token allowance."
      fields={[
        { key: 'ASTRYX_PLAYGROUND', label: 'Playground mode', kind: 'bool', help: 'Off: sign-up files a request a super admin approves.' },
        { key: 'ASTRYX_PLAYGROUND_MAX_AWAKE', label: 'Most companies awake at once', kind: 'int', help: 'An extra ceiling. 0: none, the server\u2019s free memory alone decides (below). More wait until there\u2019s room.' },
        { key: 'ASTRYX_PLAYGROUND_COMPANY_MB', label: 'Memory to wake a company', kind: 'int', unit: 'MB', help: 'Free memory a company needs to wake or be made. Measured: its pages ~270 MB, each working agent ~570 MB more; idle agents rest.' },
        { key: 'ASTRYX_PLAYGROUND_AGENT_MB', label: 'Memory for one working agent', kind: 'int', unit: 'MB', help: 'Room the agents runtime must still have under its own cap before another company wakes.' },
        { key: 'ASTRYX_PLAYGROUND_RESERVE_MB', label: 'Memory kept free', kind: 'int', unit: 'MB', help: 'Never handed to companies: the databases, the mail server and the site itself need it.' },
        { key: 'ASTRYX_PLAYGROUND_TOKEN_CAP', label: 'Free tokens per account', kind: 'int', unit: 'tokens', help: 'On the shared Claude login. 0: no cap. Accounts on their own login have none.' },
        { key: 'ASTRYX_PLAYGROUND_USD_CAP', label: 'Free dollars per company', kind: 'usd', help: "On the shared Claude login, by Claude's own cost estimate for each turn (your Anthropic bill is the exact figure). 0: no dollar cap." },
        { key: 'ASTRYX_PLAYGROUND_CAP_KIND', label: 'New companies are limited by', kind: 'choice', help: 'Which of the two caps above limits a new company. Each company keeps the one it was made with; switch a single company in the Companies list.',
          options: [{ value: 'tokens', label: 'Tokens' }, { value: 'dollars', label: 'Dollars' }] },
        { key: 'ASTRYX_PLAYGROUND_IDLE_MIN', label: 'Pause after idle', kind: 'int', unit: 'minutes', help: 'Agents stop; the pages stay up, so waking takes seconds.' },
        { key: 'ASTRYX_PLAYGROUND_SHUTDOWN_HOURS', label: 'Shut down after paused', kind: 'int', unit: 'hours', help: 'Frees its memory; waking then takes a little longer.' },
        { key: 'ASTRYX_PLAYGROUND_EXPIRE_DAYS', label: 'Remove after unvisited', kind: 'int', unit: 'days', help: '0: never. Super admins are never removed.' },
      ]} />
    <div className="mt-10" />
    <SettingsForm view={view} onSaved={onSaved} title="Agents"
      intro="The model every company's agents run on, unless an agent's own charter names one, and how soon an idle agent rests. Changing either moves every company over, one at a time; each one's agents take about half a minute to wake again."
      fields={[
        { key: 'ASTRYX_DEFAULT_MODEL', label: 'Default model', kind: 'choice', help: 'The newest model of that family the agents runtime has installed.',
          options: [{ value: 'sonnet', label: 'Sonnet' }, { value: 'opus', label: 'Opus' }, { value: 'haiku', label: 'Haiku' }] },
        { key: 'ASTRYX_AGENT_SLEEP_MIN', label: 'Agents rest after idle', kind: 'int', unit: 'minutes', help: 'An agent with nothing to do lets go of its memory; its next message wakes it in a few seconds, where it left off. 0: never rest.' },
      ]} />
  </>)
}

function SignInSection({ view, onSaved }: { view: View; onSaved: (v: View) => void }) {
  return (<>
    <SettingsForm view={view} onSaved={onSaved} title="Ways to sign in"
      intro="At least one stays on. A new account can only be made while sign-up is open, and only by an address on the allowed list when that list is on."
      fields={[
        { key: 'ASTRYX_COG_SIGNUP', label: 'New accounts', kind: 'bool', help: 'Open: people can make an account here.' },
        { key: 'ASTRYX_COG_ALLOWLIST', label: 'Only allowed emails', kind: 'bool', help: <>On: new accounts only for addresses on the <a className="auth-link" href="#/cog/allowed">allowed list</a>. Off: anyone can join, within the limits per day and per visitor below.</> },
        { key: 'ASTRYX_SIGNIN_GOOGLE', label: 'Google', kind: 'bool', help: view.methods.google ? 'Working.' : 'Needs the client ID and secret below.' },
        { key: 'ASTRYX_SIGNIN_CODE', label: 'A code by email', kind: 'bool', help: view.methods.code ? 'Working.' : <>Needs a mailbox under <a className="auth-link" href="#/cog/connections">Connections</a>.</> },
        { key: 'ASTRYX_SIGNIN_PASSWORD', label: 'Email and password', kind: 'bool' },
        { key: 'ASTRYX_COG_SIGNUP_DAILY', label: 'New accounts per day', kind: 'int' },
        { key: 'ASTRYX_COG_SIGNUP_PER_IP', label: 'Sign-ups per visitor per hour', kind: 'int' },
      ]} />
    <div className="mt-10">
      <SettingsForm view={view} onSaved={onSaved} title="Google"
        intro={<>Make an OAuth client (Web application) in Google Cloud and add {view.redirect_uris.length > 1 ? 'these redirect URIs' : 'this redirect URI'}:{' '}
          {view.redirect_uris.map((u) => <code key={u} className="font-mono text-[12.5px] text-ink select-all mr-2">{u}</code>)}
          {view.redirect_uris.length === 0 && <span className="text-bad">none: the server's ASTRYX_COG_ORIGINS names no address</span>}</>}
        fields={[
          { key: 'GOOGLE_CLIENT_ID', label: 'Client ID', kind: 'text', placeholder: '…apps.googleusercontent.com' },
          { key: 'GOOGLE_CLIENT_SECRET', label: 'Client secret', kind: 'secret' },
        ]} />
    </div>
  </>)
}

function ConnectionsSection({ view, onSaved }: { view: View; onSaved: (v: View) => void }) {
  const [test, setTest] = useState<string | null>(null)
  return (<>
    <SettingsForm view={view} onSaved={onSaved} title="Mailbox"
      intro="Sign-in codes are sent from here. Any SMTP server works: for Resend, smtp.resend.com:465 with user resend and your API key as the password; for Gmail, smtp.gmail.com:465 and an app password."
      fields={[
        { key: 'MAIL_FROM', label: 'Send from', kind: 'text', placeholder: 'astryx <hello@example.com>' },
        { key: 'MAIL_SMTP', label: 'SMTP server', kind: 'text', placeholder: 'smtp.example.com:465' },
        { key: 'MAIL_USER', label: 'Login', kind: 'text', help: 'When it is not the send-from address.' },
        { key: 'MAIL_PASSWORD', label: 'Password or API key', kind: 'secret' },
        { key: 'MAIL_SECURITY', label: 'Security', kind: 'text', placeholder: 'ssl, starttls or plain (blank: by port)' },
      ]} />
    <div className="mt-3 flex items-center gap-3">
      <button className="text-[13px] text-ink-dim hover:text-ink underline underline-offset-4" onClick={async () => {
        setTest('Sending…')
        const r = await api<{ sent: string }>('mail/test', 'POST', {})
        setTest(r.ok ? `Sent to ${r.data.sent}. Check that inbox.` : String(r.data.error ?? "Couldn't send."))
      }}>Send me a test mail</button>
      {test && <span className="text-[13px] text-ink-mute" role="status">{test}</span>}
    </div>
    <div className="mt-10">
      <SettingsForm view={view} onSaved={onSaved} title="Claude login"
        intro="The Claude subscription token companies run on when their owner saved none of their own (from `claude setup-token`). Applies when a company next starts or wakes."
        fields={[{ key: 'CLAUDE_CODE_OAUTH_TOKEN', label: 'Shared login token', kind: 'secret', help: 'sk-ant-oat01-…' }]} />
    </div>
  </>)
}

function AllowedSection({ view, onChanged }: { view: View; onChanged: () => void }) {
  const [pat, setPat] = useState('')
  const [error, setError] = useState<string | null>(null)
  const on = !!view.settings.ASTRYX_COG_ALLOWLIST?.value
  async function add() {
    if (!pat.trim()) return
    const r = await api('allowed', 'POST', { pattern: pat.trim() })
    if (r.ok) { setPat(''); setError(null); onChanged() } else setError(r.status === 400 ? 'An email address, *@domain, or * for anyone.' : "Couldn't add it.")
  }
  return (
    <section>
      <SectionHead title="Allowed emails" count={view.allowed.length}
        right={<span className="text-[11.5px] text-ink-mute">{on ? 'The list is on' : 'The list is off: anyone may sign up'}</span>} />
      <p className="mb-4 text-[13.5px] text-ink-dim max-w-2xl">Who may make a new account while the list is on. An address, a whole domain as <code className="font-mono">*@example.com</code>, or <code className="font-mono">*</code> for anyone. Accounts that already exist keep signing in.</p>
      <form className="flex gap-2 mb-3" onSubmit={(e) => { e.preventDefault(); add() }}>
        <label htmlFor="allow-add" className="sr-only">Email or domain to allow</label>
        <input id="allow-add" className="cog-input flex-1" placeholder="name@example.com or *@example.com" value={pat}
          spellCheck={false} autoCapitalize="none" onChange={(e) => { setPat(e.currentTarget.value); setError(null) }} />
        <Action>Add</Action>
      </form>
      {error && <p role="alert" className="mb-3 text-[13px] text-bad">{error}</p>}
      <Panel>
        {view.allowed.length === 0 && <div className="px-4 py-6 text-[13px] text-ink-mute">Nobody yet.</div>}
        <ul className="divide-y divide-line">
          {view.allowed.map((p) => (
            <li key={p} className="px-4 py-3 flex items-center gap-3">
              <span className="font-mono text-[13.5px] text-ink min-w-0 truncate">{p}</span>
              <button className="ml-auto text-[12.5px] text-ink-mute hover:text-bad" onClick={async () => {
                await api('allowed/remove', 'POST', { pattern: p }); onChanged()
              }}>Remove</button>
            </li>
          ))}
        </ul>
      </Panel>
    </section>
  )
}

function PeopleSection() {
  const [users, setUsers] = useState<User[] | null>(null)
  const [busy, setBusy] = useState<number | null>(null)
  const [q, setQ] = useState('')
  const load = useCallback(async () => {
    const r = await api<{ users: User[] }>('users')
    if (r.ok) setUsers(r.data.users)
  }, [])
  useEffect(() => { load() }, [load])
  async function act(u: User, what: 'disable' | 'enable' | 'signout') {
    setBusy(u.id); await api(`users/${u.id}/${what}`, 'POST', {}); setBusy(null); load()
  }
  const shown = (users ?? []).filter((u) => !q || u.email.includes(q.toLowerCase()))
  return (
    <section>
      <SectionHead title="People" count={users?.length} />
      <input className="cog-input w-full mb-3" placeholder="Search by email" aria-label="Search people" value={q}
        onChange={(e) => setQ(e.currentTarget.value)} />
      <Panel>
        {users === null && <div className="px-4 py-6 text-[13px] text-ink-mute">Reading accounts…</div>}
        <ul className="divide-y divide-line">
          {shown.map((u) => (
            <li key={u.id} className="px-4 py-3 flex flex-wrap items-center gap-x-3 gap-y-1.5">
              <span className={`text-[14px] min-w-0 truncate ${u.disabled ? 'text-ink-mute line-through' : 'text-ink'}`}>{u.email}</span>
              {u.cog_admin && <span className="text-[11px] px-2 py-0.5 rounded-full border border-line text-ink-dim">super admin</span>}
              {u.disabled && <span className="text-[11px] px-2 py-0.5 rounded-full border border-line text-bad">turned off</span>}
              <span className="text-[12px] text-ink-mute">{u.last_sign_in ? `signed in ${ago(u.last_sign_in)}` : 'never signed in'}</span>
              <span className="ml-auto flex gap-3">
                {u.sessions > 0 && <button disabled={busy === u.id} className="text-[12.5px] text-ink-mute hover:text-ink" onClick={() => act(u, 'signout')}>Sign out</button>}
                {!u.cog_admin && (u.disabled
                  ? <button disabled={busy === u.id} className="text-[12.5px] text-ink-mute hover:text-ink" onClick={() => act(u, 'enable')}>Turn on</button>
                  : <button disabled={busy === u.id} className="text-[12.5px] text-ink-mute hover:text-bad" onClick={() => act(u, 'disable')}>Turn off</button>)}
              </span>
            </li>
          ))}
        </ul>
      </Panel>
    </section>
  )
}

export function ago(iso: string | null): string {
  if (!iso) return ''
  const s = (Date.now() - Date.parse(iso)) / 1000
  if (s < 90) return 'just now'
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400 * 2) return `${Math.round(s / 3600)} h ago`
  return `${Math.round(s / 86400)} days ago`
}
