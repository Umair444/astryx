import { useEffect, useState } from 'react'
import { api } from '../api'

/* A channel's connection, on the floor's channel rail. Channels are plugins (ui-review/2026-12-04/PLUGINS-PLAN.md):
   the state is the plugin's own, read through the company's plugin host (ready, needs its settings, waiting for a
   pairing, stopped, off), and everything that sets one up lives on the Plugins page. The rail only says where it
   stands and links there. */

export interface ChannelState {
  channel: string
  state: 'not-set' | 'written' | 'activation-needed' | 'connected' | 'not-linked' | 'unknown' | 'off'
  account: string | null
  activate: string | null
  fixed?: boolean           // a built-in (web chat, canvas, terminal): not routed per chat
  shows?: string            // what a built-in shows, in words
  connect?: 'plugin'        // a channel plugin: set up on the Plugins page
  plugin?: string
  home?: boolean            // the owner's home channel: his messages that belong to no conversation arrive here
  detail?: string
  title?: string
  numbers?: boolean         // its people are phone numbers: a search finds one by number
}
const WORDS: Record<ChannelState['state'], string> = {
  'not-set': 'Needs its settings', written: 'Saved, not answering yet', 'activation-needed': 'Not running yet',
  connected: 'Connected', 'not-linked': 'Waiting to be paired', unknown: "Couldn't read its state", off: 'Turned off',
}

export function useChannels(enabled: boolean) {
  const [rows, setRows] = useState<ChannelState[] | null>(null)
  const reload = () => api<ChannelState[]>('/channels').then(setRows).catch(() => setRows([]))
  useEffect(() => { if (enabled) reload() }, [enabled])
  return { rows, reload }
}

export default function ChannelConnect({ s, loaded }: { s: ChannelState | undefined; loaded: boolean; onChanged?: () => void }) {
  if (!s) return <div className="text-[12px] text-ink-mute px-1 py-2">{loaded ? "Couldn't read this channel's connection state." : 'Reading the channel…'}</div>
  const tone = s.state === 'connected' ? 'var(--t-good)' : s.state === 'not-set' || s.state === 'not-linked' ? 'var(--t-warn)' : 'var(--t-mute)'
  return (
    <div className="rounded-xl border border-line bg-deck-3/40 p-2.5 mb-2">
      <div className="flex items-center gap-2 text-[12.5px]">
        <span className="w-2 h-2 rounded-full" style={{ background: tone }} aria-hidden />
        <span className="text-ink font-medium">{WORDS[s.state]}</span>
        {s.home && <span className="text-ink-dim">· your home channel</span>}
      </div>
      {s.detail && s.state !== 'connected' && <div className="mt-1 text-[12px] text-ink-dim break-words">{s.detail}</div>}
      {s.plugin && (
        <a href={`#/plugins/${encodeURIComponent(s.plugin)}`} className="mt-2 inline-block text-[12.5px] text-cyan-soft hover:underline underline-offset-2">
          {s.state === 'connected' ? 'Settings' : 'Finish setting it up'}
        </a>
      )}
    </div>
  )
}
