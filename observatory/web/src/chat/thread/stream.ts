import { useSyncExternalStore } from 'react'

/* THE LIVE DRAFT (owner 11-30: "realtime streaming of tokens and artefacts"): an agent on arun writes its turn as AG-UI
   events (arun GET /agui, proxied owner-only by observatory/api/bodies.py as {"type": "agui", event}). Here they become
   one draft per agent: the words it is writing now, or the reply it is putting into `send`, and the tool it is in. The
   draft is the doorbell, never the record: RUN_FINISHED (or a gap, CUSTOM lagged) drops it and the message row the turn
   wrote takes its place. Rendered through the same sanitised Prose as every answer (review pass 19, T3). */

export interface Draft { thread: string; text: string; tool: string | null }
interface Ev { type: string; agent?: string; threadId?: string; delta?: string; toolCallName?: string; toolCallId?: string; name?: string }

const drafts = new Map<string, Draft>()
const args = new Map<string, string>()          // a send call's arguments as they stream, by toolCallId
const subs = new Set<() => void>()
const ring = () => subs.forEach((f) => f())

/* the reply a send call is writing: its `body`, read leniently from arguments that may still be arriving */
function bodyOf(json: string): string | null {
  try { const v = JSON.parse(json); return typeof v?.body === 'string' ? v.body : null } catch { /* still arriving */ }
  const m = /"body"\s*:\s*"((?:[^"\\]|\\.)*)/.exec(json)
  if (!m) return null
  try { return JSON.parse(`"${m[1]}"`) } catch { return null }
}

export function feedDraft(e: Ev) {
  if (e.type === 'CUSTOM' && e.name === 'lagged') { drafts.clear(); args.clear(); return ring() }
  const a = e.agent
  if (!a) return
  const d = drafts.get(a)
  switch (e.type) {
    case 'RUN_STARTED': drafts.set(a, { thread: e.threadId ?? '', text: '', tool: null }); break
    case 'TEXT_MESSAGE_START': if (d) drafts.set(a, { ...d, text: '', tool: null }); break
    case 'TEXT_MESSAGE_CONTENT': if (d) drafts.set(a, { ...d, text: d.text + (e.delta ?? ''), tool: null }); break
    case 'TOOL_CALL_START': if (d) { drafts.set(a, { ...d, tool: e.toolCallName ?? 'a tool' }); if (/send$/.test(e.toolCallName ?? '')) args.set(e.toolCallId ?? '', '') } break
    case 'TOOL_CALL_ARGS': {
      if (!d || !args.has(e.toolCallId ?? '')) return
      const all = (args.get(e.toolCallId ?? '') ?? '') + (e.delta ?? '')
      args.set(e.toolCallId ?? '', all)
      const body = bodyOf(all)
      if (body !== null) drafts.set(a, { ...d, text: body })
      break
    }
    case 'TOOL_CALL_END': args.delete(e.toolCallId ?? ''); if (d) drafts.set(a, { ...d, tool: null }); break
    case 'RUN_FINISHED': drafts.delete(a); break
    default: return
  }
  ring()
}

const subscribe = (f: () => void) => { subs.add(f); return () => { subs.delete(f) } }
export const useDraft = (agent: string): Draft | undefined => useSyncExternalStore(subscribe, () => drafts.get(agent))
