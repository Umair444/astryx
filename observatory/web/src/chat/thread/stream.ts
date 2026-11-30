import { useSyncExternalStore } from 'react'

/* THE LIVE DRAFT (owner 11-30: "realtime streaming of tokens and artefacts"): an agent on arun is watched through MCP
   (observatory/api/bodies.py subscribes to its turns and reads the record each time it changes), and arrives here, owner
   only, as {"type": "live", agent, thread, live, text, tool}: the words it is writing now, or the reply it is putting
   into `send`, and the tool in hand. The draft is the doorbell, never the record: a turn's end (live false, or a gap,
   clear) drops it and the message row the turn wrote takes its place. Rendered through the same sanitised Prose as
   every answer (review pass 19, T3). */

export interface Draft { thread: string; text: string; tool: string | null }
interface Live { agent?: string; thread?: string; live?: boolean; text?: string; tool?: string | null; clear?: boolean }

const drafts = new Map<string, Draft>()
const subs = new Set<() => void>()

export function feedDraft(e: Live) {
  if (e.clear) drafts.clear()
  else if (!e.agent) return
  else if (e.live) drafts.set(e.agent, { thread: e.thread ?? '', text: e.text ?? '', tool: e.tool ?? null })
  else drafts.delete(e.agent)
  subs.forEach((f) => f())
}

const subscribe = (f: () => void) => { subs.add(f); return () => { subs.delete(f) } }
export const useDraft = (agent: string): Draft | undefined => useSyncExternalStore(subscribe, () => drafts.get(agent))
