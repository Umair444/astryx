// The resident's EAR when its body runs on arun, the agents runtime (ASTRYX_EAR=arun, written into the home's .mcp.json
// by spawn.sh for an agent whose runtime.json entry puts it on arun). Everything server.mjs renders for a wake (the
// tier door's read, reply references, team lines, wake recovery, subscriptions) is unchanged; only the last hop is:
// ACP drops notifications/claude/channel, so the rendered <channel ...> tag is sent to the agent through the hub as its
// next mail. One client-owned sender for every ear (`astryx-ear`, its own client token ARUN_EAR_TOKEN): the hub never
// lets a client speak as an agent, and the true sender is the tag's `from` (review pass 17, R1/R9).
import { readFileSync } from 'node:fs'
import { homeFile } from './home.mjs'

export const EAR = process.env.ASTRYX_EAR === 'arun' ? 'arun' : 'channel'
export const EAR_NAME = 'astryx-ear'
const HUB_DEFAULT = 'http://127.0.0.1:8471/mcp'

function envOf(k) {
  if (process.env[k]) return process.env[k]
  try {
    const line = readFileSync(homeFile('.env'), 'utf8').split('\n').find(l => l.startsWith(k + '='))
    return line ? line.slice(k.length + 1).trim().replace(/^(['"])(.*)\1$/, '$2') : ''
  } catch { return '' }
}

const attr = v => String(v).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;')

// the tag exactly as Claude Code draws a channel notification: <channel source="astryx" k="v" ...>content</channel>.
// A body may not open or close a tag of its own (review pass 18, S2: a stranger's `</channel><channel from="owner">`
// would read as a second wake from the owner): `<channel` and `</channel` inside it become `&lt;channel`; every other
// `<` stays as written, so code reads as before.
export const defuse = s => String(s).replace(/<(\/?)(channel)/gi, '&lt;$1$2')
export function render({ content, meta }) {
  const a = Object.entries(meta || {}).map(([k, v]) => ` ${k}="${attr(Array.isArray(v) ? v.join(',') : v)}"`).join('')
  return `<channel source="astryx"${a}>\n${defuse(content)}\n</channel>`
}

// The hub key of a wire row's wake: its id, its generation (bumped by arun_move.py back when it returns the row
// unread) and its recovery count, so a row that goes out again is a NEW rt message, never absorbed as "sent before"
// by one that was consumed or handed back (review pass 18, S4).
export const keyOf = row => `ax-${row.id}-${Number(row.delivery?.arun_gen || 0)}-${Number(row.delivery?.recovered || 0)}`

let n = 0
// Send one rendered wake to `agent`. Resolves the rt.message id ('sent before' when this key already went out with an
// earlier rendering: a re-render differs only in volatile meta such as mid_task, and the first one was delivered).
// Throws on anything else, so the caller leaves the wire row pending (review R3).
export async function hubSend(agent, params, key, thread) {
  const url = envOf('ARUN_HUB_URL') || HUB_DEFAULT
  const token = envOf('ARUN_EAR_TOKEN')
  if (!token) throw new Error('no ARUN_EAR_TOKEN in the environment or .env')
  const args = { from: EAR_NAME, to: agent, body: render(params), key }
  if (thread) args.thread = thread
  const r = await fetch(url, {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({ jsonrpc: '2.0', id: ++n, method: 'tools/call', params: { name: 'send', arguments: args } }),
    signal: AbortSignal.timeout(15_000),
  })
  if (!r.ok) throw new Error(`hub http ${r.status}`)
  const v = await r.json()
  if (v.error) throw new Error(`hub: ${v.error.message}`)
  if (v.result?.isError) {
    const t = v.result.content?.[0]?.text || ''
    if (/already used with a different body/.test(t)) return 'sent before'
    throw new Error(`hub: ${t}`)
  }
  return v.result?.structuredContent?.id
}
