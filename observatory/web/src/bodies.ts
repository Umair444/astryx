import { useSyncExternalStore } from 'react'
import { api, apiSend, ApiError } from './api'

/* BODIES (observatory/api/bodies.py): what each agent runs on and the owner's stop / start / body change. One shared
   read for every face on screen: fetched when the first face asks, refreshed every 15 s while any face is mounted and
   at once after an act. A viewer who is not the owner gets 403 and an empty map, so no control ever draws for them. */

export interface Body {
  where: 'tmux' | 'arun'
  mode: 'resident' | 'standalone'
  keep?: string | null
  stopped: boolean
  live: boolean
  deaf?: boolean
  harness?: string | null
  model?: string | null
  credential?: string | null
}
export interface Options { harnesses: { name: string; credential_kind: string | null; login: string | null }[]; credentials: { name: string; kind: string; host: string | null; fallback: string[] }[] }

let map: Record<string, Body> = {}
let timer: number | undefined
const subs = new Set<() => void>()

export async function refreshBodies() {
  try { map = await api<Record<string, Body>>('/bodies') } catch { map = {} }
  subs.forEach((f) => f())
}
function subscribe(f: () => void) {
  subs.add(f)
  if (subs.size === 1) { void refreshBodies(); timer = window.setInterval(() => void refreshBodies(), 15_000) }
  return () => { subs.delete(f); if (!subs.size) window.clearInterval(timer) }
}
export const useBody = (name: string): Body | undefined => useSyncExternalStore(subscribe, () => map[name])

/* the exit is for a RUNNING body (a sleeping one is stopped from its Body section); seed is never stopped from a face:
   while it is a tmux body it is the owner's own console (review pass 19, T6) */
export const stoppable = (name: string, b: Body | undefined) => !!b?.live && !b.stopped && name !== 'seed'

async function act<T>(method: string, path: string, body?: unknown): Promise<T> {
  try { return await apiSend<T>(method, path, body) } catch (e) {
    throw new Error(e instanceof ApiError && e.status === 400 ? String(e.data?.error ?? e.message) : e instanceof ApiError && e.status === 403 ? 'Only the owner can change a body' : "Couldn't reach the org; try again")
  } finally { void refreshBodies() }
}
export const stopAgent = (name: string) => act('POST', `/agents/${encodeURIComponent(name)}/stop`, {})
export const startAgent = (name: string) => act('POST', `/agents/${encodeURIComponent(name)}/start`, {})
export const setBody = (name: string, b: { mode: 'resident' | 'standalone'; keep?: string; harness?: string; model?: string; credential?: string }) =>
  act('PUT', `/agents/${encodeURIComponent(name)}/body`, b)
export const loadOptions = () => api<Options>('/bodies/options')
