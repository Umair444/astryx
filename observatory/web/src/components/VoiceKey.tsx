import { useEffect, useState } from 'react'
import { Popover } from '@mantine/core'
import { company, readMethods } from '../auth'
import type { Company } from '../auth'

/* THE OWNER'S OPENAI KEY (front.py /auth/org/voice, the root tool's `voice`). Every voice surface (Call, dictation, the
   canvas voice dock) and the ear's speech-to-text run on OpenAI, on the company's own key: the site carries none. One
   form, shown in two places: the ear pill (when the company has no ear yet) and the company page's Voice section. */

export const VOICE_TERMS = 'Voice, dictation and the ear (the room mic) then run on your OpenAI account and are billed to it. ' +
  'With the ear on, what the mic hears is sent to OpenAI to be written down.'

export function VoiceKeyForm({ on, onSaved }: { on?: boolean; onSaved?: (c: Company) => void }) {
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)
  const go = async (path: string, body: unknown, done: string) => {
    setBusy(true); setMsg(null)
    const r = await company(path, body)
    setBusy(false)
    if (r.status >= 400 || !r.data) { setMsg(r.error ?? "That didn't work. Try again."); return }
    setKey(''); setMsg(done); onSaved?.(r.data)
  }
  return (
    <div>
      <form className="flex gap-2" onSubmit={(e) => {
        e.preventDefault()
        if (key.trim()) go('voice', { key }, 'Saved. Voice and the ear are on; this page reloads in a moment.')
      }}>
        <label htmlFor="voice-key" className="sr-only">OpenAI API key</label>
        <input id="voice-key" type="password" autoComplete="off" className="cog-input flex-1 min-w-0" value={key}
          placeholder={on ? 'saved · paste a new one to replace it' : 'sk-…'} onChange={(e) => setKey(e.currentTarget.value)} />
        <button className="ax-action px-4 rounded-xl text-[13px]" disabled={busy || !key.trim()}>{busy ? 'Saving…' : 'Save'}</button>
      </form>
      {on && <button className="mt-2 text-[12.5px] text-ink-mute hover:text-bad" disabled={busy}
        onClick={() => go('voice/remove', {}, 'Removed. Voice and the ear are off.')}>Remove my key</button>}
      {msg && <p role="status" className="mt-2 text-[12.5px] text-ink-dim">{msg}</p>}
    </div>
  )
}

/* The header pill for a company with no ear: quiet, and its sheet asks for the key that turns the ear on. Off a
   playground site (no /auth/org), the ear is the operator's to switch on, and the sheet says how. */
export function EarSetupPill() {
  const [open, setOpen] = useState(false)
  const [play, setPlay] = useState<boolean | null>(null)
  useEffect(() => { readMethods().then((m) => setPlay(m.playground)) }, [])
  const saved = () => { setTimeout(() => location.reload(), 4000) }   // the org's pages restart to reach their new ear
  return (
    <Popover opened={open} onChange={setOpen} position="bottom-end" offset={10} withinPortal
      transitionProps={{ transition: 'pop-top-right', duration: 160 }}>
      <Popover.Target>
        <button onClick={() => setOpen((o) => !o)} title="The ear is off: add your OpenAI key to turn it on"
          aria-label="Microphone: off. Turn on the ear." aria-expanded={open}
          className="flex items-center gap-1.5 h-7 pl-1.5 pr-2.5 rounded-full border text-[11px] text-ink-mute border-line hover:text-ink-dim hover:bg-ink/[.06] transition-colors">
          <span className="grid place-items-center w-4 h-4" aria-hidden>
            <span className="w-2.5 h-2.5 rounded-full border border-current opacity-60" />
          </span>
          <span className="hidden sm:inline">ear off</span>
        </button>
      </Popover.Target>
      <Popover.Dropdown className="ax-panel !bg-transparent !border-line !p-0 !rounded-[22px] !shadow-2xl overflow-hidden"
        style={{ width: 'min(340px, calc(100vw - 2rem))' }}>
        <div className="px-5 pt-5 pb-5">
          <div className="lib-display text-[24px] leading-[1.15] text-ink">Turn on the ear</div>
          {play === false ? (
            <p className="mt-2 text-[13px] leading-relaxed text-ink-dim">
              This org runs no ear. Set <code className="font-mono text-ink">EAR_ENABLED=1</code> in its <code className="font-mono text-ink">.env</code> and
              run <code className="font-mono text-ink">./init.sh</code> to start it.
            </p>
          ) : (<>
            <p className="mt-2 text-[13px] leading-relaxed text-ink-dim">
              The ear lets your agents hear the room. It needs your own OpenAI API key
              (<a className="underline hover:text-ink" href="https://platform.openai.com/api-keys" target="_blank" rel="noreferrer">make one here</a>).
            </p>
            <p className="mt-2 text-[12px] leading-relaxed text-ink-mute">{VOICE_TERMS}</p>
            <div className="mt-4"><VoiceKeyForm onSaved={saved} /></div>
          </>)}
        </div>
      </Popover.Dropdown>
    </Popover>
  )
}
