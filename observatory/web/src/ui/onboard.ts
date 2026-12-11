import { useSyncExternalStore } from 'react'

/* Which plugin's step-by-step setup is open (components/PluginOnboarding.tsx). One modal for the whole app, opened from
   the Plugins page, the channel prompt or anywhere else by id. */
let current: string | null = null
const subs = new Set<() => void>()

export function openOnboarding(id: string | null) {
  current = id
  subs.forEach((f) => f())
}

export function useOnboarding(): string | null {
  return useSyncExternalStore((f) => { subs.add(f); return () => { subs.delete(f) } }, () => current)
}
