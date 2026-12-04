import { humanName, isHuman, type WhoAmI } from './types'

/* A 403 to a request that CARRIED a key: the key may have been rotated under a running page. Announced, never acted
   on here: whoever listens (the chat workspace's gate, chat/Gate.tsx) re-asks /whoami before it believes it. */
export const DENIED = 'astryx:denied'
function denied(r: Response, key: string) {
  if (r.status === 403 && key) window.dispatchEvent(new CustomEvent(DENIED))
}

/* THE SERVER'S CLOCK. Every ts the API hands out (a message, a step) is stamped by the SERVER's clock, and a timer that
   subtracts one from the browser's Date.now() is only right while the two clocks agree. They don't always: 11-11 the
   org host ran ~183 s AHEAD of real time (no NTP daemon; the owner's laptop was on time), so the live-activity line's
   `now - Date.parse(since)` was negative for the first three minutes of every turn and clock() clamped it to 00:00,
   frozen for the length of a typical turn. So every API response is a clock reading: its Date header says the server
   time (to the second) somewhere between the request leaving and the response arriving, which bounds the offset
   (server - browser) to an interval; the intersection of recent intervals is the estimate, tight to well under a
   second after a few requests. A reading that contradicts the rest (a clock was reset) restarts the estimate. */
let skewLo = -Infinity, skewHi = Infinity
export function noteServerTime(serverMs: number, resolutionMs: number, sentAt: number, gotAt: number) {
  if (!Number.isFinite(serverMs)) return
  const lo = serverMs - gotAt, hi = serverMs + resolutionMs - sentAt
  if (lo > skewHi || hi < skewLo) { skewLo = lo; skewHi = hi; return }
  skewLo = Math.max(skewLo, lo); skewHi = Math.min(skewHi, hi)
}
function noteDate(r: Response, sentAt: number) {
  // the FIRST date: through the TLS front a response carries two Date headers, which fetch joins with ", " into a string
  // Date.parse can't read (NaN), so the skew was never measured and the timer froze at 00:00 again (owner 14522)
  const d = r.headers.get('date')?.match(/^\w{3}, \d{1,2} \w{3} \d{4} [\d:]{8} GMT/)?.[0]
  // 2.1 s: the header is whole seconds AND uvicorn re-stamps its cached Date only once a second (Server.on_tick)
  if (d) noteServerTime(Date.parse(d), 2100, sentAt, Date.now())
}
/* server minus browser, ms (0 until a response has been read) */
export function serverSkew(): number {
  return Number.isFinite(skewLo) && Number.isFinite(skewHi) ? (skewLo + skewHi) / 2 : 0
}
/* an API timestamp as epoch ms, read as UTC when it names no zone (a naive "2026-11-11T07:13:22" is the server's UTC,
   never the browser's local time) */
export function parseTs(ts: string): number {
  return Date.parse(/(?:Z|[+-]\d\d:?\d\d)$/i.test(ts) || !/T\d/.test(ts) ? ts : ts + 'Z')
}
/* ms since a server timestamp, on the SERVER's clock (so a skewed host can't freeze or inflate a timer) */
export function elapsedSince(ts: string, now = Date.now()): number {
  return now + serverSkew() - parseTs(ts)
}

export async function api<T>(path: string): Promise<T> {
  const key = obsKey()
  const t0 = Date.now()
  const r = await fetch('/api' + path, { headers: key ? { 'x-obs-key': key } : {} })
  noteDate(r, t0)
  denied(r, key)
  if (!r.ok) throw new Error(`${path}: ${r.status}`)
  return r.json()
}

/* obs key — lives in localStorage; empty string means anonymous reader */
export function obsKey(): string {
  return localStorage.getItem('obs_key') ?? ''
}

/* SSE cannot send headers — owner mode rides ?key= (server just filters if wrong) */
export function eventsUrl(): string {
  const key = obsKey()
  return '/api/events' + (key ? `?key=${encodeURIComponent(key)}` : '')
}

export function saveObsKey(key: string) {
  if (key) localStorage.setItem('obs_key', key)
  else localStorage.removeItem('obs_key')
}

export async function apiPost<T>(path: string, body: unknown): Promise<T> {
  const key = obsKey()
  const t0 = Date.now()
  const r = await fetch('/api' + path, {
    method: 'POST',
    headers: { 'content-type': 'application/json', ...(key ? { 'x-obs-key': key } : {}) },
    body: JSON.stringify(body),
  })
  noteDate(r, t0)
  denied(r, key)
  if (!r.ok) throw new Error(`${path}: ${r.status}`)
  return r.json()
}

/* PUT/DELETE with the owner key — for the SQL workbench's saved files */
/* An API refusal that carries the server's own words ({"error": "..."}) and its status, so a 409 can be told apart */
export class ApiError extends Error {
  constructor(message: string, public status: number, public data: Record<string, unknown> | null) { super(message) }
}

export async function apiSend<T>(method: string, path: string, body?: unknown, headers?: Record<string, string>): Promise<T> {
  const key = obsKey()
  const t0 = Date.now()
  const r = await fetch('/api' + path, {
    method,
    headers: {
      ...(body !== undefined ? { 'content-type': 'application/json' } : {}),
      ...(key ? { 'x-obs-key': key } : {}),
      ...(headers ?? {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  noteDate(r, t0)
  denied(r, key)
  if (!r.ok) {
    let data: Record<string, unknown> | null = null
    try { data = await r.json() } catch { /* not json */ }
    throw new ApiError(typeof data?.error === 'string' ? data.error : `${path}: ${r.status}`, r.status, data)
  }
  return r.json()
}

export async function fetchWhoami(): Promise<WhoAmI> {
  const key = obsKey()
  const t0 = Date.now()
  const r = await fetch('/api/whoami', { headers: key ? { 'x-obs-key': key } : {} })
  noteDate(r, t0)
  if (!r.ok) throw new Error(`/whoami: ${r.status}`)
  return r.json()
}

/* deterministic per-agent hue — no departments in astryx, the name is the identity */
/* The filename stem is the canonical name (wire id, home, tmux); the dashboard
   shows it prettified — separators to spaces, each word capitalized. So
   'abstractor-1' -> 'Abstractor 1', 'seed' -> 'Seed'. Display-only. */
const ACRONYMS = new Set(['etl', 'db'])   // owner 15584: "ETL", not "Etl"
export function displayName(name: string): string {
  return (name || '')
    .replace(/[-_]+/g, ' ')
    .replace(/\b\w+/g, (w) => (ACRONYMS.has(w.toLowerCase()) ? w.toUpperCase() : w.charAt(0).toUpperCase() + w.slice(1)))
}

/* ANY party as the viewer reads it (11-15, one rule for every label): 'You' for the viewer's own handle (`me`, the
   store's who.handle), a human's name for another human (types.humanName: 'Owner', a member's label), else the agent's
   display name. `you` lets a mid-sentence label say 'you'. Never compare a name to the literal 'owner' to mean "me"
   (isMine) or "a human" (types.isHuman): a member is a viewer too. */
export function personName(name: string, you = 'You', me = viewer()): string {
  if (name === me) return you
  return isHuman(name) ? humanName(name) : displayName(name)
}
/* the viewer's wire handle, set once by the store when whoami answers (the workspace renders only after it has) */
let viewerHandle = 'owner'
export const setViewer = (h: string | null | undefined) => { viewerHandle = h || 'owner' }
export const viewer = () => viewerHandle
export const isMine = (name: string | null | undefined) => !!name && name === viewerHandle

/* the mark in an agent's avatar chip: a trailing number distinguishes ranked
   members (abstractor-1 -> '1'), otherwise the first letter */
export function avatarInitial(name: string): string {
  const num = (name || '').match(/(\d+)$/)
  return num ? num[1] : (name || '?')[0].toUpperCase()
}

/* 'claude-opus-4-8' -> 'opus 4.8'; a bare pin like 'haiku' passes through */
export function shortModel(id: string | null | undefined): string {
  if (!id) return ''
  const m = /^(?:claude-)?([a-z]+)-(\d+)-(\d+)/.exec(id)
  return m ? `${m[1]} ${m[2]}.${m[3]}` : id.replace(/^claude-/, '')
}

export function agentColor(name: string): string {
  let h = 0
  for (const c of (name || '?').toUpperCase()) h = (h * 31 + c.charCodeAt(0)) >>> 0
  return `hsl(${h % 360} 72% var(--hue-l))`
}

/* same hue, custom alpha — for borders and glows */
export function agentColorA(name: string, alpha: number): string {
  let h = 0
  for (const c of (name || '?').toUpperCase()) h = (h * 31 + c.charCodeAt(0)) >>> 0
  return `hsl(${h % 360} 72% var(--hue-l) / ${alpha})`
}

export function fmtTime(ts: string): string {
  return new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

export function fmtDay(ts: string): string {
  const d = new Date(ts)
  const today = new Date()
  const yd = new Date(today.getTime() - 864e5)
  if (d.toDateString() === today.toDateString()) return 'Today'
  if (d.toDateString() === yd.toDateString()) return 'Yesterday'
  return d.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' })
}

export function fmtAgo(ts: string | null): string {
  if (!ts) return '—'
  const s = (Date.now() - +new Date(ts)) / 1000
  if (s < 90) return 'now'
  if (s < 3600) return `${Math.round(s / 60)}m`
  if (s < 86400) return `${Math.round(s / 3600)}h`
  return `${Math.round(s / 86400)}d`
}

/** fmtAgo as words: "just now", "5m ago" (never "now ago") */
export function fmtAgoWords(ts: string | null): string {
  const a = fmtAgo(ts)
  return a === 'now' ? 'just now' : a === '—' ? a : `${a} ago`
}

export function fmtTokens(n: number | null | undefined): string {
  const v = n ?? 0
  if (v >= 1e9) return (v / 1e9).toFixed(1) + 'B'
  if (v >= 1e6) return (v / 1e6).toFixed(1) + 'M'
  if (v >= 1e3) return (v / 1e3).toFixed(1) + 'k'
  return String(v)
}
